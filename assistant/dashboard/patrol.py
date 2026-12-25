"""巡检：把一个项目看板上的工单全拉下来，逐张给出「归谁」的建议，汇成一张分发表；使用者确认后逐张执行。

这是第一段：机制都在这里，默认关。所有对外的动作（查工单、模型评估、改派、评论、排进任务队列、记成等待）
都经 deps 注入；没注入的，除了查询以外都是「没有接上」，返回失败并说明。也就是说这一段不会写任何共享系统。

- start()   建一条巡检记录，后台跑拉取和评估；
- run()     同步地跑完拉取和评估，可以接着上次没做完的地方做；
- edit() / rejudge()   使用者改一张的建议 / 单独重评一张；
- confirm() 确认并执行。写共享系统的动作只在这里发生，也就是只在使用者确认以后；
- get() / latest() / list_all()   读记录。

记录存在数据目录 patrols/<编号>.json，格式见开工计划 4.2 节。
"""
import calendar
import datetime
import os
import re
import secrets
import threading
import time

import archive
import conf
import extend
import oplog
import store

DIR_NAME = "patrols"
PAGE = 50                   # 一次查询取多少张
STALE_S = 600               # 一条记录停在进行中的状态超过这么久没动，就当它已经中断
LIST_KEEP = 50              # 列表最多给出最近多少次
TITLE_LEN, BODY_LEN, WHY_LEN = 300, 1500, 300

VERDICTS = ("mine_auto", "mine_manual", "handoff", "blocked", "skip", "unjudged")
ACTIONABLE = ("handoff", "mine_auto", "blocked")        # 确认以后会执行的；其余的只是给使用者看
SIZES = ("s", "m", "l", "")
BUSY = ("pulling", "judging", "running")
NAMES = {"mine_auto": "我做，助手可以直接做", "mine_manual": "我做，要本人来", "handoff": "转给别人",
         "blocked": "卡住，先记成等待", "skip": "不用管", "unjudged": "还没评估"}
OFF_MSG = "巡检没有开启"
_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
_SPLIT = re.compile(r"[,，、;；\n]+")
_TIME_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?)?$")

_mu = threading.RLock()     # 读改写一条记录
_busy = set()               # 正在跑拉取、评估或执行的巡检编号


def _at_least(n):
    return lambda v: "" if v >= n else f"不能小于 {n}"


def _between(lo, hi):
    return lambda v: "" if lo <= v <= hi else f"要在 {lo} 到 {hi} 之间"


def register():
    conf.define("patrol.enabled", False, scope="personal", label="巡检",
                help="把一个项目看板上的工单全拉下来，逐张给出归谁的建议，确认后再执行；关着时不查也不写。")
    conf.define("patrol.budget", 1.0, scope="personal", label="一次巡检的评估花费上限（美元）", check=_at_least(0),
                help="模型评估花到这个数就停，没评估的标成还没评估。填 0 表示只用不花钱的规则。")
    conf.define("patrol.batch", 10, scope="personal", label="一批交给模型几张", check=_between(1, 50))
    conf.define("patrol.max_tickets", 300, scope="personal", label="一次最多拉多少张", check=_between(1, 2000),
                help="超过的不拉，并在记录里写明没拉全。")
    conf.define("patrol.fresh_days", 3, scope="personal", label="别人正在做的判断天数", check=_at_least(0),
                help="经办人是别人、而且这么多天内更新过的工单，算别人正在做，不用管。填 0 表示不用这一条。")


register()


def enabled():
    return bool(conf.get("patrol.enabled"))


# ---------- 记录 ----------

def _path(pid):
    return store.path(DIR_NAME, pid + ".json")


def _valid_id(pid):
    return isinstance(pid, str) and bool(_ID_RE.match(pid))


def get(pid):
    if not _valid_id(pid):
        return None
    rec = store.load_json(_path(pid), None)
    return rec if isinstance(rec, dict) and rec.get("id") == pid else None


def _save(rec):
    rec["updated_ts"] = time.time()
    store.save_json(_path(rec["id"]), rec)
    return rec


def list_all():
    folder = store.path(DIR_NAME)
    try:
        names = sorted((n[:-5] for n in os.listdir(folder) if n.endswith(".json") and _valid_id(n[:-5])), reverse=True)
    except OSError:
        return []
    return [r for r in (get(n) for n in names[:LIST_KEEP]) if r]


