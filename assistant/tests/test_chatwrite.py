"""对话里会改东西的工具：后台的入口全部是假的函数，记下被调了几次、每次的参数。数据是合成的。"""
import json
import os

from _xenv import DataDirCase
import chat          # noqa: F401  import 时登记工具
import chattools
import command       # noqa: F401  import 时登记「指令」的开关
import conf
import extend
import opcatalog
import oplog
import runner

P, Q = "DemoProj", "OtherProj"


def task(tid, status, project=P, **more):
    return dict({"id": tid, "title": "任务" + tid, "project": project, "status": status, "created": "2026-01-05 09:00:00"}, **more)


def req(mid, project=P, root=None, show=True, handled=False, title="", when="2026-01-05 09:00:00"):
    return {"message_id": mid, "req_root": root, "project": project, "show": show, "handled": handled, "when": when,
            "chat": "合成群", "content": "原文" + mid, "ai": {"title": title} if title else {}}


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self._fns = dict(extend.CTX._fns)
        extend.unbind()
        self.calls = []                    # 每个入口被调的记录：(入口名, 参数…)
        self.answers = {}                  # 入口名或 (入口名, 动作) -> 返回值
        self.tasks, self.reqs, self.jira, self.groups = [], [], [], []
        self.reopens, self.out, self.inn = [], [], []
        self.mine = {"req": [], "build": []}
        self.names = {"merge": "合并到主分支", "push": "推送", "jira": "改工单状态", "reply": "回群"}

        self.vias = []                     # 调任务引擎的入口时带的「从哪来」

        def api(name):
            def fn(action, body):
                body = json.loads(json.dumps(body))
                if name == "auto":
                    self.vias.append(body.pop("via", None))
                self.calls.append((name, action, body))
                return self.answers.get((name, action), (True, {"ok": True, "msg": action + " 好了"}))
            return fn

        extend.bind(my_projects=lambda: [P, Q],
                    auto_payload=lambda: {"tasks": self.tasks, "action_names": self.names},
                    snapshot=lambda: {"requirements": self.reqs, "jira": {"mine": self.jira}, "build_groups": self.groups},
                    mine=lambda: self.mine, reopen_payload=lambda: {"items": self.reopens},
                    promises_payload=lambda direction="out": {"open": self.out if direction == "out" else self.inn},
                    auto_api=api("auto"), promise_api=api("promise"), reply_api=api("reply"),
                    mark_handled=lambda ids: self.calls.append(("handled", list(ids))))

    def tearDown(self):
        extend.CTX._fns.clear()
        extend.CTX._fns.update(self._fns)
        super().tearDown()

    def card(self, tool, env=None, **args):
        r = chattools.propose(tool, args, env or {})
        self.assertTrue(r["ok"], r["msg"])
        return r["card"]

    def no_card(self, tool, word, env=None, **args):
        before = list(self.calls)
        r = chattools.propose(tool, args, env or {})
        self.assertFalse(r["ok"], tool)
        self.assertIn(word, r["msg"])
        self.assertEqual(self.calls, before, "没出卡片的时候不该调任何入口")

    def do(self, tool, env=None, **args):
        before = list(self.calls)
        c = self.card(tool, env, **args)
        self.assertEqual(self.calls, before, "出卡片的时候不该调任何入口")
        return chattools.execute(tool, c["args"], c["sig"], env or {})

    def text(self, c):
        return c["title"] + "\n" + "\n".join(c["lines"])


class TestAllWriteTools(Base):
    def test_every_write_tool_has_a_card_function_and_is_never_called_directly(self):
        names = {n for n, t in chattools.TOOLS.items() if t["writes"]}
        self.assertEqual(names, {"conf_set", "conf_reset", "todo_done", "promise_act", "task_act", "reopen_act",
                                 "dispatch_req", "dispatch_jira", "dispatch_build", "dispatch_manual", "op_run", "reply_send",
                                 "page_save", "archive_add", "page_custom"})
        for n in names:
            self.assertFalse(chattools.call(n, {})["ok"], n)
        self.assertEqual(self.calls, [])

    def test_every_call_to_the_task_engine_says_it_came_from_chat(self):
        self.tasks += [task("t1", "awaiting"), task("t2", "review", plan={"approve": [], "reply": False, "off": {}})]
        self.reqs.append(req("m1"))
        self.mine["req"].append("m1")
        self.do("task_act", id="t1", act="go")
        self.do("task_act", id="t2", act="approve")
        self.do("task_act", id="t2", act="rework", text="不对")
        self.do("dispatch_req", id="m1")
        self.do("dispatch_manual", project=P, title="合成", prompt="合成的说明")
        self.assertEqual((len(self.calls), self.vias), (5, ["chat"] * 5))

    def test_unbound_entries_give_no_card(self):
        extend.unbind("auto_api", "promise_api", "reply_api", "mark_handled")
        self.reqs.append(req("m1"))
        self.out.append({"id": "p1", "what": "给包", "to": "某人", "due": "2026-01-05 10:00:00"})
        for name, args in (("todo_done", {"id": "m1"}), ("promise_act", {"id": "p1", "act": "done"}),
                           ("reply_send", {"id": "m1"})):
            self.assertIn("没有接上", chattools.propose(name, args)["msg"], name)


