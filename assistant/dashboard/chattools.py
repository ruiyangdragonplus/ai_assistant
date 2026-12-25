"""对话里的工具：后台登记的函数。模型只能按名字请求，给的参数只能是登记时声明过的。

- 工具的种类写死在这里，不做成配置；模型请求没登记的名字、给没声明的参数，都不执行。
- 这个文件里登记的全部是只读的（记意见除外：它只写助手自己的反馈清单）。会改东西的工具登记在 chatwrite.py。
- 会改东西的工具（writes）不能直接执行：call() 永远不执行它。先 propose() 出一张卡片，卡片上的文字由工具的
  preview 函数按参数和当时的数据写；使用者点了按钮以后 execute() 再查一遍，情况变了就不执行。
- 工具不直接 import server：要用后台的数据，从扩展点 extend.CTX 上取；没登记的名字取到的是空。
- 「看待办」的口径照页面脚本里的 buildDecideItems、groupReqs、visibleReqGroups 写。口径有两份，页面那份改了这里要跟。
"""
import hashlib
import json
import re
import time

import conf
import extend
import opcatalog
import oplog

PARAM_KINDS = ("text", "int", "choice", "project", "value", "any")
ANY_MAX, ANY_DEPTH = 4000, 4       # any 类参数是清单或键值表时：转成文字最多多少字、最多嵌套几层
TEXT_MAX, TITLE_LEN, BRIEF_LEN = 200, 60, 200
VALUE_MAX = 200               # value 类参数是文字时最多多少字
CARD_TITLE, CARD_LINES, CARD_LINE_LEN, BUTTON_LEN = 120, 40, 2100, 12
CHANGED_MSG = "情况和出卡片的时候不一样了，没有执行。请重新说一遍"
FIELD_TYPES = ("text", "bool", "choice")      # 卡片上一组可以改的项，每项是这三种之一
FIELDS_MAX, FIELD_TEXT_MAX, FIELD_CHOICES_MAX = 20, 500, 50
MAX_ITEMS_DEFAULT = 20
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
_PARAM_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")

TOOLS = {}

# 任务和构建的状态名是引擎里固定的几种，这里只管给人看的叫法；不认识的原样显示
TASK_STATUS = {"diagnosing": "诊断中", "awaiting": "待确认开工", "queued": "排队中", "running": "执行中",
               "desktop": "桌面处理中", "review": "待审核", "applying": "执行动作中", "done": "已完成",
               "rejected": "已放弃", "cancelled": "已停止", "error": "出错"}
TASK_GROUPS = {"active": ("diagnosing", "awaiting", "queued", "running", "desktop", "applying"),
               "review": ("review",), "error": ("error",), "ended": ("done", "rejected", "cancelled")}
BUILD_STATUS = {"failure": "失败", "running": "进行中", "success": "成功", "unstable": "不稳定", "aborted": "已中止"}
DECIDE_NAMES = {"await": "待确认开工", "reopen": "被打回，等你决定", "review": "做完了，待审核", "desk": "桌面处理完，待确认",
                "promise": "答应别人的事快到期", "wait": "等别人的事已超时", "error": "任务出错"}
PROMISE_SOON_MIN = 60          # 和页面一样：一小时内到期的承诺算待拍板
TIME_FMT = "%Y-%m-%d %H:%M:%S"


class Refuse(Exception):
    """卡片函数里用：对象不在了、不是本人的、状态不对。原因会原样告诉使用者和模型。"""


# ---------- 登记 ----------

