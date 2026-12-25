"""生成的页面：声明的生成、校验、存取，自动归类，重新扫描的对比，接口。对构建系统的请求全部是假的函数。"""
import copy

from _xenv import DataDirCase
import conf
import connect
import extend
import pages
from test_connect import BASE, FakeCI, folder, job

P, Q = "DemoProj", "OtherProj"


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self._fns = dict(extend.CTX._fns)
        self._deps = dict(connect.DEPS)
        connect._state_cache.clear()
        extend.unbind()
        extend.bind(my_projects=lambda: [P, Q],
                    all_projects=lambda: [{"name": P, "aliases": ["demo", "演示"]}, {"name": Q, "aliases": ["other"]},
                                          {"name": "别人的项目", "aliases": ["stranger"]}])
        self.ci = FakeCI({
            "": [folder("apps")],
            "apps": [job("demo-daily", last={"number": 5, "result": "SUCCESS", "timestamp": 1767578400000}),
                     job("other-release", last={"number": 2, "result": "FAILURE", "timestamp": 1767578400000}),
                     job("shared-tool"), job("stranger-build")]})
        connect.DEPS.update(self.ci.deps())
        conf.put("personal", "connect.enabled", True)
        conf.put("personal", "pages.enabled", True)

    def tearDown(self):
        connect.DEPS.clear()
        connect.DEPS.update(self._deps)
        connect._state_cache.clear()
        extend.CTX._fns.clear()
        extend.CTX._fns.update(self._fns)
        super().tearDown()

    def scan(self, folders=("apps",), match=""):
        r = connect.scan("jenkins", {"folders": list(folders), "match": match})
        self.assertTrue(r["ok"], r)
        return r["scan"]

    def page(self, **kw):
        decl, err = pages.make(self.scan(), kw.pop("title", "合成页面"), **kw)
        self.assertEqual(err, "")
        ok, msg = pages.save(decl)
        self.assertTrue(ok, msg)
        return pages.get(decl["id"])

    def by_name(self, decl):
        return {o["name"]: o for o in decl["objects"]}


class TestClassify(Base):
    def cls(self, name, path="apps", url=None):
        o = {"id": "x", "name": name, "path": path, "url": url or BASE + "/job/x"}
        pages.classify([o], "jenkins")
        return o["project"], o["project_by"]

    def test_registered_address_wins(self):
        conf.put("project", "jenkins.jobs", {"某个叫法": {"url": BASE + "/job/apps/job/shared-tool/"}}, project=Q)
        self.assertEqual(self.cls("demo-daily", url=BASE + "/job/apps/job/shared-tool"), (Q, "auto"))   # 地址登记在别的项目：听档案的

    def test_name_or_alias_in_name_or_path(self):
        self.assertEqual(self.cls("DEMO-daily"), (P, "auto"))
        self.assertEqual(self.cls("每日包", path="演示/android"), (P, "auto"))
        self.assertEqual(self.cls("otherproj 的包"), (Q, "auto"))

    def test_no_match_stays_global(self):
        self.assertEqual(self.cls("shared-tool"), ("", "auto"))
        self.assertEqual(self.cls("stranger-build"), ("", "auto"))             # 别人的项目不是我登记的：不归

    def test_longest_name_wins_and_a_tie_stays_global(self):
        self.assertEqual(self.cls("demo-otherproj"), (Q, "auto"))              # 两个都出现：取更长的那个叫法
        self.assertEqual(self.cls("demo 和 other 混在一起", path=""), ("", "auto") if len("demo") == len("other") else (Q, "auto"))

    def test_user_choice_is_never_overwritten(self):
        o = {"id": "x", "name": "demo-daily", "path": "", "url": BASE + "/job/x", "project": Q, "project_by": "user"}
        pages.classify([o], "jenkins")
        self.assertEqual((o["project"], o["project_by"]), (Q, "user"))