class TestConf(Base):
    def setUp(self):
        super().setUp()
        conf.define("t.w.num", 20, scope="personal", label="合成阈值", help="合成的说明", check=lambda v: "" if v > 0 else "要大于 0")
        conf.define("t.w.flag", False, scope="project", label="合成开关")
        conf.define("t.w.deny", 3, scope="personal", label="合成底线", floor=lambda default, v: v <= default)
        conf.define("t.w.team", "a", scope="team", label="合成团队项")
        conf.define("t.w.list", ["甲"], scope="personal", label="合成清单")
        conf.define("t.w.map", {}, scope="project", label="合成键值表", check=lambda v: "" if all(isinstance(x, str) for x in v.values()) else "值要是文字")

    def tearDown(self):
        for k in ("t.w.num", "t.w.flag", "t.w.deny", "t.w.team", "t.w.list", "t.w.map"):
            conf._DEFS.pop(k, None)
        super().tearDown()

    def test_card_shows_from_and_to(self):
        c = self.card("conf_set", key="t.w.num", value=30)
        self.assertEqual(c["title"], "改设置：合成阈值")
        self.assertEqual(c["lines"], ["设置：合成阈值（t.w.num）", "合成的说明", "现在的值：20", "改成：30", "改在：个人这一层"])
        self.assertEqual(conf.get("t.w.num"), 20)

    def test_save_goes_through_the_config_system_and_is_logged_as_typed(self):
        r = self.do("conf_set", key="t.w.num", value=30)
        self.assertEqual((r["ok"], r["msg"], conf.get("t.w.num"), conf.source("t.w.num")), (True, "已保存", 30, "personal"))
        ev = [e for e in oplog.load() if e["ev"] == "config"][-1]
        self.assertEqual((ev["src"], ev["args"]["key"], ev["args"]["from"], ev["args"]["to"]), ("text", "t.w.num", 20, 30))

    def test_values_written_as_text_are_read_by_the_item_type(self):
        self.assertEqual(self.card("conf_set", key="t.w.num", value="35")["lines"][3], "改成：35")
        self.assertEqual(self.card("conf_set", key="t.w.flag", value="是", scope="project", project=P)["lines"][-3:],
                         ["现在的值：否", "改成：是", "改在：项目「DemoProj」这一层"])

    def test_bad_values_are_refused_with_the_reason(self):
        self.no_card("conf_set", "要大于 0", key="t.w.num", value=0)
        self.no_card("conf_set", "要填整数", key="t.w.num", value="很多")
        self.no_card("conf_set", "安全底线", key="t.w.deny", value=9)
        self.no_card("conf_set", "没有这个设置", key="t.w.nope", value=1)
        self.no_card("conf_set", "缺少参数", key="t.w.num")

    def test_own_settings_and_team_layer_are_out_of_reach(self):
        self.no_card("conf_set", "不能在对话里改", key="chat.write_tools", value=True)
        self.no_card("conf_set", "不能在对话里改", key="chat.cost_limit", value=40)
        self.no_card("conf_reset", "不能在对话里改", key="chat.max_turns")
        self.no_card("conf_set", "只能是", key="t.w.team", value="b", scope="team")
        self.no_card("conf_set", "不能在个人层设置", key="t.w.team", value="b")
        self.assertEqual(conf.get("t.w.team"), "a")

    def test_project_layer_needs_a_project(self):
        self.no_card("conf_set", "哪个项目", key="t.w.flag", value=True, scope="project")
        r = self.do("conf_set", {"project": Q}, key="t.w.flag", value=True, scope="project")      # 没说项目时用对话里选的
        self.assertTrue(r["ok"])
        self.assertEqual((conf.get("t.w.flag", Q), conf.get("t.w.flag", P)), (True, False))

    def test_value_changed_after_the_card_means_no_save(self):
        c = self.card("conf_set", key="t.w.num", value=30)
        conf.put("personal", "t.w.num", 25)
        r = chattools.execute("conf_set", c["args"], c["sig"])
        self.assertEqual((r["ok"], r["stale"], conf.get("t.w.num")), (False, True, 25))

    def test_list_card_shows_what_is_added_and_removed(self):
        conf.put("personal", "t.w.list", ["甲", "乙"])
        c = self.card("conf_set", key="t.w.list", value=["乙", "丙", "丁"])
        self.assertEqual(c["lines"], ["设置：合成清单（t.w.list）", "加：丙", "加：丁", "去掉：甲", "改在：个人这一层"])
        r = self.do("conf_set", key="t.w.list", value=["乙", "丙", "丁"])
        self.assertEqual((r["ok"], conf.get("t.w.list")), (True, ["乙", "丙", "丁"]))

    def test_map_card_shows_added_removed_and_changed_keys(self):
        conf.put("project", "t.w.map", {"a": "1", "b": "2", "c": "3"}, project=P)
        c = self.card("conf_set", key="t.w.map", value={"a": "1", "b": "20", "d": "4"}, scope="project", project=P)
        self.assertEqual(c["lines"], ["设置：合成键值表（t.w.map）", "加：d = 4", "去掉：c（原来是 3）", "改：b：2 → 20", "改在：项目「DemoProj」这一层"])
        self.do("conf_set", key="t.w.map", value={"a": "1", "b": "20", "d": "4"}, scope="project", project=P)
        self.assertEqual(conf.get("t.w.map", project=P), {"a": "1", "b": "20", "d": "4"})

    def test_list_and_map_written_as_text_are_read(self):
        self.assertIn("加：乙", self.card("conf_set", key="t.w.list", value='["甲", "乙"]')["lines"])

    def test_list_and_map_refusals(self):
        self.no_card("conf_set", "和现在的值一样", key="t.w.list", value=["甲"])
        self.no_card("conf_set", "要填清单", key="t.w.list", value={"a": 1})
        self.no_card("conf_set", "要填清单", key="t.w.list", value="不是清单")
        self.no_card("conf_set", "值要是文字", key="t.w.map", value={"a": 5}, scope="project", project=P)
        self.no_card("conf_set", "太大", key="t.w.list", value=["长" * 300] * 20)
        self.no_card("conf_set", "太深", key="t.w.map", value={"a": {"b": {"c": {"d": {"e": 1}}}}}, scope="project", project=P)

    def test_many_changes_are_cut_and_point_to_the_archive_page(self):
        c = self.card("conf_set", key="t.w.list", value=["项%02d" % i for i in range(30)])
        self.assertTrue(any("还有" in x and "没有列出" in x for x in c["lines"]))
        self.assertTrue(any("档案页" in x for x in c["lines"]))

    def test_settings_that_decide_what_may_be_done_stay_locked(self):
        import schedule                                                        # noqa: F401  登记定时任务那一项
        for key, value in (("commands", {"x": {"argv": ["tool"], "writes": False}}), ("ops.auto", ["触发构建"]),
                           ("jenkins.jobs", {"x": {"url": "https://ci.example.test/job/x", "kind": "daily"}}), ("schedule.items", [])):
            r = chattools.propose("conf_set", {"key": key, "value": value, "scope": "project" if conf._DEFS[key]["scope"] == "project" else "personal",
                                               "project": P})
            self.assertFalse(r["ok"], key)
            self.assertIn("不能在对话里改", r["msg"], key)
            self.assertFalse(chattools.propose("conf_reset", {"key": key, "scope": "project", "project": P})["ok"], key)

    def test_always_confirm_list_can_only_grow(self):
        conf.put("project", "ops.always_confirm", ["甲操作"], project=P)
        c = self.card("conf_set", key="ops.always_confirm", value=["甲操作", "乙操作"], scope="project", project=P)
        self.assertIn("加：乙操作", c["lines"])
        self.no_card("conf_set", "只能加", key="ops.always_confirm", value=["乙操作"], scope="project", project=P)
        self.no_card("conf_set", "只能加", key="ops.always_confirm", value=[], scope="project", project=P)
        self.assertFalse(chattools.propose("conf_reset", {"key": "ops.always_confirm", "scope": "project", "project": P})["ok"])

    def test_reset(self):
        self.no_card("conf_reset", "没有单独设过", key="t.w.num")
        conf.put("personal", "t.w.num", 30)
        c = self.card("conf_reset", key="t.w.num")
        self.assertIn("现在的值：30", c["lines"])
        self.assertIn("内置默认是：20", self.text(c))
        r = self.do("conf_reset", key="t.w.num")
        self.assertEqual((r["ok"], conf.get("t.w.num"), conf.source("t.w.num")), (True, 20, "default"))


