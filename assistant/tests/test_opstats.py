"""每周成效统计：周的划分、一周的数字、快照与走势、待分类、汇总的文字、后台循环。全部用合成数据。"""
import copy
import os
import time
from unittest import mock

from _xenv import DataDirCase
import conf
import extend
import oplog
import opstats
import store

H, D = 3600, 86400
P = "DemoProj"


def at(y, m, d, hh=0, mm=0, ss=0):
    """本地时间 → 时间戳"""
    return time.mktime((y, m, d, hh, mm, ss, 0, 0, -1))


PREV = at(2026, 3, 2)       # 2026-W10 的周一零点
WK = at(2026, 3, 9)         # 2026-W11 的周一零点：下面合成数据的「本周」
NEXT = at(2026, 3, 16)      # 2026-W12 的周一零点


def ev(kind, item, dt=0, **f):
    """一条合成事件，dt 是距本周一零点的秒数"""
    return oplog.build(kind, item, ts=WK + dt, **f)


def save(events):
    """把合成事件写进流水"""
    for e in events:
        oplog.record(e["ev"], e["item"], ts=e["ts"], **{k: v for k, v in e.items() if k not in ("v", "ts", "ev", "item")})


def stats(events, start=WK, end=NEXT):
    """算一周，去掉每次都不一样的生成时间"""
    res = opstats.compute(start, end, events)
    res.pop("generated_ts")
    return res


def strip(res):
    return {k: v for k, v in res.items() if k != "generated_ts"}


def now_is(ts):
    return mock.patch.object(opstats, "_now", return_value=ts)


def one_week():
    """合成的一周（2026-W11）。每件事前面的注释写明它是什么情况。"""
    a = dict(who="assistant", project=P, op="task.jira")
    return [
        # 上周开始、上周就完成的一件：不算进本周，花费 0.9 也归上周
        ev("open", "ticket:DEMO-0", -3 * D, rung=1, **a),
        ev("act", "ticket:DEMO-0", -3 * D + 60, cost=0.9, dur_s=100),
        ev("close", "ticket:DEMO-0", -3 * D + 120, end="done", outcome="done"),

        # DEMO-1 助手完成：自动派、全程没有介入（阶梯 4）。接单到完成 1200 秒；预估 600、实际 300
        ev("open", "ticket:DEMO-1", 1 * H, src="auto", rung=4, est_s=600, **a),
        ev("act", "ticket:DEMO-1", 1 * H + 600, cost=0.5, dur_s=300),
        ev("close", "ticket:DEMO-1", 1 * H + 1200, end="done", outcome="done"),
        # 一条事故：DEMO-1 完成以后被测试打回
        ev("incident", "ticket:DEMO-1", 5 * D + 2 * H, note="被测试打回"),

        # DEMO-2 助手完成：同意开工、验收通过各一次，都不破坏一次通过。3600 秒；预估 1000、实际 1500
        ev("open", "ticket:DEMO-2", 2 * H, rung=1, est_s=1000, **a),
        ev("intervene", "ticket:DEMO-2", 2 * H + 60, by="confirm_start", src="card"),
        ev("act", "ticket:DEMO-2", 2 * H + 600, cost=0.3, dur_s=1500),
        ev("intervene", "ticket:DEMO-2", 2 * H + 3000, by="approve", src="card"),
        ev("close", "ticket:DEMO-2", 2 * H + 3600, end="done", outcome="done"),

        # m-1 助手完成：一次标准操作（阶梯 2），验收通过一次。600 秒；没有预估
        ev("open", "msg:m-1", 1 * D, who="assistant", project=P, op="reply", rung=2),
        ev("act", "msg:m-1", 1 * D + 300, cost=0.2, dur_s=60),
        ev("intervene", "msg:m-1", 1 * D + 500, by="approve", src="card"),
        ev("close", "msg:m-1", 1 * D + 600, end="done", outcome="done"),

        # DEMO-3 打回过一次再完成：算完成，但不算一次通过。7200 秒；预估 500、实际 400+200
        ev("open", "ticket:DEMO-3", 1 * D + 1 * H, rung=1, est_s=500, **a),
        ev("act", "ticket:DEMO-3", 1 * D + 1 * H + 600, cost=0.4, dur_s=400),
        ev("intervene", "ticket:DEMO-3", 1 * D + 1 * H + 1800, by="rework", src="button"),
        ev("act", "ticket:DEMO-3", 1 * D + 1 * H + 3600, cost=0.3, dur_s=200),
        ev("intervene", "ticket:DEMO-3", 1 * D + 1 * H + 7000, by="approve", src="card"),
        ev("close", "ticket:DEMO-3", 1 * D + 1 * H + 7200, end="done", outcome="done"),

        # DEMO-4 放弃，分类为需求不成立
        ev("open", "ticket:DEMO-4", 2 * D, rung=1, **a),
        ev("act", "ticket:DEMO-4", 2 * D + 600, cost=0.25),
        ev("intervene", "ticket:DEMO-4", 2 * D + 900, by="abandon", src="button"),
        ev("close", "ticket:DEMO-4", 2 * D + 901, end="abandoned", outcome="invalid"),

        # t-5 放弃，没分类
        ev("open", "task:t-5", 2 * D + 1 * H, who="assistant", project=P, op="task.manual", rung=1),
        ev("act", "task:t-5", 2 * D + 1 * H + 300, cost=0.1),
        ev("intervene", "task:t-5", 2 * D + 1 * H + 600, by="abandon", src="button"),
        ev("close", "task:t-5", 2 * D + 1 * H + 601, end="abandoned"),

        # DEMO-6 停止，原因是自己做了：算使用者手动做了一件
        ev("open", "ticket:DEMO-6", 3 * D, rung=1, **a),
        ev("close", "ticket:DEMO-6", 3 * D + 1 * H, end="cancelled", reason="did_it_myself"),

        # t-7 停止，没选原因
        ev("open", "task:t-7", 3 * D + 2 * H, who="assistant", project=P, op="task.manual", rung=1),
        ev("close", "task:t-7", 3 * D + 2 * H + 60, end="cancelled"),

        # DEMO-8 被改派：任务是停掉的，但结果是已转交，算助手完成了一件
        ev("open", "ticket:DEMO-8", 3 * D + 3 * H, rung=1, **a),
        ev("act", "ticket:DEMO-8", 3 * D + 3 * H + 300, cost=0.15),
        ev("close", "ticket:DEMO-8", 3 * D + 3 * H + 600, end="cancelled", outcome="handed_off"),

        # DEMO-9、DEMO-12 两件纯手动的：旁观采集看到本人流转了工单
        ev("observe", "ticket:DEMO-9", 4 * D, project=P, op="ticket.transition", args={"source": "tickets"}),
        ev("observe", "ticket:DEMO-12", 4 * D + 1 * H, project=P, op="ticket.transition", args={"source": "tickets"}),
        # 手动做的工单被测试打回：不是助手的事故，不计
        ev("incident", "ticket:DEMO-9", 4 * D + 5 * H, note="被测试打回"),

        # m-2 入口内完成：从助手入口进、本人在对话里做完
        ev("open", "msg:m-2", 4 * D + 2 * H, who="assisted", project=P, op="desk", rung=1),
        ev("close", "msg:m-2", 4 * D + 3 * H, end="done", outcome="done"),

        # DEMO-10 上周开始、本周完成。上周花了 1.0、被修改过一次；本周花了 0.6、验收通过一次。接单到完成 2 天 7 小时
        ev("open", "ticket:DEMO-10", -2 * D, who="assistant", project="DemoOther", op="task.jira", rung=1),
        ev("act", "ticket:DEMO-10", -2 * D + 1 * H, cost=1.0, dur_s=500),
        ev("intervene", "ticket:DEMO-10", -1 * D, by="edit", src="button"),
        ev("act", "ticket:DEMO-10", 5 * H, cost=0.6, dur_s=100),
        ev("intervene", "ticket:DEMO-10", 6 * H, by="approve", src="card"),
        ev("close", "ticket:DEMO-10", 7 * H, end="done", outcome="done"),

        # DEMO-11 本周开始、下周才完成。本周花了 0.7、被打回一次；到周末还在进行
        ev("open", "ticket:DEMO-11", 5 * D, rung=1, **a),
        ev("act", "ticket:DEMO-11", 5 * D + 1 * H, cost=0.7, dur_s=300),
        ev("intervene", "ticket:DEMO-11", 6 * D, by="rework", src="button"),
        ev("close", "ticket:DEMO-11", 7 * D + 1 * H, end="done", outcome="done"),
    ]


