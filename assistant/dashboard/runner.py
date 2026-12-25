"""步骤执行器：把一个标准操作（或几个操作拼成的计划）一步一步做完，每一步的状态都落盘。

- 执行器的种类写死在这里，每种一个函数；声明只能按名字引用。
- 真正对外的动作（触发构建、工单、消息、运行命令、交给模型）都经 deps 注入；没注入的是「没有接上」，返回失败。
- 永远确认的判断写死在 must_confirm() 里，是安全底线：声明把确认方式写成「不用确认」也绕不过去，项目只能追加不能减少。
- 一次运行存在数据目录 runs/<编号>.json。某一步失败就停在那里，等使用者选：重做、跳过、终止。
"""
import copy
import os
import re
import secrets
import threading
import time

import conf
import extend
import opcatalog
import oplog
import store

DIR_NAME = "runs"
LIST_KEEP = 30
FINAL = ("done", "cancelled")
SAFE_JOB_KIND = "daily"                         # 只有登记成日常的构建可以不逐次确认；发布、提审和没写性质的都要
WAIT_DEFAULT_MIN, WAIT_MAX_MIN = 60, 600
TICKET_ACTIONS = ("transition", "comment", "assign")
MSG_LEN = 300
PARAM_TEXT_MAX = 500
SRCS = ("text", "button")                       # 一次运行是从哪开始的：打字说的，还是页面上点的
_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")

_mu = threading.RLock()
_busy = set()


# ---------- 档案里的登记 ----------

def _job(project, name):
    jobs = conf.get("jenkins.jobs", project=project) or {}
    j = jobs.get(str(name or ""))
    return j if isinstance(j, dict) else None


def _cmd(project, name):
    cmds = conf.get("commands", project=project) or {}
    c = cmds.get(str(name or ""))
    return c if isinstance(c, dict) else None


def writes(step, project):
    """这一步会不会改东西。拿不准的算会。"""
    run, w = step["run"], step.get("with") or {}
    if run in ("jenkins_build", "ticket", "message"):
        return True
    if run == "command":
        c = _cmd(project, w.get("name"))
        return True if c is None else bool(c.get("writes", True))
    if run == "agent":
        return str(w.get("mode") or "") != "readonly"
    return False


def must_confirm(step, op_name, project):
    """这一步执行前是不是无论如何都要停下来等确认。要的话返回原因，不要返回空串。"""
    run, w = step["run"], step.get("with") or {}
    if run == "confirm":
        return str(w.get("text") or "这一步要你确认后再继续")
    if run == "jenkins_build":
        j = _job(project, w.get("job"))
        if j is None:
            return "档案里没有登记这个构建任务"
        if str(j.get("kind") or "") != SAFE_JOB_KIND:       # 没写、不认识的性质，和发布、提审一样对待
            return "发布、提审类的构建每次都要确认"
    if run == "message":
        return "对外发消息每次都要确认"
    if run == "ticket" and str(w.get("action") or "") == "assign":
        return "改派工单每次都要确认"
    if run == "command" and writes(step, project):
        return "会改东西的命令每次都要确认"
    if op_name and op_name in (conf.get("ops.always_confirm", project=project) or []):
        return "这个项目把这个操作列为每次都要确认"
    return ""


# ---------- 执行器 ----------

def _result(got):
    """注入的函数可以返回 (ok, msg)、(ok, msg, out) 或 {ok, msg, out, wait}，这里归成一种"""
    if isinstance(got, dict):
        return {"ok": bool(got.get("ok")), "msg": str(got.get("msg") or "")[:MSG_LEN],
                "out": got.get("out") if isinstance(got.get("out"), dict) else {}, "wait": bool(got.get("wait"))}
    if isinstance(got, tuple) and len(got) in (2, 3):
        return {"ok": bool(got[0]), "msg": str(got[1] or "")[:MSG_LEN],
                "out": got[2] if len(got) == 3 and isinstance(got[2], dict) else {}, "wait": False}
    return {"ok": bool(got), "msg": "", "out": {}, "wait": False}


def _fail(msg):
    return {"ok": False, "msg": msg, "out": {}, "wait": False}


def _dep(ctx, name, what):
    fn = (ctx.get("deps") or {}).get(name)
    return fn if callable(fn) else (lambda *a, **k: (False, f"{what}还没有接上，这一步没有执行"))


