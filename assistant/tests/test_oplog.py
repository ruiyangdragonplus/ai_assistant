"""操作流水：事件校验、按月存、折叠成事项、对账。全部用合成数据。"""
import os
import time

from _xenv import DataDirCase
import oplog
import store

T0 = time.mktime((2026, 3, 2, 10, 0, 0, 0, 0, -1))       # 一个周一的上午


def ev(kind, item, dt=0, **f):
    return oplog.build(kind, item, ts=T0 + dt, **f)


class TestRecord(DataDirCase):
    def test_writes_to_month_file_and_reads_back_sorted(self):
        oplog.record("act", "ticket:AB-1", ts=T0 + 5, who="assistant", cost=0.123456)
        oplog.record("open", "ticket:AB-1", ts=T0, who="assistant", src="auto", project="P", title="标" * 80)
        nxt = time.mktime((2026, 4, 1, 0, 0, 1, 0, 0, -1))
        oplog.record("close", "ticket:AB-1", ts=nxt, end="done", outcome="done")
        self.assertEqual(sorted(os.listdir(store.path("oplog"))), ["2026-03.jsonl", "2026-04.jsonl"])
        got = oplog.load()
        self.assertEqual([e["ev"] for e in got], ["open", "act", "close"])
        self.assertEqual(len(got[0]["title"]), 60)
        self.assertEqual(got[1]["cost"], 0.1235)
        self.assertEqual([e["ev"] for e in oplog.load(T0, T0 + 10)], ["open", "act"])
        self.assertEqual([e["ev"] for e in oplog.load(start_ts=nxt)], ["close"])

    def test_rejects_unknown_values(self):
        bad = [dict(ev="nope", item="ticket:A-1"), dict(ev="open", item="ticket"), dict(ev="open", item="foo:1"),
               dict(ev="open", item="ticket:"), dict(ev="close", item="ticket:A-1", outcome="great"),
               dict(ev="close", item="ticket:A-1", reason="bored"), dict(ev="intervene", item="ticket:A-1", by="shrug"),
               dict(ev="open", item="ticket:A-1", src="telepathy"), dict(ev="open", item="ticket:A-1", who="robot"),
               dict(ev="open", item="ticket:A-1", rung=5), dict(ev="open", item="ticket:A-1", colour="red")]
        for kw in bad:
            with self.assertRaises(ValueError, msg=kw):
                oplog.build(kw.pop("ev"), kw.pop("item"), **kw)
        self.assertEqual(oplog.load(), [])

    def test_drops_empty_fields_truncates_note_and_normalizes_refs(self):
        e = oplog.build("act", "task:1", note="x" * 500, project="", args={}, refs={"commit": ["b", "a", "a"], "ticket": [], "junk": ["z"]})
        self.assertEqual(len(e["note"]), 200)
        self.assertNotIn("project", e)
        self.assertNotIn("args", e)
        self.assertEqual(e["refs"], {"commit": ["a", "b"]})

    def test_config_and_feedback_need_no_item(self):
        oplog.record("config", "", args={"key": "k"})
        oplog.record("feedback", "", note="这块看不懂")
        self.assertEqual(oplog.fold(oplog.load()), {})

    def test_names_cover_every_code(self):
        for group, codes in (("outcomes", oplog.OUTCOMES), ("reasons", oplog.REASONS), ("bys", oplog.BYS),
                             ("sources", oplog.SOURCES), ("who", oplog.WHO), ("kinds", oplog.KINDS), ("ends", oplog.ENDS)):
            self.assertEqual(sorted(oplog.NAMES[group]), sorted(codes), group)