def later_events():
    """下一周才发生的事。重算本周时都不该有影响。"""
    return [
        ev("close", "task:t-5", 7 * D + 2 * H, outcome="wrong"),                      # 事后补选了结果分类
        ev("close", "task:t-7", 7 * D + 2 * H, reason="testing"),                     # 事后补选了取消原因
        ev("act", "ticket:DEMO-1", 7 * D + 3 * H, who="assistant", cost=2.0),         # 完成的事又动了
        ev("intervene", "ticket:DEMO-2", 7 * D + 4 * H, by="rework", src="button"),   # 完成的事下周被打回
        ev("incident", "ticket:DEMO-3", 7 * D + 5 * H, note="事后手动修正"),
        ev("observe", "ticket:DEMO-9", 8 * D, project=P, op="ticket.transition", args={"source": "tickets"}),
        ev("open", "ticket:DEMO-20", 8 * D, who="assistant", project=P, op="task.jira", rung=1),
        ev("close", "ticket:DEMO-20", 8 * D + 60, end="done", outcome="done"),
    ]


EMPTY = {
    "week": "2026-W11", "start": "2026-03-09", "end": "2026-03-15",
    "caught": {"assistant": 0, "assisted": 0, "manual": 0, "rate": None, "entry_rate": None},
    "attention": {"first_pass_rate": None, "passed": 0, "judged": 0, "interventions": 0,
                  "by": {"approve": 0, "edit": 0, "rework": 0, "abandon": 0, "takeover": 0,
                         "confirm_start": 0, "decline_start": 0}},
    "incidents": {"count": 0, "list": []},
    "rungs": {"1": 0, "2": 0, "3": 0, "4": 0},
    "duration": {"median_s": None, "est_bias": None, "samples": 0},
    "cost": {"total": 0.0, "per_done": None},
    "outcomes": {"done": 0, "clarified": 0, "handed_off": 0, "done_by_others": 0, "invalid": 0, "wrong": 0,
                 "unclassified": 0},
    "cancelled": {"total": 0, "reasons": {"did_it_myself": 0, "testing": 0, "too_slow": 0, "misassigned": 0},
                  "unclassified": 0},
    "top_effort": [], "top_manual": [],
    "items": {"closed": 0, "open": 0},
    "chat": {"chats": 0, "turns": 0, "cost": 0.0},
}


class TestWeek(DataDirCase):
    def test_monday_midnight_and_sunday_night_boundaries(self):
        self.assertEqual(opstats.week_of(WK), (WK, NEXT, "2026-W11"))                   # 周一零点整：新的一周
        self.assertEqual(opstats.week_of(WK - 1), (PREV, WK, "2026-W10"))               # 前一秒还是上一周
        self.assertEqual(opstats.week_of(at(2026, 3, 15, 23, 59)), (WK, NEXT, "2026-W11"))     # 周日 23:59
        self.assertEqual(opstats.week_of(at(2026, 3, 12, 15, 30)), (WK, NEXT, "2026-W11"))     # 周四下午
        self.assertEqual(opstats.week_of(NEXT)[2], "2026-W12")                          # 结束时刻不属于这一周

    def test_no_argument_means_now(self):
        with now_is(at(2026, 3, 11, 9)):
            self.assertEqual(opstats.week_of(), (WK, NEXT, "2026-W11"))

    def test_week_spanning_new_year_belongs_to_the_year_of_its_thursday(self):
        self.assertEqual(opstats.week_of(at(2027, 1, 1, 12)), (at(2026, 12, 28), at(2027, 1, 4), "2026-W53"))
        self.assertEqual(opstats.week_of(at(2027, 1, 4))[2], "2027-W01")
        self.assertEqual(opstats.week_of(at(2024, 12, 31, 8)), (at(2024, 12, 30), at(2025, 1, 6), "2025-W01"))
        self.assertEqual(opstats.week_of(at(2023, 1, 1, 8))[2], "2022-W52")             # 周日，算上一年的最后一周
        self.assertEqual(opstats.week_from_label("2026-W53"), (at(2026, 12, 28), at(2027, 1, 4), "2026-W53"))
        self.assertEqual(opstats.week_from_label("2025-W01")[0], at(2024, 12, 30))

    def test_label_round_trip(self):
        self.assertEqual(opstats.week_from_label("2026-W11"), (WK, NEXT, "2026-W11"))
        t0 = at(2024, 1, 1, 13)
        for i in range(0, 1200, 5):                 # 三年多，每五天取一个时刻
            t = t0 + i * D
            w = opstats.week_of(t)
            self.assertEqual(opstats.week_from_label(w[2]), w, w[2])
            self.assertTrue(w[0] <= t < w[1], w[2])
            lt = time.localtime(w[0])
            self.assertEqual((lt.tm_wday, lt.tm_hour, lt.tm_min, lt.tm_sec), (0, 0, 0, 0), w[2])

    def test_bad_label_raises(self):
        for bad in ("", "2026", "2026-52", "2026W52", "2026-W5", "2026-w11", "2026-W111", " 2026-W11", "2026-W11 ",
                    "2026-W11\n", "../2026-W11", "2026-W00", "2026-W54", "2025-W53", None, 202611, ("2026-W11",)):
            with self.assertRaises(ValueError, msg=repr(bad)):
                opstats.week_from_label(bad)


