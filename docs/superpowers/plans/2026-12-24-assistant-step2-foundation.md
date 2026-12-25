# 第 2 步　打底：开工计划

**日期**：2026-12-24  
**依据**：需求文档第 3.2、3.5、6 节；总体设计 `2026-12-24-assistant-overall-design.md` 第 2、3、4 节  
**状态**：执行中

**目标**：每件事留下一条能统计的记录；一周结束时能出一份周报，三个大数都有值；手动做的事能被记到，并且不和助手做的重复。

---

## 现状核对（动手前读代码确认的）

| 事实 | 对设计的影响 |
|---|---|
| 任务流水文件每行有完整日期时间、任务号、动作、是否成功、说明 | 可以从文件偏移量续读，不需要在任务引擎里加挂钩 |
| 任务"完成"没有单独的流水动作，只改任务状态 | 结束事件靠扫描任务状态补 |
| 每个任务的 `rounds` 里有每一轮的花费和耗时，`costs` 里有按天的花费 | 花费从任务对象取，不解析流水里的文字 |
| "打回"这个流水动作既用于使用者打回，也用于系统自动续改 | 看同一任务的上一条流水来区分 |
| 面板上手动流转工单、桌面处理、打回检测都写流水，但任务号是 `-` | 按动作名和说明开头的对象标识归到事项 |
| 没有公用的存取函数，没有通用的定时机制 | 本步新建 |

总体设计原定在 `ledger()` 里加挂钩。核对后改成读流水文件，`autorun.py` 一行不改，并且能把历史任务补进统计。

---

## 文件

**新建**

| 文件 | 内容 |
|---|---|
| `assistant/dashboard/store.py` | 数据目录下的路径、原子写 JSON、追加和续读 JSONL |
| `assistant/dashboard/extend.py` | 接口路由、后台循环、启动挂钩、前端脚本的提供 |
| `assistant/dashboard/conf.py` | 分层配置：登记、取值、校验、保存、记流水 |
| `assistant/dashboard/oplog.py` | 操作流水：写事件、读事件、折叠成事项、对账 |
| `assistant/dashboard/oplog_bridge.py` | 把任务流水翻译成事件 |
| `assistant/dashboard/observe.py` | 旁观采集，四个来源 |
| `assistant/dashboard/opstats.py` | 一周的数字、快照、每周汇总的文字 |
| `assistant/dashboard/stats_api.py` | 成效和配置的接口 |
| `assistant/dashboard/x/boot.js`、`x/stats.js`、`x/x.css` | 前端扩展入口、成效页 |
| `assistant/tests/test_store.py`、`test_extend.py`、`test_conf.py`、`test_oplog.py`、`test_oplog_bridge.py`、`test_observe.py`、`test_opstats.py`、`test_stats_api.py` | 测试 |

**修改**

| 文件 | 改动 |
|---|---|
| `assistant/dashboard/server.py` | 四处：`import extend`；`do_GET`、`do_POST` 开头各一句转交；主入口前绑定上下文、主入口里启动 |
| `assistant/dashboard/index.html` | 一行：加载 `/x/boot.js` |

---

## 接口约定

### store.py

```python
data_dir() -> str                      # 每次调用现算，测试里改环境变量即可
path(*parts) -> str                    # 数据目录下的路径
load_json(p, default)                  # 读不到或坏了返回 default
save_json(p, obj)                      # 先写临时文件再替换；目录不存在就建
append_jsonl(p, rec)                   # 追加一行；同一路径加锁
read_jsonl(p, offset=0) -> (list, int) # 从字节偏移续读，返回记录和新偏移；坏行跳过；末尾不完整的行留到下次
```

### extend.py

```python
@route("GET" | "POST", "/api/x/…")     # 处理函数签名 fn(query: dict, body: dict) -> (状态码, 字典)
handles(path) -> bool                  # 以 /api/x/ 或 /x/ 开头
dispatch(handler, method, path, query, body)   # server.py 调它；处理函数抛异常时返回 500 和说明，不影响别的接口
loop(every, name)                      # 装饰器：登记一个后台循环
on_start(fn)                           # 登记启动时调用一次的函数
bind(**fns)                            # server.py 把自己的函数交进来，放在 CTX 上
start()                                # 加载功能模块，调启动函数，起循环线程
load()                                 # 只加载功能模块（登记路由），不起线程；dispatch 首次调用时自动做
CTX                                    # 取不到的属性返回一个"空函数"，测试和只挂接口处理类的实例不会因为没绑定而报错
```

前端脚本：`GET /x/<文件名>` 只提供 `assistant/dashboard/x/` 目录下实际存在的 `.js`、`.css`，文件名里有斜杠或 `..` 的一律 404。

