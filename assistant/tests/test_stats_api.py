"""成效页和配置的接口：经扩展点调用，数据是合成的。"""
import time

from _xenv import DataDirCase
import conf
import extend
import oplog
import opstats
import stats_api  # noqa: F401  登记路由


def call(method, path, query=None, body=None):
    return extend.call(method, path, query or {}, body or {})


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self.start, self.end, self.label = opstats.week_of()
        self.t = self.start + 3600          # 本周一凌晨一点

    def item(self, key, who="assistant", outcome="done", end="done", by=(), ts=None, **kw):
        ts = self.t if ts is None else ts
        oplog.record("open", key, ts=ts, who=who, project="DemoProj", op="task.jira", title="标题 " + key, **kw)
        oplog.record("act", key, ts=ts + 10, who=who, cost=0.5)
        for i, b in enumerate(by):
            oplog.record("intervene", key, ts=ts + 20 + i, by=b, src="button")
        if end:
            oplog.record("close", key, ts=ts + 60, end=end, outcome=outcome)


class TestWeek(Base):
    def test_empty_week_still_answers(self):
        code, r = call("GET", "/api/x/stats/week")
        self.assertEqual((code, r["ok"], r["week"], r["this_week"]), (200, True, self.label, self.label))
        self.assertEqual(r["current"]["caught"]["rate"], None)
        self.assertEqual((r["previous"], r["delta"], r["unclassified"]), (None, {}, []))
        self.assertEqual(len(r["trend"]), 8)
        self.assertEqual(r["observe"], {"enabled": False})
        self.assertEqual(r["card"]["enabled"], False)
        self.assertIn("done", r["names"]["outcomes"])

    def test_numbers_of_the_current_week(self):
        self.item("ticket:A-1")
        self.item("ticket:A-2", by=("rework",))
        self.item("ticket:A-3", outcome=None, end="abandoned", by=("abandon",))
        oplog.record("observe", "ticket:M-1", ts=self.t + 5, op="ticket.resolve", project="DemoProj", refs={"ticket": ["M-1"]})
        code, r = call("GET", "/api/x/stats/week", {"week": self.label})
        cur = r["current"]
        self.assertEqual((cur["caught"]["assistant"], cur["caught"]["manual"], cur["caught"]["rate"]), (2, 1, round(2 / 3, 4)))
        self.assertEqual((cur["attention"]["passed"], cur["attention"]["judged"]), (1, 2))
        self.assertEqual(cur["outcomes"]["unclassified"], 1)
        self.assertEqual([u["item"] for u in r["unclassified"]], ["ticket:A-3"])
        self.assertEqual(r["unclassified"][0]["need"], "outcome")

    def test_previous_week_and_delta(self):
        self.item("ticket:P-1", ts=self.start - 3 * 86400)
        self.item("ticket:A-1")
        self.item("ticket:A-2", who="assisted")
        _, r = call("GET", "/api/x/stats/week")
        self.assertEqual(r["previous"]["caught"]["rate"], 1.0)
        self.assertEqual(r["delta"]["caught_rate"], -0.5)
        _, old = call("GET", "/api/x/stats/week", {"week": r["previous"]["week"]})
        self.assertEqual((old["week"], old["current"]["caught"]["assistant"], old["this_week"]), (r["previous"]["week"], 1, self.label))

    def test_bad_week_label(self):
        code, r = call("GET", "/api/x/stats/week", {"week": "上周"})
        self.assertEqual((code, r["ok"]), (400, False))


class TestClassify(Base):
    def test_outcome_can_be_filled_in_later_and_leaves_the_list(self):
        self.item("ticket:A-3", outcome=None, end="abandoned")
        before = len(oplog.load())
        code, r = call("POST", "/api/x/stats/classify", body={"item": "ticket:A-3", "outcome": "invalid"})
        self.assertEqual((code, r["ok"]), (200, True))
        self.assertIn(oplog.NAMES["outcomes"]["invalid"], r["msg"])
        self.assertEqual(len(oplog.load()), before + 1)                      # 只追加，不改原来的
        it = oplog.items()["ticket:A-3"]
        self.assertEqual((it["outcome"], it["closed_ts"]), ("invalid", self.t + 60))      # 结束时间不变
        self.assertEqual(call("GET", "/api/x/stats/week")[1]["unclassified"], [])

    def test_cancel_reason(self):
        self.item("ticket:A-4", outcome=None, end="cancelled")
        self.assertEqual(call("GET", "/api/x/stats/week")[1]["unclassified"][0]["need"], "reason")
        code, _ = call("POST", "/api/x/stats/classify", body={"item": "ticket:A-4", "reason": "testing"})
        self.assertEqual(code, 200)
        self.assertEqual(oplog.items()["ticket:A-4"]["reason"], "testing")

    def test_rejects_bad_input(self):
        for body in ({"item": "ticket:A-1"}, {"item": "ticket:A-1", "outcome": "done", "reason": "testing"},
                     {"item": "ticket:A-1", "outcome": "不存在"}, {"item": "ticket:A-1", "reason": "不存在"},
                     {"outcome": "done"}, {"item": "没有冒号", "outcome": "done"}):
            code, r = call("POST", "/api/x/stats/classify", body=body)
            self.assertEqual((code, r["ok"]), (400, False), body)
        self.assertEqual(oplog.load(), [])

    def test_unknown_task_id(self):
        code, r = call("POST", "/api/x/stats/classify", body={"task": "nope", "outcome": "done"})
        self.assertEqual(code, 404)


