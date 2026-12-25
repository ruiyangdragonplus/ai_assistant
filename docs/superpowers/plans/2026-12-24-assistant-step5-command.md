# 钉钉私人助手　第 5 步「指令」开工计划

- 日期：2026-12-25
- 依据：[需求文档](../specs/2026-12-24-assistant-requirements.md)；[总体设计](2026-12-24-assistant-overall-design.md) 第 7 节
- 前置：第 2 步的存取、扩展点、分层配置、操作流水；第 3 步的项目档案；第 4 步的巡检（首批标准操作里有一项调用它）
- 状态：第一段已做完（2026-12-25）

## 1. 这一步做什么

一句话完成一次标准操作（例如打一个包）；一句话里有两步的，先出计划卡，确认后逐步执行。

和第 4 步一样分两段。**第一段**是机制：操作目录、步骤执行器、运行记录、指令入口，全部写在新文件里，默认关，所有对外的动作都经过注入的函数，用假的函数就能完整测试。**第二段**是接真实的构建、工单、消息和模型，要有人在场时做。

## 2. 动手前核对到的现状

| 事实 | 对做法的影响 |
|---|---|
| 触发构建的函数已经有：给任务地址和参数，发一个请求，返回真。它不返回排队号，也不等结果。现在只有任务引擎里"重新触发"一处在用 | 执行器 `jenkins_build` 第一段用注入的函数。第二段接真实调用时，要补"拿到排队号、找到对应的构建号"这一段 |
| 构建状态的数据面板已经在采，旁观采集也在用 | 执行器 `jenkins_wait` 读面板已有的数据，不另外轮询 |
| 项目档案里没有"这个项目有哪些构建任务、各自是什么性质"的登记 | 新增项目层配置项 `jenkins.jobs`。性质（日常、发布、提审）写在登记里，执行器靠它判断要不要永远确认 |
| 建任务的入口在任务引擎里，要求有本地代码仓；面板的派活入口已经通过扩展点登记了名字 | 即兴指令里"要动手的"经扩展点里登记的派活入口排成手动任务，走现有的开工和审批，不另开一条路 |
| "永远确认"的四项动作现在只写在需求文档里，代码里没有对应的清单 | 清单写死在执行器里（安全底线，不做成配置）；项目只能追加，不能减少 |
| 面板的大页面上游还在改，顶部没有留给扩展的位置 | 指令入口第一段做成左侧导航里的一个视图，不动大页面。放到顶部留到上游稳定以后 |
| 调用模型的入口是公用的，会花钱 | 匹配分两层：先按名字和别名匹配（不花钱），没命中再交给注入的模型函数。第一段不接真实的模型 |

## 3. 文件（第一段）

| 文件 | 内容 |
|---|---|
| `assistant/dashboard/opcatalog.py` | 操作声明的读取、校验、匹配、参数解析 |
| `assistant/dashboard/runner.py` | 执行器登记表、永远确认的判断、运行记录、逐步执行 |
| `assistant/dashboard/command.py` | 指令入口：匹配、填参数、预览、计划卡；接口 |
| `assistant/dashboard/x/command.js`、`x/command.css` | 指令页 |
| `assistant/templates/ops/*.json` | 不含项目信息的样例声明 |
| `assistant/tests/test_opcatalog.py`、`test_runner.py`、`test_command.py` | 全部用假的执行函数和假的模型函数 |

`extend.py` 的功能清单加 `command`（它引入另外两个）；`x/boot.js` 的脚本清单加 `command.js`。别的已有文件不动。

## 4. 接口约定

### 4.1 配置项

| 配置项 | 层 | 默认 | 含义 | 在哪登记 |
|---|---|---|---|---|
| `command.enabled` | 个人 | 否 | 总开关。关着时所有接口返回"没有开启"，不匹配、不执行 | `command.py` |
| `command.model_match` | 个人 | 否 | 名字没命中时要不要交给模型选。关着时没命中就按即兴处理 | `command.py` |
| `jenkins.jobs` | 项目 | 空键值表 | 这个项目的构建任务：`{叫法: {"url": 任务地址, "kind": "daily"/"release"/"submit", "params": {默认参数}}}` | `archive.py` |
| `ops.always_confirm` | 项目 | 空清单 | 这个项目另外追加的永远确认的操作名 | `archive.py` |
| `commands` | 项目 | 空键值表 | 这个项目登记的命令：`{叫法: {"argv": [程序, 参数…], "cwd": 相对仓库的目录, "writes": 是/否}}` | `archive.py` |

`jenkins.jobs` 里 `kind` 不认识或没写的，按最严的 `release` 处理。

### 4.2 操作声明

存在数据目录 `ops/<名字>.json`；仓库里 `assistant/templates/ops/` 放样例，数据目录里没有同名文件时用样例。

```
{
  "name": 名字,
  "aliases": [别的叫法],
  "summary": 一句话说明,
  "params": [ {"name", "label", "from": "project:<配置项>" 或空, "default", "required": 是/否} ],
  "steps":  [ {"run": 执行器名, "with": {参数名: 值或 "{参数}"}, "label": 这一步叫什么} ],
  "level":  "confirm" | "auto" | "always_confirm",
  "projects": ["*"] 或项目名清单
}
```