class TestCompute(DataDirCase):
    def test_one_week_every_number(self):
        with now_is(NEXT + 300):
            res = opstats.compute(WK, NEXT, one_week())
        self.assertEqual(sorted(res), sorted(list(EMPTY) + ["generated_ts"]))
        self.assertEqual((res["week"], res["start"], res["end"], res["generated_ts"]),
                         ("2026-W11", "2026-03-09", "2026-03-15", NEXT + 300))

        # 本周结束的 13 件：DEMO-1、DEMO-2、m-1、DEMO-3、DEMO-4、t-5、DEMO-6、t-7、DEMO-8、DEMO-9、DEMO-12、m-2、DEMO-10。
        # DEMO-0 是上周结束的，不算。到周末还在进行的 1 件：DEMO-11（它的结束事件在下周，本周看不到）。
        self.assertEqual(res["items"], {"closed": 13, "open": 1})

        # 接住了多少
        #   助手完成 6：DEMO-1、DEMO-2、m-1、DEMO-3、DEMO-10（结果是完成），DEMO-8（已转交，也算做完一件）
        #   入口内完成 1：m-2
        #   手动 3：DEMO-9、DEMO-12（旁观到的），DEMO-6（使用者说自己做了）
        #   不进这个数的：DEMO-4（需求不成立）、t-5（没分类）、t-7（停止没选原因）
        #   rate = 6 / (6 + 1 + 3) = 0.6；entry_rate = (6 + 1) / 10 = 0.7
        self.assertEqual(res["caught"], {"assistant": 6, "assisted": 1, "manual": 3, "rate": 0.6, "entry_rate": 0.7})

        # 要使用者管多少
        #   分母 5：结果是完成或真正做错的助手事项 = DEMO-1、DEMO-2、m-1、DEMO-3、DEMO-10
        #          （m-2 是入口内做的不算；DEMO-8、DEMO-4 的结果不是这两类；t-5 没分类）
        #   分子 3：DEMO-1、DEMO-2、m-1。DEMO-3 被打回过；DEMO-10 上周被修改过（看全部历史）
        #   介入 9 次（时间落在本周的）：DEMO-2 同意开工 + 通过；m-1 通过；DEMO-3 打回 + 通过；DEMO-4 放弃；
        #          t-5 放弃；DEMO-10 通过（它的那次修改在上周，不算）；DEMO-11 打回（事项没结束，介入照算）
        self.assertEqual(res["attention"], {
            "first_pass_rate": 0.6, "passed": 3, "judged": 5, "interventions": 9,
            "by": {"approve": 4, "edit": 0, "rework": 2, "abandon": 2, "takeover": 0,
                   "confirm_start": 1, "decline_start": 0}})

        # 出没出事：1 起，DEMO-1 被测试打回。DEMO-9 是纯手动的事，它的那条不计。
        self.assertEqual(res["incidents"], {"count": 1, "list": [
            {"item": "ticket:DEMO-1", "ts": WK + 5 * D + 2 * H, "note": "被测试打回", "project": P}]})

        # 阶梯分布：本周结束、经过助手、做完了的 7 件（上面的 6 + 1）
        #   阶梯 1：DEMO-2、DEMO-3、DEMO-8、m-2、DEMO-10；阶梯 2：m-1；阶梯 4：DEMO-1
        self.assertEqual(res["rungs"], {"1": 5, "2": 1, "3": 0, "4": 1})

        # 时长：助手做、结果是完成的 5 件，接单到完成 = 600（m-1）、1200（DEMO-1）、3600（DEMO-2）、
        #   7200（DEMO-3）、2 天 7 小时（DEMO-10，从上周第一次开始算起）→ 中位数 3600
        # 预估偏差：有预估的 3 件，(实际 - 预估) / 预估 = DEMO-1 (300-600)/600 = -0.5、
        #   DEMO-3 (600-500)/500 = 0.2、DEMO-2 (1500-1000)/1000 = 0.5 → 中位数 0.2
        self.assertEqual(res["duration"], {"median_s": 3600, "est_bias": 0.2, "samples": 5})

        # 花费
        #   周总花费按事件时间：0.5 + 0.3 + 0.2 + (0.4 + 0.3) + 0.25 + 0.1 + 0.15 + 0.6（DEMO-10 本周那一轮）
        #     + 0.7（DEMO-11，事项没结束也算）= 3.5。DEMO-0 的 0.9 和 DEMO-10 上周的 1.0 不算。
        #   每件完成的平均：助手做、结果是完成的 5 件，按事项的全部花费
        #     (0.5 + 0.3 + 0.2 + 0.7 + 1.6) / 5 = 0.66。DEMO-10 的 1.6 含上周的 1.0。
        self.assertEqual(res["cost"], {"total": 3.5, "per_done": 0.66})

        # 结果分类：本周结束、经过助手的 11 件
        #   完成 6：DEMO-1、DEMO-2、m-1、DEMO-3、m-2、DEMO-10；已转交 1：DEMO-8；需求不成立 1：DEMO-4；
        #   待分类 1：t-5。DEMO-6、t-7 是停止的，归下面的 cancelled。
        self.assertEqual(res["outcomes"], {"done": 6, "clarified": 0, "handed_off": 1, "done_by_others": 0,
                                           "invalid": 1, "wrong": 0, "unclassified": 1})

        # 停止的 2 件：DEMO-6（自己做了）、t-7（没选原因）。DEMO-8 虽然任务是停掉的，但有结果分类，不算在这里。
        self.assertEqual(res["cancelled"], {"total": 2, "unclassified": 1, "reasons": {
            "did_it_myself": 1, "testing": 0, "too_slow": 0, "misassigned": 0}})

        # 最费手的事：只数本周的打回、修改、接管、放弃
        #   task.jira / DemoProj：DEMO-3 打回、DEMO-4 放弃、DEMO-11 打回 → 3 次，3 件
        #   task.manual / DemoProj：t-5 放弃 → 1 次，1 件
        #   DEMO-10 的修改在上周，不算；通过、同意开工不算
        self.assertEqual(res["top_effort"], [
            {"op": "task.jira", "project": P, "interventions": 3, "items": 3},
            {"op": "task.manual", "project": P, "interventions": 1, "items": 1}])

        # 手动做的事：DEMO-9、DEMO-12 是同一类，2 件；DEMO-6（自己做了）1 件
        self.assertEqual(res["top_manual"], [
            {"kind": "ticket", "project": P, "op": "ticket.transition", "items": 2},
            {"kind": "ticket", "project": P, "op": "task.jira", "items": 1}])

    def test_reasonable_abandons_do_not_lower_first_pass_rate(self):
        """需求文档要纠正的口径：放弃了一件本来就不该做的事，不是质量问题"""
        evs = []
        for i in (1, 2):            # 两件干净完成的
            key = f"task:ok-{i}"
            evs += [ev("open", key, i * H, who="assistant"), ev("intervene", key, i * H + 60, by="approve"),
                    ev("close", key, i * H + 100, end="done", outcome="done")]
        for i, oc in enumerate(("handed_off", "done_by_others", "invalid", "clarified")):
            key = f"task:drop-{i}"  # 四件放弃的，各分到一类不算质量问题的结果
            evs += [ev("open", key, D + i * H, who="assistant"), ev("intervene", key, D + i * H + 60, by="abandon"),
                    ev("close", key, D + i * H + 61, end="abandoned", outcome=oc)]
        res = stats(evs)
        att = res["attention"]
        self.assertEqual((att["judged"], att["passed"], att["first_pass_rate"]), (2, 2, 1.0))
        self.assertEqual(res["outcomes"], {"done": 2, "clarified": 1, "handed_off": 1, "done_by_others": 1,
                                           "invalid": 1, "wrong": 0, "unclassified": 0})
        # 接住了多少：完成 2 + 已澄清 1 + 已转交 1 = 4；他人已处理、需求不成立不算做完，也不算手动
        self.assertEqual((res["caught"]["assistant"], res["caught"]["rate"]), (4, 1.0))

        # 放弃了还没分类的：也不进分母
        evs += [ev("open", "task:drop-x", 2 * D, who="assistant"), ev("intervene", "task:drop-x", 2 * D + 60, by="abandon"),
                ev("close", "task:drop-x", 2 * D + 61, end="abandoned")]
        att = stats(evs)["attention"]
        self.assertEqual((att["judged"], att["passed"], att["first_pass_rate"]), (2, 2, 1.0))

        # 只有真正做错才拉低：分母 3，分子 2
        evs += [ev("open", "task:bad", 3 * D, who="assistant"), ev("intervene", "task:bad", 3 * D + 60, by="abandon"),
                ev("close", "task:bad", 3 * D + 61, end="abandoned", outcome="wrong")]
        res = stats(evs)
        att = res["attention"]
        self.assertEqual((att["judged"], att["passed"], att["first_pass_rate"]), (3, 2, 0.6667))
        self.assertEqual(res["outcomes"]["wrong"], 1)

    def test_no_events_gives_complete_structure(self):
        self.assertEqual(stats([]), EMPTY)
        self.assertEqual(strip(opstats.compute(WK, NEXT)), EMPTY)           # 流水目录都还没有

    def test_zero_denominator_is_none_not_zero(self):
        # 只有一件还在进行的事：三个比率都没有分母
        res = stats([ev("open", "task:t-1", H, who="assistant"), ev("act", "task:t-1", 2 * H, cost=0.5)])
        self.assertEqual(res, dict(EMPTY, items={"closed": 0, "open": 1}, cost={"total": 0.5, "per_done": None}))
        # 只有一件停止没选原因的：结束了一件，但哪个分母都不进
        res = stats([ev("open", "task:t-1", H, who="assistant"), ev("close", "task:t-1", 2 * H, end="cancelled")])
        self.assertEqual((res["caught"]["rate"], res["caught"]["entry_rate"], res["attention"]["first_pass_rate"],
                          res["duration"]["median_s"], res["duration"]["est_bias"], res["cost"]["per_done"]),
                         (None, None, None, None, None, None))
        self.assertEqual(res["items"]["closed"], 1)
        # 只有一件手动的：分母是 1，接住的比率是 0，不是空
        res = stats([ev("observe", "ticket:DEMO-1", H, args={"source": "tickets"})])
        self.assertEqual((res["caught"]["rate"], res["caught"]["entry_rate"]), (0.0, 0.0))
        self.assertIsNone(res["attention"]["first_pass_rate"])

    def test_did_it_myself_is_one_manual_item_not_also_an_assistant_one(self):
        # 既被改派（已转交）、使用者又说自己做了：一件事只算一次，算手动
        evs = [ev("open", "ticket:DEMO-1", H, who="assistant"),
               ev("close", "ticket:DEMO-1", 2 * H, end="cancelled", outcome="handed_off", reason="did_it_myself")]
        c = stats(evs)["caught"]
        self.assertEqual((c["assistant"], c["assisted"], c["manual"], c["rate"]), (0, 0, 1, 0.0))

    def test_cost_total_goes_to_the_week_of_each_event(self):
        evs = [ev("open", "task:t-1", -2 * D, who="assistant"),
               ev("act", "task:t-1", -2 * D + H, cost=1.0),               # 上周花的
               ev("act", "task:t-1", 1 * D, cost=0.5),                    # 本周花的
               ev("close", "task:t-1", 1 * D + H, end="done", outcome="done")]
        self.assertEqual(stats(evs, PREV, WK)["cost"], {"total": 1.0, "per_done": None})
        self.assertEqual(stats(evs)["cost"], {"total": 0.5, "per_done": 1.5})     # 每件平均按事项的全部花费

    def test_reconciled_work_is_not_counted_as_manual(self):
        base = [ev("open", "msg:m-1", H, who="assistant", project=P),
                ev("act", "msg:m-1", 2 * H, refs={"commit": ["abc1234ffff"]}),
                ev("close", "msg:m-1", 3 * H, end="done", outcome="done"),
                # 旁观采集看到了同一个提交：那是助手提的，不算手动
                ev("observe", "work:DemoProj@2026-03-09", 2 * H + 5, project=P, refs={"commit": ["ABC1234FFFF0000"]},
                   args={"source": "commits"})]
        c = stats(base)["caught"]
        self.assertEqual((c["assistant"], c["manual"], c["rate"]), (1, 0, 1.0))
        # 再来一个对不上的提交：才算手动做了一件
        more = base + [ev("observe", "work:DemoProj@2026-03-09", 4 * H, project=P, refs={"commit": ["9999999"]},
                          args={"source": "commits"})]
        res = stats(more)
        self.assertEqual((res["caught"]["assistant"], res["caught"]["manual"], res["caught"]["rate"]), (1, 1, 0.5))
        self.assertEqual(res["top_manual"], [{"kind": "work", "project": P, "op": "", "items": 1}])

    def test_build_match_window_uses_config_and_falls_back_to_30_minutes(self):
        old = conf._DEFS.pop("observe.build_match_min", None)       # 这一项归旁观采集的模块登记；这里先当它没加载
        self.addCleanup(lambda: conf._DEFS.update({"observe.build_match_min": old}) if old
                        else conf._DEFS.pop("observe.build_match_min", None))
        evs = [ev("open", "ticket:DEMO-1", 0, who="assistant"),
               ev("act", "ticket:DEMO-1", H, refs={"job": ["demo-pack"]}),             # 助手触发了一次构建
               ev("close", "ticket:DEMO-1", 2 * H, end="done", outcome="done"),
               ev("observe", "build:demo-pack#12", H + 20 * 60, args={"source": "builds", "job": "demo-pack"}),
               ev("observe", "build:demo-pack#13", H + 40 * 60, args={"source": "builds", "job": "demo-pack"})]
        # 没登记时按 30 分钟：20 分钟后的那次算助手的，40 分钟后的那次算手动
        self.assertEqual(stats(evs)["caught"]["manual"], 1)
        conf.define("observe.build_match_min", 30, scope="personal")
        self.assertEqual(stats(evs)["caught"]["manual"], 1)
        conf.put("personal", "observe.build_match_min", 60)
        self.assertEqual(stats(evs)["caught"]["manual"], 0)

    def test_recomputing_a_past_week_ignores_later_events(self):
        base = stats(one_week())
        both = one_week() + later_events()
        self.assertEqual(stats(both), base)
        self.assertEqual(stats(list(reversed(both))), base)                 # 和事件给进来的顺序也无关
        # 后来的事算在它们自己那一周：DEMO-11、DEMO-20 完成；DEMO-11 上周被打回过，不算一次通过
        nxt = stats(both, NEXT, NEXT + 7 * D)
        self.assertEqual((nxt["week"], nxt["attention"]["judged"], nxt["attention"]["passed"]), ("2026-W12", 2, 1))
        self.assertEqual((nxt["incidents"]["count"], nxt["cost"]["total"]), (1, 2.0))

    def test_reads_the_log_with_lookback_when_events_are_not_given(self):
        save([ev("open", "msg:m-9", -100 * D, who="assistant", project=P),
              ev("act", "msg:m-9", -100 * D + 60, cost=1.0),                # 一百天前花的
              ev("act", "msg:m-9", 1 * H, cost=0.5),
              ev("close", "msg:m-9", 2 * H, end="done", outcome="done")])
        self.assertEqual(opstats.compute(WK, NEXT)["cost"], {"total": 0.5, "per_done": 1.5})    # 默认往回读 120 天
        self.assertTrue(conf.put("personal", "stats.lookback_days", 30)[0])
        self.assertEqual(opstats.compute(WK, NEXT)["cost"], {"total": 0.5, "per_done": 0.5})    # 只读 30 天：更早的读不到

    def test_incident_list_is_sorted_and_capped_but_count_is_not(self):
        evs = [ev("open", "task:t-1", 0, who="assistant", project=P)]
        evs += [ev("incident", "task:t-1", (25 - i) * H, note=f"第 {i} 条") for i in range(25)]
        evs += [ev("incident", "task:t-1", -H, note="上周的"), ev("incident", "ticket:DEMO-99", H, note="没人做过的事")]
        inc = stats(evs)["incidents"]
        self.assertEqual((inc["count"], len(inc["list"])), (25, 20))
        self.assertEqual([r["ts"] for r in inc["list"]], [WK + i * H for i in range(1, 21)])
        self.assertEqual(inc["list"][0], {"item": "task:t-1", "ts": WK + H, "note": "第 24 条", "project": P})

    def test_top_lists_keep_three_and_break_ties_by_name(self):
        evs = []

        def task(n, op, project, *bys):
            key = f"task:e-{n}"
            evs.append(ev("open", key, n * 60, who="assistant", project=project, op=op))
            evs.extend(ev("intervene", key, n * 60 + 1 + i, by=by) for i, by in enumerate(bys))

        task(1, "op.c", P, "rework", "edit", "takeover")                    # 3 次，1 件
        task(2, "op.b", P, "rework", "approve")                             # op.b 两件各 1 次，共 2 次
        task(3, "op.b", P, "abandon")
        task(4, "op.a", "DemoOther", "edit", "edit")                        # 2 次
        task(5, "op.a", P, "takeover", "abandon", "confirm_start")          # 2 次
        task(6, "op.d", P, "rework")                                        # 1 次，排第五
        task(7, "op.e", P, "approve", "confirm_start", "decline_start")     # 没有费手的介入，不列
        self.assertEqual(stats(evs)["top_effort"], [
            {"op": "op.c", "project": P, "interventions": 3, "items": 1},
            {"op": "op.a", "project": "DemoOther", "interventions": 2, "items": 1},      # 次数相同：按 op、再按项目
            {"op": "op.a", "project": P, "interventions": 2, "items": 1}])

        seen = [("ticket:DEMO-1", P, "ticket.transition"), ("ticket:DEMO-2", P, "ticket.transition"),
                ("ticket:DEMO-3", P, "ticket.transition"), ("build:demo-pack#1", P, "build.trigger"),
                ("build:demo-pack#2", P, "build.trigger"), ("work:DemoProj@2026-03-10", P, "commit"),
                ("ticket:DEMO-7", "DemoOther", "ticket.transition")]
        evs = [ev("observe", key, i * H, project=project, op=op, args={"source": "x"})
               for i, (key, project, op) in enumerate(seen)]
        self.assertEqual(stats(evs)["top_manual"], [
            {"kind": "ticket", "project": P, "op": "ticket.transition", "items": 3},
            {"kind": "build", "project": P, "op": "build.trigger", "items": 2},
            {"kind": "ticket", "project": "DemoOther", "op": "ticket.transition", "items": 1}])


