"""项目档案：配置项、团队模板、惰性集合，以及引擎里读配置的那几处。"""
import json
import os
import re
import sys
import tempfile
import unittest

from _xenv import DataDirCase
import archive
import conf

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TEMPLATE = os.path.join(ROOT, "assistant", "templates", "team.default.json")


def template_values():
    with open(TEMPLATE, encoding="utf-8") as f:
        return json.load(f)["values"]


class TestTemplate(DataDirCase):
    def test_every_template_key_is_defined_and_valid(self):
        for key, value in template_values().items():
            self.assertTrue(conf.defined(key), key + " 在模板里，但没有登记")
            self.assertEqual(conf.source(key), "template", key + " 的模板值没有通过校验")
            self.assertEqual(conf.get(key), value)

    def test_values_the_engine_cannot_work_without_are_in_the_template(self):
        vals = template_values()
        for key in ("jira.status.open", "jira.status.reopened", "jira.status.in_progress", "jira.status.resolved",
                    "jira.status.done_extra", "jira.status.closed", "jira.status.handed_to_qa", "jira.bug_types",
                    "jira.transition.start", "jira.transition.reopen", "jira.transition.resolve", "principles.by_role",
                    "principles.generic",
                    "feeds.bundle_map", "feeds.service_map", "layout.resource_path"):
            self.assertTrue(vals.get(key), key)
        for mode in ("worktree", "inplace"):
            self.assertEqual(sorted(vals["rules.env." + mode]), sorted(archive.ENGINES))

    def test_feed_maps_only_point_at_listed_projects(self):
        with open(os.path.join(ROOT, "assistant", "templates", "projects.default.json"), encoding="utf-8") as f:
            names = {p["name"] for p in json.load(f)["projects"]}
        vals = template_values()
        self.assertLessEqual(set(vals["feeds.bundle_map"].values()) | set(vals["feeds.service_map"].values()), names)
        for key in vals["feeds.service_map"]:
            self.assertRegex(key, r"^[a-z0-9]+$")


class TestLazySet(DataDirCase):
    def test_reads_config_at_use_time_and_ignores_case(self):
        s = archive.LazySet("jira.status.open")
        before = sorted(s)
        self.assertTrue(before)
        self.assertEqual(conf.put("team", "jira.status.open", ["Backlog", " Ready "]), (True, "已保存"))
        self.assertEqual(sorted(s), ["backlog", "ready"])
        self.assertIn("backlog", s)
        self.assertNotIn(before[0], s)
        self.assertEqual(len(s), 2)

    def test_unions_stay_lazy_between_lazy_sets_and_eager_with_plain_sets(self):
        a, b = archive.LazySet("jira.status.open"), archive.LazySet("jira.status.reopened")
        both = a | b
        self.assertIsInstance(both, archive.LazySet)
        conf.put("team", "jira.status.open", ["x"])
        conf.put("team", "jira.status.reopened", ["y"])
        self.assertEqual(sorted(both), ["x", "y"])
        self.assertEqual(both | set(), frozenset({"x", "y"}))
        self.assertEqual({"z"} | both, frozenset({"x", "y", "z"}))
        self.assertEqual(both, {"x", "y"})

    def test_unconfigured_set_matches_nothing(self):
        conf.put("team", "jira.bug_types", [])
        self.assertNotIn("bug", archive.LazySet("jira.bug_types"))
        self.assertEqual(list(archive.LazySet("jira.bug_types")), [])


