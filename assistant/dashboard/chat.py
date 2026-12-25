"""对话入口（第一版：能问）。使用者在面板里打字问情况，助手用只读的工具看数据后回答。

- 模型不带工具：它只能在回话里请求 chattools 里登记的工具，由后台执行，结果再交回给它。
- 工具的结果里有别人写的文字，一律包成资料块；使用者自己说的话是指令，不进资料块。
- 对话的状态存在数据目录 chats/<编号>.json，每一轮把需要的内容重新交给模型，不依赖模型一侧的会话。
- 模型调用经一个函数：给提示词，返回 (成不成, 文本, 花费)。测试注入假的；平时用后台交到扩展点上的 ask_model
  （公用的模型入口，不带工具）。两个都没有时如实说没有接上。
- 默认关。关着时所有接口返回「对话没有开启」，不调模型。
- 这一版不动手：没有会改东西的工具，也不在对话里执行标准操作。
"""
import json
import os
import re
import secrets
import threading
import time

import chattools
import conf
import extend
import material
import opcatalog
import store

OFF_MSG = "对话没有开启"
BUSY_MSG = "上一句还在处理，等它答完再说"
DIR_NAME = "chats"
KEEP = 50                    # 最多保留最近多少次对话
TEXT_LEN, SAY_LEN = 1000, 2000
CALLS_PER_REPLY = 3          # 模型一次回话里最多采纳几个工具请求
_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
_PUNCT = re.compile(r"[\s，。！？、,.!?；;：:~～…]+")


def _between(lo, hi):
    return lambda v: "" if lo <= v <= hi else f"要在 {lo} 到 {hi} 之间"


conf.define("chat.enabled", False, scope="personal", label="对话",
            help="在面板里打字问情况，助手用只读的工具看数据后回答。会调用模型，会花钱。关着时不调模型。")
conf.define("chat.max_rounds", 3, scope="personal", check=_between(1, 6), label="对话：一句话里模型最多被调几次")
conf.define("chat.max_calls_per_turn", 6, scope="personal", check=_between(1, 20), label="对话：一句话里最多执行几次工具")
conf.define("chat.max_turns", 40, scope="personal", check=_between(5, 200), label="对话：一次对话最多多少轮",
            help="到了以后要新开一次对话。")
conf.define("chat.cost_limit", 1.0, scope="personal", check=_between(0.05, 50), label="对话：一次对话的花费上限",
            help="到了就停下来。单位和模型入口返回的花费相同。")
conf.define("chat.history_turns", 12, scope="personal", check=_between(2, 40), label="对话：交给模型的历史最多带最近几轮")
conf.define("chat.max_items", 20, scope="personal", check=_between(5, 100), label="对话：一个工具一次最多返回多少条")
conf.define("chat.quick_extra", 4, scope="personal", check=_between(0, 20), label="对话：多短的一句话直接当成标准操作",
            help="一句话里除了标准操作的叫法以外，剩下的字不超过这个数，就不调模型，直接认作那个标准操作。")

conf.define("chat.model_timeout", 120, scope="personal", check=_between(20, 600), label="对话：等模型回话最多等多少秒")

DEPS = {}       # 测试往这里放假的 model。空着时用后台交到扩展点上的 ask_model；那个也没有，就是「没有接上」
_mu = threading.RLock()


def _ask(prompt):
    """真实的模型：后台交到扩展点上的公用入口，不带工具。返回 (成不成, 文本, 花费)。"""
    return extend.CTX.ask_model(prompt, timeout=conf.get("chat.model_timeout"))


def _model(deps):
    m = (deps or {}).get("model")
    if callable(m):
        return m
    return _ask if extend.CTX.has("ask_model") else None


def model_ready():
    return _model(DEPS) is not None


def enabled():
    return bool(conf.get("chat.enabled"))


def limits():
    return {k: conf.get("chat." + k) for k in ("max_rounds", "max_calls_per_turn", "max_turns", "cost_limit",
                                               "history_turns", "max_items")}


def _projects():
    return [str(p) for p in (extend.CTX.my_projects() or []) if str(p or "").strip()]


# ---------- 模型返回的解析 ----------

def parse(text):
    """从模型返回的文本里取第一个带 say 或 calls 的 JSON 对象。取不到就把整段文本当作回话。
    返回 {say, calls: [{tool, args}], cannot}。"""
    text = str(text if text is not None else "")
    dec, pos = json.JSONDecoder(), text.find("{")
    while pos >= 0:
        try:
            obj, _ = dec.raw_decode(text, pos)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and ("say" in obj or "calls" in obj):
            calls = []
            for c in obj.get("calls") if isinstance(obj.get("calls"), list) else []:
                if isinstance(c, dict) and isinstance(c.get("tool"), str) and c["tool"].strip():
                    calls.append({"tool": c["tool"].strip()[:40], "args": c["args"] if isinstance(c.get("args"), dict) else {}})
            say = obj.get("say")
            return {"say": (say if isinstance(say, str) else "").strip()[:SAY_LEN], "calls": calls[:CALLS_PER_REPLY],
                    "cannot": obj.get("cannot") is True}
        pos = text.find("{", pos + 1)
    return {"say": text.strip()[:SAY_LEN], "calls": [], "cannot": False}


