"""分层配置：登记、取值的优先级、校验、安全底线、保存记流水。"""
import os

from _xenv import DataDirCase
import conf
import oplog
import store


class TestConf(DataDirCase):
    def setUp(self):
        super().setUp()
        self._defs = dict(conf._DEFS)
        conf._DEFS.clear()
        conf.define("t.num", 20, scope="personal", label="阈值", check=lambda v: "" if v > 0 else "要大于 0")
        conf.define("t.team", "a", scope="team", label="团队项")
        conf.define("t.proj", False, scope="project", label="项目项")
        conf.define("t.mode", "confirm", scope="project", kind="choice", choices=["confirm", "auto"], label="档位")
        conf.define("t.deny", ["x"], scope="project", label="禁止清单",
                    floor=lambda default, v: set(default) <= set(v))

    def tearDown(self):
        conf._DEFS.clear()
        conf._DEFS.update(self._defs)
        super().tearDown()

    def test_undefined_key_cannot_be_read_or_saved(self):
        with self.assertRaises(KeyError):
            conf.get("no.such")
        ok, msg = conf.put("personal", "no.such", 1)
        self.assertFalse(ok)
        self.assertIn("没有这个配置项", msg)

    def test_default_then_layers_override_in_order(self):
        self.assertEqual((conf.get("t.proj", "P"), conf.source("t.proj", "P")), (False, "default"))
        self.assertEqual(conf.put("team", "t.proj", True), (True, "已保存"))
        self.assertEqual(conf.source("t.proj", "P"), "team")
        conf.put("personal", "t.proj", False)
        self.assertEqual((conf.get("t.proj", "P"), conf.source("t.proj", "P")), (False, "personal"))
        conf.put("project", "t.proj", True, project="P")
        self.assertEqual((conf.get("t.proj", "P"), conf.source("t.proj", "P")), (True, "project"))
        self.assertEqual(conf.get("t.proj", "Q"), False)            # 别的项目不受影响
        self.assertEqual(conf.get("t.proj", "P", task={"overrides": {"t.proj": False}}), False)
        self.assertEqual(conf.source("t.proj", "P", task={"overrides": {"t.proj": False}}), "task")

    def test_scope_limits_where_a_key_can_be_set(self):
        ok, msg = conf.put("personal", "t.team", "b")
        self.assertFalse(ok)
        self.assertIn("不能在个人层设置", msg)
        ok, msg = conf.put("project", "t.num", 5, project="P")
        self.assertFalse(ok)
        self.assertTrue(conf.put("team", "t.team", "b")[0])
        ok, msg = conf.put("project", "t.proj", True)
        self.assertFalse(ok)
        self.assertIn("哪个项目", msg)

    def test_task_override_only_applies_to_project_scope_keys(self):
        self.assertEqual(conf.get("t.num", task={"overrides": {"t.num": 99}}), 20)

    def test_validation_reports_reason_and_saves_nothing(self):
        for value, part in ((0, "要大于 0"), ("x", "要填整数"), (True, "要填整数")):
            ok, msg = conf.put("personal", "t.num", value)
            self.assertFalse(ok, value)
            self.assertIn(part, msg)
        self.assertFalse(os.path.exists(store.path("conf", "personal.json")))
        ok, msg = conf.put("personal", "t.mode", "always")
        self.assertIn("只能是：confirm、auto", msg)

    def test_floor_can_only_tighten(self):
        ok, msg = conf.put("project", "t.deny", [], project="P")
        self.assertFalse(ok)
        self.assertIn("安全底线", msg)
        self.assertTrue(conf.put("project", "t.deny", ["x", "y"], project="P")[0])
        self.assertEqual(conf.get("t.deny", "P"), ["x", "y"])
        # 文件被手工改成更宽的值：取值时忽略这一层
        store.save_json(store.path("conf", "personal.json"), {"values": {"t.deny": []}})
        conf._cache.clear()
        self.assertEqual(conf.get("t.deny"), ["x"])
        self.assertEqual(conf.source("t.deny"), "default")

    def test_bad_value_in_file_is_ignored_not_fatal(self):
        store.save_json(store.path("conf", "personal.json"), {"values": {"t.num": "二十", "t.proj": "yes"}})
        self.assertEqual(conf.get("t.num"), 20)
        store.save_json(store.path("conf", "personal.json"), ["不是字典"])
        conf._cache.clear()
        self.assertEqual(conf.get("t.num"), 20)

    def test_change_takes_effect_without_restart_and_reset_falls_back(self):
        conf.put("personal", "t.num", 5)
        self.assertEqual(conf.get("t.num"), 5)
        conf.put("personal", "t.num", 7)
        self.assertEqual(conf.get("t.num"), 7)
        self.assertEqual(conf.reset("personal", "t.num"), (True, "已恢复"))
        self.assertEqual((conf.get("t.num"), conf.source("t.num")), (20, "default"))

    def test_every_change_is_logged_with_from_and_to(self):
        conf.put("personal", "t.num", 5)
        conf.put("project", "t.proj", True, project="P")
        conf.reset("personal", "t.num")
        conf.put("personal", "t.num", -1)            # 没通过校验的不记
        logged = [e for e in oplog.load() if e["ev"] == "config"]
        self.assertEqual([(e["args"]["key"], e["args"]["scope"], e["args"].get("from"), e["args"].get("to")) for e in logged],
                         [("t.num", "personal", 20, 5), ("t.proj", "project", False, True), ("t.num", "personal", 5, 20)])
        self.assertEqual(logged[1]["project"], "P")

    def test_returned_values_are_copies(self):
        conf.get("t.deny").append("改了")
        self.assertEqual(conf.get("t.deny"), ["x"])

    def test_describe_lists_every_item_with_source(self):
        conf.put("project", "t.mode", "auto", project="P")
        rows = {r["key"]: r for r in conf.describe("P")}
        self.assertEqual(sorted(rows), ["t.deny", "t.mode", "t.num", "t.proj", "t.team"])
        self.assertEqual((rows["t.mode"]["value"], rows["t.mode"]["source"], rows["t.mode"]["choices"]),
                         ("auto", "project", ["confirm", "auto"]))
        self.assertEqual((rows["t.num"]["value"], rows["t.num"]["source_name"]), (20, "内置默认"))
        self.assertTrue(rows["t.deny"]["floor"])
        self.assertEqual(conf.project_values("P"), {"t.mode": "auto"})

    def test_project_file_keeps_original_name(self):
        conf.put("project", "t.proj", True, project="A/B")
        data = store.load_json(store.path("conf", "projects", "A_B.json"), {})
        self.assertEqual(data["name"], "A/B")
        self.assertEqual(conf.get("t.proj", "A/B"), True)

    def test_define_rejects_bad_default_and_bad_scope(self):
        with self.assertRaises(ValueError):
            conf.define("t.bad", "x", kind="int")
        with self.assertRaises(ValueError):
            conf.define("t.bad", 1, scope="global")
        with self.assertRaises(ValueError):
            conf.define("t.bad", "a", kind="choice")