class TestMakeAndProblem(Base):
    def test_make_builds_a_valid_declaration_from_the_scan(self):
        s = self.scan()
        decl, err = pages.make(s, "构建一览", icon="▤", chat_id="20260101-000000-abcd", note="这是说明")
        self.assertEqual((err, pages.problem(decl)), ("", ""))
        self.assertEqual((decl["title"], decl["icon"], decl["source"], decl["chat"]),
                         ("构建一览", "▤", {"kind": "jenkins", "scope": {"folders": ["apps"], "match": ""}}, "20260101-000000-abcd"))
        self.assertEqual({o["name"]: o["project"] for o in decl["objects"]},
                         {"demo-daily": P, "other-release": Q, "shared-tool": "", "stranger-build": ""})
        self.assertEqual([b["type"] for b in decl["blocks"]], ["summary", "objects", "note"])
        self.assertEqual((decl["blocks"][1]["columns"], decl["blocks"][1]["group_by"], decl["blocks"][2]["text"]),
                         (["name", "state", "when", "link"], "project", "这是说明"))
        self.assertTrue(all(o["url"].startswith(BASE + "/job/") and o["hidden"] is False for o in decl["objects"]))

    def test_select_by_project_and_by_match(self):
        s = self.scan()
        self.assertEqual([o["name"] for o in pages.make(s, "甲", select={"project": P})[0]["objects"]], ["demo-daily"])
        self.assertEqual([o["name"] for o in pages.make(s, "乙", select={"match": "TOOL"})[0]["objects"]], ["shared-tool"])
        decl, err = pages.make(s, "丙", select={"match": "没有这个字"})
        self.assertIn("没有挑出任何对象", err)

    def test_each_rule_of_problem(self):
        good = pages.make(self.scan(), "合成页面")[0]
        self.assertEqual(pages.problem(good), "")

        def bad(change, word):
            d = copy.deepcopy(good)
            change(d)
            why = pages.problem(d)
            self.assertIn(word, why, why)

        bad(lambda d: d.update(title=""), "标题")
        bad(lambda d: d.update(title="长" * 21), "标题")
        bad(lambda d: d.update(icon="两个"), "图标")
        bad(lambda d: d["source"].update(kind="nope"), "不认识的来源")
        bad(lambda d: d["blocks"].append({"type": "script"}), "不认识的块")
        bad(lambda d: d["blocks"][1].update(columns=["name", "secret"]), "不认识的列")
        bad(lambda d: d["blocks"][1].update(group_by="owner"), "分组")
        bad(lambda d: d.update(blocks=[{"type": "note", "text": "x"}] * 9), "块太多")
        bad(lambda d: d["blocks"].append({"type": "note", "text": "长" * 501}), "说明")
        bad(lambda d: d["blocks"].append({"type": "links", "items": [{"text": "外面", "url": "https://evil.example.test/x"}]}), "不属于这个来源")
        bad(lambda d: d["blocks"].append({"type": "links", "items": [{"text": "t", "url": BASE + "/job/x"}] * 21}), "链接太多")
        bad(lambda d: d["objects"][0].update(url="https://evil.example.test/job/a"), "不属于这个来源")
        bad(lambda d: d["objects"][0].update(url=BASE + ".evil.example.test/job/a"), "不属于这个来源")
        bad(lambda d: d["objects"][0].update(project="没登记的项目"), "没有登记")
        bad(lambda d: d["objects"].append("不是表"), "对象")
        bad(lambda d: d["objects"][0].update(id=""), "对象")
        bad(lambda d: d.update(id="../x"), "编号")
        self.assertTrue(pages.problem("不是表"))

    def test_too_many_objects(self):
        conf.put("personal", "connect.scan_max_objects", 10)
        d = pages.make(self.scan(), "合成页面")[0]
        d["objects"] = [dict(d["objects"][0], id="o%d" % i) for i in range(11)]
        self.assertIn("对象太多", pages.problem(d))

    def test_source_not_configured(self):
        d = pages.make(self.scan(), "合成页面")[0]
        connect.DEPS.clear()
        connect.DEPS["jenkins_base"] = ""
        import jenkins
        from unittest import mock
        with mock.patch.object(jenkins, "cfg", side_effect=RuntimeError("未配置")):
            self.assertIn("没有配置", pages.problem(d))


