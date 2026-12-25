"""第 7 步：升级建议、降级、沉淀建议、目标线。流水是合成的，起草声明的模型是假的函数。"""
import json
import os

from _xenv import DataDirCase
import command
import conf
import extend
import ladder
import opcatalog
import oplog
import opstats
import runner

P = "DemoProj"
OP = "op.合成打包"
T0 = 1_780_000_000          # 要早于真实的现在：接口用的是真实时间


def decl(name="合成打包", level="confirm", aliases=("合成打个包",)):
    return {"name": name, "aliases": list(aliases), "summary": "", "level": level, "projects": ["*"],
            "params": [{"name": "job", "label": "构建任务", "from": "project:jenkins.jobs"}],
            "steps": [{"run": "jenkins_build", "with": {"job": "{job}"}, "label": "触发「{job}」"}]}


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self._fns = dict(extend.CTX._fns)
        self.notes = []
        extend.bind(notify=lambda *a, **k: self.notes.append(a), my_projects=lambda: [P])
        conf.put("personal", "command.enabled", True)
        conf.put("project", "jenkins.jobs", {"日常包": {"url": "https://ci.example.test/job/daily", "kind": "daily"},
                                              "发布包": {"url": "https://ci.example.test/job/release", "kind": "release"}}, project=P)
        self.put(decl())
        self.n = 0

    def tearDown(self):
        extend.CTX._fns.clear()
        extend.CTX._fns.update(self._fns)
        super().tearDown()

    def put(self, d):
        folder = os.path.join(self.data, opcatalog.DIR_NAME)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, d["name"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)

    def trial(self, n=1, by="", op=OP, project=P, who="assistant", end="done", outcome="done"):
        """加 n 次尝试，一次比一次晚。by：这一次里使用者做了什么"""
        keys = []
        for _ in range(n):
            self.n += 1
            key, ts = f"op:demo-{self.n}", T0 + self.n * 600
            oplog.record("open", key, ts=ts, project=project, op=op, who=who, rung=2, src="text")
            if by:
                oplog.record("intervene", key, ts=ts + 10, by=by, src="button")
            oplog.record("close", key, ts=ts + 60, end=end, **({"outcome": outcome} if end == "done" else {}))
            keys.append(key)
        return keys

    @property
    def now(self):
        return T0 + (self.n + 1) * 600

    def sugg(self):
        return [(s["project"], s["op"], s["applicable"]) for s in ladder.suggestions(self.now)]

    def auto(self, project=P):
        return list(conf.get("ops.auto", project=project) or [])


class TestLevel(Base):
    def test_default_changes_nothing(self):
        d = opcatalog.get("合成打包")
        self.assertEqual((self.auto(), opcatalog.level_for(d, P)), ([], "confirm"))
        self.assertFalse(runner.create(P, [(d, {"job": "日常包"})], "x")["auto"])

    def test_upgraded_in_one_project_only(self):
        conf.put("project", "ops.auto", ["合成打包"], project=P)
        d = opcatalog.get("合成打包")
        self.assertEqual((opcatalog.level_for(d, P), opcatalog.level_for(d, "别的项目"), opcatalog.level_for(d, "")),
                         ("auto", "confirm", "confirm"))
        row = [o for o in opcatalog.describe(P) if o["name"] == "合成打包"][0]
        self.assertEqual((row["level"], row["upgraded"]), ("auto", True))

    def test_always_confirm_declarations_cannot_be_upgraded_by_config(self):
        self.put(decl("合成慎重", "always_confirm", []))
        conf.put("project", "ops.auto", ["合成慎重"], project=P)
        self.assertEqual(opcatalog.level_for(opcatalog.get("合成慎重"), P), "always_confirm")

    def test_upgraded_runs_without_asking_but_release_still_waits(self):
        conf.put("project", "ops.auto", ["合成打包"], project=P)
        calls = []
        deps = {"jenkins_build": lambda url, params: (calls.append(url), (True, "已触发"))[1]}
        r = command.handle("合成打个包", P, deps, {"job": "日常包"})
        self.assertEqual((r["run"]["status"], len(calls)), ("done", 1))
        r = command.handle("合成打个包", P, deps, {"job": "发布包"})
        self.assertEqual((r["run"]["status"], len(calls)), ("waiting_confirm", 1))


