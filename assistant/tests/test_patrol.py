"""巡检：查询、模型评估和所有动作都是假的函数，数据是合成的。"""
import os
import time

from _xenv import DataDirCase
import conf
import extend
import oplog
import patrol

P = "DemoProj"
ME = ["我自己"]


def ticket(n, **kw):
    t = {"key": f"DEMO-{n}", "title": f"第 {n} 张", "status": "Open", "assignee": "", "reporter": "提单人",
         "priority": "Major", "updated": time.time() - 10 * 86400, "body": ""}
    t.update(kw)
    return t


class Fake:
    """记下每个注入函数被怎么调用的"""

    def __init__(self, tickets=(), verdicts=None, cost=0.1, total=True):
        self.tickets, self.verdicts, self.cost, self.total = list(tickets), dict(verdicts or {}), cost, total
        self.calls, self.fail, self.judged = [], set(), []

    def search(self, jql, start, limit):
        self.calls.append(("search", jql, start, limit))
        return self.tickets[start:start + limit], (len(self.tickets) if self.total else None)

    def judge(self, project, tickets, context):
        self.calls.append(("judge", project, [t["key"] for t in tickets]))
        self.judged.append((tickets, context))
        out = []
        for t in tickets:
            v = self.verdicts.get(t["key"])
            if v:
                out.append(dict({"key": t["key"], "why": "模型说的", "size": "s"}, **(v if isinstance(v, dict) else {"verdict": v})))
        return out, self.cost

    def _act(self, name, key, *rest):
        self.calls.append((name, key) + rest)
        return (False, "假装失败") if (name, key) in self.fail else (True, "")

    def deps(self, **more):
        d = {"search": self.search, "judge": self.judge, "me": lambda: list(ME),
             "reassign": lambda key, who: self._act("reassign", key, who),
             "comment": lambda key, text: self._act("comment", key, text),
             "queue": lambda t, pid: self._act("queue", t["key"], pid),
             "wait": lambda t, why: self._act("wait", t["key"], why)}
        d.update(more)
        return d

    def did(self, name):
        return [c[1:] for c in self.calls if c[0] == name]


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self._fns = dict(extend.CTX._fns)
        conf.put("personal", "patrol.enabled", True)
        conf.put("project", "board.query", "project = DEMO AND resolution = Unresolved", project=P)

    def tearDown(self):
        extend.CTX._fns.clear()
        extend.CTX._fns.update(self._fns)
        super().tearDown()

    def patrol(self, fake, **deps):
        ok, msg, pid = patrol.start(P, fake.deps(**deps), background=False)
        self.assertTrue(ok, msg)
        ok, msg = patrol.run(pid, fake.deps(**deps))
        return pid, ok, msg

    def verdicts(self, pid):
        return {t["key"]: t["verdict"] for t in patrol.get(pid)["tickets"]}


