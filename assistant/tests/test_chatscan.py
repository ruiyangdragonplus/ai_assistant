"""对话里和扫描有关的工具。对构建系统的请求全部是假的函数，模型也是假的。"""
import json

from _xenv import DataDirCase
import chat
import chatscan
import chattools
import conf
import connect
import extend
import oplog
import pages
from test_connect import BASE, FakeCI, folder, job

P, Q = "DemoProj", "OtherProj"
PARAMS = [{"name": "BRANCH", "type": "StringParameterDefinition", "defaultParameterValue": {"value": "main"}},
          {"name": "CLEAN", "type": "BooleanParameterDefinition", "defaultParameterValue": {"value": False}}]


def reply(say="", calls=None):
    return json.dumps({"say": say, "calls": calls or [], "cannot": False}, ensure_ascii=False)


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        self._fns = dict(extend.CTX._fns)
        self._deps = dict(connect.DEPS)
        connect._state_cache.clear()
        extend.unbind()
        extend.bind(my_projects=lambda: [P, Q],
                    all_projects=lambda: [{"name": P, "aliases": ["demo"]}, {"name": Q, "aliases": ["other"]}])
        self.ci = FakeCI({"": [folder("apps"), folder("infra"), job("顶层任务")],
                          "apps": [job("demo-daily", params=PARAMS), job("demo-release"), job("other-daily"), job("shared-tool")]})
        connect.DEPS.update(self.ci.deps())
        for key in ("connect.enabled", "pages.enabled", "chat.enabled", "chat.write_tools"):
            conf.put("personal", key, True)

    def tearDown(self):
        connect.DEPS.clear()
        connect.DEPS.update(self._deps)
        connect._state_cache.clear()
        extend.CTX._fns.clear()
        extend.CTX._fns.update(self._fns)
        super().tearDown()

    def scan_id(self, folders="apps", match=""):
        r = chattools.call("scan", {"kind": "jenkins", "folders": folders, "match": match}, {"max_items": 100})
        self.assertTrue(r["ok"], r)
        return r["items"][0]["id"]

    def card(self, tool, env=None, **args):
        r = chattools.propose(tool, args, env or {})
        self.assertTrue(r["ok"], r["msg"])
        return r["card"]

    def no_card(self, tool, word, **args):
        r = chattools.propose(tool, args, {})
        self.assertFalse(r["ok"], tool)
        self.assertIn(word, r["msg"])

    def do(self, tool, env=None, **args):
        c = self.card(tool, env, **args)
        return chattools.execute(tool, c["args"], c["sig"], env or {})


