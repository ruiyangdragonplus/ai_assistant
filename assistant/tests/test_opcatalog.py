"""操作目录：声明的校验、读取、匹配、参数解析。数据是合成的。"""
import json
import os

from _xenv import DataDirCase
import conf
import extend
import opcatalog

P = "DemoProj"


def decl(**kw):
    d = {"name": "合成操作", "aliases": ["合成一下"], "summary": "测试用",
         "params": [{"name": "job", "label": "构建任务", "from": "project:jenkins.jobs"},
                    {"name": "note", "label": "备注", "default": "", "required": False}],
         "steps": [{"run": "jenkins_build", "with": {"job": "{job}", "params": {"NOTE": "{note}"}}, "label": "触发「{job}」"}],
         "level": "confirm", "projects": ["*"]}
    d.update(kw)
    return d


class Base(DataDirCase):
    def put(self, d, fname=None):
        folder = os.path.join(self.data, opcatalog.DIR_NAME)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, fname or d["name"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)

    def jobs(self, *names, project=P):
        conf.put("project", "jenkins.jobs", {n: {"url": "https://ci.example.test/job/" + str(i), "kind": "daily"}
                                             for i, n in enumerate(names)}, project=project)


class TestProblem(Base):
    def test_good_declaration(self):
        self.assertEqual(opcatalog.problem(decl()), "")

    def test_bad_declarations(self):
        bad = [None, [], decl(name=""), decl(name="a/b"), decl(name="x" * 41), decl(aliases="打包"), decl(level="yolo"),
               decl(projects="*"), decl(params="job"), decl(params=[{"name": "有空格 的"}]), decl(params=[{"name": "a"}, {"name": "a"}]),
               decl(params=[{"name": "a", "from": "file:/etc/passwd"}]), decl(steps=[]), decl(steps=[{"run": "shell", "with": {}}]),
               decl(steps=[{"run": "confirm", "with": "x"}]), decl(steps=[{"run": "confirm", "with": {"text": "{nope}"}}]),
               decl(steps=[{"run": "confirm", "with": {}}] * (opcatalog.MAX_STEPS + 1))]
        for d in bad:
            self.assertTrue(opcatalog.problem(d), d)

    def test_every_template_in_the_repo_is_valid(self):
        names = [n for n in os.listdir(opcatalog.TEMPLATE_DIR) if n.endswith(".json")]
        self.assertGreaterEqual(len(names), 2)
        for n in names:
            with open(os.path.join(opcatalog.TEMPLATE_DIR, n), encoding="utf-8") as f:
                self.assertEqual(opcatalog.problem(json.load(f)), "", n)


class TestLoadAndMatch(Base):
    def test_templates_load_and_data_overrides_same_name(self):
        names = [d["name"] for d in opcatalog.load_all()]
        self.assertEqual(len(names), len(set(names)))
        first = opcatalog.load_all()[0]
        self.assertEqual(first["origin"], "template")
        self.put(decl(name=first["name"], summary="我改过的"))
        got = opcatalog.get(first["name"])
        self.assertEqual((got["origin"], got["summary"]), ("data", "我改过的"))
        self.assertEqual(len(opcatalog.load_all()), len(names))

    def test_invalid_file_is_skipped_and_noted(self):
        n = len(opcatalog.load_all())
        self.put(decl(name="坏的", level="yolo"))
        self.put({"name": "也坏"}, "x.json")
        with open(os.path.join(self.data, opcatalog.DIR_NAME, "不是json.json"), "w", encoding="utf-8") as f:
            f.write("{不是 json")
        before = len(extend.ERRORS)
        self.assertEqual(len(opcatalog.load_all()), n)
        self.assertGreater(len(extend.ERRORS), before)

    def test_match_by_name_and_alias_longest_wins(self):
        self.put(decl())
        self.put(decl(name="合成操作加强版", aliases=[]))
        self.assertEqual(opcatalog.match("帮我合成一下", P)[0]["name"], "合成操作")
        self.assertEqual(opcatalog.match("来个 合成操作加强版 吧", P)[0]["name"], "合成操作加强版")
        self.assertEqual(opcatalog.match("今天天气不错", P), (None, ""))
        self.assertEqual(opcatalog.match("", P), (None, ""))

    def test_project_scope(self):
        self.put(decl(projects=["别的项目"]))
        self.assertEqual(opcatalog.match("合成一下", P), (None, ""))
        self.assertEqual(opcatalog.match("合成一下", "别的项目")[0]["name"], "合成操作")
        self.assertNotIn("合成操作", [d["name"] for d in opcatalog.describe(P)])


