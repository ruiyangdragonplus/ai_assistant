"""把任务引擎的流水翻译成操作流水的事件。

不改任务引擎：从流水文件上次读到的位置续读，逐条翻译；再扫一遍任务状态，把没有单独流水动作的结束补上。
第一次运行会把历史流水整个翻一遍，所以装上之前的任务也进统计。

依赖任务引擎的三样东西，上游改了这里要跟着改（测试里有对应的用例盯着）：
- 流水每行的格式：t（完整日期时间）、task、action、ok、detail；
- 「授权」这条流水的说明用「｜」分段，第一段是关口名加「授权」，第三段是从哪里批的；
- 桌面处理结束的说明里，做完了的带「处理完」，换了会话的带「重新打开」。
"""
import hashlib
import re
import time
from datetime import datetime

import authz
import extend
import oplog
import store

APPLY = ("merge", "push", "jira", "reply", "rebuild")
# 这些动作不代表任务又动起来了：它们出现时不去结算「是不是已经完成」
PASSIVE = APPLY + ("authorize", "await_review", "mark_handled", "apply", "auto_apply", "auto_apply_wait",
                   "auto_merge_guard", "card_send", "card_click", "card_note", "start_card", "late_cleanup", "via")
# 紧跟在这些动作后面的「打回」是系统自己续改，不是使用者打回
VIA_WINDOW_S = 5             # 「这个动作是从对话里做的」的标记，只管紧接着的那一次介入
SYSTEM_FOLLOWUPS = ("res_update", "req_update", "follow_update", "desktop_activity", "wt_changed", "refresh", "compile")
FOLLOWUP_WINDOW_S = 15
TICKET_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*-\d+$")
DESK_DONE_MARK, DESK_SWITCH_MARK = "处理完", "重新打开"


def _state_file():
    return store.path("oplog", "bridge_state.json")


def _ts(rec):
    try:
        return datetime.strptime(str(rec.get("t"))[:19], "%Y-%m-%d %H:%M:%S").timestamp()
    except (TypeError, ValueError):
        return time.time()


def _uid(rec, k):
    raw = f'{rec.get("t")}|{rec.get("task")}|{rec.get("action")}|{str(rec.get("detail") or "")[:120]}'
    return "L" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16] + f".{k}"


def item_of(task):
    """任务对应哪个事项：工单按工单号，需求按根消息号，构建按任务名加构建号，其余按任务号。"""
    src, ref = task.get("source"), str(task.get("ref") or "").strip()
    if src == "jira" and ref:
        return oplog.item_key("ticket", ref.upper())
    if src == "req" and ref:
        return oplog.item_key("msg", ref)
    meta = task.get("meta") or {}
    if src == "build" and meta.get("job") and meta.get("number"):
        return oplog.item_key("build", f'{meta["job"]}#{meta["number"]}')
    return oplog.item_key("task", task.get("id"))


def item_of_ref(ref):
    ref = str(ref or "").strip()
    if not ref:
        return ""
    return oplog.item_key("ticket", ref.upper()) if TICKET_RE.match(ref) else oplog.item_key("msg", ref)


def _auth(detail):
    """「验收授权｜某人｜钉钉卡片｜…」→ (关口, 从哪里批的)；认不出返回空串。"""
    parts = str(detail or "").split("｜")
    gate_name = parts[0][:-2] if parts and parts[0].endswith("授权") else ""
    gate = next((k for k, v in authz.GATES.items() if v == gate_name), "")
    via = next((k for k, v in authz.VIAS.items() if len(parts) > 2 and v == parts[2]), "")
    return gate, via


def _commits(task):
    """任务分支上的提交号（短号），对账时用来认出「这些提交是助手做的」。"""
    return [ln.split()[0] for ln in str(task.get("commits") or "").splitlines() if ln.split() and len(ln.split()[0]) >= 7]


def _finished(task, st):
    """和任务引擎判定「做完了」的条件保持一致。"""
    done = set(st.get("applied") or [])
    if "merge" in done:
        return True
    if task.get("source") in ("build", "res"):
        return "push" in done or bool((task.get("meta") or {}).get("diagnose_only") and done & {"rebuild", "reply"})
    return False


