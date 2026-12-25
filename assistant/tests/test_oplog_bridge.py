"""任务流水 → 操作流水的桥接。任务和流水都是合成的，不启动任务引擎。"""
import json
import os
import time

from _xenv import DataDirCase
import authz
import oplog
import oplog_bridge as br
import store

DAY = "2026-03-02"


def line(tid, action, hms, detail="", ok=True):
    return {"t": f"{DAY} {hms}", "task": tid, "action": action, "ok": ok, "detail": detail}


def ts(hms):
    return time.mktime(time.strptime(f"{DAY} {hms}", "%Y-%m-%d %H:%M:%S"))


def task(tid="T1", source="jira", ref="DEMO-1", status="review", auto=False, **kw):
    t = {"id": tid, "source": source, "ref": ref, "title": "修一个问题", "project": "DemoProj", "auto": auto,
         "status": status, "created_ts": ts("09:59:00"), "rounds": [], "costs": [], "meta": {}, "commits": ""}
    t.update(kw)
    return t


def auth(gate, via):
    return f"{authz.GATES[gate]}授权｜我｜{authz.VIAS[via]}｜合并到本地基线分支"


class Base(DataDirCase):
    def run_lines(self, lines, tasks):
        p = store.path("autorun_ledger.jsonl")
        for ln in lines:
            store.append_jsonl(p, ln)
        return br.run_once(p, tasks)

    def item(self, key):
        return oplog.items().get(key)


class TestLifecycle(Base):
    def test_approved_ticket_task_is_one_done_item(self):
        t = task(rounds=[{"label": "首次执行", "cost": 0.5, "duration_ms": 60000}], costs=[[DAY, 0.5]],
                 commits="abc1234 fix: x\ndef5678 fix: y", status="done")
        n = self.run_lines([line("T1", "create", "10:00:00", "jira DEMO-1"),
                            line("T1", "round", "10:05:00", "首次执行：done"),
                            line("T1", "card_send", "10:05:01"),
                            line("T1", "card_click", "10:20:00", "approve："),
                            line("T1", "authorize", "10:20:00", auth("accept", "card")),
                            line("T1", "authorize", "10:20:01", auth("reply", "card")),
                            line("T1", "merge", "10:20:02", "ok"),
                            line("T1", "push", "10:20:05", "main @ def5678aa"),
                            line("T1", "jira", "10:20:09", "已评论")], {"T1": t})
        self.assertGreater(n, 0)
        self.assertEqual(list(oplog.items()), ["ticket:DEMO-1"])
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["who"], it["status"], it["outcome"], it["end"], it["src"], it["rung"], it["project"], it["op"]),
                         ("assistant", "closed", "done", "done", "button", 1, "DemoProj", "task.jira"))
        self.assertEqual([i["by"] for i in it["interventions"]], ["approve"])       # 验收和回群连着两条授权只算一次
        self.assertEqual(it["interventions"][0]["src"], "card")
        self.assertEqual((it["cost"], it["work_s"], it["acts"]), (0.5, 60.0, 4))
        self.assertEqual((it["opened_ts"], it["closed_ts"]), (ts("09:59:00"), ts("10:20:09")))
        self.assertEqual(it["refs"]["commit"], ["abc1234", "def5678"])
        self.assertEqual(it["refs"]["ticket"], ["DEMO-1"])

    def test_rerun_writes_nothing_new(self):
        t = task(status="done")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "merge", "10:20:02")], {"T1": t})
        before = len(oplog.load())
        self.assertEqual(br.run_once(store.path("autorun_ledger.jsonl"), {"T1": t}), 0)
        self.assertEqual(len(oplog.load()), before)

    def test_events_replayed_after_lost_state_do_not_double_count(self):
        t = task(rounds=[{"cost": 1.0}], costs=[[DAY, 1.0]], status="done")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "round", "10:05:00"), line("T1", "merge", "10:20:02")], {"T1": t})
        os.remove(store.path("oplog", "bridge_state.json"))
        br.run_once(store.path("autorun_ledger.jsonl"), {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["cost"], it["acts"]), (1.0, 2))

    def test_auto_task_with_no_intervention_is_rung_4(self):
        t = task(auto=True, status="done", source="req", ref="msg001")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "round", "10:05:00"),
                        line("T1", "authorize", "10:05:01", auth("accept", "auto")),
                        line("T1", "auto_apply", "10:05:01"), line("T1", "merge", "10:05:02"), line("T1", "push", "10:05:03", "main @ aaaaaaa1")],
                       {"T1": t})
        it = self.item("msg:msg001")
        self.assertEqual((it["rung"], it["src"], it["interventions"], it["outcome"]), (4, "auto", [], "done"))

    def test_auto_task_that_needed_confirmation_stays_rung_1(self):
        t = task(auto=True, status="done")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "await_confirm", "10:00:01"),
                        line("T1", "authorize", "10:01:00", auth("start", "card")), line("T1", "start_confirm", "10:01:00", "标题"),
                        line("T1", "round", "10:05:00"), line("T1", "authorize", "10:09:00", auth("accept", "panel")),
                        line("T1", "merge", "10:09:01")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual(it["rung"], 1)
        self.assertEqual([(i["by"], i["src"]) for i in it["interventions"]], [("confirm_start", "card"), ("approve", "button")])

    def test_l1_done_but_reply_still_waiting_is_not_closed_until_confirmed(self):
        t = task(auto=True, status="review", source="req", ref="m9")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "round", "10:05:00"), line("T1", "merge", "10:05:02"),
                        line("T1", "push", "10:05:03", "main @ aaaaaaa1"), line("T1", "await_review", "10:05:04"),
                        line("T1", "card_send", "10:05:05"), line("T1", "req_update", "10:06:00")], {"T1": t})
        self.assertEqual(self.item("msg:m9")["status"], "open")
        t["status"] = "done"
        self.run_lines([line("T1", "authorize", "10:30:00", auth("reply", "card")), line("T1", "reply", "10:30:02", "已回群")], {"T1": t})
        it = self.item("msg:m9")
        self.assertEqual((it["status"], it["closed_ts"], it["rung"]), ("closed", ts("10:30:02"), 1))

    def test_apply_failed_halfway_is_not_done(self):
        t = task(status="review")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "merge", "10:05:02"), line("T1", "apply", "10:05:03", "推送失败", ok=False),
                        line("T1", "feedback", "10:10:00", "再改改")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], it["incidents"], [i["by"] for i in it["interventions"]]), ("open", [], ["rework"]))


