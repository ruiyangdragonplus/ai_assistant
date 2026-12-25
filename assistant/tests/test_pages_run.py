"""生成的页面上的触发：两种新块、能不能触发、表单、开始一次运行、页面上直接登记。
构建系统和触发构建都是假的函数。"""
import json
import os

from _xenv import DataDirCase
import chattools
import chat          # noqa: F401  import 时登记工具
import command       # noqa: F401  import 时登记「指令」的开关
import conf
import connect
import extend
import opcatalog
import oplog
import pages
import runner
from test_connect import BASE, FakeCI, job

P, Q = "DemoProj", "OtherProj"
URL = BASE + "/job/apps/job/"
PARAMS = [{"name": "BRANCH", "type": "StringParameterDefinition", "defaultParameterValue": {"value": "main"}},
          {"name": "CLEAN", "type": "BooleanParameterDefinition", "defaultParameterValue": {"value": False}},
          {"name": "ENV", "type": "ChoiceParameterDefinition", "choices": ["dev", "prod"], "defaultParameterValue": {"value": "dev"}},
          {"name": "FILE", "type": "FileParameterDefinition"}]
DEFS = {"BRANCH": {"type": "text", "choices": []}, "CLEAN": {"type": "bool", "choices": []},
        "ENV": {"type": "choice", "choices": ["dev", "prod"]}, "FILE": {"type": "other", "choices": []}}
DEFAULTS = {"BRANCH": "main", "CLEAN": False, "ENV": "dev", "FILE": ""}


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self._fns, self._deps, self._rdeps = dict(extend.CTX._fns), dict(connect.DEPS), dict(runner.DEPS)
        connect._state_cache.clear()
        extend.unbind()
        extend.bind(my_projects=lambda: [P, Q],
                    all_projects=lambda: [{"name": P, "aliases": ["demo"]}, {"name": Q, "aliases": ["other"]}])
        self.ci = FakeCI({"apps": [job("demo-daily", params=PARAMS), job("demo-nightly"), job("other-release"), job("shared-tool")]})
        connect.DEPS.update(self.ci.deps())
        self.built = []
        runner.DEPS.clear()
        runner.DEPS.update({"jenkins_build": lambda url, params: (self.built.append((url, dict(params))), (True, "已触发", {"number": 9}))[1],
                            "jenkins_wait": lambda url, prev: (True, "构建成功")})
        for key in ("connect.enabled", "pages.enabled", "command.enabled", "chat.enabled", "chat.write_tools"):
            conf.put("personal", key, True)
        conf.put("project", "jenkins.jobs", {"每日包": {"url": URL + "demo-daily", "kind": "daily", "params": dict(DEFAULTS),
                                                      "param_defs": DEFS}}, project=P)
        conf.put("project", "jenkins.jobs", {"other-release": {"url": URL + "other-release", "kind": "release", "params": {}}}, project=Q)
        self.page = self.make(actions=True)
        self.ids = {o["name"]: o["id"] for o in self.page["objects"]}

    def tearDown(self):
        runner.DEPS.clear()
        runner.DEPS.update(self._rdeps)
        connect.DEPS.clear()
        connect.DEPS.update(self._deps)
        connect._state_cache.clear()
        extend.CTX._fns.clear()
        extend.CTX._fns.update(self._fns)
        super().tearDown()

    def make(self, **kw):
        s = connect.scan("jenkins", {"folders": ["apps"]})["scan"]
        decl, err = pages.make(s, kw.pop("title", "合成页面"), **kw)
        self.assertEqual(err, "")
        self.assertTrue(pages.save(decl)[0])
        return pages.get(decl["id"])

    def info(self, name, page=None):
        page = pages.get((page or self.page)["id"])
        return pages.actions(page)[self.ids[name]]

    def start(self, name, params=None, page=None):
        return pages.start_run((page or self.page)["id"], self.ids[name], params)

    def op(self, name, steps, params=None):
        folder = os.path.join(self.data, opcatalog.DIR_NAME)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name + ".json"), "w", encoding="utf-8") as f:
            json.dump({"name": name, "aliases": [], "summary": "", "level": "confirm", "projects": ["*"],
                       "params": params if params is not None else [{"name": "job", "label": "构建任务", "from": "project:jenkins.jobs"}],
                       "steps": steps}, f, ensure_ascii=False)

    def confirm(self, run):
        return extend.call("POST", "/api/x/command/confirm", {}, {"id": run["id"]})[1]