class TestProblem(TestConf):
    """只检查不保存：和保存用同一套检查，给出同样的原因。"""

    CASES = [("personal", "no.such", 1, None), ("nowhere", "t.num", 1, None), ("personal", "t.team", "b", None),
             ("project", "t.proj", True, None), ("project", "t.proj", True, "  "), ("personal", "t.num", "多", None),
             ("personal", "t.num", True, None), ("personal", "t.num", 0, None), ("project", "t.mode", "nope", "P"),
             ("project", "t.deny", [], "P"), ("project", "t.deny", ["y"], "P")]

    def test_same_reason_as_put_and_nothing_is_saved(self):
        for scope, key, value, project in self.CASES:
            why = conf.problem(scope, key, value, project)
            self.assertTrue(why, (scope, key, value))
            self.assertEqual(conf.put(scope, key, value, project), (False, why), (scope, key, value))
        self.assertFalse(os.path.isdir(store.path("conf")))
        self.assertEqual(oplog.load(), [])

    def test_good_value_gives_empty_and_is_not_saved(self):
        for scope, key, value, project in (("personal", "t.num", 5, None), ("team", "t.team", "b", None),
                                           ("project", "t.mode", "auto", "P"), ("project", "t.deny", ["x", "y"], "P")):
            self.assertEqual(conf.problem(scope, key, value, project), "", (scope, key))
        self.assertEqual(conf.get("t.num"), 20)
        self.assertFalse(os.path.isdir(store.path("conf")))
