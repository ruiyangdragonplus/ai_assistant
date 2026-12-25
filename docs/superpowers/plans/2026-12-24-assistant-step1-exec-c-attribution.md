# 第 1 步执行单 c：消息归属先做到「不丢」（Task 7 到 10）

> 这是照着做的清单，较小的模型就能执行。为什么这样做、有哪些取舍，在[主计划](2026-12-24-assistant-step1-stop-loss.md)里；这里只写做法。
> **建议执行者：** 较小的模型。Task 10 里在真实数据副本上回放的那一步，要由使用者给出数据目录的路径，结果由使用者或较强的模型判断。
> **开工条件（由派活的人确认，执行者不用自己核实）：** 执行单 0 已做完（`scripts/test-assistant.js` 存在）。使用者已确认主计划「待拍板」里关于「未归属」默认关闭、单聊消息放在哪的两点。与执行单 a 互不依赖，先做哪张都行。

## 这件事在做什么

现在，判为需要使用者处理的消息，如果所属项目没有登记或者认不出，面板不展示、也不提醒，等于丢了。

本单加一个开关 `keep_unassigned`，默认关闭，关闭时一切与现在相同。打开后：

- 这些消息进「今日待办」里一个新的「未归属」分组，带标签：单聊、未登记（加项目名）、认不出项目。
- 来新消息时照常弹提醒，标题带「【未归属】」前缀。
- 研判提示词多一句话：单聊里对方直接提出的问题或请求，不因为项目不在画像里就判否。
- 晨报和日报各多一行条数。
- 这些消息不会被自动派活（自动派活本来就只认白名单里的项目）。

本单新增 4 个文件（1 个模块、2 个测试、1 个手动运行的回放脚本），在 6 个现有文件里做 16 处改动。四个 Task 连续做完再停；任何一步预期对不上，立即停。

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
- `tools/patch_c.py`：把改动表做成了脚本，`T8` 是后台的改动，`T9` 是页面的改动，用法与说明见各 Task。`tools/check_inline_js.js`：检查页面里内联脚本的语法。`tools/ui_harness.py`：在浏览器里核对页面用的临时实例。
- `tools/verify_tree.py`：只读的核对工具。检查被改的文件除了改动表里的改动之外，与提交的版本逐字相同；新文件与参考逐字相同。通过时最后一行是「核对通过」。

**这个目录存在时**，新文件直接复制、改动用脚本做，比手抄可靠，每个 Task 里都给了命令。**不存在时**，按 Task 里的代码块和改动表手工做，内容相同。

## 做之前：记下现在的测试结果

```bash
git rev-parse --abbrev-ref HEAD
mkdir -p /tmp/step1-c
git -c core.untrackedCache=false status --short > /tmp/step1-c/status-before.txt; cat /tmp/step1-c/status-before.txt
node scripts/test-assistant.js > /tmp/step1-c/before.log 2>&1; tail -3 /tmp/step1-c/before.log
grep -E "^(FAIL|ERROR):" /tmp/step1-c/before.log | sort > /tmp/step1-c/before-fails.txt; wc -l < /tmp/step1-c/before-fails.txt
```

预期：第一行是 `dev`。记下 `Ran N tests` 里的 N 和不过的条数，后面每一步的预期都是相对这两个数说的。

不过的条数不是 0 也正常：Windows 上有一批既有的失败，与本单无关。本单的要求是**做完之后失败清单与现在完全一样，不多不少**。

参考数字（2026-12-24，Windows）：只做过执行单 0 时 N 是 321，执行单 a 也做过时是 378。以你这一步实际记下的为准。

---

## Task 7：消息归属模块 `attribution.py`

### Step 1：新建测试 `assistant/tests/test_attribution.py`

有参考副本时：

```bash
cp docs/private/step1-reference/files/assistant/tests/test_attribution.py assistant/tests/test_attribution.py
```

没有时，新建文件，内容如下：

