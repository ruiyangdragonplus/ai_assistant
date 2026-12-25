"""每周成效统计：从统一操作流水算出一周的数字，存成快照，生成每周汇总的文字（需求文档第 6 节）。

- 一周是本地时间的周一零点到下周一零点，标签用 ISO 周（形如 2026-W52）；
- compute() 只看这一周结束之前的事件，所以重算过去的某一周，结果不受之后发生的事影响；
- 比率都按结果分类算（需求文档 3.5）：只有「真正做错」计入质量问题；分母为 0 的比率是空（None），不是 0；
- 快照存数据目录 stats/weekly/<周标签>.json，可以重算，重算会覆盖；
- 每周汇总发没发过记在 stats/state.json。真正的发送出口由后台主程序绑定到 extend.CTX.send_week_card，
  没绑定时调了什么都不会发生，也不会记成已发。
"""
import datetime
import re
import statistics
import time

import conf
import extend
import oplog
import store

DAY_S = 86400
TOP_N = 3                     # 「最费手的三类事」「手动做的前三类事」各列几条
INCIDENT_LIST_MAX = 20        # 结果里最多带几条事故明细；件数（count）不受这个限制
EFFORT_BYS = ("rework", "edit", "takeover", "abandon")       # 算「费手」的介入：打回、修改、接管、放弃（需求文档 6.5）
JUDGED = ("done",) + oplog.QUALITY_ISSUES                    # 一次通过率的分母：结果是完成或真正做错的
SELF_DONE = "did_it_myself"   # 取消原因「自己做了」：算使用者手动做了一件
CARD_TIME_DEFAULT = "1 10:00"
BIG = ("caught_rate", "first_pass_rate", "incidents", "interventions")      # 三个大数（第二个大数有两个数）

_LABEL_RE = re.compile(r"([0-9]{4})-W([0-9]{2})")
_CARD_TIME_RE = re.compile(r"([1-7]) ([01]?[0-9]|2[0-3]):([0-5][0-9])")


# ---------- 配置项 ----------

def _check_card_time(v):
    return "" if _CARD_TIME_RE.fullmatch(v) else "要写成「周几 时:分」，周一是 1、周日是 7，例如 1 10:00"


def _between(lo, hi):
    return lambda v: "" if lo <= v <= hi else f"要在 {lo} 到 {hi} 之间"


conf.define("stats.week_card", False, scope="personal", label="每周汇总发钉钉",
            help="打开后，每周到了设定的时间，把上一周的汇总发给本人；关着时只在面板的成效页上看。")
conf.define("stats.week_card_time", CARD_TIME_DEFAULT, scope="personal", check=_check_card_time,
            label="每周汇总的发送时间",
            help="写成「周几 时:分」，周一是 1、周日是 7。默认 1 10:00，也就是周一上午十点。")
conf.define("stats.baseline_weeks", 4, scope="personal", check=_between(1, 26), label="基线期周数",
            help="开始统计后的头几周只记录、不设目标。可以填 1 到 26。")
conf.define("stats.target_weeks", 3, scope="personal", check=_between(1, 26), label="连续达标周数",
            help="一个目标连续达到这么多周以后，请使用者确认。可以填 1 到 26。")
conf.define("stats.unclassified_days", 14, scope="personal", check=_between(1, 90), label="待分类清单往回看的天数",
            help="待分类清单列出最近这么多天里结束、还没选结果分类或取消原因的事。可以填 1 到 90。")
conf.define("stats.lookback_days", 120, scope="personal", check=_between(30, 730), label="统计往回读流水的天数",
            help="算一周的数字时，往回多读这么多天的流水，用来把跨周的事折叠完整。比这更早开始的事会算不全。可以填 30 到 730。")


# ---------- 小工具 ----------

def _now():
    """现在的时间。单独放一个函数，测试里好替换。"""
    return time.time()


def _conf(key, default):
    """取一项配置。这一项还没登记（登记它的模块没有加载）时用 default。"""
    try:
        return conf.get(key)
    except KeyError:
        return default


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _ratio(a, b):
    return round(a / b, 4) if b else None


def _lookback_s():
    return _conf("stats.lookback_days", 120) * DAY_S


def _is_chat(e):
    return str(e.get("item") or "").startswith(oplog.CHAT_PREFIX)


