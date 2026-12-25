"""旁观采集：四个来源的采集、去重、水位线、开关，以及和操作流水的对账。

外部全部用假的函数和合成数据：不访问真实的工单系统和构建系统，不读真实的会话记录。
提交那一组里有一段用临时目录里现建的 git 仓库做端到端。
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from _xenv import DataDirCase
import conf
import extend
import observe
import oplog
import platform_compat
import store

T0 = time.mktime((2026, 3, 2, 10, 0, 0, 0, 0, -1))       # 一个周一的上午
NOW = T0 + 5 * 3600                                        # 「现在」：同一天下午
DAY = 86400
TODAY = time.strftime("%Y-%m-%d", time.localtime(NOW))
ME = ["demo-user", "演示用户"]
MINE = {"name": "demo-user", "displayName": "演示用户", "key": "demo-user-key",
        "emailAddress": "demo-user@example.invalid"}
OTHER = {"name": "other-user", "displayName": "别的人", "key": "other-user-key",
         "emailAddress": "other-user@example.invalid"}
MARK = "BODY-MARKER-7f3a9c"                                 # 会话正文里的特殊标记，任何输出里都不该出现
GIT = platform_compat.find_executable("git")


def _force_rm(path):
    """删临时目录。git 仓库里有只读文件，Windows 上要先去掉只读才删得掉。"""
    def fix(fn, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            fn(p)
        except OSError:
            pass
    shutil.rmtree(path, **({"onexc": fix} if sys.version_info >= (3, 12) else {"onerror": fix}))


def sha(n):
    return f"{n:040x}"


def local(ts):
    """面板构建数据里的时间写法：本地时间"""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def jtime(ts, hours=8):
    """工单系统的时间写法：2026-03-02T15:00:00.000+0800"""
    return datetime.fromtimestamp(ts, timezone(timedelta(hours=hours))).strftime("%Y-%m-%dT%H:%M:%S.000%z")


def status_item(fr, to):
    return {"field": "status", "fromString": fr, "toString": to}


def history(hid, ts, author, *items, hours=8):
    return {"id": str(hid), "created": jtime(ts, hours), "author": author, "items": list(items)}


def issue(key, *histories, summary="演示工单"):
    return {"key": key, "fields": {"summary": summary, "project": {"key": key.split("-")[0]}},
            "changelog": {"histories": list(histories)}}


def build(job, number, by, ts, status="success", history=None, **kw):
    """面板上一条构建数据的样子（一个构建任务最近一次构建 + 最近几次的历史）"""
    when = local(ts) if isinstance(ts, (int, float)) else ts
    b = {"folder": "demo_folder", "job": job, "path": "demo_folder/" + job, "key": "demo_folder/" + job, "url": "",
         "status": status, "time": when, "chat": "演示打包群", "sender": "bot", "number": number, "by": by,
         "duration": "", "change": "", "project": "DemoProj",
         "history": history if history is not None else [{"status": status, "number": number, "time": when}]}
    b.update(kw)
    return b


def line(commit, ts, subject):
    """假 git 的一行输出：提交号、提交时间、说明第一行"""
    return f"{commit}\x1f{int(ts)}\x1f{subject}"


def project_of_key(key):
    return {"DEMO": "DemoProj"}.get(key, "")


class FakeSearch:
    def __init__(self, issues):
        self.issues, self.calls = issues, []

    def __call__(self, jql, fields, expand, n):
        self.calls.append((jql, fields, expand, n))
        return self.issues


class FakeGit:
    """按仓库路径给输出；没列出的路径当作查不了；值是异常就抛出来"""

    def __init__(self, by_path):
        self.by_path, self.calls = by_path, []

    def __call__(self, args, cwd):
        self.calls.append((list(args), cwd))
        v = self.by_path.get(cwd)
        if isinstance(v, Exception):
            raise v
        if v is None:
            return False, "fatal: not a git repository"
        return True, "\n".join(v) + "\n"


class ObserveCase(DataDirCase):
    def setUp(self):
        super().setUp()
        if not conf.defined("observe.enabled"):
            observe.register()
        self.tmp = tempfile.mkdtemp(prefix="csm-obs-")
        self.addCleanup(_force_rm, self.tmp)
        self.home = os.path.join(self.tmp, "claude-home")
        self.repo = os.path.join(self.tmp, "DemoRepo")
        # 万一哪条路径漏了注入，也只会落到一个不存在的目录，碰不到真实的会话记录。
        # 只动这一个环境变量（整体打补丁再还原会把数据目录那个变量也还原成本用例的临时目录）
        old_home = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(self.tmp, "no-such-home")
        self.addCleanup(lambda: os.environ.pop("CLAUDE_CONFIG_DIR", None) if old_home is None
                        else os.environ.__setitem__("CLAUDE_CONFIG_DIR", old_home))
        # 同一个进程里别的测试可能已经把后台的真函数绑上了：先清掉，用例结束再还原
        bound, errors = dict(extend.CTX._fns), list(extend.ERRORS)
        extend.unbind()
        self.addCleanup(lambda: (extend.CTX._fns.clear(), extend.CTX._fns.update(bound)))
        self.addCleanup(lambda: extend.ERRORS.__setitem__(slice(None), errors))      # 用例里故意制造的出错记录不留给别人

    def enable(self, **more):
        for key, value in {"enabled": True, **more}.items():
            self.assertEqual(conf.put("personal", "observe." + key, value), (True, "已保存"))

    def session(self, sid, cwd, entry="claude-desktop", mtime=NOW - 600, folder="demo-dir", body="你好", lead=()):
        """造一个会话记录文件：lead 是排在前面的行，然后是一条带元数据和正文的消息"""
        d = os.path.join(self.home, "projects", folder)
        os.makedirs(d, exist_ok=True)
        rec = {"type": "user", "sessionId": sid, "cwd": cwd, "message": {"role": "user", "content": body},
               "timestamp": datetime.fromtimestamp(mtime - 300, timezone.utc).isoformat().replace("+00:00", "Z")}
        if entry is not None:
            rec["entrypoint"] = entry
        f = os.path.join(d, sid + ".jsonl")
        with open(f, "w", encoding="utf-8", newline="\n") as fh:
            for x in lead:
                fh.write((x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)) + "\n")
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.write(json.dumps({"type": "assistant", "message": {"content": body + "（回答）"}}, ensure_ascii=False) + "\n")
        os.utime(f, (mtime, mtime))
        return f

    def deps(self, **over):
        """一整套替身：每一项都注入，run_once 不会去取真的"""
        d = {"search": FakeSearch([]), "me_names": list(ME), "builds": [], "is_me": lambda by: by == "demo-user",
             "repos": [{"project": "DemoProj", "path": self.repo}], "authors": ["demo-user"], "ticket_keys": ["DEMO"],
             "project_of_key": project_of_key, "home": self.home, "git": FakeGit({self.repo: []})}
        d.update(over)
        return d

    def world(self, **over):
        """四个来源各有一件本人手动做的事"""
        self.session("sess-1", self.repo, mtime=NOW - 600)
        return self.deps(**{
            "search": FakeSearch([issue("DEMO-1", history(101, NOW - 3600, MINE, status_item("状态甲", "状态乙")))]),
            "builds": [build("demo_pack", "42", "demo-user", NOW - 1800)],
            "git": FakeGit({self.repo: [line(sha(1), NOW - 1200, "整理构建脚本")]}), **over})

    def observed(self):
        return [e for e in oplog.load() if e["ev"] == "observe"]

    def state(self):
        return store.load_json(store.path("oplog", "observe_state.json"), None)


class TestConfig(ObserveCase):
    def test_items_are_registered_with_defaults_labels_and_help(self):
        rows = {r["key"]: r for r in conf.describe() if r["key"].startswith("observe.")}
        self.assertEqual({k: r["default"] for k, r in rows.items()},
                         {"observe.enabled": False, "observe.tickets": True, "observe.builds": True,
                          "observe.commits": True, "observe.sessions": True, "observe.every_min": 30,
                          "observe.lookback_days": 7, "observe.build_match_min": 30})
        for key, r in rows.items():
            self.assertEqual(r["scope"], "personal", key)
            self.assertNotEqual(r["label"], key, key)
            self.assertTrue(r["help"], key)

    def test_numbers_are_validated(self):
        for key, bad, good in (("every_min", 4, 5), ("lookback_days", 0, 1), ("lookback_days", 61, 60),
                               ("build_match_min", -1, 0)):
            self.assertFalse(conf.put("personal", "observe." + key, bad)[0], (key, bad))
            self.assertTrue(conf.put("personal", "observe." + key, good)[0], (key, good))

    def test_build_match_window_in_seconds(self):
        self.assertEqual(observe.build_match_s(), 1800)
        conf.put("personal", "observe.build_match_min", 5)
        self.assertEqual(observe.build_match_s(), 300)


class TestTickets(ObserveCase):
    def collect(self, issues, me=ME, since=NOW - 3 * DAY + 60, **kw):
        self.search = FakeSearch(issues)
        return observe.collect_tickets(self.search, me, since, now=NOW, **kw)

    def test_takes_only_my_status_changes_inside_the_window(self):
        recs = self.collect([issue(
            "DEMO-1",
            history(101, NOW - 3600, MINE, status_item("状态甲", "状态乙")),
            history(102, NOW - 3000, OTHER, status_item("状态乙", "状态丙")),                       # 别人改的
            history(103, NOW - 2000, MINE, {"field": "assignee", "fromString": "甲", "toString": "乙"}),  # 改的不是状态
            history(104, NOW - 10 * DAY, MINE, status_item("状态丙", "状态甲")),                    # 太早
            history(105, NOW - 1000, MINE, {"field": "resolution", "fromString": "", "toString": "x"},
                    status_item("状态乙", "状态丙")),
            summary="登录后闪退" + "很长" * 40)], project_of_key=project_of_key)
        self.assertEqual([r["uid"] for r in recs], ["t:DEMO-1:101", "t:DEMO-1:105"])
        r = recs[0]
        self.assertEqual((r["item"], r["ts"], r["project"], r["op"]), ("ticket:DEMO-1", NOW - 3600, "DemoProj", "ticket.transition"))
        self.assertEqual(r["args"], {"source": "tickets", "from": "状态甲", "to": "状态乙"})
        self.assertEqual(r["refs"], {"ticket": ["DEMO-1"]})
        self.assertEqual(len(r["title"]), 60)
        self.assertTrue(r["title"].startswith("登录后闪退"))
        self.assertEqual(recs[1]["args"], {"source": "tickets", "from": "状态乙", "to": "状态丙"})

    def test_query_names_no_status_and_no_project(self):
        self.collect([issue("DEMO-1", history(101, NOW - 3600, MINE, status_item("状态甲", "状态乙")))],
                     project_of_key=project_of_key)
        (jql, fields, expand, n), = self.search.calls
        self.assertEqual(jql, 'status changed BY currentUser() AFTER "-3d" ORDER BY updated DESC')
        for word in ("状态甲", "状态乙", "DemoProj", "DEMO", "project", " FROM ", " TO ", " IN "):
            self.assertNotIn(word, jql)
        self.assertEqual(expand, "changelog")
        self.assertNotIn("description", fields)          # 不取工单正文
        self.assertNotIn("comment", fields)
        self.assertGreater(n, 0)

    def test_query_window_is_derived_from_since(self):
        for since, days in ((NOW - 3600, 1), (NOW - DAY - 5, 2), (NOW - 7 * DAY, 8), (NOW + 50, 1)):
            self.collect([], since=since)
            self.assertRegex(self.search.calls[0][0], r'^status changed BY currentUser\(\) AFTER "-\d+d" ORDER BY updated DESC$')
            self.assertIn(f'"-{days}d"', self.search.calls[0][0], since - NOW)

    def test_author_is_me_by_any_identifier_ignoring_case(self):
        one = [issue("DEMO-1", history(101, NOW - 3600, MINE, status_item("状态甲", "状态乙")))]
        for me in (["DEMO-USER"], ["演示用户"], ["Demo-User-Key"], ["DEMO-USER@example.INVALID"], ["  demo-user  ", "无关"]):
            self.assertEqual(len(self.collect(one, me=me)), 1, me)
        for me in (["demo"], ["other-user"], ["demo-user-key-2"]):       # 只是沾边的不算
            self.assertEqual(self.collect(one, me=me), [], me)

    def test_without_my_names_nothing_is_queried(self):
        self.assertEqual(self.collect([issue("DEMO-1", history(101, NOW - 60, MINE, status_item("状态甲", "状态乙")))], me=["", None]), [])
        self.assertEqual(self.search.calls, [])

    def test_uid_is_stable_across_runs_and_order(self):
        hs = [history(101, NOW - 3600, MINE, status_item("状态甲", "状态乙")),
              history(107, NOW - 600, MINE, status_item("状态乙", "状态甲"))]
        a = self.collect([issue("DEMO-1", *hs), issue("DEMO-2", history(55, NOW - 900, MINE, status_item("状态甲", "状态丙")))])
        b = self.collect([issue("DEMO-2", history(55, NOW - 900, MINE, status_item("状态甲", "状态丙"))), issue("DEMO-1", *reversed(hs))])
        self.assertEqual([r["uid"] for r in a], ["t:DEMO-1:101", "t:DEMO-2:55", "t:DEMO-1:107"])
        self.assertEqual(a, b)

    def test_time_zone_of_the_history_is_respected(self):
        recs = self.collect([issue("DEMO-1", history(1, NOW - 3600, MINE, status_item("状态甲", "状态乙"), hours=-5),
                                   history(2, NOW - 1800, MINE, status_item("状态乙", "状态甲"), hours=0))])
        self.assertEqual([r["ts"] for r in recs], [NOW - 3600, NOW - 1800])

    def test_unknown_project_is_empty_and_odd_data_is_skipped(self):
        boom = mock.Mock(side_effect=RuntimeError("认不出"))
        good = history(101, NOW - 3600, MINE, status_item("状态甲", "状态乙"))
        recs = self.collect([issue("DEMO-1", good), {"fields": {}}, "不是工单",
                             issue("ZZZ-9", history(3, NOW - 60, MINE, status_item("状态甲", "状态乙"))),
                             issue("DEMO-3", {"id": "9", "created": "不是时间", "author": MINE, "items": [status_item("a", "b")]},
                                   {"id": "", "created": jtime(NOW - 30), "author": MINE, "items": [status_item("a", "b")]},
                                   {"id": "8", "created": jtime(NOW - 30), "author": None, "items": None})],
                            project_of_key=lambda k: boom() if k == "ZZZ" else project_of_key(k))
        self.assertEqual([(r["uid"], r["project"]) for r in recs], [("t:DEMO-1:101", "DemoProj"), ("t:ZZZ-9:3", "")])
        self.assertEqual(self.collect([issue("DEMO-1", good)])[0]["project"], "")          # 没给认项目的函数


class TestBuilds(ObserveCase):
    def collect(self, builds, since=NOW - DAY, **kw):
        self.is_me = mock.Mock(side_effect=lambda by: by == "demo-user")
        return observe.collect_builds(builds, self.is_me, since, now=NOW, **kw)

    def test_takes_only_builds_i_triggered_that_have_a_number(self):
        recs = self.collect([build("demo_pack", "42", "demo-user", NOW - 1800),
                             build("demo_pack_b", "7", "other-user", NOW - 1700),        # 别人触发的
                             build("demo_pack_c", "", "demo-user", NOW - 1600),          # 没有构建号
                             build("demo_pack_d", "9", "", NOW - 1500),                  # 不知道谁触发的
                             "不是构建"])
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertEqual((r["item"], r["uid"], r["ts"], r["project"], r["op"], r["title"]),
                         ("build:demo_pack#42", "b:demo_pack#42", NOW - 1800, "DemoProj", "build.trigger", "demo_pack #42"))
        self.assertEqual(r["args"], {"source": "builds", "job": "demo_pack", "status": "success", "path": "demo_folder/demo_pack"})
        self.assertEqual(r["refs"], {"build": ["demo_pack#42"]})      # 不带任务名这一类标识：同名任务要靠时间窗口对账

    def test_older_builds_in_history_are_not_mine(self):
        hist = [{"status": "success", "number": "40", "time": local(NOW - 7200)},
                {"status": "failure", "number": "41", "time": local(NOW - 5400)},
                {"status": "running", "number": "42", "time": local(NOW - 1800)},
                {"status": "success", "number": "42", "time": local(NOW - 600)}]
        recs = self.collect([build("demo_pack", "42", "demo-user", NOW - 600, history=hist)])
        self.assertEqual([r["uid"] for r in recs], ["b:demo_pack#42"])
        self.assertEqual(recs[0]["ts"], NOW - 1800)                   # 这一次构建最早出现的时间
        # 最近一次是别人触发的：历史里哪一条都不算我的
        self.assertEqual(self.collect([build("demo_pack", "43", "other-user", NOW - 60, history=hist)]), [])

    def test_window_looks_at_the_latest_news_of_the_build(self):
        hist = [{"status": "running", "number": "42", "time": local(NOW - 3 * 3600)},
                {"status": "success", "number": "42", "time": local(NOW - 600)}]
        b = build("demo_pack", "42", "demo-user", NOW - 600, history=hist)
        self.assertEqual([r["ts"] for r in self.collect([b], since=NOW - 3600)], [NOW - 3 * 3600])
        self.assertEqual(self.collect([b], since=NOW - 300), [])
        self.assertEqual(self.collect([build("demo_pack", "42", "demo-user", NOW - 2 * DAY)]), [])

    def test_unreadable_time_falls_back_to_now_and_is_marked(self):
        r, = self.collect([build("demo_pack", "42", "demo-user", "刚刚")])
        self.assertEqual((r["ts"], r["args"].get("ts_guess")), (NOW, True))
        r, = self.collect([build("demo_pack", "42", "demo-user", None, history=[])])
        self.assertEqual((r["ts"], r["args"].get("ts_guess")), (NOW, True))

    def test_time_formats_seen_on_the_panel(self):
        minute = NOW - 1800 - (NOW - 1800) % 60
        for when, want in ((local(NOW - 1800), NOW - 1800), (local(NOW - 1800).replace(" ", "T"), NOW - 1800),
                           (local(minute)[:16], minute), (int((NOW - 1800) * 1000), NOW - 1800), (str(int(NOW - 1800)), NOW - 1800)):
            r, = self.collect([build("demo_pack", "42", "demo-user", NOW, history=[], time=when)])
            self.assertEqual((r["ts"], "ts_guess" in r["args"]), (want, False), when)

    def test_uid_is_stable_and_duplicates_collapse(self):
        a = self.collect([build("demo_pack", "42", "demo-user", NOW - 1800, status="running")])
        b = self.collect([build("demo_pack", "42", "demo-user", NOW - 600), build("demo_pack", 42, "demo-user", NOW - 500)])
        self.assertEqual([r["uid"] for r in a], [r["uid"] for r in b])
        self.assertEqual(len(b), 1)

    def test_matches_assistant_trigger_by_job_within_the_window(self):
        oplog.record("open", "ticket:DEMO-1", ts=NOW - 3000, who="assistant")
        oplog.record("act", "ticket:DEMO-1", ts=NOW - 2400, who="assistant", refs={"job": ["demo_pack"]})
        for r in self.collect([build("demo_pack", "42", "demo-user", NOW - 1800),         # 触发后 10 分钟
                               build("demo_pack", "43", "demo-user", NOW - 60)]):          # 触发后 39 分钟
            oplog.record("observe", r["item"], ts=r["ts"], who="manual", src="observe", refs=r["refs"], args=r["args"], uid=r["uid"])
        self.assertEqual(sorted(oplog.fold(oplog.load(), observe.build_match_s())), ["build:demo_pack#43", "ticket:DEMO-1"])
        conf.put("personal", "observe.build_match_min", 5)
        self.assertEqual(sorted(oplog.fold(oplog.load(), observe.build_match_s())),
                         ["build:demo_pack#42", "build:demo_pack#43", "ticket:DEMO-1"])


class TestCommitsFakeGit(ObserveCase):
    def collect(self, lines, keys=("DEMO",), since=NOW - DAY, authors=("demo-user",)):
        self.git = FakeGit({self.repo: lines})
        return observe.collect_commits([{"project": "DemoProj", "path": self.repo}], list(authors), since, list(keys), git=self.git)

    def items(self, *subjects, **kw):
        recs = self.collect([line(sha(i + 1), NOW - 1000 + i, s) for i, s in enumerate(subjects)], **kw)
        return [r["item"] for r in recs]

    def test_ticket_key_goes_to_the_ticket_and_the_rest_to_work_of_the_day(self):
        recs = self.collect([line(sha(1), NOW - 900, "DEMO-12 修复登录失败"), line(sha(2), NOW - 800, "整理构建脚本" + "很长" * 40)])
        self.assertEqual([(r["item"], r["uid"], r["op"], r["project"], r["ts"]) for r in recs],
                         [("ticket:DEMO-12", "c:" + sha(1), "commit", "DemoProj", NOW - 900),
                          (f"work:DemoProj@{TODAY}", "c:" + sha(2), "commit", "DemoProj", NOW - 800)])
        self.assertEqual(recs[0]["refs"], {"commit": [sha(1)], "ticket": ["DEMO-12"]})
        self.assertEqual(recs[1]["refs"], {"commit": [sha(2)]})
        self.assertEqual(recs[0]["args"], {"source": "commits"})
        self.assertEqual(recs[0]["title"], "DEMO-12 修复登录失败")
        self.assertEqual(len(recs[1]["title"]), 60)

    def test_key_needs_word_boundaries(self):
        work = f"work:DemoProj@{TODAY}"
        self.assertEqual(self.items("XDEMO-1 不是这个键", "DEMO-1x 后面粘着字母", "DEMO_2 不是横线", "DEMO- 3 断开了", "DEMO-4_5 粘着下划线",
                                    "DEMOS-6 更长的键", "只有 DEMO 没有号"), [work] * 7)
        self.assertEqual(self.items("修复DEMO-2问题", "feat(DEMO-3): 加开关", "[DEMO-4]改文案", "合并 feature-DEMO-5", "DEMO-6。", "见#DEMO-7"),
                         ["ticket:DEMO-2", "ticket:DEMO-3", "ticket:DEMO-4", "ticket:DEMO-5", "ticket:DEMO-6", "ticket:DEMO-7"])

    def test_key_ignores_case_and_first_one_wins(self):
        self.assertEqual(self.items("fix demo-8: 小写", "Demo-9 混写", "DEMO-10 和 DEMO-11 一起改", "先提 XDEMO-1 再提 demo-12"),
                         ["ticket:DEMO-8", "ticket:DEMO-9", "ticket:DEMO-10", "ticket:DEMO-12"])
        self.assertEqual(self.items("demo-1 和 DEMOB-2", "DEMOB-3 在前 DEMO-4 在后", keys=("demo", "DemoB")),
                         ["ticket:DEMO-1", "ticket:DEMOB-3"])

    def test_without_registered_keys_everything_is_work(self):
        self.assertEqual(self.items("DEMO-1 修复", keys=()), [f"work:DemoProj@{TODAY}"])

    def test_work_is_grouped_by_local_day_of_the_commit(self):
        yesterday = time.strftime("%Y-%m-%d", time.localtime(NOW - DAY))
        recs = self.collect([line(sha(1), NOW - DAY, "昨天的活"), line(sha(2), NOW - 60, "今天的活")], since=NOW - 2 * DAY)
        self.assertEqual([r["item"] for r in recs], [f"work:DemoProj@{yesterday}", f"work:DemoProj@{TODAY}"])

    def test_same_commit_in_several_repos_counts_once(self):
        other = os.path.join(self.tmp, "DemoRepoCopy")
        git = FakeGit({self.repo: [line(sha(0xabc), NOW - 900, "整理构建脚本")],
                       other: [line(sha(0xabc).upper(), NOW - 900, "整理构建脚本"), line(sha(2), NOW - 800, "另一个提交")]})
        recs = observe.collect_commits([{"project": "DemoProj", "path": self.repo}, {"project": "DemoProjB", "path": other}],
                                       ["demo-user"], NOW - DAY, ["DEMO"], git=git)
        self.assertEqual([(r["uid"], r["project"]) for r in recs], [("c:" + sha(0xabc), "DemoProj"), ("c:" + sha(2), "DemoProjB")])

    def test_git_failure_returns_empty_and_never_raises(self):
        broken = os.path.join(self.tmp, "Broken")
        raising = os.path.join(self.tmp, "Raising")
        git = FakeGit({raising: OSError("起不来"), self.repo: [line(sha(1), NOW - 900, "整理构建脚本")]})
        repos = [{"project": "A", "path": broken}, {"project": "B", "path": raising}, {"project": "DemoProj", "path": self.repo},
                 {"project": "没有路径"}, "不是字典"]
        recs = observe.collect_commits(repos, ["demo-user"], NOW - DAY, ["DEMO"], git=git)
        self.assertEqual([r["uid"] for r in recs], ["c:" + sha(1)])             # 一个仓库坏了不影响别的
        self.assertEqual(observe.collect_commits(repos[:2], ["demo-user"], NOW - DAY, ["DEMO"], git=git), [])
        self.assertEqual([c[1] for c in git.calls], [broken, raising, self.repo, broken, raising])

    def test_default_git_on_a_missing_path_returns_empty(self):
        self.assertEqual(observe.collect_commits([{"project": "DemoProj", "path": os.path.join(self.tmp, "nowhere")}],
                                                 ["demo-user"], NOW - DAY, ["DEMO"]), [])
        self.assertEqual(observe._run_git(["log", "-1"], os.path.join(self.tmp, "nowhere")), (False, ""))

    def test_garbage_lines_and_old_commits_are_skipped(self):
        recs = self.collect(["warning: 一行警告", line("abc123", NOW - 900, "提交号不完整"), f"{sha(3)}\x1f不是时间\x1f说明",
                             line(sha(4), NOW - 2 * DAY, "早于起点"), line(sha(5), NOW - DAY, "正好在起点上"), "", sha(6)])
        self.assertEqual([r["uid"] for r in recs], ["c:" + sha(5)])

    def test_without_authors_git_is_not_asked(self):
        self.assertEqual(self.collect([line(sha(1), NOW - 900, "整理构建脚本")], authors=("", None)), [])
        self.assertEqual(self.git.calls, [])

    def test_query_is_read_only_and_limited_to_me(self):
        self.collect([], authors=("demo.user", "演示用户", "demo-user@example.invalid", "demo.user"), since=NOW - DAY)
        (args, cwd), = self.git.calls
        self.assertEqual((args[0], cwd), ("log", self.repo))
        self.assertIn("--no-merges", args)
        self.assertIn(r"--author=demo\.user|演示用户|demo-user@example\.invalid", args)       # 名字按字面匹配，重复的去掉
        self.assertIn("--since=" + datetime.fromtimestamp(NOW - DAY, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00"), args)
        self.assertLess(args.index("--exclude=refs/stash"), args.index("--all"))


@unittest.skipUnless(GIT, "这台机器没有 git")
class TestCommitsRealGit(ObserveCase):
    """临时目录里现建一个仓库，用真的 git 走一遍"""

    def setUp(self):
        super().setUp()
        self.n = 0
        self.empty_cfg = os.path.join(self.tmp, "empty.gitconfig")
        open(self.empty_cfg, "w").close()
        os.makedirs(self.repo)
        self.git(self.repo, "init", "-q")
        for k, v in (("user.name", "demo-user"), ("user.email", "demo-user@example.invalid"), ("commit.gpgsign", "false")):
            self.git(self.repo, "config", k, v)

    def git(self, cwd, *args, when=None):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": self.empty_cfg, "GIT_TERMINAL_PROMPT": "0"}
        if when is not None:
            stamp = datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
            env.update(GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
        p = subprocess.run([GIT, *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            self.fail(f"git {' '.join(args)} 失败：{p.stderr or p.stdout}")
        return p.stdout.strip()

    def commit(self, msg, when, author=None):
        self.n += 1
        with open(os.path.join(self.repo, f"f{self.n}.txt"), "w", encoding="utf-8") as f:
            f.write(msg)
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "-m", msg, *(["--author", author] if author else []), when=when)
        return self.git(self.repo, "rev-parse", "HEAD")

    def scenario(self):
        self.commit("DEMO-1 很早以前的提交", T0 - 10 * DAY)
        c1 = self.commit("DEMO-12 修复登录失败", T0 + 100)
        c2 = self.commit("整理构建脚本", T0 + 200)
        self.commit("DEMO-13 别人的提交", T0 + 300, author="other-user <other-user@example.invalid>")
        main = self.git(self.repo, "rev-parse", "--abbrev-ref", "HEAD")
        self.git(self.repo, "checkout", "-q", "-b", "side")
        c3 = self.commit("side 分支：demo-14 小写的键", T0 + 400)
        self.git(self.repo, "checkout", "-q", main)
        c4 = self.commit("XDEMO-15 不是这个键", T0 + 500)
        self.git(self.repo, "merge", "-q", "--no-ff", "-m", "合并 side（DEMO-99）", "side", when=T0 + 600)
        with open(os.path.join(self.repo, "f1.txt"), "a", encoding="utf-8") as f:
            f.write("还没提交的改动")
        self.git(self.repo, "stash", when=T0 + 700)                  # 暂存区的存档不是提交
        return c1, c2, c3, c4

    def test_end_to_end_with_a_real_repository(self):
        c1, c2, c3, c4 = self.scenario()
        repos = [{"project": "DemoProj", "path": self.repo}]
        day = time.strftime("%Y-%m-%d", time.localtime(T0))
        recs = observe.collect_commits(repos, ["demo-user"], T0 - DAY, ["DEMO"])
        self.assertEqual([(r["item"], r["uid"], r["ts"], r["title"]) for r in recs],
                         [("ticket:DEMO-12", "c:" + c1, T0 + 100, "DEMO-12 修复登录失败"),
                          (f"work:DemoProj@{day}", "c:" + c2, T0 + 200, "整理构建脚本"),
                          ("ticket:DEMO-14", "c:" + c3, T0 + 400, "side 分支：demo-14 小写的键"),
                          (f"work:DemoProj@{day}", "c:" + c4, T0 + 500, "XDEMO-15 不是这个键")])
        self.assertEqual(recs[0]["refs"], {"commit": [c1], "ticket": ["DEMO-12"]})
        self.assertEqual(len(c1), 40)
        # 再采一遍：uid 不变
        self.assertEqual(observe.collect_commits(repos, ["demo-user"], T0 - DAY, ["DEMO"]), recs)
        # 按邮箱也认得出；起点是含在内的；名字按字面匹配（点号不当通配符）；别人的名字查不到我的提交
        self.assertEqual(observe.collect_commits(repos, ["DEMO-USER@example.invalid"], T0 - DAY, ["DEMO"]), recs)
        self.assertEqual([r["uid"] for r in observe.collect_commits(repos, ["demo-user"], T0 + 200, ["DEMO"])],
                         ["c:" + c2, "c:" + c3, "c:" + c4])
        self.assertEqual(observe.collect_commits(repos, ["demo.user"], T0 - DAY, ["DEMO"]), [])
        self.assertEqual(observe.collect_commits(repos, ["nobody-here"], T0 - DAY, ["DEMO"]), [])

    def test_author_name_in_chinese_is_found(self):
        mine = self.commit("用中文名提交的", T0 + 100, author="演示用户 <demo-cn@example.invalid>")
        self.commit("另一个中文名提交的", T0 + 200, author="别的人 <other-cn@example.invalid>")
        recs = observe.collect_commits([{"project": "DemoProj", "path": self.repo}], ["演示用户", "没有这个人"], T0 - DAY, ["DEMO"])
        self.assertEqual([(r["uid"], r["title"]) for r in recs], [("c:" + mine, "用中文名提交的")])

    def test_same_commits_seen_through_a_clone_count_once(self):
        c1, c2, c3, c4 = self.scenario()
        clone = os.path.join(self.tmp, "DemoRepoClone")
        self.git(self.tmp, "clone", "-q", self.repo, clone)
        recs = observe.collect_commits([{"project": "DemoProj", "path": self.repo}, {"project": "DemoProjB", "path": clone}],
                                       ["demo-user"], T0 - DAY, ["DEMO"])
        self.assertEqual([r["uid"] for r in recs], ["c:" + c for c in (c1, c2, c3, c4)])
        self.assertEqual({r["project"] for r in recs}, {"DemoProj"})
        # 只看克隆出来的那一份也是这四个：别的分支上的提交在远端分支里
        recs = observe.collect_commits([{"project": "DemoProjB", "path": clone}], ["demo-user"], T0 - DAY, ["DEMO"])
        self.assertEqual([r["uid"] for r in recs], ["c:" + c for c in (c1, c2, c3, c4)])

    def test_collecting_changes_nothing_in_the_repository(self):
        self.scenario()
        before = (self.git(self.repo, "for-each-ref"), self.git(self.repo, "status", "--porcelain"), self.git(self.repo, "stash", "list"))
        observe.collect_commits([{"project": "DemoProj", "path": self.repo}], ["demo-user"], T0 - DAY, ["DEMO"])
        self.assertEqual((self.git(self.repo, "for-each-ref"), self.git(self.repo, "status", "--porcelain"), self.git(self.repo, "stash", "list")), before)


class TestSessions(ObserveCase):
    def collect(self, repos=None, since=NOW - DAY, now=NOW):
        return observe.collect_sessions(self.home, repos or [{"project": "DemoProj", "path": self.repo}], since, now)

    def test_session_in_a_registered_repo_is_work_of_that_day(self):
        self.session("sess-1", self.repo, mtime=NOW - 600)
        r, = self.collect()
        self.assertEqual((r["item"], r["ts"], r["project"], r["op"], r["uid"]),
                         (f"work:DemoProj@{TODAY}", NOW - 600, "DemoProj", "session", f"s:sess-1:{TODAY}"))
        self.assertEqual(r["refs"], {"session": ["sess-1"]})
        self.assertEqual(r["args"], {"source": "sessions", "entry": "claude-desktop", "start_ts": NOW - 900})
        self.assertNotIn("title", r)

    def test_sessions_started_by_the_assistant_are_excluded(self):
        self.session("sess-sdk", self.repo, entry="sdk-cli")
        self.session("sess-sdk2", self.repo, entry="sdk-ts")
        self.session("sess-cli", self.repo, entry="cli")
        self.session("sess-old-format", self.repo, entry=None)          # 旧版记录不带入口类型：分不出来，按手动算
        self.assertEqual(sorted(r["refs"]["session"][0] for r in self.collect()), ["sess-cli", "sess-old-format"])
        self.assertNotIn("entry", next(r for r in self.collect() if r["refs"]["session"] == ["sess-old-format"])["args"])

    def test_sessions_outside_registered_repos_are_excluded_and_subdirs_count(self):
        self.session("sess-out", os.path.join(self.tmp, "Elsewhere"))
        self.session("sess-sibling", self.repo + "-other")              # 只是路径开头一样
        self.session("sess-parent", self.tmp)
        self.session("sess-nocwd", "")
        self.session("sess-sub", os.path.join(self.repo, "src", "deep"))
        self.session("sess-slash", self.repo.replace("\\", "/") + "/src/")
        self.session("sess-dots", os.path.join(self.repo, "src", "..", "lib"))
        self.assertEqual(sorted(r["refs"]["session"][0] for r in self.collect()), ["sess-dots", "sess-slash", "sess-sub"])

    def test_windows_paths_ignore_case_and_slash_direction(self):
        repos = [{"project": "DemoProj", "path": "D:\\Work\\DemoRepo"}]
        self.session("sess-a", "d:/work/demorepo")
        self.session("sess-b", "D:/WORK/DemoRepo/Sub/Dir")
        self.session("sess-c", "d:\\work\\DEMOREPO\\sub\\")
        self.session("sess-d", "D:\\Work\\DemoRepoX")                   # 别的目录
        self.session("sess-e", "E:\\Work\\DemoRepo")                    # 别的盘
        self.assertEqual(sorted(r["refs"]["session"][0] for r in self.collect(repos)), ["sess-a", "sess-b", "sess-c"])
        self.assertEqual([r["refs"]["session"][0] for r in self.collect([{"project": "DemoProj", "path": "d:/work/demorepo/"}])],
                         ["sess-a", "sess-b", "sess-c"])

    def test_nested_repos_go_to_the_innermost(self):
        inner = os.path.join(self.repo, "plugins", "Inner")
        self.session("sess-outer", os.path.join(self.repo, "src"), mtime=NOW - 700)
        self.session("sess-inner", os.path.join(inner, "src"), mtime=NOW - 600)
        recs = self.collect([{"project": "DemoProj", "path": self.repo}, {"project": "DemoProjB", "path": inner}])
        self.assertEqual([(r["refs"]["session"][0], r["project"]) for r in recs], [("sess-outer", "DemoProj"), ("sess-inner", "DemoProjB")])

    def test_stale_sessions_are_excluded(self):
        self.session("sess-old", self.repo, mtime=NOW - 2 * DAY)
        self.session("sess-edge", self.repo, mtime=NOW - DAY)
        self.session("sess-new", self.repo, mtime=NOW - 60)
        self.assertEqual([r["refs"]["session"][0] for r in self.collect()], ["sess-edge", "sess-new"])

    def test_same_session_active_on_another_day_is_recorded_per_day(self):
        f = self.session("sess-1", self.repo, mtime=NOW - DAY)
        first, = self.collect(since=NOW - 2 * DAY)
        os.utime(f, (NOW - 60, NOW - 60))
        again, = self.collect(since=NOW - 2 * DAY)
        self.assertEqual(first["uid"], "s:sess-1:" + time.strftime("%Y-%m-%d", time.localtime(NOW - DAY)))
        self.assertEqual(again["uid"], f"s:sess-1:{TODAY}")
        self.assertEqual(self.collect(since=NOW - 2 * DAY), [again])            # 同一天再采：uid 不变

    def test_conversation_text_never_leaves_the_file(self):
        self.session("sess-1", self.repo, body=MARK + " 这是对话正文")
        recs = self.collect()
        self.assertEqual(len(recs), 1)
        self.assertNotIn(MARK, json.dumps(recs, ensure_ascii=False))
        self.assertEqual(sorted(recs[0]), ["args", "item", "op", "project", "refs", "ts", "uid"])
        self.assertEqual(sorted(recs[0]["args"]), ["entry", "source", "start_ts"])

    def test_only_the_head_of_a_file_is_read(self):
        self.assertEqual(observe.HEAD_BYTES, 64 * 1024)
        filler = {"type": "summary", "summary": "占位" * 300}
        self.session("sess-near", self.repo, lead=[filler] * 5)
        self.session("sess-far", self.repo, lead=[filler] * 120)        # 带元数据的那一行排在 64KB 之后
        self.assertGreater(os.path.getsize(os.path.join(self.home, "projects", "demo-dir", "sess-far.jsonl")), observe.HEAD_BYTES)
        self.assertEqual([r["refs"]["session"][0] for r in self.collect()], ["sess-near"])

    def test_broken_files_and_missing_directories_are_skipped(self):
        self.assertEqual(self.collect(), [])                            # 配置目录还不存在
        self.assertEqual(observe.collect_sessions("", [{"project": "DemoProj", "path": self.repo}], 0, NOW), [])
        self.session("sess-ok", self.repo, lead=["这一行不是 JSON", "{\"半截\": ", "[1, 2, 3]", {"type": "summary", "cwd": 5, "timestamp": 7}])
        base = os.path.join(self.home, "projects")
        with open(os.path.join(base, "demo-dir", "sess-bin.jsonl"), "wb") as f:
            f.write(b"\xff\xfe\x00\x01" * 100)
        os.makedirs(os.path.join(base, "demo-dir", "sess-dir.jsonl"))       # 名字像会话记录的目录
        with open(os.path.join(base, "not-a-dir"), "w") as f:
            f.write("x")
        with open(os.path.join(base, "demo-dir", "notes.txt"), "w") as f:
            f.write("x")
        os.makedirs(os.path.join(base, "demo-dir", "sess-ok", "subagents"))
        self.assertEqual([r["refs"]["session"][0] for r in self.collect()], ["sess-ok"])
        self.assertEqual(observe.collect_sessions(self.home, [], 0, NOW), [])
        self.assertEqual(observe.collect_sessions(self.home, [{"project": "DemoProj", "path": ""}], 0, NOW), [])

    def test_future_file_time_is_capped_at_now(self):
        self.session("sess-1", self.repo, mtime=NOW + 3600)
        r, = self.collect()
        self.assertEqual((r["ts"], r["uid"]), (NOW, f"s:sess-1:{TODAY}"))


class TestRunOnce(ObserveCase):
    def test_disabled_does_nothing_at_all(self):
        self.session("sess-1", self.repo)
        fns = {k: mock.Mock() for k in ("search", "is_me", "project_of_key", "git")}
        with mock.patch.object(observe, "collect_sessions") as sessions:
            self.assertEqual(observe.run_once(NOW, self.deps(builds=[build("demo_pack", "42", "demo-user", NOW - 60)], **fns)),
                             {"enabled": False})
        for name, fn in fns.items():
            fn.assert_not_called()
        sessions.assert_not_called()
        self.assertEqual(oplog.load(), [])
        self.assertFalse(os.path.exists(store.path("oplog")))

    def test_records_one_event_per_new_thing(self):
        self.enable()
        self.assertEqual(observe.run_once(NOW, self.world()),
                         {"enabled": True, "tickets": 1, "builds": 1, "commits": 1, "sessions": 1, "at": NOW})
        evs = self.observed()
        self.assertEqual(sorted((e["args"]["source"], e["item"], e["uid"]) for e in evs),
                         [("builds", "build:demo_pack#42", "b:demo_pack#42"), ("commits", f"work:DemoProj@{TODAY}", "c:" + sha(1)),
                          ("sessions", f"work:DemoProj@{TODAY}", f"s:sess-1:{TODAY}"), ("tickets", "ticket:DEMO-1", "t:DEMO-1:101")])
        for e in evs:
            self.assertEqual((e["who"], e["src"], e["project"]), ("manual", "observe", "DemoProj"), e)
        self.assertEqual(sorted(e["ts"] for e in evs), [NOW - 3600, NOW - 1800, NOW - 1200, NOW - 600])
        st = self.state()
        self.assertEqual(st["last_run"], NOW)
        self.assertEqual({k: (v["wm"], v["uids"]) for k, v in st["sources"].items()},
                         {"tickets": (NOW, ["t:DEMO-1:101"]), "builds": (NOW, ["b:demo_pack#42"]),
                          "commits": (NOW, ["c:" + sha(1)]), "sessions": (NOW, [f"s:sess-1:{TODAY}"])})

    def test_running_again_records_nothing_twice(self):
        self.enable()
        deps = self.world()
        observe.run_once(NOW, deps)
        for later in (NOW + 60, NOW + 1800, NOW + 3000):
            r = observe.run_once(later, deps)
            self.assertEqual([r[k] for k in observe.SOURCES], [0, 0, 0, 0], later)
        self.assertEqual(len(self.observed()), 4)
        # 新出现的才记
        deps["git"].by_path[self.repo].append(line(sha(2), NOW + 3100, "DEMO-7 又一个提交"))
        r = observe.run_once(NOW + 3200, deps)
        self.assertEqual([r[k] for k in observe.SOURCES], [0, 0, 1, 0])
        self.assertEqual(len(self.observed()), 5)

    def test_duplicates_within_one_run_count_once(self):
        self.enable()
        b = build("demo_pack", "42", "demo-user", NOW - 1800)
        with mock.patch.object(observe, "collect_builds", return_value=observe.collect_builds([b], lambda by: True, 0, NOW) * 2):
            self.assertEqual(observe.run_once(NOW, self.deps(builds=[b]))["builds"], 1)
        self.assertEqual(len(self.observed()), 1)

    def test_first_run_looks_back_the_configured_days(self):
        self.enable()
        mine = [history(1, NOW - 8 * DAY, MINE, status_item("状态甲", "状态乙")),
                history(2, NOW - 6 * DAY, MINE, status_item("状态乙", "状态丙")),
                history(3, NOW - 2 * DAY, MINE, status_item("状态丙", "状态甲"))]
        deps = self.deps(search=FakeSearch([issue("DEMO-1", *mine)]))
        self.assertEqual(observe.run_once(NOW, deps)["tickets"], 2)             # 默认回看 7 天
        self.assertIn('"-8d"', deps["search"].calls[0][0])
        since = datetime.fromtimestamp(NOW - 7 * DAY, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        self.assertIn("--since=" + since, deps["git"].calls[0][0])
        shutil.rmtree(store.path("oplog"))
        self.enable(lookback_days=3)
        self.assertEqual(observe.run_once(NOW, deps)["tickets"], 1)
        self.assertEqual([e["uid"] for e in self.observed()], ["t:DEMO-1:3"])

    def test_watermark_advances_and_later_runs_look_back_one_hour(self):
        self.enable()
        deps = self.world()
        observe.run_once(NOW, deps)
        later = NOW + 2 * 3600
        # 上次水位线之前 1 小时以内的补得上，更早的不再看
        deps["search"].issues.append(issue("DEMO-2", history(201, NOW - 1800, MINE, status_item("状态甲", "状态乙")),
                                           history(202, NOW - 2 * 3600, MINE, status_item("状态乙", "状态甲"))))
        deps["git"].by_path[self.repo] += [line(sha(2), NOW - 1800, "补上的提交"), line(sha(3), NOW - 2 * 3600, "太早的提交")]
        self.session("sess-2", self.repo, mtime=NOW - 1800)
        self.session("sess-3", self.repo, mtime=NOW - 2 * 3600)
        deps["builds"] += [build("demo_pack_b", "5", "demo-user", NOW - 1800), build("demo_pack_c", "6", "demo-user", NOW - 2 * 3600)]
        r = observe.run_once(later, deps)
        self.assertEqual([r[k] for k in observe.SOURCES], [1, 1, 1, 1])
        self.assertEqual({e["uid"] for e in self.observed()} - {"t:DEMO-1:101", "b:demo_pack#42", "c:" + sha(1), f"s:sess-1:{TODAY}"},
                         {"t:DEMO-2:201", "c:" + sha(2), f"s:sess-2:{TODAY}", "b:demo_pack_b#5"})
        since = datetime.fromtimestamp(NOW - 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        self.assertIn("--since=" + since, deps["git"].calls[-1][0])
        st = self.state()
        self.assertEqual((st["last_run"], {v["wm"] for v in st["sources"].values()}), (later, {later}))
        # 时间倒着走的时候水位线不后退
        observe.run_once(NOW + 60, deps)
        self.assertEqual({v["wm"] for v in self.state()["sources"].values()}, {later})

    def test_one_failing_source_does_not_stop_the_others(self):
        cases = {"tickets": {"search": mock.Mock(side_effect=RuntimeError("工单系统连不上"))},
                 "builds": {"is_me": mock.Mock(side_effect=RuntimeError("认人出错"))},
                 "commits": {"git": FakeGit({})},
                 "sessions": {}}
        for bad, over in cases.items():
            shutil.rmtree(store.path("oplog"), ignore_errors=True)
            shutil.rmtree(self.home, ignore_errors=True)
            self.enable()
            deps = self.world(**over)
            patch = mock.patch.object(observe, "collect_sessions", side_effect=OSError("读不了")) if bad == "sessions" else mock.MagicMock()
            with patch:
                r = observe.run_once(NOW, deps)
            self.assertEqual(sorted(r[bad]), ["error"], bad)
            self.assertTrue(r[bad]["error"], bad)
            self.assertEqual([r[k] for k in observe.SOURCES if k != bad], [1, 1, 1], bad)
            self.assertEqual(sorted(e["args"]["source"] for e in self.observed()), sorted(k for k in observe.SOURCES if k != bad), bad)
            st = self.state()
            self.assertEqual({k: v["wm"] for k, v in st["sources"].items()}, {k: 0 if k == bad else NOW for k in observe.SOURCES}, bad)
            self.assertEqual(st["last_run"], NOW)
            # 修好以后，出错的那段补得回来
            r = observe.run_once(NOW + 1800, self.world())
            self.assertEqual([r[k] for k in observe.SOURCES], [1 if k == bad else 0 for k in observe.SOURCES], bad)
        self.assertIn("工单系统连不上", observe.run_once(NOW + 3600, self.world(**cases["tickets"]))["tickets"]["error"])

    def test_unknown_identity_is_reported_and_the_window_is_kept(self):
        self.enable()
        r = observe.run_once(NOW, self.world(me_names=[], authors=[]))
        self.assertEqual((r["tickets"], r["commits"]), ({"error": "还不知道本人在工单系统里的名字"}, {"error": "还不知道本人提交代码用的名字"}))
        self.assertEqual((r["builds"], r["sessions"]), (1, 1))
        r = observe.run_once(NOW + 3 * 3600, self.world())
        self.assertEqual((r["tickets"], r["commits"]), (1, 1))

    def test_watermark_waits_while_there_is_nothing_to_look_at(self):
        """后台刚启动时面板还没有构建数据、仓库还没登记：那一轮不算看过，等有了数据从原来的位置接着看"""
        self.enable()
        early = self.deps(builds=[], repos=[])
        r = observe.run_once(NOW, early)
        self.assertEqual([r[k] for k in observe.SOURCES], [0, 0, 0, 0])
        self.assertEqual({k: v["wm"] for k, v in self.state()["sources"].items()},
                         {"tickets": NOW, "builds": 0, "commits": 0, "sessions": 0})
        self.assertEqual(early["git"].calls, [])
        # 两个多小时以后数据齐了：那之前做的事还补得上（已经不在「往回多看 1 小时」之内）
        self.session("sess-1", self.repo, mtime=NOW - 600)
        late = self.deps(builds=[build("demo_pack", "42", "demo-user", NOW - 1800)],
                         git=FakeGit({self.repo: [line(sha(1), NOW - 1200, "整理构建脚本")]}))
        r = observe.run_once(NOW + 3 * 3600, late)
        self.assertEqual([r[k] for k in observe.SOURCES], [0, 1, 1, 1])
        self.assertEqual({v["wm"] for v in self.state()["sources"].values()}, {NOW + 3 * 3600})

    def test_each_switch_turns_off_only_its_own_source(self):
        for off in observe.SOURCES:
            shutil.rmtree(store.path("oplog"), ignore_errors=True)
            for name in observe.SOURCES:
                self.enable(**{name: name != off})
            deps = self.world(is_me=mock.Mock(side_effect=lambda by: by == "demo-user"))
            with mock.patch.object(observe, "collect_sessions", wraps=observe.collect_sessions) as sessions:
                r = observe.run_once(NOW, deps)
            self.assertEqual({k: r[k] for k in observe.SOURCES}, {k: 0 if k == off else 1 for k in observe.SOURCES}, off)
            called = {"tickets": bool(deps["search"].calls), "builds": deps["is_me"].called,
                      "commits": bool(deps["git"].calls), "sessions": sessions.called}
            self.assertEqual(called, {k: k != off for k in observe.SOURCES}, off)
            self.assertEqual(sorted(e["args"]["source"] for e in self.observed()), sorted(k for k in observe.SOURCES if k != off), off)
            self.assertEqual(self.state()["sources"][off], {"wm": 0, "uids": []}, off)

    def test_remembers_only_the_most_recent_uids(self):
        self.enable()
        lines = [line(sha(i), NOW - 1000 + i, f"提交 {i}") for i in (3, 1, 5, 2, 4)]
        with mock.patch.object(observe, "UID_KEEP", 2):
            self.assertEqual(observe.run_once(NOW, self.deps(git=FakeGit({self.repo: lines})))["commits"], 5)
            self.assertEqual(self.state()["sources"]["commits"]["uids"], ["c:" + sha(4), "c:" + sha(5)])
        self.assertEqual([e["uid"] for e in self.observed()], ["c:" + sha(i) for i in (1, 2, 3, 4, 5)])

    def test_a_malformed_record_is_skipped_not_fatal(self):
        self.enable()
        good = observe.collect_builds([build("demo_pack", "42", "demo-user", NOW - 60)], lambda by: True, 0, NOW)
        bad = [{"item": "没有类别", "ts": NOW - 90, "uid": "x:1"}, {"item": "build:demo_pack#1", "ts": NOW - 80},
               {"item": "build:demo_pack#2", "ts": NOW - 70, "uid": "x:2", "args": {"source": "builds", "o": object()}}]
        with mock.patch.object(observe, "collect_builds", return_value=bad + good):
            self.assertEqual(observe.run_once(NOW, self.deps(builds=[{"job": "demo_pack"}]))["builds"], 1)
        self.assertEqual([e["uid"] for e in self.observed()], ["b:demo_pack#42"])
        self.assertEqual(self.state()["sources"]["builds"], {"wm": NOW, "uids": ["b:demo_pack#42"]})

    def test_damaged_state_file_is_treated_as_a_fresh_start(self):
        self.enable()
        for junk in ("[1, 2]", "{\"sources\": {\"tickets\": 5, \"builds\": {\"wm\": \"昨天\", \"uids\": 7}}, \"last_run\": true}", "{半截"):
            shutil.rmtree(store.path("oplog"), ignore_errors=True)
            os.makedirs(store.path("oplog"))
            with open(store.path("oplog", "observe_state.json"), "w", encoding="utf-8") as f:
                f.write(junk)
            r = observe.run_once(NOW, self.world())
            self.assertEqual([r[k] for k in observe.SOURCES], [1, 1, 1, 1], junk)
            self.assertEqual(self.state()["last_run"], NOW)

    def test_nothing_from_the_conversation_reaches_any_output(self):
        self.enable()
        deps = self.world()
        self.session("sess-1", self.repo, mtime=NOW - 600, body=MARK + " 这是对话正文")
        r = observe.run_once(NOW, deps)
        self.assertEqual(r["sessions"], 1)
        self.assertNotIn(MARK, json.dumps(r, ensure_ascii=False))
        files = [os.path.join(d, n) for d, _, names in os.walk(self.data) for n in names]
        self.assertTrue(any(f.endswith(".jsonl") for f in files))
        for f in files:
            with open(f, "rb") as fh:
                self.assertNotIn(MARK.encode(), fh.read(), f)
        self.assertNotIn(MARK, json.dumps(oplog.load(), ensure_ascii=False))

    def test_only_read_only_calls_go_out(self):
        self.enable()
        deps = self.world()
        observe.run_once(NOW, deps)
        self.assertEqual({c[0][0] for c in deps["git"].calls}, {"log"})
        self.assertEqual(len(deps["search"].calls), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.home, "projects", "demo-dir", "sess-1.jsonl")))
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "projects", "demo-dir"))), ["sess-1.jsonl"])
        self.assertEqual(os.path.getmtime(os.path.join(self.home, "projects", "demo-dir", "sess-1.jsonl")), NOW - 600)


class TestDefaults(ObserveCase):
    """没注入的东西从后台绑定的函数和身份档案里取"""

    def test_uses_bound_functions_and_profile(self):
        self.enable()
        store.save_json(store.path("profile.json"), {"user_name": "演示用户", "git_name": "demo-user", "aliases": ["小演"],
                                                     "git_email": "demo-user@example.invalid", "jira_username": "demo-user"})
        extend.bind(snapshot=lambda: {"builds": [build("demo_pack", "42", "Started by demo-user", NOW - 1800),
                                                 build("demo_pack_b", "7", "other-user", NOW - 1700)]},
                    my_projects=lambda: ["DemoProj", "没有仓库的项目"],
                    repos_of=lambda p: [{"path": self.repo, "type": "code"}, {"path": ""}] if p == "DemoProj" else [],
                    all_projects=lambda: [{"name": "DemoProj", "jira": "demo", "aliases": []}, {"name": "别的项目", "jira": ""}],
                    me_jira=lambda: {"工单系统里的显示名", "演示用户"})
        self.session("sess-1", self.repo, mtime=NOW - 600)
        shown = {"name": "x", "displayName": "工单系统里的显示名"}
        search = FakeSearch([issue("DEMO-1", history(101, NOW - 3600, shown, status_item("状态甲", "状态乙")),
                                   history(102, NOW - 3000, MINE, status_item("状态乙", "状态丙")),
                                   history(103, NOW - 2400, OTHER, status_item("状态丙", "状态甲")))])
        git = FakeGit({self.repo: [line(sha(1), NOW - 1200, "demo-5 修一个问题")]})
        r = observe.run_once(NOW, {"search": search, "git": git, "home": self.home})
        self.assertEqual([r[k] for k in observe.SOURCES], [2, 1, 1, 1])
        by_uid = {e["uid"]: e for e in self.observed()}
        self.assertEqual(sorted(by_uid), ["b:demo_pack#42", "c:" + sha(1), f"s:sess-1:{TODAY}", "t:DEMO-1:101", "t:DEMO-1:102"])
        self.assertEqual(by_uid["t:DEMO-1:101"]["project"], "DemoProj")           # 工单键 → 项目
        self.assertEqual(by_uid["c:" + sha(1)]["item"], "ticket:DEMO-5")           # 已登记的工单键
        author = next(a for a in git.calls[0][0] if a.startswith("--author="))
        for name in ("演示用户", "demo-user", "小演", r"demo-user@example\.invalid"):
            self.assertIn(name, author)

    def test_empty_profile_and_nothing_bound_is_reported_not_guessed(self):
        self.enable()
        self.session("sess-1", self.repo)
        fns = {"search": mock.Mock(), "git": mock.Mock()}
        r = observe.run_once(NOW, {**fns, "home": self.home})
        for name in ("tickets", "commits"):
            self.assertEqual(sorted(r[name]), ["error"], name)
        self.assertEqual((r["builds"], r["sessions"]), (0, 0))        # 面板没有构建数据、没有已登记的仓库
        # 有构建数据但不知道本人是谁：说明白，不去猜
        extend.bind(snapshot=lambda: {"builds": [build("demo_pack", "42", "demo-user", NOW - 60)]})
        r = observe.run_once(NOW, {**fns, "home": self.home})
        self.assertEqual(r["builds"], {"error": "还不知道本人的名字，认不出哪些构建是本人触发的"})
        self.assertEqual(self.observed(), [])
        self.assertEqual({v["wm"] for v in self.state()["sources"].values()}, {0})
        for fn in fns.values():
            fn.assert_not_called()

    def test_session_home_and_ticket_search_come_from_existing_modules(self):
        fake_wp = types.SimpleNamespace(claude_home=lambda: "来自现有模块的目录")
        fake_reopen = types.SimpleNamespace(search=lambda *a: [])
        with mock.patch.dict(sys.modules, {"workprofile": fake_wp, "reopen": fake_reopen}):
            self.assertEqual(observe._default_home(), "来自现有模块的目录")
            self.assertIs(observe._default_search(), fake_reopen.search)
        with mock.patch.dict(sys.modules, {"workprofile": None}):        # 那个模块加载不了：认同一个环境变量
            self.assertEqual(observe._default_home(), os.path.join(self.tmp, "no-such-home"))


class TestReconcile(ObserveCase):
    def test_assistant_ticket_counts_once_and_only_the_unrelated_commit_is_manual(self):
        self.enable()
        oplog.record("open", "ticket:DEMO-1", ts=NOW - 7200, who="assistant", src="auto", project="DemoProj")
        oplog.record("close", "ticket:DEMO-1", ts=NOW - 3000, end="done", outcome="done")
        deps = self.deps(search=FakeSearch([issue("DEMO-1", history(101, NOW - 3600, MINE, status_item("状态甲", "状态乙")))]),
                         git=FakeGit({self.repo: [line(sha(1), NOW - 1200, "整理构建脚本")]}))
        r = observe.run_once(NOW, deps)
        self.assertEqual([r[k] for k in observe.SOURCES], [1, 0, 1, 0])
        items = oplog.fold(oplog.load(), observe.build_match_s())
        self.assertEqual(sorted(items), ["ticket:DEMO-1", f"work:DemoProj@{TODAY}"])
        ticket = items["ticket:DEMO-1"]
        self.assertEqual((ticket["who"], ticket["matched"], ticket["observed"], ticket["status"], ticket["outcome"]),
                         ("assistant", 1, [], "closed", "done"))
        manual = [it for it in items.values() if it["who"] == "manual"]
        self.assertEqual([(it["item"], it["kind"], it["title"], it["refs"]) for it in manual],
                         [(f"work:DemoProj@{TODAY}", "work", "整理构建脚本", {"commit": [sha(1)[:7]]})])
        self.assertEqual([o["source"] for o in manual[0]["observed"]], ["commits"])

    def test_commit_for_a_ticket_the_assistant_handled_is_not_manual(self):
        self.enable()
        oplog.record("open", "task:n1", ts=NOW - 7200, who="assistant", refs={"ticket": ["DEMO-1"], "session": ["sess-task"]})
        self.session("sess-task", self.repo, entry="claude-desktop", mtime=NOW - 900)      # 接着助手的会话在桌面端做
        self.session("sess-mine", self.repo, mtime=NOW - 800)
        deps = self.deps(git=FakeGit({self.repo: [line(sha(1), NOW - 1200, "demo-1 手动补一处"), line(sha(2), NOW - 1100, "DEMO-2 另一张工单")]}))
        observe.run_once(NOW, deps)
        items = oplog.fold(oplog.load())
        self.assertEqual(sorted(items), ["task:n1", "ticket:DEMO-2", f"work:DemoProj@{TODAY}"])
        self.assertEqual(items["task:n1"]["matched"], 2)
        self.assertEqual((items["ticket:DEMO-2"]["who"], items[f"work:DemoProj@{TODAY}"]["refs"]), ("manual", {"session": ["sess-mine"]}))


class TestTick(ObserveCase):
    def tick_at(self, ts):
        with mock.patch.object(observe, "_now", return_value=ts), \
                mock.patch.object(observe, "run_once", wraps=observe.run_once) as run:
            observe.tick()
        return run.call_count

    def test_does_nothing_while_disabled(self):
        self.assertEqual(self.tick_at(NOW), 0)
        self.assertIsNone(self.state())

    def test_runs_only_when_the_interval_has_passed(self):
        self.enable(tickets=False, builds=False, commits=False, sessions=False)       # 只看节奏，不采任何东西
        self.assertEqual(self.tick_at(NOW), 1)                      # 从没跑过：马上跑
        self.assertEqual(self.state()["last_run"], NOW)
        self.assertEqual(self.tick_at(NOW + 60), 0)
        self.assertEqual(self.tick_at(NOW + 30 * 60 - 1), 0)
        self.assertEqual(self.tick_at(NOW + 30 * 60), 1)
        self.assertEqual(self.state()["last_run"], NOW + 30 * 60)
        self.enable(every_min=5)
        self.assertEqual(self.tick_at(NOW + 34 * 60), 0)
        self.assertEqual(self.tick_at(NOW + 35 * 60), 1)
        self.assertEqual(self.tick_at(NOW), 1)                      # 时钟往回拨了：不会一直等下去

    def test_passes_the_clock_to_run_once(self):
        self.enable()
        with mock.patch.object(observe, "_now", return_value=NOW), mock.patch.object(observe, "run_once") as run:
            observe.tick()
        run.assert_called_once_with(NOW)

    def test_is_registered_as_a_background_loop(self):
        self.assertIn(("observe", 60.0, observe.tick), extend.LOOPS)


if __name__ == "__main__":
    unittest.main()