```python
"""消息归属：判为需要处理、但项目未登记或认不出的消息进「未归属」分组。全部用合成数据。"""
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("CSM_ASSISTANT_DATA", tempfile.mkdtemp())
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "dashboard")))
import attribution  # noqa: E402
import autorun  # noqa: E402

MINE = {"DemoProj"}


def req(mid, **kw):
    r = {"message_id": mid, "kind": "all-group", "chat": "某个群", "sender": "小李", "when": "2026-12-20 10:00:00",
         "project": "", "show": True, "handled": None, "clean_content": "原文 " + mid, "req_root": mid,
         "ai": {"is_req": True, "title": "标题 " + mid}}
    r.update(kw)
    return r


class Base(unittest.TestCase):
    def switch(self, on):
        p = mock.patch.dict(autorun.S["settings"], {"keep_unassigned": on})
        p.start()
        self.addCleanup(p.stop)


class TestOptions(Base):
    def test_reads_engine_settings_on_every_call(self):
        self.switch(False)
        self.assertEqual(attribution.options(), {"keep_unassigned": False})
        with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": True}):
            self.assertEqual(attribution.options(), {"keep_unassigned": True})
        self.assertEqual(attribution.options(), {"keep_unassigned": False})

    def test_missing_key_means_off(self):
        with mock.patch.dict(autorun.S, {"settings": {}}):
            self.assertEqual(attribution.options(), {"keep_unassigned": False})


class TestDecide(Base):
    def test_registered_project_goes_to_the_main_list(self):
        self.assertEqual(attribution.decide(req("a", project="DemoProj"), MINE), {"bucket": "project", "tag": ""})

    def test_registered_project_in_a_direct_chat_also_stays_in_the_main_list(self):
        self.assertEqual(attribution.decide(req("a", project="DemoProj", kind="all-direct"), MINE),
                         {"bucket": "project", "tag": ""})

    def test_direct_chat_with_unregistered_project(self):
        self.assertEqual(attribution.decide(req("a", project="OtherProj", kind="all-direct"), MINE),
                         {"bucket": "unassigned", "tag": "direct"})

    def test_direct_chat_with_unknown_project(self):
        self.assertEqual(attribution.decide(req("a", kind="all-direct"), MINE), {"bucket": "unassigned", "tag": "direct"})

    def test_group_chat_with_unregistered_project(self):
        self.assertEqual(attribution.decide(req("a", project="OtherProj"), MINE),
                         {"bucket": "unassigned", "tag": "unregistered"})

    def test_group_chat_with_unknown_project(self):
        self.assertEqual(attribution.decide(req("a"), MINE), {"bucket": "unassigned", "tag": "unknown"})
        self.assertEqual(attribution.decide(req("a", project="  "), MINE), {"bucket": "unassigned", "tag": "unknown"})

    def test_decide_does_not_depend_on_the_switch(self):
        self.switch(False)
        self.assertEqual(attribution.decide(req("a"), MINE)["bucket"], "unassigned")


class TestPayload(Base):
    def test_switch_off_returns_nothing(self):
        self.switch(False)
        self.assertEqual(attribution.payload([req("a"), req("b", kind="all-direct")], MINE),
                         {"enabled": False, "items": [], "by_project": {}})

    def test_only_unassigned_shown_and_unhandled_items(self):
        self.switch(True)
        reqs = [req("mine", project="DemoProj"),
                req("other", project="OtherProj"),
                req("vetoed", project="OtherProj", show=False),
                req("done", project="OtherProj", handled="12-20 11:00")]
        out = attribution.payload(reqs, MINE)
        self.assertTrue(out["enabled"])
        self.assertEqual([i["message_id"] for i in out["items"]], ["other"])

    def test_item_fields(self):
        self.switch(True)
        it = attribution.payload([req("a", project="OtherProj", chat="甲群", sender="小张")], MINE)["items"][0]
        self.assertEqual(it, {"root": "a", "message_id": "a", "ids": ["a"], "tag": "unregistered", "project": "OtherProj",
                              "chat": "甲群", "sender": "小张", "when": "2026-12-20 10:00:00", "title": "标题 a"})

    def test_title_falls_back_to_the_start_of_the_text(self):
        self.switch(True)
        it = attribution.payload([req("a", ai=None, clean_content="字" * 80)], MINE)["items"][0]
        self.assertEqual(it["title"], "字" * attribution.TITLE_LEN)

    def test_merged_title_wins(self):
        self.switch(True)
        it = attribution.payload([req("a", ai={"title": "旧标题", "merged": {"title": "合并后的标题"}})], MINE)["items"][0]
        self.assertEqual(it["title"], "合并后的标题")

    def test_messages_of_one_request_are_grouped(self):
        self.switch(True)
        reqs = [req("m2", req_root="m1", when="2026-12-20 10:05:00", ai={"is_req": True}),
                req("m1", req_root="m1", when="2026-12-20 10:00:00")]
        items = attribution.payload(reqs, MINE)["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["root"], "m1")
        self.assertEqual(items[0]["ids"], ["m1", "m2"])
        self.assertEqual(items[0]["message_id"], "m1")              # 有提炼标题的那条当代表
        self.assertEqual(items[0]["when"], "2026-12-20 10:05:00")   # 时间取最新一条

    def test_direct_chats_come_first_then_newest_first(self):
        self.switch(True)
        reqs = [req("g-old", project="OtherProj", when="2026-12-20 09:00:00"),
                req("g-new", when="2026-12-20 12:00:00"),
                req("d-old", kind="all-direct", when="2026-12-20 08:00:00"),
                req("d-new", kind="all-direct", when="2026-12-20 11:00:00")]
        self.assertEqual([i["message_id"] for i in attribution.payload(reqs, MINE)["items"]],
                         ["d-new", "d-old", "g-new", "g-old"])

    def test_by_project_counts_unregistered_projects(self):
        self.switch(True)
        reqs = [req("a", project="OtherProj"), req("b", project="OtherProj"), req("c", project="ThirdProj"),
                req("d"), req("e", kind="all-direct", project="OtherProj")]
        self.assertEqual(attribution.payload(reqs, MINE)["by_project"], {"OtherProj": 2, "ThirdProj": 1})

    def test_the_six_kinds_of_filtered_messages_all_show_up(self):
        """验收样本的类型各造一条：打开开关后全部在未归属分组里"""
        self.switch(True)
        reqs = [req("s1", project="OtherProj", chat="别的项目群"),                              # 已知项目未登记的群消息
                req("s2", project="OtherProj", kind="all-direct", chat="小张"),               # 已知项目未登记的单聊
                req("s3", project="ThirdProj", chat="第三个项目群"),                            # 另一个未登记项目的群消息
                req("s4", kind="all-direct", chat="小赵"),                                    # 认不出项目的单聊
                req("s5", sender="构建机器人", chat="播报群"),                                   # 认不出项目的机器人播报
                req("s6", project="LegacyProj", sender="反馈机器人", chat="玩家反馈群")]          # 老项目的玩家反馈
        out = attribution.payload(reqs, MINE)
        self.assertEqual({i["message_id"] for i in out["items"]}, {"s1", "s2", "s3", "s4", "s5", "s6"})
        self.assertEqual({i["message_id"]: i["tag"] for i in out["items"]},
                         {"s1": "unregistered", "s2": "direct", "s3": "unregistered", "s4": "direct",
                          "s5": "unknown", "s6": "unregistered"})

    def test_empty_and_none_input(self):
        self.switch(True)
        self.assertEqual(attribution.payload(None, None)["items"], [])
        self.assertEqual(attribution.payload([], set())["items"], [])


class TestKeepsAndNotify(Base):
    def test_keeps_follows_the_switch(self):
        v = {"is_req": True, "title": "t"}
        self.switch(False)
        self.assertIs(attribution.keeps({}, v), False)
        self.switch(True)
        self.assertIs(attribution.keeps({}, v), True)

    def test_keeps_never_keeps_non_requests(self):
        self.switch(True)
        self.assertIs(attribution.keeps({}, {"is_req": False}), False)
        self.assertIs(attribution.keeps({}, None), False)
        self.assertIs(attribution.keeps({}, {}), False)

    def test_notify_view_prefixes_the_title_on_a_copy(self):
        v = {"is_req": True, "title": "改首页文字", "priority": "高"}
        out = attribution.notify_view(v)
        self.assertEqual(out["title"], "【未归属】改首页文字")
        self.assertEqual(out["priority"], "高")
        self.assertEqual(v["title"], "改首页文字")                      # 原对象不变
        self.assertEqual(attribution.notify_view(out)["title"], "【未归属】改首页文字")   # 不重复加前缀
        self.assertEqual(attribution.notify_view({})["title"], "【未归属】")


class TestJudgeHintAndDigest(Base):
    def test_hint_is_empty_when_off(self):
        self.switch(False)
        self.assertEqual(attribution.judge_hint("小王"), "")

    def test_hint_is_one_bullet_line_when_on(self):
        self.switch(True)
        h = attribution.judge_hint("小王")
        self.assertTrue(h.startswith("- "))
        self.assertTrue(h.endswith("\n"))
        self.assertEqual(h.count("\n"), 1)
        for needle in ("单聊", "小王", "判 true", "project 留空", "仍然判 false"):
            self.assertIn(needle, h)

    def test_digest_lines(self):
        reqs = [req("a", project="OtherProj"), req("b"), req("c", project="DemoProj")]
        self.switch(False)
        self.assertEqual(attribution.digest_lines(reqs, MINE), [])
        self.switch(True)
        lines = attribution.digest_lines(reqs, MINE)
        self.assertEqual(len(lines), 1)
        self.assertIn("未归属：2 条", lines[0])
        self.assertNotIn("\n", lines[0])
        self.assertEqual(attribution.digest_lines([req("c", project="DemoProj")], MINE), [])   # 没有未归属的
        self.assertEqual(attribution.digest_lines(reqs, None), [])                              # 日报没按项目过滤时不算


if __name__ == "__main__":
    unittest.main()
```

### Step 2：跑，确认它现在是失败的

这一步要在 Step 3 之前跑：这时 Step 3 的文件还没有放进去，改动也还没有做。

```bash
node scripts/test-assistant.js -p "test_attribution.py" 2>&1 | grep -E "ModuleNotFoundError|^Ran|^OK|^FAILED"
```

预期三行：`ModuleNotFoundError: No module named 'attribution'`，`Ran 1 test`，`FAILED (errors=1)`。

### Step 3：新建 `assistant/dashboard/attribution.py`

有参考副本时：

