"""对话里的工具：登记、参数校验和这一版的八个工具。面板数据全部是合成的，经扩展点绑进来。"""
import time

from _xenv import DataDirCase
import chattools
import conf
import extend
import oplog

P, Q = "DemoProj", "OtherProj"
NOW = time.mktime(time.strptime("2026-01-05 10:00:00", chattools.TIME_FMT))


def task(tid, status, project=P, **more):
    return dict({"id": tid, "title": "任务" + tid, "project": project, "status": status, "created": "2026-01-05 09:00:00",
                 "source": "req", "ref": "m-" + tid, "rounds": [], "costs": []}, **more)


def req(mid, project=P, show=True, handled=False, root=None, when="2026-01-05 09:00:00", title=""):
    return {"message_id": mid, "req_root": root, "project": project, "show": show, "handled": handled, "when": when,
            "chat": "合成群", "content": "原文" + mid, "ai": {"title": title} if title else {}}


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self._fns = dict(extend.CTX._fns)
        self._tools = dict(chattools.TOOLS)
        extend.unbind()
        extend.bind(my_projects=lambda: [P, Q])

    def tearDown(self):
        chattools.TOOLS.clear()
        chattools.TOOLS.update(self._tools)
        extend.CTX._fns.clear()
        extend.CTX._fns.update(self._fns)
        super().tearDown()


class TestRegistry(Base):
    def setUp(self):
        super().setUp()
        self.seen = []
        chattools.register("t_echo", "回声", "测试用", [
            {"name": "word", "kind": "text", "label": "词", "required": True, "max": 5},
            {"name": "n", "kind": "int", "label": "数", "min": 1, "max": 9},
            {"name": "pick", "kind": "choice", "label": "选", "choices": ["a", "b"]},
            {"name": "project", "kind": "project", "label": "项目"}],
            lambda a, env: (self.seen.append(a), {"items": [{"i": i} for i in range(30)], "note": "备注"})[1])

    def test_bad_declarations_are_refused(self):
        fn = lambda a, env: {}
        for name, params in (("Bad", []), ("t x", []), ("t_a", [{"name": "p", "kind": "nope"}]),
                             ("t_b", [{"name": "p", "kind": "choice"}]),
                             ("t_c", [{"name": "p", "kind": "text"}, {"name": "p", "kind": "text"}])):
            with self.assertRaises(ValueError, msg=name):
                chattools.register(name, "", "", params, fn)
        with self.assertRaises(ValueError):
            chattools.register("t_d", "", "", [], None)

    def test_describe_has_no_function(self):
        d = next(t for t in chattools.describe() if t["name"] == "t_echo")
        self.assertEqual(d["label"], "回声")
        self.assertNotIn("fn", d)
        self.assertEqual([p["name"] for p in d["params"]], ["word", "n", "pick", "project"])
        self.assertEqual(d["params"][2]["choices"], ["a", "b"])

    def test_unknown_tool_is_not_run(self):
        r = chattools.call("no_such_tool", {})
        self.assertFalse(r["ok"])
        self.assertIn("没有这个工具", r["msg"])

    def test_undeclared_argument_is_refused(self):
        r = chattools.call("t_echo", {"word": "好", "extra": 1})
        self.assertFalse(r["ok"])
        self.assertIn("extra", r["msg"])
        self.assertEqual(self.seen, [])

    def test_required_argument(self):
        for args in ({}, {"word": ""}, {"word": "   "}, None):
            r = chattools.call("t_echo", args)
            self.assertFalse(r["ok"], args)
            self.assertIn("缺少", r["msg"])
        self.assertEqual(self.seen, [])

    def test_each_kind_rejects_wrong_values(self):
        for args in ({"word": 5}, {"word": "好", "n": "3"}, {"word": "好", "n": True}, {"word": "好", "n": 0},
                     {"word": "好", "n": 10}, {"word": "好", "pick": "c"}, {"word": "好", "project": "没登记的"},
                     {"word": "好", "project": 3}, "不是键值表", ["x"]):
            r = chattools.call("t_echo", args)
            self.assertFalse(r["ok"], args)
            self.assertTrue(r["msg"], args)
        self.assertEqual(self.seen, [])

    def test_good_arguments_are_cleaned(self):
        r = chattools.call("t_echo", {"word": "  一二三四五六七  ", "n": 3, "pick": "b", "project": P, })
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.seen, [{"word": "一二三四五", "n": 3, "pick": "b", "project": P}])   # 文字去掉空白并截到上限

    def test_empty_optional_arguments_are_dropped(self):
        chattools.call("t_echo", {"word": "好", "n": None, "pick": "", "project": ""})
        self.assertEqual(self.seen, [{"word": "好"}])

    def test_items_are_cut_and_said_so(self):
        r = chattools.call("t_echo", {"word": "好"}, {"max_items": 7})
        self.assertEqual(len(r["items"]), 7)
        self.assertIn("备注", r["note"])
        self.assertIn("还有 23 条", r["note"])
        self.assertEqual(len(chattools.call("t_echo", {"word": "好"})["items"]), chattools.MAX_ITEMS_DEFAULT)

    def test_tool_error_does_not_escape(self):
        def boom(a, env):
            raise RuntimeError("坏了")
        chattools.register("t_boom", "坏的", "", [], boom)
        before = len(extend.ERRORS)
        r = chattools.call("t_boom", {})
        self.assertFalse(r["ok"])
        self.assertNotIn("坏了", r["msg"])                       # 异常的原文不交给模型
        self.assertEqual(len(extend.ERRORS), before + 1)

    def test_writing_tool_is_never_run_here(self):
        chattools.register("t_write", "会改东西的", "", [], lambda a, env: self.seen.append("ran") or {}, writes=True,
                           preview=lambda a, env: {"title": "要做一件事"})
        r = chattools.call("t_write", {})
        self.assertFalse(r["ok"])
        self.assertEqual(self.seen, [])

    def test_readonly_tools_and_writing_tools_are_kept_apart(self):
        readonly = {n for n, t in self._tools.items() if not t["writes"]}
        own = {"todo_list", "task_list", "task_get", "build_list", "conf_list", "op_list", "feedback_list", "note_feedback"}
        self.assertEqual(readonly - {"source_list", "scan", "page_list", "page_custom_get"}, own)     # 多出来的三个是扫描那一组的，别的测试文件引进来时才有
        for n, t in self._tools.items():
            if t["writes"]:
                self.assertTrue(callable(t["preview"]), n)          # 会改东西的每个都有写卡片的函数
            else:
                self.assertIsNone(t["preview"], n)