class TestSwitchAndStart(Base):
    def test_off_by_default_and_nothing_happens(self):
        conf.reset("personal", "patrol.enabled")
        self.assertFalse(conf.get("patrol.enabled"))
        f = Fake([ticket(1)])
        self.assertEqual(patrol.start(P, f.deps(), background=False), (False, patrol.OFF_MSG, ""))
        self.assertEqual(patrol.confirm("20260101-000000-abcd", deps=f.deps()), (False, patrol.OFF_MSG))
        for method, path in (("GET", "/api/x/patrol/list"), ("GET", "/api/x/patrol/get"), ("POST", "/api/x/patrol/start"),
                             ("POST", "/api/x/patrol/edit"), ("POST", "/api/x/patrol/rejudge"), ("POST", "/api/x/patrol/confirm")):
            code, r = extend.call(method, path, {"project": P}, {"project": P, "id": "x", "key": "DEMO-1"})
            self.assertEqual((code, r["ok"], r["msg"]), (200, False, patrol.OFF_MSG), path)
        self.assertEqual(f.calls, [])
        self.assertFalse(os.path.isdir(os.path.join(self.data, patrol.DIR_NAME)))

    def test_project_without_query_cannot_be_patrolled(self):
        ok, msg, pid = patrol.start("没填查询的项目", Fake().deps(), background=False)
        self.assertEqual((ok, pid), (False, ""))
        self.assertIn("查询条件", msg)

    def test_one_unfinished_patrol_per_project(self):
        f = Fake([ticket(1)])
        ok, _, pid = patrol.start(P, f.deps(), background=False)
        self.assertTrue(ok)
        again = patrol.start(P, f.deps(), background=False)
        self.assertEqual((again[0], again[2]), (False, pid))
        patrol.run(pid, f.deps())
        self.assertTrue(patrol.start(P, f.deps(), background=False)[0])        # 评估完的不挡新的

    def test_interrupted_patrol_is_marked_and_does_not_block(self):
        f = Fake([ticket(1)])
        _, _, pid = patrol.start(P, f.deps(), background=False)
        rec = patrol.get(pid)
        rec["updated_ts"] = time.time() - patrol.STALE_S - 5
        patrol.store.save_json(patrol._path(pid), rec)
        self.assertTrue(patrol.start(P, f.deps(), background=False)[0])
        self.assertEqual(patrol.get(pid)["status"], "failed")

    def test_record_ids_are_checked(self):
        for bad in ("", "../x", "..\\secrets", "20260101-000000-abcd/../x", None, 5):
            self.assertIsNone(patrol.get(bad))

    def test_default_search_not_wired_fails_cleanly(self):
        ok, _, pid = patrol.start(P, None, background=False)
        self.assertTrue(ok)
        ok, msg = patrol.run(pid)
        self.assertFalse(ok)
        rec = patrol.get(pid)
        self.assertEqual(rec["status"], "failed")
        self.assertIn("没有接上", rec["error"])