def param_problem(definition, value):
    """一个构建参数的值合不合档案里的定义。合规返回空串；没有定义时不查。"""
    if not isinstance(definition, dict):
        return ""
    kind = definition.get("type")
    if kind == "bool":
        return "" if isinstance(value, bool) else "要填是或否"
    if kind == "choice":
        opts = [str(c) for c in definition.get("choices") or []]
        return "" if isinstance(value, str) and value in opts else "只能是：" + "、".join(opts[:20])
    if kind == "text":
        return "" if isinstance(value, str) and len(value) <= PARAM_TEXT_MAX else f"要填文字，最多 {PARAM_TEXT_MAX} 个字"
    return "不能在这里改"


def _x_jenkins_build(w, ctx):
    j = _job(ctx["project"], w.get("job"))
    if j is None:
        return _fail("档案里没有登记这个构建任务，没有触发")
    params, extra = dict(j.get("params") or {}), w.get("params") if isinstance(w.get("params"), dict) else {}
    unknown = sorted(set(extra) - set(params))
    if unknown:                                             # 只能改登记过的参数，不能塞新的
        return _fail("这些参数档案里没有登记：" + "、".join(unknown))
    defs = j.get("param_defs") if isinstance(j.get("param_defs"), dict) else {}
    for name, value in extra.items():                       # 值也要对得上档案里的定义；没有定义的老登记不查
        why = param_problem(defs.get(name), value)
        if why:
            return _fail(f"参数「{name}」{why}，没有触发")
    params.update(extra)
    r = _result(_dep(ctx, "jenkins_build", "触发构建")(j["url"], params))
    r["out"] = dict(r["out"], job=str(w.get("job")), url=j["url"])
    return r


def _x_jenkins_wait(w, ctx):
    j = _job(ctx["project"], w.get("job"))
    if j is None:
        return _fail("档案里没有登记这个构建任务")
    try:
        limit = min(max(float(w.get("timeout_min") or WAIT_DEFAULT_MIN), 1), WAIT_MAX_MIN)
    except (TypeError, ValueError):
        limit = WAIT_DEFAULT_MIN
    prev = next((o for o in reversed(ctx["outs"]) if o.get("job") == str(w.get("job"))), {})
    r = _result(_dep(ctx, "jenkins_wait", "等构建结果")(j["url"], prev))
    if r["wait"] and time.time() - ctx["started_ts"] > limit * 60:
        return _fail(f"等了 {int(limit)} 分钟还没有结束")
    return r


def _x_command(w, ctx):
    c = _cmd(ctx["project"], w.get("name"))
    if c is None:
        return _fail("档案里没有登记这条命令，没有运行")
    args = w.get("args") if isinstance(w.get("args"), list) else []
    if not all(isinstance(a, str) for a in args):
        return _fail("命令的参数只能是文字")
    return _result(_dep(ctx, "command", "运行命令")(dict(c, name=str(w.get("name"))), list(args)))


def _x_ticket(w, ctx):
    action = str(w.get("action") or "")
    if action not in TICKET_ACTIONS:
        return _fail("不认识的工单动作")
    return _result(_dep(ctx, "ticket", "工单动作")(action, str(w.get("key") or ""), str(w.get("to") or ""), str(w.get("text") or "")))


def _x_message(w, ctx):
    return _result(_dep(ctx, "message", "发消息")(str(w.get("to") or ""), str(w.get("text") or "")))


def _x_agent(w, ctx):
    return _result(_dep(ctx, "agent", "交给模型")(str(w.get("prompt") or ""), str(w.get("mode") or "readonly")))


def _x_patrol(w, ctx):
    fn = (ctx.get("deps") or {}).get("patrol")
    if not callable(fn):
        import patrol
        fn = lambda project: patrol.start(project)      # noqa: E731
    got = fn(str(w.get("project") or ctx["project"]))
    if isinstance(got, tuple) and len(got) == 3:
        return {"ok": bool(got[0]), "msg": str(got[1])[:MSG_LEN], "out": {"patrol": got[2]}, "wait": False}
    return _result(got)


def _x_confirm(w, ctx):
    return {"ok": True, "msg": "已确认", "out": {}, "wait": False}


EXEC = {"jenkins_build": _x_jenkins_build, "jenkins_wait": _x_jenkins_wait, "command": _x_command, "ticket": _x_ticket,
        "message": _x_message, "agent": _x_agent, "patrol": _x_patrol, "confirm": _x_confirm}