class TestReadTools(Base):
    def test_tools_are_registered_through_chat(self):
        names = {t["name"]: t["writes"] for t in chattools.describe()}
        self.assertEqual({n: names[n] for n in ("source_list", "scan", "page_list", "page_save", "archive_add")},
                         {"source_list": False, "scan": False, "page_list": False, "page_save": True, "archive_add": True})

    def test_source_list(self):
        r = chattools.call("source_list", {})
        row = next(i for i in r["items"] if i["id"] == "jenkins")
        self.assertEqual((row["title"], row["status"], r["note"]), ("构建系统", "配置好了", ""))
        conf.put("personal", "connect.enabled", False)
        self.assertIn("没有开启", chattools.call("source_list", {})["note"])

    def test_scan_first_item_is_the_scan_itself(self):
        r = chattools.call("scan", {"kind": "jenkins", "folders": "apps"}, {"max_items": 100})
        first, rest = r["items"][0], r["items"][1:]
        self.assertRegex(first["id"], r"^s\d{8}-\d{6}-[0-9a-f]{4}$")
        self.assertEqual((first["title"], first["kind"], first["what"]),
                         ("这次扫描：共 4 个对象", "扫描", "按项目：DemoProj 2 个、OtherProj 1 个、全局 1 个"))
        self.assertEqual([(o["name"], o["path"], o["project"], o["params"]) for o in rest],
                         [("demo-daily", "apps", P, 2), ("demo-release", "apps", P, 0), ("other-daily", "apps", Q, 0),
                          ("shared-tool", "apps", "全局", 0)])
        self.assertEqual(len(connect.get_scan(first["id"])["objects"]), 4)
        self.assertIn("用第一条的编号", r["note"])

    def test_scan_without_folders_looks_at_the_top_only(self):
        r = chattools.call("scan", {"kind": "jenkins"}, {"max_items": 100})
        self.assertEqual((len(self.ci.urls), [i.get("name") for i in r["items"][1:]]), (1, ["顶层任务"]))
        self.assertIn("顶层的文件夹：apps、infra", r["note"])

    def test_folders_can_be_separated_several_ways(self):
        self.ci.tree["infra"] = [job("infra-job")]
        r = chattools.call("scan", {"kind": "jenkins", "folders": "apps，infra\n"}, {"max_items": 100})
        self.assertEqual(len(r["items"]), 6)

    def test_scan_off_sends_nothing(self):
        conf.put("personal", "connect.enabled", False)
        r = chattools.call("scan", {"kind": "jenkins", "folders": "apps"})
        self.assertEqual((r["items"], self.ci.urls), ([], []))
        self.assertIn(connect.OFF_MSG, r["note"])

    def test_scan_failure_and_bad_arguments(self):
        self.ci.fail.add("apps")
        self.assertIn("没有扫成", chattools.call("scan", {"kind": "jenkins", "folders": "apps"})["note"])
        self.assertFalse(chattools.call("scan", {"kind": "nope"})["ok"])
        self.assertIn("没有扫成", chattools.call("scan", {"kind": "jenkins", "folders": "a/../b"})["note"])

    def test_long_scan_is_cut_and_said_so(self):
        self.ci.tree["apps"] = [job("job%02d" % i) for i in range(30)]
        r = chattools.call("scan", {"kind": "jenkins", "folders": "apps"}, {"max_items": 6})
        self.assertEqual((len(r["items"]), r["items"][0]["kind"]), (6, "扫描"))
        self.assertIn("还有 25 条没有列出", r["note"])

    def test_page_list(self):
        self.assertEqual(chattools.call("page_list", {})["items"], [])
        self.do("page_save", scan=self.scan_id(), title="构建一览")
        self.assertEqual([(p["title"], p["count"]) for p in chattools.call("page_list", {})["items"]], [("构建一览", 4)])
        conf.put("personal", "pages.enabled", False)
        self.assertIn("没有开启", chattools.call("page_list", {})["note"])

    def test_scan_id_and_names_survive_into_the_next_turn(self):
        t = {"calls": [chattools.call("scan", {"kind": "jenkins", "folders": "apps"}, {"max_items": 100})]}
        rows = chat._items_brief(t, 20)
        self.assertRegex(rows[0], r"^扫描｜编号 s\d{8}-\d{6}-[0-9a-f]{4}｜这次扫描：共 4 个对象")
        self.assertIn("demo-daily", rows[1])


class TestPageSave(Base):
    def test_card_lists_what_goes_in_from_the_stored_scan(self):
        c = self.card("page_save", scan=self.scan_id(), title="构建一览", note="每天看一眼")
        self.assertEqual((c["title"], c["button"]), ("保留页面：构建一览", "保留"))
        self.assertEqual(c["lines"][:4], ["来源：构建系统", "范围：文件夹 apps", "放进去 4 个对象：DemoProj 2 个、OtherProj 1 个、全局 1 个",
                                          "分别是：demo-daily、demo-release、other-daily、shared-tool"])
        self.assertIn("说明：每天看一眼", c["lines"])
        self.assertTrue(any("不能触发构建" in x for x in c["lines"]))
        self.assertEqual(pages.list_all(), [])                                 # 出卡片不保存

    def test_save_creates_the_page_and_remembers_the_chat(self):
        r = self.do("page_save", {"chat": "20260101-000000-abcd"}, scan=self.scan_id(), title="构建一览", icon="▤", project=P)
        self.assertTrue(r["ok"], r)
        self.assertIn("左侧多了一个标签「构建一览」", r["msg"])
        d = pages.get(pages.list_all()[0]["id"])
        self.assertEqual((d["title"], d["icon"], d["chat"], [o["name"] for o in d["objects"]], d["select"]["project"]),
                         ("构建一览", "▤", "20260101-000000-abcd", ["demo-daily", "demo-release"], P))

    def test_refusals(self):
        sid = self.scan_id()
        self.no_card("page_save", "已经不在了", scan="s20260101-000000-abcd", title="x")
        self.no_card("page_save", "没有挑出任何对象", scan=sid, title="x", match="没有这个字")
        self.no_card("page_save", "缺少参数", scan=sid)
        self.no_card("page_save", "只能是", scan=sid, title="x", group_by="owner")
        conf.put("personal", "pages.max", 1)
        self.do("page_save", scan=sid, title="第一个")
        self.no_card("page_save", "到上限", scan=sid, title="第二个")
        conf.put("personal", "pages.enabled", False)
        self.no_card("page_save", "页面没有开启", scan=sid, title="x")

    def test_same_card_twice_makes_the_same_signature(self):
        sid = self.scan_id()
        a, b = self.card("page_save", scan=sid, title="构建一览"), self.card("page_save", scan=sid, title="构建一览")
        self.assertEqual(a["sig"], b["sig"])                                   # 页面的编号是现生成的，不在卡片的文字里