def register(name, label, desc, params, fn, writes=False, preview=None, helper=None, helper_label=""):
    """登记一个工具。声明不合规直接报错：这是写代码时的错，不是运行时的情况。
    会改东西的工具（writes）还要给 preview(args, env)：只读，返回卡片上写什么
    {title, lines, note, edit: {name, label, max}, button}；对象不在了、状态不对时抛 Refuse。
    fn(args, env) 是真正执行的函数，返回 {ok, msg, again: {extra, button}}。
    helper(args, env) 是卡片上辅助按钮的函数，返回 {ok, text, note}。"""
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ValueError("工具的名字要是小写英文加下划线：" + repr(name))
    if not callable(fn):
        raise ValueError(name + " 没有给出函数")
    if writes and not callable(preview):
        raise ValueError(name + " 会改东西，要给出写卡片的函数")
    if not writes and (preview is not None or helper is not None):
        raise ValueError(name + " 是只读的，不出卡片")
    if helper is not None and (not callable(helper) or not str(helper_label or "").strip()):
        raise ValueError(name + " 的辅助按钮要有函数和文字")
    seen = set()
    for p in params:
        if not isinstance(p, dict) or not _PARAM_RE.match(str(p.get("name") or "")) or p.get("kind") not in PARAM_KINDS:
            raise ValueError(f"{name} 的参数声明不对：{p!r}")
        if p["kind"] == "choice" and not p.get("choices"):
            raise ValueError(f"{name} 的参数 {p['name']} 是选项，要给出 choices")
        if p["name"] in seen:
            raise ValueError(f"{name} 的参数名重复：{p['name']}")
        seen.add(p["name"])
    TOOLS[name] = {"name": name, "label": str(label or name), "desc": desc if callable(desc) else str(desc or ""), "writes": bool(writes), "fn": fn,
                   "preview": preview, "helper": helper, "helper_label": str(helper_label or "").strip()[:BUTTON_LEN],
                   "params": [{"name": p["name"], "kind": p["kind"], "label": str(p.get("label") or p["name"]),
                               "required": bool(p.get("required")), "choices": list(p.get("choices") or []),
                               "min": p.get("min"), "max": p.get("max")} for p in params]}
    return name


def describe():
    """给模型和页面看的工具清单：名字、说明、参数。不含函数。"""
    out = []
    for name in sorted(TOOLS):
        t = TOOLS[name]
        desc = str(t["desc"]() or "") if callable(t["desc"]) else t["desc"]     # 说明可以是函数：随开关变的那种
        out.append({"name": name, "label": t["label"], "desc": desc, "writes": t["writes"],
                    "params": [{k: v for k, v in p.items() if v not in (None, [], "")} for p in t["params"]]})
    return out


def _projects():
    return [str(p) for p in (extend.CTX.my_projects() or []) if str(p or "").strip()]


def _clean_args(tool, args):
    """按声明检查参数。返回 (干净的参数表, 不合规的原因)。"""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None, "参数要是一个键值表"
    decl = {p["name"]: p for p in tool["params"]}
    unknown = sorted(str(k) for k in args if k not in decl)
    if unknown:
        return None, "这个工具没有这些参数：" + "、".join(unknown)[:120]
    out = {}
    for name, p in decl.items():
        v = args.get(name)
        if v is None or v == "":
            if p["required"]:
                return None, f"缺少参数「{p['label']}」"
            continue
        if p["kind"] == "text":
            if not isinstance(v, str):
                return None, f"参数「{p['label']}」要填文字"
            v = v.strip()[:int(p["max"] or TEXT_MAX)]
            if not v:
                if p["required"]:
                    return None, f"缺少参数「{p['label']}」"
                continue
        elif p["kind"] == "int":
            if not isinstance(v, int) or isinstance(v, bool):
                return None, f"参数「{p['label']}」要填整数"
            lo, hi = p["min"], p["max"]
            if (lo is not None and v < lo) or (hi is not None and v > hi):
                return None, f"参数「{p['label']}」超出范围"
        elif p["kind"] == "choice":
            if v not in p["choices"]:
                return None, f"参数「{p['label']}」只能是：" + "、".join(str(c) for c in p["choices"])
        elif p["kind"] == "project":
            if not isinstance(v, str) or v not in _projects():
                return None, f"参数「{p['label']}」要填登记过的项目名"
        elif p["kind"] == "any" and isinstance(v, (list, dict)):
            if _depth(v) > ANY_DEPTH:
                return None, f"参数「{p['label']}」嵌套得太深"
            try:
                size = len(json.dumps(v, ensure_ascii=False))
            except (TypeError, ValueError):
                return None, f"参数「{p['label']}」里有不认识的值"
            if size > ANY_MAX:
                return None, f"参数「{p['label']}」太大，这么大的改动请到档案页做"
        elif p["kind"] in ("value", "any"):
            if isinstance(v, str):
                v = v.strip()[:VALUE_MAX]
                if not v:
                    if p["required"]:
                        return None, f"缺少参数「{p['label']}」"
                    continue
            elif not isinstance(v, (bool, int, float)):
                return None, f"参数「{p['label']}」只能是是否、数字或文字"
        out[name] = v
    return out, ""