class TestBlocks(Base):
    def test_pages_have_no_buttons_unless_asked(self):
        plain = self.make(title="只能看")
        self.assertFalse(pages.has_block(plain, "actions") or pages.has_block(plain, "form"))
        self.assertTrue(pages.has_block(self.page, "actions") and pages.has_block(self.page, "form"))
        run, why = self.start("demo-daily", page=plain)
        self.assertIsNone(run)
        self.assertIn("没有打开", why)

    def test_form_alone_or_duplicates_are_invalid(self):
        d = pages.get(self.page["id"])
        d["blocks"] = [b for b in d["blocks"] if b["type"] != "actions"]
        self.assertIn("不能单独出现", pages.problem(d))
        d = pages.get(self.page["id"])
        d["blocks"].append({"type": "actions"})
        self.assertIn("只能有一个", pages.problem(d))

    def test_switch_on_and_off_keeps_the_other_blocks(self):
        before = [b for b in self.page["blocks"] if b["type"] not in pages.ONCE]
        off, _ = pages.set_actions(self.page["id"], False)
        self.assertEqual(off["blocks"], before)
        on, _ = pages.set_actions(self.page["id"], True)
        on, _ = pages.set_actions(self.page["id"], True)                       # 开两次不会加出两份
        self.assertEqual([b["type"] for b in on["blocks"]], [b["type"] for b in before] + ["actions", "form"])
        self.assertEqual(pages.problem(pages.get(self.page["id"])), "")

    def test_page_save_tool_defaults_to_no_buttons(self):
        sid = chattools.call("scan", {"kind": "jenkins", "folders": "apps"}, {"max_items": 100})["items"][0]["id"]
        plain = chattools.propose("page_save", {"scan": sid, "title": "只能看"})["card"]
        self.assertTrue(any("只能看，不能触发构建" in x for x in plain["lines"]))
        withb = chattools.propose("page_save", {"scan": sid, "title": "能触发", "actions": "on"})["card"]
        self.assertTrue(any("先出预览，确认以后才执行" in x for x in withb["lines"]))
        r = chattools.execute("page_save", withb["args"], withb["sig"])
        self.assertTrue(r["ok"], r)
        self.assertTrue(pages.has_block(pages.get(pages.list_all()[-1]["id"]), "actions"))