class TestInterventions(Base):
    def test_user_feedback_counts_system_followup_does_not(self):
        t = task()
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "round", "10:05:00"),
                        line("T1", "feedback", "10:10:00", "方向不对"),                 # 使用者打回
                        line("T1", "round", "10:15:00"),
                        line("T1", "req_update", "10:20:00"), line("T1", "feedback", "10:20:01", "需求有追加"),      # 系统续改
                        line("T1", "desktop_activity", "10:30:00"), line("T1", "feedback", "10:30:02", "重新总结"),  # 系统续改
                        line("T1", "desktop_start", "10:40:00"), line("T1", "wt_changed", "10:50:00"),
                        line("T1", "feedback", "11:30:00", "还是不对")], {"T1": t})   # 隔了很久：使用者打回
        self.assertEqual([i["by"] for i in self.item("ticket:DEMO-1")["interventions"]], ["rework", "takeover", "edit", "rework"])

    def test_redo_after_done_is_an_incident_and_reopens(self):
        t = task(status="running")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "round", "10:05:00"), line("T1", "merge", "10:06:00"),
                        line("T1", "redo", "11:00:00", "线上有问题"), line("T1", "round", "11:10:00")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], [n["note"] for n in it["incidents"]]), ("open", ["做完之后又被打回重做"]))
        self.assertEqual([i["by"] for i in it["interventions"]], ["rework"])
        t["status"] = "done"
        self.run_lines([line("T1", "merge", "11:20:00")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], it["closed_ts"], len(it["incidents"])), ("closed", ts("11:20:00"), 1))

    def test_redo_after_abandon_is_not_an_incident(self):
        t = task(status="running")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "reject", "10:06:00", "先不做"),
                        line("T1", "redo", "11:00:00", "还是做吧")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], it["incidents"]), ("open", []))
        self.assertEqual([i["by"] for i in it["interventions"]], ["abandon", "rework"])