# ---------- 提示词 ----------

_ROLE = """你是使用者的工作助手，在面板的对话里回答使用者的问题。
规则：
- 你看不到面板，只能通过下面列出的工具看数据。需要数据时先请求工具，拿到结果再回答。
- 现在你只能看，不能动手：不能派活、不能处理任务、不能改设置、不能发消息、不能执行标准操作。使用者要你动手时，如实说现在在对话里做不到，并把 cannot 写成 true。
- 只有使用者要你动手的时候才提「做不到」；使用者只是问情况时，回答完就结束，不用再提醒你不能动手。
- 只说工具结果里有的事。结果里没有的，说不知道，不要编。
- 用简短的中文回答，第一句就直接回答问题，不要加「结论：」这类开头。页面按纯文字显示：不要用星号、井号、反引号这类排版记号；可以分行，可以用「1. 2. 3.」编号。"""

_FORMAT = """只输出一个 JSON 对象，不要输出别的内容：
{"say": "给使用者的话", "calls": [{"tool": "工具名", "args": {"参数名": "值"}}], "cannot": false}
- 需要看数据：在 calls 里写要用的工具，一次最多 3 个，这时 say 可以留空。
- 已经可以回答：calls 留空，在 say 里回答。
- 使用者要的事你做不到：calls 留空，在 say 里如实说明，cannot 写 true。"""

_KIND_NAMES = {"text": "文字", "int": "整数", "project": "登记过的项目名"}


def _tool_lines():
    out = []
    for t in chattools.describe():
        if t["writes"]:
            continue
        ps = []
        for p in t["params"]:
            kind = "只能是 " + " / ".join(str(c) for c in p.get("choices") or []) if p["kind"] == "choice" else _KIND_NAMES[p["kind"]]
            ps.append(f"{p['name']}（{p['label']}，{kind}，{'必填' if p.get('required') else '可选'}）")
        out.append(f"- {t['name']}（{t['label']}）：{t['desc']}" + ("　参数：" + "；".join(ps) if ps else "　没有参数"))
    return "\n".join(out)


def _result_text(c):
    head = f"工具 {c['tool']}（参数 {json.dumps(c.get('args') or {}, ensure_ascii=False, sort_keys=True)}）"
    if not c.get("ok"):
        return f"{head}没有执行：{c.get('msg') or '原因不明'}"
    lines = "\n".join(json.dumps(i, ensure_ascii=False, sort_keys=True) for i in c.get("items") or [])
    block = material.wrap("面板数据", lines)
    note = f"（{c['note']}）" if c.get("note") else ""
    if block:
        return f"{head}的结果{note}：\n{block}"
    return f"{head}已经执行：{c['note']}。" if c.get("note") else f"{head}的结果：没有条目。"


def build_prompt(rec, turn, extra=""):
    """组这一轮交给模型的提示词。turn 是正在处理的这一轮（已经执行过的工具在 turn["calls"] 里）。"""
    keep = int(conf.get("chat.history_turns"))
    past = [t for t in rec["turns"] if t is not turn and t["n"] < turn["n"]][-keep:]
    hist = []
    for t in past:
        hist.append("使用者：" + t["user"])
        used = "、".join(dict.fromkeys(c["label"] or c["tool"] for c in t.get("calls") or [] if c.get("ok")))
        hist.append("助手：" + (t.get("say") or "（没有回话）") + (f"（用过的工具：{used}）" if used else ""))
    projects = _projects()
    parts = [_ROLE, material.brief(), "## 你能用的工具\n" + _tool_lines(),
             "## 项目\n登记过的项目：" + ("、".join(projects) if projects else "还没有") +
             "\n使用者现在选的项目：" + (rec.get("project") or "没有选"),
             "## 前面的对话\n" + ("\n".join(hist) if hist else "（这是第一句）"),
             "## 使用者这一句\n" + turn["user"]]
    if turn.get("calls"):
        parts.append("## 这一句里你已经拿到的工具结果\n" + "\n\n".join(_result_text(c) for c in turn["calls"]))
    if extra:
        parts.append(extra)
    parts.append("## 输出格式\n" + _FORMAT)
    return "\n\n".join(parts)


# ---------- 对话记录 ----------

def _path(cid):
    return store.path(DIR_NAME, cid + ".json")