def _fold(events):
    """折叠成事项。助手触发构建后多久之内的同名构建算助手的，是旁观采集那个模块登记的配置。对话那一种不在这里面。"""
    return list(oplog.fold([e for e in events if not _is_chat(e)],
                           build_match_s=_conf("observe.build_match_min", 30) * 60).values())


def _manual(it):
    """算作使用者手动做的事：旁观到的纯手动事项，加上使用者说「自己做了」的。"""
    return it["who"] == "manual" or it["reason"] == SELF_DONE


# ---------- 周 ----------

def _monday(ts):
    d = datetime.date.fromtimestamp(ts)
    return d - datetime.timedelta(days=d.weekday())


def _midnight(d):
    return datetime.datetime.combine(d, datetime.time.min).timestamp()


def _week(monday, back=0):
    """从某个周一的日期得到 (周一零点, 下周一零点, 标签)；back 是往前数几周。按日历算，不按秒数加减。"""
    monday = monday - datetime.timedelta(days=7 * back)
    iso = monday.isocalendar()          # ISO 周：跨年的那一周归到它的周四所在的年
    return _midnight(monday), _midnight(monday + datetime.timedelta(days=7)), f"{iso[0]:04d}-W{iso[1]:02d}"


def week_of(ts=None):
    """ts（不给就是现在）所在的那一周：(周一零点, 下周一零点, 标签)，按本地时间。"""
    return _week(_monday(_now() if ts is None else ts))


def week_from_label(label):
    """标签 → (周一零点, 下周一零点, 标签)。格式不对，或者那一年没有这一周，抛 ValueError。"""
    m = _LABEL_RE.fullmatch(label) if isinstance(label, str) else None
    if not m:
        raise ValueError("周标签要形如 2026-W52：" + repr(label)[:40])
    try:
        return _week(datetime.date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1))
    except (ValueError, OverflowError, OSError):
        raise ValueError("没有这一周：" + label) from None


# ---------- 一周的数字 ----------