### conf.py

```python
define(key, default, *, scope="personal", kind="str", check=None, label="", help="", choices=None, floor=None)
get(key, project=None, task=None)       # 单次任务 → 项目 → 个人 → 团队 → 内置默认
source(key, project=None, task=None) -> str      # 这个值来自哪一层
put(scope, key, value, project=None, by="panel") -> (ok, msg)   # 校验、保存、记一条 config 事件
reset(scope, key, project=None, by="panel") -> (ok, msg)
describe(project=None) -> list          # 设置页用：每项的名字、说明、类型、默认值、当前值、来自哪一层
```

- `scope` 是这一项最低可以在哪一层设置：`team` 的只能在团队层设；`personal` 的可以在团队层和个人层设；`project` 的三层都可以。
- `kind`：`bool`、`int`、`float`、`str`、`list`、`dict`、`choice`。保存时按类型校验，再过 `check`。
- `floor`：安全底线项。是一个函数 `floor(内置默认, 新值) -> bool`，返回真表示新值不比默认宽。不通过的值存不进去；文件里已有的不合规值在取值时被忽略。
- 文件：团队层 `conf/team.json`（没有时读仓库里的 `assistant/templates/team.default.json`，再没有就是空）；个人层 `conf/personal.json`；项目层 `conf/projects/<项目名>.json`。按修改时间缓存，改完不用重启。
- 项目名做文件名时把不能当文件名的字符换掉，并在文件里存原名。

本步登记的配置项：

| 名字 | 层 | 默认 | 含义 |
|---|---|---|---|
| `observe.enabled` | 个人 | 关 | 旁观采集总开关 |
| `observe.tickets`、`observe.builds`、`observe.commits`、`observe.sessions` | 个人 | 开 | 四个来源各自的开关，总开关开了才有用 |
| `observe.every_min` | 个人 | 30 | 多久采一次 |
| `observe.lookback_days` | 个人 | 7 | 第一次采往回看几天 |
| `observe.build_match_min` | 个人 | 30 | 助手触发构建后多少分钟内出现的同名构建算助手的 |
| `stats.week_card` | 个人 | 关 | 每周汇总是否发钉钉 |
| `stats.week_card_time` | 个人 | `1 10:00` | 周几几点发，周一是 1 |
| `stats.baseline_weeks` | 个人 | 4 | 基线期周数 |
| `stats.target_weeks` | 个人 | 3 | 连续达标几周后请使用者确认 |
| `stats.unclassified_days` | 个人 | 14 | 待分类清单往回看几天 |

### oplog.py

常量（写死，对应需求文档 3.5 和 3.2）：

```python
EVENTS   = ("open", "act", "intervene", "close", "incident", "observe", "config", "feedback")
OUTCOMES = ("done", "clarified", "handed_off", "done_by_others", "invalid", "wrong")
           # 完成、已澄清无需处理、已转交、他人已处理、需求不成立、真正做错
REASONS  = ("did_it_myself", "testing", "too_slow", "misassigned")
           # 自己做了、测试功能、等不及、派错了
BYS      = ("approve", "edit", "rework", "abandon", "takeover", "confirm_start", "decline_start")
SOURCES  = ("voice", "text", "button", "card", "auto", "timer", "observe")
WHO      = ("assistant", "assisted", "manual")   # 助手做的；从助手入口进、使用者在对话里做的；纯手动
KINDS    = ("ticket", "build", "msg", "op", "task", "work")
NAMES    = {...}                                  # 上面每个代号的中文名，界面用
```

函数：

```python
item_key(kind, obj) -> str             # "ticket:ABC-1"
record(ev, item, *, ts=None, **fields) -> dict
        # 校验 ev、outcome、reason、by、src、who；去掉空字段；note 截到 200 字、title 截到 60 字
        # 按 ts 所在的月份写进 oplog/<年>-<月>.jsonl
load(start_ts=None, end_ts=None) -> list           # 读这段时间涉及的月份文件，按 ts 排序
fold(events, build_match_s=1800) -> dict[item -> 事项]
```

事项的字段：

```
item, kind, project, op, title, src, rung, who
opened_ts, closed_ts, status            # status: open / closed / cancelled
outcome, reason
interventions: [{ts, by, src}]
incidents: [{ts, note}]
acts, cost, work_s, est_s
refs: {ticket: [...], build: [...], job: [...], commit: [...], session: [...], task: [...], msg: [...]}
observed: [{ts, source}]                 # 对不上助手事项的旁观记录
events
```

折叠的规则：