def latest(project):
    for rec in list_all():
        if rec.get("project") == project:
            return rec
    return None


def _alive(rec):
    """这条记录是不是还在跑：本进程里登记着，或者停在进行中的状态还没超过过期时间"""
    if rec.get("status") not in BUSY:
        return False
    return rec["id"] in _busy or time.time() - float(rec.get("updated_ts") or 0) < STALE_S


def counts(rec):
    out = dict.fromkeys(VERDICTS, 0)
    for t in rec.get("tickets") or []:
        out[t.get("verdict") if t.get("verdict") in out else "unjudged"] += 1
    return out


def summary(rec):
    done = [t for t in rec.get("tickets") or [] if t.get("result")]
    return {"id": rec["id"], "project": rec.get("project") or "", "status": rec.get("status") or "",
            "created_ts": rec.get("created_ts"), "updated_ts": rec.get("updated_ts"), "error": rec.get("error") or "",
            "warn": rec.get("warn") or "", "truncated": bool(rec.get("truncated")), "cost": rec.get("cost") or 0,
            "total": len(rec.get("tickets") or []), "counts": counts(rec),
            "executed": len(done), "failed": sum(1 for t in done if not t["result"].get("ok"))}


def view(rec):
    """给页面看的一份：不带工单正文"""
    out = dict(summary(rec), query=rec.get("query") or "", names=NAMES, actionable=list(ACTIONABLE))
    out["tickets"] = [{k: v for k, v in t.items() if k not in ("body", "steps")} for t in rec.get("tickets") or []]
    return out


# ---------- 没注入时用什么 ----------

def _not_wired(what):
    def fn(*a, **k):
        return False, f"{what}还没有接上，这一张没有执行"
    return fn


def _default_search(jql, start, limit):
    if not extend.CTX.has("patrol_search"):
        raise RuntimeError("查工单的函数还没有接上")
    return extend.CTX.patrol_search(jql, start, limit)


def _default_judge(project, tickets, context):
    return [], 0.0


def _default_me():
    try:
        return [str(n or "").strip() for n in (extend.CTX.me_jira() or []) if str(n or "").strip()]
    except Exception as ex:
        extend.note_error("patrol:me", ex)
        return []


_DEFAULTS = {"search": _default_search, "judge": _default_judge, "me": _default_me,
             "reassign": _not_wired("改派"), "comment": _not_wired("评论"),
             "queue": _not_wired("排进任务队列"), "wait": _not_wired("记成等待")}


def _dep(deps, name):
    fn = (deps or {}).get(name)
    return fn if callable(fn) else _DEFAULTS[name]


# ---------- 小工具 ----------

def _text(v, n):
    return str(v if v is not None else "").strip()[:n]


def _ts(v):
    """工单的更新时间转成时间戳；认不出返回 None。不带时区的按本机时间算。"""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) / 1000 if v > 1e11 else float(v)
    m = _TIME_RE.match(str(v or "").strip())
    if not m:
        return None
    y, mo, d, h, mi, sec, tz = m.groups()
    try:
        naive = datetime.datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(sec or 0))
        if not tz:
            return time.mktime(naive.timetuple())
        off = 0 if tz == "Z" else (1 if tz[0] == "+" else -1) * (int(tz[1:3]) * 3600 + int(tz[-2:]) * 60)
        return calendar.timegm(naive.timetuple()) - off
    except (ValueError, OverflowError):
        return None


def _norm(t):
    """查询结果里的一张工单 -> 记录里的一张"""
    return {"key": _text(t.get("key"), 40).upper(), "title": _text(t.get("title") or t.get("summary"), TITLE_LEN),
            "status": _text(t.get("status"), 60), "assignee": _text(t.get("assignee"), 80),
            "reporter": _text(t.get("reporter"), 80), "priority": _text(t.get("priority"), 40),
            "updated": t.get("updated") if isinstance(t.get("updated"), (int, float)) else _text(t.get("updated"), 40),
            "body": _text(t.get("body") or t.get("description"), BODY_LEN),
            "verdict": "unjudged", "to": "", "why": "", "size": "", "by": "", "result": None}


def _is_me(name, me):
    n = str(name or "").strip().lower()
    return bool(n) and n in {str(m).strip().lower() for m in me}


def _words(text):
    return [w.strip() for w in _SPLIT.split(str(text or "")) if w.strip()]