def compute(start_ts, end_ts, events=None):
    """算 [start_ts, end_ts) 这一周的数字。events 不给就从流水读，往回多读 stats.lookback_days 天。"""
    if events is None:
        events = oplog.load(start_ts - _lookback_s(), end_ts)
    # 只用这一周结束之前的事件：重算过去的某一周，结果不受之后发生的事影响
    events = [e for e in events if _is_num(e.get("ts")) and e["ts"] < end_ts]
    # 对话单独算：它没有「做完」，混进来会把完成几件、还开着几件、花费这些数冲大
    talk = [e for e in events if _is_chat(e)]
    events = [e for e in events if not _is_chat(e)]
    talk_acts = [e for e in talk if e.get("ev") == "act" and e["ts"] >= start_ts]
    items = _fold(events)

    def in_week(ts):
        return ts is not None and start_ts <= ts < end_ts

    closed = [it for it in items if in_week(it["closed_ts"])]       # 算进本周的事项：结束时间落在本周的
    done = [it for it in closed if it["who"] == "assistant" and it["outcome"] == "done"]

    # 接住了多少。一件事只进一个桶：使用者说「自己做了」的算手动做了一件，不再算助手完成的
    manual = [it for it in closed if _manual(it)]
    finished = [it for it in closed if not _manual(it) and it["outcome"] in oplog.COMPLETED]
    n_assistant = sum(1 for it in finished if it["who"] == "assistant")
    n_assisted = sum(1 for it in finished if it["who"] == "assisted")
    n_all = n_assistant + n_assisted + len(manual)

    # 一次通过率。分母只有结果是「完成」或「真正做错」的助手事项；已澄清、已转交、他人已处理、需求不成立的
    # 不进分母，放弃了一件本来就不该做的事不算质量问题（需求文档 3.5 要纠正的口径）。
    # 事项的 interventions 是全部历史。本来只该看这件事最近一次开始之后的介入，但 fold 给的 opened_ts
    # 是第一次开始的时间，分不出哪些介入发生在重新开始之前，所以直接用全部介入记录判断：
    # 一件事只要被打回、修改或接管过，后来再完成也不算一次通过。
    judged = [it for it in closed if it["who"] == "assistant" and it["outcome"] in JUDGED]
    passed = [it for it in judged if it["outcome"] == "done"
              and not any(i["by"] in oplog.FIRST_PASS_BREAKERS for i in it["interventions"])]

    # 介入次数按介入发生的时间算，不管这件事是不是本周结束的
    by = {b: 0 for b in oplog.BYS}
    n_interventions = 0
    effort = {}             # (操作类型, 项目) -> [费手的介入次数, 有这类介入的事项数]
    for it in items:
        hard = 0
        for i in it["interventions"]:
            if not in_week(i["ts"]):
                continue
            n_interventions += 1
            if i["by"] in by:
                by[i["by"]] += 1
            if i["by"] in EFFORT_BYS:
                hard += 1
        if hard:
            g = effort.setdefault((it["op"], it["project"]), [0, 0])
            g[0] += hard
            g[1] += 1

    # 事故：只算助手经手的事。纯手动的事出了问题不是助手的事故
    incidents = sorted(({"item": it["item"], "ts": i["ts"], "note": i["note"], "project": it["project"]}
                        for it in items if it["who"] != "manual" for i in it["incidents"] if in_week(i["ts"])),
                       key=lambda r: (r["ts"], r["item"]))

    rungs = {str(r): 0 for r in (1, 2, 3, 4)}
    outcomes = dict({o: 0 for o in oplog.OUTCOMES}, unclassified=0)
    for it in closed:
        if it["who"] == "manual":
            continue
        if it["outcome"] in oplog.COMPLETED and str(it["rung"]) in rungs:
            rungs[str(it["rung"])] += 1
        if it["outcome"] in oplog.OUTCOMES:
            outcomes[it["outcome"]] += 1
        elif not it["outcome"] and it["status"] == "closed":
            outcomes["unclassified"] += 1

    cancelled = [it for it in closed if it["status"] == "cancelled"]
    reasons = {r: 0 for r in oplog.REASONS}
    for it in cancelled:
        if it["reason"] in reasons:
            reasons[it["reason"]] += 1

    spans = [it["closed_ts"] - it["opened_ts"] for it in done]
    bias = [(it["work_s"] - it["est_s"]) / it["est_s"] for it in done if it["est_s"] > 0]

    manual_groups = {}
    for it in manual:
        k = (it["kind"], it["project"], it["op"])
        manual_groups[k] = manual_groups.get(k, 0) + 1

    return {
        "week": week_of(start_ts)[2],
        "start": datetime.date.fromtimestamp(start_ts).isoformat(),
        "end": datetime.date.fromtimestamp(end_ts - 1).isoformat(),          # 周日那天
        "generated_ts": _now(),
        "caught": {"assistant": n_assistant, "assisted": n_assisted, "manual": len(manual),
                   "rate": _ratio(n_assistant, n_all), "entry_rate": _ratio(n_assistant + n_assisted, n_all)},
        "attention": {"first_pass_rate": _ratio(len(passed), len(judged)), "passed": len(passed),
                      "judged": len(judged), "interventions": n_interventions, "by": by},
        "incidents": {"count": len(incidents), "list": incidents[:INCIDENT_LIST_MAX]},
        "rungs": rungs,
        "duration": {"median_s": int(round(statistics.median(spans))) if spans else None,
                     "est_bias": round(statistics.median(bias), 4) if bias else None, "samples": len(spans)},
        # 周总花费从原始事件算、按事件的时间归周：一件事可能跨周，花费各归各周
        "cost": {"total": round(sum((float(e.get("cost") or 0) for e in events if e["ts"] >= start_ts), 0.0), 4),
                 "per_done": round(sum(it["cost"] for it in done) / len(done), 4) if done else None},
        "outcomes": outcomes,
        "cancelled": {"total": len(cancelled), "reasons": reasons,
                      "unclassified": sum(1 for it in cancelled if not it["reason"])},
        "top_effort": [{"op": k[0], "project": k[1], "interventions": v[0], "items": v[1]}
                       for k, v in sorted(effort.items(), key=lambda kv: (-kv[1][0], kv[0]))[:TOP_N]],
        "top_manual": [{"kind": k[0], "project": k[1], "op": k[2], "items": n}
                       for k, n in sorted(manual_groups.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_N]],
        "items": {"closed": len(closed), "open": sum(1 for it in items if it["status"] == "open")},
        "chat": {"chats": len({e["item"] for e in talk_acts}), "turns": len(talk_acts),
                 "cost": round(sum((float(e.get("cost") or 0) for e in talk_acts), 0.0), 4)},
    }