class TestSnapshot(DataDirCase):
    def weekly_files(self):
        try:
            return sorted(os.listdir(store.path("stats", "weekly")))
        except OSError:
            return []

    def test_snapshot_saves_and_reads_back_and_recompute_is_stable(self):
        save(one_week())
        with now_is(NEXT + 300):
            a = opstats.snapshot("2026-W11")
        self.assertEqual(strip(a), stats(one_week()))                       # 从流水读出来算，和直接给事件算一样
        self.assertEqual(self.weekly_files(), ["2026-W11.json"])
        self.assertEqual(opstats.load_snapshot("2026-W11"), a)              # 读回来一模一样
        # 之后又发生了别的事，再重算这一周：除了生成时间都相同，文件被覆盖
        save(later_events())
        with now_is(NEXT + 3 * D):
            b = opstats.snapshot("2026-W11")
        self.assertEqual(strip(b), strip(a))
        self.assertEqual(b["generated_ts"], NEXT + 3 * D)
        self.assertEqual(opstats.load_snapshot("2026-W11"), b)
        self.assertEqual(self.weekly_files(), ["2026-W11.json"])

    def test_default_week_is_this_week_and_save_can_be_turned_off(self):
        save(one_week())
        with now_is(WK + 3 * D):
            self.assertEqual(opstats.snapshot(save=False)["week"], "2026-W11")
            self.assertEqual(self.weekly_files(), [])
            self.assertEqual(opstats.snapshot()["week"], "2026-W11")
        self.assertEqual(self.weekly_files(), ["2026-W11.json"])
        with self.assertRaises(ValueError):
            opstats.snapshot("2026-11")

    def test_load_snapshot_returns_none_when_missing_or_broken(self):
        self.assertIsNone(opstats.load_snapshot("2026-W11"))
        self.assertIsNone(opstats.load_snapshot("../../conf/personal"))
        self.assertIsNone(opstats.load_snapshot(None))
        store.save_json(store.path("stats", "weekly", "2026-W11.json"), ["不是字典"])
        self.assertIsNone(opstats.load_snapshot("2026-W11"))

    def test_history_reads_snapshots_and_computes_the_rest_without_saving(self):
        save(one_week())
        with now_is(NEXT + D):
            opstats.snapshot("2026-W10")
            p = store.path("stats", "weekly", "2026-W10.json")
            snap = store.load_json(p, None)
            self.assertEqual(snap["caught"]["rate"], 1.0)
            snap["caught"]["rate"] = 0.1234                                 # 把快照里的一个数改掉
            store.save_json(p, snap)
            rows = opstats.history(3, "2026-W11")
        self.assertEqual([r["week"] for r in rows], ["2026-W09", "2026-W10", "2026-W11"])      # 从旧到新
        # W09 没有快照也没有事：现算，比率是空
        self.assertEqual(rows[0], {"week": "2026-W09", "start": "2026-02-23", "caught_rate": None, "entry_rate": None,
                                   "first_pass_rate": None, "incidents": 0, "interventions": 0, "cost_total": 0.0,
                                   "closed": 0})
        # W10 有快照：读到的是改过的那个数。那一周：DEMO-0 完成 1 件；DEMO-10 被修改 1 次；花费 0.9 + 1.0
        self.assertEqual(rows[1], {"week": "2026-W10", "start": "2026-03-02", "caught_rate": 0.1234, "entry_rate": 1.0,
                                   "first_pass_rate": 1.0, "incidents": 0, "interventions": 1, "cost_total": 1.9,
                                   "closed": 1})
        # W11 没有快照：现算，和 compute 的结果一致
        self.assertEqual(rows[2], {"week": "2026-W11", "start": "2026-03-09", "caught_rate": 0.6, "entry_rate": 0.7,
                                   "first_pass_rate": 0.6, "incidents": 1, "interventions": 9, "cost_total": 3.5,
                                   "closed": 13})
        self.assertEqual(self.weekly_files(), ["2026-W10.json"])            # 现算的不存

    def test_history_length_and_default_end(self):
        with now_is(WK + 3 * D):
            rows = opstats.history()
            self.assertEqual(len(rows), 8)
            self.assertEqual([r["week"] for r in rows], [f"2026-W{n:02d}" for n in range(4, 12)])
            self.assertEqual([r["week"] for r in opstats.history(1)], ["2026-W11"])
            self.assertEqual(opstats.history(0), [])
            self.assertEqual([r["week"] for r in opstats.history(2, "2027-W01")], ["2026-W53", "2027-W01"])
        with self.assertRaises(ValueError):
            opstats.history(3, "2026-11")

    def test_history_does_not_trust_a_snapshot_taken_before_the_week_was_over(self):
        save(one_week())
        p = store.path("stats", "weekly", "2026-W11.json")

        def tamper():
            snap = store.load_json(p, None)
            snap["caught"]["rate"] = 0.9999
            store.save_json(p, snap)

        with now_is(WK + 3 * D):            # 周三存的快照：这一周还没过完
            opstats.snapshot()
            tamper()
            self.assertEqual(opstats.history(1)[0]["caught_rate"], 0.6)     # 不读它，现算
        self.assertEqual(opstats.load_snapshot("2026-W11")["caught"]["rate"], 0.9999)   # 文件还在，照样读得到
        self.assertIsNone(opstats.load_snapshot("2026-W11", final_only=True))           # 只是不算定稿
        with now_is(NEXT + 60):             # 过完以后重算的才是定稿
            self.assertEqual(opstats.history(1, "2026-W11")[0]["caught_rate"], 0.6)
            opstats.snapshot("2026-W11")
            tamper()
            self.assertEqual(opstats.history(1, "2026-W11")[0]["caught_rate"], 0.9999)
        self.assertEqual(opstats.load_snapshot("2026-W11", final_only=True)["generated_ts"], NEXT + 60)
        # 手工放进去、没有生成时间的文件：不当定稿
        store.save_json(p, {"week": "2026-W11", "caught": {"rate": 0.5}})
        self.assertIsNone(opstats.load_snapshot("2026-W11", final_only=True))

    def test_delta(self):
        cur = stats(one_week())
        prev = copy.deepcopy(cur)
        prev["caught"]["rate"] = 0.5
        prev["attention"].update(first_pass_rate=0.75, interventions=4)
        prev["incidents"]["count"] = 3
        self.assertEqual(opstats.delta(cur, prev), {"caught_rate": 0.1, "first_pass_rate": -0.15, "incidents": -2,
                                                    "interventions": 5})
        self.assertEqual(opstats.delta(cur, cur), {"caught_rate": 0.0, "first_pass_rate": 0.0, "incidents": 0,
                                                   "interventions": 0})
        nothing = {"caught_rate": None, "first_pass_rate": None, "incidents": None, "interventions": None}
        self.assertEqual(opstats.delta(cur, None), nothing)
        self.assertEqual(opstats.delta(None, cur), nothing)
        # 上周没有比率（分母为 0）：比率的差是空，件数的差照算
        self.assertEqual(opstats.delta(cur, EMPTY), {"caught_rate": None, "first_pass_rate": None, "incidents": 1,
                                                     "interventions": 9})
        self.assertEqual(opstats.delta(EMPTY, cur)["caught_rate"], None)
        # history() 的行也可以直接拿来比
        row = {"caught_rate": 0.4, "first_pass_rate": None, "incidents": 1, "interventions": 10}
        self.assertEqual(opstats.delta(cur, row), {"caught_rate": 0.2, "first_pass_rate": None, "incidents": 0,
                                                   "interventions": -1})