class TestTodoAndPromise(Base):
    def test_todo_done_marks_the_whole_group(self):
        self.reqs += [req("m1", title="加一个开关"), req("m2", root="m1"), req("m3"), req("m4", root="m1", handled=True)]
        c = self.card("todo_done", id="m1")
        self.assertEqual(c["title"], "标记已处理：加一个开关")
        self.assertIn("包含 2 条消息", c["lines"])
        self.assertIn("所在的群：合成群", c["lines"])
        r = self.do("todo_done", id="m1")
        self.assertEqual((r["ok"], self.calls), (True, [("handled", ["m1", "m2"])]))

    def test_todo_done_refusals(self):
        self.reqs += [req("m1", handled=True), req("m2", show=False), req("m3", project="没登记的项目")]
        for mid in ("m1", "m2", "m3", "nope"):
            self.no_card("todo_done", "没有找到", id=mid)

    def test_todo_done_is_refused_if_handled_meanwhile(self):
        self.reqs.append(req("m1"))
        c = self.card("todo_done", id="m1")
        self.reqs[0]["handled"] = True
        r = chattools.execute("todo_done", c["args"], c["sig"])
        self.assertEqual((r["stale"], self.calls), (True, []))

    def test_promise_actions(self):
        self.out.append({"id": "p1", "what": "给测试包", "to": "某人", "due": "2026-01-05 18:00:00"})
        self.inn.append({"id": "w1", "what": "配置表", "to": "另一个人", "due": "2026-01-05 12:00:00"})
        c = self.card("promise_act", id="p1", act="done")
        self.assertEqual((c["title"], c["lines"]), ("答应别人的事：给测试包",
                                                    ["事情：给测试包", "答应了：某人", "到期：2026-01-05 18:00", "要做的：完成"]))
        self.assertIn("要做的：已经收到", self.card("promise_act", id="w1", act="done")["lines"])
        self.assertIn("要做的：推迟 60 分钟", self.card("promise_act", id="p1", act="snooze")["lines"])
        self.do("promise_act", id="p1", act="snooze", minutes=120)
        self.do("promise_act", id="w1", act="drop")
        self.assertEqual(self.calls, [("promise", "snooze", {"id": "p1", "minutes": 120}), ("promise", "drop", {"id": "w1"})])

    def test_promise_refusals(self):
        self.no_card("promise_act", "没有找到", id="p9", act="done")
        self.out.append({"id": "p1", "what": "x", "to": "y", "due": ""})
        self.no_card("promise_act", "只能是", id="p1", act="reopen")
        self.no_card("promise_act", "超出范围", id="p1", act="snooze", minutes=5)