class TestStore(Base):
    def test_save_get_list_delete(self):
        a = self.page(title="页面甲")
        b = self.page(title="页面乙")
        self.assertEqual([(p["title"], p["count"]) for p in pages.list_all()], [("页面甲", 4), ("页面乙", 4)])
        self.assertEqual(pages.get(a["id"])["title"], "页面甲")
        self.assertEqual(pages.delete(a["id"]), (True, "已删除"))
        self.assertIsNone(pages.get(a["id"]))
        self.assertEqual([p["id"] for p in pages.list_all()], [b["id"]])
        self.assertFalse(pages.delete(a["id"])[0])
        for bad in ("", "../x", None, "p1"):
            self.assertIsNone(pages.get(bad))

    def test_bad_declaration_is_not_saved(self):
        d = pages.make(self.scan(), "合成页面")[0]
        d["objects"][0]["url"] = "https://evil.example.test/x"
        ok, msg = pages.save(d)
        self.assertEqual((ok, pages.list_all()), (False, []))
        self.assertIn("不属于这个来源", msg)

    def test_page_count_limit(self):
        conf.put("personal", "pages.max", 2)
        self.page(title="一")
        self.page(title="二")
        d = pages.make(self.scan(), "三")[0]
        ok, msg = pages.save(d)
        self.assertFalse(ok)
        self.assertIn("到上限", msg)
        d2 = pages.get(pages.list_all()[0]["id"])
        d2["title"] = "改个名"
        self.assertTrue(pages.save(d2)[0])                                   # 已有的页面再存不受上限影响

    def test_stored_page_that_no_longer_passes_is_not_handed_out(self):
        a = self.page()
        connect.DEPS["jenkins_base"] = "https://moved.example.test"            # 来源换了一台服务器：原来的地址都不属于它了
        self.assertIsNone(pages.get(a["id"]))
        self.assertEqual(pages.list_all(), [])

    def test_unregistered_project_falls_back_to_global(self):
        a = self.page()
        extend.bind(my_projects=lambda: [P])
        got = pages.get(a["id"])
        self.assertEqual(self.by_name(got)["other-release"]["project"], "")


class TestObjectsAndRescan(Base):
    def test_set_project_hidden_and_remove_rules(self):
        a = self.page()
        oid = self.by_name(a)["shared-tool"]["id"]
        self.assertEqual(pages.set_object(a["id"], oid, project=P), (True, ""))
        self.assertEqual(pages.set_object(a["id"], oid, hidden=True), (True, ""))
        o = self.by_name(pages.get(a["id"]))["shared-tool"]
        self.assertEqual((o["project"], o["project_by"], o["hidden"]), (P, "user", True))
        self.assertFalse(pages.set_object(a["id"], oid, project="没登记的项目")[0])
        self.assertFalse(pages.set_object(a["id"], "nope", hidden=True)[0])
        ok, msg = pages.set_object(a["id"], oid, remove=True)                  # 来源里还有的不能删，只能隐藏
        self.assertFalse(ok)
        self.assertIn("隐藏", msg)
        self.assertEqual(pages.set_object(a["id"], oid, project=""), (True, ""))
        self.assertEqual(self.by_name(pages.get(a["id"]))["shared-tool"]["project_by"], "user")

    def test_rescan_adds_marks_gone_and_keeps_user_choices(self):
        a = self.page()
        ids = {n: o["id"] for n, o in self.by_name(a).items()}
        pages.set_object(a["id"], ids["shared-tool"], project=P)
        pages.set_object(a["id"], ids["demo-daily"], hidden=True)
        self.ci.tree["apps"] = [job("demo-daily"), job("shared-tool"), job("other-new")]
        decl, msg = pages.rescan(a["id"])
        got = self.by_name(decl)
        self.assertEqual((got["shared-tool"]["project"], got["shared-tool"]["project_by"]), (P, "user"))
        self.assertTrue(got["demo-daily"]["hidden"])
        self.assertEqual((got["other-new"]["new"], got["other-new"]["project"]), (True, Q))
        self.assertTrue(got["other-release"]["gone"] and got["stranger-build"]["gone"])
        self.assertFalse(got["demo-daily"].get("gone") or got["demo-daily"].get("new"))
        self.assertIn("新出现 1 个", msg)
        self.assertIn("不见了 2 个", msg)
        self.assertEqual(self.by_name(pages.get(a["id"]))["other-new"]["new"], True)       # 存下来了
        self.assertEqual(pages.set_object(a["id"], got["other-release"]["id"], remove=True), (True, ""))
        self.assertNotIn("other-release", self.by_name(pages.get(a["id"])))

    def test_object_that_comes_back_is_no_longer_gone(self):
        a = self.page()
        keep = self.ci.tree["apps"]
        self.ci.tree["apps"] = [job("demo-daily")]
        pages.rescan(a["id"])
        self.ci.tree["apps"] = keep
        got = self.by_name(pages.rescan(a["id"])[0])
        self.assertFalse(any(o.get("gone") for o in got.values()))
        self.assertFalse(any(o.get("new") for o in got.values()))

    def test_partial_scan_never_marks_gone(self):
        a = self.page()
        conf.put("personal", "connect.scan_max_objects", 10)
        self.ci.tree["apps"] = [job("z%02d" % i) for i in range(30)]            # 这一次被上限截断了
        decl, msg = pages.rescan(a["id"])
        self.assertFalse(any(o.get("gone") for o in decl["objects"]))
        self.assertIn("没有扫全", msg)

    def test_rescan_applies_the_original_selection(self):
        d = pages.make(self.scan(), "只看演示项目", select={"project": P})[0]
        pages.save(d)
        self.ci.tree["apps"].append(job("demo-nightly"))
        self.ci.tree["apps"].append(job("other-nightly"))
        got = self.by_name(pages.rescan(d["id"])[0])
        self.assertEqual(sorted(got), ["demo-daily", "demo-nightly"])

    def test_rescan_failure_changes_nothing(self):
        a = self.page()
        self.ci.fail.add("apps")
        decl, msg = pages.rescan(a["id"])
        self.assertIsNone(decl)
        self.assertIn("取不到", msg)
        self.assertEqual(len(pages.get(a["id"])["objects"]), 4)