class _Out:
    def __init__(self, rec, task, st):
        self.rec, self.task, self.st, self.events = rec, task, st, []
        self.item = item_of(task)
        self.ts = _ts(rec)
        self.base = {"project": task.get("project") or "", "op": "task." + str(task.get("source") or "manual")}

    def add(self, ev, ts=None, **kw):
        fields = dict(self.base)
        fields.update(kw)
        self.events.append(oplog.build(ev, self.item, ts=self.ts if ts is None else ts,
                                       uid=_uid(self.rec, len(self.events)), **fields))

    def ensure_open(self):
        st, t = self.st, self.task
        if st.get("opened") and not st.get("closed"):
            return
        first = not st.get("opened")
        st["opened"], st["closed"] = True, ""
        created = t.get("created_ts")
        ts = min(created, self.ts) if first and isinstance(created, (int, float)) else self.ts
        typed = t.get("source") == "manual" or (t.get("meta") or {}).get("via") == "chat"      # 手动派的、对话里派的
        src = "auto" if t.get("auto") else "text" if typed else "button"
        self.add("open", ts=ts, who="assistant", src=src, rung=1, title=t.get("title"), refs={"task": [t.get("id")]})

    def close(self, end, ts=None, outcome=None, reason=None, rung=None):
        st, t = self.st, self.task
        self.ensure_open()
        refs = {"commit": _commits(t)} if end == "done" else None
        self.add("close", ts=ts, end=end, outcome=outcome or st.get("outcome"),
                 reason=reason or st.get("reason"), rung=rung, refs=refs)
        st.pop("outcome", None)
        st.pop("reason", None)
        st["closed"] = {"done": "done", "abandoned": "rejected", "cancelled": "cancelled"}[end]
        st["closed_ts"] = self.ts if ts is None else ts
        st["applied"], st["awaiting"] = [], False
        st.pop("reassigned", None)
        if end == "done":
            st["done_once"] = True

    def settle_done(self):
        """上一批动作已经让任务完成，而现在又来了别的动作：先把那次完成记下来。"""
        st, t = self.st, self.task
        if st.get("closed") or st.get("awaiting") or not _finished(t, st):
            return
        self.close("done", ts=st.get("applied_ts") or self.ts, outcome="done",
                   rung=4 if t.get("auto") and not st.get("interv") else None)

    def late(self, outcome=None, reason=None):
        """结束之后才知道的分类：补一条，只带分类，不动结束时间。"""
        if self.st.get("closed"):
            self.add("close", ts=(self.st.get("closed_ts") or self.ts) + 0.001, outcome=outcome, reason=reason)
        elif outcome:
            self.st["outcome"] = outcome
        elif reason:
            self.st["reason"] = reason