校验（`opcatalog.problem(decl) -> 原因或空串`）：名字非空且能做文件名；`run` 必须是登记过的执行器；`with` 里引用的 `{参数}` 必须在 `params` 里；`level` 必须是三者之一；步骤数 1 到 20。不合规的声明读取时跳过，并记进出错记录。

```
opcatalog.load_all() -> [声明]
opcatalog.get(name) -> 声明 或 None
opcatalog.match(text, project) -> (声明, 命中的叫法) 或 (None, "")     只按名字和别名，整句里出现就算；命中多个取叫法最长的
opcatalog.resolve(decl, project, given) -> (ok, 参数表, 缺的参数名清单)
    given 是使用者或模型给的参数。"from": "project:<配置项>" 的参数：值必须是该配置项里的一个叫法，
    只有一个可选时自动填上，有多个而没给时算缺。
opcatalog.save(decl) -> (ok, msg) / opcatalog.remove(name)
```

### 4.3 执行器

执行器的种类写死，每种是 `runner.py` 里登记的一个函数。签名统一：

```
fn(step_with, ctx) -> {"ok": 是/否, "msg": 文字, "out": {…}, "wait": 是/否}
```

`ctx` 里有项目名、运行编号、这一步之前各步的输出（`ctx["outs"]`）、以及注入的 `deps`。`"wait": 是` 表示这一步还没完（例如在等构建），执行循环过一会儿再调同一步。

| 执行器 | `with` | 做什么 | 写操作 | 第一段的默认实现 |
|---|---|---|---|---|
| `jenkins_build` | `job`、`params` | 按项目档案里的登记触发一次构建 | 是 | 没有接上 |
| `jenkins_wait` | `job`、`timeout_min` | 等上一步触发的构建结束 | 否 | 没有接上 |
| `command` | `name`、`args` | 运行项目档案 `commands` 里登记的一条命令。只认登记过的叫法，`args` 只能填进登记里留的位置 | 看登记的 `writes` | 没有接上 |
| `ticket` | `key`、`action`（流转、评论、改派）、`to`、`text` | 工单动作 | 是 | 没有接上 |
| `message` | `to`、`text` | 起草一条消息，交给第 6 步的回复策略 | 是 | 没有接上 |
| `agent` | `prompt`、`mode`（只读、排成任务） | 交给模型即兴完成 | 看 `mode` | 没有接上 |
| `patrol` | `project` | 开始一次巡检（调用第 4 步） | 否 | 调 `patrol.start` |
| `confirm` | `text`、`preview_from` | 停下来等使用者确认，可以把前面某一步的输出当预览 | 否 | 内置 |

`deps` 的名字与执行器同名（`jenkins_build`、`jenkins_wait`、`command`、`ticket`、`message`、`agent`），都可以不给。

### 4.4 永远确认

`runner.must_confirm(step, decl, project) -> 原因或空串`。下面任何一条成立，这一步执行前都停下来等确认，不论声明的 `level` 写的是什么：

1. `jenkins_build` 的任务在档案里登记的 `kind` 是 `release` 或 `submit`，或者档案里查不到这个任务。
2. 执行器是 `message`（含不含承诺由第 6 步判断；第 6 步做完之前一律确认）。
3. 执行器是 `ticket` 且动作是改派（需求文档：改派初期一律确认）。
4. 操作名在该项目的 `ops.always_confirm` 里。
5. `command` 登记的 `writes` 为是。

"修改构建任务配置"没有对应的执行器，这一步不提供。

声明的 `level`：`always_confirm` 每一个写操作步骤前都确认；`confirm` 整个操作开始前确认一次（预览里列出全部步骤）；`auto` 不确认，但上面五条仍然生效。

### 4.5 运行记录

存在数据目录 `runs/<编号>.json`。

```
{
  "id", "project", "op": 操作名或 "", "text": 原话, "created_ts", "updated_ts",
  "status": "preview" | "running" | "waiting_confirm" | "waiting" | "failed" | "done" | "cancelled",
  "params": 参数表,
  "steps": [ { "run", "with", "label",
               "status": "pending" | "running" | "waiting" | "ok" | "failed" | "skipped",
               "must_confirm": 原因或 "", "confirmed": 是/否,
               "out": {…}, "msg", "started_ts", "ended_ts" } ],
  "cursor": 现在在第几步
}
```

```
runner.create(project, decl, params, text="") -> 记录（status 是 preview，什么都还没执行）
runner.advance(rid, deps=None) -> 记录
    从 cursor 往下执行，直到：全部做完；某一步失败；某一步要确认而没确认；某一步在等。每做完一步落盘。
runner.confirm(rid, deps=None)      确认当前这一步（或 preview 状态下确认开始），然后 advance
runner.retry(rid, deps=None) / runner.skip(rid, deps=None) / runner.cancel(rid)
    失败后的三条路：重做这一步；跳过这一步接着往下；终止。
runner.get(rid) / runner.list_all()
```