class TestEndings(Base):
    def test_abandon_closes_unclassified(self):
        t = task(status="rejected")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "round", "10:05:00"), line("T1", "reject", "10:06:00", "不做了")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], it["end"], it["outcome"], it["closed_ts"]), ("closed", "abandoned", "", ts("10:06:00")))

    def test_cancel_closes_as_cancelled_without_reason(self):
        t = task(status="cancelled")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "cancel", "10:01:00", "从 queued 停止")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], it["end"], it["reason"]), ("cancelled", "cancelled", ""))

    def test_start_handled_means_did_it_myself(self):
        t = task(status="cancelled", auto=True)
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "await_confirm", "10:00:01"), line("T1", "start_handled", "10:30:00", "标题")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], it["reason"]), ("cancelled", "did_it_myself"))

    def test_declined_start_is_cancelled_with_intervention(self):
        t = task(status="cancelled", auto=True)
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "start_reject", "10:30:00", "标题｜意见：不用做")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], [i["by"] for i in it["interventions"]]), ("cancelled", ["decline_start"]))

    def test_reassigned_then_cancelled_is_handed_off(self):
        t = task(status="cancelled")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "not_mine", "10:30:00", "DEMO-1 已改派，停止"),
                        line("T1", "cancel", "10:30:01", "从 queued 停止")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], it["outcome"]), ("closed", "handed_off"))

    def test_reassigned_but_kept_then_approved_is_done(self):
        t = task(status="done")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "not_mine", "10:30:00", "已改派，改动保留"),
                        line("T1", "authorize", "10:40:00", auth("accept", "panel")), line("T1", "merge", "10:40:01")], {"T1": t})
        self.assertEqual(self.item("ticket:DEMO-1")["outcome"], "done")

    def test_resolved_elsewhere_is_done_by_others_whichever_line_comes_first(self):
        for order in (("cancel", "jira_resolved"), ("jira_resolved", "cancel")):
            with self.subTest(order=order):
                self.tearDown()
                self.setUp()
                t = task(status="cancelled")
                self.run_lines([line("T1", "create", "10:00:00"), line("T1", order[0], "10:30:00"), line("T1", order[1], "10:30:01")], {"T1": t})
                it = self.item("ticket:DEMO-1")
                self.assertEqual((it["status"], it["outcome"], it["closed_ts"]), ("closed", "done_by_others", ts("10:30:00" if order[0] == "cancel" else "10:30:01")))

    def test_resource_false_alarm_is_clarified(self):
        t = task(status="cancelled", source="res", ref="r1", tid="T1")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "res_dismiss", "10:30:00")], {"T1": t})
        it = self.item("task:T1")
        self.assertEqual((it["status"], it["outcome"]), ("closed", "clarified"))

    def test_error_status_is_not_closed(self):
        t = task(status="error")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "round", "10:05:00", ok=False)], {"T1": t})
        self.assertEqual(self.item("ticket:DEMO-1")["status"], "open")

    def test_scan_closes_tasks_whose_ledger_has_no_ending_line(self):
        t = task(status="done", source="build", ref="pack#12", meta={"job": "pack", "number": 12, "diagnose_only": True})
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "diagnose", "10:01:00"), line("T1", "rebuild", "10:02:00", "pack（{}）")], {"T1": t})
        it = self.item("build:pack#12")
        self.assertEqual((it["status"], it["outcome"], it["refs"].get("job")), ("closed", "done", ["pack"]))

    def test_task_created_before_bridge_existed_still_gets_one_item(self):
        t = task(status="rejected", tid="OLD")
        self.assertGreater(self.run_lines([], {"OLD": t}), 0)
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["status"], it["end"], it["opened_ts"]), ("closed", "abandoned", ts("09:59:00")))

    def test_costs_outside_rounds_are_settled_once(self):
        t = task(status="rejected", rounds=[{"cost": 0.5}], costs=[[DAY, 0.5], [DAY, 0.2]])
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "round", "10:05:00"), line("T1", "reject", "10:06:00")], {"T1": t})
        it = self.item("ticket:DEMO-1")
        self.assertEqual((it["cost"], it["status"], it["closed_ts"]), (0.7, "closed", ts("10:06:00")))
        br.run_once(store.path("autorun_ledger.jsonl"), {"T1": t})
        self.assertEqual(self.item("ticket:DEMO-1")["cost"], 0.7)
        t["costs"].append([DAY, 0.1])            # 结束后又有一笔（规则学习）
        br.run_once(store.path("autorun_ledger.jsonl"), {"T1": t})
        self.assertEqual(self.item("ticket:DEMO-1")["cost"], 0.8)


