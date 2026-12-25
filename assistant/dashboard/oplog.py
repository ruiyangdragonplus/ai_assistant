"""统一操作流水：不论操作从哪里来，都记一条能统计的事件（需求文档 3.2、3.5）。

存储是数据目录 oplog/<年>-<月>.jsonl，一行一个事件，只追加、不修改；要更正就再记一条。
统计按「事项」计，不按动作计：fold() 把事件折叠成事项，并把旁观采集到的手动操作和助手做的对账。

事件的字段：
  v 格式版本　ts 发生时间（秒）　ev 事件种类　item 事项标识（「类:对象」）
  project 项目　op 操作类型　title 给人看的短标题（不超过 60 字，只用于界面，不进提示词）
  src 来源　rung 阶梯 1-4　who 谁做的　by 使用者的介入种类
  end 怎么结束的（done / abandoned / cancelled）　outcome 结果分类　reason 取消原因
  est_s 预估耗时　dur_s 实际耗时　cost 花费
  refs 对象的标识　args 参数　note 简短说明（不超过 200 字，不放群聊原文和工单正文）　uid 去重用
"""
import os
import re
import time

import store

VERSION = 1

EVENTS = ("open", "act", "intervene", "close", "incident", "observe", "config", "feedback")
OUTCOMES = ("done", "clarified", "handed_off", "done_by_others", "invalid", "wrong")
REASONS = ("did_it_myself", "testing", "too_slow", "misassigned")
BYS = ("approve", "edit", "rework", "abandon", "takeover", "confirm_start", "decline_start")
SOURCES = ("voice", "text", "button", "card", "auto", "timer", "observe")
WHO = ("manual", "assisted", "assistant")          # 顺序即优先级：后面的盖过前面的
ENDS = ("done", "abandoned", "cancelled")
KINDS = ("ticket", "build", "msg", "op", "task", "work", "chat")
CHAT_PREFIX = "chat:"                              # 对话这一种事项没有「做完」：不进完成、介入这些数，每周汇总里另算
REF_KINDS = ("ticket", "build", "job", "commit", "session", "task", "msg")

QUALITY_ISSUES = ("wrong",)                        # 只有「真正做错」算质量问题
COMPLETED = ("done", "clarified", "handed_off")    # 算「做完了一件事」的结果
FIRST_PASS_BREAKERS = ("rework", "edit", "takeover")

NAMES = {
    "outcomes": {"done": "完成", "clarified": "已澄清无需处理", "handed_off": "已转交",
                 "done_by_others": "他人已处理", "invalid": "需求不成立", "wrong": "真正做错"},
    "reasons": {"did_it_myself": "自己做了", "testing": "测试功能", "too_slow": "等不及", "misassigned": "派错了"},
    "bys": {"approve": "通过", "edit": "修改", "rework": "打回", "abandon": "放弃", "takeover": "接管",
            "confirm_start": "同意开工", "decline_start": "拒绝开工"},
    "sources": {"voice": "口述", "text": "打字", "button": "按钮", "card": "卡片", "auto": "自动",
                "timer": "定时", "observe": "旁观"},
    "who": {"assistant": "助手完成", "assisted": "从助手入口进、本人在对话里做", "manual": "手动"},
    "kinds": {"ticket": "工单", "build": "构建", "msg": "消息", "op": "标准操作", "task": "任务", "work": "零散手工活", "chat": "对话"},
    "rungs": {"1": "即兴", "2": "标准操作", "3": "一键", "4": "自动"},
    "ends": {"done": "完成", "abandoned": "放弃", "cancelled": "停止"},
}

_FIELDS = ("project", "op", "title", "src", "rung", "who", "by", "end", "outcome", "reason",
           "est_s", "dur_s", "cost", "refs", "args", "note", "uid")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})\.jsonl$")


def item_key(kind, obj):
    if kind not in KINDS:
        raise ValueError("不认识的事项类别：" + str(kind))
    return f"{kind}:{str(obj).strip()}"


def _dir():
    return store.path("oplog")


def _month_file(ts):
    return os.path.join(_dir(), time.strftime("%Y-%m", time.localtime(ts)) + ".jsonl")


def _check(name, value, allowed):
    if value is not None and value not in allowed:
        raise ValueError(f"{name} 不认识：{value!r}")


