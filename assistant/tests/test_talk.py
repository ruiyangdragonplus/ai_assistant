"""第 6 步：回复策略与标识、时间预估、定时任务、交还。模型、复核、卡片、构建都是假的函数，数据是合成的。"""
import json
import os
import re
import time
from datetime import datetime

from _xenv import DataDirCase
import conf
import estimate
import extend
import handback
import opcatalog
import oplog
import replypolicy
import runner
import schedule

P = "DemoProj"
DASH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard")


class TestMarker(DataDirCase):
    def test_mark_appends_once(self):
        m = replypolicy.DEFAULT_MARKER
        self.assertEqual(replypolicy.mark("好的，今天处理"), "好的，今天处理\n" + m)
        self.assertEqual(replypolicy.mark(replypolicy.mark("好的")), "好的\n" + m)
        self.assertEqual(replypolicy.mark("好的\n" + m + "  \n"), "好的\n" + m)
        self.assertEqual(replypolicy.mark(""), "")
        self.assertEqual(replypolicy.mark("   "), "   ")

    def test_marker_text_can_change_but_not_vanish(self):
        ok, why = conf.put("personal", "reply.marker", "〔助手代发〕")
        self.assertTrue(ok, why)
        self.assertEqual(replypolicy.mark("好的"), "好的\n〔助手代发〕")
        for bad in ("", "   "):
            ok, why = conf.put("personal", "reply.marker", bad)
            self.assertFalse(ok)
        self.assertEqual(replypolicy.marker(), "〔助手代发〕")

    def test_no_switch_exists(self):
        keys = [d["key"] for d in conf.describe(None)]
        self.assertIn("reply.marker", keys)
        self.assertEqual([k for k in keys if k.startswith("reply.") and ("enable" in k or "off" in k)], [])


class TestSendPaths(DataDirCase):
    """把关：往钉钉发消息的每个地方都要在下面这张清单里；发给别人的必须过标识。"""
    SEND = re.compile(r'"(?:\+messages-reply|\+messages-send)"|"message",\s*"send"')
    KNOWN = {                       # 文件 → 是不是发给别人的
        "reply.py": True,           # 回复
        "server.py": True,          # 催办
        "extras.py": False,         # 摘要发给使用者本人
    }

    def test_every_send_path_is_known_and_marked(self):
        found = {}
        for name in sorted(os.listdir(DASH)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(DASH, name), encoding="utf-8") as f:
                src = f.read()
            if self.SEND.search(src):
                found[name] = src
        self.assertEqual(sorted(found), sorted(self.KNOWN), "发消息的地方变了：新加的发送路径要过 replypolicy.mark，再登记到这张清单")
        for name, outward in self.KNOWN.items():
            if not outward:
                continue
            src = found[name]
            for m in self.SEND.finditer(src):
                head = src[:m.start()]
                fn_start = max(head.rfind("\ndef "), 0)
                self.assertIn("replypolicy.mark(", src[fn_start:m.start()], f"{name} 里有一处发送没有先加标识")

    def test_reply_send_marks_before_the_idempotency_key(self):
        import reply
        seen = []
        old = reply._dws
        reply._dws = lambda args, timeout=60: (seen.append(args), (0, {"data": {"deliveryStatus": "delivered", "messageId": "m1"}}))[1]
        try:
            ok, st, _ = reply.send("msgDEMO1", "好的，今天处理", [], True)
            reply.send("msgDEMO1", "好的，今天处理\n" + replypolicy.DEFAULT_MARKER, [], True)
        finally:
            reply._dws = old
        self.assertEqual((ok, st), (True, "delivered"))
        body = lambda a: a[a.index("--content") + 1]                    # noqa: E731
        key = lambda a: a[a.index("--idempotency-key") + 1]             # noqa: E731
        self.assertTrue(body(seen[0]).endswith("\n" + replypolicy.DEFAULT_MARKER))
        self.assertEqual(body(seen[0]).count(replypolicy.DEFAULT_MARKER), 1)
        self.assertEqual((body(seen[0]), key(seen[0])), (body(seen[1]), key(seen[1])))     # 重发：正文和幂等键都不变