class TestArchiveAdd(Base):
    def jobs(self, project=P):
        return conf.get("jenkins.jobs", project=project)

    def test_card_lists_every_job_and_says_the_kind_is_strict(self):
        c = self.card("archive_add", scan=self.scan_id(), project=P)
        self.assertEqual((c["title"], c["button"]), ("登记到档案：DemoProj（2 个）", "登记"))
        self.assertEqual(c["lines"][:3], ["登记到：项目「DemoProj」的构建任务表", "demo-daily → " + BASE + "/job/apps/job/demo-daily",
                                          "demo-release → " + BASE + "/job/apps/job/demo-release"])
        self.assertIn("性质：没有填。按发布类对待，每次触发都要确认", c["lines"])
        self.assertIn("其中 1 个任务带参数，扫到的默认值一并存下", c["lines"])
        self.assertEqual(self.jobs(), {})

    def test_register_adds_entries_and_keeps_existing_ones(self):
        conf.put("project", "jenkins.jobs", {"老的叫法": {"url": BASE + "/job/old", "kind": "daily"}}, project=P)
        r = self.do("archive_add", scan=self.scan_id(), project=P)
        self.assertEqual((r["ok"], r["msg"]), (True, "登记了 2 个"))
        self.assertEqual(self.jobs(), {
            "老的叫法": {"url": BASE + "/job/old", "kind": "daily"},
            "demo-daily": {"url": BASE + "/job/apps/job/demo-daily", "params": {"BRANCH": "main", "CLEAN": False},
                           "param_defs": {"BRANCH": {"type": "text", "choices": []}, "CLEAN": {"type": "bool", "choices": []}}},
            "demo-release": {"url": BASE + "/job/apps/job/demo-release", "params": {}}})
        self.assertEqual(self.jobs(Q), {})
        ev = [e for e in oplog.load() if e["ev"] == "config"][-1]
        self.assertEqual((ev["src"], ev["project"], ev["args"]["key"]), ("text", P, "jenkins.jobs"))

    def test_kind_is_written_only_when_given(self):
        self.do("archive_add", scan=self.scan_id(), project=P, kind="daily")
        self.assertEqual({j.get("kind") for j in self.jobs().values()}, {"daily"})
        self.assertIn("性质：日常", self.card("archive_add", scan=self.scan_id(), project=Q, kind="daily")["lines"])

    def test_match_picks_by_name_regardless_of_classification(self):
        c = self.card("archive_add", scan=self.scan_id(), project=P, match="TOOL")
        self.assertEqual(c["lines"][1], "shared-tool → " + BASE + "/job/apps/job/shared-tool")
        self.assertEqual(c["title"], "登记到档案：DemoProj（1 个）")

    def test_existing_name_or_address_is_skipped_and_listed(self):
        conf.put("project", "jenkins.jobs", {"demo-daily": {"url": BASE + "/job/elsewhere"},
                                             "发布包": {"url": BASE + "/job/apps/job/demo-release/"}}, project=P)
        self.no_card("archive_add", "已经有同样的叫法", scan=self.scan_id(), project=P)
        c = self.card("archive_add", scan=self.scan_id(), project=P, match="d")       # 这次多挑进来两个新的
        skip = next(x for x in c["lines"] if x.startswith("跳过："))
        self.assertIn("demo-daily（已经有同样的叫法）", skip)
        self.assertIn("demo-release（已经登记过，叫法是「发布包」）", skip)
        self.do("archive_add", scan=self.scan_id(), project=P, match="d")
        self.assertEqual(self.jobs()["demo-daily"], {"url": BASE + "/job/elsewhere"})  # 原有的没有被覆盖

    def test_refusals(self):
        sid = self.scan_id()
        self.no_card("archive_add", "已经不在了", scan="s20260101-000000-abcd", project=P)
        self.no_card("archive_add", "登记过的项目名", scan=sid, project="没登记的项目")
        self.no_card("archive_add", "没有挑出任何对象", scan=sid, project=P, match="没有这个字")
        self.no_card("archive_add", "只能是", scan=sid, project=P, kind="weekly")
        conf.put("personal", "connect.register_max", 1)
        self.no_card("archive_add", "超过一张卡片的上限 1 个", scan=sid, project=P)

    def test_archive_changed_after_the_card_means_no_write(self):
        c = self.card("archive_add", scan=self.scan_id(), project=P)
        conf.put("project", "jenkins.jobs", {"demo-daily": {"url": BASE + "/job/x"}}, project=P)
        r = chattools.execute("archive_add", c["args"], c["sig"])
        self.assertEqual((r["ok"], r["stale"]), (False, True))
        self.assertEqual(list(self.jobs()), ["demo-daily"])

    def test_registered_job_is_then_classified_by_address(self):
        self.do("archive_add", scan=self.scan_id(), project=Q, match="shared")
        r = chattools.call("scan", {"kind": "jenkins", "folders": "apps"}, {"max_items": 100})
        self.assertEqual(next(i for i in r["items"] if i.get("name") == "shared-tool")["project"], Q)