class TestWriteRegistry(Base):
    """会改东西的工具：只出卡片；点了以后再查一遍才执行。"""

    def setUp(self):
        super().setUp()
        self.ran, self.state = [], {"title": "合成对象", "gone": False, "boom": False, "result": {"ok": True, "msg": "办好了"}}

        def preview(a, env):
            if self.state["boom"]:
                raise RuntimeError("坏了")
            if self.state["gone"]:
                raise chattools.Refuse("这个对象已经不在了")
            return {"title": "处理「" + self.state["title"] + "」", "lines": ["对象：" + a["id"], "", "动作：合成动作"],
                    "note": "备注", "edit": {"name": "text", "label": "正文"}, "button": "发送"}

        def run(a, env):
            self.ran.append((a, env.get("extra")))
            if isinstance(self.state["result"], Exception):
                raise self.state["result"]
            return self.state["result"]

        chattools.register("t_do", "合成动作", "测试用", [
            {"name": "id", "kind": "text", "label": "编号", "required": True},
            {"name": "text", "kind": "text", "label": "正文", "max": 50},
            {"name": "v", "kind": "value", "label": "值"}], run, writes=True, preview=preview,
            helper=lambda a, env: {"ok": True, "text": "起草好的一段", "note": "参考了一条"}, helper_label="让助手起草")

    def test_declarations(self):
        fn = lambda a, env: {}
        with self.assertRaises(ValueError):
            chattools.register("t_w1", "", "", [], fn, writes=True)                       # 会改东西却没有卡片函数
        with self.assertRaises(ValueError):
            chattools.register("t_w2", "", "", [], fn, preview=fn)                        # 只读的不出卡片
        with self.assertRaises(ValueError):
            chattools.register("t_w3", "", "", [], fn, writes=True, preview=fn, helper=fn)  # 辅助按钮没有文字

    def test_propose_makes_a_card_and_runs_nothing(self):
        r = chattools.propose("t_do", {"id": "a1", "text": " 你好 "})
        self.assertTrue(r["ok"], r)
        c = r["card"]
        self.assertEqual((c["title"], c["lines"], c["note"], c["button"], c["helper"]),
                         ("处理「合成对象」", ["对象：a1", "动作：合成动作"], "备注", "发送", "让助手起草"))
        self.assertEqual(c["edit"], {"name": "text", "label": "正文", "max": 50, "value": "你好", "must": False})
        self.assertEqual(c["args"], {"id": "a1", "text": "你好"})
        self.assertEqual(len(c["sig"]), 12)
        self.assertEqual(self.ran, [])

    def test_propose_refusals(self):
        for name, args, word in (("no_such", {}, "没有这个工具"), ("task_list", {}, "只读"), ("t_do", {}, "缺少"),
                                 ("t_do", {"id": "a", "x": 1}, "没有这些参数")):
            r = chattools.propose(name, args)
            self.assertFalse(r["ok"], name)
            self.assertIsNone(r["card"])
            self.assertIn(word, r["msg"])
        self.state["gone"] = True
        self.assertEqual(chattools.propose("t_do", {"id": "a"})["msg"], "这个对象已经不在了")
        self.state.update(gone=False, boom=True)
        before = len(extend.ERRORS)
        r = chattools.propose("t_do", {"id": "a"})
        self.assertFalse(r["ok"])
        self.assertNotIn("坏了", r["msg"])
        self.assertEqual(len(extend.ERRORS), before + 1)
        self.assertEqual(self.ran, [])

    def test_value_param(self):
        for v, want in ((True, True), (False, False), (0, 0), (2.5, 2.5), ("  好  ", "好"), ("长" * 500, "长" * 200)):
            self.assertEqual(chattools.propose("t_do", {"id": "a", "v": v})["card"]["args"].get("v"), want)
        self.assertNotIn("v", chattools.propose("t_do", {"id": "a", "v": "  "})["card"]["args"])
        for v in ([1], {"a": 1}):
            self.assertFalse(chattools.propose("t_do", {"id": "a", "v": v})["ok"])

    def test_any_param_also_takes_lists_and_maps_within_limits(self):
        chattools.register("t_any", "合成", "", [{"name": "v", "kind": "any", "label": "值", "required": True}], lambda a, env: {},
                           writes=True, preview=lambda a, env: {"title": "x"})
        for v in (True, 3, "文字", ["a", 1], {"k": {"n": [1, 2]}}):
            self.assertEqual(chattools.propose("t_any", {"v": v})["card"]["args"]["v"], v)
        for v, word in ((["长" * 500] * 20, "太大"), ({"a": {"b": {"c": {"d": {"e": 1}}}}}, "太深")):
            r = chattools.propose("t_any", {"v": v})
            self.assertFalse(r["ok"])
            self.assertIn(word, r["msg"])

    def test_execute_runs_once_with_the_same_arguments(self):
        c = chattools.propose("t_do", {"id": "a1", "text": "你好"})["card"]
        r = chattools.execute("t_do", c["args"], c["sig"], {"extra": {"force": True}})
        self.assertEqual((r["ok"], r["msg"], r["stale"], r["again"]), (True, "办好了", False, None))
        self.assertEqual(self.ran, [({"id": "a1", "text": "你好"}, {"force": True})])

    def test_execute_refuses_when_the_object_is_gone(self):
        c = chattools.propose("t_do", {"id": "a1"})["card"]
        self.state["gone"] = True
        r = chattools.execute("t_do", c["args"], c["sig"])
        self.assertEqual((r["ok"], r["stale"], r["msg"]), (False, True, "这个对象已经不在了"))
        self.assertEqual(self.ran, [])

    def test_execute_refuses_when_what_it_would_do_changed(self):
        c = chattools.propose("t_do", {"id": "a1"})["card"]
        self.state["title"] = "换了一个对象"
        r = chattools.execute("t_do", c["args"], c["sig"])
        self.assertEqual((r["ok"], r["stale"], r["msg"]), (False, True, chattools.CHANGED_MSG))
        self.assertEqual(self.ran, [])

    def test_editable_text_does_not_change_the_signature(self):
        c = chattools.propose("t_do", {"id": "a1", "text": "原来的"})["card"]
        r = chattools.execute("t_do", dict(c["args"], text="使用者改过的"), c["sig"])
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.ran[0][0]["text"], "使用者改过的")

    def test_execute_with_bad_arguments_or_wrong_tool(self):
        c = chattools.propose("t_do", {"id": "a1"})["card"]
        self.assertTrue(chattools.execute("t_do", {"id": ""}, c["sig"])["stale"])
        self.assertFalse(chattools.execute("task_list", {}, c["sig"])["ok"])
        self.assertFalse(chattools.execute("no_such", {}, c["sig"])["ok"])
        self.assertEqual(self.ran, [])

    def test_failure_and_exception_from_the_entry(self):
        c = chattools.propose("t_do", {"id": "a1"})["card"]
        self.state["result"] = {"ok": False, "msg": "入口说不行"}
        r = chattools.execute("t_do", c["args"], c["sig"])
        self.assertEqual((r["ok"], r["stale"], r["msg"]), (False, False, "入口说不行"))
        self.state["result"] = RuntimeError("炸了")
        r = chattools.execute("t_do", c["args"], c["sig"])
        self.assertFalse(r["ok"])
        self.assertNotIn("炸了", r["msg"])
        self.assertIn("核对", r["msg"])

    def test_again_is_passed_back_only_on_failure(self):
        c = chattools.propose("t_do", {"id": "a1"})["card"]
        self.state["result"] = {"ok": False, "msg": "讨论还没结束", "again": {"extra": {"force": True}, "button": "仍然派活"}}
        r = chattools.execute("t_do", c["args"], c["sig"])
        self.assertEqual(r["again"], {"extra": {"force": True}, "button": "仍然派活"})
        self.state["result"] = {"ok": True, "msg": "好了", "again": {"extra": {}}}
        self.assertIsNone(chattools.execute("t_do", c["args"], c["sig"])["again"])

    def test_assist(self):
        r = chattools.assist("t_do", {"id": "a1"})
        self.assertEqual((r["ok"], r["text"], r["note"]), (True, "起草好的一段", "参考了一条"))
        self.assertFalse(chattools.assist("task_list", {})["ok"])
        chattools.register("t_plain", "没有辅助按钮", "", [], lambda a, env: {}, writes=True, preview=lambda a, env: {})
        self.assertIn("没有这个按钮", chattools.assist("t_plain", {})["msg"])
        self.assertEqual(self.ran, [])