- 同一个 `item` 的事件按时间合并。`close` 之后又出现 `open` 或 `act`，事项回到进行中，之前的事故记录保留。
- `outcome`、`reason` 取最近一次开始之后、最后一条非空的值。带 `reason` 的 `close` 让事项的状态成为 `cancelled`，其余 `close` 是 `closed`。
- `who`：有任一事件是 `assistant` 就是 `assistant`；否则有 `assisted` 就是 `assisted`；否则 `manual`。
- `rung` 取最后一条带 `rung` 的事件的值。
- **对账**：一条 `observe` 事件的对象标识（工单号、提交号的前 7 位、会话号、构建号）和某个非手动事项的对象标识相交，就并进那个事项，不再算手动；旁观到的构建，如果同名任务在它之前 `build_match_s` 秒内有一次助手触发，也并进去。一个全是 `observe` 事件的事项，所有事件都被并走以后，这个事项就不存在了。

### oplog_bridge.py

```python
translate(rec, task, st) -> list       # 纯函数：一条任务流水 + 任务对象 + 这个任务的桥接状态 → 若干事件
closing(task, st) -> list              # 纯函数：任务到了结束状态、还没记过结束事件 → 结束事件
run_once() -> int                      # 从上次的偏移续读流水，翻译；再扫一遍任务补结束事件；返回写了几条
```

桥接状态存 `oplog/bridge_state.json`：流水偏移量，每个任务的"开过没有、处理到第几轮、已记花费、介入次数、上一条动作、结束状态、是否被改派"。

翻译表（任务号不是 `-` 的）：

| 流水动作 | 事件 |
|---|---|
| `create` | `open`；来源：自动派的是 `auto`，否则 `button`；阶梯 1；`who=assistant` |
| `round` | `act`，花费和耗时取任务 `rounds` 里对应的那一轮 |
| `authorize`，验收或回群，来自卡片或面板 | `intervene`，`by=approve` |
| `authorize`，开工，来自卡片或面板 | 不记（由下一行的动作记） |
| `start_confirm`、`start_reject` | `intervene`，`by=confirm_start`、`decline_start` |
| `feedback`，上一条不是系统续改类动作 | `intervene`，`by=rework`；任务之前已经完成过的，另记 `incident` |
| `redo` 成功 | 同上 |
| `reject` | `intervene`，`by=abandon` |
| `desktop_start` | `intervene`，`by=takeover` |
| `wt_changed` | `intervene`，`by=edit` |
| `merge`、`push`、`jira`、`reply`、`rebuild` 成功 | `act`，带对象标识 |
| `start_handled` | 记下取消原因是"自己做了" |
| `not_mine` | 记下"被改派" |
| `jira_resolved` | 记下结果是"他人已处理" |
| `res_dismiss` | 记下结果是"已澄清无需处理" |

系统续改类动作：`res_update`、`req_update`、`follow_update`、`desktop_activity`、`wt_changed`、`refresh`、`compile`。

任务号是 `-` 的：

| 流水动作 | 事件 |
|---|---|
| `jira` 成功（面板上手动流转） | 对应工单的 `act` 加 `close`，来源 `button`，阶梯 3，结果完成 |
| `desk_open` | 对应事项的 `open`，`who=assisted`，阶梯 1 |
| `desk_close` | 对应事项的 `close` |
| `reopen_found` | 对应工单的 `incident`（只有助手处理过这张工单才算数，折叠时判断） |
| `settings` | `config` |

结束事件（扫描任务状态）：

| 任务状态 | 事件 |
|---|---|
| `done` | `close`，结果完成；自动派且没有任何介入的，阶梯记 4 |
| `rejected` | `close`，结果取桥接状态里记下的，没有就留空等使用者选 |
| `cancelled` | `close`；被改派的结果是已转交；有记下的结果或取消原因就用；都没有的留空 |
| `error` | 不记结束，任务还可以打回继续 |

结束事件带任务的总花费与已记花费的差额，这样规则学习之类不在轮次里的花费也不漏。

事项标识：来源是工单的用 `ticket:<工单号>`，需求的用 `msg:<根消息号>`，构建的用 `build:<任务名>#<构建号>`，其余用 `task:<任务号>`。

### observe.py

```python
run_once(now=None) -> dict             # 总开关关着直接返回；各来源各自 try，互不影响；返回各来源新记了几条
collect_tickets(search, me_names, since_ts) -> list
collect_builds(builds, is_me, since_ts) -> list
collect_commits(repos, authors, since_ts, ticket_keys, git=None) -> list
collect_sessions(home, repos, since_ts) -> list
```

每个 `collect_*` 是纯函数或只读外部，返回一组"旁观记录"`{item, ts, project, op, refs, args, uid}`；`run_once` 负责去重（`uid` 记在 `oplog/observe_state.json`）和写事件。

