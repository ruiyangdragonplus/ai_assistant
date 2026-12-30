"""补消息：算空档、换算、四档排先后、两段读取、先看清单再勾选、接在监听程序上的几种触发、后台两处的时间范围。
钉钉命令行一律用假的函数，不联网。"""
import json
import os
import sys
import types
import unittest
from datetime import datetime, timedelta

from _xenv import DataDirCase

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import backfill  # noqa: E402
import conf  # noqa: E402
import extend  # noqa: E402
import monitor_dws  # noqa: E402
import store  # noqa: E402

NOW = datetime.now().replace(microsecond=0)
ME, ME_ID = "我", "odid-me"
CFG = {"ignore_chats": ["不看的群"], "ignore_senders": [], "keywords": ["修改", "配置"], "strong_keywords": ["需求"]}


def ago(**kw):
    return (NOW - timedelta(**kw)).strftime(backfill.FMT)


def msg(mid, when, text="随便说一句", sender="张三", sender_id="odid-zs", **extra):
    return dict({"messageId": mid, "createTime": when, "sender": sender, "senderId": sender_id, "text": text,
                 "messageType": "text"}, **extra)


class FakeDws:
    """假的钉钉命令行：按时间窗返回事先放好的会话和消息，记下每一次调用。"""

    def __init__(self, convs=(), msgs=None, at=(), fail=(), incomplete=(), list_error="", at_error="", list_complete=True,
                 old=False):
        self.old = old          # 装成旧版本：列会话不认 --page-all，查 @ 我的不认 --start
        self.convs = [dict(c) for c in convs]
        self.msgs = {k: list(v) for k, v in (msgs or {}).items()}
        self.at = list(at)
        self.fail, self.incomplete = set(fail), set(incomplete)
        self.list_error, self.at_error, self.list_complete = list_error, at_error, list_complete
        self.calls = []

    def __call__(self, args, timeout=60):
        self.calls.append(list(args))
        cmd = args[1]

        def arg(name, default=""):
            return args[args.index(name) + 1] if name in args else default

        if cmd == "+at-me":
            if self.at_error:
                return None, self.at_error
            if "--start" in args:
                if self.old:
                    return None, "钉钉命令行报错：unknown flag: --start"
                return {"messages": [m for m in self.at if (m.get("time") or "") >= arg("--start")], "complete": True}, ""
            cut = (NOW - timedelta(days=int(arg("--days")))).strftime(backfill.FMT)
            return {"messages": [m for m in self.at if (m.get("time") or "") >= cut], "complete": True}, ""
        if cmd == "+recent-conversations":
            if self.list_error:
                return None, self.list_error
            if self.old and "--page-all" in args:
                return None, "钉钉命令行报错：unknown flag: --page-all\nSee 'dws chat +recent-conversations --help' for usage."
            s, e = arg("--start"), arg("--end")
            hit = []
            for c in self.convs:
                times = [m["createTime"] for m in self.msgs.get(c["conversationId"], []) if s <= m["createTime"] < e]
                if times:
                    hit.append(dict(c, latestMessageTime=max(times)))
            return {"data": {"conversations": hit, "complete": self.list_complete}}, ""
        if cmd == "+chat-messages":
            cid = arg("--conversation-id")
            if cid in self.fail:
                return None, "读不到"
            s, e, cap = arg("--start"), arg("--end"), int(arg("--max-items", "1000"))
            got = [m for m in self.msgs.get(cid, []) if s <= m["createTime"] < e][:cap]
            return {"messages": got, "complete": cid not in self.incomplete}, ""
        return None, "没有这条命令"

    def read_order(self):
        return [a[a.index("--conversation-id") + 1] for a in self.calls if a[1] == "+chat-messages"]

    def steps(self):
        return [a[1] for a in self.calls]


def conv(cid, name, typ="group"):
    return {"conversationId": cid, "name": name, "type": typ, "nameKnown": True}


class Base(DataDirCase):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.data, "logs"), exist_ok=True)
        self.logs, self.notes = [], []
        self.mon = types.SimpleNamespace(
            classify=monitor_dws.classify, log=self.logs.append,
            EVENTS_FILE=os.path.join(self.data, "logs", "events.jsonl"),
            MSG_LOG=os.path.join(self.data, "logs", "messages.log"),
            REQ_MD=os.path.join(self.data, "需求记录.md"))
        self.clock = [1000.0]
        self.now = [NOW]

    def on(self, **vals):
        for k, v in dict({"enabled": True}, **vals).items():
            ok, why = conf.put("personal", "backfill." + k, v)
            self.assertTrue(ok, why)

    def live(self, *events):
        with open(self.mon.EVENTS_FILE, "a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")

    def live_msg(self, mid, when, conv_id="g1", kind="all-group", **extra):
        return dict({"t": when, "create_time": when, "message_id": mid, "conversation_id": conv_id, "kind": kind,
                     "chat": "群", "sender": "张三", "sender_odid": "odid-zs", "quoted_sender": "", "content": "x",
                     "mentioned": False, "is_req": False, "reason": "未命中"}, **extra)

    def my_live(self, when="2000-01-01 00:00:00"):
        """实时记录里放一条自己发的，好让程序认出我的标识。"""
        return self.live_msg("mine-0", when, sender=ME, sender_odid=ME_ID, reason="自己发的")

    def events(self):
        if not os.path.exists(self.mon.EVENTS_FILE):
            return []
        with open(self.mon.EVENTS_FILE, encoding="utf-8") as f:
            return [json.loads(ln) for ln in f if ln.strip()]

    def alive(self, when):
        store.save_json(backfill._p("alive.json"), {"t": when})

    def runner(self, dws):
        return backfill.Runner(self.mon, CFG, [ME], {
            "dws": dws, "sync": True, "clock": lambda: self.clock[0], "now": lambda: self.now[0],
            "notify": lambda title, body, **k: self.notes.append(body)})

    def deps(self, dws):
        return {"dws": dws, "cfg": CFG, "my_names": [ME], "classify": monitor_dws.classify,
                "events_file": self.mon.EVENTS_FILE, "now": lambda: NOW}

    def state(self):
        return store.load_json(backfill._p("state.json"), {})

    def preview(self):
        return store.load_json(backfill._p("preview.json"), None)


