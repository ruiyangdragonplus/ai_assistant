"""消息归属：判为需要处理、但项目未登记或认不出的消息进「未归属」分组。全部用合成数据。"""
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("CSM_ASSISTANT_DATA", tempfile.mkdtemp())
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "dashboard")))
import attribution  # noqa: E402
import autorun  # noqa: E402

MINE = {"DemoProj"}


def req(mid, **kw):
    r = {"message_id": mid, "kind": "all-group", "chat": "某个群", "sender": "小李", "when": "2026-12-20 10:00:00",
         "project": "", "show": True, "handled": None, "clean_content": "原文 " + mid, "req_root": mid,
         "ai": {"is_req": True, "title": "标题 " + mid}}
    r.update(kw)
    return r


class Base(unittest.TestCase):
    def switch(self, on):
        p = mock.patch.dict(autorun.S["settings"], {"keep_unassigned": on})
        p.start()
        self.addCleanup(p.stop)


class TestOptions(Base):
    def test_reads_engine_settings_on_every_call(self):
        self.switch(False)
        self.assertEqual(attribution.options(), {"keep_unassigned": False})
        with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": True}):
            self.assertEqual(attribution.options(), {"keep_unassigned": True})
        self.assertEqual(attribution.options(), {"keep_unassigned": False})

    def test_missing_key_means_off(self):
        with mock.patch.dict(autorun.S, {"settings": {}}):
            self.assertEqual(attribution.options(), {"keep_unassigned": False})


class TestDecide(Base):
    def test_registered_project_goes_to_the_main_list(self):
        self.assertEqual(attribution.decide(req("a", project="DemoProj"), MINE), {"bucket": "project", "tag": ""})

    def test_registered_project_in_a_direct_chat_also_stays_in_the_main_list(self):
        self.assertEqual(attribution.decide(req("a", project="DemoProj", kind="all-direct"), MINE),
                         {"bucket": "project", "tag": ""})

    def test_direct_chat_with_unregistered_project(self):
        self.assertEqual(attribution.decide(req("a", project="OtherProj", kind="all-direct"), MINE),
                         {"bucket": "unassigned", "tag": "direct"})

    def test_direct_chat_with_unknown_project(self):
        self.assertEqual(attribution.decide(req("a", kind="all-direct"), MINE), {"bucket": "unassigned", "tag": "direct"})

    def test_group_chat_with_unregistered_project(self):
        self.assertEqual(attribution.decide(req("a", project="OtherProj"), MINE),
                         {"bucket": "unassigned", "tag": "unregistered"})

    def test_group_chat_with_unknown_project(self):
        self.assertEqual(attribution.decide(req("a"), MINE), {"bucket": "unassigned", "tag": "unknown"})
        self.assertEqual(attribution.decide(req("a", project="  "), MINE), {"bucket": "unassigned", "tag": "unknown"})

    def test_decide_does_not_depend_on_the_switch(self):
        self.switch(False)
        self.assertEqual(attribution.decide(req("a"), MINE)["bucket"], "unassigned")