class TestConfOpsFeedback(Base):
    def test_conf_list_fields_and_keyword(self):
        conf.define("t.chat.alpha", 3, scope="personal", label="合成设置甲", help="说明里有暗号")
        conf.define("t.chat.beta", {"k": [1, 2]}, scope="project", label="合成设置乙")
        try:
            conf.put("personal", "t.chat.alpha", 5)
            r = chattools.call("conf_list", {"q": "T.CHAT."}, {"max_items": 100})
            self.assertTrue(r["ok"])
            rows = {i["key"]: i for i in r["items"]}
            self.assertEqual(set(rows), {"t.chat.alpha", "t.chat.beta"})
            a = rows["t.chat.alpha"]
            self.assertEqual((a["label"], a["value"], a["default"], a["from"]), ("合成设置甲", "5", "3", "个人"))
            self.assertEqual(rows["t.chat.beta"]["value"], '{"k": [1, 2]}')
            self.assertIn("档案", r["note"])                       # 告诉模型这些设置在哪个页面改
            self.assertEqual(chattools.call("conf_list", {"q": "肯定没有这个词"})["note"], "")
            self.assertEqual([i["key"] for i in chattools.call("conf_list", {"q": "暗号"}, {"max_items": 100})["items"]],
                             ["t.chat.alpha"])
        finally:
            conf._DEFS.pop("t.chat.alpha", None)
            conf._DEFS.pop("t.chat.beta", None)

    def test_op_list_reads_the_catalog(self):
        r = chattools.call("op_list", {"project": P})
        self.assertTrue(r["ok"])
        self.assertTrue(r["items"])                              # 仓库里的样例声明
        self.assertEqual(set(r["items"][0]), {"name", "aliases", "summary", "confirm", "params"})

    def test_feedback_is_noted_and_listed(self):
        self.assertEqual(chattools.call("feedback_list", {})["items"], [])
        r = chattools.call("note_feedback", {"text": "这一块想多显示一列", "where": "成效页"})
        self.assertTrue(r["ok"])
        self.assertIn("记下了", r["note"])
        chattools.call("note_feedback", {"text": "第二条"})
        rows = chattools.call("feedback_list", {})["items"]
        self.assertEqual([i["text"] for i in rows], ["第二条", "这一块想多显示一列"])      # 新的在前
        self.assertEqual([i["where"] for i in rows], ["对话", "成效页"])
        self.assertEqual(len([e for e in oplog.load() if e["ev"] == "feedback"]), 2)

    def test_empty_feedback_is_refused(self):
        self.assertFalse(chattools.call("note_feedback", {"text": "  "})["ok"])
        self.assertEqual(oplog.load(), [])