# ---------------------------------------------------------------- 算空档
class WindowsTest(unittest.TestCase):
    def win(self, last_alive=None, last_event=None, max_days=3, far_days=14, min_gap=5):
        return backfill.windows(NOW, last_alive, last_event, max_days, far_days, min_gap_min=min_gap)

    def test_no_record_means_nothing_to_do(self):
        w = self.win()
        self.assertIsNone(w["near"])
        self.assertTrue(w["why"])

    def test_falls_back_to_the_last_event_time(self):
        w = self.win(last_event=NOW - timedelta(hours=2))
        self.assertEqual(w["near"], (NOW - timedelta(hours=2, minutes=backfill.MARGIN_MIN), NOW))

    def test_short_gap_is_skipped(self):
        self.assertIsNone(self.win(NOW - timedelta(minutes=4))["near"])
        self.assertIsNotNone(self.win(NOW - timedelta(minutes=5))["near"])

    def test_gap_inside_max_days_has_no_far_part(self):
        w = self.win(NOW - timedelta(days=2))
        self.assertEqual(w["near"][0], NOW - timedelta(days=2, minutes=backfill.MARGIN_MIN))
        self.assertIsNone(w["far"])
        self.assertFalse(w["older_skipped"])

    def test_gap_over_max_days_splits_in_two(self):
        w = self.win(NOW - timedelta(days=10))
        self.assertEqual(w["near"], (NOW - timedelta(days=3), NOW))
        self.assertEqual(w["far"], (NOW - timedelta(days=10, minutes=backfill.MARGIN_MIN), NOW - timedelta(days=3)))
        self.assertFalse(w["older_skipped"])

    def test_gap_over_far_days_is_cut_and_reported(self):
        w = self.win(NOW - timedelta(days=40))
        self.assertEqual(w["far"], (NOW - timedelta(days=14), NOW - timedelta(days=3)))
        self.assertTrue(w["older_skipped"])

    def test_far_days_not_above_max_days_means_no_far_part(self):
        w = self.win(NOW - timedelta(days=10), far_days=3)
        self.assertEqual(w["near"], (NOW - timedelta(days=3), NOW))
        self.assertIsNone(w["far"])
        self.assertTrue(w["older_skipped"])

    def test_time_going_backwards_is_refused(self):
        self.assertIsNone(self.win(NOW + timedelta(hours=1))["near"])

    def test_manual_range(self):
        w = backfill.manual_windows(NOW, 2, True, 3, 14)
        self.assertEqual(w["near"], (NOW - timedelta(days=2), NOW))
        self.assertIsNone(w["far"])              # 没选满三天，不带更早的
        w = backfill.manual_windows(NOW, 3, True, 3, 14)
        self.assertEqual(w["far"], (NOW - timedelta(days=14), NOW - timedelta(days=3)))
        self.assertEqual(backfill.manual_windows(NOW, 9, False, 3, 14)["near"][0], NOW - timedelta(days=3))


# ---------------------------------------------------------------- 换算
class ToEventTest(unittest.TestCase):
    G = {"id": "g1", "name": "甲项目沟通群", "type": "group"}
    D = {"id": "d1", "name": "张三", "type": "direct"}

    def ev(self, m, c=None, my_id=ME_ID, **kw):
        return backfill.to_event(m, c or self.G, [ME], my_id, NOW, backfill.NEAR, monitor_dws.classify, CFG, **kw)

    def test_plain_text_in_a_group(self):
        e = self.ev(msg("m1", "2026-01-02 03:04:05", "提个需求：改一下第三关"))
        self.assertEqual((e["message_id"], e["create_time"], e["conversation_id"], e["kind"], e["chat"]),
                         ("m1", "2026-01-02 03:04:05", "g1", "all-group", "甲项目沟通群"))
        self.assertEqual((e["sender"], e["sender_odid"], e["content"]), ("张三", "odid-zs", "提个需求：改一下第三关"))
        self.assertEqual(e["t"], NOW.strftime(backfill.FMT))
        self.assertTrue(e["is_req"])
        self.assertEqual(e["backfill"], "near")
        self.assertFalse(e["mentioned"])

    def test_quote_is_appended_the_way_live_records_do(self):
        e = self.ev(msg("m1", ago(hours=1), "好的", quotedMessage={"sender": "李四", "text": "明天发版"}))
        self.assertEqual(e["content"], "好的\n[引用] 李四: 明天发版")
        self.assertEqual(e["quoted_sender"], "李四")

    def test_mention_by_id_adds_the_name_in_front(self):
        e = self.ev(msg("m1", ago(hours=1), "看一下这个", atOpenDingTalkIds=["x", ME_ID]))
        self.assertTrue(e["mentioned"])
        self.assertEqual(e["content"], f"@{ME} 看一下这个")
        self.assertFalse(self.ev(msg("m2", ago(hours=1), "看一下", atOpenDingTalkIds=["x"]))["mentioned"])

    def test_mention_falls_back_to_the_name_when_my_id_is_unknown(self):
        self.assertTrue(self.ev(msg("m1", ago(hours=1), f"@{ME} 看一下"), my_id="")["mentioned"])
        self.assertFalse(self.ev(msg("m1", ago(hours=1), f"@{ME} 看一下"), my_id="别的标识")["mentioned"])

    def test_direct_chat(self):
        e = self.ev(msg("m1", ago(hours=1), "帮我改一下配置"), self.D)
        self.assertEqual((e["kind"], e["chat"]), ("all-direct", "张三"))
        self.assertTrue(e["is_req"])                       # 单聊加关键词
        mine = self.ev(msg("m2", ago(hours=1), "好的我改", sender=ME, sender_id=ME_ID), self.D)
        self.assertEqual((mine["is_req"], mine["reason"]), (False, "自己发的"))

    def test_conversation_without_a_name(self):
        self.assertEqual(self.ev(msg("m1", ago(hours=1)), {"id": "d9", "name": "", "type": "direct"})["chat"], "张三")
        self.assertEqual(self.ev(msg("m1", ago(hours=1)), {"id": "g9", "name": "", "type": "group"})["chat"], "g9")

    def test_missing_id_or_time_gives_nothing(self):
        self.assertIsNone(self.ev({"createTime": ago(hours=1), "text": "x"}))
        self.assertIsNone(self.ev({"messageId": "m1", "text": "x"}))

    def test_the_other_time_field_and_forced_mention(self):
        m = {"messageId": "m1", "time": "2026-01-02T03:04:05+08:00", "sender": "张三", "senderId": "o", "text": "在吗",
             "conversationId": "g7"}
        e = self.ev(m, {"id": "g7", "name": "某个群", "type": "group"}, at_me=True)
        self.assertEqual(e["create_time"], "2026-01-02 03:04:05")
        self.assertTrue(e["mentioned"])
        self.assertEqual(e["conversation_id"], "g7")