class TestRebuild(Base):
    def test_rebuild_saves_a_snapshot(self):
        self.item("ticket:A-1")
        code, r = call("POST", "/api/x/stats/rebuild", body={"week": self.label})
        self.assertEqual((code, r["week"], r["current"]["caught"]["assistant"]), (200, self.label, 1))
        self.assertEqual(opstats.load_snapshot(self.label)["caught"]["assistant"], 1)
        self.assertEqual(call("POST", "/api/x/stats/rebuild", body={"week": "x"})[0], 400)


class TestConf(Base):
    def test_list_and_change_and_reset(self):
        code, r = call("GET", "/api/x/conf")
        keys = {i["key"]: i for i in r["items"]}
        self.assertEqual(keys["stats.week_card"]["value"], False)
        self.assertEqual(keys["stats.week_card"]["source"], "default")
        code, r = call("POST", "/api/x/conf", body={"scope": "personal", "key": "stats.week_card", "value": True})
        self.assertEqual((code, r["ok"]), (200, True))
        self.assertTrue(conf.get("stats.week_card"))
        self.assertEqual(call("GET", "/api/x/stats/week")[1]["card"]["enabled"], True)
        code, r = call("POST", "/api/x/conf", body={"scope": "personal", "key": "stats.week_card", "reset": True})
        self.assertEqual(code, 200)
        self.assertFalse(conf.get("stats.week_card"))

    def test_bad_value_and_unknown_key_are_refused_with_a_reason(self):
        for body in ({"key": "stats.week_card", "value": "是"}, {"key": "没有这一项", "value": 1},
                     {"key": "stats.week_card"}, {"scope": "project", "key": "stats.week_card", "value": True, "project": "P"}):
            code, r = call("POST", "/api/x/conf", body=body)
            self.assertEqual((code, r["ok"]), (400, False), body)
            self.assertTrue(r["msg"])

    def test_project_scope_values_do_not_leak_between_projects(self):
        import archive  # noqa: F401
        code, _ = call("POST", "/api/x/conf", body={"scope": "project", "project": "A", "key": "engine", "value": "generic"})
        self.assertEqual(code, 200)
        a = {i["key"]: i for i in call("GET", "/api/x/conf", {"project": "A"})[1]["items"]}
        b = {i["key"]: i for i in call("GET", "/api/x/conf", {"project": "B"})[1]["items"]}
        self.assertEqual((a["engine"]["value"], a["engine"]["source"]), ("generic", "project"))
        self.assertEqual((b["engine"]["value"], b["engine"]["source"]), ("classic", "default"))

    def test_changes_are_logged(self):
        call("POST", "/api/x/conf", body={"scope": "personal", "key": "stats.week_card", "value": True})
        evs = [e for e in oplog.load() if e["ev"] == "config"]
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["args"]["key"], "stats.week_card")


class TestFeedbackAndObserve(Base):
    def test_feedback_goes_into_one_list(self):
        self.assertEqual(call("POST", "/api/x/feedback", body={"text": "  "})[0], 400)
        call("POST", "/api/x/feedback", body={"text": "成效页的数字看不懂", "where": "stats"})
        time.sleep(0.01)
        call("POST", "/api/x/feedback", body={"text": "第二条"})
        _, r = call("GET", "/api/x/feedback")
        self.assertEqual([(i["text"], i["where"]) for i in r["items"]], [("第二条", ""), ("成效页的数字看不懂", "stats")])

    def test_observe_run_says_so_when_switched_off(self):
        code, r = call("POST", "/api/x/observe/run")
        self.assertEqual((code, r["ok"]), (200, False))
        self.assertIn("开关", r["msg"])
        self.assertEqual([e for e in oplog.load() if e["ev"] == "observe"], [])