def get(cid):
    if not isinstance(cid, str) or not _ID_RE.match(cid):
        return None
    rec = store.load_json(_path(cid), None)
    return rec if isinstance(rec, dict) and rec.get("id") == cid and isinstance(rec.get("turns"), list) else None


def _save(rec):
    rec["updated"] = time.time()
    store.save_json(_path(rec["id"]), rec)
    return rec


def _ids():
    try:
        return sorted((n[:-5] for n in os.listdir(store.path(DIR_NAME)) if n.endswith(".json") and _ID_RE.match(n[:-5])),
                      reverse=True)
    except OSError:
        return []


def list_all():
    out = []
    for cid in _ids()[:KEEP]:
        rec = get(cid)
        if rec:
            first = rec["turns"][0]["user"] if rec["turns"] else ""
            out.append({"id": cid, "title": first[:30], "updated": rec.get("updated") or 0, "cost": rec.get("cost") or 0,
                        "turns": len(rec["turns"]), "state": rec.get("state") or "idle", "project": rec.get("project") or ""})
    return out


def _prune():
    for cid in _ids()[KEEP:]:
        try:
            os.remove(_path(cid))
        except OSError:
            pass


def _new(project, now):
    cid = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + secrets.token_hex(2)
    return {"id": cid, "created": now, "updated": now, "project": project, "state": "idle", "cost": 0.0, "turns": []}


def view(rec):
    return dict(rec, limits=limits()) if rec else None


# ---------- 一轮 ----------

def begin(cid, text, project, now=None):
    """收下使用者的一句话：检查、记进对话、把状态标成处理中。返回 (对话记录, 不能继续的原因)。
    原因不是空的时候，这句话没有记进去。"""
    if not enabled():
        return None, OFF_MSG
    text = str(text or "").strip()[:TEXT_LEN]
    if not text:
        return None, "还没有说要问什么"
    project = str(project or "").strip()
    project = project if project in _projects() else ""
    now = now if now is not None else time.time()
    with _mu:
        rec = get(cid) if cid else None
        if cid and not rec:
            return None, "没有这次对话，可能已经被清掉了。新开一次再问"
        if rec and rec.get("state") == "busy":
            return rec, BUSY_MSG
        if rec and len(rec["turns"]) >= conf.get("chat.max_turns"):
            return rec, "这次对话的轮数到上限了，新开一次再问"
        if rec and (rec.get("cost") or 0) >= conf.get("chat.cost_limit"):
            return rec, "这次对话的花费到上限了，新开一次再问"
        fresh = rec is None
        rec = rec or _new(project, now)
        rec["project"] = project
        rec["state"] = "busy"
        rec["turns"].append({"n": len(rec["turns"]) + 1, "ts": now, "user": text, "kind": "chat", "say": "", "op": "",
                             "calls": [], "cost": 0.0, "cannot": False})
        _save(rec)
        if fresh:
            _prune()
    return rec, ""


def _quick_op(text, project):
    """很短的一句话、而且就是某个标准操作的叫法：不调模型。问句里碰巧带着叫法的不算。"""
    try:
        import command
        if not command.enabled():
            return None
    except Exception as ex:
        extend.note_error("chat:command", ex)
        return None
    decl, word = opcatalog.match(text, project)
    if not decl:
        return None
    rest = _PUNCT.sub("", text.lower().replace(word.lower(), "", 1))
    return decl if len(rest) <= conf.get("chat.quick_extra") else None


def _run_calls(turn, calls, budget):
    env = {"max_items": conf.get("chat.max_items")}
    for c in calls:
        done = len(turn["calls"])
        if done >= budget:
            got = {"tool": c["tool"], "label": (chattools.TOOLS.get(c["tool"]) or {}).get("label", ""), "ok": False,
                   "msg": "这一句的工具次数用完了", "items": [], "note": ""}
        else:
            got = chattools.call(c["tool"], c["args"], env)
        turn["calls"].append({"tool": got["tool"], "label": got["label"], "args": c["args"], "ok": got["ok"], "msg": got["msg"],
                              "count": len(got["items"]), "items": got["items"], "note": got["note"]})