# ---------------------------------------------------------------- 排先后
class RankTest(unittest.TestCase):
    CONVS = [{"id": "g-other", "name": "闲聊", "type": "group", "latest": "2026-01-05"},
             {"id": "g-proj", "name": "甲项目沟通群", "type": "group", "latest": "2026-01-01"},
             {"id": "g-at", "name": "临时群", "type": "group", "latest": "2026-01-02"},
             {"id": "d-old", "name": "李四", "type": "direct", "latest": "2026-01-01"},
             {"id": "d-new", "name": "张三", "type": "direct", "latest": "2026-01-03"}]

    def test_four_tiers_in_order_and_newest_first_inside_a_tier(self):
        kept, beyond = backfill.rank(self.CONVS, {"g-at"}, ["甲项目"])
        self.assertEqual([c["id"] for c in kept], ["d-new", "d-old", "g-at", "g-proj", "g-other"])
        self.assertEqual([c["tier"] for c in kept], [1, 1, 2, 3, 4])
        self.assertEqual(beyond, [])

    def test_scope_cuts_the_later_tiers(self):
        for scope, n in ((1, 2), (2, 3), (3, 4), (4, 5)):
            kept, beyond = backfill.rank(self.CONVS, {"g-at"}, ["甲项目"], scope)
            self.assertEqual((len(kept), len(beyond)), (n, 5 - n))
            self.assertTrue(all(c["tier"] > scope for c in beyond))

    def test_without_mentions_tier_two_is_empty(self):
        kept, _ = backfill.rank(self.CONVS, set(), ["甲项目"])
        self.assertEqual([c["tier"] for c in kept], [1, 1, 3, 4, 4])

    def test_project_words_come_from_my_project_list(self):
        os.environ["CSM_ASSISTANT_DATA"], old = os.path.join(os.path.dirname(__file__), "no-such-dir"), os.environ.get("CSM_ASSISTANT_DATA")
        try:
            self.assertEqual(backfill.project_words(), [])
        finally:
            if old is None:
                os.environ.pop("CSM_ASSISTANT_DATA", None)
            else:
                os.environ["CSM_ASSISTANT_DATA"] = old


class ProjectWordsTest(DataDirCase):
    def test_names_and_aliases_of_two_chars_or_more(self):
        store.save_json(store.path("projects.json"), {"projects": [{"name": "甲项目", "aliases": ["JX", "j"]}, {"name": "乙"}]})
        self.assertEqual(backfill.project_words(), ["甲项目", "JX"])


# ---------------------------------------------------------------- 读近的一段
class FetchTest(Base):
    def setUp(self):
        super().setUp()
        self.convs = [conv("g-other", "闲聊"), conv("g-proj", "甲项目沟通群"), conv("g-at", "临时群"), conv("d1", "张三", "direct"),
                      conv("g-skip", "不看的群")]
        self.msgs = {c["conversationId"]: [msg(c["conversationId"] + "-1", ago(hours=5)), msg(c["conversationId"] + "-2", ago(hours=4))]
                     for c in self.convs}
        self.at = [{"messageId": "g-at-2", "time": ago(hours=4), "conversationId": "g-at", "conversation": "临时群",
                    "sender": "张三", "senderId": "o", "text": "看下"}]
        self.lim = dict(backfill.limits())
        self.start, self.end = NOW - timedelta(days=1), NOW

    def fetch(self, dws, **kw):
        import time as _t
        kw.setdefault("deadline", _t.time() + 100)
        return backfill.fetch(self.start, self.end, dws, self.lim, CFG, ["甲项目"], **kw)

    def test_reads_in_tier_order_and_skips_ignored_chats(self):
        dws = FakeDws(self.convs, self.msgs, self.at)
        got = self.fetch(dws)
        self.assertEqual(dws.read_order(), ["d1", "g-at", "g-proj", "g-other"])
        self.assertEqual([len(c["msgs"]) for c in got["convs"]], [2, 2, 2, 2])
        self.assertEqual(got["unread"], [])
        self.assertTrue([c for c in got["convs"] if c["id"] == "g-at"][0]["at"])

    def test_one_failing_conversation_does_not_stop_the_rest(self):
        got = self.fetch(FakeDws(self.convs, self.msgs, self.at, fail={"g-at"}))
        self.assertEqual([c["id"] for c in got["convs"]], ["d1", "g-proj", "g-other"])
        self.assertEqual([(c["id"], c["why"][:3]) for c in got["unread"]], [("g-at", "没读成")])

    def test_incomplete_conversation_is_marked(self):
        got = self.fetch(FakeDws(self.convs, self.msgs, self.at, incomplete={"d1"}))
        self.assertEqual({c["id"]: c["complete"] for c in got["convs"]}["d1"], False)
        self.lim["max_per_conversation"] = 1
        got = self.fetch(FakeDws(self.convs, self.msgs, self.at))
        self.assertTrue(all(len(c["msgs"]) == 1 and not c["complete"] for c in got["convs"]))

    def test_conversation_limit_cuts_the_later_tiers(self):
        self.lim["max_conversations"] = 2
        got = self.fetch(FakeDws(self.convs, self.msgs, self.at))
        self.assertEqual([c["id"] for c in got["convs"]], ["d1", "g-at"])
        self.assertEqual([(c["id"], c["tier"]) for c in got["unread"]], [("g-proj", 3), ("g-other", 4)])

    def test_scope_leaves_later_tiers_listed_but_unread(self):
        dws = FakeDws(self.convs, self.msgs, self.at)
        got = self.fetch(dws, scope=2)
        self.assertEqual(dws.read_order(), ["d1", "g-at"])
        self.assertEqual({c["id"] for c in got["unread"]}, {"g-proj", "g-other"})

    def test_time_budget(self):
        got = self.fetch(FakeDws(self.convs, self.msgs, self.at), deadline=0)
        self.assertEqual(got["convs"], [])
        self.assertEqual(len(got["unread"]), 4)

    def test_cli_unavailable(self):
        got = self.fetch(FakeDws(self.convs, self.msgs, self.at, list_error="钉钉命令行跑不起来"))
        self.assertEqual(got["error"], "钉钉命令行跑不起来")
        self.assertEqual(got["convs"], [])

    def test_mention_lookup_failing_only_empties_tier_two(self):
        dws = FakeDws(self.convs, self.msgs, self.at, at_error="查不到")
        got = self.fetch(dws)
        self.assertEqual(dws.read_order()[:2], ["d1", "g-proj"])          # 没有第 2 档：有人 @ 我的群落到「其他群」里
        self.assertEqual(set(dws.read_order()[2:]), {"g-at", "g-other"})
        self.assertTrue(any("@ 我" in n for n in got["notes"]))