```bash
cp docs/private/step1-reference/files/assistant/dashboard/attribution.py assistant/dashboard/attribution.py
```

没有时，新建文件，内容如下：

```python
"""消息归属：判为需要处理、但项目没有登记或认不出的消息，放进「未归属」分组并照常提醒，不再丢掉。

判断一条消息归谁时依次看三层（顺序写死）：
  1. 别人单聊发来的问题或请求：默认归使用者。
  2. 匹配到某个职能型角色：归使用者，不论项目是否登记。（角色建好后在 decide 里接入，现在恒不命中）
  3. 属于某个项目：项目登记了就进主列表，没登记或认不出就进「未归属」。

整个功能由 keep_unassigned 开关控制，默认关闭，关闭时各函数的返回值让调用方的行为与没有本模块时一样。
"""

DIRECT_KIND = "all-direct"      # 消息监听给单聊消息打的类型（见 monitor_dws.py）
NOTIFY_PREFIX = "【未归属】"
TITLE_LEN = 52                  # 没有提炼标题时，截取原文开头这么多字当标题


def options():
    """本模块的开关。每次调用现读引擎设置，改完设置不用重启。以后换配置来源只改这里。"""
    import autorun       # 放在函数里：autorun 很重，且避免模块之间循环引入
    st = autorun.S.get("settings") or {}
    return {"keep_unassigned": bool(st.get("keep_unassigned"))}


def decide(req, mine):
    """一条判为需要处理的消息进哪个分组。
    返回 {"bucket": "project" | "unassigned", "tag": "" | "direct" | "unregistered" | "unknown"}"""
    proj = (req.get("project") or "").strip()
    if proj and proj in mine:                       # 项目已登记：与原来一样进主列表
        return {"bucket": "project", "tag": ""}
    if req.get("kind") == DIRECT_KIND:              # 第一层：单聊
        return {"bucket": "unassigned", "tag": "direct"}
    # 第二层：职能型角色。角色建好后在这里接入
    return {"bucket": "unassigned", "tag": "unregistered" if proj else "unknown"}     # 第三层：项目


def _title(req):
    ai = req.get("ai") or {}
    ai = {**ai, **(ai.get("merged") or {})}
    return ai.get("title") or (req.get("clean_content") or req.get("content") or "")[:TITLE_LEN]


def payload(requirements, mine):
    """给面板和日报：未归属的需求，同一件事的多条消息合成一项。开关关闭时 items 为空。
    requirements 是 server 的需求列表（每项带 show / handled / project / kind / req_root），mine 是已登记项目名的集合。"""
    out = {"enabled": options()["keep_unassigned"], "items": [], "by_project": {}}
    if not out["enabled"]:
        return out
    mine = set(mine or [])
    groups = {}
    for r in requirements or []:
        if not r.get("show") or r.get("handled"):       # 判为不需要处理的、已经处理的都不算
            continue
        d = decide(r, mine)
        if d["bucket"] != "unassigned":
            continue
        groups.setdefault(r.get("req_root") or r.get("message_id"), []).append((r, d["tag"]))
    for root, pairs in groups.items():
        pairs.sort(key=lambda p: p[0].get("when") or "")
        lead, tag = next((p for p in pairs if ((p[0].get("ai") or {}).get("title"))), pairs[0])
        out["items"].append({
            "root": root, "message_id": lead.get("message_id"), "ids": [p[0].get("message_id") for p in pairs],
            "tag": tag, "project": (lead.get("project") or "").strip(),
            "chat": lead.get("chat") or "", "sender": lead.get("sender") or "",
            "when": pairs[-1][0].get("when") or "", "title": _title(lead),
        })
    out["items"].sort(key=lambda it: it["when"], reverse=True)              # 新的在前
    out["items"].sort(key=lambda it: it["tag"] != "direct")                 # 单聊排最前（稳定排序，其余仍按时间）
    for it in out["items"]:
        if it["tag"] == "unregistered":
            out["by_project"][it["project"]] = out["by_project"].get(it["project"], 0) + 1
    return out


def keeps(event, verdict):
    """研判循环用：这条消息的项目不在已登记项目里时，要不要留下来照常提醒。
    event 现在用不上，留给第二层（职能型角色）判断。"""
    return bool(options()["keep_unassigned"] and verdict and verdict.get("is_req"))


def notify_view(verdict):
    """给提醒用的判定副本：标题带「未归属」前缀。不改原对象"""
    v = dict(verdict or {})
    title = v.get("title") or ""
    if not title.startswith(NOTIFY_PREFIX):
        v["title"] = NOTIFY_PREFIX + title
    return v


def judge_hint(me):
    """开关打开时给研判提示词的判定段加的一条（带行首的「- 」和行尾换行）；关闭时返回空串，提示词与原来逐字相同"""
    if not options()["keep_unassigned"]:
        return ""
    return (f"- 单聊里对方直接向{me}提出的问题或请求，按需要处理判 true，不因为项目不在画像里判 false；"
            f"项目不确定就把 project 留空。单聊里的闲聊、通知、无需动作的信息同步仍然判 false。\n")


def digest_lines(requirements, mine):
    """晨报 / 日报里多出来的行：开关打开且有未归属的消息时是一行，否则是空列表。mine 为 None 表示日报没按项目过滤，不算"""
    if mine is None:
        return []
    n = len(payload(requirements, mine)["items"])
    return [f"• 未归属：{n} 条（项目未登记或认不出，在「今日待办」里看）"] if n else []
```

### Step 4：跑，确认通过

```bash
node scripts/test-assistant.js -p "test_attribution.py" 2>&1 | tail -4
```

预期：`Ran 25 tests`，`OK`。

---

## Task 8：接进研判、接口、日报和设置

共 10 处：`autorun.py` 2 处、`refine.py` 3 处、`server.py` 2 处、`extras.py` 3 处。

### Step 1：新建测试 `assistant/tests/test_attribution_api.py`

这个测试照 `test_server_integration.py` 的做法：临时数据目录、只挂请求处理（不启动后台线程）、合成数据，探测外部服务的函数都换成了替身。

有参考副本时：

```bash
cp docs/private/step1-reference/files/assistant/tests/test_attribution_api.py assistant/tests/test_attribution_api.py
```

没有时，新建文件，内容如下：