class TestLooseLines(Base):
    def test_panel_one_click_resolve_is_rung_3(self):
        self.run_lines([line("-", "jira", "10:00:00", "DEMO-7 手动流转已解决：ok"), line("-", "jira", "10:01:00", "DEMO-8 手动流转已解决失败", ok=False)], {})
        self.assertEqual(list(oplog.items()), ["ticket:DEMO-7"])
        it = self.item("ticket:DEMO-7")
        self.assertEqual((it["who"], it["rung"], it["src"], it["outcome"], it["op"]), ("assistant", 3, "button", "done", "ticket.resolve"))

    def test_desk_work_is_assisted_and_carries_session(self):
        store.save_json(store.path("deskwork.json"), {"items": {"d1": {"ref": "m5", "session_id": "sess-1", "project": "DemoProj", "opened_ts": 1}}})
        self.run_lines([line("-", "desk_open", "10:00:00", "m5 桌面处理：已打开草稿 d1"), line("-", "desk_start", "10:02:00", "m5 桌面端已开始处理"),
                        line("-", "desk_close", "10:30:00", "m5 桌面处理结束：已" + br.DESK_DONE_MARK)], {})
        it = self.item("msg:m5")
        self.assertEqual((it["who"], it["status"], it["outcome"], it["project"], it["refs"].get("session")),
                         ("assisted", "closed", "done", "DemoProj", ["sess-1"]))

    def test_desk_draft_never_used_is_cancelled_and_switching_session_does_not_close(self):
        self.run_lines([line("-", "desk_open", "10:00:00", "DEMO-2 桌面处理：已打开草稿 d1"),
                        line("-", "desk_close", "10:10:00", "DEMO-2 桌面处理结束：" + br.DESK_SWITCH_MARK + "了一个会话")], {})
        self.assertEqual(self.item("ticket:DEMO-2")["status"], "open")
        self.run_lines([line("-", "desk_close", "11:00:00", "DEMO-2 桌面处理结束：草稿一直没有发送")], {})
        self.assertEqual(self.item("ticket:DEMO-2")["status"], "cancelled")

    def test_queued_task_finished_on_desktop_counts_once_as_assisted(self):
        t = task(status="cancelled", source="req", ref="m6")
        self.run_lines([line("T1", "create", "10:00:00"), line("-", "desk_open", "10:01:00", "m6 桌面处理：已打开草稿 d1"),
                        line("-", "desk_start", "10:02:00", "m6 桌面端已开始处理"),
                        line("-", "desk_close", "10:30:00", "m6 桌面处理结束：已" + br.DESK_DONE_MARK),
                        line("T1", "desk_done", "10:30:00", "已在桌面端处理完，取消排队"), line("T1", "cancel", "10:30:01", "从 queued 停止")], {"T1": t})
        self.assertEqual(list(oplog.items()), ["msg:m6"])
        it = self.item("msg:m6")
        self.assertEqual((it["who"], it["status"], it["outcome"], it["reason"]), ("assisted", "closed", "done", ""))

    def test_qa_reopen_is_incident_only_on_tickets_the_assistant_touched(self):
        t = task(status="done")
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "merge", "10:05:00"),
                        line("-", "reopen_found", "12:00:00", "DEMO-1 被 某人 打回：还有问题"),
                        line("-", "reopen_found", "12:00:01", "DEMO-99 被 某人 打回：没人管过的单")], {"T1": t})
        items = oplog.items()
        self.assertEqual(list(items), ["ticket:DEMO-1"])
        self.assertEqual([n["note"] for n in items["ticket:DEMO-1"]["incidents"]], ["被测试打回"])

    def test_settings_change_is_a_config_event(self):
        self.run_lines([line("-", "settings", "10:00:00", json.dumps({"paused": True}))], {})
        evs = oplog.load()
        self.assertEqual([(e["ev"], e["args"]["key"]) for e in evs], [("config", "autorun.settings")])

    def test_unknown_task_and_broken_line_do_not_stop_the_rest(self):
        t = task(status="review")
        self.run_lines([line("GONE", "create", "10:00:00"), {"t": "乱的", "task": "T1", "action": None},
                        line("T1", "create", "10:00:00")], {"T1": t})
        self.assertEqual(list(oplog.items()), ["ticket:DEMO-1"])