class TestFold(DataDirCase):
    def test_full_lifecycle_is_one_item(self):
        evs = [ev("open", "ticket:AB-1", 0, who="assistant", src="auto", rung=1, project="P", op="task.jira", title="修一个问题"),
               ev("intervene", "ticket:AB-1", 10, by="confirm_start", src="card"),
               ev("act", "ticket:AB-1", 100, who="assistant", cost=0.5, dur_s=60),
               ev("intervene", "ticket:AB-1", 200, by="rework", src="panel" if False else "button"),
               ev("act", "ticket:AB-1", 300, who="assistant", cost=0.25, dur_s=30),
               ev("intervene", "ticket:AB-1", 400, by="approve", src="card"),
               ev("act", "ticket:AB-1", 401, who="assistant", refs={"commit": ["ABCDEF1234"]}),
               ev("close", "ticket:AB-1", 402, end="done", outcome="done", cost=0.05)]
        items = oplog.fold(evs)
        self.assertEqual(list(items), ["ticket:AB-1"])
        it = items["ticket:AB-1"]
        self.assertEqual((it["kind"], it["project"], it["op"], it["title"], it["src"], it["rung"], it["who"]),
                         ("ticket", "P", "task.jira", "修一个问题", "auto", 1, "assistant"))
        self.assertEqual((it["status"], it["end"], it["outcome"], it["opened_ts"], it["closed_ts"]),
                         ("closed", "done", "done", T0, T0 + 402))
        self.assertEqual([i["by"] for i in it["interventions"]], ["confirm_start", "rework", "approve"])
        self.assertEqual((it["acts"], it["cost"], it["work_s"]), (3, 0.8, 90.0))
        self.assertEqual(it["refs"], {"commit": ["abcdef1"], "ticket": ["AB-1"]})

    def test_reopen_after_close_goes_back_to_open_and_keeps_incidents(self):
        evs = [ev("open", "ticket:AB-1", 0, who="assistant"), ev("close", "ticket:AB-1", 10, end="done", outcome="done"),
               ev("incident", "ticket:AB-1", 20, note="被测试打回"),
               ev("act", "ticket:AB-1", 30, who="assistant")]
        it = oplog.fold(evs)["ticket:AB-1"]
        self.assertEqual((it["status"], it["outcome"], it["closed_ts"], len(it["incidents"])), ("open", "", None, 1))
        it = oplog.fold(evs + [ev("close", "ticket:AB-1", 40, end="done", outcome="done")])["ticket:AB-1"]
        self.assertEqual((it["status"], it["closed_ts"], len(it["incidents"])), ("closed", T0 + 40, 1))

    def test_later_classification_fills_in_without_moving_close_time(self):
        base = [ev("open", "task:9", 0, who="assistant"), ev("intervene", "task:9", 5, by="abandon"),
                ev("close", "task:9", 6, end="abandoned")]
        it = oplog.fold(base)["task:9"]
        self.assertEqual((it["status"], it["outcome"], it["end"]), ("closed", "", "abandoned"))
        it = oplog.fold(base + [ev("close", "task:9", 500, outcome="invalid")])["task:9"]
        self.assertEqual((it["status"], it["outcome"], it["closed_ts"], it["end"]), ("closed", "invalid", T0 + 6, "abandoned"))
        # 分类先到、引擎的结束事件后到：分类不被空值盖掉
        it = oplog.fold([base[0], ev("close", "task:9", 3, outcome="clarified"), base[2]])["task:9"]
        self.assertEqual((it["outcome"], it["closed_ts"], it["end"]), ("clarified", T0 + 3, "abandoned"))

    def test_cancel_status_and_reason(self):
        base = [ev("open", "msg:m1", 0, who="assistant"), ev("close", "msg:m1", 5, end="cancelled")]
        self.assertEqual(oplog.fold(base)["msg:m1"]["status"], "cancelled")
        it = oplog.fold(base + [ev("close", "msg:m1", 9, reason="too_slow")])["msg:m1"]
        self.assertEqual((it["status"], it["reason"]), ("cancelled", "too_slow"))
        # 被改派而停掉的：有结果分类，算正常结束
        it = oplog.fold([base[0], ev("close", "msg:m1", 5, end="cancelled", outcome="handed_off")])["msg:m1"]
        self.assertEqual((it["status"], it["outcome"]), ("closed", "handed_off"))

    def test_who_takes_the_strongest(self):
        evs = [ev("open", "msg:m1", 0, who="assisted"), ev("act", "msg:m1", 1, who="assistant")]
        self.assertEqual(oplog.fold(evs)["msg:m1"]["who"], "assistant")
        self.assertEqual(oplog.fold(evs[:1])["msg:m1"]["who"], "assisted")

    def test_incident_alone_is_not_an_item(self):
        self.assertEqual(oplog.fold([ev("incident", "ticket:ZZ-9", 0, note="被测试打回")]), {})