class TestTaskAct(Base):
    ROWS = [("go", "awaiting", "start_go", {"id": "t", "text": ""}), ("no", "awaiting", "start_no", {"id": "t", "text": ""}),
            ("abandon", "review", "reject", {"id": "t", "reason": ""}), ("abandon", "error", "reject", {"id": "t", "reason": ""}),
            ("abandon", "desktop", "reject", {"id": "t", "reason": ""}), ("stop", "running", "cancel", {"id": "t"}),
            ("stop", "queued", "cancel", {"id": "t"}), ("stop", "diagnosing", "cancel", {"id": "t"}),
            ("takeover", "review", "takeover", {"id": "t"}), ("takeover", "error", "takeover", {"id": "t"}),
            ("handback", "desktop", "takeover_done", {"id": "t"})]

    def test_each_action_goes_to_its_entry_with_its_arguments(self):
        for act, status, action, body in self.ROWS:
            self.tasks[:] = [task("t", status)]
            del self.calls[:]
            r = self.do("task_act", id="t", act=act)
            self.assertEqual((r["ok"], self.calls), (True, [("auto", action, body)]), act + "/" + status)

    def test_wrong_status_gives_no_card(self):
        allowed = {}
        for act, status, _, _ in self.ROWS:
            allowed.setdefault(act, set()).add(status)
        allowed.update(approve={"review"}, rework={"review", "done", "rejected", "error"})
        for act, ok in allowed.items():
            for status in chattools.TASK_STATUS:
                if status in ok:
                    continue
                self.tasks[:] = [task("t", status)]
                r = chattools.propose("task_act", {"id": "t", "act": act, "text": "意见"})
                self.assertFalse(r["ok"], act + "/" + status)
                self.assertIn("不能", r["msg"])
        self.assertEqual(self.calls, [])

    def test_card_shows_task_status_action_and_opinion(self):
        self.tasks.append(task("t", "awaiting", title="加一个开关"))
        c = self.card("task_act", id="t", act="go", text="先别动存档")
        self.assertEqual(c["title"], "确认开工：加一个开关")
        self.assertEqual(c["lines"], ["任务：加一个开关", "项目：DemoProj", "现在的状态：待确认开工", "要做的：确认开工", "意见：先别动存档"])
        self.assertIn("理由：不需要了", self.card("task_act", id="t", act="no", text="不需要了")["lines"])
        r = self.do("task_act", id="t", act="go", text="先别动存档")
        self.assertEqual(self.calls, [("auto", "start_go", {"id": "t", "text": "先别动存档"})])
        self.assertEqual(r["msg"], "start_go 好了")

    def test_unknown_or_foreign_task(self):
        self.tasks.append(task("t", "awaiting", project="没登记的项目"))
        self.no_card("task_act", "没有找到", id="t", act="go")
        self.no_card("task_act", "没有找到", id="nope", act="go")

    def test_approve_lists_exactly_what_will_run_and_never_replies(self):
        self.tasks.append(task("t", "review", plan={"approve": ["merge", "push"], "reply": True, "off": {"jira": "已在任务授权里禁止"}}))
        c = self.card("task_act", id="t", act="approve", text="这句意见不会用到")
        self.assertIn("会执行：合并到主分支、推送", c["lines"])
        self.assertIn("不会执行：改工单状态（已在任务授权里禁止）", c["lines"])
        self.assertTrue(any("回群不在这里做" in x for x in c["lines"]))
        self.assertNotIn("这句意见不会用到", self.text(c))
        self.do("task_act", id="t", act="approve")
        self.assertEqual(self.calls, [("auto", "apply", {"id": "t", "actions": {"merge": True, "push": True}})])

    def test_approve_with_nothing_to_run(self):
        self.tasks.append(task("t", "review", plan={"approve": [], "reply": False, "off": {}}))
        self.assertIn("会执行：没有要执行的动作，只是结束这个任务", self.card("task_act", id="t", act="approve")["lines"])
        self.do("task_act", id="t", act="approve")
        self.assertEqual(self.calls, [("auto", "apply", {"id": "t", "actions": {}})])

    def test_approve_is_refused_when_the_plan_changed_or_is_missing(self):
        self.tasks.append(task("t", "review", plan={"approve": ["merge"], "reply": False, "off": {}}))
        c = self.card("task_act", id="t", act="approve")
        self.tasks[0]["plan"] = {"approve": ["merge", "push"], "reply": False, "off": {}}
        r = chattools.execute("task_act", c["args"], c["sig"])
        self.assertEqual((r["stale"], r["msg"], self.calls), (True, chattools.CHANGED_MSG, []))
        del self.tasks[0]["plan"]
        self.no_card("task_act", "读不到", id="t", act="approve")

    def test_status_changed_after_the_card(self):
        self.tasks.append(task("t", "awaiting"))
        c = self.card("task_act", id="t", act="go")
        self.tasks[0]["status"] = "queued"
        r = chattools.execute("task_act", c["args"], c["sig"])
        self.assertEqual((r["stale"], self.calls), (True, []))
        self.assertIn("排队中", r["msg"])

    def test_rework_picks_the_entry_by_status_and_needs_an_opinion(self):
        for status, action, word in (("review", "feedback", "打回接着改"), ("done", "redo", "打回重做"),
                                     ("rejected", "redo", "打回重做"), ("error", "redo", "打回重做")):
            self.tasks[:] = [task("t", status)]
            del self.calls[:]
            c = self.card("task_act", id="t", act="rework", text="图标没换")
            self.assertTrue(any(word in x for x in c["lines"]), status)
            self.do("task_act", id="t", act="rework", text="图标没换")
            self.assertEqual(self.calls, [("auto", action, {"id": "t", "text": "图标没换"})], status)
        self.no_card("task_act", "写明", id="t", act="rework")

    def test_entry_refusal_is_passed_on(self):
        self.tasks.append(task("t", "review"))
        self.answers[("auto", "takeover")] = (False, {"ok": False, "msg": "这个任务还没有会话"})
        r = self.do("task_act", id="t", act="takeover")
        self.assertEqual((r["ok"], r["stale"], r["msg"]), (False, False, "这个任务还没有会话"))