class TestTiers(DataDirCase):
    def test_defaults_are_all_draft(self):
        self.assertEqual({t: replypolicy.tier(t, P) for t in replypolicy.TYPES}, {t: "draft" for t in replypolicy.TYPES})

    def test_cannot_exceed_the_ceiling(self):
        for t in replypolicy.TYPES:
            ok, _ = conf.put("project", "reply.tier." + t, "auto", project=P)
            self.assertEqual(ok, replypolicy.MAX_TIER[t] == "auto", t)
            self.assertTrue(conf.put("project", "reply.tier." + t, "off", project=P)[0])
        self.assertEqual(replypolicy.tier("ack", P), "off")
        self.assertEqual(replypolicy.tier("ack", "别的项目"), "draft")

    def test_ceiling_holds_even_if_the_stored_value_is_wrong(self):
        old = conf.get
        conf.get = lambda key, **kw: "auto" if key.startswith("reply.tier.") else old(key, **kw)
        try:
            self.assertEqual([replypolicy.tier(t, P) for t in replypolicy.TYPES], ["auto", "auto", "draft", "draft", "draft"])
            self.assertEqual(replypolicy.tier("没见过的类型", P), "draft")
        finally:
            conf.get = old

    def test_classify_falls_back_to_the_strictest(self):
        c = lambda out: replypolicy.classify("好的", {}, {"classify": (lambda d, ctx: out)})     # noqa: E731
        self.assertEqual(c("ack"), "ack")
        for out in ("", None, "乱写的", ["ack"], 1):
            self.assertEqual(c(out), "judgement", out)
        self.assertEqual(replypolicy.classify("好的"), "judgement")

        def boom(d, ctx):
            raise RuntimeError("模型挂了")
        self.assertEqual(replypolicy.classify("好的", {}, {"classify": boom}), "judgement")

    def test_decide(self):
        d = replypolicy.decide("收到", P, deps={"classify": lambda d, ctx: "ack"})
        self.assertEqual((d["type"], d["tier"], d["action"]), ("ack", "draft", "draft"))
        conf.put("project", "reply.tier.ack", "auto", project=P)
        d = replypolicy.decide("收到", P, deps={"classify": lambda d, ctx: "ack"})
        self.assertEqual((d["action"], d["text"]), ("send", "收到\n" + replypolicy.DEFAULT_MARKER))
        d = replypolicy.decide("这个需求我们不做", P)                # 判断不出类型：按最严的，不会自动发
        self.assertEqual((d["type"], d["action"]), ("judgement", "draft"))

    def test_api(self):
        code, r = extend.call("GET", "/api/x/reply/policy", {"project": P}, {})
        self.assertEqual((code, r["marker"], len(r["types"])), (200, replypolicy.DEFAULT_MARKER, 5))
        self.assertEqual({t["type"]: t["max"] for t in r["types"]}, replypolicy.MAX_TIER)


class TestEstimate(DataDirCase):
    NOW = 1_800_000_000

    def add(self, n, secs, op="op.合成打包", project=P, who="assistant", outcome="done", ago_days=1):
        for i in range(n):
            start = self.NOW - ago_days * 86400 - i * 7200 - secs
            key = f"op:demo-{project}-{op}-{who}-{outcome}-{ago_days}-{secs}-{i}"
            oplog.record("open", key, ts=start, project=project, op=op, who=who, rung=2, src="text")
            oplog.record("close", key, ts=start + secs, end="done", outcome=outcome)

    def test_no_samples_is_the_widest_bucket(self):
        est = estimate.estimate(P, "op.合成打包", self.NOW)
        self.assertEqual(est, {"kind": "coarse", "bucket": "this_week", "n": 0})

    def test_few_samples_give_no_numbers(self):
        self.add(4, 600)
        est = estimate.estimate(P, "op.合成打包", self.NOW)
        self.assertEqual((est["kind"], est["bucket"], est["n"]), ("coarse", "today", 4))
        self.assertIsNone(re.search(r"\d", estimate.phrase(est)), estimate.phrase(est))
        self.assertNotIn("median_s", est)

    def test_enough_samples_give_median_and_p80(self):
        for secs in (600, 700, 800, 900, 3000):
            self.add(1, secs)
        est = estimate.estimate(P, "op.合成打包", self.NOW)
        self.assertEqual(est, {"kind": "precise", "median_s": 800, "p80_s": 900, "n": 5})
        self.assertIn("分钟", estimate.phrase(est))

    def test_only_finished_work_by_the_assistant_in_this_project_counts(self):
        self.add(5, 600, who="manual")
        self.add(5, 600, outcome="wrong")
        self.add(5, 600, op="op.别的操作")
        self.add(5, 600, ago_days=200)
        self.assertEqual(estimate.samples(P, "op.合成打包", self.NOW), [])
        self.add(5, 30 * 3600, project="别的项目")
        est = estimate.estimate(P, "op.合成打包", self.NOW)            # 这个项目没有：借别的项目的来定粗档
        self.assertEqual((est["kind"], est["bucket"], est["n"]), ("coarse", "this_week", 0))

    def test_buckets(self):
        self.add(1, 5 * 3600)
        self.assertEqual(estimate.estimate(P, "op.合成打包", self.NOW)["bucket"], "tomorrow")

    def test_threshold_is_config(self):
        self.add(2, 600)
        conf.put("personal", "estimate.min_samples", 2)
        self.assertEqual(estimate.estimate(P, "op.合成打包", self.NOW)["kind"], "precise")
        self.assertFalse(conf.put("personal", "estimate.min_samples", 0)[0])

    def test_api(self):
        code, r = extend.call("GET", "/api/x/estimate", {"project": P, "op": "op.合成打包"}, {})
        self.assertEqual((code, r["estimate"]["kind"], r["phrase"]), (200, "coarse", "预计本周内给结果"))


