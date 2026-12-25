"""成效页、档案页和配置的接口。都挂在扩展点上，路径以 /api/x/ 开头。"""
import archive  # noqa: F401  登记档案的配置项
import conf
import extend
import oplog


def _week(label):
    import opstats
    label = str(label or "").strip()
    return opstats.week_from_label(label) if label else opstats.week_of()


def _numbers(start, end, label, live):
    """过去的周优先读快照；本周还没过完，每次现算。"""
    import opstats
    snap = None if live else opstats.load_snapshot(label)
    return snap or opstats.compute(start, end)


@extend.route("GET", "/api/x/stats/week")
def week(query, body):
    import opstats
    try:
        start, end, label = _week(query.get("week"))
    except ValueError:
        return 400, {"ok": False, "msg": "周的写法不对，应当形如 2026-W01"}
    this_label = opstats.week_of()[2]
    cur = _numbers(start, end, label, live=(label == this_label))
    ps, pe, pl = opstats.week_of(start - 3600)
    prev = _numbers(ps, pe, pl, live=False)
    has_prev = bool((prev.get("items") or {}).get("closed") or (prev.get("cost") or {}).get("total"))
    return 200, {"ok": True, "week": label, "this_week": this_label, "current": cur,
                 "previous": prev if has_prev else None,
                 "delta": opstats.delta(cur, prev) if has_prev else {},
                 "trend": opstats.history(8, upto_label=label),
                 "unclassified": opstats.unclassified(),
                 "names": oplog.NAMES,
                 "observe": {"enabled": bool(conf.get("observe.enabled")) if conf.defined("observe.enabled") else False},
                 "card": {"enabled": bool(conf.get("stats.week_card")), "time": conf.get("stats.week_card_time")}}


def _item_of_task(tid):
    import autorun
    import oplog_bridge
    t = (autorun.S.get("tasks") or {}).get(str(tid))
    return oplog_bridge.item_of(t) if t else ""


@extend.route("POST", "/api/x/stats/classify")
def classify(query, body):
    """补选结果分类或取消原因。只追加一条带分类的结束事件，不改已有的记录。"""
    item = str(body.get("item") or "").strip()
    if not item and body.get("task"):
        item = _item_of_task(body.get("task"))
        if not item:
            return 404, {"ok": False, "msg": "找不到这个任务"}
    outcome, reason = body.get("outcome") or None, body.get("reason") or None
    if bool(outcome) == bool(reason):
        return 400, {"ok": False, "msg": "结果分类和取消原因要选一个，且只选一个"}
    if outcome and outcome not in oplog.OUTCOMES:
        return 400, {"ok": False, "msg": "没有这个结果分类"}
    if reason and reason not in oplog.REASONS:
        return 400, {"ok": False, "msg": "没有这个取消原因"}
    try:
        oplog.record("close", item, outcome=outcome, reason=reason, src="button", note="使用者选的分类")
    except ValueError as ex:
        return 400, {"ok": False, "msg": str(ex)}
    name = oplog.NAMES["outcomes"][outcome] if outcome else oplog.NAMES["reasons"][reason]
    return 200, {"ok": True, "msg": "已记为：" + name, "item": item}


@extend.route("POST", "/api/x/stats/rebuild")
def rebuild(query, body):
    import opstats
    try:
        _, _, label = _week(body.get("week"))
    except ValueError:
        return 400, {"ok": False, "msg": "周的写法不对，应当形如 2026-W01"}
    return 200, {"ok": True, "week": label, "current": opstats.snapshot(label, save=True)}


@extend.route("GET", "/api/x/conf")
def conf_get(query, body):
    for name in ("observe", "opstats"):         # 这两个模块各自登记自己的配置项；哪个引入不了，不影响列出其余的
        try:
            __import__(name)
        except Exception as ex:
            extend.note_error("conf:" + name, ex)
    project = str(query.get("project") or "").strip() or None
    return 200, {"ok": True, "project": project or "", "items": conf.describe(project),
                 "projects": list(extend.CTX.my_projects() or [])}


@extend.route("POST", "/api/x/conf")
def conf_put(query, body):
    scope, key = str(body.get("scope") or "personal"), str(body.get("key") or "")
    project = str(body.get("project") or "").strip() or None
    if body.get("reset"):
        ok, msg = conf.reset(scope, key, project=project)
    elif "value" not in body:
        return 400, {"ok": False, "msg": "没有给出要保存的值"}
    else:
        ok, msg = conf.put(scope, key, body.get("value"), project=project)
    return (200 if ok else 400), {"ok": ok, "msg": msg}


@extend.route("POST", "/api/x/observe/run")
def observe_run(query, body):
    import observe
    res = observe.run_once()
    if not res.get("enabled"):
        return 200, {"ok": False, "msg": "旁观采集的总开关关着，先在设置里打开", "result": res}
    return 200, {"ok": True, "result": res}


@extend.route("POST", "/api/x/feedback")
def feedback(query, body):
    """面板每一块的「提意见」入口和指令框里说的意见，都进同一份清单（需求文档 4.11）。"""
    text = str(body.get("text") or "").strip()
    if not text:
        return 400, {"ok": False, "msg": "意见是空的"}
    where = str(body.get("where") or "")[:40]
    oplog.record("feedback", "", src="text", note=text[:200], args={"where": where, "text": text[:2000]})
    return 200, {"ok": True, "msg": "记下了"}


@extend.route("GET", "/api/x/feedback")
def feedback_list(query, body):
    rows = [{"ts": e["ts"], "where": (e.get("args") or {}).get("where") or "",
             "text": (e.get("args") or {}).get("text") or e.get("note") or ""}
            for e in oplog.load() if e["ev"] == "feedback"]
    return 200, {"ok": True, "items": rows[-200:][::-1]}