def _depth(v):
    if isinstance(v, dict):
        return 1 + max((_depth(x) for x in v.values()), default=0)
    if isinstance(v, list):
        return 1 + max((_depth(x) for x in v), default=0)
    return 0


def call(name, args, env=None):
    """执行一个工具。返回 {tool, label, ok, msg, items, note}；任何情况都不抛异常。
    env：{"max_items": 一次最多返回多少条}。"""
    name = str(name or "")[:40]
    t = TOOLS.get(name)
    out = {"tool": name, "label": t["label"] if t else "", "ok": False, "msg": "", "items": [], "note": ""}
    if not t:
        return dict(out, msg="没有这个工具")
    if t["writes"]:
        return dict(out, msg="这个工具会改东西，现在不能在对话里直接用")
    clean, err = _clean_args(t, args)
    if err:
        return dict(out, msg=err)
    try:
        limit = int((env or {}).get("max_items") or MAX_ITEMS_DEFAULT)
    except (TypeError, ValueError):
        limit = MAX_ITEMS_DEFAULT
    try:
        got = t["fn"](clean, dict(env or {}))
    except Exception as ex:      # 一个工具坏了不能让对话断掉
        extend.note_error("chattools:" + name, ex)
        return dict(out, msg="这个工具出错了，没有拿到结果")
    got = got if isinstance(got, dict) else {}
    items = [i for i in (got.get("items") or []) if isinstance(i, dict)]
    notes = [str(got.get("note") or "")]
    if len(items) > limit:
        notes.append(f"还有 {len(items) - limit} 条没有列出")
        items = items[:limit]
    return dict(out, ok=True, items=items, note="；".join(n for n in notes if n))


# ---------- 会改东西的工具：出卡片、执行 ----------

