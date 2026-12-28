"""把关：逻辑里不出现团队项目的名字、别名和工单键。这些是个例，应该放在配置里。

团队项目清单取自 assistant/templates/projects.default.json。清单里有一项是本工具自己（它的名字就是仓库
package.json 的 name，会出现在文件名和环境变量名里），不算在内。

- assistant/dashboard/ 下的 .py / .js / .html，除了 PENDING 里的，都必须干净。新加的模块自动受检。
- PENDING 是现在已经含个例的文件，留到统一清理配置的那一步处理。清理完一个就从名单里删掉一个，名单只减不增。
- ALSO_CHECKED 是 dashboard 目录之外、同样要求干净的文件。
"""
import glob
import json
import os
import re
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DASHBOARD = os.path.join(ROOT, "assistant", "dashboard")
TEMPLATE = os.path.join(ROOT, "assistant", "templates", "projects.default.json")

PENDING = ()        # 第 3 步「档案」把个例都搬进了配置，名单清空。以后不再往里加
ALSO_CHECKED = (
    "scripts/test-assistant.js",
    "assistant/tests/test_no_hardcoded_names.py",
    "assistant/tests/test_material.py",
    "assistant/tests/test_material_coverage.py",
    "assistant/tests/test_material_judge.py",
    "assistant/tests/test_cmdguard.py",
    "assistant/tests/test_attribution.py",
    "assistant/tests/test_attribution_api.py",
    "assistant/tests/manual/replay_attribution.py",
    "assistant/tests/manual/probe_cmd_restriction.py",
    "assistant/tests/test_archive.py",
    "assistant/tests/test_oplog.py",
    "assistant/tests/test_oplog_bridge.py",
    "assistant/tests/test_conf.py",
    "assistant/tests/test_extend.py",
    "assistant/tests/test_store.py",
    "assistant/tests/test_stats_api.py",
    "assistant/tests/test_observe.py",
    "assistant/tests/test_opstats.py",
    "assistant/tests/test_patrol.py",
    "assistant/tests/test_opcatalog.py",
    "assistant/tests/test_runner.py",
    "assistant/tests/test_talk.py",
    "assistant/tests/test_ladder.py",
    "assistant/tests/_xenv.py",
)


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def team_terms():
    """团队项目的名字、别名、工单键（去掉本工具自己那一项）"""
    self_name = (json.loads(_read(os.path.join(ROOT, "package.json"))).get("name") or "").lower()
    terms = set()
    for p in json.loads(_read(TEMPLATE)).get("projects") or []:
        names = [p.get("name") or ""] + list(p.get("aliases") or [])
        if self_name and self_name in [n.lower() for n in names]:
            continue
        terms.update(t for t in names + [p.get("jira") or ""] if t)
    return terms


def matcher(terms):
    """按整词匹配，不分大小写：词条前后不能紧挨着字母、数字或下划线"""
    body = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    return re.compile(r"(?<![A-Za-z0-9_])(?:" + body + r")(?![A-Za-z0-9_])", re.I)


def _in_style_name(text, m):
    """全小写、前面紧挨着连字符的，是样式名这类连写标识里的一段（如 .x-item-dp1），不是在说哪个项目"""
    return m.start() > 0 and text[m.start() - 1] == "-" and m.group(0).islower()


def find(text, rx):
    return sorted({m.group(0) for m in rx.finditer(text) if not _in_style_name(text, m)})


def hits(path, rx):
    return find(_read(path), rx)


class TestMatcher(unittest.TestCase):
    """先确认把关规则本身能抓到问题（用现编的词条，不依赖真实清单）"""

    def setUp(self):
        self.rx = matcher({"DemoProj", "dp1", "DEMO"})

    def test_catches_name_alias_and_ticket_key(self):
        self.assertTrue(self.rx.search('if project == "DemoProj":'))
        self.assertTrue(self.rx.search("群名里有 dp1 就算"))
        self.assertTrue(self.rx.search("见 DEMO-123"))
        self.assertTrue(self.rx.search("demoproj"))                 # 不分大小写

    def test_ignores_substrings_of_longer_words(self):
        self.assertIsNone(self.rx.search("DemoProjector"))
        self.assertIsNone(self.rx.search("xdp1"))
        self.assertIsNone(self.rx.search("my_demo_value"))
        self.assertIsNone(self.rx.search("DEMOS"))

    def test_lowercase_piece_of_a_hyphenated_name_is_not_a_hit(self):
        self.assertEqual(find(".x-item-dp1 { color:red } .x-dp1-sep {}", self.rx), [])
        self.assertEqual(find('names = ["dp1"]', self.rx), ["dp1"])           # 单独出现的照样算
        self.assertEqual(find("x-DemoProj", self.rx), ["DemoProj"])           # 带大写的照样算
        self.assertEqual(find("见 DEMO-123", self.rx), ["DEMO"])              # 工单键后面的连字符不影响


class TestNoHardcodedNames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.terms = team_terms()
        cls.rx = matcher(cls.terms)

    def test_team_list_is_loaded_and_excludes_this_tool(self):
        self.assertGreater(len(self.terms), 5)
        self_name = json.loads(_read(os.path.join(ROOT, "package.json")))["name"].lower()
        self.assertNotIn(self_name, {t.lower() for t in self.terms})

    def test_dashboard_files_outside_pending_are_clean(self):
        files = [f for ext in ("py", "js", "html") for f in glob.glob(os.path.join(DASHBOARD, "*." + ext))]
        self.assertGreater(len(files), 20)
        bad = {os.path.basename(f): hits(f, self.rx) for f in files
               if os.path.basename(f) not in PENDING and hits(f, self.rx)}
        self.assertEqual(bad, {}, "这些文件里出现了团队项目的名字 / 别名 / 工单键，应改成从配置读取")

    def test_also_checked_files_are_clean(self):
        bad = {}
        for rel in ALSO_CHECKED:
            path = os.path.join(ROOT, *rel.split("/"))
            if os.path.exists(path) and hits(path, self.rx):          # 还没建的文件先跳过
                bad[rel] = hits(path, self.rx)
        self.assertEqual(bad, {}, "这些文件里出现了团队项目的名字 / 别名 / 工单键，测试数据请用现编的名字")

    def test_pending_names_exist(self):
        """名单里写错的文件名会让那一项形同虚设"""
        missing = [n for n in PENDING if not os.path.exists(os.path.join(DASHBOARD, n))]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