class TestHelpers(DataDirCase):
    def test_empty_transition_pattern_never_matches(self):
        conf.put("team", "jira.transition.start", "")
        self.assertIsNone(re.search(archive.pattern("jira.transition.start"), "开始任务"))
        self.assertIsNone(re.search(archive.pattern("jira.transition.start"), ""))
        conf.put("team", "jira.transition.start_exclude", "")
        self.assertIsNone(archive.exclude("jira.transition.start_exclude"))

    def test_bad_regex_is_refused(self):
        ok, msg = conf.put("team", "jira.transition.start", "开始(")
        self.assertFalse(ok)
        self.assertIn("正则", msg)

    def test_jql_in(self):
        conf.put("team", "jira.status.handed_to_qa", ["In Test", '带"引号'])
        self.assertEqual(archive.jql_in("status", "jira.status.handed_to_qa"), 'status in ("In Test", "带引号")')
        conf.put("team", "jira.status.handed_to_qa", [])
        self.assertEqual(archive.jql_in("status", "jira.status.handed_to_qa"), 'status in ("（没有配置）")')

    def test_project_can_add_its_own_bundle_ids_and_services(self):
        base_b, base_s = archive.bundle_map(), archive.service_map()
        conf.put("project", "feeds.bundle_ids", ["Com.Demo.NewGame"], project="DemoProj")
        conf.put("project", "feeds.services", ["Demo_Game-2"], project="DemoProj")
        self.assertEqual(archive.bundle_map(), {**base_b, "com.demo.newgame": "DemoProj"})
        self.assertEqual(archive.service_map(), {**base_s, "demogame2": "DemoProj"})
        self.assertEqual(list(archive.service_map())[:len(base_s)], list(base_s))      # 原有的顺序不变

    def test_principles_go_by_role_unless_i_wrote_my_own(self):
        by_role, generic = template_values()["principles.by_role"], template_values()["principles.generic"]
        self.assertGreaterEqual(len(by_role), 2)
        for role, rows in by_role.items():
            self.assertEqual(archive.principles(role), rows, role)
        for unknown in ("", None, "没有这个工种"):
            self.assertEqual(archive.principles(unknown), generic)
        self.assertEqual(archive.principles(), generic)
        self.assertFalse(conf.put("personal", "principles", ["只接程序的事", "  "])[0])     # 空的一条不收
        conf.put("personal", "principles", ["只接程序的事"])
        for role in list(by_role) + [""]:
            self.assertEqual(archive.principles(role), ["只接程序的事"])               # 本人写了：以本人的为准
        conf.reset("personal", "principles")
        self.assertTrue(conf.put("team", "principles.by_role", {"合成工种": ["只做合成的事"]})[0])
        self.assertEqual(archive.principles("合成工种"), ["只做合成的事"])
        self.assertEqual(archive.principles(next(iter(by_role))), generic)             # 团队改了表：表里没有的工种用通用的
        for bad in ({"合成工种": []}, {"合成工种": "一句话"}, {"": ["x"]}, {"合成工种": ["x", " "]}):
            self.assertFalse(conf.put("team", "principles.by_role", bad)[0], bad)
        self.assertFalse(conf.put("project", "principles", ["x"], project="DemoProj")[0])     # 不是项目层的东西

    def test_env_rules_follow_engine_type_per_project(self):
        classic = archive.env_rules("inplace", "A")
        self.assertEqual(classic, template_values()["rules.env.inplace"]["classic"])
        conf.put("project", "engine", "generic", project="B")
        self.assertEqual(archive.env_rules("inplace", "B"), template_values()["rules.env.inplace"]["generic"])
        self.assertEqual(archive.env_rules("inplace", "A"), classic)                 # 改一个项目不影响另一个
        self.assertEqual(archive.env_rules("inplace", None), classic)
        conf.put("team", "rules.env.inplace", {"classic": "只有这一份"})
        self.assertEqual(archive.env_rules("inplace", "B"), "只有这一份")             # 没有这个类型的就退回原来那份
        self.assertFalse(conf.put("project", "engine", "别的", project="B")[0])

    def test_resource_path_must_stay_inside_the_repo(self):
        for bad in ("/abs", "C:/x", "../up", "a/../../b"):
            self.assertFalse(conf.put("project", "layout.resource_path", bad, project="P")[0], bad)
        self.assertTrue(conf.put("project", "layout.resource_path", "Assets\\Art/", project="P")[0])
        self.assertEqual(archive.resource_path("P"), "Assets/Art")
        self.assertEqual(archive.resource_path("Q"), template_values()["layout.resource_path"])
        conf.put("project", "layout.resource_path", "", project="P")
        self.assertEqual(archive.resource_path("P"), "")
        conf.put("project", "resource.writable", True, project="P")
        self.assertFalse(archive.resource_writable("P"))            # 没有资源库目录，可写没有意义