class TestReopen(Base):
    def setUp(self):
        super().setUp()
        self.reopens.append({"id": "e1", "key": "合成工单", "summary": "闪退没修好", "who": "某测试", "at": "2026-01-05 09:30:00",
                             "state": "pending", "project": P})

    def test_start_and_dismiss(self):
        c = self.card("reopen_act", id="e1", act="start")
        self.assertEqual(c["title"], "开始返工：闪退没修好")
        self.assertIn("打回的人：某测试", c["lines"])
        self.do("reopen_act", id="e1", act="start")
        self.do("reopen_act", id="e1", act="dismiss")
        self.assertEqual(self.calls, [("auto", "start_reopen", {"eid": "e1"}), ("auto", "dismiss_reopen", {"eid": "e1"})])

    def test_not_pending_or_unknown(self):
        self.reopens[0]["state"] = "started"
        self.no_card("reopen_act", "没有找到", id="e1", act="start")
        self.no_card("reopen_act", "没有找到", id="e9", act="start")


class TestDispatch(Base):
    def test_req_needs_to_be_assigned_to_me(self):
        self.reqs += [req("m1", title="加一个开关"), req("m2", root="m1")]
        self.no_card("dispatch_req", "不是明确指派给你的", id="m1")
        self.no_card("dispatch_req", "没有找到", id="m9")
        self.mine["req"].append("m2")
        c = self.card("dispatch_req", id="m1")
        self.assertEqual((c["title"], c["lines"][:3]), ("派活：加一个开关", ["需求：加一个开关", "所在的群：合成群", "项目：DemoProj"]))
        r = self.do("dispatch_req", id="m1")
        self.assertEqual(self.calls, [("auto", "start_req", {"ids": ["m1", "m2"], "force": False})])
        self.assertTrue(r["ok"])

    def test_req_card_warns_when_the_requirement_is_not_for_development(self):
        self.reqs += [dict(req("m1", title="问一下开关在哪"), handle="verify"), dict(req("m2", title="加一个开关"), handle="dev"), req("m3")]
        self.mine["req"] += ["m1", "m2", "m3"]
        warn = [x for x in self.card("dispatch_req", id="m1")["lines"] if x.startswith("注意：")]
        self.assertEqual(len(warn), 1)
        self.assertIn("「查证后回复」", warn[0])
        self.assertIn("不会替你回复", warn[0])
        for mid in ("m2", "m3"):                                      # 要开发的、没给处理方式的：不提醒
            self.assertFalse(any(x.startswith("注意：") for x in self.card("dispatch_req", id=mid)["lines"]), mid)

    def test_req_warning_asks_again_and_second_time_forces(self):
        self.reqs.append(req("m1"))
        self.mine["req"].append("m1")
        self.answers[("auto", "start_req")] = (False, {"ok": False, "warn": True, "msg": "讨论可能还没结束。确定现在就派活？"})
        r = self.do("dispatch_req", id="m1")
        self.assertEqual((r["ok"], r["stale"], r["again"]), (False, False, {"extra": {"force": True}, "button": "仍然派活"}))
        self.assertIn("讨论可能还没结束", r["msg"])
        self.answers[("auto", "start_req")] = (True, {"ok": True, "msg": "已开始", "id": "t9"})
        c = self.card("dispatch_req", id="m1")
        r = chattools.execute("dispatch_req", c["args"], c["sig"], {"extra": r["again"]["extra"]})
        self.assertTrue(r["ok"])
        self.assertEqual(self.calls[-1], ("auto", "start_req", {"ids": ["m1"], "force": True}))

    def test_req_plain_refusal_does_not_ask_again(self):
        self.reqs.append(req("m1"))
        self.mine["req"].append("m1")
        self.answers[("auto", "start_req")] = (False, {"ok": False, "msg": "没有找到本地代码仓"})
        r = self.do("dispatch_req", id="m1")
        self.assertEqual((r["ok"], r["again"], r["msg"]), (False, None, "没有找到本地代码仓"))

    def test_jira(self):
        self.jira += [{"key": "K-1", "summary": "修一个崩溃", "status": "处理中", "mapped_project": P},
                      {"key": "K-2", "summary": "别的", "status": "处理中", "mapped_project": "没登记的项目"}]
        c = self.card("dispatch_jira", key="K-1")
        self.assertEqual(c["lines"][:4], ["工单：K-1", "标题：修一个崩溃", "状态：处理中", "项目：DemoProj"])
        self.do("dispatch_jira", key="K-1")
        self.assertEqual(self.calls, [("auto", "start_jira", {"key": "K-1"})])
        del self.calls[:]
        self.no_card("dispatch_jira", "没有找到", key="K-2")
        self.no_card("dispatch_jira", "没有找到", key="K-9")

    def test_build(self):
        self.groups.append({"project": P, "jobs": [
            {"key": "g/a", "job": "a", "short_name": "日常包", "status": "failure", "number": "12"},
            {"key": "g/b", "job": "b", "status": "success", "number": "3"}, {"key": "g/c", "job": "c", "status": "failure"}]})
        self.mine["build"] += ["g/a", "g/b"]
        c = self.card("dispatch_build", key="g/a")
        self.assertEqual(c["lines"][:4], ["构建：日常包", "第几次：12", "状态：失败", "项目：DemoProj"])
        self.do("dispatch_build", key="g/a")
        self.assertEqual(self.calls, [("auto", "start_build", {"key": "g/a", "number": "12"})])
        del self.calls[:]
        self.no_card("dispatch_build", "不是失败", key="g/b")
        self.no_card("dispatch_build", "不是你触发的", key="g/c")
        self.no_card("dispatch_build", "没有找到", key="g/z")

    def test_build_list_gives_the_key_the_dispatch_tool_needs(self):
        self.groups.append({"project": P, "jobs": [{"key": "g/a", "job": "a", "status": "failure"}]})
        self.assertEqual(chattools.call("build_list", {})["items"][0]["id"], "g/a")

    def test_manual_shows_the_whole_text(self):
        long = "第一行\n" + "说明" * 600
        c = self.card("dispatch_manual", project=P, title="整理一下配置", prompt=long)
        self.assertEqual(c["lines"][:2], ["项目：DemoProj", "标题：整理一下配置"])
        self.assertEqual(c["lines"][2], "任务说明：\n" + long)
        self.do("dispatch_manual", project=P, title="整理一下配置", prompt=long)
        self.assertEqual(self.calls, [("auto", "start_manual", {"project": P, "title": "整理一下配置", "prompt": long})])

    def test_manual_refusals_and_cut(self):
        self.no_card("dispatch_manual", "登记过的项目名", project="没登记的项目", title="x", prompt="y")
        self.no_card("dispatch_manual", "缺少参数", project=P, title="x")
        c = self.card("dispatch_manual", project=P, title="标" * 200, prompt="说" * 5000)
        self.assertEqual((len(c["args"]["title"]), len(c["args"]["prompt"])), (60, 2000))