操作流水：开始时一条 `open`（事项按运行编号，操作类型是操作名，阶梯：标准操作记 2，声明为自动的记 4）；每个写操作步骤成功记一条 `act`；全部做完记 `close`；确认、跳过、终止各记一条 `intervene`。即兴的记阶梯 1。

### 4.6 指令入口

```
command.handle(text, project, deps=None) -> {"ok", "kind": "op" | "plan" | "adhoc" | "ask", "run": 运行记录或空, "msg", "missing": [缺的参数]}
```

1. `opcatalog.match` 命中：`resolve` 参数；齐了就 `runner.create` 出预览（`kind` 是 `op`）；不齐返回 `ask` 和缺什么。
2. 没命中、`command.model_match` 开着：把操作目录（名字、说明、参数）和原话交给 `deps["choose"]`，它返回 `{"op": 名字或空, "params": {…}, "steps": […]}`。返回的操作名必须在目录里，参数必须过 `resolve`，否则当作没选中。模型只能选和填，不能造出目录里没有的操作。
3. 模型返回了多步（`steps` 里每项是一个操作名加参数）：逐项 `resolve`，拼成一条多步的运行记录，`kind` 是 `plan`。
4. 都没有：`kind` 是 `adhoc`，只返回"这句话没有对上标准操作"，由页面提示可以排成手动任务。第一段不替使用者排。

接口都在 `/api/x/command/` 下：`POST handle {text, project}`、`GET run?id=`、`GET runs`、`POST confirm|retry|skip|cancel {id}`、`GET ops`、`POST op_save {decl}`、`POST op_remove {name}`。开关关着时一律返回 `{ok:false, msg:"指令没有开启"}`。

### 4.7 页面

左侧导航"指令"。上面一个输入框和项目选择；下面是这次的预览或计划卡：每一步写明是什么、要不要确认、为什么要确认；底部"确认并执行"。执行中每步显示状态，失败时出现重试、跳过、终止。再往下是最近的运行记录和操作目录（只读列表）。

## 5. 步骤

- [x] 1　`archive.py` 加三个配置项；`opcatalog.py` 的读取、校验、匹配、参数解析；样例声明两份（触发构建、巡检）
- [x] 2　`runner.py` 的执行器登记表和默认实现、`must_confirm`
- [x] 3　运行记录和 `advance`、`confirm`、`retry`、`skip`、`cancel`；操作流水
- [x] 4　`command.py` 的 `handle` 和接口、开关
- [x] 5　页面
- [ ] 6　全量测试、把关测试、存补丁

每一步先写测试。测试里所有执行函数和模型函数都是假的，记下被调用的顺序和参数。

做完后补记，与上面写的不同的地方：

- 保存和删除声明的两个接口没有做。声明是能让助手动手的东西，第一段只从文件读（数据目录 `ops/`），页面上是只读列表。
- `command.handle` 多一个参数 `given`：页面追问缺的参数以后带回来。
- `runner.create` 的第二个参数是 `[(声明, 参数表)]`：一项是一个标准操作，多项是一个计划。
- 「确认」这种步骤不能跳过，只能确认或者终止。对别的步骤，跳过就是不做它。
- 预览之后档案改了（例如一个构建任务从日常改成发布），执行到那一步时会按改之后的重新判断要不要确认。
- 测试合在两个文件里：`test_opcatalog.py`、`test_runner.py`（后者包含指令入口）。

## 6. 第二段（这次不做）

| 事 | 要改哪里 | 为什么留着 |
|---|---|---|
| 接真实的构建触发和等待 | `runner.py` 的默认实现 | 要在一个日常构建任务上看着试；排队号到构建号的对应要用真实返回调 |
| 接真实的工单动作、消息 | `runner.py` 的默认实现 | 写共享系统、对外发消息，第一次要有人看着 |
| 接真实的模型选择 | `command.py` 的默认 `choose` | 花钱，提示词要用真实的说法调 |
| `command` 执行器真的运行命令 | `runner.py` | 要先定哪些命令可以登记、在哪个目录下运行，并经过命令检查器 |
| 即兴指令排成手动任务 | `command.py` 调扩展点里的派活入口 | 派活入口现在要求来源是面板已有的消息或工单，要加一种来源 |
| 语音、面板顶部的输入框、钉钉机器人通道 | 大页面 | 等上游稳定 |

## 7. 验收（第一段）

- 用假的构建函数，一句话走完"匹配、填参数、预览、确认、触发、等结果"。
- 一个两步的组合按计划卡跑完；第二步失败时停住，重试、跳过、终止三条路都测到。
- 档案里登记为发布或提审的构建任务、档案里查不到的任务，在声明写成自动时仍然停下来等确认。
- 模型返回目录里没有的操作名、目录里没有的参数值，都不采纳。
- 开关关着时，所有接口都不匹配、不执行。
- 全量测试的失败清单与基线相同。