- 工单：查"最近状态被本人改过"的工单并展开变更历史，取操作人是本人的状态变化。查询语句里不写状态名。
- 构建：面板已有的构建数据里触发人是本人的。
- 提交：已登记仓库里本人的提交。说明里出现已登记工单键的（`键-数字`）归到那张工单，其余归 `work:<项目>@<日期>`。
- 会话：会话记录文件的元数据（启动目录、起止时间、入口类型），不读正文；入口类型是助手自己起的排除；启动目录不在已登记仓库里的排除。

### opstats.py

```python
week_of(ts=None) -> (start_ts, end_ts, label)       # 周一零点到下周一零点，label 形如 "2026-W52"
compute(start_ts, end_ts, events=None) -> dict
snapshot(label=None, save=True) -> dict              # 算一周并存 stats/weekly/<label>.json
history(n=8) -> list                                 # 最近 n 周的快照（没有的现算）
summary_text(cur, prev) -> str                       # 每周汇总的文字
unclassified(days) -> list                           # 待分类的事项
```

`compute` 的结果：

```
week, start, end, generated_ts
caught:    {assistant, assisted, manual, rate, entry_rate}
attention: {first_pass_rate, passed, judged, interventions, by: {...}}
incidents: {count, list: [{item, ts, note}]}
rungs:     {"1": n, "2": n, "3": n, "4": n}
duration:  {median_s, est_bias}
cost:      {total, per_done}
outcomes:  {done, clarified, handed_off, done_by_others, invalid, wrong, unclassified}
cancelled: {total, reasons: {...}, unclassified}
top_effort: [{op, project, interventions, items}]      # 最多 3 条
top_manual: [{kind, project, items}]                   # 最多 3 条
```

口径：

- 算进本周的事项：结束时间落在本周的。花费和介入次数按事件时间落在本周的算。
- `rate` = 助手完成的 ÷（助手完成的 + 入口内完成的 + 手动的）。"完成的"指结果是完成、已澄清、已转交三类。选了取消原因"自己做了"的算手动。`entry_rate` 的分子多算入口内完成的。
- `first_pass_rate`：分母是结果为完成或真正做错的助手事项，分子是其中没有 `rework`、`edit`、`takeover` 的。
- 分母为 0 的比率是空，不是 0。

### stats_api.py

| 接口 | 作用 |
|---|---|
| `GET /api/x/stats/week?week=<label>` | 返回 `{ok, current, previous, trend, unclassified, names}`；不带 `week` 是本周 |
| `POST /api/x/stats/classify` | 请求体 `{item 或 task, outcome 或 reason}`，补记一条分类 |
| `POST /api/x/stats/rebuild` | 请求体 `{week}`，重算快照 |
| `GET /api/x/conf?project=` | 配置项清单和当前值 |
| `POST /api/x/conf` | 请求体 `{scope, key, value 或 reset, project}` |
| `POST /api/x/observe/run` | 立即采一次（总开关关着时返回说明） |

---

## 步骤

- [x] 1. `store.py`、`extend.py` 和测试；接进 `server.py`、`index.html`
- [x] 2. `conf.py` 和测试
- [x] 3. `oplog.py` 和测试
- [x] 4. `oplog_bridge.py` 和测试
- [x] 5. `observe.py` 和测试
- [x] 6. `opstats.py` 和测试
- [x] 7. `stats_api.py` 和测试
- [x] 8. 前端：`boot.js`、`stats.js`
- [x] 9. 全量测试，失败清单与做之前一致；在真实数据的副本上回放一遍，只看数量

（勾选状态在执行过程中更新；没做完的会改回未勾选并在下面写明。）

---

## 验收

| 验收点 | 怎么验 |
|---|---|
| 每件事有且只有一个事项 | `test_oplog_bridge.py` 用合成的任务和流水跑完整生命周期 |
| 手动做的事能记到，不和助手做的重复 | `test_oplog.py` 的对账用例；`test_observe.py` |
| 一周结束能出周报，三个大数都有值 | `test_opstats.py` 用合成的一周数据 |
| 快照重算结果相同 | `test_opstats.py` |
| 不开任何开关时行为不变 | 全量测试的失败清单与做之前一致；`test_extend.py` 验证不认识的路径照旧走原流程 |
| 配置保存时校验、改动记流水 | `test_conf.py` |

---

## 本步不做

- 每周汇总的钉钉卡片只做到"生成文字、开关默认关"，真实发送留到第 6 步统一发送出口时接。
- 基线期、目标线和达标确认的判断逻辑（第 7 步）。本步只把周数存成配置。
- 现有用量页的"一次通过率"不改，新口径只出现在成效页。
