"""升级：根据操作流水提出升级建议；出事故自动降级；把反复出现的即兴指令建议做成标准操作；目标线和达标确认。

- 统计单位是「项目 × 操作类型」。一次尝试 = 助手做的、已经结束的一个事项。
- 一致 = 正常做完，没有修改、打回、放弃、接管，结果不是做错了，之后也没有记事故。
- 升级只由使用者点头：这里只算证据、给建议。同意时重新核对一遍，够才改配置（ops.auto）。
- 降级不用点头：已经升为自动的标准操作出一次事故，下一轮巡查就退回确认。
- 升级只作用于标准操作，而且只是免掉「开始前确认」；执行器里永远确认的那几条不受影响。
"""
import hashlib
import re
import time

import conf
import extend
import opcatalog
import oplog
import opstats
import store

STATE_NAME = "ladder.json"
ADHOC_NAME = "adhoc.jsonl"
OP_PREFIX = "op."
INTERVENED = ("edit", "rework", "abandon", "takeover")
INCIDENT_LOOKBACK_S = 30 * 86400
ADHOC_WINDOW_S = 7 * 86400
SIMILAR = 0.6
GOAL_KEYS = ("caught_rate", "first_pass_rate")
GOAL_NAMES = {"caught_rate": "接住率", "first_pass_rate": "一次通过率"}
KEEP_DEMOTIONS = 200


def _between(lo, hi):
    return lambda v: "" if lo <= v <= hi else f"要在 {lo} 到 {hi} 之间"


conf.define("ladder.window", 20, scope="personal", check=_between(5, 500), label="升级：最近多少次全部一致才建议",
            help="同一个项目、同一种操作，最近这么多次都是原样通过，才会建议把它升为自动。")
conf.define("ladder.snooze_days", 28, scope="personal", check=_between(1, 365), label="升级：说了先不升之后多少天内不再建议")
conf.define("ladder.distill_min", 3, scope="personal", check=_between(2, 50), label="沉淀：一周内同类指令出现多少次才建议",
            help="没有对上标准操作的指令，同类的一周内出现这么多次，会建议做成标准操作。")


# ---------- 状态 ----------
def _state():
    st = store.load_json(store.path(STATE_NAME), {})
    st = st if isinstance(st, dict) else {}
    for k, kind in (("snoozed", dict), ("demotions", list), ("drafts", dict), ("goal", dict)):
        if not isinstance(st.get(k), kind):
            st[k] = kind()
    if not isinstance(st.get("seen_incidents"), list):
        st["seen_incidents"] = None            # 还没有巡查过
    return st


def _save(st):
    st["demotions"] = st["demotions"][-KEEP_DEMOTIONS:]
    store.save_json(store.path(STATE_NAME), st)


def _unit(project, op):
    return f"{project}\x1f{op}"


# ---------- 证据 ----------
def consistent(it):
    """这一次是不是原样通过"""
    if it.get("status") != "closed" or it.get("end") != "done" or it.get("outcome") == "wrong":
        return False          # 结果是「已转交」「已澄清」这些的照样算：有的操作正常的结果就是转交
    if it.get("incidents"):
        return False
    return not any(i.get("by") in INTERVENED for i in it.get("interventions") or [])


def trials(now=None):
    """{(项目, 操作类型): [事项…]}，只含助手做的、已经结束的，按结束时间从旧到新"""
    now = now or time.time()
    out = {}
    for it in oplog.items(None, now).values():
        if it.get("who") != "assistant" or it.get("status") not in ("closed", "cancelled"):
            continue
        if not it.get("project") or not it.get("op") or it.get("closed_ts") is None:
            continue
        out.setdefault((it["project"], it["op"]), []).append(it)
    for rows in out.values():
        rows.sort(key=lambda it: it["closed_ts"])
    return out


def _decl_of(op):
    return opcatalog.get(op[len(OP_PREFIX):]) if op.startswith(OP_PREFIX) else None


def _why_not(project, op):
    """这个单位现在为什么不能点同意；能就返回空串"""
    decl = _decl_of(op)
    if not decl:
        return "这类动作的档位现在是全局一套，还不能按项目升级"
    if not opcatalog.fits(decl, project):
        return "这个标准操作不适用于这个项目"
    if decl["level"] == "always_confirm":
        return "这个标准操作规定了每一步都要确认，不能升级"
    return ""