```python
"""消息归属接到研判循环、总数据接口、日报和设置上之后的行为。
临时数据目录、只挂 Handler（不启动后台线程）、合成数据，不调用模型，不访问外部服务。"""
import contextlib
import http.server
import importlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "dashboard")))


def _http_json(url, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as ex:
        raw = ex.read().decode("utf-8")
        return ex.code, json.loads(raw) if raw else {}


def ago(minutes):
    return (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def event(mid, minutes_ago, **kw):
    e = {"message_id": mid, "kind": "all-group", "chat": "某个群", "sender": "小李", "content": "帮忙处理一下 " + mid,
         "mentioned": False, "conversation_id": "conv-" + mid, "create_time": ago(minutes_ago)}
    e.update(kw)
    return e


# 一条在已登记项目里，三条不在（别的已知项目 / 单聊认不出项目 / 群聊认不出项目），一条判为不需要处理
EVENTS = [event("mine", 5), event("other", 4), event("direct", 3, kind="all-direct", chat="小张", sender="小张"),
          event("unknown", 2), event("vetoed", 1)]
VERDICTS = {
    "mine": {"is_req": True, "confidence": 0.95, "title": "改首页文字", "project": "DemoProj"},
    "other": {"is_req": True, "confidence": 0.95, "title": "别的项目的事", "project": "OtherProj"},
    "direct": {"is_req": True, "confidence": 0.95, "title": "单聊里问的事", "project": ""},
    "unknown": {"is_req": True, "confidence": 0.95, "title": "认不出项目的事", "project": ""},
    "vetoed": {"is_req": False, "confidence": 0.95, "title": "", "project": "OtherProj"},
}
MY_PROJECTS = [{"name": "DemoProj", "jira": "DEMO", "aliases": ["demoproj"], "repos": []}]
TEAM_TEMPLATE = {"projects": [{"name": "OtherProj", "jira": "", "aliases": ["otherproj"]}]}     # 团队里有、但我没登记的项目


class ApiBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._old_data_dir = os.environ.get("CSM_ASSISTANT_DATA")
        os.environ["CSM_ASSISTANT_DATA"] = os.path.join(cls.tmp.name, "data")
        import server as srv_mod
        cls.srv = importlib.reload(srv_mod)
        import autorun
        import refine
        cls.autorun, cls.refine = autorun, refine
        cls.patches = [
            mock.patch.dict(cls.srv.CFG, {"projects": MY_PROJECTS}),
            mock.patch.object(cls.srv, "_load_template_config", return_value=TEAM_TEMPLATE),
            mock.patch.dict(refine.verdicts, VERDICTS, clear=True),
            mock.patch.object(cls.srv.jenkins, "probe_permissions", return_value={"mode": "readonly"}),   # 不探测外部服务
            mock.patch.object(cls.srv.extras, "probe_devices", return_value={}),                          # 不找真机
            mock.patch.object(refine, "learn"),                 # 纠正判定会在后台触发一次学习，测试里不跑
            mock.patch.object(autorun, "save"),                 # 引擎状态不落盘
            mock.patch.object(autorun, "ledger"),
        ]
        for p in cls.patches:
            p.start()
        os.makedirs(os.path.dirname(cls.srv.EVENTS), exist_ok=True)
        with open(cls.srv.EVENTS, "w", encoding="utf-8") as f:
            for e in EVENTS:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), cls.srv.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for p in reversed(cls.patches):
            p.stop()
        if cls._old_data_dir is None:
            os.environ.pop("CSM_ASSISTANT_DATA", None)
        else:
            os.environ["CSM_ASSISTANT_DATA"] = cls._old_data_dir
        cls.tmp.cleanup()

    def setUp(self):
        self.srv.save_json(self.srv.STATE, {"handled": {}})       # 每个测试从干净的处理状态开始
        self.srv.collect_messages()
        self.switch(False)

    def switch(self, on):
        p = mock.patch.dict(self.autorun.S["settings"], {"keep_unassigned": on})
        p.start()
        self.addCleanup(p.stop)

    def get_data(self):
        code, body = _http_json(f"{self.base}/api/data")
        self.assertEqual(code, 200)
        return body

    def unassigned_ids(self):
        return [i["message_id"] for i in self.get_data()["unassigned"]["items"]]


class TestDataEndpoint(ApiBase):
    def test_synthetic_data_is_loaded_as_expected(self):
        """先确认合成数据确实是「一条在我的项目里、三条不在」，后面的断言才有意义"""
        by_id = {r["message_id"]: r for r in self.srv.data["requirements"]}
        self.assertEqual({k for k, r in by_id.items() if r["show"]}, {"mine", "other", "direct", "unknown"})
        self.assertEqual(by_id["mine"]["project"], "DemoProj")
        self.assertEqual(by_id["other"]["project"], "OtherProj")
        self.assertEqual(by_id["direct"]["project"], "")
        self.assertEqual(self.srv.my_projects(), ["DemoProj"])

    def test_switch_off_only_adds_an_empty_key(self):
        d = self.get_data()
        self.assertEqual(d["unassigned"], {"enabled": False, "items": [], "by_project": {}})
        self.assertEqual([r["message_id"] for r in d["requirements"]], ["mine"])

    def test_switch_on_lists_the_filtered_messages_and_leaves_other_keys_alone(self):
        off = self.get_data()
        self.switch(True)
        on = self.get_data()
        un = on["unassigned"]
        self.assertTrue(un["enabled"])
        self.assertEqual([(i["message_id"], i["tag"], i["project"]) for i in un["items"]],
                         [("direct", "direct", ""), ("unknown", "unknown", ""), ("other", "unregistered", "OtherProj")])
        self.assertEqual(un["items"][0]["title"], "单聊里问的事")
        self.assertEqual(un["by_project"], {"OtherProj": 1})
        for key in ("requirements", "mine", "my_projects", "jira", "build_groups", "promises", "waits", "reopens"):
            self.assertEqual(on[key], off[key], f"打开开关不应该改变 {key}")

    def test_settings_endpoint_toggles_it_immediately_and_logs_it(self):
        self.autorun.ledger.reset_mock()
        code, body = _http_json(f"{self.base}/api/auto/settings", "POST", {"patch": {"keep_unassigned": 1}})
        self.assertEqual(code, 200)
        self.assertIs(body["settings"]["keep_unassigned"], True)          # 存成布尔值
        self.assertTrue(self.get_data()["unassigned"]["enabled"])           # 不用重启
        logged = [c.args for c in self.autorun.ledger.call_args_list if c.args[1] == "settings"]
        self.assertEqual(len(logged), 1)
        self.assertIn("keep_unassigned", logged[0][3])                      # 改动进了流水
        _http_json(f"{self.base}/api/auto/settings", "POST", {"patch": {"keep_unassigned": False}})
        self.assertFalse(self.get_data()["unassigned"]["enabled"])


class TestExistingActionsOnUnassigned(ApiBase):
    def test_detail(self):
        code, body = _http_json(f"{self.base}/api/req/detail?id=other")
        self.assertEqual(code, 200)
        self.assertEqual(body["item"]["message_id"], "other")
        self.assertEqual(body["item"]["project"], "OtherProj")

    def test_mark_handled_removes_it_from_the_group(self):
        self.switch(True)
        self.assertIn("other", self.unassigned_ids())
        code, _ = _http_json(f"{self.base}/api/handled", "POST", {"ids": ["other"], "done": True})
        self.assertEqual(code, 200)
        self.assertEqual(self.unassigned_ids(), ["direct", "unknown"])

    def test_not_mine_removes_it_from_the_group(self):
        self.switch(True)
        code, _ = _http_json(f"{self.base}/api/req_override", "POST", {"id": "unknown", "value": False})
        self.assertEqual(code, 200)
        self.assertEqual(self.unassigned_ids(), ["direct", "other"])


class StopLoop(Exception):
    pass


class _Clock:
    """只把 sleep 换掉的 time 模块替身。研判循环每轮末尾 sleep 一次：放行 rounds 次，再 sleep 就抛异常让循环停下"""

    def __init__(self, rounds):
        self.left = rounds

    def sleep(self, _seconds):
        self.left -= 1
        if self.left < 0:
            raise StopLoop()

    def __getattr__(self, name):
        return getattr(time, name)


class TestRefineLoop(unittest.TestCase):
    """研判循环里「不是我的项目」那个分支。循环第一轮只建基线不提醒，所以让它空转一轮，第二轮才来新消息"""

    def setUp(self):
        import autorun
        import refine
        self.autorun, self.refine = autorun, refine

    def run_loop(self, ai_verdict, keep):
        refine = self.refine
        e = event("n1", 0)
        rounds = iter([([], {}), ([e], {"n1": []})])
        answer = (True, json.dumps([{"id": "n1", **ai_verdict}], ensure_ascii=False), None, 0)
        with contextlib.ExitStack() as st:          # 替身太多，超过 with 语句的嵌套上限，所以用 ExitStack
            st.enter_context(mock.patch.dict(self.autorun.S["settings"], {"keep_unassigned": keep}))
            st.enter_context(mock.patch.dict(refine.verdicts, {}, clear=True))
            st.enter_context(mock.patch.dict(refine.status, {}))
            for name, value in (("load", mock.Mock()), ("set_me", mock.Mock()), ("learn", mock.Mock()), ("save", mock.Mock()),
                                ("describe_images", mock.Mock()), ("_whoami", mock.Mock(return_value="小王")),
                                ("candidates", mock.Mock(side_effect=lambda: next(rounds, ([e], {"n1": []})))),
                                ("build_prompt", mock.Mock(return_value="提示词")), ("open_reqs", mock.Mock(return_value=[])),
                                ("consolidate", mock.Mock(return_value=False)),
                                ("PROJECTS", lambda: ["DemoProj"]), ("PROJECT_OF", lambda *a: ""),
                                ("time", _Clock(rounds=1))):
                st.enter_context(mock.patch.object(refine, name, value))
            st.enter_context(mock.patch.object(refine.learning, "rule_for", return_value=None))
            st.enter_context(mock.patch.object(refine.workprofile, "confirmed", return_value=True))
            st.enter_context(mock.patch.object(refine.agent, "call_claude", return_value=answer))
            notify_req = st.enter_context(mock.patch.object(refine, "notify_req"))
            notify_update = st.enter_context(mock.patch.object(refine, "notify_update"))
            with self.assertRaises(StopLoop):
                refine.loop()
            self.assertNotEqual(refine.status.get("state"), "error", refine.status.get("msg"))
            self.assertIn("n1", refine.verdicts)                     # 确实研判过了
        return notify_req, notify_update

    def test_switch_off_unregistered_project_is_not_notified(self):
        notify_req, notify_update = self.run_loop({"is_req": True, "title": "别的项目的事", "project": "OtherProj"}, keep=False)
        notify_req.assert_not_called()
        notify_update.assert_not_called()

    def test_switch_on_it_is_notified_once_with_the_prefix(self):
        notify_req, _ = self.run_loop({"is_req": True, "title": "别的项目的事", "project": "OtherProj"}, keep=True)
        self.assertEqual(notify_req.call_count, 1)
        e, v = notify_req.call_args.args
        self.assertEqual(e["message_id"], "n1")
        self.assertEqual(v["title"], "【未归属】别的项目的事")

    def test_switch_on_unknown_project_is_notified_too(self):
        notify_req, _ = self.run_loop({"is_req": True, "title": "认不出项目的事", "project": ""}, keep=True)
        self.assertEqual(notify_req.call_args.args[1]["title"], "【未归属】认不出项目的事")

    def test_switch_on_non_request_is_still_dropped(self):
        notify_req, notify_update = self.run_loop({"is_req": False, "project": "OtherProj"}, keep=True)
        notify_req.assert_not_called()
        notify_update.assert_not_called()

    def test_my_project_is_notified_without_prefix_either_way(self):
        for keep in (False, True):
            notify_req, _ = self.run_loop({"is_req": True, "title": "改首页文字", "project": "DemoProj"}, keep=keep)
            self.assertEqual(notify_req.call_args.args[1]["title"], "改首页文字")

    def test_stored_verdict_keeps_the_plain_title(self):
        """前缀只加在提醒用的副本上，存下来的研判结果不带前缀（面板自己有分组和标签）"""
        refine = self.refine
        seen = {}
        orig = refine.attribution.notify_view

        def spy(v):
            seen["stored"] = dict(v)
            return orig(v)
        with mock.patch.object(refine.attribution, "notify_view", side_effect=spy):
            self.run_loop({"is_req": True, "title": "别的项目的事", "project": "OtherProj"}, keep=True)
        self.assertEqual(seen["stored"]["title"], "别的项目的事")


class TestJudgePromptHint(unittest.TestCase):
    def build(self, keep):
        import autorun
        import refine
        e = event("p1", 0, kind="all-direct", chat="小张", sender="小张")
        with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": keep}), \
                mock.patch.object(refine, "hint_lines", return_value=""), mock.patch.object(refine, "reskin_hint", return_value=""), \
                mock.patch.object(refine, "_me", ["小王"]):
            return refine.build_prompt([e], {}, [], profile="程序"), refine.attribution.judge_hint("小王")

    def test_switch_off_prompt_has_no_hint(self):
        prompt, hint = self.build(False)
        self.assertEqual(hint, "")
        self.assertNotIn("单聊里对方直接向", prompt)

    def test_switch_on_hint_sits_in_the_judging_section(self):
        prompt, hint = self.build(True)
        self.assertEqual(prompt.count(hint), 1)
        judging = prompt[prompt.index("\n判定：\n"):prompt.index("只输出一个 JSON 数组")]
        self.assertIn(hint + "- 是需求：", judging)

    def test_only_difference_between_on_and_off_is_the_hint(self):
        off, _ = self.build(False)
        on, hint = self.build(True)
        head = lambda prompt: prompt.split("消息列表：")[0]          # 消息列表里的资料块编号每次不同，只比它前面的说明部分
        self.assertEqual(head(on).replace(hint, ""), head(off))
        self.assertNotIn(hint, on.split("消息列表：")[1])


class TestDigest(unittest.TestCase):
    def digest(self, kind, keep):
        import autorun
        import extras
        reqs = [{"message_id": "a", "show": True, "handled": None, "project": "OtherProj", "kind": "all-group", "when": ago(3)},
                {"message_id": "b", "show": True, "handled": None, "project": "", "kind": "all-direct", "when": ago(2)},
                {"message_id": "c", "show": True, "handled": None, "project": "DemoProj", "kind": "all-group", "when": ago(1)}]
        with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": keep}):
            return extras.build_digest(kind, {"requirements": reqs}, {"tasks": []}, [], [], [], {}, {}, allowed_projects=["DemoProj"])

    def test_switch_off_digests_do_not_mention_it(self):
        for kind in ("morning", "evening"):
            self.assertNotIn("未归属", self.digest(kind, False))

    def test_switch_on_digests_get_one_line(self):
        for kind in ("morning", "evening"):
            text = self.digest(kind, True)
            self.assertEqual(text.count("未归属：2 条"), 1, kind)

    def test_only_difference_between_on_and_off_is_that_line(self):
        for kind in ("morning", "evening"):
            on = [l for l in self.digest(kind, True).splitlines()[1:] if "未归属" not in l]
            off = self.digest(kind, False).splitlines()[1:]          # 第一行带时间，不比
            self.assertEqual(on, off, kind)


class TestSettingDefault(unittest.TestCase):
    def test_new_switch_defaults_to_off(self):
        import autorun
        self.assertIs(autorun.DEFAULT_SETTINGS["keep_unassigned"], False)


class TestNoAutoDispatch(unittest.TestCase):
    def test_unassigned_requests_are_never_queued_for_auto_dispatch(self):
        """自动派活只认白名单里的项目。未登记或认不出项目的需求，不管开关开没开，都不会进等待队列"""
        import autorun
        groups = {"other": [{"message_id": "other", "project": "OtherProj", "ai": {"title": "x"}, "chat": "群"}],
                  "unknown": [{"message_id": "unknown", "project": "", "ai": {"title": "y"}, "chat": "群"}]}
        builder = mock.Mock()
        for allow in ({"DemoProj"}, set()):
            with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": True}), \
                    mock.patch.dict(autorun.S["baseline"], {"auto_req": []}), mock.patch.dict(autorun.S["waiting"], {}, clear=True), \
                    mock.patch.object(autorun, "save"), mock.patch.object(autorun, "ledger"):
                autorun.pick(groups, "auto_req", "req", allow, builder, wait=True)
                self.assertEqual(autorun.S["waiting"], {})
        builder.assert_not_called()


if __name__ == "__main__":
    unittest.main()
```

