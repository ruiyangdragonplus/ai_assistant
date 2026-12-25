"""时间预估：按「项目加操作类型」的历史耗时给出中位数和 80 分位；样本不够时只给粗档，不带任何具体数字。

样本直接取自操作流水折出来的事项：助手做完的、有开始和结束时间的。不另存。
"""
import math
import time

import conf
import extend
import oplog

BUCKETS = ("today", "tomorrow", "this_week")
BUCKET_NAMES = {"today": "今天内", "tomorrow": "明天", "this_week": "本周内"}
TODAY_S, TOMORROW_S = 4 * 3600, 24 * 3600


def _at_least(n):
    return lambda v: "" if v >= n else f"不能小于 {n}"


conf.define("estimate.min_samples", 5, scope="personal", check=_at_least(1), label="时间预估：至少要多少次才给具体时间",
            help="同一个项目、同一种操作做完的次数不到这个数时，回执里只说今天内、明天、本周内。")
conf.define("estimate.lookback_days", 90, scope="personal", check=_at_least(1), label="时间预估：只看最近多少天")


def _spans(project, op, now):
    start = now - conf.get("estimate.lookback_days") * 86400
    out = []
    for it in oplog.items(start, now).values():
        if it.get("op") != op or it.get("who") != "assistant" or it.get("outcome") != "done":
            continue
        if project is not None and it.get("project") != project:
            continue
        a, b = it.get("opened_ts"), it.get("closed_ts")
        if a is not None and b is not None and b > a:
            out.append(float(b - a))
    return sorted(out)


def samples(project, op, now=None):
    return _spans(str(project or ""), str(op or ""), now or time.time())


def _quantile(xs, q):
    """xs 已排序。取不小于这个分位的最小样本（偏保守）。"""
    return xs[min(len(xs) - 1, max(0, math.ceil(q * len(xs)) - 1))]


def estimate(project, op, now=None):
    now = now or time.time()
    mine = _spans(str(project or ""), str(op or ""), now)
    if len(mine) >= conf.get("estimate.min_samples"):
        return {"kind": "precise", "median_s": int(_quantile(mine, 0.5)), "p80_s": int(_quantile(mine, 0.8)), "n": len(mine)}
    wide = mine or _spans(None, str(op or ""), now)           # 这个项目没有：看同一种操作在所有项目上的
    if not wide:
        return {"kind": "coarse", "bucket": "this_week", "n": 0}
    p80 = _quantile(wide, 0.8)
    return {"kind": "coarse", "bucket": "today" if p80 <= TODAY_S else "tomorrow" if p80 <= TOMORROW_S else "this_week",
            "n": len(mine)}


def _human(s):
    if s < 90 * 60:
        return f"{max(1, round(s / 60))} 分钟"
    if s < 36 * 3600:
        return f"{round(s / 3600, 1):g} 小时"
    return f"{round(s / 86400, 1):g} 天"


def phrase(est):
    """给回执用的一句话。粗档不带任何数字。"""
    if est.get("kind") == "precise":
        return f"预计 {_human(est['median_s'])}左右，多数情况下不超过 {_human(est['p80_s'])}"
    return "预计" + BUCKET_NAMES.get(est.get("bucket"), BUCKET_NAMES["this_week"]) + "给结果"


@extend.route("GET", "/api/x/estimate")
def api_estimate(query, body):
    est = estimate(query.get("project"), query.get("op"))
    return 200, {"ok": True, "estimate": est, "phrase": phrase(est)}