def build(ev, item, *, ts=None, **fields):
    """组一条事件并校验，不写盘。record() 和批量写入都用它。"""
    _check("ev", ev, EVENTS)
    item = str(item or "")
    if ev not in ("config", "feedback"):
        if ":" not in item or item.split(":", 1)[0] not in KINDS or not item.split(":", 1)[1]:
            raise ValueError("事项标识不对：" + repr(item))
    unknown = set(fields) - set(_FIELDS)
    if unknown:
        raise ValueError("不认识的字段：" + "、".join(sorted(unknown)))
    _check("outcome", fields.get("outcome"), OUTCOMES)
    _check("reason", fields.get("reason"), REASONS)
    _check("by", fields.get("by"), BYS)
    _check("src", fields.get("src"), SOURCES)
    _check("who", fields.get("who"), WHO)
    _check("end", fields.get("end"), ENDS)
    _check("rung", fields.get("rung"), (1, 2, 3, 4))
    rec = {"v": VERSION, "ts": float(ts if ts is not None else time.time()), "ev": ev, "item": item}
    for k in _FIELDS:
        v = fields.get(k)
        if v is None or v == "" or v == {} or v == []:
            continue
        if k == "note":
            v = str(v)[:200]
        elif k == "title":
            v = str(v)[:60]
        elif k in ("cost", "est_s", "dur_s"):
            v = round(float(v), 4)
        elif k == "refs":
            v = {rk: sorted({str(x) for x in (rv if isinstance(rv, (list, tuple, set)) else [rv]) if str(x)})
                 for rk, rv in v.items() if rk in REF_KINDS and rv}
            v = {rk: rv for rk, rv in v.items() if rv}
            if not v:
                continue
        rec[k] = v
    return rec


def write(rec):
    store.append_jsonl(_month_file(rec["ts"]), rec)
    return rec


def record(ev, item, *, ts=None, **fields):
    return write(build(ev, item, ts=ts, **fields))


def load(start_ts=None, end_ts=None):
    """读这段时间涉及的月份文件里的事件，按时间排序。两头都不给就是全部。"""
    try:
        names = sorted(n for n in os.listdir(_dir()) if _MONTH_RE.match(n))
    except OSError:
        return []
    lo = time.strftime("%Y-%m", time.localtime(start_ts)) if start_ts is not None else ""
    hi = time.strftime("%Y-%m", time.localtime(end_ts)) if end_ts is not None else "9999-99"
    out, seen = [], set()
    for n in names:
        if not (lo <= n[:7] <= hi):
            continue
        recs, _ = store.read_jsonl(os.path.join(_dir(), n))
        for r in recs:
            ts = r.get("ts")
            if not isinstance(ts, (int, float)) or r.get("ev") not in EVENTS:
                continue
            uid = r.get("uid")
            if uid:
                if uid in seen:     # 带 uid 的事件重复写了也只算一次（写入方中途出错重跑时会发生）
                    continue
                seen.add(uid)
            if (start_ts is not None and ts < start_ts) or (end_ts is not None and ts >= end_ts):
                continue
            out.append(r)
    out.sort(key=lambda r: r["ts"])
    return out


# ---------- 折叠成事项 ----------

def _norm_ref(kind, v):
    v = str(v).strip()
    if kind == "commit":
        return v[:7].lower()
    if kind == "ticket":
        return v.upper()
    return v


def _refs_of(e):
    """一条事件带的对象标识，连同事项标识本身隐含的那一个。"""
    out = set()
    for k, vs in (e.get("refs") or {}).items():
        if k in REF_KINDS:
            for v in vs if isinstance(vs, list) else [vs]:
                out.add((k, _norm_ref(k, v)))
    kind, _, obj = str(e.get("item") or "").partition(":")
    if kind in ("ticket", "build", "msg") and obj:
        out.add((kind, _norm_ref(kind, obj)))
    return out


def _new_item(key):
    return {"item": key, "kind": key.split(":", 1)[0], "project": "", "op": "", "title": "", "src": "", "rung": 0,
            "who": "", "opened_ts": None, "closed_ts": None, "status": "open", "end": "", "outcome": "", "reason": "",
            "interventions": [], "incidents": [], "acts": 0, "cost": 0.0, "work_s": 0.0, "est_s": 0.0,
            "refs": {}, "observed": [], "matched": 0, "events": 0}


def _add_refs(it, e):
    for k, v in _refs_of(e):
        it["refs"].setdefault(k, set()).add(v)