def _evidence(rows, window):
    """最近 window 次是不是全部一致。返回 (够不够, 最近连续一致的次数)"""
    streak = 0
    for it in reversed(rows):
        if not consistent(it):
            break
        streak += 1
    return streak >= window, streak


def suggestions(now=None):
    now = now or time.time()
    window, st, out = conf.get("ladder.window"), _state(), []
    for (project, op), rows in sorted(trials(now).items()):
        ok, streak = _evidence(rows, window)
        if not ok:
            continue
        decl = _decl_of(op)
        if decl and opcatalog.level_for(decl, project) == "auto":
            continue                                   # 已经是自动了
        until = (st["snoozed"].get(_unit(project, op)) or 0)
        if until > now:
            continue
        why = _why_not(project, op)
        out.append({"project": project, "op": op, "name": decl["name"] if decl else op, "n": len(rows), "streak": streak,
                    "window": window, "applicable": not why, "why_not": why})
    return out


def accept(project, op, now=None):
    """同意升级。重新核对证据，够才改配置。"""
    now = now or time.time()
    project, op = str(project or ""), str(op or "")
    why = _why_not(project, op)
    if why:
        return False, why
    ok, streak = _evidence(trials(now).get((project, op)) or [], conf.get("ladder.window"))
    if not ok:
        return False, f"证据不够了：最近连续一致只有 {streak} 次。没有改动。"
    name = op[len(OP_PREFIX):]
    cur = [str(x) for x in (conf.get("ops.auto", project=project) or [])]
    sweep(now)                 # 先把到现在为止的事故都记成看过的：升级之后出的才算数
    if name not in cur:
        ok, msg = conf.put("project", "ops.auto", cur + [name], project=project)
        if not ok:
            return False, msg
    return True, f"「{name}」在这个项目里已升为自动。出一次事故会自动退回确认。"


def dismiss(project, op, now=None):
    now = now or time.time()
    st = _state()
    st["snoozed"][_unit(str(project or ""), str(op or ""))] = now + conf.get("ladder.snooze_days") * 86400
    _save(st)
    return True, f"好，{conf.get('ladder.snooze_days')} 天内不再建议"


# ---------- 降级 ----------
def _incident_id(it, inc):
    return f"{it['item']}@{inc['ts']}"


@extend.loop(300, "ladder")
def sweep(now=None):
    """看有没有新的事故；属于已经升为自动的标准操作的，退回确认。返回这一轮降级的。"""
    now = now or time.time()
    st = _state()
    found = []
    for it in oplog.items(now - INCIDENT_LOOKBACK_S, now).values():
        for inc in it.get("incidents") or []:
            if inc["ts"] >= now - INCIDENT_LOOKBACK_S:
                found.append((it, inc))
    ids = [_incident_id(it, inc) for it, inc in found]
    if st["seen_incidents"] is None:            # 第一次运行：只记不降，之前的旧事故不算
        st["seen_incidents"] = ids
        _save(st)
        return []
    seen, done = set(st["seen_incidents"]), []
    for (it, inc), iid in zip(found, ids):
        if iid in seen:
            continue
        project, op = it.get("project") or "", it.get("op") or ""
        name = op[len(OP_PREFIX):] if op.startswith(OP_PREFIX) else ""
        cur = [str(x) for x in (conf.get("ops.auto", project=project) or [])] if project and name else []
        if name in cur:
            ok, msg = conf.put("project", "ops.auto", [x for x in cur if x != name], project=project)
            if not ok:
                extend.note_error("ladder:demote", RuntimeError(msg))
                continue                        # 没退成：不记成处理过，下一轮再试
            rec = {"ts": now, "project": project, "op": op, "name": name, "note": str(inc.get("note") or "")[:200]}
            st["demotions"].append(rec)
            done.append(rec)
    st["seen_incidents"] = ids
    if done or set(ids) != seen:
        _save(st)
    for rec in done:
        try:
            extend.CTX.notify("已退回确认", rec["project"], f"「{rec['name']}」出了一次事故，之后每次开始前都会先问你")
        except Exception as ex:
            extend.note_error("ladder:notify", ex)
    return done


def demotions(since=None):
    return [d for d in _state()["demotions"] if since is None or d.get("ts", 0) >= since]


def week_lines(start_ts, end_ts):
    """给每周汇总用的几行文字：这一周的降级记录"""
    rows = [d for d in _state()["demotions"] if start_ts <= d.get("ts", 0) < end_ts]
    return [f"{d['project']} 的「{d['name']}」出了事故，已退回确认" for d in rows]