class TestUnclassified(DataDirCase):
    def test_lists_closed_items_that_still_need_an_outcome_or_a_reason(self):
        now = WK + 6 * D
        save([
            # 放弃了、没选结果
            ev("open", "task:t-1", 1 * D, who="assistant", project=P, op="task.manual", title="查一个问题"),
            ev("intervene", "task:t-1", 1 * D + 60, by="abandon"),
            ev("close", "task:t-1", 1 * D + 61, end="abandoned"),
            # 停止了、没选原因
            ev("open", "ticket:DEMO-2", 2 * D, who="assistant", project=P, op="task.jira"),
            ev("close", "ticket:DEMO-2", 2 * D + 60, end="cancelled"),
            # 20 天前放弃、没选结果：超过 14 天，不列
            ev("open", "task:t-3", -14 * D, who="assistant"),
            ev("close", "task:t-3", -14 * D + 60, end="abandoned"),
            # 手动做的：不用分类。旁观到的一件；明确记成手动、结束时没带结果的一件
            ev("observe", "ticket:DEMO-4", 3 * D, project=P, args={"source": "tickets"}),
            ev("open", "task:t-9", 3 * D, who="manual"),
            ev("close", "task:t-9", 3 * D + 60, end="abandoned"),
            # 已经分了类的、正常完成的、还在进行的：都不列
            ev("open", "task:t-5", 3 * D, who="assistant"),
            ev("close", "task:t-5", 3 * D + 60, end="abandoned", outcome="invalid"),
            ev("open", "task:t-6", 3 * D, who="assistant"),
            ev("close", "task:t-6", 3 * D + 60, end="cancelled", reason="testing"),
            ev("open", "task:t-7", 3 * D, who="assistant"),
            ev("close", "task:t-7", 3 * D + 60, end="done", outcome="done"),
            ev("open", "task:t-8", 3 * D, who="assistant"),
        ])
        got = opstats.unclassified(now=now)
        self.assertEqual(got, [             # 从新到旧
            {"item": "ticket:DEMO-2", "kind": "ticket", "project": P, "op": "task.jira", "title": "",
             "closed_ts": WK + 2 * D + 60, "end": "cancelled", "need": "reason"},
            {"item": "task:t-1", "kind": "task", "project": P, "op": "task.manual", "title": "查一个问题",
             "closed_ts": WK + 1 * D + 61, "end": "abandoned", "need": "outcome"}])
        with now_is(now):
            self.assertEqual(opstats.unclassified(), got)                   # 两个参数都不给：现在、配置的天数
        # 往回多看几天，20 天前的那件就出现了；天数也可以从配置来
        want = ["ticket:DEMO-2", "task:t-1", "task:t-3"]
        self.assertEqual([r["item"] for r in opstats.unclassified(days=30, now=now)], want)
        self.assertEqual([r["item"] for r in opstats.unclassified(days=1, now=now)], [])
        self.assertTrue(conf.put("personal", "stats.unclassified_days", 30)[0])
        self.assertEqual([r["item"] for r in opstats.unclassified(now=now)], want)

        # 补记分类以后从清单里消失
        oplog.record("close", "task:t-1", ts=now + 60, outcome="clarified")
        self.assertEqual([r["item"] for r in opstats.unclassified(now=now)], ["ticket:DEMO-2", "task:t-3"])
        oplog.record("close", "ticket:DEMO-2", ts=now + 61, reason="too_slow")
        oplog.record("close", "task:t-3", ts=now + 62, outcome="wrong")
        self.assertEqual(opstats.unclassified(now=now), [])

    def test_empty_log(self):
        self.assertEqual(opstats.unclassified(), [])


