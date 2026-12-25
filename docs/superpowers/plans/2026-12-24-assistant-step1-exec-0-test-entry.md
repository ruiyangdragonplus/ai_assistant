# 第 1 步执行单 0：测试入口与把关测试（Task 0）

> 这是照着做的清单，较小的模型就能执行。为什么这样做、有哪些取舍，在[主计划](2026-12-24-assistant-step1-stop-loss.md)里；这里只写做法。
> **建议执行者：** 较小的模型。
> **开工条件（由派活的人确认，执行者不用自己核实）：** 使用者已确认主计划「待拍板」里关于既有测试失败的那一点。不依赖别的执行单。

本单做两件事：给 `assistant/` 下的 Python 测试一个固定的入口（开 UTF-8 模式、数据目录指到临时目录），再加一条把关测试，防止团队项目的名字写进逻辑。

新增 2 个文件，改 `package.json` 两行。不改任何产品代码。

## 规则（动手之前读完）

1. **只在 `dev` 的工作目录里改文件。** 不碰日常运行的助手所在的那份目录。不要运行 `assistant/dashboard/server.py`：它的主入口会拉起自主引擎、消息订阅和工单轮询，可能真的接单、发消息。
2. **不提交、不推送、不合并。** 做完汇报，由使用者决定。
3. **照抄，不改写。** 代码块里的内容逐字使用，包括注释、空行、缩进和中文标点。不要顺手优化，不要调整措辞，不要为了让测试通过去改测试。
4. **一步只做这一步写的事，不要把几步合成一条命令。** 有几步专门确认「现在还是失败的」，把后面的复制或改动提前做了，这个确认就失效了。
5. **改动表里的「原文」必须在文件里恰好出现一次。** 找不到，或者出现多次：停下汇报，不要自己换一种改法。改动按表里的顺序做。
6. **每一步的「预期」对不上就停下。** 把命令和输出贴进汇报，不要继续往下做，也不要想办法绕过去。
7. **不读、不复制任何凭证文件。** 测试只用本单给的合成数据。
8. **本单没提到的文件不改。**

Windows 上工作区的文件是 CRLF 换行。用编辑工具做替换时按原样替换，不要去统一换行符。命令都按 bash 写（Windows 上用 Git Bash）；macOS 上把 `python` 换成 `python3`。

日志放在 `/tmp/step1-…` 下面。你的环境规定了别的临时目录时，把命令里的 `/tmp` 换成那个目录，前后保持一致。

## 参考副本

本单的每个新文件、每处改动，都已经在临时副本上做过一遍并跑通（2026-12-24，Windows）；三份执行单也让一个小模型在克隆出来的副本里照着做过一遍，结果与参考逐字一致。参考实现另存在本机的 `docs/private/step1-reference/`，这个目录不入库，别的机器上没有：

- `files/`：新文件，路径与仓库里的目标路径一致。
- 本单没有改动表，用不到补丁脚本。
- `tools/verify_tree.py`：只读的核对工具。检查被改的文件除了改动表里的改动之外，与提交的版本逐字相同；新文件与参考逐字相同。通过时最后一行是「核对通过」。

**这个目录存在时**，新文件直接复制、改动用脚本做，比手抄可靠，每个 Task 里都给了命令。**不存在时**，按 Task 里的代码块和改动表手工做，内容相同。

## 做之前：记下现在的测试结果

```bash
git rev-parse --abbrev-ref HEAD
mkdir -p /tmp/step1-0
git -c core.untrackedCache=false status --short > /tmp/step1-0/status-before.txt; cat /tmp/step1-0/status-before.txt
CSM_ASSISTANT_DATA="$(mktemp -d)" PYTHONUTF8=1 python -m unittest discover -s assistant/tests > /tmp/step1-0/before.log 2>&1; tail -3 /tmp/step1-0/before.log
grep -E "^(FAIL|ERROR):" /tmp/step1-0/before.log | sort > /tmp/step1-0/before-fails.txt; wc -l < /tmp/step1-0/before-fails.txt
```

预期：第一行是 `dev`。记下 `Ran N tests` 里的 N 和不过的条数，后面每一步的预期都是相对这两个数说的。

不过的条数不是 0 也正常：Windows 上有一批既有的失败，与本单无关。本单的要求是**做完之后失败清单与现在完全一样，不多不少**。

参考数字（2026-12-24，Windows，未改任何代码）：315 个测试，7 个失败、7 个报错，共 14 条不过。

如果日志里大量出现 `codec can't decode`，不过的条数也比参考数字多出几十条，说明 `PYTHONUTF8=1` 没有生效，先解决这个再往下做。

## Step 1：新建 `scripts/test-assistant.js`

有参考副本时：

```bash
cp docs/private/step1-reference/files/scripts/test-assistant.js scripts/test-assistant.js
```