class TestApi(Base):
    def call(self, method, path, query=None, body=None):
        return extend.call(method, "/api/x/pages/" + path, query, body)[1]

    def test_list_get_state(self):
        a = self.page()
        self.assertEqual([p["id"] for p in self.call("GET", "list")["pages"]], [a["id"]])
        g = self.call("GET", "get", {"id": a["id"]})
        self.assertEqual((g["ok"], g["origin"], g["projects"], g["connect"], g["page"]["title"]), (True, BASE, [P, Q], True, "合成页面"))
        n = len(self.ci.urls)
        s = self.call("POST", "state", body={"id": a["id"]})
        ids = {o["name"]: o["id"] for o in a["objects"]}
        self.assertEqual((s["ok"], s["states"][ids["demo-daily"]]["result"], s["states"][ids["shared-tool"]]["result"]),
                         (True, "success", "never"))
        self.assertEqual(len(self.ci.urls), n + 1)                             # 四个对象在同一个文件夹里：一个请求

    def test_state_skips_hidden_and_gone(self):
        a = self.page()
        ids = {o["name"]: o["id"] for o in a["objects"]}
        pages.set_object(a["id"], ids["demo-daily"], hidden=True)
        s = self.call("POST", "state", body={"id": a["id"]})
        self.assertNotIn(ids["demo-daily"], s["states"])

    def test_object_rescan_delete(self):
        a = self.page()
        oid = a["objects"][2]["id"]
        r = self.call("POST", "object", body={"id": a["id"], "object": oid, "project": P})
        self.assertEqual((r["ok"], [o for o in r["page"]["objects"] if o["id"] == oid][0]["project"]), (True, P))
        r = self.call("POST", "object", body={"id": a["id"], "object": oid, "hidden": True})
        self.assertTrue([o for o in r["page"]["objects"] if o["id"] == oid][0]["hidden"])
        self.assertFalse(self.call("POST", "object", body={"id": a["id"], "object": oid})["ok"])
        r = self.call("POST", "rescan", body={"id": a["id"]})
        self.assertEqual((r["ok"], len(r["page"]["objects"])), (True, 4))
        self.assertTrue(self.call("POST", "delete", body={"id": a["id"]})["ok"])
        self.assertFalse(self.call("GET", "get", {"id": a["id"]})["ok"])

    def test_switches(self):
        a = self.page()
        conf.put("personal", "connect.enabled", False)
        n = len(self.ci.urls)
        self.assertEqual(self.call("POST", "state", body={"id": a["id"]})["msg"], connect.OFF_MSG)
        self.assertEqual(self.call("POST", "rescan", body={"id": a["id"]})["msg"], connect.OFF_MSG)
        self.assertTrue(self.call("GET", "get", {"id": a["id"]})["ok"])         # 页面本身还能看，只是取不到状态
        conf.put("personal", "pages.enabled", False)
        for method, path in (("GET", "list"), ("GET", "get"), ("POST", "state"), ("POST", "rescan"), ("POST", "object"), ("POST", "delete")):
            r = self.call(method, path, {"id": a["id"]}, {"id": a["id"]})
            self.assertEqual(r, {"ok": False, "enabled": False, "msg": pages.OFF_MSG}, path)
        self.assertEqual(len(self.ci.urls), n)
        conf.put("personal", "pages.enabled", True)
        self.assertIsNotNone(pages.get(a["id"]))                               # 关着的时候点删除没有删掉