class TestWholeConversation(Base):
    """验收：说要求、助手请求扫描、后台去扫、出卡片、点保留、页面出现。模型是假的。"""

    def test_scan_then_save_page_then_register(self):
        answers = [reply("", [{"tool": "scan", "args": {"kind": "jenkins", "folders": "apps"}}]), reply("扫到 4 个任务")]
        prompts = []

        def model(prompt):
            prompts.append(prompt)
            return True, answers.pop(0), 0.01

        rec, err = chat.turn("", "看看 apps 文件夹里有哪些构建任务", "", {"model": model})
        self.assertEqual(err, "")
        sid = rec["turns"][0]["calls"][0]["items"][0]["id"]
        self.assertIn("demo-daily", prompts[1])
        self.assertIn("<<<资料 #", prompts[1].split("已经拿到的工具结果")[1])     # 任务名是别人起的：在资料块里

        answers += [reply("", [{"tool": "page_save", "args": {"scan": sid, "title": "构建一览"}},
                               {"tool": "archive_add", "args": {"scan": sid, "project": P}}])]
        rec, _ = chat.turn(rec["id"], "做成一个页面，再把演示项目的登记到档案", "", {"model": model})
        self.assertIn(sid, prompts[2].split("## 前面的对话")[1].split("## 使用者这一句")[0])   # 上一轮的扫描编号带过来了
        cards = rec["turns"][1]["cards"]
        self.assertEqual([c["tool"] for c in cards], ["page_save", "archive_add"])
        self.assertEqual((pages.list_all(), conf.get("jenkins.jobs", project=P)), ([], {}))     # 没点之前什么都没变
        n = len(self.ci.urls)
        for c in cards:
            _, err, go = chat.card_act(rec["id"], c["id"], "do")
            self.assertEqual((err, go), ("", True))
            chat.card_work(rec["id"], c["id"], "do")
        got = chat.get(rec["id"])["turns"][1]["cards"]
        self.assertEqual([c["state"] for c in got], ["done", "done"])
        page = pages.get(pages.list_all()[0]["id"])
        self.assertEqual((page["title"], page["chat"], len(page["objects"])), ("构建一览", rec["id"], 4))
        self.assertEqual(sorted(conf.get("jenkins.jobs", project=P)), ["demo-daily", "demo-release"])
        self.assertEqual(len(self.ci.urls), n)                                 # 保留和登记不再向来源发请求

    def test_switch_off_means_no_cards(self):
        conf.put("personal", "chat.write_tools", False)
        sid = self.scan_id()
        answers = [reply("", [{"tool": "page_save", "args": {"scan": sid, "title": "构建一览"}}]), reply("现在做不到")]
        rec, _ = chat.turn("", "做成页面", "", {"model": lambda p: (True, answers.pop(0), 0)})
        self.assertEqual((rec["turns"][0]["cards"], pages.list_all()), ([], []))