# ---------- 快照与走势 ----------

def _snap_path(label):
    return store.path("stats", "weekly", label + ".json")


def snapshot(label=None, save=True):
    """算一周（不给就是本周）并存成快照。同一周重算会覆盖。"""
    start_ts, end_ts, label = week_of() if label is None else week_from_label(label)
    res = compute(start_ts, end_ts)
    if save:
        store.save_json(_snap_path(label), res)
    return res


def load_snapshot(label, final_only=False):
    """读一周的快照。没有、读不出来、或者标签不对，都返回 None。

    final_only：只认这一周过完以后才生成的快照。周还没过完时存的那一份数字不全，不能当定稿用。
    """
    try:
        _, end_ts, label = week_from_label(label)
    except ValueError:
        return None
    data = store.load_json(_snap_path(label), None)
    if not isinstance(data, dict):
        return None
    if final_only and not (_is_num(data.get("generated_ts")) and data["generated_ts"] >= end_ts):
        return None
    return data


def _big(res):
    """取三个大数。res 可以是 compute() 的结果，也可以是 history() 的一行。"""
    res = res if isinstance(res, dict) else {}
    if "caught_rate" in res:
        return {k: res.get(k) for k in BIG}
    att = res.get("attention") or {}
    return {"caught_rate": (res.get("caught") or {}).get("rate"), "first_pass_rate": att.get("first_pass_rate"),
            "incidents": (res.get("incidents") or {}).get("count"), "interventions": att.get("interventions")}


def _row(res):
    """走势图要用的那几个数"""
    return dict(_big(res), week=res.get("week"), start=res.get("start"),
                entry_rate=(res.get("caught") or {}).get("entry_rate"),
                cost_total=(res.get("cost") or {}).get("total"), closed=(res.get("items") or {}).get("closed"))


def history(n=8, upto_label=None):
    """从 upto_label（默认本周）往前 n 周，从旧到新。过完的周有快照就读快照；没有的现算，不存。"""
    last = _monday((week_of() if upto_label is None else week_from_label(upto_label))[0])
    weeks = [_week(last, back) for back in range(max(0, int(n)) - 1, -1, -1)]
    look, pool, out = _lookback_s(), None, []
    for start_ts, end_ts, label in weeks:
        res = load_snapshot(label, final_only=True)
        if res is None:
            if pool is None:           # 流水只读一次，各周从里面取自己要的那一段，结果和单独算这一周相同
                pool = oplog.load(weeks[0][0] - look, weeks[-1][1])
            res = compute(start_ts, end_ts, [e for e in pool if e["ts"] >= start_ts - look])
        out.append(_row(res))
    return out


def delta(cur, prev):
    """三个大数与上周的差。任何一边没有数，差值就是 None。"""
    a, b = _big(cur), _big(prev)
    out = {}
    for k in BIG:
        if _is_num(a.get(k)) and _is_num(b.get(k)):
            out[k] = round(a[k] - b[k], 4) if k.endswith("_rate") else a[k] - b[k]
        else:
            out[k] = None
    return out


# ---------- 待分类 ----------

def unclassified(days=None, now=None):
    """最近 days 天里结束、还没分类的事项，从新到旧。need 说明缺的是结果分类（outcome）还是取消原因（reason）。"""
    now = _now() if now is None else now
    since = now - (_conf("stats.unclassified_days", 14) if days is None else days) * DAY_S
    out = []
    for it in _fold(oplog.load(since - _lookback_s(), None)):       # 不设上限：刚补记的分类马上生效
        if it["who"] == "manual" or it["closed_ts"] is None or it["closed_ts"] < since:
            continue
        if it["status"] == "closed" and not it["outcome"]:
            need = "outcome"
        elif it["status"] == "cancelled" and not it["reason"]:
            need = "reason"
        else:
            continue
        out.append({"item": it["item"], "kind": it["kind"], "project": it["project"], "op": it["op"],
                    "title": it["title"], "closed_ts": it["closed_ts"], "end": it["end"], "need": need})
    out.sort(key=lambda r: (-r["closed_ts"], r["item"]))
    return out