### Step 2：跑，确认它现在是失败的

这一步要在 Step 3 之前跑：这时 Step 3 的文件还没有放进去，改动也还没有做。

```bash
node scripts/test-assistant.js -p "test_attribution_api.py" 2>&1 | tail -4
```

预期：`Ran 21 tests`，`FAILED (failures=3, errors=10)`。

### Step 3：做改动表里的 10 处改动

有参考副本时：

```bash
PYTHONUTF8=1 python docs/private/step1-reference/tools/patch_c.py assistant/dashboard T8
```

预期输出：`已应用 10 处改动，涉及 4 个文件`。

没有参考副本时，按下面「Task 8 的改动表」逐条做。

### Step 4：跑，确认通过

```bash
node scripts/test-assistant.js -p "test_attribution*.py" 2>&1 | tail -4
```

预期：`Ran 46 tests`，`OK`。

### Step 5：全量

```bash
node scripts/test-assistant.js > /tmp/step1-c/after.log 2>&1; tail -3 /tmp/step1-c/after.log
grep -E "^(FAIL|ERROR):" /tmp/step1-c/after.log | sort > /tmp/step1-c/after-fails.txt
diff /tmp/step1-c/before-fails.txt /tmp/step1-c/after-fails.txt && echo "失败清单与做之前一致"
```