# ---------------------------------------------------------------- 读更早的一段
class FetchFarTest(Base):
    def setUp(self):
        super().setUp()
        self.start, self.end = NOW - timedelta(days=14), NOW - timedelta(days=3)
        self.convs = [conv("g1", "某个群"), conv("d1", "张三", "direct"), conv("g2", "另一个群")]
        self.msgs = {"g1": [msg("g1-1", ago(days=5)), msg("g1-at", ago(days=5, hours=-1))],
                     "g2": [msg("g2-1", ago(days=6))],
                     "d1": [msg("d1-1", ago(days=4)), msg("d1-new", ago(days=1))]}
        self.at = [{"messageId": "g1-at", "time": ago(days=5, hours=-1), "conversationId": "g1", "conversation": "某个群",
                    "sender": "张三", "senderId": "o", "text": "看下"},
                   {"messageId": "recent-at", "time": ago(days=1), "conversationId": "g2", "conversation": "另一个群",
                    "sender": "张三", "senderId": "o", "text": "这条在三天以内"}]

    def far(self, dws, **kw):
        import time as _t
        return backfill.fetch_far(self.start, self.end, dws, dict(backfill.limits()), CFG, _t.time() + 100, **kw)

    def test_only_mentions_and_direct_chats(self):
        dws = FakeDws(self.convs, self.msgs, self.at)
        got = self.far(dws)
        by = {c["id"]: c for c in got["convs"]}
        self.assertEqual(set(by), {"g1", "d1"})                 # g2 没有落在这一段里的 @ 我，不进来
        self.assertEqual([m["messageId"] for m in by["g1"]["msgs"]], ["g1-at"])     # 群里只要 @ 我的那条
        self.assertEqual([m["messageId"] for m in by["d1"]["msgs"]], ["d1-1"])      # 单聊只要这一段里的
        self.assertEqual(dws.read_order(), ["d1"])              # 群一个都不去读历史
        self.assertTrue(all(c["far"] for c in got["convs"]))

    def test_mentions_only(self):
        got = self.far(FakeDws([conv("g1", "某个群")], {"g1": self.msgs["g1"]}, self.at))
        self.assertEqual([c["id"] for c in got["convs"]], ["g1"])

    def test_direct_only(self):
        got = self.far(FakeDws([conv("d1", "张三", "direct")], {"d1": self.msgs["d1"]}, []))
        self.assertEqual([(c["id"], c["tier"]) for c in got["convs"]], [("d1", 1)])

    def test_listing_failure_still_keeps_the_mentions(self):
        got = self.far(FakeDws(self.convs, self.msgs, self.at, list_error="列不出来"), known_kinds={"g1": "all-group"})
        self.assertEqual([c["id"] for c in got["convs"]], ["g1"])
        self.assertTrue(any("单聊" in n for n in got["notes"]))

    def test_incomplete_listing_is_reported(self):
        got = self.far(FakeDws(self.convs, self.msgs, self.at, list_complete=False))
        self.assertTrue(any("没有列全" in n for n in got["notes"]))


# ---------------------------------------------------------------- 读一遍、数数
class CollectTest(Base):
    def test_counts_and_marks(self):
        self.on()
        self.live(self.my_live(), self.live_msg("g1-1", ago(hours=5)))
        dws = FakeDws([conv("g1", "甲项目沟通群"), conv("d1", "张三", "direct")],
                      {"g1": [msg("g1-1", ago(hours=5)), msg("g1-2", ago(hours=4), "提个需求：改第三关")],
                       "d1": [msg("d1-1", ago(hours=3), "在吗")]})
        res = backfill.collect({"near": (NOW - timedelta(days=1), NOW), "far": None}, self.deps(dws))
        rows = {r["key"]: r for r in res["rows"]}
        self.assertEqual((rows["g1"]["total"], rows["g1"]["new"], rows["g1"]["req"]), (2, 1, 1))
        self.assertEqual((rows["d1"]["total"], rows["d1"]["new"], rows["d1"]["tier"]), (1, 1, 1))
        self.assertEqual([r["message_id"] for r in res["records"]["g1"]], ["g1-2"])
        self.assertEqual(self.events().__len__(), 2)            # 只读不写
        self.assertEqual(backfill.totals(res["rows"], res["records"]),
                         {"conversations": 2, "new": 2, "req": 1, "worth": 2, "unread": 0, "incomplete": 0})

    def test_group_name_follows_what_live_records_already_use(self):
        self.on()
        self.live(self.my_live(), self.live_msg("x-1", ago(days=2), conv_id="g1", chat="甲项目沟通群（旧名）"),
                  self.live_msg("y-1", ago(days=2), conv_id="d1", kind="all-direct", chat="我"))
        dws = FakeDws([conv("g1", "改过名字的群"), conv("d1", "张三", "direct")],
                      {"g1": [msg("g1-2", ago(hours=4))], "d1": [msg("d1-1", ago(hours=3))]})
        res = backfill.collect({"near": (NOW - timedelta(days=1), NOW), "far": None}, self.deps(dws))
        self.assertEqual(res["records"]["g1"][0]["chat"], "甲项目沟通群（旧名）")
        self.assertEqual(res["records"]["d1"][0]["chat"], "张三")          # 单聊不换

    def test_older_command_line_without_the_newer_flags_still_works(self):
        self.on()
        self.live(self.my_live())
        backfill._NO_FLAG.clear()
        self.addCleanup(backfill._NO_FLAG.clear)
        dws = FakeDws([conv("g1", "甲项目沟通群"), conv("d1", "张三", "direct")],
                      {"g1": [msg("g1-2", ago(hours=4))], "d1": [msg("d1-1", ago(hours=3))]},
                      at=[{"messageId": "g1-2", "time": ago(hours=4), "conversationId": "g1", "conversation": "甲项目沟通群",
                           "sender": "张三", "senderId": "odid-zs", "text": "随便说一句"},
                          {"messageId": "old", "time": ago(hours=40), "conversationId": "g9", "conversation": "别的群",
                           "sender": "张三", "senderId": "odid-zs", "text": "更早的"}], old=True)
        win = {"near": (NOW - timedelta(days=1), NOW), "far": None}
        res = backfill.collect(win, self.deps(dws))
        self.assertEqual(res["error"], "")
        self.assertEqual(sorted(res["records"]), ["d1", "g1"])
        self.assertEqual([r["tier"] for r in res["rows"] if r["key"] == "g1"], [2])      # @ 我的照样认得出
        lists = [a for a in dws.calls if a[1] == "+recent-conversations"]
        self.assertEqual(["--page-all" in a for a in lists], [True, False])               # 试一次，不认就去掉
        backfill.collect(win, self.deps(dws))
        lists = [a for a in dws.calls if a[1] == "+recent-conversations"]
        self.assertEqual(["--page-all" in a for a in lists], [True, False, False])        # 记住了，不再试
        self.assertTrue(all("--start" not in a for a in dws.calls if a[1] == "+at-me"))

    def test_at_me_asked_by_days_is_cut_at_the_start(self):
        got, err, _ = backfill._at_me(FakeDws(at=[{"messageId": "a", "time": ago(hours=30)},
                                                 {"messageId": "b", "time": ago(hours=2)}]), NOW - timedelta(hours=6), NOW)
        self.assertEqual((err, [m["messageId"] for m in got]), ("", ["b"]))

    def test_far_part_goes_after_the_first_two_tiers(self):
        self.on()
        self.live(self.my_live())
        convs = [conv("d1", "张三", "direct"), conv("g-proj", "甲项目沟通群"), conv("d-old", "李四", "direct")]
        msgs = {"d1": [msg("d1-1", ago(hours=3))], "g-proj": [msg("p-1", ago(hours=2))], "d-old": [msg("o-1", ago(days=6))]}
        store.save_json(store.path("projects.json"), {"projects": [{"name": "甲项目"}]})
        dws = FakeDws(convs, msgs)
        win = {"near": (NOW - timedelta(days=3), NOW), "far": (NOW - timedelta(days=10), NOW - timedelta(days=3))}
        res = backfill.collect(win, self.deps(dws))
        self.assertEqual(dws.read_order(), ["d1", "d-old", "g-proj"])
        self.assertEqual({r["key"]: r["far"] for r in res["rows"]}, {"d1": False, "far:d-old": True, "g-proj": False})
        self.assertEqual(res["records"]["far:d-old"][0]["backfill"], "far")
        self.assertEqual(dws.steps().count("+recent-conversations"), 2)         # 近的、更早的各列一次，不重复列


