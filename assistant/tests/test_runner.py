"""步骤执行器和指令入口：所有对外的动作和模型都是假的函数，数据是合成的。"""
import json
import os

from _xenv import DataDirCase
import command
import conf
import extend
import opcatalog
import oplog
import runner

P = "DemoProj"
URL = "https://ci.example.test/job/"


def decl(name="合成打包", level="confirm", steps=None, params=None, aliases=("合成打个包",)):
    return {"name": name, "aliases": list(aliases), "summary": "", "level": level, "projects": ["*"],
            "params": params if params is not None else [{"name": "job", "label": "构建任务", "from": "project:jenkins.jobs"}],
            "steps": steps or [{"run": "jenkins_build", "with": {"job": "{job}"}, "label": "触发「{job}」"},
                               {"run": "jenkins_wait", "with": {"job": "{job}", "timeout_min": 30}, "label": "等「{job}」结束"}]}


class Fake:
    def __init__(self):
        self.calls, self.fail, self.waits = [], set(), 0

    def _r(self, name, *args):
        self.calls.append((name,) + args)
        return (False, "假装失败") if name in self.fail else (True, "好了", {"n": len(self.calls)})

    def jenkins_wait(self, url, prev):
        self.calls.append(("jenkins_wait", url, prev.get("n")))
        if self.waits > 0:
            self.waits -= 1
            return {"ok": True, "wait": True, "msg": "还在跑"}
        return (False, "构建失败") if "jenkins_wait" in self.fail else (True, "构建成功")

    def deps(self, **more):
        d = {"jenkins_build": lambda url, params: self._r("jenkins_build", url, json.dumps(params, sort_keys=True)),
             "jenkins_wait": self.jenkins_wait,
             "command": lambda entry, args: self._r("command", entry["name"], tuple(args)),
             "ticket": lambda action, key, to, text: self._r("ticket", action, key, to),
             "message": lambda to, text: self._r("message", to, text),
             "agent": lambda prompt, mode: self._r("agent", mode),
             "patrol": lambda project: (True, "开始巡检", "20260101-000000-abcd")}
        d.update(more)
        return d

    def names(self):
        return [c[0] for c in self.calls]


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self._fns = dict(extend.CTX._fns)
        conf.put("personal", "command.enabled", True)
        conf.put("project", "jenkins.jobs", {
            "日常包": {"url": URL + "daily", "kind": "daily", "params": {"BRANCH": "main", "CLEAN": False}},
            "发布包": {"url": URL + "release", "kind": "release"},
            "提审包": {"url": URL + "submit", "kind": "submit"},
            "没写性质": {"url": URL + "unknown"}}, project=P)
        conf.put("project", "commands", {"预演同步": {"argv": ["sync-tool", "--dry-run"], "writes": False},
                                          "执行同步": {"argv": ["sync-tool"], "writes": True}}, project=P)
        self.f = Fake()

    def tearDown(self):
        extend.CTX._fns.clear()
        extend.CTX._fns.update(self._fns)
        super().tearDown()

    def put(self, d):
        folder = os.path.join(self.data, opcatalog.DIR_NAME)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, d["name"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        return opcatalog.get(d["name"])

    def run_of(self, d, params=None):
        return runner.create(P, [(self.put(d), params if params is not None else {"job": "日常包"})], "合成的一句话")

    def status(self, rid):
        rec = runner.get(rid)
        return rec["status"], [s["status"] for s in rec["steps"]]

    def events(self):
        return [(e["ev"], e.get("by") or e.get("end") or "") for e in oplog.load() if e["ev"] != "config"]


class TestMustConfirm(Base):
    def check(self, step, op=""):
        return bool(runner.must_confirm(step, op, P))

    def test_builds(self):
        b = lambda job: {"run": "jenkins_build", "with": {"job": job}}     # noqa: E731
        self.assertFalse(self.check(b("日常包")))
        for job in ("发布包", "提审包", "没写性质", "档案里没有的", "", None):
            self.assertTrue(self.check(b(job)), job)

    def test_other_actions(self):
        self.assertTrue(self.check({"run": "message", "with": {"to": "某人", "text": "好的"}}))
        self.assertTrue(self.check({"run": "ticket", "with": {"action": "assign", "key": "DEMO-1", "to": "某人"}}))
        self.assertFalse(self.check({"run": "ticket", "with": {"action": "comment", "key": "DEMO-1"}}))
        self.assertTrue(self.check({"run": "command", "with": {"name": "执行同步"}}))
        self.assertFalse(self.check({"run": "command", "with": {"name": "预演同步"}}))
        self.assertTrue(self.check({"run": "command", "with": {"name": "没登记的命令"}}))
        self.assertTrue(self.check({"run": "confirm", "with": {}}))
        self.assertFalse(self.check({"run": "jenkins_wait", "with": {"job": "日常包"}}))

    def test_project_can_only_add(self):
        step = {"run": "ticket", "with": {"action": "comment", "key": "DEMO-1"}}
        self.assertFalse(self.check(step, "合成操作"))
        conf.put("project", "ops.always_confirm", ["合成操作"], project=P)
        self.assertTrue(self.check(step, "合成操作"))
        self.assertTrue(self.check({"run": "jenkins_build", "with": {"job": "发布包"}}, "别的操作"))     # 内置的去不掉

    def test_writes(self):
        w = lambda run, **kw: runner.writes({"run": run, "with": kw}, P)     # noqa: E731
        self.assertEqual([w("jenkins_build"), w("jenkins_wait"), w("patrol"), w("confirm"), w("agent", mode="readonly"),
                          w("agent", mode="task"), w("agent")], [True, False, False, False, False, True, True])


class TestRun(Base):
    def test_preview_executes_nothing(self):
        rec = self.run_of(decl())
        self.assertEqual((rec["status"], rec["started"], self.f.calls), ("preview", False, []))
        rec, _ = runner.advance(rec["id"], self.f.deps())
        self.assertEqual((rec["status"], self.f.calls, self.events()), ("preview", [], []))

    def test_confirm_then_runs_to_the_end(self):
        rec = self.run_of(decl())
        rec, msg = runner.confirm(rec["id"], self.f.deps())
        self.assertEqual((msg, rec["status"]), ("", "done"))
        self.assertEqual(self.f.calls, [("jenkins_build", URL + "daily", '{"BRANCH": "main", "CLEAN": false}'),
                                        ("jenkins_wait", URL + "daily", 1)])            # 等的是上一步触发的那一次
        self.assertEqual(self.events(), [("open", ""), ("intervene", "confirm_start"), ("act", ""), ("close", "done")])
        e = [x for x in oplog.load() if x["ev"] == "open"][0]
        self.assertEqual((e["rung"], e["who"], e["op"], e["project"]), (2, "assistant", "op.合成打包", P))

    def test_waiting_step_is_picked_up_again(self):
        self.f.waits = 2
        rec = self.run_of(decl())
        rec, _ = runner.confirm(rec["id"], self.f.deps())
        self.assertEqual(self.status(rec["id"]), ("waiting", ["ok", "waiting"]))
        rec, _ = runner.advance(rec["id"], self.f.deps())
        self.assertEqual(rec["status"], "waiting")
        rec, _ = runner.advance(rec["id"], self.f.deps())
        self.assertEqual(self.status(rec["id"]), ("done", ["ok", "ok"]))
        self.assertEqual(self.f.names().count("jenkins_build"), 1)                       # 不会重复触发

    def test_wait_times_out(self):
        self.f.waits = 99
        rec = self.run_of(decl())
        runner.confirm(rec["id"], self.f.deps())
        r = runner.get(rec["id"])
        r["steps"][1]["started_ts"] -= 31 * 60
        runner._save(r)
        rec, _ = runner.advance(rec["id"], self.f.deps())
        self.assertEqual(rec["status"], "failed")
        self.assertIn("30 分钟", rec["steps"][1]["msg"])

    def test_failure_stops_then_retry(self):
        self.f.fail = {"jenkins_wait"}
        rec = self.run_of(decl())
        rec, _ = runner.confirm(rec["id"], self.f.deps())
        self.assertEqual(self.status(rec["id"]), ("failed", ["ok", "failed"]))
        self.f.fail = set()
        rec, msg = runner.retry(rec["id"], self.f.deps())
        self.assertEqual((msg, rec["status"]), ("", "done"))
        self.assertEqual(self.f.names(), ["jenkins_build", "jenkins_wait", "jenkins_wait"])
        self.assertIn(("intervene", "rework"), self.events())

    def test_failure_then_skip(self):
        d = decl(steps=[{"run": "ticket", "with": {"action": "comment", "key": "DEMO-1", "text": "x"}, "label": "评论"},
                        {"run": "agent", "with": {"mode": "readonly", "prompt": "看一下"}, "label": "看一下"}], params=[])
        self.f.fail = {"ticket"}
        rec = self.run_of(d, {})
        rec, _ = runner.confirm(rec["id"], self.f.deps())
        self.assertEqual(rec["status"], "failed")
        rec, msg = runner.skip(rec["id"], self.f.deps())
        self.assertEqual((msg, self.status(rec["id"])), ("", ("done", ["skipped", "ok"])))
        self.assertIn(("intervene", "edit"), self.events())

    def test_failure_then_cancel(self):
        self.f.fail = {"jenkins_build"}
        rec = self.run_of(decl())
        runner.confirm(rec["id"], self.f.deps())
        rec, msg = runner.cancel(rec["id"])
        self.assertEqual((msg, rec["status"]), ("", "cancelled"))
        self.assertEqual(self.events()[-2:], [("intervene", "abandon"), ("close", "cancelled")])
        for fn in (runner.confirm, runner.retry, runner.skip):
            self.assertTrue(fn(rec["id"], self.f.deps())[1])
        self.assertTrue(runner.cancel(rec["id"])[1])
        self.assertEqual(self.f.names(), ["jenkins_build"])

    def test_cancel_a_preview_leaves_no_trace_in_the_log(self):
        rec = self.run_of(decl())
        runner.cancel(rec["id"])
        self.assertEqual((runner.get(rec["id"])["status"], self.events()), ("cancelled", []))

    def test_wrong_moves_are_refused(self):
        rec = self.run_of(decl())
        self.assertTrue(runner.retry(rec["id"], self.f.deps())[1])
        self.assertTrue(runner.skip(rec["id"], self.f.deps())[1])
        self.assertEqual(runner.confirm("../x", self.f.deps()), (None, "没有这次运行"))
        runner._busy.add(rec["id"])
        try:
            self.assertEqual(runner.confirm(rec["id"], self.f.deps())[1], "这次运行正在执行")
        finally:
            runner._busy.discard(rec["id"])
        self.assertEqual(self.f.calls, [])

    def test_exception_in_an_executor_is_a_failed_step(self):
        def boom(url, params):
            raise OSError("连不上")
        rec = self.run_of(decl())
        rec, _ = runner.confirm(rec["id"], self.f.deps(jenkins_build=boom))
        self.assertEqual(rec["status"], "failed")
        self.assertIn("出错", rec["steps"][0]["msg"])

    def test_defaults_do_nothing(self):
        rec = self.run_of(decl())
        rec, _ = runner.confirm(rec["id"], None)
        self.assertEqual(rec["status"], "failed")
        self.assertIn("没有接上", rec["steps"][0]["msg"])


class TestAlwaysConfirm(Base):
    def test_auto_declaration_still_stops_for_release_build(self):
        rec = self.run_of(decl(level="auto"), {"job": "发布包"})
        self.assertTrue(rec["auto"])
        rec, _ = runner.advance(rec["id"], self.f.deps())
        self.assertEqual((rec["status"], self.f.calls), ("waiting_confirm", []))
        self.assertTrue(rec["steps"][0]["must_confirm"])
        rec, _ = runner.confirm(rec["id"], self.f.deps())
        self.assertEqual((rec["status"], self.f.names()), ("done", ["jenkins_build", "jenkins_wait"]))
        self.assertIn(("intervene", "approve"), self.events())

    def test_auto_declaration_runs_daily_build_without_asking(self):
        rec = self.run_of(decl(level="auto"))
        rec, _ = runner.advance(rec["id"], self.f.deps())
        self.assertEqual(rec["status"], "done")
        self.assertEqual([e["rung"] for e in oplog.load() if e["ev"] == "open"], [4])
        self.assertNotIn("intervene", [e[0] for e in self.events()])

    def test_job_reclassified_after_preview_is_caught_at_run_time(self):
        rec = self.run_of(decl(level="auto"))
        self.assertEqual(rec["steps"][0]["must_confirm"], "")
        jobs = dict(conf.get("jenkins.jobs", project=P))
        jobs["日常包"] = dict(jobs["日常包"], kind="release")
        conf.put("project", "jenkins.jobs", jobs, project=P)
        rec, _ = runner.advance(rec["id"], self.f.deps())
        self.assertEqual((rec["status"], self.f.calls), ("waiting_confirm", []))

    def test_always_confirm_level_stops_before_every_write(self):
        d = decl(level="always_confirm", params=[], steps=[
            {"run": "ticket", "with": {"action": "comment", "key": "DEMO-1"}, "label": "评论"},
            {"run": "agent", "with": {"mode": "readonly"}, "label": "看一下"},
            {"run": "ticket", "with": {"action": "transition", "key": "DEMO-1"}, "label": "流转"}])
        rec = self.run_of(d, {})
        rec, _ = runner.confirm(rec["id"], self.f.deps())                # 确认开始
        self.assertEqual((rec["status"], rec["cursor"], self.f.calls), ("waiting_confirm", 0, []))
        rec, _ = runner.confirm(rec["id"], self.f.deps())                # 确认第一步；只读的那步不问
        self.assertEqual((rec["status"], rec["cursor"], self.f.names()), ("waiting_confirm", 2, ["ticket", "agent"]))
        rec, _ = runner.confirm(rec["id"], self.f.deps())
        self.assertEqual(rec["status"], "done")

    def test_confirm_step_cannot_be_skipped(self):
        d = decl(params=[], steps=[{"run": "command", "with": {"name": "预演同步"}, "label": "预演"},
                                   {"run": "confirm", "with": {"text": "看一下预演结果"}, "label": "确认"},
                                   {"run": "ticket", "with": {"action": "comment", "key": "DEMO-1"}, "label": "评论"}])
        rec = self.run_of(d, {})
        rec, _ = runner.confirm(rec["id"], self.f.deps())
        self.assertEqual((rec["status"], rec["cursor"], rec["steps"][1]["must_confirm"]), ("waiting_confirm", 1, "看一下预演结果"))
        rec, msg = runner.skip(rec["id"], self.f.deps())
        self.assertTrue(msg)
        self.assertEqual((rec["status"], self.f.names()), ("waiting_confirm", ["command"]))
        rec, _ = runner.confirm(rec["id"], self.f.deps())
        self.assertEqual((rec["status"], self.f.names()), ("done", ["command", "ticket"]))

    def test_skipping_a_gated_action_does_not_run_it(self):
        rec = self.run_of(decl(level="auto"), {"job": "发布包"})
        runner.advance(rec["id"], self.f.deps())
        rec, _ = runner.skip(rec["id"], self.f.deps())
        self.assertEqual(rec["steps"][0]["status"], "skipped")
        self.assertNotIn("jenkins_build", self.f.names())


class TestExecutors(Base):
    def one(self, run, **w):
        d = decl(params=[], steps=[{"run": run, "with": w, "label": run}], level="auto")
        rec = self.run_of(d, {})
        rec, _ = runner.advance(rec["id"], self.f.deps())
        if rec["status"] == "waiting_confirm":
            rec, _ = runner.confirm(rec["id"], self.f.deps())
        return rec

    def test_unregistered_build_is_never_triggered(self):
        rec = self.one("jenkins_build", job="档案里没有的")
        self.assertEqual((rec["status"], self.f.calls), ("failed", []))

    def test_build_params_only_override_registered_ones(self):
        rec = self.one("jenkins_build", job="日常包", params={"BRANCH": "dev"})
        self.assertEqual(self.f.calls, [("jenkins_build", URL + "daily", '{"BRANCH": "dev", "CLEAN": false}')])
        self.f.calls.clear()
        rec = self.one("jenkins_build", job="日常包", params={"DEPLOY_TO_PROD": True})
        self.assertEqual((rec["status"], self.f.calls), ("failed", []))
        self.assertIn("没有登记", rec["steps"][0]["msg"])

    def test_only_registered_commands_run(self):
        self.assertEqual(self.one("command", name="预演同步", args=["--verbose"])["status"], "done")
        self.assertEqual(self.f.calls, [("command", "预演同步", ("--verbose",))])
        self.f.calls.clear()
        for w in ({"name": "rm -rf /"}, {"name": "预演同步", "args": [{"x": 1}]}):
            rec = self.one("command", **w)
            self.assertEqual((rec["status"], self.f.calls), ("failed", []), w)

    def test_ticket_action_must_be_known(self):
        self.assertEqual(self.one("ticket", action="delete", key="DEMO-1")["status"], "failed")
        self.assertEqual(self.f.calls, [])

    def test_patrol_and_confirm_steps(self):
        rec = self.one("patrol")
        self.assertEqual((rec["status"], rec["steps"][0]["msg"]), ("done", "开始巡检"))
        self.assertEqual(runner.get(rec["id"])["steps"][0]["out"], {"patrol": "20260101-000000-abcd"})

    def test_view_hides_inputs_and_outputs(self):
        rec = self.one("message", to="某人", text="一段不该出现在列表里的正文")
        self.assertNotIn("不该出现", json.dumps(runner.view(rec), ensure_ascii=False))


class TestPlan(Base):
    def test_two_operations_in_one_run(self):
        a = self.put(decl())
        b = self.put(decl(name="合成评论", aliases=[], params=[], level="auto",
                          steps=[{"run": "ticket", "with": {"action": "comment", "key": "DEMO-1"}, "label": "评论"}]))
        rec = runner.create(P, [(a, {"job": "日常包"}), (b, {})], "先打包再评论")
        self.assertEqual((rec["op"], rec["ops"], rec["auto"], len(rec["steps"])), ("", ["合成打包", "合成评论"], False, 3))
        self.f.fail = {"ticket"}
        rec, _ = runner.confirm(rec["id"], self.f.deps())
        self.assertEqual(self.status(rec["id"]), ("failed", ["ok", "ok", "failed"]))           # 第二个操作失败：停住
        self.f.fail = set()
        rec, _ = runner.retry(rec["id"], self.f.deps())
        self.assertEqual(rec["status"], "done")
        self.assertEqual([e["op"] for e in oplog.load() if e["ev"] == "open"], ["op.plan"])


class TestTick(Base):
    def test_tick_only_when_enabled_and_only_waiting_runs(self):
        self.f.waits = 1
        rec = self.run_of(decl())
        runner.confirm(rec["id"], self.f.deps())
        runner.DEPS.update(self.f.deps())
        try:
            conf.put("personal", "command.enabled", False)
            self.assertEqual(runner.tick(), 0)
            conf.put("personal", "command.enabled", True)
            self.assertEqual(runner.tick(), 1)
            self.assertEqual(runner.get(rec["id"])["status"], "done")
            self.assertEqual(runner.tick(), 0)
        finally:
            runner.DEPS.clear()


class TestCommand(Base):
    def setUp(self):
        super().setUp()
        self.put(decl())
        extend.bind(my_projects=lambda: [P])

    def test_off_by_default(self):
        conf.reset("personal", "command.enabled")
        self.assertFalse(conf.get("command.enabled"))
        self.assertEqual(command.handle("合成打个包", P, self.f.deps())["msg"], command.OFF_MSG)
        for method, path in (("POST", "/api/x/command/handle"), ("GET", "/api/x/command/runs"), ("GET", "/api/x/command/run"),
                             ("POST", "/api/x/command/confirm"), ("POST", "/api/x/command/retry"),
                             ("POST", "/api/x/command/skip"), ("POST", "/api/x/command/cancel")):
            code, r = extend.call(method, path, {"id": "x"}, {"text": "合成打个包", "project": P, "id": "x"})
            self.assertEqual((code, r["ok"], r["msg"]), (200, False, command.OFF_MSG), path)
        self.assertEqual(runner.list_all(), [])

    def test_one_sentence_to_a_finished_build(self):
        r = command.handle("帮我合成打个包，用 日常包", P, self.f.deps(), {"job": "日常包"})
        self.assertEqual((r["ok"], r["kind"], r["op"], r["run"]["status"]), (True, "op", "合成打包", "preview"))
        self.assertEqual(self.f.calls, [])                                         # 预览阶段什么都没做
        rec, _ = runner.confirm(r["run"]["id"], self.f.deps())
        self.assertEqual((rec["status"], self.f.names()), ("done", ["jenkins_build", "jenkins_wait"]))

    def test_asks_for_what_is_missing(self):
        r = command.handle("合成打个包", P, self.f.deps())
        self.assertEqual((r["kind"], r["run"], [m["name"] for m in r["missing"]]), ("ask", None, ["job"]))
        self.assertEqual(sorted(r["missing"][0]["choices"]), sorted(["日常包", "发布包", "提审包", "没写性质"]))
        self.assertEqual(runner.list_all(), [])

    def test_missing_registration_points_to_the_archive(self):
        r = command.handle("合成打个包", "没登记构建的项目", self.f.deps())
        self.assertEqual(r["kind"], "ask")
        self.assertIn("档案", r["msg"])

    def test_no_match_is_adhoc_and_nothing_is_created(self):
        r = command.handle("帮我想想晚饭吃什么", P, self.f.deps())
        self.assertEqual((r["ok"], r["kind"], r["run"]), (True, "adhoc", None))
        self.assertEqual((runner.list_all(), self.f.calls), ([], []))
        self.assertFalse(command.handle("   ", P, self.f.deps())["ok"])

    def test_auto_operation_runs_right_away(self):
        self.put(decl(name="合成自动", aliases=["自动来一个"], level="auto"))
        r = command.handle("自动来一个", P, self.f.deps(), {"job": "日常包"})
        self.assertEqual((r["run"]["status"], self.f.names()), ("done", ["jenkins_build", "jenkins_wait"]))
        r = command.handle("自动来一个", P, self.f.deps(), {"job": "发布包"})
        self.assertEqual(r["run"]["status"], "waiting_confirm")                    # 发布类的仍然停下来

    def test_model_is_only_asked_when_switched_on(self):
        asked = []

        def choose(text, project, catalog):
            asked.append([c["name"] for c in catalog])
            return {"op": "合成打包", "params": {"job": "日常包"}}
        self.assertEqual(command.handle("出一个今天的版本", P, self.f.deps(choose=choose))["kind"], "adhoc")
        self.assertEqual(asked, [])
        conf.put("personal", "command.model_match", True)
        r = command.handle("出一个今天的版本", P, self.f.deps(choose=choose))
        self.assertEqual((r["kind"], r["op"], r["run"]["status"]), ("op", "合成打包", "preview"))
        self.assertIn("合成打包", asked[0])

    def test_model_cannot_invent_operations_or_values(self):
        conf.put("personal", "command.model_match", True)
        outs = [{"op": "删库跑路", "params": {}}, {"op": "合成打包", "params": {"job": "没登记的任务"}}, "不是字典", None,
                {"steps": [{"op": "合成打包", "params": {"job": "日常包"}}, {"op": "不存在的操作"}]},
                {"steps": "乱填"}, {"op": ["合成打包"]}]
        for out in outs:
            r = command.handle("出一个今天的版本", P, self.f.deps(choose=lambda *a, o=out: o))
            self.assertIn(r["kind"], ("adhoc", "ask"), out)
            self.assertIsNone(r["run"], out)
        self.assertEqual((runner.list_all(), self.f.calls), ([], []))

        def boom(*a):
            raise RuntimeError("模型挂了")
        self.assertEqual(command.handle("出一个今天的版本", P, self.f.deps(choose=boom))["kind"], "adhoc")

    def test_model_plan_of_two_steps(self):
        conf.put("personal", "command.model_match", True)
        self.put(decl(name="合成评论", aliases=[], params=[], steps=[{"run": "ticket", "with": {"action": "comment", "key": "DEMO-1"}, "label": "评论"}]))
        plan = {"steps": [{"op": "合成打包", "params": {"job": "日常包"}}, {"op": "合成评论", "params": {}}]}
        r = command.handle("先出个版本再去单子上说一声", P, self.f.deps(choose=lambda *a: plan))
        self.assertEqual((r["kind"], r["run"]["ops"], len(r["run"]["steps"])), ("plan", ["合成打包", "合成评论"], 3))

    def test_api_round_trip(self):
        code, r = extend.call("POST", "/api/x/command/handle", {}, {"text": "合成打个包", "project": P, "params": {"job": "日常包"}})
        self.assertEqual((code, r["ok"], r["kind"]), (200, True, "op"))
        rid = r["run"]["id"]
        code, lst = extend.call("GET", "/api/x/command/runs", {"project": P})
        self.assertEqual((lst["projects"], [x["id"] for x in lst["runs"]]), ([P], [rid]))
        self.assertIn("合成打包", [o["name"] for o in lst["ops"]])
        self.assertEqual(extend.call("GET", "/api/x/command/run", {"id": rid})[1]["run"]["status"], "preview")
        code, r = extend.call("POST", "/api/x/command/confirm", {}, {"id": rid})
        self.assertEqual((r["ok"], r["run"]["status"]), (True, "failed"))          # 接口用默认实现：没有接上
        self.assertIn("没有接上", r["run"]["steps"][0]["msg"])
        code, r = extend.call("POST", "/api/x/command/cancel", {}, {"id": rid})
        self.assertEqual((r["ok"], r["run"]["status"]), (True, "cancelled"))
        self.assertEqual(extend.call("POST", "/api/x/command/retry", {}, {"id": "../x"})[1]["ok"], False)


if __name__ == "__main__":
    import unittest
    unittest.main()


class TestStepWithAndSource(Base):
    """建记录时给某种步骤附带参数（页面的表单用）、指明来源；触发构建的执行器检查参数的值。"""

    def setUp(self):
        super().setUp()
        jobs = conf.get("jenkins.jobs", project=P)
        jobs["带定义的"] = {"url": URL + "typed", "kind": "daily", "params": {"BRANCH": "main", "CLEAN": False, "ENV": "dev", "FILE": ""},
                         "param_defs": {"BRANCH": {"type": "text"}, "CLEAN": {"type": "bool"},
                                        "ENV": {"type": "choice", "choices": ["dev", "prod"]}, "FILE": {"type": "other"}}}
        conf.put("project", "jenkins.jobs", jobs, project=P)

    def go(self, job, params, src="text"):
        rec = runner.create(P, [(self.put(decl()), {"job": job})], "合成的一句话", step_with={"jenkins_build": {"params": params}}, src=src)
        self.assertEqual((rec["status"], self.f.calls), ("preview", []))          # 建记录不执行
        rec, _ = runner.confirm(rec["id"], self.f.deps())
        return rec

    def sent(self):
        call = next(c for c in self.f.calls if c[0] == "jenkins_build")
        return call[1], json.loads(call[2])

    def test_extra_params_reach_the_trigger(self):
        rec = self.go("日常包", {"BRANCH": "feature/x"})
        self.assertEqual(rec["status"], "done")
        self.assertEqual(self.sent(), (URL + "daily", {"BRANCH": "feature/x", "CLEAN": False}))

    def test_braces_in_values_are_data_not_placeholders(self):
        self.go("日常包", {"BRANCH": "{job}-{nope}"})
        self.assertEqual(self.sent()[1]["BRANCH"], "{job}-{nope}")

    def test_only_the_named_executor_gets_them(self):
        rec = runner.create(P, [(self.put(decl()), {"job": "日常包"})], "", step_with={"jenkins_build": {"params": {"BRANCH": "x"}}})
        self.assertEqual([("params" in s["with"]) for s in runner.get(rec["id"])["steps"]], [True, False])
        plain = runner.create(P, [(self.put(decl()), {"job": "日常包"})], "")
        self.assertFalse(any("params" in s["with"] for s in plain["steps"]))

    def test_unregistered_param_name_is_still_refused(self):
        rec = self.go("日常包", {"SECRET": "x"})
        self.assertEqual((rec["status"], self.f.calls), ("failed", []))
        self.assertIn("没有登记", rec["steps"][0]["msg"])

    def test_values_are_checked_against_definitions(self):
        good = ({"BRANCH": "feature/x"}, {"CLEAN": True}, {"ENV": "prod"}, {})
        bad = (({"BRANCH": 5}, "文字"), ({"BRANCH": "长" * 501}, "文字"), ({"CLEAN": "true"}, "是或否"), ({"ENV": "staging"}, "只能是"),
               ({"FILE": "x"}, "不能"))
        for params in good:
            del self.f.calls[:]
            self.assertEqual(self.go("带定义的", params)["status"], "done", params)
            self.assertEqual(self.sent()[1], dict({"BRANCH": "main", "CLEAN": False, "ENV": "dev", "FILE": ""}, **params))
        for params, word in bad:
            del self.f.calls[:]
            rec = self.go("带定义的", params)
            self.assertEqual((rec["status"], self.f.calls), ("failed", []), params)
            self.assertIn(word, rec["steps"][0]["msg"])

    def test_old_entries_without_definitions_are_not_checked(self):
        self.assertEqual(self.go("日常包", {"BRANCH": 5, "CLEAN": "随便"})["status"], "done")

    def test_release_kind_still_waits_for_a_second_confirm(self):
        rec = self.go("发布包", {})
        self.assertEqual((rec["status"], self.f.calls), ("waiting_confirm", []))

    def test_source_is_recorded(self):
        for src, want in (("button", "button"), ("text", "text"), ("nonsense", "text")):
            del self.f.calls[:]
            rec = self.go("日常包", {}, src=src)
            ev = [e for e in oplog.load() if e["ev"] == "open" and e["item"].endswith(rec["id"])][0]
            self.assertEqual((rec["src"], ev["src"]), (want, want))