class TestEngineReadsConfig(DataDirCase):
    """引擎里读配置的几处：默认等同原来的行为，改了配置才变。"""

    def setUp(self):
        super().setUp()
        sys.path.insert(0, os.path.join(ROOT, "assistant"))
        import autorun
        self.autorun = autorun
        self.tmp = tempfile.mkdtemp()
        self.repo, self.wt = os.path.join(self.tmp, "repo"), os.path.join(self.tmp, "wt")
        os.makedirs(self.repo)
        os.makedirs(self.wt)
        self.res = template_values()["layout.resource_path"]
        with open(os.path.join(self.repo, ".gitmodules"), "w", encoding="utf-8") as f:
            f.write(f'[submodule "a"]\n\tpath = {self.res}\n[submodule "b"]\n\tpath = Lib/Other\n')
        self.cj = os.path.join(self.tmp, "c.json")
        with open(self.cj, "w", encoding="utf-8") as f:
            json.dump({"projects": {}}, f)

    def cmd(self, **kw):
        t = {"id": "1", "repo": self.repo, "worktree": self.wt, "branch": "b", "project": "P", "claude_cwd": self.repo}
        t.update(kw)
        cmd = self.autorun.claude_cmd(t, "p", claude_json=self.cj)
        a, d, m = cmd.index("--allowedTools"), cmd.index("--disallowedTools"), cmd.index("--model")
        return cmd[a + 1:d], cmd[d + 1:m]

    def test_resource_lib_read_rules_follow_configured_path(self):
        allowed, _ = self.cmd()
        self.assertIn(f"Bash(git -C {self.repo}/{self.res} log:*)", allowed)
        conf.put("project", "layout.resource_path", "Assets/Art", project="P")
        allowed, _ = self.cmd()
        self.assertIn(f"Bash(git -C {self.repo}/Assets/Art log:*)", allowed)
        self.assertNotIn(f"Bash(git -C {self.repo}/{self.res} log:*)", allowed)
        conf.put("project", "layout.resource_path", "", project="P")
        allowed, _ = self.cmd()
        self.assertFalse([a for a in allowed if a.startswith(f"Bash(git -C {self.repo}/")], "没有资源库就不该有这组规则")

    def test_writable_only_lifts_the_edit_ban_on_the_resource_dir(self):
        def bans(denied):
            return sorted(x for x in denied if x.startswith(("Edit(", "Write(", "MultiEdit(")))
        _, before = self.cmd(inplace=True, worktree=self.repo)
        self.assertEqual(len(bans(before)), 6)                     # 两个子模块各三条
        conf.put("project", "resource.writable", True, project="P")
        allowed, after = self.cmd(inplace=True, worktree=self.repo)
        lifted = sorted(set(bans(before)) - set(bans(after)))
        self.assertEqual(len(lifted), 3)
        self.assertTrue(all(x.endswith(f"/{self.res}/**)") for x in lifted), lifted)
        self.assertEqual([x for x in after if x not in before], [])                      # 没有多出别的
        self.assertEqual(sorted(set(before) - set(after)), lifted)                        # 也没有少掉别的
        self.assertFalse([a for a in allowed if f"/{self.res} commit" in a or f"/{self.res} add" in a], "资源库里的提交不放行")
        _, other = self.cmd(inplace=True, worktree=self.repo, project="Q")
        self.assertEqual(other, before)                                                   # 别的项目不受影响

    def test_env_rules_default_and_generic(self):
        t = {"repo": self.repo, "project": "P"}
        text = self.autorun.env_rules(t)
        self.assertIn(self.repo, text)
        self.assertNotIn("{repo}", text)
        self.assertEqual(self.autorun.env_rules({**t, "inplace": True}), template_values()["rules.env.inplace"]["classic"])
        conf.put("project", "engine", "generic", project="P")
        self.assertEqual(self.autorun.env_rules({**t, "inplace": True}), template_values()["rules.env.inplace"]["generic"])
        self.assertIn(self.repo, self.autorun.env_rules(t))

    def test_jira_sets_follow_config(self):
        self.assertIn("qa review", self.autorun.JIRA_DONE_STATUSES)
        conf.put("team", "jira.status.done_extra", ["verified"])
        self.assertNotIn("qa review", self.autorun.JIRA_DONE_STATUSES)
        self.assertIn("verified", self.autorun.JIRA_DONE_STATUSES)
        self.assertIn(template_values()["jira.status.resolved"][0], self.autorun.JIRA_DONE_STATUSES)


if __name__ == "__main__":
    unittest.main()