class TestReconcile(DataDirCase):
    def test_manual_only_work_is_a_manual_item(self):
        evs = [ev("observe", "ticket:AB-7", 0, project="P", op="ticket.transition", args={"source": "tickets"}),
               ev("observe", "ticket:AB-7", 50, project="P", refs={"commit": ["1111111aaa"]}, args={"source": "commits"})]
        it = oplog.fold(evs)["ticket:AB-7"]
        self.assertEqual((it["who"], it["status"], it["outcome"], it["src"], it["project"]), ("manual", "closed", "done", "observe", "P"))
        self.assertEqual((it["opened_ts"], it["closed_ts"]), (T0, T0 + 50))
        self.assertEqual([o["source"] for o in it["observed"]], ["tickets", "commits"])

    def test_same_ticket_seen_by_assistant_and_observer_counts_once(self):
        evs = [ev("open", "ticket:AB-1", 0, who="assistant"), ev("close", "ticket:AB-1", 10, end="done", outcome="done"),
               ev("observe", "ticket:AB-1", 9, args={"source": "tickets"})]
        items = oplog.fold(evs)
        self.assertEqual(list(items), ["ticket:AB-1"])
        self.assertEqual((items["ticket:AB-1"]["who"], items["ticket:AB-1"]["matched"], items["ticket:AB-1"]["observed"]),
                         ("assistant", 1, []))

    def test_commit_made_by_assistant_is_not_counted_as_manual_work(self):
        evs = [ev("open", "msg:m1", 0, who="assistant", project="P"),
               ev("act", "msg:m1", 5, who="assistant", refs={"commit": ["abc1234ffff"]}),
               ev("observe", "work:P@2026-03-02", 6, refs={"commit": ["ABC1234FFFF0000"]}, args={"source": "commits"}),
               ev("observe", "work:P@2026-03-02", 7, refs={"commit": ["9999999"]}, args={"source": "commits"})]
        items = oplog.fold(evs)
        self.assertEqual(sorted(items), ["msg:m1", "work:P@2026-03-02"])
        self.assertEqual(items["msg:m1"]["matched"], 1)
        self.assertEqual(len(items["work:P@2026-03-02"]["observed"]), 1)
        # 全部对上了：手动事项消失
        self.assertEqual(sorted(oplog.fold(evs[:3])), ["msg:m1"])

    def test_ticket_referenced_by_another_item_is_merged_into_it(self):
        evs = [ev("open", "task:7", 0, who="assistant", refs={"ticket": ["ab-3"]}),
               ev("observe", "ticket:AB-3", 5, args={"source": "tickets"})]
        self.assertEqual(sorted(oplog.fold(evs)), ["task:7"])

    def test_session_started_from_assistant_entry_is_not_manual(self):
        evs = [ev("open", "msg:m2", 0, who="assisted", refs={"session": ["s-1"]}),
               ev("observe", "work:P@2026-03-02", 5, refs={"session": ["s-1"]}, args={"source": "sessions"})]
        items = oplog.fold(evs)
        self.assertEqual(sorted(items), ["msg:m2"])
        self.assertEqual(items["msg:m2"]["who"], "assisted")

    def test_build_triggered_by_assistant_matches_by_job_and_time(self):
        trig = ev("act", "ticket:AB-1", 0, who="assistant", refs={"job": ["pack"]})
        opened = ev("open", "ticket:AB-1", -1, who="assistant")
        seen = ev("observe", "build:pack#12", 600, args={"source": "builds", "job": "pack"})
        late = ev("observe", "build:pack#13", 4000, args={"source": "builds", "job": "pack"})
        other = ev("observe", "build:other#1", 600, args={"source": "builds", "job": "other"})
        before = ev("observe", "build:pack#11", -30, args={"source": "builds", "job": "pack"})
        self.assertEqual(sorted(oplog.fold([opened, trig, seen, late, other, before])),
                         ["build:other#1", "build:pack#11", "build:pack#13", "ticket:AB-1"])
        self.assertEqual(sorted(oplog.fold([opened, trig, late], build_match_s=5000)), ["ticket:AB-1"])

    def test_incident_on_manual_item_is_kept_but_item_stays_manual(self):
        evs = [ev("observe", "ticket:AB-7", 0, args={"source": "tickets"}), ev("incident", "ticket:AB-7", 9, note="被测试打回")]
        it = oplog.fold(evs)["ticket:AB-7"]
        self.assertEqual((it["who"], len(it["incidents"])), ("manual", 1))

    def test_items_reads_from_disk(self):
        oplog.record("open", "task:1", ts=T0, who="assistant")
        oplog.record("config", "", ts=T0, args={"key": "k"})
        self.assertEqual(list(oplog.items()), ["task:1"])


class TestWhoAndDedupe(DataDirCase):
    def test_queued_by_assistant_but_done_by_user_in_dialog_is_assisted(self):
        evs = [ev("open", "msg:m3", 0, who="assistant"), ev("open", "msg:m3", 5, who="assisted"),
               ev("act", "msg:m3", 9, who="assisted"), ev("close", "msg:m3", 20, end="cancelled"),
               ev("close", "msg:m3", 30, end="done", outcome="done")]
        it = oplog.fold(evs)["msg:m3"]
        self.assertEqual((it["who"], it["status"], it["outcome"]), ("assisted", "closed", "done"))

    def test_same_uid_written_twice_counts_once(self):
        for _ in range(2):
            oplog.record("act", "task:1", ts=T0, who="assistant", cost=1.0, uid="L1")
        oplog.record("act", "task:1", ts=T0 + 1, who="assistant", cost=1.0, uid="L2")
        oplog.record("act", "task:1", ts=T0 + 2, who="assistant", cost=1.0)
        oplog.record("act", "task:1", ts=T0 + 2, who="assistant", cost=1.0)
        self.assertEqual(oplog.items()["task:1"]["cost"], 4.0)