assert set(EXEC) == set(opcatalog.EXECUTORS)


# ---------- 运行记录 ----------

def _path(rid):
    return store.path(DIR_NAME, rid + ".json")


def get(rid):
    if not isinstance(rid, str) or not _ID_RE.match(rid):
        return None
    rec = store.load_json(_path(rid), None)
    return rec if isinstance(rec, dict) and rec.get("id") == rid else None


def _save(rec):
    rec["updated_ts"] = time.time()
    store.save_json(_path(rec["id"]), rec)
    return rec


def list_all():
    try:
        names = sorted((n[:-5] for n in os.listdir(store.path(DIR_NAME)) if n.endswith(".json") and _ID_RE.match(n[:-5])),
                       reverse=True)
    except OSError:
        return []
    return [r for r in (get(n) for n in names[:LIST_KEEP]) if r]


def _item(rec):
    return oplog.item_key("op", rec["id"])


def _log(ev, rec, **more):
    try:
        oplog.record(ev, _item(rec), project=rec["project"], op="op." + (rec["op"] or "plan"), **more)
    except Exception as ex:
        extend.note_error("runner:oplog", ex)


def create(project, parts, text="", step_with=None, src="text"):
    """建一条运行记录，什么都还不执行。parts 是 [(声明, 参数表)]：一项是一个标准操作，多项是一个计划。
    step_with 是 {执行器的名字: {键: 值}}：把这些键并进这一种步骤的参数里（页面的表单用它带构建参数）。
    并进去的是数据：在占位符填完以后才并，里面的花括号不会被展开。src 记这次运行是从哪开始的。"""
    steps, levels = [], []
    for decl, params in parts:
        level = opcatalog.level_for(decl, project)          # 在这个项目里升过级的：按升级后的算
        levels.append(level)
        for s in opcatalog.render(decl, params):
            extra = (step_with or {}).get(s["run"]) if isinstance(step_with, dict) else None
            if isinstance(extra, dict):
                s = dict(s, **{"with": dict(s["with"], **copy.deepcopy(extra))})
            steps.append(dict(s, op=decl["name"], level=level, status="pending", confirmed=False,
                              must_confirm=must_confirm(s, decl["name"], project), writes=writes(s, project),
                              out={}, msg="", started_ts=0, ended_ts=0))
    now = time.time()
    rid = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + secrets.token_hex(2)
    rec = {"id": rid, "project": str(project or ""), "op": parts[0][0]["name"] if len(parts) == 1 else "",
           "ops": [d["name"] for d, _ in parts], "text": str(text or "")[:500], "created_ts": now, "updated_ts": now,
           "status": "preview", "auto": all(lv == "auto" for lv in levels), "started": False,
           "src": src if src in SRCS else "text",
           "params": [p for _, p in parts], "steps": steps, "cursor": 0}
    return _save(rec)


def _needs_confirm(step, rec):
    """现在重新判断一次（档案可能在预览之后改过），而不是只信预览时算的"""
    why = must_confirm(step, step.get("op") or "", rec["project"])
    if not why and step.get("level") == "always_confirm" and writes(step, rec["project"]):
        why = "这个操作声明了每个写操作前都确认"
    return why


def _advance(rec, deps):
    if rec["status"] in FINAL:
        return rec
    if not rec["started"]:
        if not rec["auto"]:
            return rec                                      # 还在预览：等确认
        rec["started"] = True
    if not rec.get("logged"):
        rec["logged"] = True
        _log("open", rec, title=rec["text"] or rec["op"], who="assistant", rung=4 if rec["auto"] else 2, src=rec.get("src") or "text")
    while rec["cursor"] < len(rec["steps"]):
        step = rec["steps"][rec["cursor"]]
        why = _needs_confirm(step, rec)
        step["must_confirm"] = why
        if why and not step["confirmed"]:
            rec["status"] = "waiting_confirm"
            return _save(rec)
        if not step["started_ts"]:
            step["started_ts"] = time.time()
        step["status"], rec["status"] = "running", "running"
        _save(rec)
        ctx = {"project": rec["project"], "run": rec["id"], "deps": deps, "started_ts": step["started_ts"],
               "outs": [s["out"] for s in rec["steps"][:rec["cursor"]] if s["status"] == "ok"]}
        try:
            r = EXEC[step["run"]](step.get("with") or {}, ctx)
        except Exception as ex:
            extend.note_error("runner:" + step["run"], ex)
            r = _fail(f"执行出错：{ex!r}"[:MSG_LEN])
        step["msg"] = r["msg"]
        if r["wait"]:
            step["status"], rec["status"] = "waiting", "waiting"
            return _save(rec)
        step["ended_ts"] = time.time()
        if not r["ok"]:
            step["status"], rec["status"] = "failed", "failed"
            return _save(rec)
        step["status"], step["out"] = "ok", r["out"]
        if step.get("writes"):
            _log("act", rec, who="assistant", note=step.get("label"))
        rec["cursor"] += 1
        _save(rec)
    rec["status"] = "done"
    _log("close", rec, end="done", outcome="done")
    return _save(rec)