class TestSuggest(Base):
    def test_nineteen_is_not_enough_twenty_is(self):
        self.trial(19)
        self.assertEqual(self.sugg(), [])
        self.trial(1)
        self.assertEqual(self.sugg(), [(P, OP, True)])
        s = ladder.suggestions(self.now)[0]
        self.assertEqual((s["name"], s["n"], s["streak"], s["window"]), ("合成打包", 20, 20, 20))

    def test_an_intervention_restarts_the_count(self):
        for by in ladder.INTERVENED:
            self.trial(10)
            self.trial(1, by=by)
            self.trial(19)
            self.assertEqual(self.sugg(), [], by)
        self.trial(1)
        self.assertEqual(self.sugg(), [(P, OP, True)])

    def test_plain_approvals_are_not_interventions(self):
        self.trial(10, by="approve")
        self.trial(10, by="confirm_start")
        self.assertEqual(self.sugg(), [(P, OP, True)])

    def test_what_breaks_consistency(self):
        for kw in ({"end": "cancelled"}, {"outcome": "wrong"}):
            self.trial(1, **kw)
            self.trial(19)
            self.assertEqual(self.sugg(), [], kw)
        self.trial(1)
        key = self.trial(19)[-1]
        self.assertIn((P, OP, True), self.sugg())
        oplog.record("incident", key, ts=self.now - 1, note="后来发现包打错了")
        self.assertNotIn(OP, [s[1] for s in self.sugg()])

    def test_handing_off_is_a_normal_result_for_some_operations(self):
        self.trial(20, outcome="handed_off", op="patrol.handoff")
        self.assertEqual([s[1] for s in self.sugg()], ["patrol.handoff"])

    def test_only_work_by_the_assistant_counts_and_units_are_separate(self):
        self.trial(20, who="manual")
        self.trial(10)
        self.trial(10, project="别的项目")
        self.trial(10, op="op.别的操作")
        self.assertEqual(self.sugg(), [])

    def test_units_that_cannot_be_upgraded_say_why(self):
        self.put(decl("合成慎重", "always_confirm", []))
        self.trial(20, op="op.合成慎重")
        self.trial(20, op="patrol.handoff")
        self.trial(20, op="op.plan")
        got = {s["op"]: (s["applicable"], s["why_not"]) for s in ladder.suggestions(self.now)}
        self.assertEqual(sorted(got), ["op.plan", "op.合成慎重", "patrol.handoff"])
        self.assertTrue(all(not ok and why for ok, why in got.values()))
        for op in got:
            self.assertFalse(ladder.accept(P, op, self.now)[0])
        self.assertEqual(self.auto(), [])

    def test_window_is_config(self):
        conf.put("personal", "ladder.window", 5)
        self.trial(5)
        self.assertEqual(self.sugg(), [(P, OP, True)])
        self.assertFalse(conf.put("personal", "ladder.window", 1)[0])


class TestAccept(Base):
    def test_accept_writes_config_and_the_suggestion_goes_away(self):
        self.trial(20)
        ok, msg = ladder.accept(P, OP, self.now)
        self.assertTrue(ok, msg)
        self.assertEqual((self.auto(), self.sugg()), (["合成打包"], []))
        self.assertTrue(ladder.accept(P, OP, self.now)[0])
        self.assertEqual(self.auto(), ["合成打包"])                       # 再点一次不会重复

    def test_accept_rechecks_the_evidence(self):
        self.trial(20)
        self.trial(1, by="rework")                                        # 建议出来以后又被打回了一次
        ok, msg = ladder.accept(P, OP, self.now)
        self.assertFalse(ok)
        self.assertIn("证据不够", msg)
        self.assertEqual(self.auto(), [])
        self.assertFalse(ladder.accept(P, "op.不存在的操作", self.now)[0])
        self.assertFalse(ladder.accept("", "", self.now)[0])

    def test_dismiss_snoozes(self):
        self.trial(20)
        ladder.dismiss(P, OP, self.now)
        self.assertEqual(self.sugg(), [])
        later = self.now + 29 * 86400
        self.assertEqual([s["op"] for s in ladder.suggestions(later)], [OP])
        self.assertEqual(self.auto(), [])