# ---------------------------------------------------------------- 接在监听程序上
class RunnerTest(Base):
    def world(self):
        self.live(self.my_live(), self.live_msg("g1-1", ago(hours=5)))
        return FakeDws([conv("g1", "甲项目沟通群"), conv("d1", "张三", "direct"), conv("g-skip", "不看的群")],
                       {"g1": [msg("g1-1", ago(hours=5)), msg("g1-2", ago(hours=4), "提个需求：改第三关")],
                        "d1": [msg("d1-1", ago(hours=3), "在吗")],
                        "g-skip": [msg("s-1", ago(hours=3), "提个需求")]})

    def test_off_by_default_only_keeps_the_heartbeat(self):
        dws = self.world()
        self.alive(ago(hours=8))
        r = self.runner(dws)
        self.assertEqual(r.tick(set(), {}), [])
        self.assertEqual(dws.calls, [])
        self.assertEqual(len(self.events()), 2)
        self.assertEqual(store.load_json(backfill._p("alive.json"), {})["t"], NOW.strftime(backfill.FMT))
        self.assertFalse(os.path.exists(backfill._p("state.json")))

    def test_startup_fills_the_gap(self):
        self.on()
        dws = self.world()
        self.alive(ago(hours=8))
        r = self.runner(dws)
        written = r.tick(set(), {})
        self.assertEqual(sorted(written), ["d1-1", "g1-2"])
        ev = self.events()
        self.assertEqual([e["message_id"] for e in ev], ["mine-0", "g1-1", "g1-2", "d1-1"])     # 已有的不重写，按时间先后写
        self.assertTrue(all(e["backfill"] == "near" for e in ev[2:]))
        self.assertNotIn("g-skip", dws.read_order())                                            # 忽略的会话不读
        start = next(a[a.index("--start") + 1] for a in dws.calls if a[1] == "+recent-conversations")
        self.assertEqual(start, ago(hours=8, minutes=backfill.MARGIN_MIN))
        last = self.state()["last"]
        self.assertEqual((last["mode"], last["totals"]["new"], last["totals"]["req"]), ("auto", 2, 1))
        self.assertEqual(self.notes, ["补回 2 条关闭期间的消息，其中 1 条可能是需求"])
        with open(self.mon.MSG_LOG, encoding="utf-8") as f:
            self.assertEqual(f.read().count("补回来的"), 2)
        with open(self.mon.REQ_MD, encoding="utf-8") as f:
            self.assertIn(ago(hours=4)[:16], f.read())                                          # 需求记录用消息本来的时间
        self.assertEqual(r.tick(set(), {}), [])                                                 # 第二圈不再补
        self.assertEqual(len(self.notes), 1)

    def test_nothing_new_means_no_notice(self):
        self.on()
        self.live(self.my_live(), self.live_msg("g1-1", ago(hours=5)))
        self.alive(ago(hours=8))
        r = self.runner(FakeDws([conv("g1", "群")], {"g1": [msg("g1-1", ago(hours=5))]}))
        self.assertEqual(r.tick(set(), {}), [])
        self.assertEqual(self.notes, [])
        self.assertEqual(self.state()["last"]["totals"]["new"], 0)

    def test_messages_the_live_side_already_has_are_skipped_at_write_time(self):
        self.on()
        dws = self.world()
        self.alive(ago(hours=8))
        written = self.runner(dws).tick({"g1-2"}, {"d1-1": (0, "all-direct", {})})
        self.assertEqual(written, [])
        self.assertEqual(len(self.events()), 2)

    def test_short_gap_does_nothing(self):
        self.on()
        dws = self.world()
        self.alive(ago(minutes=2))
        self.assertEqual(self.runner(dws).tick(set(), {}), [])
        self.assertEqual(dws.calls, [])

    def test_cli_failure_is_recorded_and_harmless(self):
        self.on()
        self.alive(ago(hours=8))
        r = self.runner(FakeDws(list_error="钉钉命令行跑不起来"))
        self.assertEqual(r.tick(set(), {}), [])
        self.assertEqual(self.state()["last"]["error"], "钉钉命令行跑不起来")
        self.assertEqual(self.notes, [])

    def test_waking_from_sleep_fills_the_slept_part(self):
        self.on()
        dws = self.world()
        self.alive(ago(minutes=1))
        r = self.runner(dws)
        r.tick(set(), {})
        self.assertEqual(dws.calls, [])
        self.clock[0] += 3 * 3600                    # 主循环隔了三个小时才转下一圈
        r.tick(set(), {})
        start = next(a[a.index("--start") + 1] for a in dws.calls if a[1] == "+recent-conversations")
        self.assertEqual(start, ago(hours=3, minutes=backfill.MARGIN_MIN))

    def test_periodic_recheck(self):
        self.on(recheck_min=30)
        dws = self.world()
        self.alive(ago(minutes=1))
        r = self.runner(dws)
        r.tick(set(), {})
        self.clock[0] += 60
        self.now[0] = NOW + timedelta(minutes=10)
        r.tick(set(), {})
        self.assertEqual(dws.calls, [])
        self.now[0] = NOW + timedelta(minutes=31)
        self.clock[0] += 60
        r.tick(set(), {})
        self.assertIn("+recent-conversations", dws.steps())
        self.assertEqual(self.state()["last"]["mode"], "recheck")

    def test_switch_turned_on_later_runs_the_startup_fill_then(self):
        dws = self.world()
        self.alive(ago(hours=8))
        r = self.runner(dws)
        r.tick(set(), {})
        self.assertEqual(dws.calls, [])
        self.on()
        self.assertEqual(sorted(r.tick(set(), {})), ["d1-1", "g1-2"])

    def test_switch_turned_on_long_after_a_short_stop_does_not_fill(self):
        dws = self.world()
        self.alive(ago(minutes=2))                  # 只停了两分钟
        r = self.runner(dws)
        r.tick(set(), {})
        self.now[0] = NOW + timedelta(hours=3)      # 三个小时以后才打开开关
        self.clock[0] += 60
        self.on()
        self.assertEqual(r.tick(set(), {}), [])
        self.assertEqual(dws.calls, [])
        self.assertIsNone(self.state().get("last"))

    def test_switch_turned_on_long_after_a_long_stop_fills_from_the_stop(self):
        dws = self.world()
        self.alive(ago(hours=8))
        r = self.runner(dws)
        r.tick(set(), {})
        self.now[0] = NOW + timedelta(minutes=4)
        self.clock[0] += 60
        self.on()
        self.assertEqual(sorted(r.tick(set(), {})), ["d1-1", "g1-2"])
        start = next(a[a.index("--start") + 1] for a in dws.calls if a[1] == "+recent-conversations")
        self.assertEqual(start, ago(hours=8, minutes=backfill.MARGIN_MIN))

    def test_first_run_without_heartbeat_uses_the_last_record_at_startup(self):
        dws = self.world()
        self.live(self.my_live(), self.live_msg("x-9", ago(minutes=1), conv_id="g1"))     # 启动前一分钟还有消息
        r = self.runner(dws)
        r.tick(set(), {})
        self.live(self.live_msg("x-10", ago(minutes=-1), conv_id="g1"))                   # 启动以后照常进消息
        self.now[0] = NOW + timedelta(hours=2)
        self.clock[0] += 60
        self.on()
        self.assertEqual(r.tick(set(), {}), [])     # 没停过，开关打开得再晚也不补
        self.assertEqual(dws.calls, [])

    # ---- 监听程序自己会补收的那段让给它
    def host(self, hours=24):
        self.mon.FILL_MAX_SEC = hours * 3600
        self.mon.fetch_history = lambda start: ([], True)

    def test_gap_inside_what_the_listener_fills_itself_is_left_to_it(self):
        self.on()
        self.host()
        dws = self.world()
        self.alive(ago(hours=8))
        r = self.runner(dws)
        self.assertEqual(r.tick(set(), {}), [])
        self.assertEqual(dws.calls, [])
        self.assertIsNone(self.state().get("last"))
        self.assertEqual(store.load_json(backfill._p("alive.json"), {}).get("host_fill_sec"), 24 * 3600)

    def test_longer_gap_only_fills_the_part_the_listener_does_not_reach(self):
        self.on()
        self.host()
        self.live(self.my_live())
        dws = FakeDws([conv("g1", "甲项目沟通群"), conv("d1", "张三", "direct")],
                      {"g1": [msg("g1-old", ago(hours=50), "提个需求：改第三关"), msg("g1-new", ago(hours=4))],
                       "d1": [msg("d1-new", ago(hours=3), "在吗")]})
        self.alive(ago(hours=60))
        r = self.runner(dws)
        self.assertEqual(r.tick(set(), {}), ["g1-old"])              # 一天以内的那两条留给监听程序自己补
        end = next(a[a.index("--end") + 1] for a in dws.calls if a[1] == "+recent-conversations")
        self.assertEqual(end, ago(hours=24, minutes=-backfill.HOST_OVERLAP_MIN))

    def test_manual_look_is_not_limited_by_what_the_listener_fills(self):
        self.on()
        self.host()
        self.look(self.world())
        self.assertEqual({r["key"]: r["new"] for r in self.preview()["rows"]}, {"d1": 1, "g1": 1})

    def test_status_tells_how_long_the_listener_fills_itself(self):
        self.on()
        self.host(hours=12)
        r = self.runner(self.world())
        r.tick(set(), {})
        self.assertEqual(backfill.status()["host_fill_hours"], 12.0)

    def test_limit_keeps_the_unread_ones_in_the_list(self):
        self.on(max_conversations=1)
        dws = self.world()
        self.alive(ago(hours=8))
        r = self.runner(dws)
        self.assertEqual(r.tick(set(), {}), ["d1-1"])               # 只读了单聊
        pv = self.preview()
        self.assertEqual([(x["key"], x["read"]) for x in pv["rows"]], [("g1", False)])
        self.assertFalse(pv["cached"])
        self.assertIn("还有 1 个会话没有补", self.notes[0])
        # 在清单里勾上它，接着补
        store.save_json(backfill._p("request.json"), {"kind": "apply", "id": pv["id"], "convs": ["g1"]})
        self.clock[0] += 1
        self.assertEqual(r.tick(set(), {}), ["g1-2"])
        self.assertIsNone(self.preview())

    # ---- 先看清单再勾选
    def look(self, dws, **req):
        self.alive(ago(minutes=1))
        r = self.runner(dws)
        r.tick(set(), {})
        store.save_json(backfill._p("request.json"), dict({"kind": "preview", "days": 1}, **req))
        self.clock[0] += 1
        r.tick(set(), {})
        return r

    def test_preview_writes_nothing_and_counts(self):
        self.on()
        dws = self.world()
        self.look(dws)
        self.assertEqual(len(self.events()), 2)
        pv = self.preview()
        self.assertTrue(pv["cached"])
        self.assertEqual({r["key"]: (r["total"], r["new"], r["req"]) for r in pv["rows"]}, {"d1": (1, 1, 0), "g1": (2, 1, 1)})
        self.assertEqual(self.state()["looked"]["totals"]["new"], 2)
        self.assertNotIn("last", self.state())
        self.assertEqual(self.notes, [])
        self.assertFalse(os.path.exists(backfill._p("request.json")))

    def test_apply_writes_only_the_picked_ones_without_reading_again(self):
        self.on()
        dws = self.world()
        r = self.look(dws)
        reads = len(dws.calls)
        store.save_json(backfill._p("request.json"), {"kind": "apply", "id": self.preview()["id"], "convs": ["g1"]})
        self.clock[0] += 1
        self.assertEqual(r.tick(set(), {}), ["g1-2"])
        self.assertEqual(len(dws.calls), reads)                     # 没有再去读历史
        self.assertEqual([e["message_id"] for e in self.events()], ["mine-0", "g1-1", "g1-2"])
        self.assertEqual(self.state()["last"]["totals"]["new"], 1)

    def test_rows_not_picked_stay_in_the_list_with_what_was_read(self):
        self.on()
        dws = self.world()
        r = self.look(dws)
        first = self.preview()
        reads = len(dws.calls)
        store.save_json(backfill._p("request.json"), {"kind": "apply", "id": first["id"], "convs": ["g1"]})
        self.clock[0] += 1
        r.tick(set(), {})
        pv = self.preview()
        self.assertEqual([(x["key"], x["read"], x["new"]) for x in pv["rows"]], [("d1", True, 1)])
        self.assertTrue(pv["cached"])
        self.assertEqual(pv["t"], first["t"])                       # 过期时间还是从「先看看」那一刻算
        self.assertNotEqual(pv["id"], first["id"])                  # 旧的那份勾选不能再提交一遍
        store.save_json(backfill._p("request.json"), {"kind": "apply", "id": pv["id"], "convs": ["d1"]})
        self.clock[0] += 1
        self.assertEqual(r.tick(set(), {}), ["d1-1"])
        self.assertEqual(len(dws.calls), reads)                     # 两次都没有再去读历史
        self.assertIsNone(self.preview())                           # 都补完了，清单才删掉

    def test_apply_dedups_again_at_write_time(self):
        self.on()
        r = self.look(self.world())
        self.live(self.live_msg("g1-2", ago(hours=4)))              # 看完清单以后，实时那边自己收到了这条
        store.save_json(backfill._p("request.json"), {"kind": "apply", "id": self.preview()["id"], "convs": ["g1", "d1"]})
        self.clock[0] += 1
        self.assertEqual(r.tick(set(), {}), ["d1-1"])
        self.assertEqual([e["message_id"] for e in self.events()].count("g1-2"), 1)

    def test_expired_preview_is_refused(self):
        self.on(preview_keep_min=10)
        r = self.look(self.world())
        pid = self.preview()["id"]
        self.now[0] = NOW + timedelta(minutes=11)
        store.save_json(backfill._p("request.json"), {"kind": "apply", "id": pid, "convs": ["g1"]})
        self.clock[0] += 1
        self.assertEqual(r.tick(set(), {}), [])
        self.assertEqual(len(self.events()), 2)
        self.assertIn("过期", self.state()["notice"]["msg"])
        self.assertIsNone(self.preview())

    def test_stale_preview_id_is_refused(self):
        self.on()
        r = self.look(self.world())
        store.save_json(backfill._p("request.json"), {"kind": "apply", "id": "别的清单", "convs": ["g1"]})
        self.clock[0] += 1
        self.assertEqual(r.tick(set(), {}), [])
        self.assertIn("重新看一遍", self.state()["notice"]["msg"])

    def test_run_now_request(self):
        self.on(scope=1)
        dws = self.world()
        self.alive(ago(minutes=1))
        r = self.runner(dws)
        r.tick(set(), {})
        store.save_json(backfill._p("request.json"), {"kind": "run", "days": 1})
        self.clock[0] += 1
        self.assertEqual(r.tick(set(), {}), ["d1-1"])               # 现在补一次按设置的范围：只补单聊
        self.assertEqual([x["key"] for x in self.preview()["rows"]], ["g1"])
        self.assertEqual(self.state()["last"]["mode"], "manual")

    def test_far_part_end_to_end(self):
        self.on()
        self.live(self.my_live())
        dws = FakeDws([conv("g1", "某个群"), conv("d-old", "李四", "direct")],
                      {"g1": [msg("g1-old", ago(days=6), "群里的闲聊"), msg("g1-at", ago(days=5), "这个要改")],
                       "d-old": [msg("o-1", ago(days=7), "帮我改一下配置")]},
                      at=[{"messageId": "g1-at", "time": ago(days=5), "conversationId": "g1", "conversation": "某个群",
                           "sender": "张三", "senderId": "o", "text": "这个要改", "atOpenDingTalkIds": [ME_ID]}])
        self.alive(ago(days=10))
        written = self.runner(dws).tick(set(), {})
        self.assertEqual(sorted(written), ["g1-at", "o-1"])         # 三天以前：群里只进 @ 我的，单聊都进
        far = {e["message_id"]: e for e in self.events() if e.get("backfill") == "far"}
        self.assertEqual(set(far), {"g1-at", "o-1"})
        self.assertTrue(far["g1-at"]["mentioned"])
        self.assertEqual(far["g1-at"]["kind"], "all-group")
        since = (NOW - timedelta(days=3)).strftime("%Y-%m-%d")
        self.assertTrue(all(backfill.keep(e, since) for e in far.values()))

    def test_attach_never_raises(self):
        self.assertEqual(backfill.attach(None, None, None, {"clock": lambda: 1 / 0}).tick(set(), {}), [])


