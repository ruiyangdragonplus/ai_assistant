"""消息归属接到研判循环、总数据接口、日报和设置上之后的行为。
临时数据目录、只挂 Handler（不启动后台线程）、合成数据，不调用模型，不访问外部服务。"""
import contextlib
import http.server
import importlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "dashboard")))


def _http_json(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as ex:
        raw = ex.read().decode("utf-8")
        return ex.code, json.loads(raw) if raw else {}


def ago(minutes):
    return (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def event(mid, minutes_ago, **kw):
    e = {"message_id": mid, "kind": "all-group", "chat": "某个群", "sender": "小李", "content": "帮忙处理一下 " + mid,
         "mentioned": False, "conversation_id": "conv-" + mid, "create_time": ago(minutes_ago)}
    e.update(kw)
    return e


# 一条在已登记项目里，三条不在（别的已知项目 / 单聊认不出项目 / 群聊认不出项目），一条判为不需要处理
EVENTS = [event("mine", 5), event("other", 4), event("direct", 3, kind="all-direct", chat="小张", sender="小张"),
          event("unknown", 2), event("vetoed", 1)]
VERDICTS = {
    "mine": {"is_req": True, "confidence": 0.95, "title": "改首页文字", "project": "DemoProj"},
    "other": {"is_req": True, "confidence": 0.95, "title": "别的项目的事", "project": "OtherProj"},
    "direct": {"is_req": True, "confidence": 0.95, "title": "单聊里问的事", "project": ""},
    "unknown": {"is_req": True, "confidence": 0.95, "title": "认不出项目的事", "project": ""},
    "vetoed": {"is_req": False, "confidence": 0.95, "title": "", "project": "OtherProj"},
}
MY_PROJECTS = [{"name": "DemoProj", "jira": "DEMO", "aliases": ["demoproj"], "repos": []}]
TEAM_TEMPLATE = {"projects": [{"name": "OtherProj", "jira": "", "aliases": ["otherproj"]}]}     # 团队里有、但我没登记的项目


class ApiBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._old_data_dir = os.environ.get("CSM_ASSISTANT_DATA")
        os.environ["CSM_ASSISTANT_DATA"] = os.path.join(cls.tmp.name, "data")
        import server as srv_mod
        cls.srv = importlib.reload(srv_mod)
        import autorun
        import refine
        cls.autorun, cls.refine = autorun, refine
        cls.patches = [
            mock.patch.dict(cls.srv.CFG, {"projects": MY_PROJECTS}),
            mock.patch.object(cls.srv, "_load_template_config", return_value=TEAM_TEMPLATE),
            mock.patch.dict(refine.verdicts, VERDICTS, clear=True),
            mock.patch.object(cls.srv.jenkins, "probe_permissions", return_value={"mode": "readonly"}),   # 不探测外部服务
            mock.patch.object(cls.srv.extras, "probe_devices", return_value={}),                          # 不找真机
            mock.patch.object(refine, "learn"),                 # 纠正判定会在后台触发一次学习，测试里不跑
            mock.patch.object(autorun, "save"),                 # 引擎状态不落盘
            mock.patch.object(autorun, "ledger"),
        ]
        for p in cls.patches:
            p.start()
        os.makedirs(os.path.dirname(cls.srv.EVENTS), exist_ok=True)
        with open(cls.srv.EVENTS, "w", encoding="utf-8") as f:
            for e in EVENTS:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), cls.srv.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for p in reversed(cls.patches):
            p.stop()
        if cls._old_data_dir is None:
            os.environ.pop("CSM_ASSISTANT_DATA", None)
        else:
            os.environ["CSM_ASSISTANT_DATA"] = cls._old_data_dir
        cls.tmp.cleanup()

    def setUp(self):
        self.srv.save_json(self.srv.STATE, {"handled": {}})       # 每个测试从干净的处理状态开始
        self.srv.collect_messages()
        self.switch(False)

    def switch(self, on):
        p = mock.patch.dict(self.autorun.S["settings"], {"keep_unassigned": on})
        p.start()
        self.addCleanup(p.stop)

    def get_data(self):
        code, body = _http_json(f"{self.base}/api/data")
        self.assertEqual(code, 200)
        return body

    def unassigned_ids(self):
        return [i["message_id"] for i in self.get_data()["unassigned"]["items"]]


class TestDataEndpoint(ApiBase):
    def test_synthetic_data_is_loaded_as_expected(self):
        """先确认合成数据确实是「一条在我的项目里、三条不在」，后面的断言才有意义"""
        by_id = {r["message_id"]: r for r in self.srv.data["requirements"]}
        self.assertEqual({k for k, r in by_id.items() if r["show"]}, {"mine", "other", "direct", "unknown"})
        self.assertEqual(by_id["mine"]["project"], "DemoProj")
        self.assertEqual(by_id["other"]["project"], "OtherProj")
        self.assertEqual(by_id["direct"]["project"], "")
        self.assertEqual(self.srv.my_projects(), ["DemoProj"])

    def test_switch_off_only_adds_an_empty_key(self):
        d = self.get_data()
        self.assertEqual(d["unassigned"], {"enabled": False, "items": [], "by_project": {}})
        self.assertEqual([r["message_id"] for r in d["requirements"]], ["mine"])

    def test_switch_on_lists_the_filtered_messages_and_leaves_other_keys_alone(self):
        off = self.get_data()
        self.switch(True)
        on = self.get_data()
        un = on["unassigned"]
        self.assertTrue(un["enabled"])
        self.assertEqual([(i["message_id"], i["tag"], i["project"]) for i in un["items"]],
                         [("direct", "direct", ""), ("unknown", "unknown", ""), ("other", "unregistered", "OtherProj")])
        self.assertEqual(un["items"][0]["title"], "单聊里问的事")
        self.assertEqual(un["by_project"], {"OtherProj": 1})
        for key in ("requirements", "mine", "my_projects", "jira", "build_groups", "promises", "waits", "reopens"):
            self.assertEqual(on[key], off[key], f"打开开关不应该改变 {key}")

    def test_settings_endpoint_toggles_it_immediately_and_logs_it(self):
        self.autorun.ledger.reset_mock()
        code, body = _http_json(f"{self.base}/api/auto/settings", "POST", {"patch": {"keep_unassigned": 1}})
        self.assertEqual(code, 200)
        self.assertIs(body["settings"]["keep_unassigned"], True)          # 存成布尔值
        self.assertTrue(self.get_data()["unassigned"]["enabled"])           # 不用重启
        logged = [c.args for c in self.autorun.ledger.call_args_list if c.args[1] == "settings"]
        self.assertEqual(len(logged), 1)
        self.assertIn("keep_unassigned", logged[0][3])                      # 改动进了流水
        _http_json(f"{self.base}/api/auto/settings", "POST", {"patch": {"keep_unassigned": False}})
        self.assertFalse(self.get_data()["unassigned"]["enabled"])


class TestExistingActionsOnUnassigned(ApiBase):
    def test_detail(self):
        code, body = _http_json(f"{self.base}/api/req/detail?id=other")
        self.assertEqual(code, 200)
        self.assertEqual(body["item"]["message_id"], "other")
        self.assertEqual(body["item"]["project"], "OtherProj")

    def test_mark_handled_removes_it_from_the_group(self):
        self.switch(True)
        self.assertIn("other", self.unassigned_ids())
        code, _ = _http_json(f"{self.base}/api/handled", "POST", {"ids": ["other"], "done": True})
        self.assertEqual(code, 200)
        self.assertEqual(self.unassigned_ids(), ["direct", "unknown"])

    def test_not_mine_removes_it_from_the_group(self):
        self.switch(True)
        code, _ = _http_json(f"{self.base}/api/req_override", "POST", {"id": "unknown", "value": False})
        self.assertEqual(code, 200)
        self.assertEqual(self.unassigned_ids(), ["direct", "other"])


class StopLoop(Exception):
    pass


class _Clock:
    """只把 sleep 换掉的 time 模块替身。研判循环每轮末尾 sleep 一次：放行 rounds 次，再 sleep 就抛异常让循环停下"""

    def __init__(self, rounds):
        self.left = rounds

    def sleep(self, _seconds):
        self.left -= 1
        if self.left < 0:
            raise StopLoop()

    def __getattr__(self, name):
        return getattr(time, name)


class TestRefineLoop(unittest.TestCase):
    """研判循环里「不是我的项目」那个分支。循环第一轮只建基线不提醒，所以让它空转一轮，第二轮才来新消息"""

    def setUp(self):
        import autorun
        import refine
        self.autorun, self.refine = autorun, refine

    def run_loop(self, ai_verdict, keep):
        refine = self.refine
        e = event("n1", 0)
        rounds = iter([([], {}), ([e], {"n1": []})])
        answer = (True, json.dumps([{"id": "n1", **ai_verdict}], ensure_ascii=False), None, 0)
        with contextlib.ExitStack() as st:          # 替身太多，超过 with 语句的嵌套上限，所以用 ExitStack
            st.enter_context(mock.patch.dict(self.autorun.S["settings"], {"keep_unassigned": keep}))
            st.enter_context(mock.patch.dict(refine.verdicts, {}, clear=True))
            st.enter_context(mock.patch.dict(refine.status, {}))
            for name, value in (("load", mock.Mock()), ("set_me", mock.Mock()), ("learn", mock.Mock()), ("save", mock.Mock()),
                                ("describe_images", mock.Mock()), ("_whoami", mock.Mock(return_value="小王")),
                                ("candidates", mock.Mock(side_effect=lambda: next(rounds, ([e], {"n1": []})))),
                                ("build_prompt", mock.Mock(return_value="提示词")), ("open_reqs", mock.Mock(return_value=[])),
                                ("consolidate", mock.Mock(return_value=False)),
                                ("PROJECTS", lambda: ["DemoProj"]), ("PROJECT_OF", lambda *a: ""),
                                ("time", _Clock(rounds=1))):
                st.enter_context(mock.patch.object(refine, name, value))
            st.enter_context(mock.patch.object(refine.learning, "rule_for", return_value=None))
            st.enter_context(mock.patch.object(refine.workprofile, "confirmed", return_value=True))
            st.enter_context(mock.patch.object(refine.agent, "call_claude", return_value=answer))
            notify_req = st.enter_context(mock.patch.object(refine, "notify_req"))
            notify_update = st.enter_context(mock.patch.object(refine, "notify_update"))
            with self.assertRaises(StopLoop):
                refine.loop()
            self.assertNotEqual(refine.status.get("state"), "error", refine.status.get("msg"))
            self.assertIn("n1", refine.verdicts)                     # 确实研判过了
        return notify_req, notify_update

    def test_switch_off_unregistered_project_is_not_notified(self):
        notify_req, notify_update = self.run_loop({"is_req": True, "title": "别的项目的事", "project": "OtherProj"}, keep=False)
        notify_req.assert_not_called()
        notify_update.assert_not_called()

    def test_switch_on_it_is_notified_once_with_the_prefix(self):
        notify_req, _ = self.run_loop({"is_req": True, "title": "别的项目的事", "project": "OtherProj"}, keep=True)
        self.assertEqual(notify_req.call_count, 1)
        e, v = notify_req.call_args.args
        self.assertEqual(e["message_id"], "n1")
        self.assertEqual(v["title"], "【未归属】别的项目的事")

    def test_switch_on_unknown_project_is_notified_too(self):
        notify_req, _ = self.run_loop({"is_req": True, "title": "认不出项目的事", "project": ""}, keep=True)
        self.assertEqual(notify_req.call_args.args[1]["title"], "【未归属】认不出项目的事")

    def test_switch_on_non_request_is_still_dropped(self):
        notify_req, notify_update = self.run_loop({"is_req": False, "project": "OtherProj"}, keep=True)
        notify_req.assert_not_called()
        notify_update.assert_not_called()

    def test_my_project_is_notified_without_prefix_either_way(self):
        for keep in (False, True):
            notify_req, _ = self.run_loop({"is_req": True, "title": "改首页文字", "project": "DemoProj"}, keep=keep)
            self.assertEqual(notify_req.call_args.args[1]["title"], "改首页文字")

    def test_stored_verdict_keeps_the_plain_title(self):
        """前缀只加在提醒用的副本上，存下来的研判结果不带前缀（面板自己有分组和标签）"""
        refine = self.refine
        seen = {}
        orig = refine.attribution.notify_view

        def spy(v):
            seen["stored"] = dict(v)
            return orig(v)
        with mock.patch.object(refine.attribution, "notify_view", side_effect=spy):
            self.run_loop({"is_req": True, "title": "别的项目的事", "project": "OtherProj"}, keep=True)
        self.assertEqual(seen["stored"]["title"], "别的项目的事")


class TestJudgePromptHint(unittest.TestCase):
    def build(self, keep):
        import autorun
        import refine
        e = event("p1", 0, kind="all-direct", chat="小张", sender="小张")
        with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": keep}), \
                mock.patch.object(refine, "hint_lines", return_value=""), mock.patch.object(refine, "reskin_hint", return_value=""), \
                mock.patch.object(refine, "_me", ["小王"]):
            return refine.build_prompt([e], {}, [], profile="程序"), refine.attribution.judge_hint("小王")

    def test_switch_off_prompt_has_no_hint(self):
        prompt, hint = self.build(False)
        self.assertEqual(hint, "")
        self.assertNotIn("单聊里对方直接向", prompt)

    def test_switch_on_hint_sits_in_the_judging_section(self):
        prompt, hint = self.build(True)
        self.assertEqual(prompt.count(hint), 1)
        judging = prompt[prompt.index("\n判定：\n"):prompt.index("只输出一个 JSON 数组")]
        self.assertIn(hint + "- 是需求：", judging)

    def test_only_difference_between_on_and_off_is_the_hint(self):
        off, _ = self.build(False)
        on, hint = self.build(True)
        head = lambda prompt: prompt.split("消息列表：")[0]          # 消息列表里的资料块编号每次不同，只比它前面的说明部分
        self.assertEqual(head(on).replace(hint, ""), head(off))
        self.assertNotIn(hint, on.split("消息列表：")[1])


class TestDigest(unittest.TestCase):
    def digest(self, kind, keep):
        import autorun
        import extras
        reqs = [{"message_id": "a", "show": True, "handled": None, "project": "OtherProj", "kind": "all-group", "when": ago(3)},
                {"message_id": "b", "show": True, "handled": None, "project": "", "kind": "all-direct", "when": ago(2)},
                {"message_id": "c", "show": True, "handled": None, "project": "DemoProj", "kind": "all-group", "when": ago(1)}]
        with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": keep}):
            return extras.build_digest(kind, {"requirements": reqs}, {"tasks": []}, [], [], [], {}, {}, allowed_projects=["DemoProj"])

    def test_switch_off_digests_do_not_mention_it(self):
        for kind in ("morning", "evening"):
            self.assertNotIn("未归属", self.digest(kind, False))

    def test_switch_on_digests_get_one_line(self):
        for kind in ("morning", "evening"):
            text = self.digest(kind, True)
            self.assertEqual(text.count("未归属：2 条"), 1, kind)

    def test_only_difference_between_on_and_off_is_that_line(self):
        for kind in ("morning", "evening"):
            on = [l for l in self.digest(kind, True).splitlines()[1:] if "未归属" not in l]
            off = self.digest(kind, False).splitlines()[1:]          # 第一行带时间，不比
            self.assertEqual(on, off, kind)


class TestSettingDefault(unittest.TestCase):
    def test_new_switch_defaults_to_off(self):
        import autorun
        self.assertIs(autorun.DEFAULT_SETTINGS["keep_unassigned"], False)


class TestNoAutoDispatch(unittest.TestCase):
    def test_unassigned_requests_are_never_queued_for_auto_dispatch(self):
        """自动派活只认白名单里的项目。未登记或认不出项目的需求，不管开关开没开，都不会进等待队列"""
        import autorun
        groups = {"other": [{"message_id": "other", "project": "OtherProj", "ai": {"title": "x"}, "chat": "群"}],
                  "unknown": [{"message_id": "unknown", "project": "", "ai": {"title": "y"}, "chat": "群"}]}
        builder = mock.Mock()
        for allow in ({"DemoProj"}, set()):
            with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": True}), \
                    mock.patch.dict(autorun.S["baseline"], {"auto_req": []}), mock.patch.dict(autorun.S["waiting"], {}, clear=True), \
                    mock.patch.object(autorun, "save"), mock.patch.object(autorun, "ledger"):
                autorun.pick(groups, "auto_req", "req", allow, builder, wait=True)
                self.assertEqual(autorun.S["waiting"], {})
        builder.assert_not_called()


if __name__ == "__main__":
    unittest.main()