# ---------- 沉淀 ----------
_NOISE = re.compile(r"[A-Za-z][A-Za-z0-9]*-\d+|\d+|[\s\W_]+", re.U)


def _shape(text):
    return _NOISE.sub("", str(text or "")).lower()


def _grams(s):
    return {s[i:i + 2] for i in range(len(s) - 1)} or ({s} if s else set())


def _similar(a, b):
    """两句话相邻两个字的重合程度：重合的个数 × 2 ÷ 两边个数之和"""
    return bool(a and b) and 2 * len(a & b) / (len(a) + len(b)) >= SIMILAR


def note_adhoc(project, text, now=None):
    text = str(text or "").strip()
    if text:
        store.append_jsonl(store.path(ADHOC_NAME), {"ts": now or time.time(), "project": str(project or ""), "text": text[:300]})


def distill(now=None):
    """最近一周里同类的即兴指令。返回 [{id, project, count, samples}]，只含达到次数的。"""
    now = now or time.time()
    rows, _ = store.read_jsonl(store.path(ADHOC_NAME))
    groups = []
    for r in rows:
        if not isinstance(r, dict) or not now - ADHOC_WINDOW_S <= float(r.get("ts") or 0) <= now:
            continue
        g = _grams(_shape(r.get("text")))
        if not g:
            continue
        for grp in groups:
            if grp["project"] == r.get("project") and _similar(g, grp["grams"]):
                grp["rows"].append(r)
                break
        else:
            groups.append({"project": r.get("project") or "", "grams": g, "rows": [r]})
    need, drafts, out = conf.get("ladder.distill_min"), _state()["drafts"], []
    for grp in groups:
        if len(grp["rows"]) < need:
            continue
        first = grp["rows"][0]
        gid = hashlib.sha1((grp["project"] + "\n" + _shape(first["text"])).encode("utf-8")).hexdigest()[:12]
        d = drafts.get(gid) or {}
        if d.get("saved") or (d.get("dismissed_until") or 0) > now:
            continue
        out.append({"id": gid, "project": grp["project"], "count": len(grp["rows"]),
                    "samples": [r["text"] for r in grp["rows"][-5:]], "draft": d.get("decl")})
    return out


def _group(gid, now=None):
    return next((g for g in distill(now) if g["id"] == str(gid or "")), None)


def draft(gid, deps=None, now=None):
    """让模型起草一份声明（deps["draft"](样本, 现有目录)）。只存成草稿，不进操作目录。返回 (ok, msg, 声明)。"""
    g = _group(gid, now)
    if not g:
        return False, "没有这条沉淀建议", None
    fn = (deps or {}).get("draft")
    if not callable(fn):
        return False, "起草还没有接上。可以照着操作目录里的样例手写一份声明，放进数据目录的 ops 文件夹。", None
    try:
        decl = fn(list(g["samples"]), opcatalog.describe(g["project"]))
    except Exception as ex:
        extend.note_error("ladder:draft", ex)
        return False, f"起草出错：{ex!r}"[:300], None
    err = opcatalog.problem(decl)
    if err:
        return False, "起草出来的声明不合格，没有保留：" + err, None
    decl = dict(decl, level="confirm")
    st = _state()
    st["drafts"][g["id"]] = {"decl": decl, "ts": now or time.time()}
    _save(st)
    return True, "草稿已生成，看过以后再保存", decl


def save_draft(gid):
    """使用者看过草稿，存进操作目录。"""
    st = _state()
    d = st["drafts"].get(str(gid or "")) or {}
    if not d.get("decl") or d.get("saved"):
        return False, "没有可以保存的草稿"
    ok, msg = opcatalog.save(d["decl"])
    if ok:
        d["saved"] = True
        _save(st)
    return ok, msg


def dismiss_distill(gid, now=None):
    now = now or time.time()
    st = _state()
    st["drafts"].setdefault(str(gid or ""), {})["dismissed_until"] = now + conf.get("ladder.snooze_days") * 86400
    _save(st)
    return True, "好，先不做"


# ---------- 目标线 ----------
def _avg(rows, key):
    vals = [r[key] for r in rows if isinstance(r.get(key), (int, float)) and not isinstance(r.get(key), bool)]
    return round(sum(vals) / len(vals), 4) if vals else None