# ---------- 每周汇总的文字 ----------

def _pct(v):
    return f"{v * 100:.1f}%" if _is_num(v) else "暂无数据"


def _money(v):
    return f"${v:.2f}" if _is_num(v) else "暂无数据"


def _vs_rate(d):
    """比率与上周的差，用百分点"""
    if d is None:
        return "，上周暂无数据"
    if abs(d) < 0.0005:
        return "，与上周持平"
    return f"，比上周{'高' if d > 0 else '低'} {abs(d) * 100:.1f} 个百分点"


def _vs_count(d, unit):
    if d is None:
        return "，上周暂无数据"
    if d == 0:
        return "，与上周持平"
    return f"，比上周{'多' if d > 0 else '少'} {abs(d)} {unit}"


def _group(op, project):
    return f"{op or '未标明操作'}（{project or '未归项目'}）"


def summary_text(cur, prev=None):
    """每周汇总的文字，纯文本，给人看。cur 是这一周的数字，prev 是它前一周的（可以没有）。不带表情符号。"""
    cur = cur if isinstance(cur, dict) else {}
    big, d = _big(cur), delta(cur, prev)
    caught, att = cur.get("caught") or {}, cur.get("attention") or {}
    lines = [f"每周汇总 {cur.get('week') or ''}（{cur.get('start') or ''} 至 {cur.get('end') or ''}）", "", "一、三个大数"]

    if _is_num(big["caught_rate"]):
        s = (f"1. 接住了多少：{_pct(big['caught_rate'])}{_vs_rate(d['caught_rate'])}。"
             f"助手完成 {caught.get('assistant', 0)} 件，入口内完成 {caught.get('assisted', 0)} 件，"
             f"手动 {caught.get('manual', 0)} 件")
        if _is_num(caught.get("entry_rate")):
            s += f"；算上入口内完成的是 {_pct(caught['entry_rate'])}"
        lines.append(s + "。")
    else:
        lines.append("1. 接住了多少：暂无数据。")

    if _is_num(big["first_pass_rate"]):
        s = (f"2. 要使用者管多少：一次通过率 {_pct(big['first_pass_rate'])}"
             f"（{att.get('judged', 0)} 件里 {att.get('passed', 0)} 件一次通过）{_vs_rate(d['first_pass_rate'])}")
    else:
        s = "2. 要使用者管多少：一次通过率暂无数据"
    if _is_num(big["interventions"]):
        s += f"；本周介入 {big['interventions']} 次{_vs_count(d['interventions'], '次')}。"
    else:
        s += "；介入次数暂无数据。"
    lines.append(s)

    if not _is_num(big["incidents"]):
        lines.append("3. 出没出事：暂无数据。")
    elif big["incidents"] == 0:
        lines.append(f"3. 出没出事：没有事故{_vs_count(d['incidents'], '起')}。")
    else:
        lines.append(f"3. 出没出事：事故 {big['incidents']} 起{_vs_count(d['incidents'], '起')}。")

    bys = "、".join(oplog.NAMES["bys"][b] for b in EFFORT_BYS)
    lines += ["", "二、本周最费手的三类事"]
    top = cur.get("top_effort") or []
    for i, g in enumerate(top, 1):
        lines.append(f"{i}. {_group(g.get('op'), g.get('project'))}：{bys}共 {g.get('interventions', 0)} 次，"
                     f"涉及 {g.get('items', 0)} 件")
    if not top:
        lines.append("本周没有" + bys + "的记录。")

    lines += ["", "三、本周手动做的前三类事"]
    top = cur.get("top_manual") or []
    for i, g in enumerate(top, 1):
        kind = oplog.NAMES["kinds"].get(g.get("kind"), g.get("kind") or "未标明类别")
        lines.append(f"{i}. {kind}：{_group(g.get('op'), g.get('project'))}，{g.get('items', 0)} 件")
    if not top:
        lines.append("本周没有记到手动做的事。")

    cost = cur.get("cost") or {}
    s = f"本周共 {_money(cost.get('total'))}" if _is_num(cost.get("total")) else "本周花费暂无数据"
    if _is_num(cost.get("per_done")):
        s += f"，助手做完的事平均每件 {_money(cost['per_done'])}。"
    else:
        s += "；助手做完的事平均每件花费暂无数据。"
    lines += ["", "四、花费", s]

    n1, n2 = (cur.get("outcomes") or {}).get("unclassified"), (cur.get("cancelled") or {}).get("unclassified")
    lines += ["", "五、待分类"]
    if not _is_num(n1) or not _is_num(n2):
        lines.append("暂无数据。")
    elif n1 + n2 == 0:
        lines.append("本周结束的事都已分类。")
    else:
        lines.append(f"本周结束的事里有 {n1 + n2} 件还没分类（{n1} 件待选结果，{n2} 件待选取消原因），可以在成效页补选。")
    lines += _demotion_lines(cur)
    return "\n".join(lines)


