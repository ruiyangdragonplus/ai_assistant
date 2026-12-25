"""指令入口：一句话对到一个标准操作，出预览，确认后执行；一句话里有几步的，出计划。

- 先按名字和别的叫法匹配，不花钱；没命中、并且打开了 command.model_match，才把目录交给注入的模型函数选。
- 模型只能从目录里选、只能填目录里声明的参数：选了目录里没有的操作、填了来源里没有的值，都不采纳。
- 都对不上就是即兴指令。第一段不替使用者排任务，只如实说没有对上。
- 默认关。关着时所有接口返回「指令没有开启」，不匹配、不执行。
"""
import conf
import extend
import opcatalog
import runner

OFF_MSG = "指令没有开启"
MAX_PLAN = 6          # 一句话最多拆成几个操作
TEXT_LEN = 500

conf.define("command.enabled", False, scope="personal", label="指令",
            help="用一句话执行标准操作（先出预览，确认后执行）；关着时不匹配也不执行。")
conf.define("command.model_match", False, scope="personal", label="指令：名字没对上时交给模型选",
            help="会调用模型。关着时名字和别的叫法都没对上的，按即兴指令处理。")


def enabled():
    return bool(conf.get("command.enabled"))


def _projects():
    return [str(p) for p in (extend.CTX.my_projects() or []) if str(p or "").strip()]


def _part(name, given, project):
    """模型选的一个操作 -> (声明, 参数表, 缺的)。目录里没有的、不适用于这个项目的返回 None。"""
    decl = opcatalog.get(str(name or ""))
    if not decl or not opcatalog.fits(decl, project):
        return None
    ok, params, missing = opcatalog.resolve(decl, project, given)
    return decl, params, missing


def handle(text, project, deps=None, given=None):
    """处理一句话。given 是使用者补填的参数（页面在追问以后带回来）。
    返回 {ok, kind: op / plan / adhoc / ask, run, msg, missing, op}。"""
    if not enabled():
        return {"ok": False, "kind": "", "msg": OFF_MSG}
    text, project = str(text or "").strip()[:TEXT_LEN], str(project or "").strip()
    if not text:
        return {"ok": False, "kind": "", "msg": "还没有说要做什么"}
    decl, word = opcatalog.match(text, project)
    parts = None
    if decl:
        ok, params, missing = opcatalog.resolve(decl, project, given)
        if missing:
            return _ask(decl, missing, project)
        parts = [(decl, params)]
    elif conf.get("command.model_match") and callable((deps or {}).get("choose")):
        try:
            got = deps["choose"](text, project, opcatalog.describe(project))
        except Exception as ex:
            extend.note_error("command:choose", ex)
            got = None
        got = got if isinstance(got, dict) else {}
        picked = got.get("steps") if isinstance(got.get("steps"), list) and got.get("steps") else \
            ([{"op": got.get("op"), "params": got.get("params")}] if got.get("op") else [])
        resolved = [_part(p.get("op"), p.get("params"), project) for p in picked[:MAX_PLAN] if isinstance(p, dict)]
        if resolved and all(resolved) and len(resolved) == len(picked):
            first_missing = next(((d, m) for d, _, m in resolved if m), None)
            if first_missing and len(resolved) == 1:
                return _ask(first_missing[0], first_missing[1], project)
            if not first_missing:
                parts = [(d, p) for d, p, _ in resolved]
    if not parts:
        try:
            import ladder                      # 记一笔即兴指令：同类的攒多了会建议做成标准操作
            ladder.note_adhoc(project, text)
        except Exception as ex:
            extend.note_error("command:adhoc", ex)
        return {"ok": True, "kind": "adhoc", "run": None,
                "msg": "这句话没有对上任何标准操作。可以换个说法，或者到「AI 任务」里手动派一个任务。"}
    rec = runner.create(project, parts, text)
    if rec["auto"]:
        rec, _ = runner.advance(rec["id"], deps if deps is not None else (runner.DEPS or None))
    return {"ok": True, "kind": "op" if len(parts) == 1 else "plan", "run": runner.view(rec), "msg": "",
            "op": parts[0][0]["name"] if len(parts) == 1 else ""}


def _ask(decl, missing, project):
    asks = [{"name": p["name"], "label": str(p.get("label") or p["name"]), "choices": opcatalog.choices(p, project)}
            for p in decl["params"] if p["name"] in missing]
    empty = [a["label"] for a in asks if a["choices"] == []]
    msg = ("「" + "、".join(empty) + "」在这个项目的档案里还没有登记，先到档案页填上。") if empty else \
        "还差：" + "、".join(a["label"] for a in asks)
    return {"ok": True, "kind": "ask", "run": None, "op": decl["name"], "missing": asks, "msg": msg}


# ---------- 接口 ----------

def _off():
    return 200, {"ok": False, "enabled": False, "msg": OFF_MSG}


def _deps():
    return runner.DEPS or None


@extend.route("POST", "/api/x/command/handle")
def api_handle(query, body):
    if not enabled():
        return _off()
    given = body.get("params") if isinstance(body.get("params"), dict) else None
    return 200, dict(handle(body.get("text"), body.get("project"), _deps(), given), enabled=True)


@extend.route("GET", "/api/x/command/runs")
def api_runs(query, body):
    if not enabled():
        return _off()
    project = str(query.get("project") or "").strip()
    return 200, {"ok": True, "enabled": True, "projects": _projects(), "ops": opcatalog.describe(project),
                 "runs": [runner.view(r) for r in runner.list_all() if not project or r.get("project") == project]}


@extend.route("GET", "/api/x/command/run")
def api_run(query, body):
    if not enabled():
        return _off()
    rec = runner.get(str(query.get("id") or ""))
    return 200, ({"ok": True, "enabled": True, "run": runner.view(rec)} if rec else {"ok": False, "msg": "没有这次运行"})


def _act(fn, with_deps=True):
    def api(query, body):
        if not enabled():
            return _off()
        rid = str(body.get("id") or "")
        rec, msg = fn(rid, _deps()) if with_deps else fn(rid)
        return 200, {"ok": bool(rec) and not msg, "msg": msg, "run": runner.view(rec) if rec else None}
    return api


extend.route("POST", "/api/x/command/confirm")(_act(runner.confirm))
extend.route("POST", "/api/x/command/retry")(_act(runner.retry))
extend.route("POST", "/api/x/command/skip")(_act(runner.skip))
extend.route("POST", "/api/x/command/cancel")(_act(runner.cancel, with_deps=False))