def translate(rec, task, st):
    """一条任务流水 + 任务对象 + 这个任务的桥接状态 → 若干事件。会改 st。"""
    a, ok, detail = str(rec.get("action") or ""), bool(rec.get("ok")), str(rec.get("detail") or "")
    o = _Out(rec, task, st)
    prev, prev_ts = st.get("prev"), st.get("prev_ts") or 0
    st["prev"], st["prev_ts"] = a, o.ts
    if a not in PASSIVE:
        o.settle_done()

    def intervene(by, src="button"):
        mark, mark_ts = st.pop("via", ""), float(st.pop("via_ts", 0) or 0)
        if src == "button" and mark == "chat" and 0 <= o.ts - mark_ts <= VIA_WINDOW_S:
            src = "text"                # 紧挨着一条「从对话里做的」标记：这一次不是在面板上点的
        o.ensure_open()
        st["interv"] = int(st.get("interv") or 0) + 1
        o.add("intervene", by=by, src=src)

    if a == "via":                      # 标记本身不算一件事：只记下来，给紧接着的那一次介入用
        st["via"], st["via_ts"] = detail.strip(), o.ts
        return o.events
    if a == "create":
        o.ensure_open()
    elif a == "round":
        o.ensure_open()
        i = int(st.get("rounds") or 0)
        st["rounds"] = i + 1
        rounds = task.get("rounds") or []
        r = rounds[i] if i < len(rounds) and isinstance(rounds[i], dict) else {}
        cost = float(r.get("cost") or 0)
        st["cost"] = float(st.get("cost") or 0) + cost
        o.add("act", who="assistant", cost=cost, dur_s=float(r.get("duration_ms") or 0) / 1000, note=r.get("label"))
    elif a == "authorize" and ok:
        gate, via = _auth(detail)
        if gate == "start":
            st["start_via"] = via
        elif gate in ("accept", "reply") and via in ("card", "panel", "chat") and o.ts - float(st.get("approve_ts") or 0) > 5:
            st["approve_ts"] = o.ts         # 一次点击会连着记验收和回群两条授权，只算一次介入
            intervene("approve", "card" if via == "card" else "text" if via == "chat" else "button")
    elif a in ("start_confirm", "start_reject") and ok:
        start_via = st.pop("start_via", "")
        src = "card" if start_via == "card" else "text" if start_via == "chat" else "button"
        intervene("confirm_start" if a == "start_confirm" else "decline_start", src)
        if a == "start_reject":
            o.close("cancelled")
    elif a == "start_handled" and ok:
        o.close("cancelled", reason="did_it_myself")
    elif (a == "feedback" and ok and not (prev in SYSTEM_FOLLOWUPS and o.ts - prev_ts <= FOLLOWUP_WINDOW_S)) \
            or (a == "redo" and ok):
        again = bool(st.get("done_once"))
        st["applied"] = []
        intervene("rework")
        if again:
            o.add("incident", note="做完之后又被打回重做")
            st["done_once"] = False
    elif a == "reject" and ok:
        intervene("abandon")
        o.close("abandoned")
    elif a == "cancel" and ok:
        if st.get("closed") != "cancelled":
            o.close("cancelled", outcome="handed_off" if st.get("reassigned") else None)
    elif a == "desktop_start":
        intervene("takeover")
    elif a == "wt_changed":
        intervene("edit")
    elif a in APPLY and ok:
        o.ensure_open()
        st["applied"] = sorted(set(st.get("applied") or []) | {a})
        st["applied_ts"], st["awaiting"] = o.ts, False
        refs = {}
        if a in ("merge", "push"):
            refs["commit"] = _commits(task) + ([detail.rsplit("@", 1)[1].strip()] if a == "push" and "@" in detail else [])
        elif a == "jira" and task.get("source") == "jira":
            refs["ticket"] = [task.get("ref")]
        elif a == "reply" and task.get("source") == "req":
            refs["msg"] = [task.get("ref")]
        elif a == "rebuild":
            refs["job"] = [detail.split("（", 1)[0].strip()]
        o.add("act", who="assistant", refs=refs, note=a)
    elif a == "await_review" or (a == "apply" and not ok):
        st["awaiting"] = True           # 还有动作等确认，或者动作做到一半失败了：都不算完成
    elif a == "not_mine":
        if st.get("closed"):
            o.late(outcome="handed_off")
        else:
            st["reassigned"] = True
    elif a == "jira_resolved":
        o.late(outcome="done_by_others")
    elif a == "res_dismiss":
        o.close("cancelled", outcome="clarified") if not st.get("closed") else o.late(outcome="clarified")
    return o.events


def closing(task, st):
    """扫描用：任务已经到了结束状态、但还没记过对应的结束事件 → 补上；并把没进轮次的花费结清。"""
    status = task.get("status")
    if status not in ("done", "rejected", "cancelled"):
        return []
    o = _Out({"t": "", "task": task.get("id"), "action": "scan:" + str(status), "detail": str(st.get("closed_n") or 0)}, task, st)
    o.ts = float(st.get("applied_ts") or st.get("prev_ts") or task.get("finished_ts") or task.get("created_ts") or time.time())
    if st.get("closed") != status:
        st["closed_n"] = int(st.get("closed_n") or 0) + 1
        if status == "done":
            o.close("done", outcome="done", rung=4 if task.get("auto") and not st.get("interv") else None)
        elif status == "rejected":
            o.close("abandoned")
        else:
            o.close("cancelled", outcome="handed_off" if st.get("reassigned") else None)
    total = sum(float(c[1] or 0) for c in task.get("costs") or [] if isinstance(c, (list, tuple)) and len(c) > 1)
    rest = round(total - float(st.get("cost") or 0), 4)
    if rest > 0.0001:
        st["cost"] = total
        o.add("close", ts=float(st.get("closed_ts") or o.ts) + 0.002, cost=rest, note="没进轮次的花费")
        o.events[-1]["uid"] = f'S{task.get("id")}.cost.{total:.4f}'
    return o.events