class TestJiraKeyCheck(DataDirCase):
    """保存工单键时向 Jira 核对。默认关；这里的网络请求全部是假的。"""

    def setUp(self):
        super().setUp()
        import extend
        self.extend = extend
        self.saved = dict(extend.CTX._fns)          # 同一个进程里别的测试可能已经绑过，用完原样放回去
        extend.bind(jira_base=lambda: "http://jira.invalid", jira_token=lambda: "t")
        self.calls = []

    def tearDown(self):
        self.extend.CTX._fns.clear()
        self.extend.CTX._fns.update(self.saved)
        super().tearDown()

    def answer(self, project, myself=200):
        import io
        import urllib.error
        from unittest import mock

        def fake(req, timeout=0):
            self.calls.append(req.full_url)
            how = myself if req.full_url.endswith("/myself") else project
            if how == 200:
                return io.BytesIO(b"{}")
            if isinstance(how, int):
                raise urllib.error.HTTPError(req.full_url, how, "x", {}, None)
            raise OSError("网络不通")
        return mock.patch("urllib.request.urlopen", fake)

    def test_off_by_default_and_then_nothing_is_asked(self):
        with self.answer(404):
            self.assertEqual(archive.jira_key_problem("DEMO"), "")
            self.assertEqual(archive.jira_key_problem("写法不对-1"), "")
        self.assertEqual(self.calls, [])

    def test_only_a_definite_not_found_blocks_saving(self):
        conf.put("personal", "jira.check_key_on_save", True)
        for how, blocked in ((200, False), (404, True), (401, False), (403, False), (500, False), ("down", False)):
            with self.answer(how):
                self.assertEqual(bool(archive.jira_key_problem("DEMO")), blocked, how)
        self.assertEqual(self.calls[:2], ["http://jira.invalid/rest/api/2/myself", "http://jira.invalid/rest/api/2/project/DEMO"])

    def test_not_found_is_not_trusted_when_the_token_does_not_work(self):
        conf.put("personal", "jira.check_key_on_save", True)
        for myself in (401, 403, 404, "down"):
            self.calls.clear()
            with self.answer(404, myself=myself):
                self.assertEqual(archive.jira_key_problem("DEMO"), "", myself)
            self.assertEqual(len(self.calls), 1, "令牌没确认能用，就不该再去问项目")

    def test_empty_key_and_bad_format_do_not_hit_the_network(self):
        conf.put("personal", "jira.check_key_on_save", True)
        with self.answer(404):
            self.assertEqual(archive.jira_key_problem(""), "")
            self.assertIn("写法不对", archive.jira_key_problem("DEMO-1"))
            self.assertIn("写法不对", archive.jira_key_problem("../x"))
        self.assertEqual(self.calls, [])

    def test_without_token_nothing_is_asked_and_nothing_is_blocked(self):
        conf.put("personal", "jira.check_key_on_save", True)
        self.extend.bind(jira_token=lambda: "")
        with self.answer(404):
            self.assertEqual(archive.jira_key_problem("DEMO"), "")
        self.assertEqual(self.calls, [])


class TestJobParamDefs(DataDirCase):
    """构建任务表里可选的参数定义：类型和可选项。没有它的老登记照旧合规。"""

    def put(self, entry):
        return conf.put("project", "jenkins.jobs", {"合成任务": dict({"url": "https://ci.example.test/job/a"}, **entry)}, project="DemoProj")

    def test_old_entries_without_definitions_still_pass(self):
        self.assertEqual(self.put({"kind": "daily", "params": {"BRANCH": "main", "CLEAN": False}}), (True, "已保存"))
        self.assertEqual(self.put({}), (True, "已保存"))

    def test_good_definitions(self):
        ok, msg = self.put({"params": {"BRANCH": "main", "CLEAN": False, "ENV": "dev", "FILE": ""},
                            "param_defs": {"BRANCH": {"type": "text"}, "CLEAN": {"type": "bool", "choices": []},
                                           "ENV": {"type": "choice", "choices": ["dev", "prod"]}, "FILE": {"type": "other"}}})
        self.assertTrue(ok, msg)
        self.assertEqual(conf.get("jenkins.jobs", project="DemoProj")["合成任务"]["param_defs"]["ENV"]["choices"], ["dev", "prod"])

    def test_bad_definitions_are_refused(self):
        base = {"BRANCH": "main"}
        for defs, word in (("不是表", "键值表"), ({"BRANCH": "text"}, "类型"), ({"BRANCH": {"type": "number"}}, "类型"),
                           ({"BRANCH": {"type": "choice", "choices": "dev"}}, "可选项"),
                           ({"BRANCH": {"type": "choice", "choices": [1, 2]}}, "可选项"),
                           ({"BRANCH": {"type": "choice", "choices": ["x"] * 51}}, "可选项"),
                           ({"OTHER": {"type": "text"}}, "默认参数里没有")):
            ok, msg = self.put({"params": base, "param_defs": defs})
            self.assertFalse(ok, defs)
            self.assertIn(word, msg)