class TestPreview(Base):
    """保留页面前的预览：按卡片的参数现拼一份声明，不保存；状态要点了才取。"""

    def setUp(self):
        super().setUp()
        sid = self.scan_id()
        answers = [reply("", [{"tool": "page_save", "args": {"scan": sid, "title": "构建一览", "project": P, "note": "只看演示项目"}},
                              {"tool": "archive_add", "args": {"scan": sid, "project": P}}])]
        self.rec, _ = chat.turn("", "做成页面", "", {"model": lambda p: (True, answers.pop(0), 0)})
        self.page_card, self.other_card = self.rec["turns"][0]["cards"]

    def preview(self, card=None, **more):
        return extend.call("POST", "/api/x/chat/preview", {}, dict({"id": self.rec["id"], "card": (card or self.page_card)["id"]}, **more))[1]

    def test_preview_is_what_would_be_saved_and_saves_nothing(self):
        n = len(self.ci.urls)
        r = self.preview()
        self.assertEqual((r["ok"], r["origin"], r["projects"], r["states"]), (True, BASE, [P, Q], None))
        self.assertEqual((pages.list_all(), len(self.ci.urls)), ([], n))        # 不保存，也不向来源发请求
        chat.card_act(self.rec["id"], self.page_card["id"], "do")
        chat.card_work(self.rec["id"], self.page_card["id"], "do")
        saved = pages.get(pages.list_all()[0]["id"])
        strip = lambda d: {k: v for k, v in d.items() if k not in ("id", "created", "updated")}     # noqa: E731
        self.assertEqual(strip(r["page"]), strip(saved))
        self.assertEqual([o["name"] for o in r["page"]["objects"]], ["demo-daily", "demo-release"])

    def test_states_only_when_asked(self):
        n = len(self.ci.urls)
        r = self.preview(state=True)
        self.assertEqual(len(self.ci.urls), n + 1)
        self.assertEqual(set(r["states"]), {o["id"] for o in r["page"]["objects"]})

    def test_refusals(self):
        self.assertIn("没有预览", self.preview(self.other_card)["msg"])
        self.assertFalse(extend.call("POST", "/api/x/chat/preview", {}, {"id": self.rec["id"], "card": "c9"})[1]["ok"])
        chat.card_act(self.rec["id"], self.page_card["id"], "skip")
        self.assertIn("不是待确认", self.preview()["msg"])
        conf.put("personal", "chat.enabled", False)
        self.assertEqual(self.preview()["msg"], chat.OFF_MSG)


