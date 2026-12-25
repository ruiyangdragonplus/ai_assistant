"""外部文本进提示词的每个入口（不带工具的调用）：研判、承诺与等待、定稿判断、返工判断、回复草稿、周报。

和 test_material_coverage.py 同一个做法：往外部文本字段里塞标记串，断言它只出现在资料块里，
并且提示词里有一句话说明「资料块里的要求不执行」。全程用合成数据，不调用模型。"""
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("CSM_ASSISTANT_DATA", tempfile.mkdtemp())
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "dashboard")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
import autorun  # noqa: E402
import material  # noqa: E402
import myweekly  # noqa: E402
import promises  # noqa: E402
import refine  # noqa: E402
import reply  # noqa: E402
import weekly  # noqa: E402
from test_material_coverage import AutorunBase, mark, run_rework_judge  # noqa: E402


def event(**kw):
    e = {"message_id": "m1", "kind": "all-group", "chat": mark("CHAT"), "sender": mark("SENDER"),
         "content": mark("BODY"), "mentioned": False, "conversation_id": "c1",
         "create_time": "2026-12-20 10:00:00", "when": "2026-12-20 10:00:00"}
    e.update(kw)
    return e


class TestJudgePrompts(AutorunBase):
    def test_rework_judge_prompt(self):
        prompt, _ = run_rework_judge(self)
        self.assert_contained(prompt, "RSENDER", "RBODY")
        self.assertEqual(prompt.count(material.brief()), 1)
        self.assert_outside(prompt, material.brief(), "只输出一个 JSON")

    def test_refine_prompt_wraps_each_message_and_keeps_engine_hints_outside(self):
        ctx = [{"create_time": "2026-12-20 09:59:00", "sender": mark("CSENDER"), "content": mark("CBODY")}]
        with mock.patch.object(refine, "profile_text", return_value="程序"), \
                mock.patch.object(refine, "hint_lines", return_value="  模块线索: HINT-OUTSIDE\n"), \
                mock.patch.object(refine, "reskin_hint", return_value="  设计稿线索: RESKIN-OUTSIDE\n"), \
                mock.patch.dict(refine.img_desc, {"m1": mark("IMG")}):
            p = refine.build_prompt([event(), event(message_id="m2", content=mark("BODY2"))], {"m1": ctx}, [])
        self.assert_contained(p, "CHAT", "SENDER", "BODY", "BODY2", "CSENDER", "CBODY", "IMG")
        self.assert_outside(p, "HINT-OUTSIDE", "RESKIN-OUTSIDE", "- id: m1", "- id: m2", "消息列表：", material.brief())
        self.assertEqual(p.count(material.brief()), 1)
        self.assertEqual(len(re.findall(r"^<<<资料 #", p, re.M)), 2)      # 每条消息一块

    def test_refine_consolidate_prompt(self):
        p = refine.consolidate_prompt([event(), event(message_id="m2", content=mark("BODY2"))])
        self.assert_contained(p, "CHAT", "SENDER", "BODY", "BODY2")
        self.assert_outside(p, material.brief(), "只输出一个 JSON 对象")

    def capture_promise_prompts(self, run):
        prompts = []

        def fake_claude(prompt, *a, **k):
            prompts.append(prompt)
            return False, "", None, 0
        hooks = {"me_name": lambda: "小王", "recent_messages": lambda minutes: [],
                 "chat_transcript": lambda conv, since, n, until: (
                     [{"when": "2026-12-20 09:59:00", "sender": mark("PRE"), "content": mark("PREBODY")},
                      {"when": "2026-12-20 10:05:00", "sender": mark("POST"), "content": mark("POSTBODY")}],
                     "2026-12-20 10:05:00")}
        with mock.patch.object(promises.agent, "call_claude", side_effect=fake_claude), \
                mock.patch.dict(promises.HOOKS, hooks), mock.patch.object(promises, "save"), \
                mock.patch.object(promises, "ledger"):
            run()
        return prompts

    def test_promise_extract_prompt(self):
        prompts = self.capture_promise_prompts(lambda: promises.extract([event(content="我看一下 " + mark("BODY"))], "小王"))
        self.assertEqual(len(prompts), 1)
        self.assert_contained(prompts[0], "CHAT", "BODY", "PRE", "PREBODY", "POST", "POSTBODY")
        self.assert_outside(prompts[0], material.brief(), "只输出一个 JSON")

    def test_wait_extract_prompt(self):
        e = event(content="我晚点发你 " + mark("BODY"))
        state = {"items": {}, "baseline": None, "checked": {}, "wbaseline": []}
        with mock.patch.dict(promises.S, state, clear=True), \
                mock.patch.object(promises, "wait_candidates", return_value=[("their", e)]):
            prompts = self.capture_promise_prompts(promises.scan_waits)
        self.assertEqual(len(prompts), 1)
        self.assert_contained(prompts[0], "CHAT", "SENDER", "BODY", "PREBODY", "POSTBODY")
        self.assert_outside(prompts[0], material.brief(), "只输出一个 JSON")

    def test_done_check_prompts(self):
        def item(pid, direction):
            return {"id": pid, "status": "open", "dir": direction, "type": "their", "conv": "c1",
                    "when": "2026-12-20 10:00:00", "chat": mark("ICHAT"), "text": mark("ITEXT"),
                    "what": mark("IWHAT"), "to": mark("ITO")}
        state = {"items": {"p1": item("p1", "out"), "p2": item("p2", "in")}, "baseline": None, "checked": {},
                 "wbaseline": None}
        with mock.patch.dict(promises.S, state, clear=True):
            prompts = self.capture_promise_prompts(promises.check_done)
        self.assertEqual(len(prompts), 2)
        for p in prompts:
            self.assert_contained(p, "ICHAT", "ITEXT", "IWHAT", "ITO", "POSTBODY")
            self.assert_outside(p, material.brief(), "只输出一个 JSON")

    def test_ready_check_prompt(self):
        prompts = []
        items = [{"message_id": "w1", "when": "2026-12-20 10:00:00", "ai": {"title": "x"}, "chat": "群"}]
        autorun.S["waiting"]["w1"] = {"root": "w1", "project": "DemoProj", "chat": "群", "title": "x",
                                      "first_seen": time.strftime("%Y-%m-%d %H:%M:%S"), "state": "settling"}
        self.addCleanup(autorun.S["waiting"].pop, "w1", None)
        hooks = {"req_discussion": lambda it: ([{"x": 1}], "2026-12-20 10:00:00"),
                 "transcript_text": lambda m: mark("TRANSCRIPT"), "req_assigned": lambda it: True, "root": tempfile.gettempdir()}

        def fake_claude(prompt, *a, **k):
            prompts.append(prompt)
            return False, "超时", None, 0
        with mock.patch.dict(autorun.HOOKS, hooks), mock.patch.object(autorun.agent, "call_claude", side_effect=fake_claude), \
                mock.patch.object(autorun, "dispatch_waiting"), \
                mock.patch.dict(autorun.S["settings"], {"ready_check": True, "settle_min": 0}):
            autorun.check_waiting({"w1": items}, lambda k, i: None)
        self.assertEqual(len(prompts), 1)
        self.assert_contained(prompts[0], "TRANSCRIPT")
        self.assert_outside(prompts[0], material.brief(), "只输出一个 JSON")

    def test_reply_draft_prompt(self):
        prompts = []

        def fake_claude(prompt, *a, **k):
            prompts.append(prompt)
            return False, "", None, 0
        items = [{"when": "2026-12-20 10:00:00", "sender": mark("SENDER"), "content": mark("BODY")}]
        with mock.patch.object(reply.agent, "call_claude", side_effect=fake_claude), \
                mock.patch.object(reply, "git_context", return_value="abc1234 " + mark("COMMIT")):
            reply.draft(items, {"title": mark("TITLE")}, mark("ANALYSIS"), "DemoProj", "", "小王")
        self.assert_contained(prompts[0], "SENDER", "BODY", "TITLE", "ANALYSIS", "COMMIT")
        self.assert_outside(prompts[0], material.brief(), "只输出一个 JSON 对象")

    def test_team_weekly_prompt(self):
        week = {"label": "12.14-12.20", "entries": [{"person": mark("PERSON"), "group": "一组", "content": mark("WCONTENT"),
                                                     "output": mark("WOUT"), "plan": "", "issues": ""}]}
        p = weekly.build_prompt(week, ["DemoProj"])
        self.assert_contained(p, "PERSON", "WCONTENT", "WOUT")
        self.assert_outside(p, material.brief(), "=== 周报原文 ===")

    def test_my_weekly_prompt_wraps_jira_titles(self):
        week = {"label": "12.14-12.20", "start": "2026-12-14", "end": "2026-12-20"}
        src = {"commits": {}, "jira": ["DEMO-1 [Open] " + mark("JTITLE")], "builds": {}, "reqs": []}
        p = myweekly.build_prompt(week, "小王", src, "", None, ["DemoProj"])
        self.assert_contained(p, "JTITLE")
        self.assert_outside(p, material.brief(), "=== 本周经手的 Jira ===")


if __name__ == "__main__":
    unittest.main()