class TestDemote(Base):
    def test_incident_demotes_once_and_needs_no_approval(self):
        key = self.trial(20)[-1]
        ladder.accept(P, OP, self.now)
        self.assertEqual(ladder.sweep(self.now), [])
        oplog.record("incident", key, ts=self.now, note="包打错了")
        self.n += 1
        got = ladder.sweep(self.now)
        self.assertEqual([(d["project"], d["name"], d["note"]) for d in got], [(P, "合成打包", "包打错了")])
        self.assertEqual((self.auto(), len(self.notes)), ([], 1))
        self.assertEqual(ladder.sweep(self.now + 600), [])
        self.assertEqual(len(self.notes), 1)
        self.assertEqual(len(ladder.demotions()), 1)
        self.assertEqual(self.sugg(), [])                                  # 出过事故的那次不算一致，要重新攒

    def test_incident_right_after_the_upgrade_counts_even_if_never_swept_before(self):
        key = self.trial(20)[-1]
        ladder.accept(P, OP, self.now)                                     # 之前一次巡查都没有跑过
        self.n += 1
        oplog.record("incident", key, ts=self.now - 1, note="刚升级就出事")
        self.assertEqual([d["name"] for d in ladder.sweep(self.now)], ["合成打包"])
        self.assertEqual(self.auto(), [])

    def test_old_incidents_do_not_demote_a_later_upgrade(self):
        key = self.trial(1)[0]
        oplog.record("incident", key, ts=self.now, note="很早以前的事")
        self.trial(20)
        ladder.accept(P, OP, self.now)
        self.assertEqual((ladder.sweep(self.now), self.auto()), ([], ["合成打包"]))
        self.assertEqual((ladder.sweep(self.now + 600), self.auto()), ([], ["合成打包"]))

    def test_incident_elsewhere_changes_nothing(self):
        self.trial(20)
        ladder.accept(P, OP, self.now)
        ladder.sweep(self.now)
        other = self.trial(1, op="patrol.handoff")[0]
        other2 = self.trial(1, project="别的项目")[0]
        oplog.record("incident", other, ts=self.now)
        oplog.record("incident", other2, ts=self.now)
        self.assertEqual((ladder.sweep(self.now + 60), self.auto(), self.notes), ([], ["合成打包"], []))

    def test_weekly_summary_lists_demotions_only_when_there_are_some(self):
        week = opstats.week_of(self.now)
        cur = {"week": week[2]}
        self.assertNotIn("降级记录", opstats.summary_text(cur))
        key = self.trial(20)[-1]
        ladder.accept(P, OP, self.now)
        ladder.sweep(self.now)
        oplog.record("incident", key, ts=self.now)
        ladder.sweep(self.now + 60)
        text = opstats.summary_text({"week": opstats.week_of(self.now + 60)[2]})
        self.assertIn("六、降级记录", text)
        self.assertIn("「合成打包」", text)
        self.assertEqual(ladder.week_lines(0, 1), [])