class TestOpRun(Base):
    def setUp(self):
        super().setUp()
        self._deps = dict(runner.DEPS)
        folder = os.path.join(self.data, opcatalog.DIR_NAME)
        os.makedirs(folder, exist_ok=True)
        for d in ({"name": "合成巡检", "aliases": ["合成巡一下"], "summary": "合成的说明", "level": "confirm", "projects": ["*"],
                   "params": [], "steps": [{"run": "patrol", "with": {}, "label": "巡检一遍"}]},
                  {"name": "合成打包", "aliases": [], "summary": "", "level": "confirm", "projects": ["*"],
                   "params": [{"name": "job", "label": "构建任务", "from": "project:jenkins.jobs"}],
                   "steps": [{"run": "jenkins_build", "with": {"job": "{job}"}, "label": "触发「{job}」"}]}):
            with open(os.path.join(folder, d["name"] + ".json"), "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
        conf.put("personal", "command.enabled", True)

    def tearDown(self):
        runner.DEPS.clear()
        runner.DEPS.update(self._deps)
        super().tearDown()

    def test_needs_the_command_switch(self):
        conf.put("personal", "command.enabled", False)
        self.no_card("op_run", "指令没有开启", name="合成巡检", project=P)

    def test_unknown_or_missing_params(self):
        self.no_card("op_run", "没有叫这个名字", name="不存在的操作", project=P)
        self.no_card("op_run", "档案里还没有登记", name="合成打包", project=P)       # 要选构建任务，但一个都没登记

    def test_card_then_run_record_is_created_and_started(self):
        c = self.card("op_run", name="合成巡检", project=P)
        self.assertEqual((c["title"], c["button"]), ("执行标准操作：合成巡检", "开始执行"))
        self.assertIn("步骤：巡检一遍", c["lines"])
        self.assertEqual(runner.list_all(), [])                               # 出卡片不建运行记录
        runner.DEPS["patrol"] = lambda project: (True, "开始巡检", "20260101-000000-abcd")
        r = chattools.execute("op_run", c["args"], c["sig"])
        runs = runner.list_all()
        self.assertEqual((len(runs), runs[0]["op"], runs[0]["project"], runs[0]["started"]), (1, "合成巡检", P, True))
        self.assertTrue(r["ok"], r)
        self.assertIn(runs[0]["id"], r["msg"])

    def jobs(self):
        conf.put("project", "jenkins.jobs", {
            "日常包": {"url": "https://ci.example.test/job/daily", "kind": "daily", "params": {"BRANCH": "main", "CLEAN": False, "ENV": "dev"},
                       "param_defs": {"BRANCH": {"type": "text"}, "CLEAN": {"type": "bool"}, "ENV": {"type": "choice", "choices": ["dev", "prod"]}}},
            "发布包": {"url": "https://ci.example.test/job/release", "kind": "release", "params": {}}}, project=P)
        self.built = []
        runner.DEPS.update({"jenkins_build": lambda url, params: (self.built.append((url, dict(params))), (True, "已触发"))[1]})

    def fields(self, c):
        return [(f["name"], f["type"], f["value"], f["into"]) for f in c["fields"]]

    def test_missing_param_becomes_a_choice_on_the_card(self):
        self.jobs()
        c = self.card("op_run", name="合成打包", project=P)
        self.assertEqual(self.fields(c), [("job", "choice", "", "given")])
        self.assertEqual(c["fields"][0]["choices"], ["日常包", "发布包"])
        self.assertTrue(any("还没有选全" in x for x in c["lines"]))
        r = chattools.execute("op_run", c["args"], c["sig"])                    # 没选就点：不建运行记录
        self.assertEqual((r["ok"], runner.list_all()), (False, []))
        self.assertIn("还差参数", r["msg"])

    def test_given_job_brings_its_build_params_as_fields(self):
        self.jobs()
        c = self.card("op_run", name="合成打包", project=P, given={"job": "日常包"}, build={"BRANCH": "feature/x"})
        self.assertEqual(self.fields(c), [("job", "choice", "日常包", "given"), ("BRANCH", "text", "feature/x", "build"),
                                          ("CLEAN", "bool", False, "build"), ("ENV", "choice", "dev", "build")])
        self.assertFalse(any("feature/x" in x for x in c["lines"]))            # 可以改的值不在卡片的固定文字里
        same = self.card("op_run", name="合成打包", project=P, given={"job": "日常包"}, build={"BRANCH": "别的分支"})
        self.assertEqual(c["sig"], same["sig"])

    def test_run_sends_the_changed_build_params_and_is_logged_as_typed(self):
        self.jobs()
        c = self.card("op_run", name="合成打包", project=P, given={"job": "日常包"})
        args = dict(c["args"], build={"BRANCH": "feature/x", "CLEAN": True, "ENV": "dev"})     # 使用者在卡片上改的
        r = chattools.execute("op_run", args, c["sig"])
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.built, [("https://ci.example.test/job/daily", {"BRANCH": "feature/x", "CLEAN": True, "ENV": "dev"})])
        self.assertEqual(runner.list_all()[0]["src"], "text")

    def test_bad_build_values(self):
        self.jobs()
        self.no_card("op_run", "只能是", name="合成打包", project=P, given={"job": "日常包"}, build={"ENV": "staging"})
        self.no_card("op_run", "没有这些可以改的构建参数", name="合成打包", project=P, given={"job": "日常包"}, build={"SECRET": "x"})
        c = self.card("op_run", name="合成打包", project=P, given={"job": "日常包"})
        r = chattools.execute("op_run", dict(c["args"], build={"CLEAN": "yes"}), c["sig"])
        self.assertEqual((r["ok"], self.built), (False, []))

    def test_release_job_still_stops_for_its_own_confirm(self):
        self.jobs()
        c = self.card("op_run", name="合成打包", project=P, given={"job": "发布包"})
        r = chattools.execute("op_run", c["args"], c["sig"])
        self.assertEqual((self.built, runner.list_all()[0]["status"]), ([], "waiting_confirm"))
        self.assertIn("等你确认", r["msg"])

    def test_unwired_runner_is_reported_as_it_is(self):
        r = self.do("op_run", name="合成巡检", project=P)
        self.assertFalse(r["ok"])
        self.assertIn("停在失败的一步", r["msg"])
        self.assertEqual(runner.list_all()[0]["status"], "failed")