# ---------------------------------------------------------------- 后台读实时记录的两处
class KeepAndSortTest(unittest.TestCase):
    def test_keep(self):
        since = "2026-01-10"
        self.assertTrue(backfill.keep({"create_time": "2026-01-10 00:00:00"}, since))
        self.assertFalse(backfill.keep({"create_time": "2026-01-09 23:59:59", "t": "2026-01-12 08:00:00"}, since))
        self.assertFalse(backfill.keep({"create_time": "2026-01-01 08:00:00", "t": "2026-01-12 08:00:00", "backfill": "near"}, since))
        self.assertTrue(backfill.keep({"create_time": "2026-01-01 08:00:00", "t": "2026-01-12 08:00:00", "backfill": "far"}, since))
        self.assertFalse(backfill.keep({"create_time": "2026-01-01 08:00:00", "t": "2026-01-09 08:00:00", "backfill": "far"}, since))
        self.assertTrue(backfill.keep({"t": "2026-01-11 08:00:00"}, since))

    def line(self, mid, when, **extra):
        return json.dumps(dict({"message_id": mid, "create_time": when}, **extra), ensure_ascii=False) + "\n"

    def test_lines_without_backfilled_records_are_returned_as_they_are(self):
        lines = [self.line("b", "2026-01-02 00:00:00"), self.line("a", "2026-01-01 00:00:00"), self.line("a", "2026-01-01 00:00:00")]
        self.assertIs(backfill.sort_lines(lines), lines)

    def test_lines_with_backfilled_records_are_put_in_time_order_and_deduped(self):
        lines = [self.line("a", "2026-01-01 10:00:00"), self.line("c", "2026-01-01 12:00:00"), "坏行\n",
                 self.line("b", "2026-01-01 11:00:00", backfill="near"), self.line("c", "2026-01-01 12:00:00", backfill="near")]
        got = backfill.sort_lines(lines)
        ids = [json.loads(ln)["message_id"] for ln in got if ln.startswith("{")]
        self.assertEqual(ids, ["a", "b", "c"])
        self.assertEqual(len(got), 4)                               # 坏行留着，让原来的代码照旧跳过