class TestDistill(Base):
    def say(self, text, project=P, ago=3600):
        ladder.note_adhoc(project, text, self.now - ago)

    def good(self):
        return decl("合成新操作", "auto", ["来个合成新操作"])

    def test_three_of_a_kind_in_a_week(self):
        self.say("帮我把 DEMO-12 的截图发到群里")
        self.say("把 DEMO-345 的截图发群里")
        self.assertEqual(ladder.distill(self.now), [])
        self.say("帮我把 DEMO-7 的截图发到群里吧")
        got = ladder.distill(self.now)
        self.assertEqual([(g["project"], g["count"]) for g in got], [(P, 3)])
        self.assertEqual(len(got[0]["samples"]), 3)

    def test_what_does_not_group(self):
        self.say("帮我把截图发到群里")
        self.say("帮我把截图发到群里", project="别的项目")
        self.say("帮我把截图发到群里", ago=8 * 86400)
        self.say("今天晚饭吃什么")
        self.say("   ")
        self.say("12345 !!!")
        self.assertEqual(ladder.distill(self.now), [])

    def test_command_records_what_it_could_not_match(self):
        for _ in range(3):
            self.assertEqual(command.handle("帮我把截图发到群里", P)["kind"], "adhoc")
        command.handle("合成打个包", P, None, {"job": "日常包"})                # 对上了的不记
        got = ladder.distill()
        self.assertEqual([(g["count"], g["samples"][0]) for g in got], [(3, "帮我把截图发到群里")])

    def three(self):
        for _ in range(3):
            self.say("帮我把截图发到群里")
        return ladder.distill(self.now)[0]["id"]

    def test_draft_is_not_wired_by_default(self):
        gid = self.three()
        ok, msg, d = ladder.draft(gid, None, self.now)
        self.assertEqual((ok, d), (False, None))
        self.assertIn("没有接上", msg)
        self.assertFalse(ladder.draft("没有这条", {"draft": lambda s, c: self.good()}, self.now)[0])

    def test_bad_drafts_are_dropped(self):
        gid = self.three()
        bad = [None, "不是声明", {"name": "缺步骤"}, dict(self.good(), steps=[{"run": "rm_rf", "with": {}}]),
               dict(self.good(), steps=[{"run": "command", "with": {"name": "{undeclared}"}}])]
        for b in bad:
            ok, msg, d = ladder.draft(gid, {"draft": lambda s, c, b=b: b}, self.now)
            self.assertEqual((ok, d), (False, None), b)

        def boom(s, c):
            raise RuntimeError("模型挂了")
        self.assertFalse(ladder.draft(gid, {"draft": boom}, self.now)[0])
        self.assertFalse(ladder.save_draft(gid)[0])
        self.assertIsNone(opcatalog.get("合成新操作"))

    def test_draft_then_save(self):
        gid = self.three()
        seen = []
        ok, msg, d = ladder.draft(gid, {"draft": lambda s, c: (seen.append((s, [x["name"] for x in c])), self.good())[1]}, self.now)
        self.assertTrue(ok, msg)
        self.assertEqual((d["level"], seen[0][0]), ("confirm", ["帮我把截图发到群里"] * 3))
        self.assertIn("合成打包", seen[0][1])
        self.assertIsNone(opcatalog.get("合成新操作"))                       # 只是草稿，还没进目录
        self.assertEqual(ladder.distill(self.now)[0]["draft"]["name"], "合成新操作")
        ok, msg = ladder.save_draft(gid)
        self.assertTrue(ok, msg)
        saved = opcatalog.get("合成新操作")
        self.assertEqual((saved["level"], saved["origin"]), ("confirm", "data"))   # 模型写的是 auto：存进去一定是确认
        self.assertFalse(ladder.save_draft(gid)[0])
        self.assertEqual(ladder.distill(self.now), [])                       # 做成标准操作以后不再建议

    def test_cannot_shadow_an_existing_operation(self):
        gid = self.three()
        for clash in (decl("合成打包", aliases=[]), decl("另一个名字", aliases=["合成打个包"]), decl("../逃出去", aliases=[])):
            ok, _, _ = ladder.draft(gid, {"draft": lambda s, c, d=clash: d}, self.now)
            if ok:
                self.assertFalse(ladder.save_draft(gid)[0], clash["name"])
        self.assertEqual(sorted(o["name"] for o in opcatalog.load_all() if o["origin"] == "data"), ["合成打包"])

    def test_dismiss(self):
        gid = self.three()
        ladder.dismiss_distill(gid, self.now)
        self.assertEqual(ladder.distill(self.now), [])


def weeks(vals):
    """从旧到新的每周数字；标签现编，只要和本周的不同"""
    return [{"week": f"demo-{i}", "caught_rate": c, "first_pass_rate": f} for i, (c, f) in enumerate(vals)]