class TestCanRun(Base):
    def test_registered_object_in_its_project_can_run(self):
        i = self.info("demo-daily")
        self.assertEqual((i["can"], i["why"], i["job"], i["kind"], i["confirm"], i["register"]), (True, "", "每日包", "日常", False, False))
        r = self.info("other-release")
        self.assertEqual((r["can"], r["kind"], r["confirm"]), (True, "发布", True))

    def test_form_comes_from_the_definitions_and_skips_what_cannot_be_changed(self):
        self.assertEqual(self.info("demo-daily")["form"], [
            {"name": "BRANCH", "type": "text", "default": "main", "choices": [], "defined": True},
            {"name": "CLEAN", "type": "bool", "default": False, "choices": [], "defined": True},
            {"name": "ENV", "type": "choice", "default": "dev", "choices": ["dev", "prod"], "defined": True}])

    def test_form_is_guessed_for_old_entries_without_definitions(self):
        conf.put("project", "jenkins.jobs", {"每日包": {"url": URL + "demo-daily", "kind": "daily", "params": {"BRANCH": "main", "CLEAN": True}}}, project=P)
        self.assertEqual([(f["name"], f["type"], f["defined"]) for f in self.info("demo-daily")["form"]],
                         [("BRANCH", "text", False), ("CLEAN", "bool", False)])

    def test_no_form_block_means_no_form(self):
        d = pages.get(self.page["id"])
        d["blocks"] = [b for b in d["blocks"] if b["type"] != "form"]
        pages.save(d)
        self.assertEqual(self.info("demo-daily")["form"], [])

    def test_global_object_cannot_run(self):
        i = self.info("shared-tool")
        self.assertEqual((i["can"], i["register"]), (False, False))
        self.assertIn("全局", i["why"])

    def test_unregistered_object_offers_registration(self):
        i = self.info("demo-nightly")
        self.assertEqual((i["can"], i["register"]), (False, True))
        self.assertIn("还没有登记", i["why"])

    def test_registered_under_another_project_does_not_count(self):
        pages.set_object(self.page["id"], self.ids["other-release"], project=P)
        i = self.info("other-release")
        self.assertEqual((i["can"], i["register"]), (False, True))

    def test_kind_not_filled_is_treated_as_strict(self):
        conf.put("project", "jenkins.jobs", {"每日包": {"url": URL + "demo-daily", "params": {}}}, project=P)
        i = self.info("demo-daily")
        self.assertEqual((i["confirm"], i["kind"]), (True, "没有填，按发布类对待"))

    def test_command_switch_off(self):
        conf.put("personal", "command.enabled", False)
        i = self.info("demo-daily")
        self.assertEqual((i["can"], i["why"]), (False, "指令没有开启"))
        self.assertEqual(self.start("demo-daily"), (None, command.OFF_MSG))

    def test_gone_object(self):
        self.ci.tree["apps"] = [job("demo-nightly")]
        pages.rescan(self.page["id"])
        self.assertIn("已经没有", self.info("demo-daily")["why"])

    def test_no_suitable_operation(self):
        self.op("触发构建", [{"run": "patrol", "with": {}, "label": "盖掉样例"}], params=[])
        i = self.info("demo-daily")
        self.assertEqual((i["can"], i["why"]), (False, "操作目录里没有触发构建的操作"))

    def test_operation_is_found_by_shape_and_first_by_name_wins(self):
        steps = [{"run": "jenkins_build", "with": {"job": "{which}"}, "label": "触发「{which}」"}]
        self.op("A 合成触发", steps, params=[{"name": "which", "label": "构建任务", "from": "project:jenkins.jobs"}])
        self.op("B 第一步不是触发", [{"run": "confirm", "with": {}, "label": "先确认"}] + steps,
                params=[{"name": "which", "label": "构建任务", "from": "project:jenkins.jobs"}])
        run, why = self.start("demo-daily")
        self.assertEqual((why, run["op"]), ("", "A 合成触发"))                # 名字排在样例前面；参数叫什么都行


