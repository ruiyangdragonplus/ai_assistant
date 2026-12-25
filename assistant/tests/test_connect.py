"""来源接入：登记表、扫描结果的存取、状态缓存，以及构建系统这一种。对构建系统的请求全部是假的函数。"""
import os
import urllib.parse
from unittest import mock

from _xenv import DataDirCase
import conf
import connect
import connect_jenkins
import extend
import store

BASE = "https://ci.example.test/ci"


def api(path, tree):
    """假的构建系统按这个地址认：某个文件夹的读接口"""
    url = BASE + "".join("/job/" + urllib.parse.quote(s, safe="") for s in path.split("/") if s)
    return url + "/api/json?tree=" + urllib.parse.quote(tree, safe="[],")


def folder(name):
    return {"name": name, "_class": "com.example.hudson.plugins.folder.Folder"}


def job(name, params=None, last=None):
    out = {"name": name, "_class": "org.example.workflow.job.WorkflowJob"}
    if params is not None:
        out["property"] = [{"_class": "x"}, {"parameterDefinitions": params}]
    if last is not None:
        out["lastBuild"] = last
    return out


class FakeCI:
    """按文件夹路径给出这一层的内容；记下每次请求的地址。fail 里的路径取不到。"""

    def __init__(self, tree=None):
        self.tree, self.urls, self.fail = tree or {}, [], set()

    def __call__(self, url):
        self.urls.append(url)
        for path, jobs in self.tree.items():
            for t in (connect_jenkins.TREE_SCAN, connect_jenkins.TREE_STATE):
                if url == api(path, t):
                    if path in self.fail:
                        raise TimeoutError("假装超时")
                    return {"jobs": jobs}
        raise LookupError("假的构建系统里没有这个地址：" + url)

    def deps(self):
        return {"jenkins_get": self, "jenkins_base": BASE}


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self._deps = dict(connect.DEPS)
        connect._state_cache.clear()
        conf.put("personal", "connect.enabled", True)

    def tearDown(self):
        connect.DEPS.clear()
        connect.DEPS.update(self._deps)
        connect._state_cache.clear()
        super().tearDown()


class TestRegistry(Base):
    def setUp(self):
        super().setUp()
        self._sources = dict(connect.SOURCES)
        self.calls = []

        def scan(scope, limits, deps):
            self.calls.append(("scan", scope, dict(limits)))
            return {"ok": True, "scope": {"folders": ["a"]}, "objects": [{"id": "o1", "name": "甲", "path": "a", "url": "u", "params": []}],
                    "truncated": "", "notes": []}

        def state(objects, limits, deps):
            self.calls.append(("state", [o["id"] for o in objects]))
            return {o["id"]: {"result": "success"} for o in objects}

        connect.register("fake", "合成来源", scan, state, lambda: [], scope_help="合成的范围",
                         origin=lambda deps: "https://fake.example.test", ready=lambda deps: (True, ""))

    def tearDown(self):
        connect.SOURCES.clear()
        connect.SOURCES.update(self._sources)
        super().tearDown()

    def test_off_by_default_and_nothing_is_called(self):
        conf.reset("personal", "connect.enabled")
        self.assertFalse(connect.enabled())
        self.assertEqual(connect.scan("fake", {}), {"ok": False, "msg": connect.OFF_MSG, "scan": None})
        r = connect.state("fake", [{"id": "o1"}])
        self.assertEqual((r["ok"], r["msg"], r["states"]), (False, connect.OFF_MSG, {}))
        self.assertEqual(self.calls, [])

    def test_unknown_kind(self):
        self.assertIn("不认识的来源", connect.scan("nope", {})["msg"])
        self.assertIn("不认识的来源", connect.state("nope", [])["msg"])
        self.assertEqual(connect.origin("nope"), "")

    def test_scan_is_saved_and_limits_come_from_config(self):
        conf.put("personal", "connect.scan_max_objects", 33)
        r = connect.scan("fake", {"folders": ["a"]})
        self.assertTrue(r["ok"], r)
        s = r["scan"]
        self.assertEqual((s["kind"], s["scope"], len(s["objects"]), s["truncated"]), ("fake", {"folders": ["a"]}, 1, ""))
        self.assertEqual(connect.get_scan(s["id"])["objects"][0]["name"], "甲")
        lim = self.calls[0][2]
        self.assertEqual((lim["max_objects"], lim["max_depth"], lim["max_requests"], lim["timeout"]), (33, 4, 50, 15))

    def test_only_recent_scans_are_kept(self):
        keep, connect.KEEP = connect.KEEP, 3
        try:
            ids = [connect.scan("fake", {}, now=1767578400 + i * 60)["scan"]["id"] for i in range(5)]
        finally:
            connect.KEEP = keep
        self.assertEqual([bool(connect.get_scan(i)) for i in ids], [False, False, True, True, True])

    def test_get_scan_rejects_bad_ids(self):
        for bad in ("", "../x", "s1", None, 5):
            self.assertIsNone(connect.get_scan(bad))

    def test_source_error_does_not_escape(self):
        connect.SOURCES["fake"]["scan"] = lambda scope, limits, deps: 1 / 0
        before = len(extend.ERRORS)
        r = connect.scan("fake", {})
        self.assertFalse(r["ok"])
        self.assertNotIn("division", r["msg"])
        self.assertEqual(len(extend.ERRORS), before + 1)

    def test_state_is_cached_for_a_while(self):
        objs = [{"id": "o1"}, {"id": "o2"}]
        a = connect.state("fake", objs, now=1000)
        self.assertEqual((a["ok"], a["states"], a["ts"]), (True, {"o1": {"result": "success"}, "o2": {"result": "success"}}, 1000))
        connect.state("fake", objs + [{"id": "o3"}], now=1010)                 # 缓存里有的不再取
        connect.state("fake", objs, now=1010, force=True)                      # 手动刷新：都重新取
        connect.state("fake", objs, now=1031)                                  # 过了缓存时间
        self.assertEqual([c[1] for c in self.calls], [["o1", "o2"], ["o3"], ["o1", "o2"], ["o1", "o2"]])

    def test_sources_api(self):
        code, r = extend.call("GET", "/api/x/connect/sources")
        row = next(s for s in r["sources"] if s["kind"] == "fake")
        self.assertEqual((code, r["enabled"], row["label"], row["ready"], row["scope"]), (200, True, "合成来源", True, "合成的范围"))
        self.assertEqual(connect.origin("fake"), "https://fake.example.test")