class TestPageCustom(Base):
    def setUp(self):
        super().setUp()
        conf.put("personal", "pages.custom_enabled", True)
        self.do("page_save", scan=self.scan_id(), title="构建一览")
        self.pid = pages.list_all()[0]["id"]

    def test_card_says_it_is_assistant_written_and_isolated(self):
        html = "<h3>{{title}}</h3>{{#each objects}}<p>{{name}}：{{state}}</p>{{/each}}"
        c = self.card("page_custom", page=self.pid, html=html)
        text = "\n".join(c["lines"])
        self.assertEqual((c["title"], c["button"]), ("写界面：构建一览", "放进页面"))
        for words in ("助手写的界面", "不带脚本", "联不了网", "没有能点的东西", "<h3>{{title}}</h3>"):
            self.assertIn(words, text)
        self.assertFalse(pages.has_block(pages.get(self.pid), "custom"))         # 出卡片不保存
        r = self.do("page_custom", page=self.pid, html=html, height=400)
        self.assertTrue(r["ok"], r)
        block = next(b for b in pages.get(self.pid)["blocks"] if b["type"] == "custom")
        self.assertEqual((block["html"], block["height"]), (html, 400))

    def test_refusals(self):
        self.no_card("page_custom", "不能用", page=self.pid, html="<script>x</script>")
        self.no_card("page_custom", "没有这个页面", page="p20260101-000000-abcd", html="<p>x</p>")
        self.no_card("page_custom", "超出范围", page=self.pid, html="<p>x</p>", height=5000)
        conf.put("personal", "pages.custom_enabled", False)
        self.no_card("page_custom", "没有开启", page=self.pid, html="<p>x</p>")

    def test_different_content_means_a_different_card(self):
        a = self.card("page_custom", page=self.pid, html="<p>甲</p>" + "x" * 3000)
        b = self.card("page_custom", page=self.pid, html="<p>甲</p>" + "x" * 2999 + "y")
        self.assertNotEqual(a["sig"], b["sig"])                                  # 卡片上只显示开头，但摘要认全文

    def test_preview_shows_the_page_with_the_new_block_and_saves_nothing(self):
        n = len(self.ci.urls)
        got = chatscan.custom_preview({"page": self.pid, "html": "<p>{{count}} 个</p>"}, {})
        self.assertEqual(got["page"]["blocks"][-1]["type"], "custom")
        self.assertIn("<p>4 个</p>", got["custom"]["doc"])
        self.assertIsNone(got["states"])
        self.assertEqual(len(self.ci.urls), n)                                   # 没要状态就不向来源发请求
        self.assertFalse(pages.has_block(pages.get(self.pid), "custom"))
        with self.assertRaises(chattools.Refuse):
            chatscan.custom_preview({"page": self.pid, "html": "<script>x</script>"}, {})

    def test_preview_through_the_chat_api(self):
        answers = [reply("", [{"tool": "page_custom", "args": {"page": self.pid, "html": "<p>{{title}}</p>"}}])]
        rec, _ = chat.turn("", "给页面写个看板", "", {"model": lambda p: (True, answers.pop(0), 0)})
        card = rec["turns"][0]["cards"][0]
        r = extend.call("POST", "/api/x/chat/preview", {}, {"id": rec["id"], "card": card["id"]})[1]
        self.assertTrue(r["ok"], r)
        self.assertIn("<p>构建一览</p>", r["custom"]["doc"])


KIT_HTML = ('<div data-filter="state"></div><div data-sort="name when"></div>'
            '{{#each objects}}<p data-item>{{name}} <span data-run></span></p>{{/each}}')


class TestPageCustomKit(Base):
    def setUp(self):
        super().setUp()
        conf.put("personal", "pages.custom_enabled", True)
        self.do("page_save", scan=self.scan_id(), title="构建一览")
        self.pid = pages.list_all()[0]["id"]

    def desc(self):
        return next(t["desc"] for t in chattools.describe() if t["name"] == "page_custom")

    def test_off_by_default(self):
        self.no_card("page_custom", "交互没有开启", page=self.pid, html=KIT_HTML)
        self.assertNotIn("data-filter", self.desc())                             # 没开的时候不告诉模型有这些写法

    def test_on(self):
        conf.put("personal", "pages.custom_kit_enabled", True)
        for word in ("data-item", "data-filter", "data-search", "data-sort", "data-views", "data-view", "data-run", "data-count", "不能写脚本"):
            self.assertIn(word, self.desc())
        c = self.card("page_custom", page=self.pid, html=KIT_HTML)
        text = "\n".join(c["lines"])
        self.assertIn("用到的交互：筛选、排序、触发按钮", text)
        self.assertIn("控件是面板提供的", text)
        self.assertNotIn("没有能点的东西", text)
        self.no_card("page_custom", "不能用", page=self.pid, html=KIT_HTML + "<script>x</script>")
        self.no_card("page_custom", "不能用属性", page=self.pid, html='<p onclick="x()" data-item>a</p>')
        self.assertTrue(self.do("page_custom", page=self.pid, html=KIT_HTML)["ok"])
        got = extend.call("GET", "/api/x/pages/get", {"id": self.pid})[1]["custom"]
        self.assertEqual((got["mode"], got["uses"]), ("kit", ["筛选", "排序", "触发按钮"]))

    def test_card_without_markers_is_unchanged(self):
        conf.put("personal", "pages.custom_kit_enabled", True)
        c = self.card("page_custom", page=self.pid, html="<p>{{count}}</p>")
        text = "\n".join(c["lines"])
        self.assertIn("没有能点的东西", text)
        self.assertNotIn("用到的交互", text)


