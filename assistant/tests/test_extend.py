"""扩展点：路由、前端脚本的提供、循环和启动函数、没绑定的上下文。"""
import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from _xenv import DataDirCase
import extend


class FakeHandler:
    def __init__(self):
        self.sent = None

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        self.sent = (code, body, ctype)


class TestRoutes(DataDirCase):
    def setUp(self):
        super().setUp()
        self._routes = dict(extend.ROUTES)

    def tearDown(self):
        extend.ROUTES.clear()
        extend.ROUTES.update(self._routes)
        super().tearDown()

    def test_only_x_paths_are_handled(self):
        for p, want in (("/api/x/stats/week", True), ("/x/boot.js", True), ("/api/data", False), ("/", False),
                        ("/api/auto/apply", False), ("/xyz", False), ("/api/xtra", False)):
            self.assertEqual(extend.handles(p), want, p)

    def test_route_must_live_under_api_x(self):
        with self.assertRaises(ValueError):
            extend.route("GET", "/api/data")(lambda q, b: (200, {}))

    def test_dispatch_calls_handler_and_returns_json(self):
        extend.route("POST", "/api/x/t/echo")(lambda q, b: (201, {"ok": True, "got": b, "名字": "值"}))
        h = FakeHandler()
        extend.dispatch(h, "POST", "/api/x/t/echo", {}, {"a": 1})
        self.assertEqual(h.sent[0], 201)
        self.assertEqual(json.loads(h.sent[1]), {"ok": True, "got": {"a": 1}, "名字": "值"})
        self.assertIn("值", h.sent[1])                     # 中文不转成 \\u 序列

    def test_unknown_route_is_404_and_wrong_method_too(self):
        extend.route("GET", "/api/x/t/only-get")(lambda q, b: (200, {"ok": True}))
        self.assertEqual(extend.call("GET", "/api/x/t/nope")[0], 404)
        self.assertEqual(extend.call("POST", "/api/x/t/only-get")[0], 404)

    def test_handler_exception_becomes_500_and_is_recorded(self):
        def boom(q, b):
            raise RuntimeError("炸了")
        extend.route("GET", "/api/x/t/boom")(boom)
        code, obj = extend.call("GET", "/api/x/t/boom")
        self.assertEqual((code, obj["ok"]), (500, False))
        self.assertIn("炸了", obj["msg"])
        self.assertTrue(any("boom" in e["where"] for e in extend.ERRORS))

    def test_health_lists_routes(self):
        code, obj = extend.call("GET", "/api/x/health")
        self.assertEqual(code, 200)
        self.assertIn("GET /api/x/health", obj["routes"])


class TestStatic(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="csm-x-static-")
        for name, body in (("boot.js", "// js"), ("x.css", "/* css */"), ("secret.json", "{}"), (".hidden.js", "x")):
            with open(os.path.join(self.dir, name), "w", encoding="utf-8") as f:
                f.write(body)
        self.patch = mock.patch.object(extend, "STATIC_DIR", self.dir)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_serves_js_and_css_with_types(self):
        self.assertEqual(extend.static("/x/boot.js"), (b"// js", "application/javascript; charset=utf-8"))
        self.assertEqual(extend.static("/x/x.css")[1], "text/css; charset=utf-8")

    def test_refuses_everything_else(self):
        for p in ("/x/secret.json", "/x/.hidden.js", "/x/../extend.py", "/x/..%2Fextend.py", "/x/sub/boot.js",
                  "/x/sub\\boot.js", "/x/", "/x/nope.js", "/x/boot.js/..", "/x/boot.JS.bak"):
            self.assertIsNone(extend.static(p), p)

    def test_dispatch_static_get_only(self):
        h = FakeHandler()
        extend.dispatch(h, "GET", "/x/boot.js")
        self.assertEqual((h.sent[0], h.sent[1]), (200, b"// js"))
        extend.dispatch(h, "POST", "/x/boot.js")
        self.assertEqual(h.sent[0], 404)
        extend.dispatch(h, "GET", "/x/secret.json")
        self.assertEqual(h.sent[0], 404)


class TestCtxAndLifecycle(unittest.TestCase):
    def test_unbound_ctx_function_returns_none(self):
        self.assertIsNone(extend.CTX.no_such_thing(1, a=2))
        self.assertFalse(extend.CTX.has("no_such_thing"))

    def test_bind_and_unbind(self):
        extend.bind(t_probe=lambda x: x * 2, t_none=None)
        try:
            self.assertEqual(extend.CTX.t_probe(4), 8)
            self.assertFalse(extend.CTX.has("t_none"))
        finally:
            extend.unbind("t_probe")
        self.assertIsNone(extend.CTX.t_probe(4))

    def test_broken_feature_module_does_not_stop_others(self):
        with mock.patch.object(extend, "FEATURES", ["no_such_module_xyz", "stats_api"]), \
                mock.patch.object(extend, "_loaded", False):
            extend.load()
        self.assertTrue(any(e["where"] == "load:no_such_module_xyz" for e in extend.ERRORS))
        self.assertIn(("GET", "/api/x/stats/week"), extend.ROUTES)

    def test_loop_runner_survives_exceptions(self):
        calls, done = [], threading.Event()

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("第一次失败")
            done.set()
            raise SystemExit      # 让线程结束，测试不留后台线程
        with mock.patch("traceback.print_exc"):
            th = threading.Thread(target=extend._run_loop, args=("t", 0.01, flaky), daemon=True)
            th.start()
            self.assertTrue(done.wait(5))
            th.join(5)
        self.assertGreaterEqual(len(calls), 2)
        self.assertTrue(any(e["where"] == "loop:t" for e in extend.ERRORS))


class TestServerWiring(unittest.TestCase):
    """server.py 和 index.html 上的接线只有这几处，少了或多了都要知道。"""

    def _read(self, name):
        with open(os.path.join(extend.HERE, name), encoding="utf-8") as f:
            return f.read()

    def test_server_hooks(self):
        src = self._read("server.py")
        self.assertEqual(src.count("import extend\n"), 1)
        self.assertEqual(src.count("extend.handles(path_only)"), 2)
        self.assertEqual(src.count("extend.dispatch(self, "), 2)
        self.assertEqual(src.count("extend.bind("), 1)
        self.assertEqual(src.count("extend.start()"), 1)
        self.assertLess(src.index("extend.bind("), src.index("def main():"))

    def test_index_loads_boot_script_once_after_shell(self):
        src = self._read("index.html")
        self.assertEqual(src.count('<script src="/x/boot.js"></script>'), 1)
        self.assertLess(src.index('<script src="/csm-shell.js"></script>'), src.index('<script src="/x/boot.js"></script>'))

    def test_autorun_is_untouched_by_the_bridge(self):
        src = self._read("autorun.py")
        for word in ("import extend", "import oplog", "oplog_bridge", "oplog."):
            self.assertFalse(word in src, word + " 出现在 autorun.py 里")