class TestScope(Base):
    def test_good_scopes_are_normalized(self):
        ok = connect_jenkins.clean_scope
        self.assertEqual(ok(None), ({"folders": [], "match": ""}, ""))
        self.assertEqual(ok({"folders": [" /a/b/ ", "a/b", "c"], "match": "  Daily "}), ({"folders": ["a/b", "c"], "match": "daily"}, ""))
        self.assertEqual(ok({"folders": "a/b"})[0]["folders"], ["a/b"])

    def test_bad_scopes_are_refused(self):
        for scope in ("文件夹", {"folders": 5}, {"folders": ["a/../b"]}, {"folders": ["a?x=1"]}, {"folders": ["a#b"]},
                      {"folders": ["a\\b"]}, {"folders": ["a//b"]}, {"folders": ["x" * 201]}, {"folders": ["f%d" % i for i in range(11)]},
                      {"folders": [3]}, {"match": 5}, {"match": "x" * 61}, {"folders": ["a\nb"]}):
            scope_out, err = connect_jenkins.clean_scope(scope)
            self.assertTrue(err, scope)
            self.assertIsNone(scope_out)


class TestJenkinsScan(Base):
    def setUp(self):
        super().setUp()
        self.ci = FakeCI({
            "": [folder("游戏甲"), folder("tools"), job("顶层任务")],
            "游戏甲": [job("daily 包", params=[
                {"name": "BRANCH", "type": "StringParameterDefinition", "defaultParameterValue": {"value": "main"}},
                {"name": "CLEAN", "type": "BooleanParameterDefinition", "defaultParameterValue": {"value": False}},
                {"name": "ENV", "type": "ChoiceParameterDefinition", "choices": ["dev", "prod"], "defaultParameterValue": {"value": "dev"}},
                {"name": "FILE", "type": "FileParameterDefinition"}]),
                job("release 包"), folder("子目录")],
            "游戏甲/子目录": [job("深处的任务"), folder("更深")],
            "游戏甲/子目录/更深": [job("很深的任务")],
            "tools": [job("工具任务")]})

    def scan(self, scope=None):
        r = connect.scan("jenkins", scope, self.ci.deps())
        return r

    def names(self, r):
        return [o["name"] for o in r["scan"]["objects"]]

    def test_no_folder_means_only_the_top_level_in_one_request(self):
        r = self.scan()
        self.assertTrue(r["ok"], r)
        self.assertEqual((self.names(r), r["scan"]["folders"], len(self.ci.urls)), (["顶层任务"], ["游戏甲", "tools"], 1))

    def test_folder_is_walked_down(self):
        r = self.scan({"folders": ["游戏甲"]})
        self.assertEqual(self.names(r), ["daily 包", "release 包", "深处的任务", "很深的任务"])
        self.assertEqual([o["path"] for o in r["scan"]["objects"]], ["游戏甲", "游戏甲", "游戏甲/子目录", "游戏甲/子目录/更深"])
        self.assertEqual(len(self.ci.urls), 3)

    def test_object_fields_and_parameter_types(self):
        o = self.scan({"folders": ["游戏甲"]})["scan"]["objects"][0]
        self.assertEqual(o["url"], BASE + "/job/" + urllib.parse.quote("游戏甲") + "/job/daily%20%E5%8C%85")
        self.assertEqual(o["params"], [{"name": "BRANCH", "type": "text", "default": "main", "choices": []},
                                       {"name": "CLEAN", "type": "bool", "default": False, "choices": []},
                                       {"name": "ENV", "type": "choice", "default": "dev", "choices": ["dev", "prod"]},
                                       {"name": "FILE", "type": "other", "default": "", "choices": []}])
        again = self.scan({"folders": ["游戏甲"]})["scan"]["objects"][0]
        self.assertEqual(o["id"], again["id"])                                  # 同一个任务每次扫出来的标识一样

    def test_urls_are_built_here_not_taken_from_the_server(self):
        self.ci.tree["tools"] = [dict(job("工具任务"), url="https://evil.example.test/job/x/")]
        r = self.scan({"folders": ["tools"]})
        text = str(r)
        self.assertNotIn("evil.example.test", text)
        self.assertTrue(r["scan"]["objects"][0]["url"].startswith(BASE + "/job/tools/job/"))

    def test_match_is_a_plain_substring(self):
        self.assertEqual(self.names(self.scan({"folders": ["游戏甲"], "match": "DAILY"})), ["daily 包"])
        self.assertEqual(self.names(self.scan({"folders": ["游戏甲"], "match": ".*"})), [])       # 不是正则

    def test_depth_limit(self):
        conf.put("personal", "connect.scan_max_depth", 2)
        r = self.scan({"folders": ["游戏甲"]})
        self.assertEqual(self.names(r), ["daily 包", "release 包", "深处的任务"])
        self.assertTrue(any("更深" in n for n in r["scan"]["notes"]))

    def test_object_limit(self):
        conf.put("personal", "connect.scan_max_objects", 10)
        self.ci.tree["tools"] = [job("任务%02d" % i) for i in range(25)]
        r = self.scan({"folders": ["tools"]})
        self.assertEqual(len(r["scan"]["objects"]), 10)
        self.assertIn("对象数到了上限", r["scan"]["truncated"])

    def test_request_limit(self):
        conf.put("personal", "connect.scan_max_requests", 5)
        self.ci.tree = {"big": [folder("f%d" % i) for i in range(9)]}
        self.ci.tree.update({"big/f%d" % i: [job("j%d" % i)] for i in range(9)})
        r = self.scan({"folders": ["big"]})
        self.assertEqual(len(self.ci.urls), 5)
        self.assertIn("请求数到了上限", r["scan"]["truncated"])
        self.assertEqual(len(r["scan"]["objects"]), 4)

    def test_one_folder_failing_does_not_stop_the_rest(self):
        self.ci.fail.add("游戏甲/子目录")
        r = self.scan({"folders": ["游戏甲", "tools"]})
        self.assertEqual(self.names(r), ["daily 包", "release 包", "工具任务"])
        self.assertTrue(any("游戏甲/子目录" in n and "取不到" in n for n in r["scan"]["notes"]))

    def test_everything_failing_is_a_failure(self):
        self.ci.fail.add("tools")
        r = self.scan({"folders": ["tools"]})
        self.assertFalse(r["ok"])
        self.assertIn("取不到", r["msg"])
        self.assertIsNone(r["scan"])

    def test_bad_scope_sends_no_request(self):
        r = self.scan({"folders": ["a/../b"]})
        self.assertEqual((r["ok"], self.ci.urls), (False, []))

    def test_names_that_would_break_the_address_are_skipped(self):
        self.ci.tree["tools"] = [job("正常"), job("a/b"), job(""), {"name": None}, "不是表"]
        self.assertEqual(self.names(self.scan({"folders": ["tools"]})), ["正常"])