def _sig(title, lines):
    return hashlib.sha1(json.dumps([title, lines], ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


def _card(t, clean, env):
    """调工具的 preview，把结果归整成卡片。Refuse 和别的异常留给调用方。"""
    got = t["preview"](clean, dict(env or {}))
    got = got if isinstance(got, dict) else {}
    title = re.sub(r"\s+", " ", str(got.get("title") or t["label"])).strip()[:CARD_TITLE]
    lines = [str(x).strip()[:CARD_LINE_LEN] for x in (got.get("lines") or []) if str(x or "").strip()][:CARD_LINES]
    edit = None
    e = got.get("edit")
    if isinstance(e, dict) and any(p["name"] == e.get("name") and p["kind"] == "text" for p in t["params"]):
        p = next(p for p in t["params"] if p["name"] == e["name"])
        edit = {"name": p["name"], "label": str(e.get("label") or p["label"])[:40], "max": int(p["max"] or TEXT_MAX),
                "value": clean.get(p["name"], ""), "must": bool(e.get("must"))}
    # 一组可以改的项：每项的值在点按钮时交回来，放进 into 指的那个参数（必须是声明过的 any 类参数）里。
    # 它们和 edit 一样不算进摘要：本来就是给使用者改的。
    anys = {p["name"] for p in t["params"] if p["kind"] == "any"}
    fields = []
    for f in got.get("fields") or []:
        if not isinstance(f, dict) or f.get("type") not in FIELD_TYPES or f.get("into") not in anys or not str(f.get("name") or "").strip():
            continue
        v = f.get("value")
        fields.append({"name": str(f["name"]).strip()[:80], "label": str(f.get("label") or f["name"])[:40], "type": f["type"],
                       "choices": [str(c) for c in f.get("choices") or []][:FIELD_CHOICES_MAX],
                       "value": v if isinstance(v, (bool, int, float, str)) else "", "into": f["into"]})
    return {"title": title, "lines": lines, "note": str(got.get("note") or "").strip()[:CARD_LINE_LEN], "edit": edit,
            "fields": fields[:FIELDS_MAX],
            "button": str(got.get("button") or "做").strip()[:BUTTON_LEN] or "做", "helper": t["helper_label"],
            "args": clean, "sig": _sig(title, lines)}


def field_problem(field, value):
    """卡片上一项的值合不合它的类型。合规返回空串。"""
    kind = field.get("type")
    if kind == "bool":
        return "" if isinstance(value, bool) else "要选是或否"
    if kind == "choice":
        return "" if isinstance(value, str) and value in (field.get("choices") or []) else "要从可选的里面选一个"
    return "" if isinstance(value, str) and len(value) <= FIELD_TEXT_MAX else f"要填文字，最多 {FIELD_TEXT_MAX} 个字"


def _write_tool(name, out):
    name = str(name or "")[:40]
    t = TOOLS.get(name)
    out.update(tool=name, label=t["label"] if t else "")
    if not t:
        return None, "没有这个工具"
    if not t["writes"]:
        return None, "这个工具是只读的，不出卡片"
    return t, ""


def propose(name, args, env=None):
    """提出一个会改东西的动作：只出卡片，什么都不执行。返回 {tool, label, ok, msg, card}；不抛异常。"""
    out = {"ok": False, "msg": "", "card": None}
    t, err = _write_tool(name, out)
    if not t:
        return dict(out, msg=err)
    clean, err = _clean_args(t, args)
    if err:
        return dict(out, msg=err)
    try:
        card = _card(t, clean, env)
    except Refuse as why:
        return dict(out, msg=str(why)[:300] or "现在不能做这件事")
    except Exception as ex:
        extend.note_error("chattools:preview:" + out["tool"], ex)
        return dict(out, msg="这个工具出错了，没有出卡片")
    return dict(out, ok=True, card=card)


def execute(name, args, sig, env=None):
    """使用者点了按钮以后调。先按当时的数据再查一遍：参数、对象、状态，以及会做的事和卡片上写的是不是还一样；
    都对才执行。返回 {tool, label, ok, msg, stale, again}；不抛异常。stale 为真表示没有执行、情况变了。"""
    out = {"ok": False, "msg": "", "stale": False, "again": None}
    t, err = _write_tool(name, out)
    if not t:
        return dict(out, msg=err)
    clean, err = _clean_args(t, args)
    if err:
        return dict(out, stale=True, msg=err)
    try:
        card = _card(t, clean, env)
    except Refuse as why:
        return dict(out, stale=True, msg=str(why)[:300] or "现在不能做这件事")
    except Exception as ex:
        extend.note_error("chattools:preview:" + out["tool"], ex)
        return dict(out, msg="再查的时候出错了，没有执行")
    if card["sig"] != sig:
        return dict(out, stale=True, msg=CHANGED_MSG)
    try:
        got = t["fn"](clean, dict(env or {}))
    except Exception as ex:
        extend.note_error("chattools:run:" + out["tool"], ex)
        return dict(out, msg="执行的时候出错了，结果不确定，请到对应的页面核对")
    got = got if isinstance(got, dict) else {}
    ok = bool(got.get("ok"))
    again = got.get("again") if not ok and isinstance(got.get("again"), dict) else None
    if again:
        again = {"extra": again.get("extra") if isinstance(again.get("extra"), dict) else {},
                 "button": str(again.get("button") or "仍然要做").strip()[:BUTTON_LEN]}
    return dict(out, ok=ok, msg=str(got.get("msg") or ("做完了" if ok else "没有成功"))[:500], again=again)


def assist(name, args, env=None):
    """卡片上的辅助按钮（例如让助手起草）。返回 {tool, label, ok, msg, text, note}；不抛异常，不执行工具本身。"""
    out = {"ok": False, "msg": "", "text": "", "note": ""}
    t, err = _write_tool(name, out)
    if not t:
        return dict(out, msg=err)
    if not t["helper"]:
        return dict(out, msg="这张卡片没有这个按钮")
    clean, err = _clean_args(t, args)
    if err:
        return dict(out, msg=err)
    try:
        got = t["helper"](clean, dict(env or {}))
    except Refuse as why:
        return dict(out, msg=str(why)[:300])
    except Exception as ex:
        extend.note_error("chattools:helper:" + out["tool"], ex)
        return dict(out, msg="出错了，没有拿到结果")
    got = got if isinstance(got, dict) else {}
    ok = bool(got.get("ok")) and bool(str(got.get("text") or "").strip())
    return dict(out, ok=ok, text=str(got.get("text") or "") if ok else "", note=str(got.get("note") or "")[:300],
                msg="" if ok else str(got.get("msg") or "没有拿到结果")[:300])


# ---------- 小工具函数 ----------

def _t(s, n=TITLE_LEN):
    s = re.sub(r"\s+", " ", str(s if s is not None else "")).strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def _show(v, n=BRIEF_LEN):
    """把一个配置值变成一小段文字"""
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (int, float, str)):
        return _t(v, n)
    try:
        return _t(json.dumps(v, ensure_ascii=False, sort_keys=True), n)
    except (TypeError, ValueError):
        return _t(repr(v), n)


def _payload(name, *args):
    got = getattr(extend.CTX, name)(*args)
    return got if isinstance(got, dict) else {}


def _tasks():
    """登记过的项目里的任务（和面板取数时的筛法一样）"""
    mine = set(_projects())
    return [t for t in (_payload("auto_payload").get("tasks") or [])
            if isinstance(t, dict) and (t.get("project") or "") in mine]


def _minutes_to(due, now=None):
    """离到期还有多少分钟；认不出时间的当作很久以后（和页面一样）"""
    try:
        ts = time.mktime(time.strptime(str(due or "")[:19].replace("T", " "), TIME_FMT))
    except ValueError:
        return 99999.0
    return (ts - (now if now is not None else time.time())) / 60.0


# ---------- 看设置、看操作目录、意见 ----------

def _conf_list(a, env):
    q = (a.get("q") or "").lower()
    items = []
    for d in conf.describe(a.get("project") or None):
        if q and q not in (d["key"] + " " + d["label"] + " " + (d["help"] or "")).lower():
            continue
        items.append({"key": d["key"], "label": _t(d["label"]), "help": _t(d["help"], BRIEF_LEN), "value": _show(d["value"]),
                      "default": _show(d["default"]), "from": d["source_name"], "scope": conf.SOURCE_NAMES.get(d["scope"], d["scope"])})
    return {"items": items, "note": "这些设置在面板的「档案」页里改" if items else ""}


def _op_list(a, env):
    items = [{"name": o["name"], "aliases": "、".join(o["aliases"]), "summary": _t(o["summary"], BRIEF_LEN),
              "confirm": o["level_name"], "params": "、".join(p["label"] for p in o["params"])}
             for o in opcatalog.describe(a.get("project") or "")]
    return {"items": items}


def _feedback_list(a, env):
    rows = [e for e in oplog.load() if e.get("ev") == "feedback"][::-1]
    return {"items": [{"when": time.strftime("%m-%d %H:%M", time.localtime(e.get("ts") or 0)),
                       "where": _t((e.get("args") or {}).get("where") or "", 40),
                       "text": _t((e.get("args") or {}).get("text") or e.get("note") or "", BRIEF_LEN)} for e in rows]}


def _note_feedback(a, env):
    text = a["text"]
    oplog.record("feedback", "", src="text", note=text[:200], args={"where": (a.get("where") or "对话")[:40], "text": text[:2000]})
    return {"items": [], "note": "记下了"}


# ---------- 看任务、看构建 ----------

def _task_row(t):
    st = str(t.get("status") or "")
    return {"id": str(t.get("id") or ""), "title": _t(t.get("title")), "project": str(t.get("project") or ""),
            "status": TASK_STATUS.get(st, st), "created": str(t.get("created") or "")[:16]}


def _task_list(a, env):
    want = TASK_GROUPS.get(a.get("state") or "")
    rows = [t for t in _tasks()
            if (not a.get("project") or t.get("project") == a["project"]) and (want is None or t.get("status") in want)]
    return {"items": [_task_row(t) for t in rows]}


def _task_get(a, env):
    t = next((x for x in _tasks() if str(x.get("id")) == a["id"]), None)
    if not t:
        return {"items": [], "note": "没有找到这个编号的任务"}
    final = t.get("final") if isinstance(t.get("final"), dict) else {}
    cost = 0.0
    for c in t.get("costs") or []:
        if isinstance(c, (list, tuple)) and len(c) >= 2:
            try:
                cost += float(c[1] or 0)
            except (TypeError, ValueError):
                pass
    row = dict(_task_row(t), source={"req": "需求", "jira": "工单", "build": "构建", "manual": "手动"}.get(t.get("source"), str(t.get("source") or "")),
               ref=_t(t.get("ref"), 40), rounds=len(t.get("rounds") or []), cost=round(cost, 3),
               summary=_t(final.get("summary") or t.get("error") or "", BRIEF_LEN))
    return {"items": [row]}


def _build_list(a, env):
    mine_proj = set(_projects())
    mine_keys = set(_payload("mine").get("build") or [])
    snap = extend.CTX.snapshot()
    items = []
    for g in (snap.get("build_groups") if isinstance(snap, dict) else None) or []:
        proj = str(g.get("project") or "")
        if proj not in mine_proj or (a.get("project") and proj != a["project"]):
            continue
        for j in g.get("jobs") or []:
            st = str(j.get("status") or "")
            if a.get("only") == "failed" and st != "failure":
                continue
            items.append({"id": str(j.get("key") or ""), "name": _t(j.get("short_name") or j.get("job")), "project": proj,
                          "status": BUILD_STATUS.get(st, st),
                          "time": str(j.get("time") or "")[:16], "number": str(j.get("number") or ""),
                          "by": _t(j.get("by"), 20), "mine": "是" if j.get("key") in mine_keys else "否"})
    return {"items": items}


# ---------- 看待办 ----------

def _decide(project, now=None):
    """待拍板的事。规则和顺序照页面的 buildDecideItems；商店撞号和工作时间分配这两项的数据没有登记到扩展点，这里不含。"""
    mine = set(_projects())
    ok = lambda p: bool(p) and p in mine and (not project or p == project)
    tasks = [t for t in _tasks() if ok(t.get("project"))]
    rows = []

    def add(pri, typ, ident, title, proj, when):
        rows.append((pri, {"kind": "待拍板", "what": DECIDE_NAMES[typ], "id": str(ident or ""), "title": _t(title),
                           "project": str(proj or ""), "when": str(when or "")[:16]}))

    for t in tasks:
        if t.get("status") == "awaiting":
            add(1, "await", t.get("id"), t.get("title"), t.get("project"), t.get("created"))
    for r in _payload("reopen_payload").get("items") or []:
        if isinstance(r, dict) and r.get("state") == "pending" and ok(r.get("project")):
            add(2, "reopen", r.get("id"), r.get("summary") or r.get("key"), r.get("project"), r.get("at"))
    for t in tasks:
        if t.get("status") == "review":
            add(3, "review", t.get("id"), t.get("title"), t.get("project"), t.get("finished") or t.get("created"))
    for d in _payload("desk_payload").get("items") or []:
        if isinstance(d, dict) and d.get("status") == "confirm" and ok(d.get("project")):
            add(3, "desk", d.get("id"), d.get("title"), d.get("project"), d.get("updated") or d.get("created"))
    # 承诺和等待：页面不按项目筛。这里给了项目就只留这个项目的
    for p in _payload("promises_payload", "out").get("open") or []:
        if isinstance(p, dict) and _minutes_to(p.get("due"), now) <= PROMISE_SOON_MIN and (not project or p.get("project") == project):
            add(5, "promise", p.get("id"), f"{p.get('what') or ''}（答应 {p.get('to') or ''}）", p.get("project"), p.get("due"))
    for w in _payload("promises_payload", "in").get("open") or []:
        if isinstance(w, dict) and _minutes_to(w.get("due"), now) < 0 and (not project or w.get("project") == project):
            add(6, "wait", w.get("id"), f"{w.get('what') or ''}（在等 {w.get('to') or ''}）", w.get("project"), w.get("due"))
    for t in tasks:
        if t.get("status") == "error":
            add(7, "error", t.get("id"), t.get("title"), t.get("project"), t.get("created"))
    rows.sort(key=lambda r: r[0])
    return [r[1] for r in rows]


def _reqs(project):
    """需要我处理的需求：判为要显示、还没处理、项目登记过；同一件事的多条合成一组；只算指派给我的组。
    照页面的 groupReqs 和 visibleReqGroups（不含「含非指派」那个勾）。"""
    mine = set(_projects())
    mine_req = set(_payload("mine").get("req") or [])
    snap = extend.CTX.snapshot()
    groups = {}
    for r in (snap.get("requirements") if isinstance(snap, dict) else None) or []:
        if not isinstance(r, dict) or not r.get("show") or r.get("handled"):
            continue
        proj = r.get("project") or ""
        if proj not in mine or (project and proj != project):
            continue
        groups.setdefault(r.get("req_root") or r.get("message_id"), []).append(r)
    out = []
    for root, items in groups.items():
        if not any(i.get("message_id") in mine_req for i in items):
            continue
        items.sort(key=lambda i: i.get("when") or "")
        lead = next((i for i in items if (i.get("ai") or {}).get("title")), items[0])
        title = (lead.get("ai") or {}).get("title") or lead.get("clean_content") or lead.get("content") or ""
        out.append({"kind": "需求", "what": _t(lead.get("chat"), 30), "id": str(root or ""), "title": _t(title),
                    "project": str(lead.get("project") or ""), "when": str(items[-1].get("when") or "")[:16]})
    out.sort(key=lambda g: g["when"], reverse=True)
    return out


def _jira(project):
    mine = set(_projects())
    snap = extend.CTX.snapshot()
    out = []
    for i in ((snap.get("jira") if isinstance(snap, dict) else None) or {}).get("mine") or []:
        proj = (i.get("mapped_project") or "") if isinstance(i, dict) else ""
        if proj not in mine or (project and proj != project):
            continue
        out.append({"kind": "工单", "what": _t(i.get("status"), 20), "id": str(i.get("key") or ""), "title": _t(i.get("summary")),
                    "project": proj, "when": str(i.get("updated") or "")[:16]})
    return out


def _todo_list(a, env):
    project, kind = a.get("project") or "", a.get("kind") or ""
    items = []
    if kind in ("", "decide"):
        items += _decide(project, env.get("now"))
    if kind in ("", "req"):
        items += _reqs(project)
    if kind in ("", "jira"):
        items += _jira(project)
    return {"items": items, "note": "不含商店撞号和工作时间分配" if kind in ("", "decide") else ""}


# ---------- 这一版的工具 ----------

_PROJECT = {"name": "project", "kind": "project", "label": "项目"}

register("todo_list", "看待办", "列出现在还没处理的事：待拍板的（已经包含待确认开工、待审核、出错的任务，被打回的，"
         "快到期的承诺和超时的等待）、要我处理的需求、我名下的工单。问「有什么要处理的」只用它就够了。", [
    _PROJECT, {"name": "kind", "kind": "choice", "label": "类别", "choices": ["decide", "req", "jira"]}], _todo_list)
register("task_list", "看任务", "列出助手的任务。state：active 进行中，review 待审核，error 出错，ended 已结束。", [
    _PROJECT, {"name": "state", "kind": "choice", "label": "状态", "choices": sorted(TASK_GROUPS)}], _task_list)
register("task_get", "看一个任务", "按编号看一个任务的状态、来源、结论摘要和花费。编号从「看任务」或「看待办」的结果里取。", [
    {"name": "id", "kind": "text", "label": "任务编号", "required": True, "max": 40}], _task_get)
register("build_list", "看构建", "列出各项目最近的构建。only 填 failed 表示只看失败的。", [
    _PROJECT, {"name": "only", "kind": "choice", "label": "只看", "choices": ["failed"]}], _build_list)
register("conf_list", "看设置", "列出助手的设置项：名字、说明、当前值、默认值。q 是关键词，在名字和说明里找。", [
    {"name": "q", "kind": "text", "label": "关键词", "max": 40}, _PROJECT], _conf_list)
register("op_list", "看操作目录", "列出有哪些标准操作，以及各自的叫法和参数。", [_PROJECT], _op_list)
register("feedback_list", "看意见", "列出最近记下的意见。", [], _feedback_list)
register("note_feedback", "记意见", "使用者对助手或面板提意见时，把意见原话记进反馈清单。只记录，不做别的。", [
    {"name": "text", "kind": "text", "label": "内容", "required": True, "max": 2000},
    {"name": "where", "kind": "text", "label": "关于哪里", "max": 40}], _note_feedback)