def at(day, hhmm):
    """2026-12-21 是星期一。day 从 21 起。"""
    h, m = hhmm.split(":")
    return datetime(2026, 12, day, int(h), int(m)).timestamp()


class TestSchedule(DataDirCase):
    def setUp(self):
        super().setUp()
        self._fns = dict(extend.CTX._fns)
        self.notes, self.calls = [], []
        extend.bind(notify=lambda *a, **k: self.notes.append(a))
        conf.put("personal", "command.enabled", True)
        conf.put("project", "jenkins.jobs", {"日常包": {"url": "https://ci.example.test/job/daily", "kind": "daily"},
                                              "发布包": {"url": "https://ci.example.test/job/release", "kind": "release"}}, project=P)
        folder = os.path.join(self.data, opcatalog.DIR_NAME)
        os.makedirs(folder, exist_ok=True)
        for name, level in (("合成自动打包", "auto"), ("合成确认打包", "confirm")):
            with open(os.path.join(folder, name + ".json"), "w", encoding="utf-8") as f:
                json.dump({"name": name, "aliases": [], "level": level, "projects": ["*"],
                           "params": [{"name": "job", "label": "构建任务", "from": "project:jenkins.jobs"}],
                           "steps": [{"run": "jenkins_build", "with": {"job": "{job}"}, "label": "触发「{job}」"}]}, f, ensure_ascii=False)
        self.deps = {"jenkins_build": lambda url, params: (self.calls.append(url), (True, "已触发"))[1]}

    def tearDown(self):
        extend.CTX._fns.clear()
        extend.CTX._fns.update(self._fns)
        super().tearDown()

    def plan(self, **kw):
        it = dict({"name": "每天打包", "at": "09:30", "project": P, "op": "合成自动打包", "params": {"job": "日常包"}}, **kw)
        ok, why = conf.put("personal", "schedule.items", [it])
        self.assertTrue(ok, why)

    def test_runs_once_a_day(self):
        self.plan()
        self.assertEqual(schedule.tick(at(21, "09:29"), self.deps), 0)
        self.assertEqual(schedule.tick(at(21, "09:30"), self.deps), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(schedule.tick(at(21, "09:31"), self.deps), 0)
        self.assertEqual(schedule.tick(at(21, "11:00"), self.deps), 0)
        self.assertEqual(schedule.tick(at(22, "09:40"), self.deps), 1)
        self.assertEqual(len(self.calls), 2)
        last = extend.call("GET", "/api/x/schedule", {}, {})[1]["items"][0]["last"]
        self.assertEqual((last["ok"], last["day"]), (True, "2026-12-22"))

    def test_no_catch_up_after_the_grace_period(self):
        self.plan()
        self.assertEqual(schedule.tick(at(21, "11:29"), self.deps), 1)          # 宽限时间里：还跑
        self.assertEqual(schedule.tick(at(22, "11:31"), self.deps), 0)          # 过了：当天不跑
        self.assertEqual(len(self.calls), 1)

    def test_weekdays_and_disabled(self):
        self.plan(days=[2, 4])
        self.assertEqual([schedule.tick(at(d, "09:30"), self.deps) for d in (21, 22, 23, 24)], [0, 1, 0, 1])
        self.plan(enabled=False)
        self.assertEqual(schedule.tick(at(25, "09:30"), self.deps), 0)

    def test_nothing_when_commands_are_off(self):
        self.plan()
        conf.put("personal", "command.enabled", False)
        self.assertEqual(schedule.tick(at(21, "09:30"), self.deps), 0)
        self.assertEqual((self.calls, runner.list_all()), ([], []))

    def test_release_build_still_waits_for_a_person(self):
        self.plan(params={"job": "发布包"})
        schedule.tick(at(21, "09:30"), self.deps)
        rec = runner.list_all()[0]
        self.assertEqual((rec["status"], self.calls), ("waiting_confirm", []))
        self.plan(op="合成确认打包")
        schedule.tick(at(22, "09:30"), self.deps)
        self.assertEqual(sorted(r["status"] for r in runner.list_all()), ["preview", "waiting_confirm"])
        self.assertEqual(self.calls, [])

    def test_failures_are_reported_once_and_not_retried_every_minute(self):
        for bad in ({"op": "不存在的操作"}, {"params": {"job": "没登记的任务"}}, {"params": {}}):
            self.plan(**bad)
            self.notes.clear()
            self.assertEqual(schedule.tick(at(21, "09:30"), self.deps), 1)
            self.assertEqual(len(self.notes), 1, bad)
            self.assertEqual(schedule.tick(at(21, "09:31"), self.deps), 0)
            os.remove(os.path.join(self.data, schedule.STATE_NAME))
        self.plan()
        self.deps["jenkins_build"] = lambda url, params: (False, "连不上")
        self.notes.clear()
        schedule.tick(at(21, "09:30"), self.deps)
        self.assertIn("连不上", self.notes[0][2])
        self.assertEqual(self.calls, [])

    def test_bad_items_are_refused_on_save(self):
        good = {"name": "甲", "at": "09:30", "project": P, "op": "合成自动打包"}
        for bad in ({"at": "9:30"}, {"at": "24:00"}, {"days": [0]}, {"days": [8]}, {"days": "1"}, {"op": ""}, {"project": ""},
                    {"name": ""}, {"params": []}):
            self.assertFalse(conf.put("personal", "schedule.items", [dict(good, **bad)])[0], bad)
        self.assertFalse(conf.put("personal", "schedule.items", [good, dict(good)])[0])           # 重名
        self.assertTrue(conf.put("personal", "schedule.items", [good, dict(good, name="乙")])[0])


class TestHandback(DataDirCase):
    def setUp(self):
        super().setUp()
        self.items = {"d1": {"id": "d1", "status": "working", "title": "合成的一件事", "project": P, "started": "2026-12-21 10:00:00",
                             "source": "req", "ref": "m1"}}
        self.rechecks, self.cards, self.finished = [], [], []
        self.done = False
        self.deps = {"items": lambda: self.items,
                     "recheck": lambda i: (self.rechecks.append(i["id"]), {"done": self.done, "summary": "看过了"})[1],
                     "card": lambda i, c: (self.cards.append(i["id"]), (True, "发了"))[1],
                     "finish": lambda i: self.finished.append(i["id"])}

    def test_off_by_default(self):
        self.assertFalse(handback.explicit_only())
        self.assertFalse(handback.handed(self.items["d1"]))

    def test_hand_back_rechecks_once_and_sends_one_card(self):
        ok, msg = handback.hand_back("d1", self.deps)
        self.assertEqual((ok, msg), (True, "已交还。看过了"))
        ok, msg = handback.hand_back("d1", self.deps)
        self.assertTrue(ok)
        self.assertIn("已经交还过了", msg)
        self.assertEqual((self.rechecks, self.cards, self.finished), (["d1"], ["d1"], []))
        self.assertTrue(handback.handed(self.items["d1"]))

    def test_a_new_round_of_work_can_be_handed_back_again(self):
        handback.hand_back("d1", self.deps)
        self.items["d1"]["started"] = "2026-12-21 15:00:00"                 # 又接着做了一段
        self.assertFalse(handback.handed(self.items["d1"]))
        handback.hand_back("d1", self.deps)
        self.assertEqual(self.rechecks, ["d1", "d1"])

    def test_done_closes_the_tracking(self):
        self.done = True
        handback.hand_back("d1", self.deps)
        self.assertEqual(self.finished, ["d1"])

    def test_refuses_what_is_not_on_the_desk(self):
        self.items["d1"]["status"] = "closed"
        for did in ("d1", "没有这条", "", None):
            self.assertEqual(handback.hand_back(did, self.deps), (False, "这一条现在不在桌面处理中"))
        self.assertEqual(self.rechecks, [])

    def test_recheck_error_means_not_handed_back(self):
        def boom(i):
            raise RuntimeError("查不到")
        ok, msg = handback.hand_back("d1", dict(self.deps, recheck=boom))
        self.assertFalse(ok)
        self.assertFalse(handback.handed(self.items["d1"]))
        self.assertEqual(self.cards, [])

    def test_card_error_does_not_undo_the_hand_back(self):
        def boom(i, c):
            raise RuntimeError("发不出去")
        ok, _ = handback.hand_back("d1", dict(self.deps, card=boom))
        self.assertTrue(ok)
        self.assertTrue(handback.handed(self.items["d1"]))

    def test_default_card_sends_nothing(self):
        ok, msg = handback._default_card(self.items["d1"], {})
        self.assertEqual((ok, msg), (False, "卡片还没有接上，没有发"))


class TestDeskworkSwitch(DataDirCase):
    """只认交还的开关：关着时桌面续接和原来一样；打开后空闲不再转成待确认。"""

    def setUp(self):
        super().setUp()
        import autorun
        import deskwork
        self.dw, self.ar = deskwork, autorun
        self.saved = (dict(deskwork.S["items"]), dict(deskwork.HOOKS), autorun._desktop_session, deskwork.save, autorun.ledger,
                      deskwork._drop_queued)
        deskwork.S["items"].clear()
        deskwork.HOOKS.clear()
        autorun._desktop_session = lambda t: ("idle", "")
        deskwork.save = lambda: None
        autorun.ledger = lambda *a, **k: None
        deskwork._drop_queued = lambda i: None
        log = os.path.join(self.data, "session.jsonl")
        open(log, "w").close()
        old = time.time() - deskwork.QUIET_SECS - 60
        os.utime(log, (old, old))
        self.item = {"id": "d1", "status": "working", "log_file": log, "session_id": "s1", "source": "req", "ref": "m1",
                     "title": "合成的一件事", "project": P, "started": "2026-12-21 10:00:00", "active_ts": old}
        deskwork.S["items"]["d1"] = self.item

    def tearDown(self):
        dw = self.dw
        items, hooks, self.ar._desktop_session, dw.save, self.ar.ledger, dw._drop_queued = self.saved
        dw.S["items"].clear()
        dw.S["items"].update(items)
        dw.HOOKS.clear()
        dw.HOOKS.update(hooks)
        super().tearDown()

    def test_off_keeps_the_old_inference(self):
        self.assertTrue(self.dw.step(self.item))
        self.assertEqual(self.item["status"], "confirm")

    def test_on_waits_for_the_hand_back(self):
        conf.put("personal", "handback.explicit", True)
        self.assertFalse(self.dw.step(self.item))
        self.assertEqual(self.item["status"], "working")
        self.dw.HOOKS["still_open"] = lambda i: False                       # 工单已经不在名下了：打开开关后也不自动结束
        self.assertFalse(self.dw.step(self.item))
        self.assertEqual(self.item["status"], "working")
        handback.hand_back("d1", {"items": lambda: self.dw.S["items"], "recheck": lambda i: {"done": None, "summary": ""},
                                  "card": lambda i, c: (True, "")})
        self.assertTrue(self.dw.step(self.item))
        self.assertEqual(self.item["status"], "closed")

    def test_default_recheck_and_state(self):
        self.dw.HOOKS["still_open"] = lambda i: True
        self.assertEqual(handback._default_recheck(self.item)["done"], False)
        self.dw.HOOKS["still_open"] = lambda i: False
        self.assertEqual(handback._default_recheck(self.item)["done"], True)
        self.dw.HOOKS.clear()
        self.assertIsNone(handback._default_recheck(self.item)["done"])
        st = extend.call("GET", "/api/x/handback", {}, {})[1]
        self.assertEqual((st["explicit"], [(i["id"], i["handed"]) for i in st["items"]]), (False, [("d1", False)]))


class TestNoticeNames(DataDirCase):
    def test_names_come_from_config(self):
        import archive
        import refine
        url = "https://jira.example.test/browse/DEMO-1"
        self.assertTrue(archive.notice_chats() and archive.notice_senders())          # 团队模板里有初值
        chat, sender = archive.notice_chats()[0], archive.notice_senders()[0]
        hit = lambda c, s, text=url: refine.is_jira_notification({"chat": c, "sender": s, "content": text})     # noqa: E731
        self.assertTrue(hit("某某" + chat, "张三"))
        self.assertTrue(hit("项目群", sender + "（机器人）"))
        self.assertFalse(hit("项目群", "张三"))
        self.assertFalse(hit("某某" + chat, sender, "没有链接"))
        conf.put("team", "jira.notice_chats", ["合成通知会话"])
        conf.put("team", "jira.notice_senders", [])
        self.assertFalse(hit("某某" + chat, sender))
        self.assertTrue(hit("合成通知会话", ""))


if __name__ == "__main__":
    import unittest
    unittest.main()