def fold(events, build_match_s=1800):
    """把事件折叠成事项，返回 {事项标识: 事项}。

    对账：旁观到的手动操作，对象标识和某个非手动事项相交的，并进那个事项，不再算手动；
    旁观到的构建，如果同名构建任务在它之前 build_match_s 秒内被助手触发过，也并进去。
    """
    groups = {}
    for e in sorted((e for e in events if e.get("item") and e.get("ev") not in ("config", "feedback")),
                    key=lambda e: e["ts"]):
        groups.setdefault(e["item"], []).append(e)

    # 非手动事项的对象标识索引；助手触发构建的记录
    index, triggers, real = {}, [], set()
    for key, evs in groups.items():
        if not any(e["ev"] in ("open", "act", "close", "intervene") for e in evs):
            continue
        real.add(key)
        for e in evs:
            if e["ev"] == "observe":
                continue
            for ref in _refs_of(e):
                index.setdefault(ref, key)
            if e["ev"] == "act":
                for job in (e.get("refs") or {}).get("job") or []:
                    triggers.append((str(job), e["ts"], key))

    moved = {}          # 事项 -> 并进来的旁观事件
    for key, evs in list(groups.items()):
        if key in real:
            continue
        keep = []
        for e in evs:
            if e["ev"] != "observe":
                keep.append(e)
                continue
            target = next((index[r] for r in _refs_of(e) if r in index), None)
            if not target and key.startswith("build:"):
                job = str((e.get("args") or {}).get("job") or "")
                target = next((k for j, t0, k in triggers if j == job and 0 <= e["ts"] - t0 <= build_match_s), None)
            if target:
                moved.setdefault(target, []).append(e)
            else:
                keep.append(e)
        groups[key] = keep

    items = {}
    for key, evs in groups.items():
        evs = sorted(evs + moved.get(key, []), key=lambda e: e["ts"])
        if not evs:
            continue
        is_real = key in real
        if not is_real and not any(e["ev"] == "observe" for e in evs):
            continue        # 只有事故记录、没有任何人做过事的，不算一个事项
        it = _new_item(key)
        rank, rank_act = -1, -1
        for e in evs:
            it["events"] += 1
            ev = e["ev"]
            for f in ("project", "op", "title", "src"):
                if e.get(f) and not it[f] and ev != "observe":
                    it[f] = e[f]
            if e.get("who") in WHO and ev != "observe":
                rank = max(rank, WHO.index(e["who"]))
                if ev == "act":
                    rank_act = max(rank_act, WHO.index(e["who"]))
            if e.get("rung") and ev != "observe":
                it["rung"] = int(e["rung"])
            it["cost"] += float(e.get("cost") or 0)
            it["work_s"] += float(e.get("dur_s") or 0)
            if e.get("est_s"):
                it["est_s"] = float(e["est_s"])
            _add_refs(it, e)
            if ev == "observe":
                if is_real:
                    it["matched"] += 1
                else:
                    it["observed"].append({"ts": e["ts"], "source": (e.get("args") or {}).get("source") or ""})
                    for f in ("project", "op", "title"):
                        if e.get(f) and not it[f]:
                            it[f] = e[f]
                continue
            if ev in ("open", "act"):
                if it["status"] != "open":      # 结束之后又动了：回到进行中，之前的事故记录保留
                    it.update(status="open", closed_ts=None, end="", outcome="", reason="")
                if it["opened_ts"] is None:
                    it["opened_ts"] = e["ts"]
                if ev == "act":
                    it["acts"] += 1
            elif ev == "intervene":
                it["interventions"].append({"ts": e["ts"], "by": e.get("by") or "", "src": e.get("src") or ""})
                if it["opened_ts"] is None:
                    it["opened_ts"] = e["ts"]
            elif ev == "close":
                if it["opened_ts"] is None:
                    it["opened_ts"] = e["ts"]
                if it["closed_ts"] is None:
                    it["closed_ts"] = e["ts"]
                for f in ("end", "outcome", "reason"):
                    if e.get(f):
                        it[f] = e[f]
                it["status"] = "cancelled" if (it["end"] == "cancelled" or it["reason"]) and not it["outcome"] else "closed"
            elif ev == "incident":
                it["incidents"].append({"ts": e["ts"], "note": e.get("note") or ""})
        if is_real:
            # 排了队没开工、后来本人在对话里做完的：动手的是本人，不能因为助手开过头就算助手的
            it["who"] = WHO[rank_act] if rank_act >= 0 else WHO[rank] if rank >= 0 else "assistant"
        else:
            # 纯手动的事：看到的时候已经做完了
            it.update(who="manual", src="observe", status="closed", end="done", outcome="done",
                      opened_ts=evs[0]["ts"], closed_ts=evs[-1]["ts"])
        it["cost"] = round(it["cost"], 4)
        it["refs"] = {k: sorted(v) for k, v in it["refs"].items()}
        items[key] = it
    return items


def items(start_ts=None, end_ts=None, build_match_s=1800):
    return fold(load(start_ts, end_ts), build_match_s)