def _locked(rid, fn):
    """同一条运行记录同一时间只让一个人动"""
    with _mu:
        rec = get(rid)
        if not rec:
            return None, "没有这次运行"
        if rid in _busy:
            return rec, "这次运行正在执行"
        _busy.add(rid)
    try:
        return fn(rec)
    finally:
        _busy.discard(rid)


def advance(rid, deps=None):
    return _locked(rid, lambda rec: (_advance(rec, deps), ""))


def confirm(rid, deps=None):
    """确认：预览状态下是确认开始；停在某一步等确认时是确认这一步。然后接着往下做。"""
    def go(rec):
        if rec["status"] == "preview" and not rec["started"]:
            rec["started"] = True
            if not rec.get("logged"):
                rec["logged"] = True
                _log("open", rec, title=rec["text"] or rec["op"], who="assistant", rung=2, src=rec.get("src") or "text")
            _log("intervene", rec, by="confirm_start", src="button")
        elif rec["status"] == "waiting_confirm":
            rec["steps"][rec["cursor"]]["confirmed"] = True
            _log("intervene", rec, by="approve", src="button")
        else:
            return rec, "现在没有在等确认"
        return _advance(rec, deps), ""
    return _locked(rid, go)


def retry(rid, deps=None):
    def go(rec):
        if rec["status"] != "failed":
            return rec, "只有失败的步骤能重做"
        step = rec["steps"][rec["cursor"]]
        step.update(status="pending", msg="", started_ts=0, ended_ts=0)
        _log("intervene", rec, by="rework", src="button")
        return _advance(rec, deps), ""
    return _locked(rid, go)


def skip(rid, deps=None):
    def go(rec):
        if rec["status"] not in ("failed", "waiting_confirm"):
            return rec, "只有失败的或者在等确认的步骤能跳过"
        step = rec["steps"][rec["cursor"]]
        if step["run"] == "confirm":                        # 确认这一步本身不能跳：要么确认，要么终止
            return rec, "这一步是等你确认，不能跳过"
        step.update(status="skipped", ended_ts=time.time())
        rec["cursor"] += 1
        _log("intervene", rec, by="edit", src="button", note="跳过：" + str(step.get("label") or ""))
        return _advance(rec, deps), ""
    return _locked(rid, go)


def cancel(rid):
    def go(rec):
        if rec["status"] in FINAL:
            return rec, "这次运行已经结束"
        was_started = rec.get("logged")
        rec["status"] = "cancelled"
        if was_started:
            _log("intervene", rec, by="abandon", src="button")
            _log("close", rec, end="cancelled")
        return _save(rec), ""
    return _locked(rid, go)


def view(rec):
    out = {k: rec.get(k) for k in ("id", "project", "op", "ops", "text", "created_ts", "updated_ts", "status", "auto",
                                    "started", "cursor", "src")}
    out["steps"] = [{k: s.get(k) for k in ("run", "label", "op", "status", "must_confirm", "confirmed", "writes", "msg")}
                    for s in rec["steps"]]
    return out


@extend.loop(15, "runner")
def tick():
    """后台循环：把停在「等结果」的运行往下推一步。指令没有开启时什么都不做。"""
    if not (conf.defined("command.enabled") and conf.get("command.enabled")):
        return 0
    n = 0
    for rec in list_all():
        if rec["status"] == "waiting":
            advance(rec["id"], DEPS or None)
            n += 1
    return n


DEPS = {}       # 第二段接真实实现时往这里放；现在是空的，所以默认都是「没有接上」