没有时，新建文件，内容如下：

```js
#!/usr/bin/env node
'use strict';
/**
 * 跑 assistant/ 下的 Python 测试：
 *   node scripts/test-assistant.js                      全部
 *   node scripts/test-assistant.js -p "test_xxx*.py"    只跑匹配的文件（参数原样交给 unittest discover）
 *
 * 和产品运行时保持一致的两件事，少了哪件结果都会和线上不一样：
 *   1. Python 开 UTF-8 模式（PYTHONUTF8=1）。桌面端就是这样启动助手后台的；系统默认编码不是 UTF-8 的机器上
 *      不开的话，凡是要读 git 输出的测试都会因为解码失败而报错。
 *   2. 数据目录（CSM_ASSISTANT_DATA）指到新建的临时目录，不碰真实数据。
 *
 * 找 Python 的顺序：环境变量 CSM_TEST_PYTHON 指定的可执行文件 → 与桌面端相同的探测（detectPython）→
 * 经系统 shell 找 python / python3（有的版本管理器只提供脚本形式的入口，不经 shell 启动不了）。
 */
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const MIN = [3, 10];
const PROBE = 'import sys; print(sys.version_info[0], sys.version_info[1])';

function versionOk(out) {
  const [major, minor] = String(out || '').trim().split(/\s+/).map(Number);
  return major > MIN[0] || (major === MIN[0] && minor >= MIN[1]);
}

function findPython() {
  const forced = process.env.CSM_TEST_PYTHON;
  if (forced) return { bin: forced, prefix: [], shell: false, how: 'CSM_TEST_PYTHON' };
  try {
    const py = require('../electron/assistant-host').detectPython();
    if (py.available) return { bin: py.bin, prefix: py.prefixArgs, shell: false, how: '与桌面端相同的探测' };
  } catch (_) { /* 桌面端模块加载不了时走下面的兜底 */ }
  for (const name of ['python', 'python3']) {
    const r = spawnSync(`${name} -c "${PROBE}"`, { shell: true, encoding: 'utf8', windowsHide: true });
    if (r.status === 0 && versionOk(r.stdout)) return { bin: name, prefix: [], shell: true, how: '经系统 shell' };
  }
  return null;
}

// 经 shell 启动时参数要自己加引号；只含普通字符的不加
const quote = a => (/^[\w@%+=:,./\\-]+$/.test(a) ? a : `"${String(a).replace(/"/g, '\\"')}"`);

function main() {
  const py = findPython();
  if (!py) {
    console.error(`[test-assistant] 没有找到 Python ${MIN.join('.')}+。可以用环境变量 CSM_TEST_PYTHON 指定可执行文件的路径。`);
    process.exit(1);
  }
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'assistant-test-'));
  const env = { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8', CSM_ASSISTANT_DATA: dataDir };
  const args = [...py.prefix, '-m', 'unittest', 'discover', '-s', 'assistant/tests', ...process.argv.slice(2)];
  console.log(`[test-assistant] Python：${py.bin}（${py.how}）；数据目录：${dataDir}`);
  const opt = { cwd: ROOT, env, stdio: 'inherit', windowsHide: true };
  const r = py.shell
    ? spawnSync([py.bin, ...args].map(quote).join(' '), { ...opt, shell: true })
    : spawnSync(py.bin, args, opt);
  try { fs.rmSync(dataDir, { recursive: true, force: true }); } catch (_) { /* 临时目录删不掉不影响结果 */ }
  if (r.error) {
    console.error(`[test-assistant] 启动 Python 失败：${r.error.message}`);
    process.exit(1);
  }
  process.exit(r.status === null ? 1 : r.status);
}

main();
```

## Step 2：改 `package.json`

打开 `package.json`，找到 `"scripts"` 里的 `"test"` 那一行。它现在是下面两种写法之一：

```json
    "test": "node --test 'test/**/*.test.js'",
```

```json
    "test": "node --test \"test/**/*.test.js\"",
```

不管是哪一种，改完之后这里应该是下面两行（第一行用转义的双引号，第二行是新加的）：

```json
    "test": "node --test \"test/**/*.test.js\"",
    "test:assistant": "node scripts/test-assistant.js",