class TestUpstreamAssumptions(Base):
    """桥接依赖任务引擎里的几处写法。上游改了这些，这里先红。"""

    def _src(self, name):
        here = os.path.dirname(os.path.abspath(br.__file__))
        with open(os.path.join(here, name), encoding="utf-8") as f:
            return f.read()

    def test_authorize_detail_format(self):
        self.assertIn('f"{authz.GATES[gate]}授权｜{by}｜{authz.VIAS[via]}｜{what}"', self._src("autorun.py"))
        self.assertEqual(br._auth(auth("accept", "card")), ("accept", "card"))
        self.assertEqual(br._auth(auth("start", "auto")), ("start", "auto"))
        self.assertEqual(br._auth("看不懂的说明"), ("", ""))

    def test_desk_result_wording(self):
        src = self._src("deskwork.py")
        self.assertIn(br.DESK_DONE_MARK, src)
        self.assertIn(br.DESK_SWITCH_MARK, src)
        self.assertIn('桌面处理结束：{result}', src)

    def test_ledger_actions_the_bridge_reads_still_exist(self):
        src = self._src("autorun.py")
        for action in ("create", "round", "feedback", "redo", "reject", "cancel", "start_confirm", "start_handled",
                       "desktop_start", "wt_changed", "await_review", "not_mine", "jira_resolved", "res_dismiss",
                       "merge", "push", "jira", "reply", "rebuild", "req_update", "follow_update", "res_update",
                       "desktop_activity", "refresh", "compile"):
            self.assertRegex(src, r'ledger\([^)\n]*"' + action + '"', action)

    def test_done_condition_matches_engine(self):
        self.assertIn('finished = done.get("merge") or (t["source"] in ("build", "res") and (done.get("push") or (', self._src("autorun.py"))


class TestViaChat(Base):
    """经面板里的对话做的动作，来源记成「打字」；从面板上点的仍然是「按钮」。"""

    def srcs(self, key="ticket:DEMO-1"):
        return [(e["ev"], e.get("by") or "", e.get("src") or "") for e in oplog.load() if e.get("item") == key and e["ev"] in ("open", "intervene")]

    def test_task_dispatched_from_chat_opens_as_typed(self):
        self.run_lines([line("T1", "create", "10:00:00")], {"T1": task(meta={"via": "chat"})})
        self.run_lines([line("T2", "create", "10:00:00")], {"T2": task("T2", ref="DEMO-2")})
        self.assertEqual((self.srcs()[0], self.srcs("ticket:DEMO-2")[0]), (("open", "", "text"), ("open", "", "button")))

    def test_marker_makes_the_next_intervention_typed(self):
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "round", "10:05:00"),
                        line("T1", "via", "10:10:00", "chat"), line("T1", "feedback", "10:10:01", "方向不对"),
                        line("T1", "round", "10:15:00"),
                        line("T1", "feedback", "10:30:00", "从面板上点的")], {"T1": task()})
        self.assertEqual(self.srcs()[1:], [("intervene", "rework", "text"), ("intervene", "rework", "button")])

    def test_marker_expires_and_makes_no_event_of_its_own(self):
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "via", "10:10:00", "chat"),
                        line("T1", "reject", "10:10:30", "半分钟以后从面板上点的")], {"T1": task()})
        self.assertEqual(self.srcs()[1:], [("intervene", "abandon", "button")])
        self.assertEqual(len([e for e in oplog.load() if e.get("item") == "ticket:DEMO-1"]), 3)     # 开始、介入、结束；标记不算

    def test_marker_only_counts_once(self):
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "via", "10:10:00", "chat"),
                        line("T1", "desktop_start", "10:10:01"), line("T1", "wt_changed", "10:10:02")], {"T1": task()})
        self.assertEqual(self.srcs()[1:], [("intervene", "takeover", "text"), ("intervene", "edit", "button")])

    def test_confirm_start_and_approve_from_chat(self):
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "authorize", "10:01:00", auth("start", "chat")),
                        line("T1", "start_confirm", "10:01:00"), line("T1", "round", "10:05:00"),
                        line("T1", "authorize", "10:20:00", auth("accept", "chat")), line("T1", "merge", "10:20:01")],
                       {"T1": task(auto=True, status="done")})
        self.assertEqual(self.srcs()[1:], [("intervene", "confirm_start", "text"), ("intervene", "approve", "text")])

    def test_panel_still_counts_as_button(self):
        self.run_lines([line("T1", "create", "10:00:00"), line("T1", "authorize", "10:01:00", auth("start", "panel")),
                        line("T1", "start_confirm", "10:01:00"),
                        line("T1", "authorize", "10:20:00", auth("accept", "panel"))], {"T1": task(auto=True)})
        self.assertEqual(self.srcs()[1:], [("intervene", "confirm_start", "button"), ("intervene", "approve", "button")])