预期：`Ran N+46 tests`（N 是做之前记下的数）；最后一行是「失败清单与做之前一致」。

---

## Task 9：面板分组与设置开关

共 6 处：`index.html` 4 处、`csm-shell.js` 2 处。页面里原有的按项目过滤的地方一处都不动。

### Step 1：做改动表里的 6 处改动

有参考副本时：

```bash
PYTHONUTF8=1 python docs/private/step1-reference/tools/patch_c.py assistant/dashboard T9
```

预期输出：`已应用 6 处改动，涉及 2 个文件`。

没有参考副本时，按下面「Task 9 的改动表」逐条做。

### Step 2：检查脚本语法

有参考副本时：

```bash
node docs/private/step1-reference/tools/check_inline_js.js assistant/dashboard/index.html
node --check assistant/dashboard/csm-shell.js && echo "csm-shell.js 语法正常"
```

预期：`内联脚本 1 段，语法错误 0 段`，`csm-shell.js 语法正常`。

没有参考副本时，把下面这段存成一个临时文件（放在仓库外面），再用同样的方式运行：

```js
// 抽出 index.html 里所有没有 src 的 <script> 块，逐段做语法检查。用法：node check_inline_js.js <index.html>
const fs = require("fs"), vm = require("vm");
const html = fs.readFileSync(process.argv[2], "utf8");
const re = /<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gi;
let m, n = 0, bad = 0;
while ((m = re.exec(html))) {
  n++;
  try { new vm.Script(m[1], { filename: `inline-script-${n}.js` }); }
  catch (e) { bad++; console.error(`第 ${n} 段内联脚本语法错误：${e.message}`); }
}
console.log(`内联脚本 ${n} 段，语法错误 ${bad} 段`);
process.exit(bad ? 1 : 0);
```

### Step 3：后台测试不受影响

```bash
node scripts/test-assistant.js -p "test_attribution*.py" 2>&1 | tail -4
```

预期：`Ran 46 tests`，`OK`。

### Step 4：页面核对

参考实现已经在浏览器里核对过下面七项（2026-12-24，临时实例加合成数据）：

1. 开关关闭时页面与改动前一样：没有「未归属」分组，左侧角标的数字不变。
2. 设置的「运行与模型」页多了「消息归属」一栏和一个复选框；勾上、保存后提示已保存。
3. 打开后分组出现在「钉钉新需求 / 我的 Jira」那一行的下面；单聊排在最前；三种标签都有；合并的需求显示「N 条合并」。
4. 标题、群名里的尖括号和引号按文字显示，不会被当成页面代码。
5. 「详情」能打开；点「已处理」后这一项消失，合并的多条一起消失；点「不是我的」后这一项消失。
6. 选中某个项目的页签后分组隐藏，角标不再含未归属的条数。
7. 浏览器控制台没有报错。

有参考副本时，现在就核对一次：

```bash
PYTHONUTF8=1 python docs/private/step1-reference/tools/verify_tree.py . --expect T8,T9
```

最后一行是「核对通过」，说明你改出来的页面文件和核对过的那一份逐字相同，**不需要再开浏览器**，在汇报里写「页面未在浏览器里重新核对，改动与参考逐字一致」。

改动与参考不一致、或者没有参考副本时，页面需要重新核对。这一步交给使用者或较强的模型：用 `docs/private/step1-reference/tools/ui_harness.py <assistant/dashboard 目录> <端口>` 起临时实例（临时数据目录、只挂请求处理、合成数据、除了几个只读写临时目录的接口其余全部拦掉、到时间自己退出），在浏览器里按上面七项逐条看。**不要为了看页面去运行完整的后台。**

---

## Task 10：全量回归与验收

### Step 1：新建回放脚本 `assistant/tests/manual/replay_attribution.py`

这是手动运行的验收工具，不属于自动测试（文件名不以 `test` 开头，不会被自动收集）。

有参考副本时：

```bash
mkdir -p assistant/tests/manual
cp docs/private/step1-reference/files/assistant/tests/manual/replay_attribution.py assistant/tests/manual/replay_attribution.py
```

没有时，新建文件，内容如下：