class TestJenkinsState(Base):
    def setUp(self):
        super().setUp()
        self.ci = FakeCI({
            "a": [job("成功的", last={"number": 12, "result": "SUCCESS", "building": False, "timestamp": 1767578400000}),
                  job("失败的", last={"number": 3, "result": "FAILURE", "building": False, "timestamp": 1767578400000}),
                  job("在跑的", last={"number": 4, "result": None, "building": True, "timestamp": 1767578400000}),
                  job("没跑过的"), job("怪结果", last={"number": 1, "result": "WEIRD", "building": False})],
            "b": [job("另一个", last={"number": 7, "result": "ABORTED", "building": False, "timestamp": 1767578400000})]})
        self.objs = [{"id": "o%d" % i, "name": n, "path": p, "url": BASE + "/job/" + p + "/job/" + urllib.parse.quote(n)}
                     for i, (p, n) in enumerate([("a", "成功的"), ("a", "失败的"), ("a", "在跑的"), ("a", "没跑过的"), ("a", "怪结果"),
                                                 ("a", "不存在的"), ("b", "另一个")])]

    def test_one_request_per_folder_and_results_are_normalized(self):
        r = connect.state("jenkins", self.objs, self.ci.deps())
        s = r["states"]
        self.assertEqual(len(self.ci.urls), 2)
        self.assertEqual([s["o%d" % i].get("result") for i in range(5)], ["success", "failure", "running", "never", "weird"])
        self.assertEqual((s["o0"]["number"], s["o0"]["url"], s["o2"]["building"]), (12, self.objs[0]["url"] + "/12/", True))
        self.assertRegex(s["o0"]["when"], r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        self.assertIn("没有找到", s["o5"]["error"])
        self.assertEqual(s["o6"]["result"], "aborted")

    def test_one_folder_failing_only_affects_its_objects(self):
        self.ci.fail.add("a")
        s = connect.state("jenkins", self.objs, self.ci.deps())["states"]
        self.assertTrue(all("error" in s["o%d" % i] for i in range(6)))
        self.assertEqual(s["o6"]["result"], "aborted")

    def test_request_limit(self):
        conf.put("personal", "connect.scan_max_requests", 5)
        self.ci.tree = {"f%d" % i: [job("j", last={"number": 1, "result": "SUCCESS"})] for i in range(8)}
        objs = [{"id": "o%d" % i, "name": "j", "path": "f%d" % i, "url": BASE + "/job/f%d/job/j" % i} for i in range(8)]
        s = connect.state("jenkins", objs, self.ci.deps())["states"]
        self.assertEqual(len(self.ci.urls), 5)
        self.assertEqual(len([v for v in s.values() if "error" in v]), 3)


class TestReadOnly(Base):
    """扫描和读状态只发读请求：把底层的请求函数换成假的，记下每次的方法和数据。"""

    def test_default_getter_never_writes(self):
        import jenkins
        seen = []

        def fake_call(url, method="GET", data=None, timeout=90, raw=False):
            seen.append((method, data, timeout, raw))
            if "lastBuild" in url:
                return {"jobs": [job("任务甲", last={"number": 1, "result": "SUCCESS"})]}
            return {"jobs": [job("任务甲"), folder("子")]} if "/job/%E5%AD%90" not in url else {"jobs": [job("任务乙")]}

        conf.put("personal", "connect.timeout_s", 7)
        with mock.patch.object(jenkins, "call", fake_call), mock.patch.object(jenkins, "cfg", lambda: {"url": BASE, "auth": "x"}):
            r = connect.scan("jenkins", {"folders": ["根"]})
            self.assertTrue(r["ok"], r)
            connect.state("jenkins", r["scan"]["objects"])
            self.assertEqual(connect.origin("jenkins"), BASE)
        self.assertGreaterEqual(len(seen), 3)
        self.assertEqual({(m, d, t, raw) for m, d, t, raw in seen}, {("GET", None, 7, False)})

    def test_module_has_no_way_to_send_a_write(self):
        with open(os.path.join(extend.HERE, "connect_jenkins.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(src.count("jenkins.call("), 1)                      # 只有默认的取数函数碰网络
        for word in ("POST", "method=", "data=", "trigger(", "urllib.request", "/build"):
            self.assertNotIn(word, src, word)

    def test_not_configured_is_said_plainly(self):
        import jenkins

        def boom():
            raise RuntimeError("未配置")
        with mock.patch.object(jenkins, "cfg", boom):
            r = connect.scan("jenkins", {"folders": ["a"]})
            self.assertEqual(connect.origin("jenkins"), "")
        self.assertFalse(r["ok"])
        self.assertIn("没有配置", r["msg"])

    def test_scans_live_in_the_data_dir(self):
        ci = FakeCI({"": [job("甲")]})
        r = connect.scan("jenkins", None, ci.deps())
        self.assertTrue(os.path.isfile(store.path(connect.DIR_NAME, r["scan"]["id"] + ".json")))