def _my_role():
    """本人的工种：分工原则按它取。取不到就当作未知（用通用的那几条）。"""
    try:
        import workprofile          # 放在函数里：它带着一串别的模块，巡检关着时不必加载
        return workprofile.my_role()
    except Exception as ex:
        extend.note_error("patrol:role", ex)
        return ""


def _context(project):
    """评估要用的项目档案"""
    return {"accepts": conf.get("role.accepts", project=project) or "",
            "declines": conf.get("role.declines", project=project) or "",
            "handoff": [str(p).strip() for p in (conf.get("people.handoff", project=project) or []) if str(p).strip()],
            "principles": archive.principles(_my_role())}


# ---------- 拉取 ----------

def _pull(rec, deps):
    search, limit_all = _dep(deps, "search"), conf.get("patrol.max_tickets")
    seen, out, total, start, hit_limit = set(), [], None, 0, False
    for _ in range(limit_all // PAGE + 2):                  # 页数有上限：查询函数不守约也不会转个没完
        want = min(PAGE, limit_all - len(out))
        if want <= 0:
            hit_limit = True
            break
        got = search(rec["query"], start, want)
        page, total = (got if isinstance(got, tuple) and len(got) == 2 else (got, None))
        page = [t for t in (page or []) if isinstance(t, dict)]
        if not page:
            break
        start += len(page)
        for t in page:
            n = _norm(t)
            if n["key"] and n["key"] not in seen:
                seen.add(n["key"])
                out.append(n)
        if len(page) < want or (isinstance(total, int) and start >= total):
            break
    rec["tickets"] = out[:limit_all]
    rec["total_found"] = total if isinstance(total, int) else len(out)
    # 查询函数给了总数就按总数算；没给，拉满上限时当作可能没拉全
    rec["truncated"] = total > len(rec["tickets"]) if isinstance(total, int) else (hit_limit or len(out) > limit_all)
    rec["pulled"] = True


# ---------- 评估 ----------

def rule_verdict(t, ctx, me, now=None):
    """不花钱的规则，按顺序，命中就定。都没命中返回 None。"""
    status = str(t.get("status") or "").strip().lower()
    if status and status in ctx["finished"]:
        return {"verdict": "skip", "why": f"状态已经是「{t['status']}」"}
    text = (str(t.get("title") or "") + "\n" + str(t.get("body") or "")).lower()
    for w in _words(ctx.get("declines")):
        if w.lower() in text:
            people = ctx.get("handoff") or []
            return {"verdict": "handoff", "to": people[0] if len(people) == 1 else "",
                    "why": f"命中了「不归我」里写的：{w}"}
    days = ctx.get("fresh_days") or 0
    if days and t.get("assignee") and me and not _is_me(t["assignee"], me):
        ts = _ts(t.get("updated"))
        if ts is not None and 0 <= (now or time.time()) - ts < days * 86400:
            return {"verdict": "skip", "why": f"经办人是别人，{days} 天内更新过，算别人正在做"}
    return None


def _apply_rule(t, ctx, me, now=None):
    hit = rule_verdict(t, ctx, me, now)
    if not hit:
        return False
    t.update(verdict=hit["verdict"], to=hit.get("to", ""), why=hit["why"], size="", by="rule")
    return True


def _apply_suggestion(t, s, ctx):
    """模型给的一条建议写到工单上。建议是模型的输出，不合规的一律不采纳。"""
    verdict = str(s.get("verdict") or "")
    if verdict not in VERDICTS or verdict == "unjudged":
        t.update(verdict="unjudged", to="", why="模型给的建议认不出，没有采纳", size="", by="")
        return
    to = _text(s.get("to"), 80) if verdict == "handoff" else ""
    people = ctx.get("handoff") or []
    if to and people and to not in people:
        to = ""                                              # 不在可以转交的人里：留空，等使用者选
    size = str(s.get("size") or "")
    t.update(verdict=verdict, to=to, why=_text(s.get("why"), WHY_LEN), size=size if size in SIZES else "", by="model")


def _judge_ctx(project):
    ctx = _context(project)
    ctx["finished"] = (archive.LazySet("jira.status.resolved", "jira.status.done_extra", "jira.status.closed")).values()
    ctx["fresh_days"] = conf.get("patrol.fresh_days")
    return ctx


def _model_pass(rec, todo, ctx, deps):
    """把 todo 里的工单分批交给模型评估。到花费上限就停；出错就停，不接着烧钱。"""
    judge, budget, size = _dep(deps, "judge"), float(conf.get("patrol.budget")), conf.get("patrol.batch")
    context = {k: ctx[k] for k in ("accepts", "declines", "handoff", "principles")}
    for i in range(0, len(todo), size):
        batch = todo[i:i + size]
        if float(rec.get("cost") or 0) >= budget:
            for t in todo[i:]:
                t.update(verdict="unjudged", by="", why="到了评估花费上限，这一张没有评估")
            rec["warn"] = "到了评估花费上限，有工单没有评估"
            break
        try:
            got = judge(rec["project"], [{k: t[k] for k in ("key", "title", "status", "assignee", "reporter", "priority",
                                                             "updated", "body")} for t in batch], context)
            suggestions, cost = got if isinstance(got, tuple) and len(got) == 2 else (got, 0)
        except Exception as ex:
            extend.note_error("patrol:judge", ex)
            for t in todo[i:]:
                t.update(verdict="unjudged", by="", why="模型评估出错，这一张没有评估")
            rec["warn"] = f"模型评估出错：{ex!r}"[:200]
            break
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost > 0:
            rec["cost"] = round(float(rec.get("cost") or 0) + float(cost), 4)
        by_key = {str(s.get("key") or "").strip().upper(): s for s in (suggestions or []) if isinstance(s, dict)}
        for t in batch:
            s = by_key.get(t["key"])
            if s is None:
                t.update(verdict="unjudged", by="", why="没有得到评估结果")
            else:
                _apply_suggestion(t, s, ctx)
        _save(rec)


def _judge(rec, deps):
    ctx, me = _judge_ctx(rec["project"]), _dep(deps, "me")() or []
    rec["warn"] = ""
    todo = []
    for t in rec["tickets"]:
        if t.get("by"):                                     # 评估过的（规则、模型、使用者改的）不重评
            continue
        if not _apply_rule(t, ctx, me):
            todo.append(t)
    _save(rec)
    _model_pass(rec, todo, ctx, deps)


def run(pid, deps=None):
    """同步地跑完拉取和评估。每一步结束都落盘；中途出错把状态置成 failed 并写明原因。
    对同一条记录再调一次，从没做完的那一步接着做。返回 (ok, msg)。"""
    with _mu:
        rec = get(pid)
        if not rec:
            return False, "没有这次巡检"
        if rec["status"] in ("running", "done"):
            return False, "这次巡检已经确认执行，不能再评估"
        if pid in _busy:
            return False, "这次巡检正在进行"
        _busy.add(pid)
    try:
        rec["error"] = ""
        if not rec.get("pulled"):
            rec["status"] = "pulling"
            _save(rec)
            _pull(rec, deps)
        rec["status"] = "judging"
        _save(rec)
        _judge(rec, deps)
        rec["status"] = "ready"
        _save(rec)
        return True, "评估完了"
    except Exception as ex:
        extend.note_error("patrol:run", ex)
        rec["status"], rec["error"] = "failed", (str(ex) if isinstance(ex, RuntimeError) else repr(ex))[:300]
        _save(rec)
        return False, rec["error"]
    finally:
        _busy.discard(pid)


def start(project, deps=None, background=True):
    """建一条巡检记录并开始拉取和评估。返回 (ok, msg, 编号)。"""
    if not enabled():
        return False, OFF_MSG, ""
    project = str(project or "").strip()
    query = str(conf.get("board.query", project=project) or "").strip() if project else ""
    if not query:
        return False, "这个项目还没有填巡检用的工单查询条件", ""
    with _mu:
        for old in list_all():
            if old.get("project") != project or old.get("status") not in BUSY:
                continue
            if _alive(old):
                return False, "这个项目有一次巡检还没结束", old["id"]
            if old["status"] != "running":                  # 上次拉取或评估中断了：标成失败，可以接着做，也不挡新的
                old["status"], old["error"] = "failed", "上次中断了，没有做完"
                _save(old)
        now = time.time()
        pid = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + secrets.token_hex(2)
        rec = {"id": pid, "project": project, "created_ts": now, "updated_ts": now, "status": "pulling", "error": "",
               "warn": "", "query": query, "truncated": False, "cost": 0.0, "pulled": False, "tickets": []}
        _save(rec)
    if background:
        threading.Thread(target=run, args=(pid, deps), name="patrol-" + pid, daemon=True).start()
    return True, "开始巡检", pid


# ---------- 改建议、重评 ----------

def _ready(pid):
    rec = get(pid)
    if not rec:
        return None, "没有这次巡检"
    if rec["status"] != "ready" or pid in _busy:
        return None, "只有评估完、还没确认的巡检能改"
    return rec, ""


def _ticket(rec, key):
    key = str(key or "").strip().upper()
    return next((t for t in rec["tickets"] if t["key"] == key), None)


def edit(pid, key, verdict, to="", why=""):
    """使用者改一张的建议。"""
    with _mu:
        rec, msg = _ready(pid)
        if not rec:
            return False, msg
        t = _ticket(rec, key)
        if not t:
            return False, "这次巡检里没有这张工单"
        if verdict not in VERDICTS or verdict == "unjudged":
            return False, "不认识的建议"
        t.update(verdict=verdict, to=_text(to, 80) if verdict == "handoff" else "",
                 why=_text(why, WHY_LEN) or t.get("why") or "", by="user")
        _save(rec)
        return True, "已改"


def rejudge(pid, key, deps=None):
    """单独重评一张：先过规则，没命中再交给模型。"""
    with _mu:
        rec, msg = _ready(pid)
        if not rec:
            return False, msg
        t = _ticket(rec, key)
        if not t:
            return False, "这次巡检里没有这张工单"
        _busy.add(pid)
    try:
        ctx = _judge_ctx(rec["project"])
        t.update(verdict="unjudged", to="", why="", size="", by="")
        if not _apply_rule(t, ctx, _dep(deps, "me")() or []):
            _model_pass(rec, [t], ctx, deps)
        _save(rec)
        return True, NAMES[t["verdict"]]
    except Exception as ex:
        extend.note_error("patrol:rejudge", ex)
        return False, f"重评出错：{ex!r}"[:300]
    finally:
        _busy.discard(pid)


# ---------- 执行 ----------

def _log(ev, t, rec, op, **more):
    try:
        oplog.record(ev, oplog.item_key("ticket", t["key"]), project=rec["project"], op=op, title=t.get("title"),
                     src="button", who="assistant", rung=3, refs={"ticket": [t["key"]]}, **more)
    except Exception as ex:
        extend.note_error("patrol:oplog", ex)


def _call(fn, *args):
    got = fn(*args)
    if isinstance(got, tuple) and len(got) == 2:
        return bool(got[0]), str(got[1] or "")
    return bool(got), ""


def _do_handoff(t, rec, deps):
    if not t.get("to"):
        return False, "没有填转给谁，这一张没有执行"
    steps = t.setdefault("steps", {})
    if not steps.get("commented"):                          # 评论只发一次：上次评论成功、改派失败的，这次不再评论
        ok, msg = _call(_dep(deps, "comment"), t["key"], t.get("why") or "")
        if not ok:
            return False, "评论没有发出去，所以没有改派：" + msg
        steps["commented"] = True
    ok, msg = _call(_dep(deps, "reassign"), t["key"], t["to"])
    if not ok:
        return False, "改派失败：" + msg
    _log("act", t, rec, "patrol.handoff", note="转给 " + t["to"])
    _log("close", t, rec, "patrol.handoff", end="done", outcome="handed_off")
    return True, "已转给 " + t["to"]


def _do_queue(t, rec, deps):
    me = _dep(deps, "me")() or []
    steps = t.setdefault("steps", {})
    if not _is_me(t.get("assignee"), me) and not steps.get("reassigned"):
        if not me:
            return False, "不知道本人在工单系统里的名字，没法先改派给自己，这一张没有排队"
        ok, msg = _call(_dep(deps, "reassign"), t["key"], me[0])
        if not ok:
            return False, "改派给自己失败，所以没有排队：" + msg
        steps["reassigned"] = True
    ok, msg = _call(_dep(deps, "queue"), {k: v for k, v in t.items() if k not in ("result", "steps")}, rec["id"])
    if not ok:
        return False, "排进任务队列失败：" + msg
    _log("open", t, rec, "patrol.queue")
    return True, msg or "已排进任务队列"


def _do_wait(t, rec, deps):
    ok, msg = _call(_dep(deps, "wait"), {k: v for k, v in t.items() if k not in ("result", "steps")}, t.get("why") or "")
    if not ok:
        return False, "记成等待失败：" + msg
    _log("act", t, rec, "patrol.wait", note=t.get("why"))
    return True, msg or "已记成等待"


_DO = {"handoff": _do_handoff, "mine_auto": _do_queue, "blocked": _do_wait}


def _execute(rec, keys, deps):
    pid = rec["id"]
    try:
        for t in rec["tickets"]:
            if t["key"] not in keys or t.get("verdict") not in _DO or (t.get("result") or {}).get("ok"):
                continue
            try:
                ok, msg = _DO[t["verdict"]](t, rec, deps)
            except Exception as ex:                          # 一张出错不影响后面的
                extend.note_error("patrol:execute", ex)
                ok, msg = False, f"执行出错：{ex!r}"
            t["result"] = {"ok": bool(ok), "msg": str(msg)[:300], "ts": time.time()}
            _save(rec)
        rec["status"] = "done"
        _save(rec)
    finally:
        _busy.discard(pid)


def confirm(pid, keys=None, deps=None, background=False):
    """确认并执行。keys 不给是全部。只执行转给别人、助手可以直接做、卡住这三类；已经成功的不重做。
    返回 (ok, msg)。"""
    if not enabled():
        return False, OFF_MSG
    with _mu:
        rec = get(pid)
        if not rec:
            return False, "没有这次巡检"
        if pid in _busy or (rec["status"] == "running" and _alive(rec)):
            return False, "这次巡检正在进行"
        if rec["status"] not in ("ready", "running", "done"):
            return False, "这次巡检还没有评估完"
        want = {str(k or "").strip().upper() for k in keys} if keys is not None else {t["key"] for t in rec["tickets"]}
        todo = [t for t in rec["tickets"] if t["key"] in want and t.get("verdict") in _DO
                and not (t.get("result") or {}).get("ok")]
        if not todo:
            return False, "没有要执行的"
        _busy.add(pid)
        rec["status"] = "running"
        _save(rec)
    if background:
        threading.Thread(target=_execute, args=(rec, want, deps), name="patrol-run-" + pid, daemon=True).start()
        return True, f"开始执行 {len(todo)} 张"
    _execute(rec, want, deps)
    fine = sum(1 for t in todo if (t.get("result") or {}).get("ok"))
    return True, f"执行了 {len(todo)} 张，成功 {fine} 张"


# ---------- 接口 ----------

def _off():
    return 200, {"ok": False, "enabled": False, "msg": OFF_MSG}


def _projects():
    out = []
    for name in extend.CTX.my_projects() or []:
        name = str(name or "").strip()
        if name and str(conf.get("board.query", project=name) or "").strip():
            out.append(name)
    return out


@extend.route("GET", "/api/x/patrol/list")
def api_list(query, body):
    if not enabled():
        return _off()
    return 200, {"ok": True, "enabled": True, "projects": _projects(), "items": [summary(r) for r in list_all()]}


@extend.route("GET", "/api/x/patrol/get")
def api_get(query, body):
    if not enabled():
        return _off()
    pid, project = str(query.get("id") or ""), str(query.get("project") or "").strip()
    rec = get(pid) if pid else (latest(project) if project else None)
    if not rec:
        return 200, {"ok": False, "enabled": True, "msg": "没有这次巡检"}
    return 200, {"ok": True, "enabled": True, "patrol": view(rec)}


@extend.route("POST", "/api/x/patrol/start")
def api_start(query, body):
    ok, msg, pid = start(body.get("project"))
    return 200, {"ok": ok, "msg": msg, "id": pid, "enabled": enabled()}


@extend.route("POST", "/api/x/patrol/edit")
def api_edit(query, body):
    if not enabled():
        return _off()
    ok, msg = edit(str(body.get("id") or ""), body.get("key"), str(body.get("verdict") or ""),
                   to=body.get("to") or "", why=body.get("why") or "")
    return 200, {"ok": ok, "msg": msg}


@extend.route("POST", "/api/x/patrol/rejudge")
def api_rejudge(query, body):
    if not enabled():
        return _off()
    ok, msg = rejudge(str(body.get("id") or ""), body.get("key"))
    return 200, {"ok": ok, "msg": msg}


@extend.route("POST", "/api/x/patrol/confirm")
def api_confirm(query, body):
    if not enabled():
        return _off()
    keys = body.get("keys")
    ok, msg = confirm(str(body.get("id") or ""), keys if isinstance(keys, list) else None, background=True)
    return 200, {"ok": ok, "msg": msg}