class DownstreamTest(Base):
    """研判和需求列表读实时记录的地方：没有补回来的记录时和原来一样；有的话按消息时间排好，更早补回来的按补的时刻算。"""

    def rows(self):
        mk = lambda mid, when, **kw: self.live_msg(mid, when, content="提个需求：改一下配置", is_req=True, reason="强关键词:需求", **kw)
        return [mk("a", ago(hours=30)), mk("b", ago(hours=20)), mk("c", ago(hours=10)), mk("old", ago(days=9))]

    def recent(self, rows):
        import refine
        from unittest import mock
        with open(self.mon.EVENTS_FILE, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(e, ensure_ascii=False) + "\n" for e in rows)
        with mock.patch.object(refine, "EVENTS", self.mon.EVENTS_FILE):
            return [e["message_id"] for e in refine.recent_events()], refine.candidates()

    def test_without_backfilled_records_nothing_changes(self):
        ids, _ = self.recent(self.rows())
        self.assertEqual(ids, ["a", "b", "c"])                      # 九天前的不在范围里，先后照文件里的
        a, b, c, old = self.rows()
        self.assertEqual(self.recent([c, a, b, old])[0], ["c", "a", "b"])

    def test_backfilled_records_are_read_in_time_order_with_the_right_context(self):
        a, b, c, old = self.rows()
        ids, (cands, ctx) = self.recent([a, c, dict(b, backfill="near", t=ago(minutes=1)), dict(b, backfill="near")])
        self.assertEqual(ids, ["a", "b", "c"])                      # 补回来的 b 排回 a 和 c 中间，写了两遍的只算一条
        self.assertEqual([e["message_id"] for e in ctx["c"]], ["a", "b"])
        self.assertEqual([e["message_id"] for e in ctx["b"]], ["a"])

    def test_far_records_count_from_the_moment_they_were_filled(self):
        a, b, c, old = self.rows()
        self.assertEqual(self.recent([a, dict(old, backfill="near", t=ago(minutes=1))])[0], ["a"])
        self.assertEqual(self.recent([a, dict(old, backfill="far", t=ago(minutes=1))])[0], ["old", "a"])
        self.assertEqual(self.recent([a, dict(old, backfill="far", t=ago(days=5))])[0], ["a"])     # 补了超过三天，不再出现

    def test_requirement_list_shows_far_records(self):
        import server
        a, b, c, old = [dict(e, kind="all-direct", conversation_id="d1", chat="张三") for e in self.rows()]     # 单聊：规则这一道就算需求
        with open(self.mon.EVENTS_FILE, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(e, ensure_ascii=False) + "\n"
                         for e in [a, old, dict(old, message_id="old-far", backfill="far", t=ago(minutes=1))])
        before = server.EVENTS
        server.EVENTS = self.mon.EVENTS_FILE
        try:
            server.collect_messages()
            got = {r["message_id"] for r in server.data["requirements"]}
        finally:
            server.EVENTS = before
        self.assertIn("a", got)
        self.assertIn("old-far", got)
        self.assertNotIn("old", got)

    def test_listener_is_wired(self):
        import inspect
        src = inspect.getsource(monitor_dws.main)
        self.assertIn("msgfill.attach(", src)       # 导入时换了名字：监听程序里另有一个叫 backfill 的函数
        self.assertIn(".tick(seen_set, pending)", src)
        self.assertIs(monitor_dws.msgfill, backfill)
        self.assertTrue(callable(monitor_dws.backfill))          # 主线自己的补收还在，没有被顶掉