def goal(now=None, history=None):
    """目标线现在走到哪一步。history 只给测试用：从旧到新的每周数字，最后一行是本周（没过完）。"""
    now = now or time.time()
    st = _state()
    g = st["goal"]
    this_week = opstats.week_of(now)
    if not g.get("start"):
        g["start"] = this_week[0]
        _save(st)
    base_n, need = conf.get("stats.baseline_weeks"), conf.get("stats.target_weeks")
    done_weeks = max(0, int(round((this_week[0] - g["start"]) / (7 * 86400))))
    out = {"baseline_weeks": base_n, "target_weeks": need, "weeks_done": done_weeks, "names": GOAL_NAMES,
           "values": g.get("values"), "confirmed_ts": g.get("confirmed_ts")}
    if done_weeks < base_n:
        return dict(out, phase="baseline", weeks_left=base_n - done_weeks)
    rows = history if history is not None else opstats.history(done_weeks + 1, this_week[2])
    past = [r for r in rows if r.get("week") != this_week[2]][-done_weeks:]
    if not g.get("values"):
        base = past[:base_n]
        return dict(out, phase="proposed", proposed={k: _avg(base, k) for k in GOAL_KEYS})
    if g.get("confirmed_ts"):
        return dict(out, phase="confirmed")
    streak = 0
    for r in reversed(past[base_n:]):
        if all(g["values"].get(k) is None or (isinstance(r.get(k), (int, float)) and r[k] >= g["values"][k]) for k in GOAL_KEYS):
            streak += 1
        else:
            break
    return dict(out, phase="reached" if streak >= need else "tracking", streak=streak)


def set_goal(values, now=None):
    """使用者接受或者调整目标线。values：{"caught_rate": 0 到 1, "first_pass_rate": 0 到 1}，不设的那个给空。"""
    cur = goal(now)
    if cur["phase"] == "baseline":
        return False, f"基线期还差 {cur['weeks_left']} 周，现在只记录、不设目标"
    clean = {}
    for k in GOAL_KEYS:
        v = (values or {}).get(k)
        if v is None or v == "":
            clean[k] = None
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
            return False, f"{GOAL_NAMES[k]}要填 0 到 1 之间的数"
        clean[k] = round(float(v), 4)
    if all(v is None for v in clean.values()):
        return False, "至少要设一个目标"
    st = _state()
    st["goal"].update(values=clean, set_ts=now or time.time(), confirmed_ts=None)
    _save(st)
    return True, "目标线已设好"


def confirm_goal(now=None):
    cur = goal(now)
    if cur["phase"] != "reached":
        return False, "还没有连续达标，不能确认"
    st = _state()
    st["goal"]["confirmed_ts"] = now or time.time()
    _save(st)
    return True, "已确认达标"


# ---------- 接口 ----------
@extend.route("GET", "/api/x/ladder/state")
def api_state(query, body):
    units = [{"project": p, "op": op, "n": len(rows), "streak": _evidence(rows, conf.get("ladder.window"))[1]}
             for (p, op), rows in sorted(trials().items())]
    return 200, {"ok": True, "window": conf.get("ladder.window"), "suggestions": suggestions(), "units": units,
                 "demotions": demotions()[-20:][::-1], "distill": distill(), "distill_min": conf.get("ladder.distill_min"),
                 "goal": goal()}


def _post(fn):
    def api(query, body):
        ok, msg = fn(body)[:2]
        return 200, {"ok": ok, "msg": msg}
    return api


extend.route("POST", "/api/x/ladder/accept")(_post(lambda b: accept(b.get("project"), b.get("op"))))
extend.route("POST", "/api/x/ladder/dismiss")(_post(lambda b: dismiss(b.get("project"), b.get("op"))))
extend.route("POST", "/api/x/ladder/draft")(_post(lambda b: draft(b.get("id"), DEPS or None)))
extend.route("POST", "/api/x/ladder/save_draft")(_post(lambda b: save_draft(b.get("id"))))
extend.route("POST", "/api/x/ladder/dismiss_distill")(_post(lambda b: dismiss_distill(b.get("id"))))
extend.route("POST", "/api/x/ladder/goal")(_post(lambda b: set_goal(b.get("values"))))
extend.route("POST", "/api/x/ladder/confirm_goal")(_post(lambda b: confirm_goal()))

DEPS = {}          # 起草声明的模型调用放这里；现在是空的