class TestStartRun(Base):
    def events(self, run):
        return [(e["ev"], e.get("src")) for e in oplog.load() if e.get("item", "").endswith(run["id"])]

    def test_start_only_previews_and_confirm_triggers_once(self):
        run, why = self.start("demo-daily", {"BRANCH": "feature/x", "CLEAN": True, "ENV": "dev"})
        self.assertEqual((why, run["status"], run["project"], self.built), ("", "preview", P, []))
        self.assertEqual(runner.get(run["id"])["src"], "button")
        r = self.confirm(run)
        self.assertEqual((r["ok"], r["run"]["status"]), (True, "done"))
        self.assertEqual(self.built, [(URL + "demo-daily", {"BRANCH": "feature/x", "CLEAN": True, "ENV": "dev", "FILE": ""})])
        self.assertEqual(self.events(run)[0], ("open", "button"))

    def test_default_values_are_not_sent_as_changes(self):
        run, _ = self.start("demo-daily", dict(DEFAULTS, FILE=""))
        self.assertIsNone(run)                                               # FILE 改不了：不在表单里
        run, why = self.start("demo-daily", {"BRANCH": "main", "CLEAN": False})
        self.assertEqual(why, "")
        self.assertNotIn("params", runner.get(run["id"])["steps"][0]["with"])

    def test_bad_values_make_no_run(self):
        for params, word in (({"ENV": "staging"}, "只能是"), ({"CLEAN": "yes"}, "是或否"), ({"BRANCH": 7}, "文字"),
                             ({"SECRET": "x"}, "不能在这里改"), ({"FILE": "x"}, "不能在这里改")):
            run, why = self.start("demo-daily", params)
            self.assertIsNone(run, params)
            self.assertIn(word, why)
        self.assertEqual((runner.list_all(), self.built), ([], []))

    def test_braces_stay_as_they_are(self):
        run, _ = self.start("demo-daily", {"BRANCH": "{job}-{x}"})
        self.confirm(run)
        self.assertEqual(self.built[0][1]["BRANCH"], "{job}-{x}")

    def test_params_are_ignored_without_the_form_block(self):
        d = pages.get(self.page["id"])
        d["blocks"] = [b for b in d["blocks"] if b["type"] != "form"]
        pages.save(d)
        run, why = self.start("demo-daily", {"BRANCH": "feature/x"})
        self.assertEqual(why, "")
        self.confirm(run)
        self.assertEqual(self.built[0][1]["BRANCH"], "main")

    def test_one_open_run_per_object(self):
        run, _ = self.start("demo-daily")
        again, why = self.start("demo-daily")
        self.assertIsNone(again)
        self.assertIn("还没有结束", why)
        self.assertEqual(self.info("demo-daily")["run"]["id"], run["id"])     # 页面打开时能看到那一次
        extend.call("POST", "/api/x/command/cancel", {}, {"id": run["id"]})
        self.assertEqual(self.start("demo-daily")[1], "")

    def test_release_kind_stops_for_a_second_confirm(self):
        run, _ = self.start("other-release")
        r = self.confirm(run)
        self.assertEqual((r["run"]["status"], self.built), ("waiting_confirm", []))
        self.assertIn("每次都要确认", r["run"]["steps"][0]["must_confirm"])
        r = self.confirm(run)
        self.assertEqual((r["run"]["status"], len(self.built)), ("done", 1))

    def test_operation_upgraded_to_auto_still_previews_from_the_page(self):
        conf.put("project", "ops.auto", ["触发构建"], project=P)
        run, _ = self.start("demo-daily")
        self.assertEqual((run["status"], self.built), ("preview", []))

    def test_unwired_runner_says_so(self):
        runner.DEPS.clear()
        run, _ = self.start("demo-daily")
        r = self.confirm(run)
        self.assertEqual(r["run"]["status"], "failed")
        self.assertIn("没有接上", r["run"]["steps"][0]["msg"])

    def test_unknown_page_or_object(self):
        self.assertIn("没有这个页面", pages.start_run("p20260101-000000-abcd", "x")[1])
        self.assertIn("没有这个对象", pages.start_run(self.page["id"], "nope")[1])
        self.assertIn("全局", self.start("shared-tool")[1])
        self.assertIn("还没有登记", self.start("demo-nightly")[1])