class TestReply(Base):
    def setUp(self):
        super().setUp()
        self.reqs += [req("m1", title="加一个开关"), req("m2", root="m1")]
        self.answers[("reply", "prepare")] = (True, {"ok": True, "at": [{"id": "u1", "name": "某人"}], "target": "m1", "direct": False})
        self.answers[("reply", "send")] = (True, {"ok": True, "status": "delivered", "msg": "已发送"})
        self.answers[("reply", "draft")] = (True, {"ok": True, "text": "已处理：加了开关，请拉最新验证。", "note": "参考了提交记录"})

    def test_card_has_an_editable_text_and_says_what_happens(self):
        c = self.card("reply_send", id="m1", text="已经改好了")
        self.assertEqual((c["title"], c["button"], c["helper"]), ("回复：加一个开关", "发送", "让助手起草"))
        self.assertEqual(c["edit"], {"name": "text", "label": "回复正文", "max": 2000, "value": "已经改好了", "must": True})
        text = self.text(c)
        for words in ("回到的群：合成群", "（本消息由 AI 代发）", "标记为已处理", "收不回来"):
            self.assertIn(words, text)
        self.assertNotIn("已经改好了", text)                                  # 正文只在可以改的框里，不在卡片的固定文字里

    def test_send_prepares_then_sends_the_text(self):
        r = self.do("reply_send", id="m1", text="已经改好了")
        self.assertEqual((r["ok"], r["msg"]), (True, "已发送"))
        self.assertEqual(self.calls, [
            ("reply", "prepare", {"ids": ["m1", "m2"]}),
            ("reply", "send", {"ids": ["m1", "m2"], "content": "已经改好了", "at": [{"id": "u1", "name": "某人"}], "target": "m1",
                               "direct": False, "mark_done": True})])

    def test_empty_text_is_not_sent(self):
        r = self.do("reply_send", id="m1")
        self.assertEqual((r["ok"], self.calls), (False, []))
        self.assertIn("正文是空的", r["msg"])

    def test_already_replied_is_shown_and_not_forced(self):
        self.answers[("reply", "send")] = (False, {"ok": False, "dup": True, "msg": "这条需求已经回复过"})
        r = self.do("reply_send", id="m1", text="再发一次")
        self.assertEqual((r["ok"], r["msg"], r["again"]), (False, "这条需求已经回复过", None))
        self.assertNotIn("force", self.calls[-1][2])
        self.assertEqual(len(self.calls), 2)

    def test_prepare_failure_stops_before_sending(self):
        self.answers[("reply", "prepare")] = (False, {"ok": False, "msg": "查询发送人失败"})
        r = self.do("reply_send", id="m1", text="已经改好了")
        self.assertFalse(r["ok"])
        self.assertEqual([c[1] for c in self.calls], ["prepare"])

    def test_draft_button(self):
        r = chattools.assist("reply_send", {"id": "m1"})
        self.assertEqual((r["ok"], r["text"], r["note"]), (True, "已处理：加了开关，请拉最新验证。", "参考了提交记录"))
        self.assertEqual(self.calls, [("reply", "draft", {"ids": ["m1", "m2"]})])
        self.answers[("reply", "draft")] = (False, {"ok": False, "text": "", "msg": "模型没有答上来"})
        self.assertEqual(chattools.assist("reply_send", {"id": "m1"})["msg"], "模型没有答上来")

    def test_tier_off_means_no_card(self):
        conf.put("project", "reply.tier.judgement", "off", project=P)
        self.no_card("reply_send", "不处理", id="m1", text="好")

    def test_unknown_requirement(self):
        self.no_card("reply_send", "没有找到", id="m9", text="好")