```python
"""消息归属的验收回放：在真实数据的副本上看「判为需要处理的消息」是不是一条都没丢。手动运行，不属于自动测试。

用法：python assistant/tests/manual/replay_attribution.py <数据目录>

做的事：把数据目录里的事件、研判结果、处理状态、项目配置、识图结果、监听配置、身份信息复制到临时目录
（只复制 COPY 里这几个文件，凭证等其他文件一律不碰），在副本上生成需求列表，然后假设打开了
「保留未归属的消息」开关，统计：
主列表里有几件、未归属分组里有几件、两边都不在的有几条。最后一个数必须是 0。
只输出数量和项目名，不输出消息内容。不改动原数据目录，不调用模型，不访问网络。
"""
import json
import os
import shutil
import sys
import tempfile
from unittest import mock

COPY = ("logs/events.jsonl", "ai_reqs.json", "state.json", "projects.json", "img_desc.json", "config.json", "profile.json")


def main(src):
    work = tempfile.mkdtemp(prefix="replay-attribution-")
    for rel in COPY:
        a, b = os.path.join(src, *rel.split("/")), os.path.join(work, *rel.split("/"))
        if os.path.exists(a):
            os.makedirs(os.path.dirname(b), exist_ok=True)
            shutil.copyfile(a, b)
    os.environ["CSM_ASSISTANT_DATA"] = work
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "dashboard")))
    import attribution
    import autorun
    import refine
    import server

    refine.load()
    try:                                    # 规则粗筛要知道「我是谁」；正式运行时来自钉钉登录状态，这里从身份信息里取，不调用外部命令
        with open(os.path.join(work, "profile.json"), encoding="utf-8") as f:
            prof = json.load(f)
    except Exception:
        prof = {}
    refine.set_me([prof.get("user_name") or "我"] + list(prof.get("aliases") or []))
    server.collect_messages()
    reqs = server.data.get("requirements") or []
    mine = set(server.my_projects())
    verdicts, _ = refine.snapshot()
    with mock.patch.dict(autorun.S["settings"], {"keep_unassigned": True}):
        un = attribution.payload(reqs, mine)

    todo = [r for r in reqs if r.get("show") and not r.get("handled")]          # 判为需要处理、还没处理的
    in_main = {r["message_id"] for r in todo if (r.get("project") or "") in mine}
    in_un = {mid for it in un["items"] for mid in it["ids"]}
    lost = {r["message_id"] for r in todo} - in_main - in_un

    print(f"研判结果 {len(verdicts)} 条，其中判为需要处理 {sum(1 for v in verdicts.values() if v.get('is_req'))} 条")
    print(f"需求列表 {len(reqs)} 条，其中需要处理且未处理 {len(todo)} 条")
    print(f"  主列表（已登记项目）：{len(in_main)} 条消息")
    print(f"  未归属分组：{len(in_un)} 条消息，合成 {len(un['items'])} 件")
    tags = {}
    for it in un["items"]:
        t = tags.setdefault((it["tag"], it["project"]), [0, 0])
        t[0] += 1
        t[1] += len(it["ids"])
    for (tag, proj), (n, m) in sorted(tags.items(), key=lambda kv: -kv[1][1]):
        print(f"    {tag:<13}{proj or '（认不出项目）':<20}{n} 件 / {m} 条（按每件的代表消息归类）")
    print(f"  两边都不在：{len(lost)} 条" + ("" if not lost else "  ← 有消息丢了，不通过"))
    shutil.rmtree(work, ignore_errors=True)
    return 1 if lost else 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isdir(sys.argv[1]):
        sys.exit(__doc__)
    sys.exit(main(os.path.abspath(sys.argv[1])))
```

不带参数跑一下，确认它能启动：

```bash
PYTHONUTF8=1 python assistant/tests/manual/replay_attribution.py | head -3
```

预期：输出用法说明，第一行以「消息归属的验收回放」开头。

### Step 2：全量

```bash
node scripts/test-assistant.js > /tmp/step1-c/after.log 2>&1; tail -3 /tmp/step1-c/after.log
grep -E "^(FAIL|ERROR):" /tmp/step1-c/after.log | sort > /tmp/step1-c/after-fails.txt
diff /tmp/step1-c/before-fails.txt /tmp/step1-c/after-fails.txt && echo "失败清单与做之前一致"
```

预期：`Ran N+46 tests`（N 是做之前记下的数）；最后一行是「失败清单与做之前一致」。

把关测试也在全量里：它会检查本单新增的文件里没有团队项目的名字。

### Step 3：在真实数据的副本上回放

**这一步需要使用者给出数据目录的路径。没有给就跳过，在汇报里写明没做。** 脚本只把七个数据文件复制到临时目录再读，不改原目录，不碰凭证文件，只输出数量和项目名。

```bash
PYTHONUTF8=1 python assistant/tests/manual/replay_attribution.py "<使用者给的数据目录>"
```

预期：最后一行是 `两边都不在：0 条`。把完整输出贴进汇报。各分类的条数与配套文档里的验收样本是否对得上，由使用者或较强的模型判断。

---

## 收尾核对

```bash
git -c core.untrackedCache=false status --short | diff /tmp/step1-c/status-before.txt - | grep '^[<>]'
```

预期：没有 `<` 开头的行；`>` 开头的行（比做之前多出来的）只能是下面这些：

```text
>  M assistant/dashboard/autorun.py
>  M assistant/dashboard/csm-shell.js
>  M assistant/dashboard/extras.py
>  M assistant/dashboard/index.html
>  M assistant/dashboard/refine.py
>  M assistant/dashboard/server.py
> ?? assistant/dashboard/attribution.py
> ?? assistant/tests/manual/
> ?? assistant/tests/test_attribution.py
> ?? assistant/tests/test_attribution_api.py
```

执行单 a 已经做过的话，`autorun.py`、`refine.py`、`server.py` 三行不出现，因为它们做之前就已经是修改状态。这是正常的。

有参考副本时再核对内容：

```bash
PYTHONUTF8=1 python docs/private/step1-reference/tools/verify_tree.py . --expect T8,T9
```

预期：第一行里有 `T8 10/10` 和 `T9 6/6`；「新文件」一栏里 `attribution.py`、两个 `test_attribution…` 文件和 `replay_attribution.py` 是「一致」；最后一行是「核对通过」。这个工具会把已应用的改动在内存里还原，再与提交的版本逐字比较，所以改动表之外多改了任何一处都会被查出来。

## 汇报

做完（或者中途停下）时，汇报里写清：

- 做了哪些 Task，每个 Task 的测试命令和最后三行输出。
- 全量测试：做之前多少个、不过的多少个；做之后多少个、不过的多少个；失败清单是否一致。
- `git status --short` 的输出。
- 与参考副本的核对结果（有参考副本时）。
- 没做或者没验证的事。
- 任何与本单不符的地方。

然后停下，等使用者审阅。不要提交。

---

## Task 8 的改动表

#### `assistant/dashboard/autorun.py`（2 处）

**c-01　autorun.DEFAULT_SETTINGS（新开关，默认关）**

原文：

```python
    "follow_updates": True,     # 派活后同一需求有追加消息时，自动带上新消息让 Claude 续改
}
```

改成：

```python
    "follow_updates": True,     # 派活后同一需求有追加消息时，自动带上新消息让 Claude 续改
    "keep_unassigned": False,   # 判为需要处理、但项目没登记或认不出的消息：进「未归属」分组并照常提醒（关 = 和原来一样不展示）
}
```

**c-02　autorun.update_settings（布尔项名单）**

原文：

```python
            elif k in ("ready_check", "follow_updates", "build_only_mine", "compile_check", "card_approve", "inplace"):
```

改成：