def _desk_session(ref):
    """桌面处理跟踪到的会话号，对账时用来认出「这个会话是从助手入口进的」。读不到就算了。"""
    try:
        items = (store.load_json(store.path("deskwork.json"), {}) or {}).get("items") or {}
        hits = [i for i in items.values() if isinstance(i, dict) and str(i.get("ref")) == str(ref) and i.get("session_id")]
        hits.sort(key=lambda i: i.get("opened_ts") or 0)
        return (hits[-1]["session_id"], hits[-1].get("project") or "") if hits else ("", "")
    except Exception:
        return "", ""


def translate_loose(rec):
    """任务号是「-」的流水：面板上手动流转工单、桌面处理、打回检测、改设置。"""
    a, ok, detail, ts = str(rec.get("action") or ""), bool(rec.get("ok")), str(rec.get("detail") or ""), _ts(rec)
    out = []
    head = detail.split()[0] if detail.split() else ""

    def add(ev, item, **kw):
        if item or ev == "config":
            out.append(oplog.build(ev, item, ts=ts + 0.001 * len(out), uid=_uid(rec, len(out)), **kw))

    if a == "jira" and ok and TICKET_RE.match(head):
        item = oplog.item_key("ticket", head.upper())
        add("act", item, who="assistant", src="button", rung=3, op="ticket.resolve", note="面板上一键流转")
        add("close", item, end="done", outcome="done")
    elif a in ("desk_open", "desk_start", "desk_close") and ok and head:
        item = item_of_ref(head)
        sid, project = _desk_session(head)
        refs = {"session": [sid]} if sid else None
        if a == "desk_open":
            add("open", item, who="assisted", src="button", rung=1, op="desk", project=project)
        elif a == "desk_start":
            add("act", item, who="assisted", op="desk", project=project, refs=refs, note="本人在对话里开始处理")
        elif DESK_SWITCH_MARK not in detail:
            done = DESK_DONE_MARK in detail
            add("close", item, end="done" if done else "cancelled", outcome="done" if done else None, refs=refs)
    elif a == "reopen_found" and ok and TICKET_RE.match(head):
        add("incident", oplog.item_key("ticket", head.upper()), note="被测试打回")
    elif a == "settings" and ok:
        add("config", "", src="button", args={"key": "autorun.settings", "patch": detail[:300]})
    return out


def run_once(ledger_path=None, tasks=None):
    """续读流水并翻译，再扫一遍任务补结束事件。返回写了几条事件。两个参数是给测试注入用的。"""
    if ledger_path is None or tasks is None:
        import autorun
        ledger_path = ledger_path or autorun.LEDGER
        tasks = dict(autorun.S.get("tasks") or {}) if tasks is None else tasks
    state = store.load_json(_state_file(), {})
    if not isinstance(state, dict):
        state = {}
    per = state.setdefault("tasks", {})
    recs, offset = store.read_jsonl(ledger_path, int(state.get("offset") or 0))
    events = []
    for rec in recs:
        try:
            tid = str(rec.get("task") or "-")
            if tid == "-":
                events += translate_loose(rec)
            elif tid in tasks:
                events += translate(rec, tasks[tid], per.setdefault(tid, {}))
        except Exception as ex:          # 一条翻不了不能卡住后面的
            extend.note_error("oplog_bridge:translate", ex)
    for tid, t in tasks.items():
        try:
            if tid in per or t.get("status") in ("done", "rejected", "cancelled"):
                events += closing(t, per.setdefault(tid, {}))
        except Exception as ex:
            extend.note_error("oplog_bridge:closing", ex)
    for e in events:
        oplog.write(e)
    state["offset"] = offset
    state["tasks"] = {tid: s for tid, s in per.items() if tid in tasks}
    store.save_json(_state_file(), state)
    return len(events)


@extend.loop(20, "oplog_bridge")
def tick():
    run_once()