GOOD = """<style>.row{padding:4px} .failure{color:#e66}</style>
<h3>{{title}}：共 {{count}} 个，失败 {{count state="failure"}} 个</h3>
<div class="board">
{{#each objects project="DemoProj"}}<div class="row {{state_code}}" title="{{path}}"><b>{{name}}</b> {{state}} {{when}}
{{#if state="failure"}}<span>要看一下</span>{{/if}}</div>{{/each}}
</div>"""


class TestCustomBlock(Base):
    """助手写的界面（第一档）：只有结构和样式，不带脚本；数据由后台按一种很小的模板写法填进去。"""

    def setUp(self):
        super().setUp()
        conf.put("personal", "pages.custom_enabled", True)

    def test_good_template_passes_and_renders_with_escaped_data(self):
        self.assertEqual(pages.custom_problem(GOOD), "")
        a = self.page(title="合成页面")
        ok, msg = pages.set_custom(a["id"], GOOD, 300)
        self.assertEqual((ok, msg), (True, ""))
        decl = pages.get(a["id"])
        states = connect.state("jenkins", decl["objects"])["states"]
        decl["objects"][0]["name"] = "demo-<b>x</b>"                             # 假设来源那边的名字里带了尖括号
        html = pages.render_custom(decl, states)
        self.assertIn("合成页面：共 4 个，失败 1 个", html)
        self.assertIn("demo-&lt;b&gt;x&lt;/b&gt;", html)                        # 数据里的尖括号被转义，不会变成标签
        self.assertNotIn("demo-<b>x</b>", html)
        self.assertNotIn("other-release", html)                                  # 只循环了演示项目的
        self.assertNotIn("{{", html)

    def test_if_inside_each(self):
        a = self.page()
        pages.set_custom(a["id"], '{{#each objects}}<p>{{name}}{{#if state="failure"}}：坏了{{/if}}</p>{{/each}}')
        decl = pages.get(a["id"])
        html = pages.render_custom(decl, connect.state("jenkins", decl["objects"])["states"])
        self.assertIn("<p>other-release：坏了</p>", html)
        self.assertIn("<p>demo-daily</p>", html)

    def test_running_and_unknown_states(self):
        a = self.page()
        pages.set_custom(a["id"], "{{#each objects}}<p>{{name}}={{state}}/{{state_code}}</p>{{/each}}{{count state=\"running\"}}")
        decl = pages.get(a["id"])
        ids = [o["id"] for o in decl["objects"]]
        html = pages.render_custom(decl, {ids[0]: {"building": True, "result": "success"}, ids[1]: {"error": "取不到"}})
        self.assertIn("<p>demo-daily=进行中/running</p>", html)
        self.assertIn("<p>other-release=还不知道/unknown</p>", html)
        self.assertIn("<p>shared-tool=还不知道/unknown</p>", html)                 # 状态还没取
        self.assertTrue(html.endswith("1"))

    def test_document_is_wrapped_with_a_policy_and_no_script_can_be_in_it(self):
        a = self.page()
        pages.set_custom(a["id"], "<p>{{title}}</p>")
        doc = pages.custom_document(pages.get(a["id"]), {})
        self.assertTrue(doc.startswith("<!doctype html>"))
        self.assertIn("default-src 'none'", doc)
        self.assertNotIn("script-src", doc)
        self.assertNotIn("<script", doc.lower())

    def test_what_is_not_allowed(self):
        for html, word in (
                ("<script>alert(1)</script>", "不能用"), ("<p onclick=\"x()\">a</p>", "不能用"), ("<iframe></iframe>", "不能用"),
                ("<form><input></form>", "不能用"), ("<a href=\"https://evil.example.test\">x</a>", "不能用"),
                ("<img src=\"https://evil.example.test/x.png\">", "不能用"), ("<link rel=\"stylesheet\">", "不能用"),
                ("<meta http-equiv=\"refresh\" content=\"0\">", "不能用"),
                ("<p style=\"background:url(https://evil.example.test/x)\">a</p>", "不许引用"),
                ("<style>@import 'x.css';</style>", "不许引用"), ("<style>p{background:url(//evil.example.test/a)}</style>", "不许引用"),
                ("<p>{{secret}}</p>", "不认识的写法"), ("{{#each objects}}<p>没有收尾", "不认识的写法"),
                ("{{#each tasks}}x{{/each}}", "不认识的写法"), ("", "要有内容"), ("长" * 20001, "太长")):
            why = pages.custom_problem(html)
            self.assertIn(word, why, html[:40])

    def test_only_one_and_validated_through_problem(self):
        a = self.page()
        self.assertEqual(pages.set_custom(a["id"], "<p>第一版</p>")[0], True)
        self.assertEqual(pages.set_custom(a["id"], "<p>第二版</p>")[0], True)
        decl = pages.get(a["id"])
        self.assertEqual([b["html"] for b in decl["blocks"] if b["type"] == "custom"], ["<p>第二版</p>"])
        ok, msg = pages.set_custom(a["id"], "<script>x</script>")
        self.assertFalse(ok)
        decl["blocks"].append({"type": "custom", "html": "<script>x</script>"})
        self.assertTrue(pages.problem(decl))
        self.assertEqual(pages.set_custom(a["id"], "")[0], True)                 # 给空的就是拿掉这一块
        self.assertFalse(pages.has_block(pages.get(a["id"]), "custom"))

    def test_api_gives_the_document_only_when_switched_on(self):
        a = self.page()
        pages.set_custom(a["id"], "<p>{{count}} 个</p>")
        g = extend.call("GET", "/api/x/pages/get", {"id": a["id"]})[1]
        self.assertIn("<p>4 个</p>", g["custom"]["doc"])
        s = extend.call("POST", "/api/x/pages/state", {}, {"id": a["id"]})[1]
        self.assertIn("<p>4 个</p>", s["custom"]["doc"])
        conf.put("personal", "pages.custom_enabled", False)
        g = extend.call("GET", "/api/x/pages/get", {"id": a["id"]})[1]
        self.assertEqual(g["custom"], {"off": True})
        self.assertFalse(pages.set_custom(a["id"], "<p>x</p>")[0])

    def test_drop_works_even_when_switched_off_and_api_cannot_write(self):
        a = self.page()
        pages.set_custom(a["id"], "<p>x</p>")
        conf.put("personal", "pages.custom_enabled", False)
        r = extend.call("POST", "/api/x/pages/custom_drop", {}, {"id": a["id"], "html": "<p>想借这个接口写进去</p>"})[1]
        self.assertTrue(r["ok"], r)
        self.assertIsNone(r["custom"])
        self.assertFalse(pages.has_block(pages.get(a["id"]), "custom"))
        self.assertFalse(extend.call("POST", "/api/x/pages/custom_drop", {}, {"id": "p20260101-000000-abcd"})[1]["ok"])