class TestPayload(Base):
    def test_switch_off_returns_nothing(self):
        self.switch(False)
        self.assertEqual(attribution.payload([req("a"), req("b", kind="all-direct")], MINE),
                         {"enabled": False, "items": [], "by_project": {}})

    def test_only_unassigned_shown_and_unhandled_items(self):
        self.switch(True)
        reqs = [req("mine", project="DemoProj"),
                req("other", project="OtherProj"),
                req("vetoed", project="OtherProj", show=False),
                req("done", project="OtherProj", handled="12-20 11:00")]
        out = attribution.payload(reqs, MINE)
        self.assertTrue(out["enabled"])
        self.assertEqual([i["message_id"] for i in out["items"]], ["other"])

    def test_item_fields(self):
        self.switch(True)
        it = attribution.payload([req("a", project="OtherProj", chat="甲群", sender="小张")], MINE)["items"][0]
        self.assertEqual(it, {"root": "a", "message_id": "a", "ids": ["a"], "tag": "unregistered", "project": "OtherProj",
                              "chat": "甲群", "sender": "小张", "when": "2026-12-20 10:00:00", "title": "标题 a"})

    def test_title_falls_back_to_the_start_of_the_text(self):
        self.switch(True)
        it = attribution.payload([req("a", ai=None, clean_content="字" * 80)], MINE)["items"][0]
        self.assertEqual(it["title"], "字" * attribution.TITLE_LEN)

    def test_merged_title_wins(self):
        self.switch(True)
        it = attribution.payload([req("a", ai={"title": "旧标题", "merged": {"title": "合并后的标题"}})], MINE)["items"][0]
        self.assertEqual(it["title"], "合并后的标题")

    def test_messages_of_one_request_are_grouped(self):
        self.switch(True)
        reqs = [req("m2", req_root="m1", when="2026-12-20 10:05:00", ai={"is_req": True}),
                req("m1", req_root="m1", when="2026-12-20 10:00:00")]
        items = attribution.payload(reqs, MINE)["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["root"], "m1")
        self.assertEqual(items[0]["ids"], ["m1", "m2"])
        self.assertEqual(items[0]["message_id"], "m1")              # 有提炼标题的那条当代表
        self.assertEqual(items[0]["when"], "2026-12-20 10:05:00")   # 时间取最新一条

    def test_direct_chats_come_first_then_newest_first(self):
        self.switch(True)
        reqs = [req("g-old", project="OtherProj", when="2026-12-20 09:00:00"),
                req("g-new", when="2026-12-20 12:00:00"),
                req("d-old", kind="all-direct", when="2026-12-20 08:00:00"),
                req("d-new", kind="all-direct", when="2026-12-20 11:00:00")]
        self.assertEqual([i["message_id"] for i in attribution.payload(reqs, MINE)["items"]],
                         ["d-new", "d-old", "g-new", "g-old"])

    def test_by_project_counts_unregistered_projects(self):
        self.switch(True)
        reqs = [req("a", project="OtherProj"), req("b", project="OtherProj"), req("c", project="ThirdProj"),
                req("d"), req("e", kind="all-direct", project="OtherProj")]
        self.assertEqual(attribution.payload(reqs, MINE)["by_project"], {"OtherProj": 2, "ThirdProj": 1})

    def test_the_six_kinds_of_filtered_messages_all_show_up(self):
        """验收样本的类型各造一条：打开开关后全部在未归属分组里"""
        self.switch(True)
        reqs = [req("s1", project="OtherProj", chat="别的项目群"),                              # 已知项目未登记的群消息
                req("s2", project="OtherProj", kind="all-direct", chat="小张"),               # 已知项目未登记的单聊
                req("s3", project="ThirdProj", chat="第三个项目群"),                            # 另一个未登记项目的群消息
                req("s4", kind="all-direct", chat="小赵"),                                    # 认不出项目的单聊
                req("s5", sender="构建机器人", chat="播报群"),                                   # 认不出项目的机器人播报
                req("s6", project="LegacyProj", sender="反馈机器人", chat="玩家反馈群")]          # 老项目的玩家反馈
        out = attribution.payload(reqs, MINE)
        self.assertEqual({i["message_id"] for i in out["items"]}, {"s1", "s2", "s3", "s4", "s5", "s6"})
        self.assertEqual({i["message_id"]: i["tag"] for i in out["items"]},
                         {"s1": "unregistered", "s2": "direct", "s3": "unregistered", "s4": "direct",
                          "s5": "unknown", "s6": "unregistered"})

    def test_empty_and_none_input(self):
        self.switch(True)
        self.assertEqual(attribution.payload(None, None)["items"], [])
        self.assertEqual(attribution.payload([], set())["items"], [])


class TestKeepsAndNotify(Base):
    def test_keeps_follows_the_switch(self):
        v = {"is_req": True, "title": "t"}
        self.switch(False)
        self.assertIs(attribution.keeps({}, v), False)
        self.switch(True)
        self.assertIs(attribution.keeps({}, v), True)

    def test_keeps_never_keeps_non_requests(self):
        self.switch(True)
        self.assertIs(attribution.keeps({}, {"is_req": False}), False)
        self.assertIs(attribution.keeps({}, None), False)
        self.assertIs(attribution.keeps({}, {}), False)

    def test_notify_view_prefixes_the_title_on_a_copy(self):
        v = {"is_req": True, "title": "改首页文字", "priority": "高"}
        out = attribution.notify_view(v)
        self.assertEqual(out["title"], "【未归属】改首页文字")
        self.assertEqual(out["priority"], "高")
        self.assertEqual(v["title"], "改首页文字")                      # 原对象不变
        self.assertEqual(attribution.notify_view(out)["title"], "【未归属】改首页文字")   # 不重复加前缀
        self.assertEqual(attribution.notify_view({})["title"], "【未归属】")


class TestJudgeHintAndDigest(Base):
    def test_hint_is_empty_when_off(self):
        self.switch(False)
        self.assertEqual(attribution.judge_hint("小王"), "")

    def test_hint_is_one_bullet_line_when_on(self):
        self.switch(True)
        h = attribution.judge_hint("小王")
        self.assertTrue(h.startswith("- "))
        self.assertTrue(h.endswith("\n"))
        self.assertEqual(h.count("\n"), 1)
        for needle in ("单聊", "小王", "判 true", "project 留空", "仍然判 false"):
            self.assertIn(needle, h)

    def test_digest_lines(self):
        reqs = [req("a", project="OtherProj"), req("b"), req("c", project="DemoProj")]
        self.switch(False)
        self.assertEqual(attribution.digest_lines(reqs, MINE), [])
        self.switch(True)
        lines = attribution.digest_lines(reqs, MINE)
        self.assertEqual(len(lines), 1)
        self.assertIn("未归属：2 条", lines[0])
        self.assertNotIn("\n", lines[0])
        self.assertEqual(attribution.digest_lines([req("c", project="DemoProj")], MINE), [])   # 没有未归属的
        self.assertEqual(attribution.digest_lines(reqs, None), [])                              # 日报没按项目过滤时不算


if __name__ == "__main__":
    unittest.main()


class TestRoles(Base):
    """第二层：职能型角色。角色是配置，没配置时和以前一样。"""

    def setUp(self):
        import conf
        self.conf = conf
        self.dir = tempfile.mkdtemp()
        p = mock.patch.dict(os.environ, {"CSM_ASSISTANT_DATA": self.dir})
        p.start()
        self.addCleanup(p.stop)
        conf._cache.clear()
        self.addCleanup(conf._cache.clear)
        self.switch(True)

    def roles(self, *roles):
        import archive  # noqa: F401
        self.assertEqual(self.conf.put("personal", "roles", list(roles)), (True, "已保存"))

    def test_no_roles_configured_changes_nothing(self):
        self.assertEqual(attribution.decide(req("m1", clean_content="帮忙出个包"), MINE), {"bucket": "unassigned", "tag": "unknown"})

    def test_keyword_hit_assigns_to_role_even_for_unregistered_project(self):
        self.roles({"name": "发版", "keywords": ["出个包", "提审"]})
        d = attribution.decide(req("m1", clean_content="别的项目：帮忙出个包", project="Other"), MINE)
        self.assertEqual(d, {"bucket": "unassigned", "tag": "职能：发版", "role": "发版"})
        self.assertEqual(attribution.decide(req("m2", clean_content="今天吃什么"), MINE)["tag"], "unknown")

    def test_title_also_counts_and_case_is_ignored(self):
        self.roles({"name": "工具链", "keywords": ["Jenkins"]})
        r = req("m1", clean_content="看下这个", ai={"is_req": True, "title": "jenkins 任务挂了"})
        self.assertEqual(attribution.decide(r, MINE)["role"], "工具链")

    def test_role_scope_limits_to_listed_projects_when_project_is_known(self):
        self.roles({"name": "发版", "projects": ["OnlyThis"], "keywords": ["出包"]})
        self.assertEqual(attribution.decide(req("m1", clean_content="出包", project="Other"), MINE)["tag"], "unregistered")
        self.assertEqual(attribution.decide(req("m2", clean_content="出包", project="OnlyThis"), MINE)["role"], "发版")
        self.assertEqual(attribution.decide(req("m3", clean_content="出包", project=""), MINE)["role"], "发版")

    def test_registered_project_and_direct_chat_still_come_first(self):
        self.roles({"name": "发版", "keywords": ["出包"]})
        self.assertEqual(attribution.decide(req("m1", clean_content="出包", project="DemoProj"), MINE)["bucket"], "project")
        self.assertEqual(attribution.decide(req("m2", clean_content="出包", kind=attribution.DIRECT_KIND), MINE)["tag"], "direct")

    def test_payload_shows_role_items_after_direct_and_before_the_rest(self):
        self.roles({"name": "发版", "keywords": ["出包"]})
        reqs = [req("a", clean_content="别的事", when="2026-12-20 12:00:00"),
                req("b", clean_content="出包", when="2026-12-20 09:00:00"),
                req("c", clean_content="问个事", kind=attribution.DIRECT_KIND, when="2026-12-20 08:00:00")]
        items = attribution.payload(reqs, MINE)["items"]
        self.assertEqual([(i["message_id"], i["tag"]) for i in items], [("c", "direct"), ("b", "职能：发版"), ("a", "unknown")])

    def test_malformed_role_is_refused_on_save(self):
        import archive  # noqa: F401
        self.assertFalse(self.conf.put("personal", "roles", [{"keywords": ["x"]}])[0])
        self.assertFalse(self.conf.put("personal", "roles", [{"name": "a", "keywords": "x"}])[0])