# 常见的表情符号区段（基本多文种平面以内的部分）；平面以外的一律不许出现
EMOJI_RANGES = ((0x200D, 0x200D), (0x20E3, 0x20E3), (0x2190, 0x21FF), (0x2300, 0x23FF), (0x2460, 0x24FF),
                (0x25A0, 0x27BF), (0x2900, 0x297F), (0x2B00, 0x2BFF), (0x3030, 0x3030), (0x303D, 0x303D),
                (0x3297, 0x3299), (0xFE00, 0xFE0F))


def emoji_in(text):
    return [c for c in text if ord(c) > 0xFFFF or any(lo <= ord(c) <= hi for lo, hi in EMOJI_RANGES)]


class TestSummaryText(DataDirCase):
    def test_three_big_numbers_with_change_from_last_week(self):
        cur = stats(one_week())
        prev = copy.deepcopy(cur)
        prev["caught"]["rate"] = 0.5
        prev["attention"].update(first_pass_rate=0.65, interventions=12)
        prev["incidents"]["count"] = 0
        text = opstats.summary_text(cur, prev)
        for part in ("每周汇总 2026-W11（2026-03-09 至 2026-03-15）",
                     "接住了多少：60.0%，比上周高 10.0 个百分点",
                     "助手完成 6 件，入口内完成 1 件，手动 3 件；算上入口内完成的是 70.0%",
                     "一次通过率 60.0%（5 件里 3 件一次通过），比上周低 5.0 个百分点",
                     "本周介入 9 次，比上周少 3 次",
                     "事故 1 起，比上周多 1 起",
                     "1. task.jira（DemoProj）：打回、修改、接管、放弃共 3 次，涉及 3 件",
                     "2. task.manual（DemoProj）：打回、修改、接管、放弃共 1 次，涉及 1 件",
                     "1. 工单：ticket.transition（DemoProj），2 件",          # 事项类别用中文名，操作类型原样
                     "2. 工单：task.jira（DemoProj），1 件",
                     "本周共 $3.50，助手做完的事平均每件 $0.66",
                     "有 2 件还没分类（1 件待选结果，1 件待选取消原因）"):
            self.assertIn(part, text)
        self.assertNotIn("暂无数据", text)
        self.assertNotIn("None", text)
        self.assertEqual(emoji_in(text), [])

    def test_same_as_last_week_and_no_last_week(self):
        cur = stats(one_week())
        text = opstats.summary_text(cur, cur)
        self.assertEqual(text.count("与上周持平"), 4)
        text = opstats.summary_text(cur)
        self.assertIn("接住了多少：60.0%，上周暂无数据", text)
        self.assertEqual(text.count("上周暂无数据"), 4)
        self.assertEqual(emoji_in(text), [])

    def test_all_none_says_no_data_and_zero_incidents_says_none(self):
        text = opstats.summary_text(stats([]), stats([], PREV, WK))         # 一件事都没有的一周
        for part in ("接住了多少：暂无数据", "一次通过率暂无数据", "本周介入 0 次，与上周持平", "没有事故，与上周持平",
                     "本周没有打回、修改、接管、放弃的记录", "本周没有记到手动做的事",
                     "本周共 $0.00；助手做完的事平均每件花费暂无数据", "本周结束的事都已分类"):
            self.assertIn(part, text)
        self.assertNotIn("None", text)
        self.assertEqual(emoji_in(text), [])
        for cur, prev in (({}, None), (None, None), ({"caught": None, "top_effort": None}, {})):
            text = opstats.summary_text(cur, prev)                          # 什么都没有也不报错
            self.assertGreaterEqual(text.count("暂无数据"), 5)
            self.assertNotIn("None", text)
            self.assertEqual(emoji_in(text), [])

    def test_missing_names_have_placeholders(self):
        cur = dict(EMPTY, top_effort=[{"op": "", "project": "", "interventions": 2, "items": 1}],
                   top_manual=[{"kind": "work", "project": "", "op": "", "items": 4}])
        text = opstats.summary_text(cur)
        self.assertIn("1. 未标明操作（未归项目）：打回、修改、接管、放弃共 2 次，涉及 1 件", text)
        self.assertIn("1. 零散手工活：未标明操作（未归项目），4 件", text)

    def test_the_emoji_check_itself_catches_emoji(self):
        self.assertEqual(emoji_in("完成\u2705 好\U0001F600 \u2B50"), ["\u2705", "\U0001F600", "\u2B50"])
        self.assertEqual(emoji_in("一、接住了多少：60.0%（$3.50），「工单」"), [])