class TestGoal(Base):
    WEEK = 7 * 86400

    def at(self, n):
        return T0 + n * self.WEEK

    def test_baseline_only_records(self):
        g = ladder.goal(self.at(0))
        self.assertEqual((g["phase"], g["weeks_left"]), ("baseline", 4))
        self.assertEqual(ladder.goal(self.at(3))["weeks_left"], 1)
        ok, msg = ladder.set_goal({"caught_rate": 0.5}, self.at(3))
        self.assertFalse(ok)
        self.assertIsNone(ladder.goal(self.at(3))["values"])

    def test_proposed_from_the_baseline_average(self):
        ladder.goal(self.at(0))
        g = ladder.goal(self.at(4), weeks([(0.4, 0.8), (0.5, 0.9), (None, None), (0.6, 1.0)]))
        self.assertEqual((g["phase"], g["proposed"]), ("proposed", {"caught_rate": 0.5, "first_pass_rate": 0.9}))

    def test_tracking_reached_confirmed(self):
        ladder.goal(self.at(0))
        for bad in ({"caught_rate": 1.5}, {"caught_rate": "高"}, {"caught_rate": True}, {}, {"caught_rate": None}):
            self.assertFalse(ladder.set_goal(bad, self.at(4))[0], bad)
        self.assertTrue(ladder.set_goal({"caught_rate": 0.6, "first_pass_rate": 0.9}, self.at(4))[0])
        base = [(0.4, 0.8)] * 4
        g = ladder.goal(self.at(6), weeks(base + [(0.7, 0.95), (0.5, 0.95)]))
        self.assertEqual((g["phase"], g["streak"]), ("tracking", 0))
        g = ladder.goal(self.at(7), weeks(base + [(0.5, 0.95), (0.7, 0.95), (0.6, 0.9)]))
        self.assertEqual((g["phase"], g["streak"]), ("tracking", 2))
        self.assertFalse(ladder.confirm_goal(self.at(7))[0])
        hist = weeks(base + [(0.7, 0.95), (0.6, 0.9), (0.9, 1.0)])
        self.assertEqual(ladder.goal(self.at(7), hist)["phase"], "reached")
        g = ladder.goal(self.at(7), weeks(base + [(0.7, 0.95), (0.6, None), (0.9, 1.0)]))     # 有一周没有数：不算达到
        self.assertEqual((g["phase"], g["streak"]), ("tracking", 1))

    def test_confirm_needs_the_streak(self):
        ladder.goal(self.at(0))
        ladder.set_goal({"caught_rate": 0.0}, self.at(4))
        old = opstats.history
        opstats.history = lambda n, label=None: weeks([(0.1, None)] * (n - 1)) + [{"week": label}]
        try:
            self.assertEqual(ladder.goal(self.at(6))["phase"], "tracking")
            self.assertFalse(ladder.confirm_goal(self.at(6))[0])
            self.assertEqual(ladder.goal(self.at(7))["phase"], "reached")
            self.assertTrue(ladder.confirm_goal(self.at(7))[0])
            self.assertEqual(ladder.goal(self.at(8))["phase"], "confirmed")
            ladder.set_goal({"caught_rate": 0.5}, self.at(8))                # 调高目标：重新跟踪
            self.assertEqual(ladder.goal(self.at(8))["phase"], "tracking")
        finally:
            opstats.history = old


class TestApi(Base):
    def test_state_and_actions(self):
        code, r = extend.call("GET", "/api/x/ladder/state", {}, {})
        self.assertEqual((code, r["ok"], r["suggestions"], r["distill"], r["goal"]["phase"]), (200, True, [], [], "baseline"))
        self.trial(20)
        r = extend.call("GET", "/api/x/ladder/state", {}, {})[1]
        self.assertEqual([(u["project"], u["op"], u["n"], u["streak"]) for u in r["units"]], [(P, OP, 20, 20)])
        self.assertEqual(len(r["suggestions"]), 1)
        self.assertEqual(extend.call("POST", "/api/x/ladder/accept", {}, {"project": P, "op": OP})[1]["ok"], True)
        self.assertEqual(self.auto(), ["合成打包"])
        for path, body in (("draft", {"id": "x"}), ("save_draft", {"id": "x"}), ("confirm_goal", {}), ("goal", {"values": {}})):
            code, r = extend.call("POST", "/api/x/ladder/" + path, {}, body)
            self.assertEqual((code, r["ok"]), (200, False), path)


if __name__ == "__main__":
    import unittest
    unittest.main()
