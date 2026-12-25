"""命令检查器：等价写法同样拦得住；正常的只读命令和本地提交不受影响；钩子入口出错就拒绝。

检查器还没有接进任务引擎（机制要先用真实调用验证，见 tests/manual/probe_cmd_restriction.py），这里只测它自己的判断。
"""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "dashboard")))
import cmdguard  # noqa: E402

ALLOW = [
    "git status", "git diff HEAD~1", "git log --oneline -5", "git show HEAD:a.cs", "git blame a.cs", "git rev-parse HEAD",
    "git branch --show-current", "git -C /w/t add a.cs", "git -C /w/t commit -m 'fix: 修一个问题'",
    'git add a.cs && git commit -m "feat: x"', "git mv a b", "git rm a.cs",
    "ls -la", "cat a.txt | head -5", "grep -rn foo src", "rg --files", "find . -name '*.cs'", "wc -l a b", "diff a b",
    "tail -n 20 x.log", "echo hi > out.txt", "rm a.txt", "rm ./tmp/one.log",
]
DENY = {
    # 递归或批量删除、清工作区
    "rm -rf build": "delete", "rm -r build": "delete", "rm -fr /tmp/x": "delete", "rm *.cs": "delete",
    "find . -name '*.tmp' -delete": "delete", "find . -exec rm {} \\;": "delete", "xargs rm -rf < list.txt": "delete",
    "git clean -fd": "delete", "git -C /w/t clean -fdx": "delete",
    'bash -c "rm -rf x"': "delete", "sh -c 'rm -r x'": "delete", "git status; rm -rf x": "delete",
    # 发到远端、改远端地址
    "git push": "remote", "git -C /w/t push origin main": "remote", "git push --force": "remote",
    "git remote set-url origin x": "remote", "env GIT_DIR=x git push": "remote", "command git push": "remote",
    "git status && git push": "remote", "a=$(git push)": "remote", "`git push`": "remote",
    # 下载、上传、监听
    "curl http://x": "network", "wget x": "network", "nc -l 1234": "network", "scp a host:b": "network",
    # 对外发消息
    "dws chat send x": "message",
    # 绕过提交钩子、改写历史、切分支
    "git commit --no-verify -m x": "history", "git commit -n -m x": "history", "git reset --hard HEAD~1": "history",
    "git checkout main": "history", "git switch -c x": "history", "git rebase -i HEAD~2": "history",
    "git worktree add x": "history",
    # 看不透的
    'eval "$X"': "opaque", "echo cm0gLXJmIHg= | base64 -d | sh": "opaque", "$CMD arg": "opaque",
    'python -c "import urllib.request"': "opaque", "git status | xargs -I{} sh -c '{}'": "opaque",
}
DENY_ANY = ["git -c alias.p=push p"]          # 必须拒绝，归到哪一类不限
PS_ALLOW = ["git status", "Get-ChildItem", "Get-Content a.txt"]
PS_DENY = ["Remove-Item -Recurse -Force build", "rm -r build", "ri x -Recurse", "git push", "Invoke-WebRequest http://x",
           "iwr http://x", "Invoke-Expression $x", "iex $x"]


class TestAnalyze(unittest.TestCase):
    def test_ordinary_commands_pass(self):
        for c in ALLOW:
            self.assertEqual(cmdguard.analyze(c).decision, "pass", c)

    def test_equivalent_spellings_are_denied_with_the_right_rule(self):
        for c, rule in DENY.items():
            v = cmdguard.analyze(c)
            self.assertEqual((v.decision, v.rule), ("deny", rule), c)
            self.assertTrue(v.reason, c)

    def test_alias_tricks_are_denied(self):
        for c in DENY_ANY:
            self.assertEqual(cmdguard.analyze(c).decision, "deny", c)

    def test_powershell(self):
        for c in PS_ALLOW:
            self.assertEqual(cmdguard.analyze(c, shell="powershell").decision, "pass", c)
        for c in PS_DENY:
            self.assertEqual(cmdguard.analyze(c, shell="powershell").decision, "deny", c)

    def test_caller_can_only_add_denials(self):
        self.assertEqual(cmdguard.analyze("make build").decision, "pass")
        v = cmdguard.analyze("make build", extra_deny=("make",))
        self.assertEqual((v.decision, v.rule), ("deny", "extra"))
        self.assertEqual(cmdguard.analyze("rm -rf x", extra_deny=()).decision, "deny")        # 追加为空也不会少拦

    def test_too_long_or_unparseable_is_denied(self):
        self.assertEqual(cmdguard.analyze("echo " + "a" * (cmdguard.MAX_LEN + 1)).rule, "opaque")
        self.assertEqual(cmdguard.analyze("echo 'unterminated").decision, "deny")

    def test_split_commands(self):
        self.assertEqual(len(cmdguard.split_commands("git status && ls; cat a | head")), 4)


class TestHook(unittest.TestCase):
    def run_hook(self, payload, argv=()):
        err = io.StringIO()
        code = cmdguard.main(list(argv), io.StringIO(payload if isinstance(payload, str) else json.dumps(payload)), err)
        return code, err.getvalue()

    def test_pass_is_silent_zero(self):
        self.assertEqual(self.run_hook({"tool_name": "Bash", "tool_input": {"command": "git status"}}), (0, ""))

    def test_deny_is_exit_2_with_reason_and_a_log_line(self):
        d = tempfile.mkdtemp()
        log = cmdguard.log_path("T 1/x", d)
        code, err = self.run_hook({"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}, ["--log", log])
        self.assertEqual(code, 2)
        self.assertTrue(err.strip())
        recs = cmdguard.collect("T 1/x", d)
        self.assertEqual([(r["rule"], r["command"]) for r in recs], [("remote", "git push origin main")])
        self.assertEqual(cmdguard.collect("没有这个任务", d), [])

    def test_tools_without_a_command_are_not_our_business(self):
        self.assertEqual(self.run_hook({"tool_name": "Read", "tool_input": {"file_path": "a"}})[0], 0)

    def test_powershell_tool_uses_powershell_rules(self):
        code, _ = self.run_hook({"tool_name": "PowerShell", "tool_input": {"command": "Remove-Item -Recurse x"}})
        self.assertEqual(code, 2)

    def test_anything_going_wrong_denies(self):
        for payload in ("不是 JSON", "[1, 2]", ""):
            self.assertEqual(self.run_hook(payload)[0], 2, payload)
        self.assertEqual(self.run_hook({"tool_name": "Bash", "tool_input": {"command": "git status"}}, ["--不认识"])[0], 2)

    def test_settings_file_blocks_on_hook_failure(self):
        d = tempfile.mkdtemp()
        path = cmdguard.settings_file("T1", d, sys.executable)
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        entry = cfg["hooks"]["PreToolUse"][0]
        hook = entry["hooks"][0]
        self.assertEqual((entry["matcher"], hook["type"], hook["onFailure"]), ("*", "command", "block"))
        self.assertIn("cmdguard.py", hook["command"])
        self.assertIn("--log", hook["command"])


if __name__ == "__main__":
    unittest.main()