def _answer(rec, turn, deps):
    model = _model(deps)
    if model is None:
        turn["kind"], turn["say"] = "error", "模型还没有接上，这句话没有处理。"
        return
    rounds, budget, limit = conf.get("chat.max_rounds"), conf.get("chat.max_calls_per_turn"), conf.get("chat.cost_limit")
    for i in range(rounds):
        last = i == rounds - 1
        spent = len(turn["calls"]) >= budget
        extra = "## 注意\n这一句不能再用工具了，请直接回答。" if (last or spent) and turn["calls"] else ""
        try:
            got = model(build_prompt(rec, turn, extra))
            if not isinstance(got, (tuple, list)) or len(got) < 2:
                raise TypeError("模型入口返回的不是 (成不成, 文本, 花费)")
            ok, text, cost = bool(got[0]), got[1], got[2] if len(got) > 2 else 0
        except Exception as ex:
            extend.note_error("chat:model", ex)
            ok, text, cost = False, "调用模型时出错", 0
        try:
            cost = max(0.0, float(cost or 0))
        except (TypeError, ValueError):
            cost = 0.0
        turn["cost"] = round(turn["cost"] + cost, 4)
        rec["cost"] = round((rec.get("cost") or 0) + cost, 4)
        if not ok:
            turn["kind"], turn["say"] = "error", "模型没有答上来：" + str(text or "原因不明")[:300]
            return
        p = parse(text)
        turn["say"], turn["cannot"] = p["say"], p["cannot"]
        if not p["calls"]:
            return
        if last:
            turn["say"] = (turn["say"] + "\n" if turn["say"] else "") + "（这一句查的次数到上限了，上面是已经查到的。）"
            return
        if rec["cost"] >= limit:
            turn["say"] = (turn["say"] + "\n" if turn["say"] else "") + "（这次对话的花费到上限了，没有继续查。）"
            return
        _run_calls(turn, p["calls"], budget)
        _save(rec)                       # 页面定时来取进展：查到哪一步了看得见


def work(cid, deps=None):
    """处理 begin() 记下的那一句。做完把状态改回空闲。"""
    with _mu:
        rec = get(cid)
    if not rec or rec.get("state") != "busy" or not rec["turns"]:
        return rec
    turn = rec["turns"][-1]
    try:
        decl = _quick_op(turn["user"], rec.get("project") or "")
        if decl:
            turn["kind"], turn["op"] = "op", decl["name"]
            turn["say"] = f"这是标准操作「{decl['name']}」。在对话里直接执行还没有做，可以到指令页执行。"
        else:
            _answer(rec, turn, deps if deps is not None else DEPS)
            if turn["cannot"]:
                try:
                    import ladder                 # 记一笔即兴指令：同类的攒多了会建议做成标准操作
                    ladder.note_adhoc(rec.get("project") or "", turn["user"])
                except Exception as ex:
                    extend.note_error("chat:adhoc", ex)
    except Exception as ex:
        extend.note_error("chat:work", ex)
        turn["kind"], turn["say"] = "error", "处理这句话时出错了，详情见后台的错误记录。"
    finally:
        rec["state"] = "idle"
        with _mu:
            _save(rec)
    return rec


def turn(cid, text, project, deps=None, now=None):
    """说一句话并等它处理完（测试和不需要后台线程的调用用）。返回 (对话记录, 不能继续的原因)。"""
    rec, err = begin(cid, text, project, now)
    if err:
        return rec, err
    return work(rec["id"], deps), ""


def recover():
    """后台重启以后：上次停在处理中的对话，那一句不会再有结果了，如实标出来。"""
    n = 0
    for cid in _ids():
        rec = get(cid)
        if rec and rec.get("state") == "busy":
            if rec["turns"]:
                rec["turns"][-1].update(kind="error", say="处理到一半后台重启了，这句话没有答完。请再问一次。")
            rec["state"] = "idle"
            _save(rec)
            n += 1
    return n


extend.on_start(recover)


# ---------- 接口 ----------

def _off():
    return 200, {"ok": False, "enabled": False, "msg": OFF_MSG}


def _spawn(fn):
    threading.Thread(target=fn, daemon=True, name="x-chat").start()


@extend.route("POST", "/api/x/chat/send")
def api_send(query, body):
    if not enabled():
        return _off()
    rec, err = begin(str(body.get("id") or ""), body.get("text"), body.get("project"))
    if err:
        return 200, {"ok": False, "enabled": True, "msg": err, "chat": view(rec)}
    cid = rec["id"]
    _spawn(lambda: work(cid))
    return 200, {"ok": True, "enabled": True, "chat": view(rec)}


@extend.route("GET", "/api/x/chat/get")
def api_get(query, body):
    if not enabled():
        return _off()
    rec = get(str(query.get("id") or ""))
    return 200, ({"ok": True, "enabled": True, "chat": view(rec)} if rec else {"ok": False, "enabled": True, "msg": "没有这次对话"})


@extend.route("GET", "/api/x/chat/list")
def api_list(query, body):
    if not enabled():
        return _off()
    return 200, {"ok": True, "enabled": True, "chats": list_all(), "projects": _projects(), "limits": limits(),
                 "model_ready": model_ready()}


@extend.route("GET", "/api/x/chat/tools")
def api_tools(query, body):
    if not enabled():
        return _off()
    return 200, {"ok": True, "enabled": True, "tools": chattools.describe(), "limits": limits()}