```python
            elif k in ("ready_check", "follow_updates", "build_only_mine", "compile_check", "card_approve", "inplace",
                       "keep_unassigned"):
```

#### `assistant/dashboard/refine.py`（3 处）

**c-03　refine.py 引入**

原文：

```python
import learning
import workprofile
```

改成：

```python
import learning
import workprofile
import attribution
```

**c-04　refine.build_prompt（判定段的占位）**

原文：

```python
- 是需求：要{me}做某事、改某处、出包/提审、修 bug、给东西、确认方案、评估工时，或决策直接落到{me}的工作上。
```

改成：

```python
{attribution.judge_hint(me)}- 是需求：要{me}做某事、改某处、出包/提审、修 bug、给东西、确认方案、评估工时，或决策直接落到{me}的工作上。
```

**c-05　refine.loop（不是我的项目的分支）**

原文：

```python
                    if mine and proj not in mine:      # 不是我的项目（或认不出项目）：和面板一样不展示，也不弹横幅
                        notified.add(e["message_id"])
                        continue
```

改成：

```python
                    if mine and proj not in mine:      # 不是我的项目（或认不出项目）
                        if not attribution.keeps(e, v):    # 默认和面板一样不展示，也不弹横幅
                            notified.add(e["message_id"])
                            continue
                        v = attribution.notify_view(v)     # 打开「未归属」后照常提醒，标题带前缀
```

#### `assistant/dashboard/server.py`（2 处）

**c-06　server.py 引入**

原文：

```python
import repo_policy
import jenkins
```

改成：

```python
import repo_policy
import jenkins
import attribution
```

**c-07　server /api/data（多一个 unassigned 键）**

原文：

```python
                payload["mine"] = ownership(data)
```

改成：

```python
                payload["mine"] = ownership(data)
                payload["unassigned"] = attribution.payload(data.get("requirements"), mp_set)
```

#### `assistant/dashboard/extras.py`（3 处）

**c-08　extras.py 引入**

原文：

```python
import platform_compat
```

改成：

```python
import attribution
import platform_compat
```

**c-09　extras.build_digest（晨报多一行）**

原文：

```python
        lines.append(f"• 待办盘点：新需求 {len(reqs)} / 我的 Jira {len(jira_mine)}")
```

改成：

```python
        lines.append(f"• 待办盘点：新需求 {len(reqs)} / 我的 Jira {len(jira_mine)}")
        lines += attribution.digest_lines((snap or {}).get("requirements"), allowed)
```

**c-10　extras.build_digest（日报多一行）**

原文：

```python
    lines.append(f"• 钉钉需求已处理：{len(handled_reqs)} 条 · 仍待处理：{len(reqs)} 条")
```

改成：

```python
    lines.append(f"• 钉钉需求已处理：{len(handled_reqs)} 条 · 仍待处理：{len(reqs)} 条")
    lines += attribution.digest_lines((snap or {}).get("requirements"), allowed)
```

---

## Task 9 的改动表

#### `assistant/dashboard/index.html`（4 处）

**c-11　index.html「未归属」面板容器**

原文：

```html
            <div class="panel-bd flush" id="jiraList"></div>
          </div>
        </div>
```

改成：

```html
            <div class="panel-bd flush" id="jiraList"></div>
          </div>
        </div>

        <div class="panel" id="unassignedPanel" hidden>
          <div class="panel-hd">
            <h2>未归属 <span class="tag" id="unassignedCount">0</span></h2>
            <span class="sub">判为需要处理，但项目没有登记或认不出 · 不会自动派活</span>
          </div>
          <div class="panel-bd flush" id="unassignedList"></div>
        </div>
```

**c-12　index.html 渲染函数**

原文：

```html
// 顶栏页签数量是动态的：只摆「现在有事」的项目
```

改成：

```html
// 「未归属」：判为需要处理、但项目没登记或认不出的消息。后端按 keep_unassigned 开关给，关着时是空的。只在没选具体项目时显示
function unassignedItems() { return PROJ_FILTER ? [] : ((D.unassigned || {}).items || []); }
const UNASSIGNED_TAG = { direct: "单聊", unregistered: "未登记", unknown: "认不出项目" };
function renderUnassigned() {
  const items = unassignedItems();
  $("#unassignedPanel").hidden = !items.length;
  $("#unassignedCount").textContent = items.length;
  $("#unassignedList").innerHTML = items.slice(0, 30).map(it => {
    const open = `openReqDetail('${esc(it.message_id)}')`;
    return `<div class="row"><div class="row-main open-detail" role="button" tabindex="0" title="看完整消息、前后对话和 AI 的判断"
        onclick="${open}" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();${open}}">
      <div class="row-title"><span class="tag amber">${esc(UNASSIGNED_TAG[it.tag] || it.tag)}</span>${it.project ? `<span class="tag">${esc(it.project)}</span>` : ''}<span>${esc(it.title)}</span></div>
      <div class="row-desc">${esc(it.chat)} · ${esc(it.sender)} · ${esc(shortTime(it.when))}${it.ids.length > 1 ? ` · ${it.ids.length} 条合并` : ''}</div>
    </div><div class="row-acts">
      <button class="btn sm" onclick="${open}">详情</button>
      <button class="btn sm ok" title="标记已处理" onclick='markHandled(${esc(JSON.stringify(it.ids))},true)'>已处理</button>
      <button class="btn sm ghost" title="不是需要我处理的事" onclick="overrideReq('${esc(it.message_id)}',false)">不是我的</button>
    </div></div>`;
  }).join("");
}

// 顶栏页签数量是动态的：只摆「现在有事」的项目
```

**c-13　index.html renderOverview 里调用**

原文：

```html
  rc.textContent = reqs.length;
```

改成：

```html
  rc.textContent = reqs.length;
  renderUnassigned();
```

**c-14　index.html 左侧角标**

原文：

```html
  ov.textContent = dec + reqs + jiraMine;
```

改成：

```html
  ov.textContent = dec + reqs + jiraMine + unassignedItems().length;
```

#### `assistant/dashboard/csm-shell.js`（2 处）

**c-15　csm-shell.js 设置页的开关**

原文：

```js
      <div class="csm-card">
        <strong>定时晨报 / 收工日报（发到钉钉单聊）</strong>
```

改成：

```js
      <div class="csm-card">
        <strong>消息归属</strong>
        <div class="csm-muted" style="margin-top:4px">默认只展示已登记项目里的需求。打开后，判为需要你处理、但项目没有登记或认不出的消息（含别人单聊发来的问题）会进「今日待办」的「未归属」分组并照常提醒。这些消息不会被自动派活。</div>
        <label class="csm-muted" style="display:block;margin-top:10px"><input type="checkbox" id="csm-st-unassigned" ${st.keep_unassigned ? 'checked' : ''}> 保留未归属的消息</label>
      </div>
      <div class="csm-card">
        <strong>定时晨报 / 收工日报（发到钉钉单聊）</strong>
```

**c-16　csm-shell.js 保存时带上开关**

原文：

```js
        patch.worktree_root = (bd.querySelector('#csm-st-wtroot').value || '').trim();
```

改成：

```js
        patch.worktree_root = (bd.querySelector('#csm-st-wtroot').value || '').trim();
        patch.keep_unassigned = bd.querySelector('#csm-st-unassigned').checked;
```