class TestResolve(Base):
    def test_choice_from_project_config(self):
        self.jobs("日常包", "测试包")
        d = decl()
        self.assertEqual(opcatalog.resolve(d, P, {"job": "日常包"}), (True, {"job": "日常包", "note": ""}, []))
        self.assertEqual(opcatalog.resolve(d, P, {})[2], ["job"])                    # 有两个可选，没给：缺
        self.assertEqual(opcatalog.resolve(d, P, {"job": "没登记的"})[2], ["job"])     # 来源里没有的值不采纳
        self.assertEqual(opcatalog.resolve(d, P, None)[0], False)

    def test_single_choice_is_filled_in(self):
        self.jobs("日常包")
        self.assertEqual(opcatalog.resolve(decl(), P, {}), (True, {"job": "日常包", "note": ""}, []))

    def test_nothing_registered_means_missing(self):
        self.assertEqual(opcatalog.resolve(decl(), P, {"job": "随便"})[2], ["job"])
        self.assertEqual(opcatalog.choices(decl()["params"][0], P), [])

    def test_choices_do_not_leak_between_projects(self):
        self.jobs("日常包", project="别的项目")
        self.assertEqual(opcatalog.resolve(decl(), P, {"job": "日常包"})[2], ["job"])

    def test_unknown_config_key_gives_no_choices(self):
        p = {"name": "x", "from": "project:no.such.key"}
        self.assertEqual(opcatalog.choices(p, P), [])

    def test_bad_values_are_dropped(self):
        self.jobs("日常包", "测试包")
        for v in ({"a": 1}, ["日常包"], True, "x" * 600, "  "):
            self.assertEqual(opcatalog.resolve(decl(), P, {"job": v})[2], ["job"], v)

    def test_free_param_default_and_required(self):
        d = decl(params=[{"name": "branch", "default": "main"}, {"name": "must"}, {"name": "opt", "required": False}],
                 steps=[{"run": "confirm", "with": {"text": "{branch} {must} {opt}"}}])
        self.assertEqual(opcatalog.resolve(d, P, {}), (False, {"branch": "main", "opt": ""}, ["must"]))
        self.assertEqual(opcatalog.resolve(d, P, {"branch": "dev", "must": 3})[1], {"branch": "dev", "must": "3", "opt": ""})


class TestRender(Base):
    def test_fills_params_everywhere_but_not_recursively(self):
        steps = opcatalog.render(decl(), {"job": "日常包", "note": "{job} 不会再展开"})
        self.assertEqual(steps, [{"run": "jenkins_build", "label": "触发「日常包」",
                                  "with": {"job": "日常包", "params": {"NOTE": "{job} 不会再展开"}}}])

    def test_describe_hides_step_details(self):
        self.jobs("日常包")
        self.put(decl())
        d = next(x for x in opcatalog.describe(P) if x["name"] == "合成操作")
        self.assertEqual(d["params"][0], {"name": "job", "label": "构建任务", "choices": ["日常包"]})
        self.assertEqual(d["steps"], ["触发「…」"])
        self.assertNotIn("with", json.dumps(d, ensure_ascii=False))


if __name__ == "__main__":
    import unittest
    unittest.main()