class TestTasksAndBuilds(Base):
    def setUp(self):
        super().setUp()
        self.tasks = [task("1", "running"), task("2", "review", final={"summary": "改好了两处"}),
                      task("3", "done", project=Q), task("4", "error", error="后台重启"),
                      task("5", "queued", project="没登记的项目")]
        extend.bind(auto_payload=lambda: {"tasks": self.tasks},
                    mine=lambda: {"build": ["grp/job-a"]},
                    snapshot=lambda: {"build_groups": [
                        {"project": P, "jobs": [
                            {"key": "grp/job-a", "job": "job-a", "short_name": "甲包", "status": "failure",
                             "time": "2026-01-05 08:30:00", "number": "12", "by": "我"},
                            {"key": "grp/job-b", "job": "job-b", "status": "success", "time": "2026-01-05 08:00:00", "number": "7"}]},
                        {"project": "没登记的项目", "jobs": [{"key": "x", "job": "x", "status": "failure"}]}]})

    def ids(self, args):
        return [i["id"] for i in chattools.call("task_list", args)["items"]]

    def test_task_list_only_registered_projects(self):
        self.assertEqual(self.ids({}), ["1", "2", "3", "4"])

    def test_task_list_filters(self):
        self.assertEqual(self.ids({"project": Q}), ["3"])
        self.assertEqual(self.ids({"state": "active"}), ["1"])
        self.assertEqual(self.ids({"state": "review"}), ["2"])
        self.assertEqual(self.ids({"state": "error"}), ["4"])
        self.assertEqual(self.ids({"state": "ended"}), ["3"])
        self.assertEqual(self.ids({"state": "ended", "project": P}), [])

    def test_task_rows_use_readable_status(self):
        row = chattools.call("task_list", {"state": "review"})["items"][0]
        self.assertEqual(row, {"id": "2", "title": "任务2", "project": P, "status": "待审核", "created": "2026-01-05 09:00"})

    def test_task_get(self):
        self.tasks[1]["costs"] = [["2026-01-05 09:10:00", 0.25], ["2026-01-05 09:20:00", 0.5], "坏的"]
        self.tasks[1]["rounds"] = [{}, {}]
        row = chattools.call("task_get", {"id": "2"})["items"][0]
        self.assertEqual((row["summary"], row["cost"], row["rounds"], row["source"]), ("改好了两处", 0.75, 2, "需求"))
        self.assertEqual(chattools.call("task_get", {"id": "4"})["items"][0]["summary"], "后台重启")

    def test_task_get_unknown_or_foreign(self):
        for tid in ("999", "5"):                                  # 5 在没登记的项目里
            r = chattools.call("task_get", {"id": tid})
            self.assertTrue(r["ok"])
            self.assertEqual(r["items"], [])
            self.assertIn("没有找到", r["note"])

    def test_build_list(self):
        rows = chattools.call("build_list", {})["items"]
        self.assertEqual([(r["name"], r["status"], r["mine"]) for r in rows], [("甲包", "失败", "是"), ("job-b", "成功", "否")])
        self.assertEqual([r["name"] for r in chattools.call("build_list", {"only": "failed"})["items"]], ["甲包"])
        self.assertEqual(chattools.call("build_list", {"project": Q})["items"], [])

    def test_nothing_bound_gives_empty_lists_not_errors(self):
        extend.unbind("auto_payload", "mine", "snapshot")
        for name in ("task_list", "build_list", "todo_list"):
            r = chattools.call(name, {})
            self.assertTrue(r["ok"], name)
            self.assertEqual(r["items"], [], name)