class TestConfItems(DataDirCase):
    def test_items_are_registered_at_personal_level_with_label_and_help(self):
        rows = {r["key"]: r for r in conf.describe()}
        for key, default in (("stats.week_card", False), ("stats.week_card_time", "1 10:00"),
                             ("stats.baseline_weeks", 4), ("stats.target_weeks", 3),
                             ("stats.unclassified_days", 14), ("stats.lookback_days", 120)):
            r = rows[key]
            self.assertEqual((r["default"], r["scope"]), (default, "personal"), key)
            self.assertTrue(r["help"], key)
            self.assertNotEqual(r["label"], key)

    def test_card_time_is_validated_on_save(self):
        for bad in ("8 10:00", "0 10:00", "1 24:00", "1 10:60", "1 1000", "1 10:0", "周一 10:00", "1  10:00",
                    "1 10:00 ", "1 10:00\n", ""):
            ok, msg = conf.put("personal", "stats.week_card_time", bad)
            self.assertFalse(ok, repr(bad))
            self.assertIn("周几", msg)
        self.assertEqual(conf.get("stats.week_card_time"), "1 10:00")
        for good in ("7 23:59", "1 9:05", "3 00:00"):
            self.assertEqual(conf.put("personal", "stats.week_card_time", good), (True, "已保存"), good)
            self.assertEqual(conf.get("stats.week_card_time"), good)

    def test_numbers_are_range_checked(self):
        for key, lo, hi in (("stats.baseline_weeks", 1, 26), ("stats.target_weeks", 1, 26),
                            ("stats.unclassified_days", 1, 90), ("stats.lookback_days", 30, 730)):
            for bad in (lo - 1, hi + 1):
                ok, msg = conf.put("personal", key, bad)
                self.assertFalse(ok, (key, bad))
                self.assertIn(f"要在 {lo} 到 {hi} 之间", msg)
            for good in (lo, hi):
                self.assertTrue(conf.put("personal", key, good)[0], (key, good))
                self.assertEqual(conf.get(key), good)