class TestRegister(Base):
    def test_register_then_it_can_run(self):
        self.assertEqual(pages.register_object(self.page["id"], self.ids["demo-nightly"], "daily"), (True, "已登记"))
        jobs = conf.get("jenkins.jobs", project=P)
        self.assertEqual(jobs["demo-nightly"], {"url": URL + "demo-nightly", "params": {}, "kind": "daily"})
        self.assertIn("每日包", jobs)                                         # 原有的还在
        self.assertTrue(self.info("demo-nightly")["can"])
        ev = [e for e in oplog.load() if e["ev"] == "config"][-1]
        self.assertEqual((ev["src"], ev["project"]), ("button", P))

    def test_definitions_are_stored_on_registration(self):
        conf.put("project", "jenkins.jobs", {}, project=P)
        pages.register_object(self.page["id"], self.ids["demo-daily"])
        e = conf.get("jenkins.jobs", project=P)["demo-daily"]
        self.assertEqual((e["params"], e["param_defs"], "kind" in e), (DEFAULTS, DEFS, False))
        self.assertTrue(self.info("demo-daily")["confirm"])                  # 没填性质：每次确认

    def test_refusals(self):
        pid = self.page["id"]
        self.assertIn("已经登记过，叫法是「每日包」", pages.register_object(pid, self.ids["demo-daily"])[1])
        conf.put("project", "jenkins.jobs", {"demo-nightly": {"url": URL + "elsewhere"}}, project=P)
        self.assertIn("已经有叫「demo-nightly」的一项", pages.register_object(pid, self.ids["demo-nightly"])[1])
        self.assertIn("全局", pages.register_object(pid, self.ids["shared-tool"])[1])
        self.assertIn("性质只能是", pages.register_object(pid, self.ids["demo-daily"], "weekly")[1])
        self.assertIn("没有这个对象", pages.register_object(pid, "nope")[1])
        self.assertEqual(conf.get("jenkins.jobs", project=P), {"demo-nightly": {"url": URL + "elsewhere"}})


class TestApi(Base):
    def call(self, method, path, query=None, body=None):
        return extend.call(method, "/api/x/pages/" + path, query, body)[1]

    def test_actions_allow_run_register(self):
        pid = self.page["id"]
        a = self.call("GET", "actions", {"id": pid})
        self.assertEqual((a["ok"], a["command"], a["allowed"], a["form"], a["kinds"]["daily"]), (True, True, True, True, "日常"))
        self.assertTrue(a["objects"][self.ids["demo-daily"]]["can"])
        r = self.call("POST", "run", body={"id": pid, "object": self.ids["demo-daily"], "params": {"ENV": "prod"}})
        self.assertEqual((r["ok"], r["run"]["status"], self.built), (True, "preview", []))
        bad = self.call("POST", "run", body={"id": pid, "object": self.ids["demo-daily"]})
        self.assertEqual((bad["ok"], bad["run"]), (False, None))
        g = self.call("POST", "register", body={"id": pid, "object": self.ids["demo-nightly"], "kind": ""})
        self.assertEqual((g["ok"], g["msg"]), (True, "已登记"))
        off = self.call("POST", "allow", body={"id": pid, "on": False})
        self.assertEqual([b["type"] for b in off["page"]["blocks"]], ["summary", "objects"])
        a = self.call("GET", "actions", {"id": pid})
        self.assertEqual((a["allowed"], a["objects"]), (False, {}))

    def test_switches(self):
        pid = self.page["id"]
        conf.put("personal", "command.enabled", False)
        a = self.call("GET", "actions", {"id": pid})
        self.assertEqual((a["command"], a["objects"][self.ids["demo-daily"]]["why"]), (False, "指令没有开启"))
        self.assertEqual(self.call("POST", "run", body={"id": pid, "object": self.ids["demo-daily"]})["msg"], command.OFF_MSG)
        conf.put("personal", "pages.enabled", False)
        for method, path in (("GET", "actions"), ("POST", "allow"), ("POST", "run"), ("POST", "register")):
            self.assertEqual(self.call(method, path, {"id": pid}, {"id": pid, "object": self.ids["demo-nightly"]}),
                             {"ok": False, "enabled": False, "msg": pages.OFF_MSG}, path)
        conf.put("personal", "pages.enabled", True)
        self.assertNotIn("demo-nightly", conf.get("jenkins.jobs", project=P))
        self.assertEqual((runner.list_all(), self.built), ([], []))