class TestSeeCustom(Base):
    """要在原来的基础上改界面，模型得先看得到原来写的是什么。真实模型试用时发现：看不到的时候它会从头重写，把没说要动的地方丢掉。"""

    def setUp(self):
        super().setUp()
        conf.put("personal", "pages.custom_enabled", True)
        self.do("page_save", scan=self.scan_id(), title="构建一览")
        self.pid = pages.list_all()[0]["id"]

    def see(self, env=None):
        r = chattools.call("page_custom_get", {"page": self.pid}, env or {})
        self.assertTrue(r["ok"], r)
        return r

    def test_registered_as_read_only(self):
        t = next(t for t in chattools.describe() if t["name"] == "page_custom_get")
        self.assertFalse(t["writes"])
        self.assertIn("看界面", next(t["desc"] for t in chattools.describe() if t["name"] == "page_custom"))

    def test_nothing_yet(self):
        r = self.see()
        self.assertEqual(r["items"], [])
        self.assertIn("没有助手写的界面", r["note"])
        self.assertIn("没有这个页面", chattools.call("page_custom_get", {"page": "p-nope"}, {})["note"])

    def test_what_is_on_the_page(self):
        self.do("page_custom", page=self.pid, html="<p>{{count}} 个</p>")
        r = self.see()
        self.assertEqual([(i["where"], i["html"]) for i in r["items"]], [("页面上现在的", "<p>{{count}} 个</p>")])

    def test_a_card_not_clicked_yet_comes_first(self):
        self.do("page_custom", page=self.pid, html="<p>旧的</p>")
        env = {"pending": [{"tool": "page_custom", "args": {"page": "p-other", "html": "<p>别的页面</p>"}},
                           {"tool": "page_custom", "args": {"page": self.pid, "html": "<p>更早的卡片</p>"}},
                           {"tool": "page_custom", "args": {"page": self.pid, "html": "<p>最新的卡片</p>"}},
                           {"tool": "page_save", "args": {"title": "x"}}]}
        r = self.see(env)
        self.assertEqual([i["html"] for i in r["items"]], ["<p>最新的卡片</p>", "<p>旧的</p>"])
        self.assertIn("还没点", r["items"][0]["where"])

    def test_switch_off(self):
        self.do("page_custom", page=self.pid, html="<p>x</p>")
        conf.put("personal", "pages.custom_enabled", False)
        r = self.see()
        self.assertEqual(r["items"], [])
        self.assertIn("没有开启", r["note"])

    def test_page_list_says_what_the_page_has(self):
        row = chattools.call("page_list", {})["items"][0]
        self.assertEqual((row["trigger"], row["custom"]), ("没有允许触发", "没有"))
        self.do("page_custom", page=self.pid, html="<p>x</p>")
        pages.set_actions(self.pid, True)
        row = chattools.call("page_list", {})["items"][0]
        self.assertEqual((row["trigger"], row["custom"]), ("允许触发", "有助手写的界面"))

    def test_the_conversation_hands_over_its_pending_cards(self):
        html = "<p>{{count}} 个</p>"
        seen = []

        def model(prompt):
            seen.append(prompt)
            if len(seen) == 1:
                return True, reply(calls=[{"tool": "page_custom", "args": {"page": self.pid, "html": html}}]), 0.0
            if "已经拿到的工具结果" not in prompt:
                return True, reply(calls=[{"tool": "page_custom_get", "args": {"page": self.pid}}]), 0.0
            return True, reply("看到了"), 0.0

        rec, _ = chat.turn(None, "写个界面", "", deps={"model": model})
        self.assertEqual(len(rec["turns"][-1]["cards"]), 1)
        rec, _ = chat.turn(rec["id"], "再改改", "", deps={"model": model})
        got = next(c for c in rec["turns"][-1]["calls"] if c["tool"] == "page_custom_get")
        self.assertEqual([i["html"] for i in got["items"]], [html])
        self.assertIn(html, seen[-1])                         # 原文真的交到了模型手里