class TestTodoList(Base):
    """口径表里每条规则一个「算」、一个「不算」。"""

    def setUp(self):
        super().setUp()
        self.tasks, self.reopens, self.desk, self.out, self.inn = [], [], [], [], []
        self.reqs, self.jira, self.mine_req = [], [], []
        extend.bind(auto_payload=lambda: {"tasks": self.tasks},
                    reopen_payload=lambda: {"items": self.reopens},
                    desk_payload=lambda: {"items": self.desk},
                    promises_payload=lambda direction="out": {"open": self.out if direction == "out" else self.inn},
                    mine=lambda: {"req": self.mine_req},
                    snapshot=lambda: {"requirements": self.reqs, "jira": {"mine": self.jira}})

    def todo(self, **args):
        r = chattools.call("todo_list", args, {"now": NOW, "max_items": 100})
        self.assertTrue(r["ok"], r)
        return r["items"]

    def ids(self, **args):
        return [i["id"] for i in self.todo(**args)]

    def test_tasks_awaiting_review_error_count(self):
        self.tasks += [task("a", "awaiting"), task("r", "review"), task("e", "error"),
                       task("x", "running"), task("d", "done"), task("o", "awaiting", project="没登记的项目")]
        got = {i["id"]: i["what"] for i in self.todo(kind="decide")}
        self.assertEqual(got, {"a": "待确认开工", "r": "做完了，待审核", "e": "任务出错"})

    def test_decide_order_follows_the_page(self):
        self.tasks += [task("e", "error"), task("r", "review"), task("a", "awaiting")]
        self.reopens.append({"id": "ro", "state": "pending", "project": P, "summary": "返工"})
        self.assertEqual(self.ids(kind="decide"), ["a", "ro", "r", "e"])

    def test_reopen_pending_counts_started_does_not(self):
        self.reopens += [{"id": "p1", "state": "pending", "project": P, "summary": "返工一"},
                         {"id": "p2", "state": "started", "project": P, "summary": "返工二"},
                         {"id": "p3", "state": "pending", "project": "", "summary": "没有项目"}]
        self.assertEqual(self.ids(kind="decide"), ["p1"])

    def test_desk_confirm_counts_working_does_not(self):
        self.desk += [{"id": "d1", "status": "confirm", "project": P, "title": "桌面一"},
                      {"id": "d2", "status": "working", "project": P, "title": "桌面二"}]
        self.assertEqual(self.ids(kind="decide"), ["d1"])

    def test_promise_due_within_an_hour_counts(self):
        self.out += [{"id": "soon", "what": "给包", "to": "某人", "due": "2026-01-05 10:59:00", "project": P},
                     {"id": "late", "what": "已过期", "to": "某人", "due": "2026-01-05 08:00:00", "project": ""},
                     {"id": "far", "what": "明天", "to": "某人", "due": "2026-01-06 10:00:00", "project": P}]
        self.assertEqual(self.ids(kind="decide"), ["soon", "late"])

    def test_wait_counts_only_when_overdue(self):
        self.inn += [{"id": "over", "what": "配置表", "to": "某人", "due": "2026-01-05 09:59:00", "project": P},
                     {"id": "notyet", "what": "图标", "to": "某人", "due": "2026-01-05 10:30:00", "project": P}]
        self.assertEqual(self.ids(kind="decide"), ["over"])

    def test_requirements_rules(self):
        self.reqs += [req("m1", title="要做的事"), req("m2", show=False), req("m3", handled=True),
                      req("m4", project="没登记的项目"), req("m5"), req("m6", project="")]
        self.mine_req += ["m1", "m2", "m3", "m4", "m6"]          # m5 不是指派给我的
        rows = self.todo(kind="req")
        self.assertEqual([(r["id"], r["title"]) for r in rows], [("m1", "要做的事")])

    def test_requirements_of_one_thing_are_grouped(self):
        self.reqs += [req("m2", root="m1", when="2026-01-05 09:30:00"), req("m1", when="2026-01-05 09:00:00"),
                      req("m9", when="2026-01-05 09:40:00", title="另一件")]
        self.mine_req += ["m1", "m9"]
        rows = self.todo(kind="req")
        self.assertEqual([r["id"] for r in rows], ["m9", "m1"])                    # 最近有动静的在前
        self.assertEqual(rows[1]["when"], "2026-01-05 09:30")
        self.assertEqual(rows[1]["title"], "原文m1")                                # 没有提炼出标题时用原文

    def test_jira_mine_in_registered_projects(self):
        self.jira += [{"key": "K-1", "summary": "修一个问题", "status": "处理中", "mapped_project": P, "updated": "2026-01-05 09:00"},
                      {"key": "K-2", "summary": "别的项目", "status": "处理中", "mapped_project": "没登记的项目"},
                      {"key": "K-3", "summary": "没对上项目", "status": "处理中", "mapped_project": ""}]
        self.assertEqual([(r["id"], r["what"]) for r in self.todo(kind="jira")], [("K-1", "处理中")])

    def test_project_filter_applies_to_every_kind(self):
        self.tasks += [task("a", "awaiting"), task("b", "awaiting", project=Q)]
        self.out += [{"id": "pp", "what": "给包", "to": "某人", "due": "2026-01-05 10:10:00", "project": P},
                     {"id": "pq", "what": "给图", "to": "某人", "due": "2026-01-05 10:10:00", "project": Q},
                     {"id": "pn", "what": "没项目", "to": "某人", "due": "2026-01-05 10:10:00", "project": ""}]
        self.reqs += [req("m1"), req("m2", project=Q)]
        self.mine_req += ["m1", "m2"]
        self.jira += [{"key": "K-1", "summary": "一", "status": "处理中", "mapped_project": P},
                      {"key": "K-2", "summary": "二", "status": "处理中", "mapped_project": Q}]
        self.assertEqual(self.ids(project=Q), ["b", "pq", "m2", "K-2"])
        self.assertEqual(len(self.ids()), 9)

    def test_result_says_what_is_left_out(self):
        self.assertIn("不含商店撞号和工作时间分配", chattools.call("todo_list", {})["note"])
        self.assertEqual(chattools.call("todo_list", {"kind": "jira"})["note"], "")

    def test_long_titles_are_cut(self):
        self.tasks.append(task("a", "awaiting", title="长" * 300))
        self.assertEqual(len(self.todo(kind="decide")[0]["title"]), chattools.TITLE_LEN)