class TestTick(DataDirCase):
    """「现在」是 2026-W12；上一周 W11 就是上面合成的那一周。"""

    def setUp(self):
        super().setUp()
        self.sent = []
        errors = list(extend.ERRORS)
        self.addCleanup(lambda: extend.ERRORS.__setitem__(slice(None), errors))
        self.addCleanup(extend.unbind, "send_week_card")
        save(one_week())

    def bind(self, result):
        def send(text):
            self.sent.append(text)
            if isinstance(result, Exception):
                raise result
            return result
        extend.bind(send_week_card=send)

    def tick_at(self, ts):
        with now_is(ts):
            return opstats.tick()

    def state(self):
        return store.load_json(store.path("stats", "state.json"), {})

    def turn_on(self):
        self.assertTrue(conf.put("personal", "stats.week_card", True)[0])

    def test_is_registered_as_a_background_loop(self):
        self.assertIn(("opstats", 600.0, opstats.tick), extend.LOOPS)

    def test_fills_in_last_weeks_snapshot_once(self):
        self.assertIsNone(opstats.load_snapshot("2026-W11"))
        out = self.tick_at(NEXT + 300)
        self.assertEqual(out, {"week": "2026-W12", "prev": "2026-W11", "snapshot": "saved", "card": "off", "errors": []})
        snap = opstats.load_snapshot("2026-W11")
        self.assertEqual(strip(snap), stats(one_week()))
        self.assertEqual(snap["generated_ts"], NEXT + 300)
        out = self.tick_at(NEXT + 900)
        self.assertEqual((out["snapshot"], out["errors"]), ("exists", []))
        self.assertEqual(opstats.load_snapshot("2026-W11")["generated_ts"], NEXT + 300)     # 已经有了就不再重算
        self.assertIsNone(opstats.load_snapshot("2026-W12"))                # 本周的不存

    def test_replaces_a_snapshot_taken_before_the_week_was_over(self):
        with now_is(WK + 3 * D):
            opstats.snapshot()              # 周三手动重算过一次，存下的是半周的数
        self.assertEqual(self.tick_at(NEXT + 300)["snapshot"], "saved")
        self.assertEqual(opstats.load_snapshot("2026-W11")["generated_ts"], NEXT + 300)

    def test_switch_off_never_sends(self):
        self.bind(True)
        self.assertEqual(self.tick_at(NEXT + 11 * H)["card"], "off")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.state(), {})

    def test_sends_once_after_the_time_then_again_next_week(self):
        self.turn_on()
        self.bind(True)
        self.assertEqual(self.tick_at(NEXT + 9 * H + 59 * 60)["card"], "not_due")       # 周一 9:59，没到时间
        self.assertEqual(self.sent, [])
        out = self.tick_at(NEXT + 10 * H)                                               # 周一 10:00
        self.assertEqual(out, {"week": "2026-W12", "prev": "2026-W11", "snapshot": "exists", "card": "sent", "errors": []})
        self.assertEqual(len(self.sent), 1)
        self.assertIn("每周汇总 2026-W11", self.sent[0])                               # 发的是上一周的汇总
        self.assertIn("接住了多少：60.0%", self.sent[0])
        self.assertEqual(self.state(), {"card_sent": "2026-W12", "card_sent_ts": NEXT + 10 * H, "card_for": "2026-W11"})
        self.assertEqual(self.tick_at(NEXT + 10 * H + 600)["card"], "already_sent")     # 这一周发过了
        self.assertEqual(self.tick_at(NEXT + 6 * D)["card"], "already_sent")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.tick_at(NEXT + 7 * D + 9 * H)["card"], "not_due")         # 下周一还没到点
        self.assertEqual(self.tick_at(NEXT + 7 * D + 10 * H + 1)["card"], "sent")       # 到点再发
        self.assertEqual(len(self.sent), 2)
        self.assertIn("每周汇总 2026-W12", self.sent[1])
        self.assertEqual(self.state()["card_sent"], "2026-W13")

    def test_not_marked_as_sent_unless_the_sender_says_so(self):
        self.turn_on()
        # 还没有绑定发送出口：调了什么都不会发生，不记
        self.assertEqual(self.tick_at(NEXT + 10 * H)["card"], "not_sent")
        self.assertEqual(self.state(), {})
        # 发送函数返回 None：不记，下次还会再试
        self.bind(None)
        self.assertEqual(self.tick_at(NEXT + 10 * H + 600)["card"], "not_sent")
        self.assertEqual(self.tick_at(NEXT + 10 * H + 1200)["card"], "not_sent")
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.state(), {})
        # 发出去了才记
        self.bind(True)
        self.assertEqual(self.tick_at(NEXT + 10 * H + 1800)["card"], "sent")
        self.assertEqual(self.tick_at(NEXT + 10 * H + 2400)["card"], "already_sent")
        self.assertEqual(len(self.sent), 3)

    def test_send_time_comes_from_config(self):
        self.turn_on()
        self.assertTrue(conf.put("personal", "stats.week_card_time", "3 18:30")[0])
        self.bind(True)
        self.assertEqual(self.tick_at(at(2026, 3, 16, 10, 0))["card"], "not_due")
        self.assertEqual(self.tick_at(at(2026, 3, 18, 18, 29, 59))["card"], "not_due")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.tick_at(at(2026, 3, 18, 18, 30))["card"], "sent")
        self.assertEqual(len(self.sent), 1)

    def test_errors_are_reported_not_raised_and_next_time_still_works(self):
        self.turn_on()
        self.bind(RuntimeError("发送出口坏了"))
        out = self.tick_at(NEXT + 10 * H)
        self.assertEqual((out["snapshot"], out["card"], len(out["errors"])), ("saved", "error", 1))
        self.assertIn("发送出口坏了", out["errors"][0])
        self.assertEqual(self.state(), {})
        # 算数的那一步坏了：两步各记一条，都不往外抛
        os.remove(store.path("stats", "weekly", "2026-W11.json"))
        with mock.patch.object(opstats, "compute", side_effect=ValueError("算不出来")):
            out = self.tick_at(NEXT + 10 * H + 600)
        self.assertEqual((out["snapshot"], out["card"], len(out["errors"])), ("error", "error", 2))
        self.assertEqual(len(self.sent), 1)
        # 下一次照常
        self.bind(True)
        out = self.tick_at(NEXT + 10 * H + 1200)
        self.assertEqual((out["snapshot"], out["card"], out["errors"]), ("saved", "sent", []))
        # 状态文件坏了也不要紧
        store.save_json(store.path("stats", "state.json"), ["不是字典"])
        self.assertEqual(self.tick_at(NEXT + 10 * H + 1800)["card"], "sent")
        self.assertEqual(self.state()["card_sent"], "2026-W12")


class TestChatItems(DataDirCase):
    """对话在流水里是一种事项，但不进「做完几件、还开着几件、花费」这些数，只另算轮数和花费。"""

    BASE = [ev("open", "task:T1", H, who="assistant", src="button", rung=1, project=P),
            ev("act", "task:T1", 2 * H, who="assistant", cost=0.5),
            ev("close", "task:T1", 3 * H, end="done", outcome="done"),
            ev("open", "task:T2", 4 * H, who="assistant", src="button", rung=1, project=P)]
    CHAT = [ev("open", "chat:20260309-100000-abcd", 5 * H, who="assistant", src="text", rung=1, title="现在有什么任务"),
            ev("act", "chat:20260309-100000-abcd", 5 * H + 10, who="assistant", src="text", cost=0.03),
            ev("act", "chat:20260309-100000-abcd", 5 * H + 90, who="assistant", src="text", cost=0.02),
            ev("open", "chat:20260309-110000-abcd", 6 * H, who="assistant", src="text", rung=1),
            ev("act", "chat:20260309-110000-abcd", 6 * H + 5, who="assistant", src="text", cost=0.01),
            ev("act", "chat:20260302-110000-abcd", -D, who="assistant", src="text", cost=9.0)]      # 上一周的：不算进本周

    def test_chat_does_not_move_the_existing_numbers(self):
        plain = opstats.compute(WK, NEXT, copy.deepcopy(self.BASE))
        mixed = opstats.compute(WK, NEXT, copy.deepcopy(self.BASE + self.CHAT))
        for key in ("caught", "attention", "incidents", "rungs", "duration", "cost", "outcomes", "cancelled", "items",
                    "top_effort", "top_manual"):
            self.assertEqual(plain[key], mixed[key], key)
        self.assertEqual(plain["items"], {"closed": 1, "open": 1})

    def test_chat_has_its_own_numbers(self):
        self.assertEqual(opstats.compute(WK, NEXT, copy.deepcopy(self.BASE))["chat"], {"chats": 0, "turns": 0, "cost": 0.0})
        self.assertEqual(opstats.compute(WK, NEXT, copy.deepcopy(self.BASE + self.CHAT))["chat"], {"chats": 2, "turns": 3, "cost": 0.06})

    def test_kind_is_known(self):
        self.assertEqual(oplog.NAMES["kinds"]["chat"], "对话")
        self.assertEqual(oplog.item_key("chat", "20260309-100000-abcd"), "chat:20260309-100000-abcd")