# ---------------------------------------------------------------- 面板的接口
class ApiTest(Base):
    def test_everything_is_off_by_default(self):
        for method, path in (("GET", "/api/x/backfill/status"), ("GET", "/api/x/backfill/preview"),
                             ("POST", "/api/x/backfill/request"), ("POST", "/api/x/backfill/apply")):
            code, obj = extend.call(method, path, {}, {"kind": "run", "days": 1})
            self.assertEqual((code, obj["ok"], obj["enabled"], obj["msg"]), (200, False, False, backfill.OFF_MSG))
        self.assertFalse(os.path.exists(backfill._p("request.json")))

    def test_feature_is_registered(self):
        self.assertIn("backfill", extend.FEATURES)
        self.assertTrue(conf.defined("backfill.enabled"))
        self.assertIs(conf.get("backfill.enabled"), False)

    def test_request_needs_a_running_listener_and_a_sane_range(self):
        self.on()
        code, obj = extend.call("POST", "/api/x/backfill/request", {}, {"kind": "preview", "days": 1})
        self.assertFalse(obj["ok"])
        self.assertIn("监听程序", obj["msg"])
        store.save_json(backfill._p("alive.json"), {"t": datetime.now().strftime(backfill.FMT)})
        for bad in ({"kind": "别的"}, {"kind": "run", "days": 0}, {"kind": "run", "days": 9}, {"kind": "run", "days": "x"}):
            self.assertFalse(extend.call("POST", "/api/x/backfill/request", {}, bad)[1]["ok"], bad)
        code, obj = extend.call("POST", "/api/x/backfill/request", {}, {"kind": "preview", "days": 2, "far": True})
        self.assertTrue(obj["ok"], obj)
        req = store.load_json(backfill._p("request.json"), {})
        self.assertEqual((req["kind"], req["days"], req["far"]), ("preview", 2, True))
        self.assertFalse(extend.call("POST", "/api/x/backfill/request", {}, {"kind": "run", "days": 1})[1]["ok"])     # 上一个还没处理

    def test_status_and_preview_do_not_leak_message_text(self):
        self.on()
        store.save_json(backfill._p("alive.json"), {"t": datetime.now().strftime(backfill.FMT)})
        store.save_json(backfill._p("preview.json"), {
            "id": "p1", "t": datetime.now().strftime(backfill.FMT), "cached": True, "start": "a", "end": "b", "far": None,
            "rows": [{"key": "g1", "id": "g1", "name": "群", "type": "group", "tier": 3, "far": False, "at": False,
                      "read": True, "complete": True, "total": 2, "new": 1, "req": 1, "why": ""}],
            "records": {"g1": [{"message_id": "m", "content": "消息正文"}]}})
        code, obj = extend.call("GET", "/api/x/backfill/preview")
        self.assertEqual(obj["preview"]["rows"][0]["new"], 1)
        self.assertNotIn("消息正文", json.dumps(obj, ensure_ascii=False))
        self.assertGreater(obj["preview"]["expires_in"], 0)
        st = extend.call("GET", "/api/x/backfill/status")[1]
        self.assertTrue(st["alive"])
        self.assertEqual(st["max_days"], 3)
        ok = extend.call("POST", "/api/x/backfill/apply", {}, {"id": "p1", "convs": ["g1"]})[1]
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(store.load_json(backfill._p("request.json"), {})["convs"], ["g1"])

    def test_apply_is_refused_for_unknown_or_expired_lists(self):
        self.on(preview_keep_min=1)
        store.save_json(backfill._p("alive.json"), {"t": datetime.now().strftime(backfill.FMT)})
        old = (datetime.now() - timedelta(minutes=5)).strftime(backfill.FMT)
        store.save_json(backfill._p("preview.json"), {"id": "p1", "t": old, "cached": True, "rows": [{"key": "g1"}], "records": {}})
        self.assertIn("过期", extend.call("POST", "/api/x/backfill/apply", {}, {"id": "p1", "convs": ["g1"]})[1]["msg"])
        self.assertFalse(extend.call("POST", "/api/x/backfill/apply", {}, {"id": "p1", "convs": []})[1]["ok"])
        self.assertTrue(extend.call("GET", "/api/x/backfill/preview")[1]["preview"]["expired"])


if __name__ == "__main__":
    unittest.main()