```

原因：单引号的匹配式 Windows 的命令行不认，`npm test` 在 Windows 上实际跑 0 个测试。`npm test` 仍然只跑 Node 测试；Python 测试用 `npm run test:assistant`。两个分开是因为其中一边有失败时，串在一起的写法会让另一边根本不跑。

核对：

```bash
node -e "const s=require('./package.json').scripts; console.log(s.test); console.log(s['test:assistant'])"
```

预期输出两行：

```text
node --test "test/**/*.test.js"
node scripts/test-assistant.js
```

## Step 3：确认入口跑出来的结果与直接跑一样

```bash
node scripts/test-assistant.js > /tmp/step1-0/entry.log 2>&1; echo "exit=$?"
head -1 /tmp/step1-0/entry.log; tail -3 /tmp/step1-0/entry.log
grep -E "^(FAIL|ERROR):" /tmp/step1-0/entry.log | sort | diff /tmp/step1-0/before-fails.txt - && echo "失败清单与做之前一致"
```

预期：

- 第一行以 `[test-assistant] Python：` 开头，写着用的是哪个 Python、临时数据目录在哪。
- `Ran N tests`，N 与做之前相同。这时把关测试还没有放进去（那是 Step 4），放进去之后才会多 6 个。
- 有不过的测试时 `exit=1`，全过时 `exit=0`。
- 最后一行是「失败清单与做之前一致」。

如果第一行是「没有找到 Python」：停下汇报。使用者可以用环境变量 `CSM_TEST_PYTHON` 指定 Python 可执行文件的路径。

## Step 4：新建 `assistant/tests/test_no_hardcoded_names.py`

有参考副本时：

```bash
cp docs/private/step1-reference/files/assistant/tests/test_no_hardcoded_names.py assistant/tests/test_no_hardcoded_names.py
```

没有时，新建文件，内容如下：

```python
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

PENDING = ("autorun.py", "discovery.py", "extras.py", "feeds.py", "refine.py", "server.py", "weekly.py",
           "csm-shell.js", "index.html")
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


def hits(path, rx):
    return sorted({m.group(0) for m in rx.finditer(_read(path))})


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
```

跑：

```bash
node scripts/test-assistant.js -p "test_no_hardcoded_names.py" 2>&1 | tail -4
```

预期：`Ran 6 tests`，`OK`。

如果 `test_dashboard_files_outside_pending_are_clean` 失败：说明有一个不在 `PENDING` 名单里的文件含有团队项目的名字。**不要自己把它加进 `PENDING`**，停下汇报，由使用者决定。

## Step 5：确认把关测试真的能抓到问题

往一个临时的新模块里放一个团队项目的别名，测试应该失败；删掉后恢复通过。

```bash
TERM_X=$(PYTHONUTF8=1 python -c "import json;print(json.load(open('assistant/templates/projects.default.json',encoding='utf-8'))['projects'][0]['aliases'][0])")
printf 'X = "%s"\n' "$TERM_X" > assistant/dashboard/zz_probe.py
node scripts/test-assistant.js -p "test_no_hardcoded_names.py" 2>&1 | grep -E "^(FAIL|ERROR):|^Ran|^OK|^FAILED|zz_probe" | head -6
rm assistant/dashboard/zz_probe.py
node scripts/test-assistant.js -p "test_no_hardcoded_names.py" 2>&1 | tail -2
git status --short
```

预期：第一次跑出现 `FAIL: test_dashboard_files_outside_pending_are_clean` 和 `zz_probe.py`，`FAILED (failures=1)`；删掉之后 `OK`；`git status` 里没有 `zz_probe.py`。

## Step 6：全量

```bash
node scripts/test-assistant.js > /tmp/step1-0/after.log 2>&1; tail -3 /tmp/step1-0/after.log
grep -E "^(FAIL|ERROR):" /tmp/step1-0/after.log | sort > /tmp/step1-0/after-fails.txt
diff /tmp/step1-0/before-fails.txt /tmp/step1-0/after-fails.txt && echo "失败清单与做之前一致"
```

预期：`Ran N+6 tests`（N 是做之前记下的数）；最后一行是「失败清单与做之前一致」。

## 收尾核对

```bash
git -c core.untrackedCache=false status --short | diff /tmp/step1-0/status-before.txt - | grep '^[<>]'
```

预期正好是下面三行。`>` 开头的是比做之前多出来的；不应该有 `<` 开头的行：

```text
>  M package.json
> ?? assistant/tests/test_no_hardcoded_names.py
> ?? scripts/test-assistant.js
```

有参考副本时再核对内容：

```bash
PYTHONUTF8=1 python docs/private/step1-reference/tools/verify_tree.py .
```

预期：「新文件」一栏里 `assistant/tests/test_no_hardcoded_names.py` 和 `scripts/test-assistant.js` 是「一致」；最后一行是「核对通过」。

## 汇报

做完（或者中途停下）时，汇报里写清：

- 做了哪些 Task，每个 Task 的测试命令和最后三行输出。
- 全量测试：做之前多少个、不过的多少个；做之后多少个、不过的多少个；失败清单是否一致。
- `git status --short` 的输出。
- 与参考副本的核对结果（有参考副本时）。
- 没做或者没验证的事。
- 任何与本单不符的地方。

然后停下，等使用者审阅。不要提交。