def _demotion_lines(cur):
    """这一周有降级才多出一节；没有时汇总的文字和原来一样"""
    try:
        import ladder                  # 放在函数里：ladder 要用这个模块，不能互相在顶层引入
        start_ts, end_ts, _ = week_from_label(cur.get("week"))
        rows = ladder.week_lines(start_ts, end_ts)
    except Exception:
        return []
    return ["", "六、降级记录"] + rows if rows else []


# ---------- 后台循环 ----------

def _state_path():
    return store.path("stats", "state.json")


def _card_due_ts(week_start_ts):
    """这一周该发汇总的时刻"""
    m = (_CARD_TIME_RE.fullmatch(str(_conf("stats.week_card_time", CARD_TIME_DEFAULT)))
         or _CARD_TIME_RE.fullmatch(CARD_TIME_DEFAULT))
    day = _monday(week_start_ts) + datetime.timedelta(days=int(m.group(1)) - 1)
    return datetime.datetime.combine(day, datetime.time(int(m.group(2)), int(m.group(3)))).timestamp()


def _send_card(now, this_week, last_week, last):
    """到点把上一周的汇总交给发送出口。返回这一步的结果代号。"""
    if not _conf("stats.week_card", False):
        return "off"
    if now < _card_due_ts(this_week[0]):
        return "not_due"
    state = store.load_json(_state_path(), {})
    state = state if isinstance(state, dict) else {}
    if state.get("card_sent") == this_week[2]:
        return "already_sent"
    if last is None:                    # 补快照那一步出了错：这里自己现算一遍
        last = compute(last_week[0], last_week[1])
    before = _week(_monday(last_week[0]), 1)
    text = summary_text(last, load_snapshot(before[2], final_only=True) or compute(before[0], before[1]))
    if not extend.CTX.send_week_card(text):
        return "not_sent"               # 没有绑定发送出口，或者没发出去：不记，下次再试
    state.update(card_sent=this_week[2], card_sent_ts=now, card_for=last_week[2])
    store.save_json(_state_path(), state)
    return "sent"


@extend.loop(600, "opstats")
def tick():
    """后台循环：补上一周的快照；到点发上一周的汇总。任何一步出错都不往外抛，记在返回值里，不影响下一次。

    返回 {week, prev, snapshot, card, errors}：
      snapshot  saved 这次补上了 / exists 已经有了 / error 出错
      card      off 开关关着 / not_due 还没到时间 / already_sent 这一周发过了 / sent 这次发了 /
                not_sent 调了发送出口但没发出去 / error 出错
    """
    out = {"week": "", "prev": "", "snapshot": "", "card": "", "errors": []}

    def failed(step, ex):
        out[step] = "error"
        out["errors"].append(f"{step}: {ex!r}"[:300])
        extend.note_error("opstats:" + step, ex)

    try:
        now = _now()
        this_week = week_of(now)
        last_week = _week(_monday(this_week[0]), 1)
        out.update(week=this_week[2], prev=last_week[2])
    except Exception as ex:
        failed("snapshot", ex)
        return out

    last = None
    try:
        last = load_snapshot(last_week[2], final_only=True)
        out["snapshot"] = "exists"
        if last is None:                # 没有，或者只有那一周还没过完时存的半份：算出来存下
            last = snapshot(last_week[2])
            out["snapshot"] = "saved"
    except Exception as ex:
        failed("snapshot", ex)

    try:
        out["card"] = _send_card(now, this_week, last_week, last)
    except Exception as ex:
        failed("card", ex)
    return out