class TestPull(Base):
    def test_pages_until_everything_is_pulled(self):
        f = Fake([ticket(i) for i in range(120)])
        pid, ok, _ = self.patrol(f)
        rec = patrol.get(pid)
        self.assertTrue(ok)
        self.assertEqual((len(rec["tickets"]), rec["truncated"], rec["status"]), (120, False, "ready"))
        self.assertEqual([c[2:] for c in f.calls if c[0] == "search"], [(0, 50), (50, 50), (100, 50)])
        self.assertEqual(f.did("search")[0][0], "project = DEMO AND resolution = Unresolved")

    def test_limit_truncates_and_says_so(self):
        conf.put("personal", "patrol.max_tickets", 70)
        f = Fake([ticket(i) for i in range(200)])
        pid, _, _ = self.patrol(f)
        rec = patrol.get(pid)
        self.assertEqual((len(rec["tickets"]), rec["truncated"]), (70, True))
        self.assertTrue(patrol.summary(rec)["truncated"])

    def test_limit_without_total_is_reported_as_maybe_truncated(self):
        conf.put("personal", "patrol.max_tickets", 50)
        f = Fake([ticket(i) for i in range(80)], total=False)
        pid, _, _ = self.patrol(f)
        self.assertEqual((len(patrol.get(pid)["tickets"]), patrol.get(pid)["truncated"]), (50, True))

    def test_misbehaving_search_cannot_loop_forever(self):
        calls = []

        def search(jql, start, limit):
            calls.append(start)
            return [ticket(1)] * limit, 10 ** 6             # 永远给同一张、永远说还有
        pid, ok, _ = self.patrol(Fake(), search=search)
        self.assertTrue(ok)
        self.assertEqual(len(patrol.get(pid)["tickets"]), 1)
        self.assertLessEqual(len(calls), conf.get("patrol.max_tickets") // patrol.PAGE + 2)

    def test_search_error_marks_failed_and_can_resume(self):
        f = Fake([ticket(1), ticket(2)])

        def broken(jql, start, limit):
            raise OSError("网络断了")
        ok, _, pid = patrol.start(P, f.deps(), background=False)
        self.assertEqual(patrol.run(pid, f.deps(search=broken))[0], False)
        self.assertEqual(patrol.get(pid)["status"], "failed")
        self.assertTrue(patrol.run(pid, f.deps())[0])
        self.assertEqual((patrol.get(pid)["status"], len(patrol.get(pid)["tickets"])), ("ready", 2))


class TestRules(Base):
    def test_finished_status_is_skipped(self):
        done = sorted(patrol.archive.LazySet("jira.status.closed"))[0]
        f = Fake([ticket(1, status=done.upper()), ticket(2)])
        pid, _, _ = self.patrol(f)
        t = patrol.get(pid)["tickets"][0]
        self.assertEqual((t["verdict"], t["by"]), ("skip", "rule"))
        self.assertEqual(f.did("judge"), [(P, ["DEMO-2"])])                 # 规则定了的不交给模型

    def test_declined_words_become_handoff(self):
        conf.put("project", "role.declines", "美术资源、音效", project=P)
        conf.put("project", "people.handoff", ["同事甲"], project=P)
        f = Fake([ticket(1, title="换一下音效"), ticket(2, body="这是美术资源的问题"), ticket(3)])
        pid, _, _ = self.patrol(f)
        a, b, c = patrol.get(pid)["tickets"]
        self.assertEqual((a["verdict"], a["to"], a["by"]), ("handoff", "同事甲", "rule"))
        self.assertIn("音效", a["why"])
        self.assertEqual((b["verdict"], b["to"]), ("handoff", "同事甲"))
        self.assertEqual(c["verdict"], "unjudged")

    def test_handoff_target_left_blank_when_ambiguous(self):
        conf.put("project", "role.declines", "音效", project=P)
        conf.put("project", "people.handoff", ["同事甲", "同事乙"], project=P)
        pid, _, _ = self.patrol(Fake([ticket(1, title="音效不对")]))
        t = patrol.get(pid)["tickets"][0]
        self.assertEqual((t["verdict"], t["to"]), ("handoff", ""))

    def test_someone_else_recently_working_is_skipped(self):
        now = time.time()
        f = Fake([ticket(1, assignee="同事甲", updated=now - 86400),            # 别人，一天前动过
                  ticket(2, assignee="同事甲", updated=now - 9 * 86400),        # 别人，很久没动
                  ticket(3, assignee="我自己", updated=now - 86400),            # 本人
                  ticket(4, assignee="同事甲", updated="看不懂的时间")])
        pid, _, _ = self.patrol(f)
        self.assertEqual(self.verdicts(pid), {"DEMO-1": "skip", "DEMO-2": "unjudged", "DEMO-3": "unjudged", "DEMO-4": "unjudged"})

    def test_fresh_rule_needs_to_know_who_i_am(self):
        f = Fake([ticket(1, assignee="同事甲", updated=time.time() - 60)])
        pid, _, _ = self.patrol(f, me=lambda: [])
        self.assertEqual(self.verdicts(pid), {"DEMO-1": "unjudged"})

    def test_time_formats(self):
        base = patrol._ts("2026-12-24T10:00:00.000+0800")
        self.assertEqual(base, patrol._ts("2026-12-24T02:00:00Z"))
        self.assertEqual(base, patrol._ts("2026-12-24 02:00+00:00"))
        self.assertEqual(patrol._ts(base * 1000), base)
        self.assertIsNotNone(patrol._ts("2026-12-24"))
        self.assertIsNotNone(patrol._ts("2026-12-24 10:00"))
        for bad in ("", None, "昨天", "2026-13-40 10:00"):
            self.assertIsNone(patrol._ts(bad))


class TestModel(Base):
    def test_batches_and_applies_suggestions(self):
        conf.put("personal", "patrol.batch", 2)
        conf.put("project", "role.accepts", "客户端程序", project=P)
        f = Fake([ticket(i) for i in range(1, 6)], cost=0.01, verdicts={
            "DEMO-1": "mine_auto", "DEMO-2": "mine_manual", "DEMO-3": {"verdict": "handoff", "to": "同事甲"},
            "DEMO-4": "blocked", "DEMO-5": "skip"})
        pid, _, _ = self.patrol(f)
        rec = patrol.get(pid)
        self.assertEqual([c[2] for c in f.calls if c[0] == "judge"], [["DEMO-1", "DEMO-2"], ["DEMO-3", "DEMO-4"], ["DEMO-5"]])
        self.assertEqual(self.verdicts(pid), {"DEMO-1": "mine_auto", "DEMO-2": "mine_manual", "DEMO-3": "handoff",
                                              "DEMO-4": "blocked", "DEMO-5": "skip"})
        self.assertEqual({t["by"] for t in rec["tickets"]}, {"model"})
        self.assertEqual(rec["tickets"][2]["to"], "同事甲")
        self.assertAlmostEqual(rec["cost"], 0.03)
        self.assertEqual(f.judged[0][1]["accepts"], "客户端程序")              # 项目档案交给了评估
        self.assertEqual(patrol.counts(rec)["mine_auto"], 1)

    def test_budget_stops_and_marks_the_rest_unjudged(self):
        conf.put("personal", "patrol.batch", 2)
        conf.put("personal", "patrol.budget", 0.5)
        f = Fake([ticket(i) for i in range(1, 8)], cost=0.3, verdicts={f"DEMO-{i}": "mine_auto" for i in range(1, 8)})
        pid, ok, _ = self.patrol(f)
        rec = patrol.get(pid)
        self.assertTrue(ok)
        self.assertEqual(len(f.did("judge")), 2)                                # 0.3、0.6：第三批不再评估
        self.assertEqual(patrol.counts(rec)["unjudged"], 3)
        self.assertIn("上限", rec["warn"])
        self.assertIn("上限", rec["tickets"][-1]["why"])
        self.assertEqual(rec["status"], "ready")

    def test_zero_budget_never_calls_the_model(self):
        conf.put("personal", "patrol.budget", 0.0)
        f = Fake([ticket(1)], verdicts={"DEMO-1": "mine_auto"})
        pid, _, _ = self.patrol(f)
        self.assertEqual((f.did("judge"), self.verdicts(pid)), ([], {"DEMO-1": "unjudged"}))

    def test_without_a_model_everything_else_stays_unjudged(self):
        f = Fake([ticket(1), ticket(2)])
        pid, ok, _ = self.patrol(f, judge=None)
        self.assertTrue(ok)
        self.assertEqual(set(self.verdicts(pid).values()), {"unjudged"})

    def test_bad_model_output_is_not_trusted(self):
        conf.put("project", "people.handoff", ["同事甲"], project=P)
        f = Fake([ticket(1), ticket(2), ticket(3), ticket(4)], verdicts={
            "DEMO-1": {"verdict": "delete_everything"}, "DEMO-2": {"verdict": "handoff", "to": "不在名单里的人"},
            "DEMO-3": {"verdict": "mine_auto", "size": "巨大", "why": "x" * 5000}})
        pid, _, _ = self.patrol(f)
        a, b, c, d = patrol.get(pid)["tickets"]
        self.assertEqual((a["verdict"], a["by"]), ("unjudged", ""))
        self.assertEqual((b["verdict"], b["to"]), ("handoff", ""))               # 不在可以转交的人里：留空等人选
        self.assertEqual((c["verdict"], c["size"], len(c["why"])), ("mine_auto", "", patrol.WHY_LEN))
        self.assertEqual(d["verdict"], "unjudged")                               # 模型没给这一张

    def test_model_error_stops_and_keeps_rule_results(self):
        conf.put("personal", "patrol.batch", 1)
        done = sorted(patrol.archive.LazySet("jira.status.closed"))[0]
        calls = []

        def judge(project, tickets, context):
            calls.append(1)
            raise RuntimeError("模型挂了")
        pid, ok, _ = self.patrol(Fake([ticket(1, status=done), ticket(2), ticket(3)]), judge=judge)
        rec = patrol.get(pid)
        self.assertTrue(ok)
        self.assertEqual((len(calls), rec["status"]), (1, "ready"))              # 出错就停，不接着试
        self.assertEqual(self.verdicts(pid), {"DEMO-1": "skip", "DEMO-2": "unjudged", "DEMO-3": "unjudged"})
        self.assertIn("出错", rec["warn"])

    def test_running_again_only_judges_what_is_left(self):
        conf.put("personal", "patrol.batch", 1)
        conf.put("personal", "patrol.budget", 0.1)
        f = Fake([ticket(1), ticket(2), ticket(3)], cost=0.1, verdicts={f"DEMO-{i}": "mine_manual" for i in (1, 2, 3)})
        pid, _, _ = self.patrol(f)
        self.assertEqual(f.did("judge"), [(P, ["DEMO-1"])])
        conf.put("personal", "patrol.budget", 5.0)
        self.assertTrue(patrol.run(pid, f.deps())[0])
        self.assertEqual(f.did("judge"), [(P, ["DEMO-1"]), (P, ["DEMO-2"]), (P, ["DEMO-3"])])
        self.assertEqual(len(f.did("search")), 1)                                # 不重新拉


class TestEdit(Base):
    def setUp(self):
        super().setUp()
        self.f = Fake([ticket(1), ticket(2)], verdicts={"DEMO-1": "mine_manual", "DEMO-2": "mine_manual"})
        self.pid, _, _ = self.patrol(self.f)

    def test_user_edit(self):
        self.assertEqual(patrol.edit(self.pid, "demo-1", "handoff", to="同事甲", why="不是我这边的"), (True, "已改"))
        t = patrol.get(self.pid)["tickets"][0]
        self.assertEqual((t["verdict"], t["to"], t["why"], t["by"]), ("handoff", "同事甲", "不是我这边的", "user"))
        patrol.edit(self.pid, "DEMO-1", "skip", to="同事甲")
        self.assertEqual(patrol.get(self.pid)["tickets"][0]["to"], "")           # 不是转交就不留转给谁

    def test_bad_edits_are_refused(self):
        self.assertFalse(patrol.edit(self.pid, "DEMO-1", "unjudged")[0])
        self.assertFalse(patrol.edit(self.pid, "DEMO-1", "乱填")[0])
        self.assertFalse(patrol.edit(self.pid, "DEMO-9", "skip")[0])
        self.assertFalse(patrol.edit("20260101-000000-abcd", "DEMO-1", "skip")[0])

    def test_user_edits_survive_another_run(self):
        patrol.edit(self.pid, "DEMO-1", "skip", why="我说的")
        patrol.run(self.pid, self.f.deps())
        self.assertEqual(patrol.get(self.pid)["tickets"][0]["by"], "user")

    def test_rejudge_one(self):
        patrol.edit(self.pid, "DEMO-1", "skip")
        self.f.verdicts["DEMO-1"] = "blocked"
        self.assertTrue(patrol.rejudge(self.pid, "DEMO-1", self.f.deps())[0])
        t = patrol.get(self.pid)["tickets"][0]
        self.assertEqual((t["verdict"], t["by"]), ("blocked", "model"))
        self.assertEqual(self.f.did("judge")[-1], (P, ["DEMO-1"]))

    def test_no_edit_after_confirm(self):
        patrol.edit(self.pid, "DEMO-1", "blocked", why="等接口")
        self.assertTrue(patrol.confirm(self.pid, deps=self.f.deps())[0])
        self.assertFalse(patrol.edit(self.pid, "DEMO-2", "skip")[0])
        self.assertFalse(patrol.rejudge(self.pid, "DEMO-2", self.f.deps())[0])
        self.assertFalse(patrol.run(self.pid, self.f.deps())[0])


class TestConfirm(Base):
    def make(self, **kw):
        f = Fake([ticket(1), ticket(2, assignee="同事乙"), ticket(3), ticket(4), ticket(5), ticket(6, assignee="我自己")],
                 verdicts={"DEMO-1": {"verdict": "handoff", "to": "同事甲", "why": "这是服务端的事"},
                           "DEMO-2": "mine_auto", "DEMO-3": {"verdict": "blocked", "why": "等策划回复"},
                           "DEMO-4": "mine_manual", "DEMO-5": "skip", "DEMO-6": "mine_auto"}, **kw)
        pid, _, _ = self.patrol(f)
        f.calls.clear()
        return f, pid

    def results(self, pid):
        return {t["key"]: (t["result"] or {}).get("ok") for t in patrol.get(pid)["tickets"]}

    def test_nothing_is_written_before_confirm(self):
        f, pid = self.make()
        patrol.edit(pid, "DEMO-4", "handoff", to="同事甲")
        patrol.rejudge(pid, "DEMO-5", f.deps())
        self.assertEqual([c for c in f.calls if c[0] in ("reassign", "comment", "queue", "wait")], [])
        self.assertEqual(oplog.load(), [e for e in oplog.load() if e["ev"] == "config"])

    def test_three_kinds_of_actions(self):
        f, pid = self.make()
        ok, msg = patrol.confirm(pid, deps=f.deps())
        self.assertTrue(ok, msg)
        self.assertEqual([c for c in f.calls if c[0] != "judge"], [
            ("comment", "DEMO-1", "这是服务端的事"), ("reassign", "DEMO-1", "同事甲"),      # 先评论再改派
            ("reassign", "DEMO-2", "我自己"), ("queue", "DEMO-2", pid),                      # 不是本人的先改派给本人
            ("wait", "DEMO-3", "等策划回复"),
            ("queue", "DEMO-6", pid)])                                                       # 已经是本人的不改派
        self.assertEqual(self.results(pid), {"DEMO-1": True, "DEMO-2": True, "DEMO-3": True, "DEMO-4": None,
                                             "DEMO-5": None, "DEMO-6": True})
        self.assertEqual(patrol.get(pid)["status"], "done")
        evs = [(e["ev"], e["item"], e.get("op"), e.get("outcome")) for e in oplog.load() if e["ev"] != "config"]
        self.assertEqual(evs, [("act", "ticket:DEMO-1", "patrol.handoff", None),
                               ("close", "ticket:DEMO-1", "patrol.handoff", "handed_off"),
                               ("open", "ticket:DEMO-2", "patrol.queue", None),
                               ("act", "ticket:DEMO-3", "patrol.wait", None),
                               ("open", "ticket:DEMO-6", "patrol.queue", None)])
        self.assertEqual({(e["who"], e["rung"], e["src"], e["project"]) for e in oplog.load() if e["ev"] != "config"},
                         {("assistant", 3, "button", P)})

    def test_only_chosen_keys(self):
        f, pid = self.make()
        patrol.confirm(pid, keys=["demo-3"], deps=f.deps())
        self.assertEqual([c[:2] for c in f.calls], [("wait", "DEMO-3")])

    def test_one_failure_does_not_stop_the_rest_and_retry_skips_done(self):
        f, pid = self.make()
        f.fail = {("reassign", "DEMO-1"), ("queue", "DEMO-2")}
        ok, msg = patrol.confirm(pid, deps=f.deps())
        self.assertTrue(ok)
        self.assertIn("成功 2 张", msg)
        self.assertEqual(self.results(pid), {"DEMO-1": False, "DEMO-2": False, "DEMO-3": True, "DEMO-4": None,
                                             "DEMO-5": None, "DEMO-6": True})
        self.assertNotIn("ticket:DEMO-1", [e["item"] for e in oplog.load() if e["ev"] != "config"])    # 没改派成的不记
        f.fail, f.calls = set(), []
        self.assertTrue(patrol.confirm(pid, deps=f.deps())[0])
        self.assertEqual(f.calls, [("reassign", "DEMO-1", "同事甲"),                 # 评论上次发过了，不再发
                                   ("queue", "DEMO-2", pid)])                        # 改派上次成了，不再改
        self.assertEqual(set(self.results(pid).values()), {True, None})
        self.assertEqual(patrol.confirm(pid, deps=f.deps()), (False, "没有要执行的"))

    def test_failed_comment_means_no_reassign(self):
        f, pid = self.make()
        f.fail = {("comment", "DEMO-1")}
        patrol.confirm(pid, keys=["DEMO-1"], deps=f.deps())
        self.assertEqual([c[:2] for c in f.calls], [("comment", "DEMO-1")])
        self.assertIn("没有改派", patrol.get(pid)["tickets"][0]["result"]["msg"])

    def test_handoff_without_target_is_not_executed(self):
        f, pid = self.make()
        patrol.edit(pid, "DEMO-1", "handoff", to="")
        patrol.confirm(pid, keys=["DEMO-1"], deps=f.deps())
        self.assertEqual(f.calls, [])
        self.assertEqual(self.results(pid)["DEMO-1"], False)

    def test_exception_in_an_action_is_contained(self):
        f, pid = self.make()

        def boom(t, why):
            raise OSError("写不进去")
        self.assertTrue(patrol.confirm(pid, deps=f.deps(wait=boom))[0])
        r = self.results(pid)
        self.assertEqual((r["DEMO-3"], r["DEMO-6"]), (False, True))

    def test_queue_needs_to_know_who_i_am(self):
        f, pid = self.make()
        patrol.confirm(pid, keys=["DEMO-2"], deps=f.deps(me=lambda: []))
        self.assertEqual(f.calls, [])
        self.assertIn("名字", patrol.get(pid)["tickets"][1]["result"]["msg"])

    def test_defaults_write_nothing(self):
        f, pid = self.make()
        ok, msg = patrol.confirm(pid, deps={"me": lambda: list(ME)})              # 动作一个都没注入
        self.assertTrue(ok)
        self.assertIn("成功 0 张", msg)
        for t in patrol.get(pid)["tickets"]:
            if t["result"]:
                self.assertIn("没有接上", t["result"]["msg"])
        self.assertEqual([e for e in oplog.load() if e["ev"] != "config"], [])

    def test_cannot_confirm_twice_at_once(self):
        f, pid = self.make()
        patrol._busy.add(pid)
        try:
            self.assertEqual(patrol.confirm(pid, deps=f.deps()), (False, "这次巡检正在进行"))
        finally:
            patrol._busy.discard(pid)


class TestApi(Base):
    def setUp(self):
        super().setUp()
        extend.bind(my_projects=lambda: [P, "没填查询的项目"])

    def test_list_get_edit(self):
        f = Fake([ticket(1, body="正文" * 300)], verdicts={"DEMO-1": "mine_manual"})
        pid, _, _ = self.patrol(f)
        code, r = extend.call("GET", "/api/x/patrol/list")
        self.assertEqual((code, r["ok"], r["projects"]), (200, True, [P]))        # 只列填了查询条件的
        self.assertEqual((r["items"][0]["id"], r["items"][0]["total"], r["items"][0]["counts"]["mine_manual"]), (pid, 1, 1))
        for q in ({"id": pid}, {"project": P}):
            code, r = extend.call("GET", "/api/x/patrol/get", q)
            self.assertEqual((r["ok"], r["patrol"]["id"]), (True, pid))
            self.assertNotIn("body", r["patrol"]["tickets"][0])                   # 正文不给页面
        self.assertEqual(extend.call("GET", "/api/x/patrol/get", {"id": "../x"})[1]["ok"], False)
        code, r = extend.call("POST", "/api/x/patrol/edit", {}, {"id": pid, "key": "DEMO-1", "verdict": "skip", "why": "不用做"})
        self.assertEqual(r, {"ok": True, "msg": "已改"})
        self.assertEqual(patrol.get(pid)["tickets"][0]["verdict"], "skip")

    def test_start_over_the_api_fails_cleanly_when_search_is_not_wired(self):
        code, r = extend.call("POST", "/api/x/patrol/start", {}, {"project": P})
        self.assertEqual((code, r["ok"]), (200, True))
        for _ in range(100):
            if patrol.get(r["id"])["status"] == "failed":
                break
            time.sleep(0.02)
        self.assertIn("没有接上", patrol.get(r["id"])["error"])

    def test_confirm_over_the_api_with_nothing_to_do(self):
        pid, _, _ = self.patrol(Fake([ticket(1)], verdicts={"DEMO-1": "skip"}))
        code, r = extend.call("POST", "/api/x/patrol/confirm", {}, {"id": pid})
        self.assertEqual((code, r["ok"], r["msg"]), (200, False, "没有要执行的"))


if __name__ == "__main__":
    import unittest
    unittest.main()
