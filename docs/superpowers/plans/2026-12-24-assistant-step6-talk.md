# 钉钉私人助手　第 6 步「沟通」开工计划

- 日期：2026-12-25
- 依据：[需求文档](../specs/2026-12-24-assistant-requirements.md) 4.6 节；[总体设计](2026-12-24-assistant-overall-design.md) 第 8 节
- 前置：第 2 步的配置、操作流水；第 5 步的执行器（定时任务要用）

## 1. 这一步做什么

四件事：对外发出的消息都带标识并按类型定档位；回执里的时间预估有依据；到点自动跑标准操作；接管和交还有明确的动作。

其中**消息标识**是安全底线，没有开关，做完就生效。其余三件默认关，或者默认行为与现状相同。

## 2. 动手前核对到的现状

| 事实 | 对做法的影响 |
|---|---|
| 对别人发消息的路径只有两处：回复（`reply.py` 的发送函数）和催办（`server.py` 的催办函数）。两处都不带标识 | 标识加在这两处。另有三处是发给使用者本人的（审批卡片、摘要、文档），不算对外，不加 |
| 回复现在只有"需求闭环回复"一种，一律是起草后由使用者确认再发 | 默认档位全部是"起草待确认"，与现状一致。自动发要先有类型判断，类型判断要调模型，留到第二段 |
| 回复的幂等键是按"目标消息加正文"算的 | 标识在算幂等键之前加上，重发时键不变 |
| 操作流水折出来的事项有开始时间、结束时间、项目、操作类型、是谁做的、结果 | 时间预估直接从事项算，不另存样本 |
| 桌面续接靠"会话空闲满两分钟"推断这一段做完，然后转成待确认，或者在工单已不在本人名下时自动结束 | 新开关打开后跳过这个推断，只认交还动作。改一处判断 |
| 面板上没有"交还"按钮，大页面上游还在改 | 交还的入口第一段做成扩展脚本里的一条提示条，不动大页面 |

## 3. 文件

| 文件 | 内容 |
|---|---|
| `assistant/dashboard/replypolicy.py` | 标识、消息类型、档位、判定入口、接口 |
| `assistant/dashboard/estimate.py` | 时间预估、接口 |
| `assistant/dashboard/schedule.py` | 定时表、到点执行 |
| `assistant/dashboard/handback.py` | 交还动作、只认交还的开关、接口 |
| `assistant/dashboard/x/handback.js` | 交还提示条 |
| `assistant/tests/test_replypolicy.py`、`test_estimate.py`、`test_schedule.py`、`test_handback.py` | 模型、复核、卡片都是假的函数 |

对已有文件的改动：`reply.py` 一处、`server.py` 一处（发送前加标识）；`deskwork.py` 一处（推断前看开关）。

## 4. 接口约定

### 4.1 回复策略

```
replypolicy.TYPES = ack 收到回执 / fact_notice 事实通知 / fact_answer 事实问答与进度答复 / closure 需求闭环回复 / judgement 涉及判断、承诺、拒绝
replypolicy.TIERS = off 不处理 / draft 起草待确认 / auto 自动发            （越往后越松）
replypolicy.MAX_TIER = {ack: auto, fact_notice: auto, 其余: draft}          写死
```

| 配置项 | 层 | 默认 | 含义 |
|---|---|---|---|
| `reply.marker` | 个人 | `（本消息由 AI 代发）` | 标识的文案。不能为空 |
| `reply.tier.<类型>` | 项目 | `draft` | 这类消息的档位。可选的值只到该类型的最高档位为止 |

```
replypolicy.mark(text) -> 文字
    末尾另起一行加上标识；已经以标识结尾的不重复加。空文字原样返回。
replypolicy.tier(msg_type, project=None) -> off / draft / auto
    取配置，再和最高档位取更严的那个。不认识的类型按 judgement 算。
replypolicy.classify(draft, context=None, deps=None) -> 类型
    交给 deps["classify"]（模型，只读、不带工具）。没有注入、出错、返回的不是五种之一：都算 judgement。
replypolicy.decide(draft, project=None, context=None, deps=None) -> {"type", "tier", "action": skip / draft / send, "text": 带标识的正文}
```

接口：`GET /api/x/reply/policy?project=` 返回五种类型、各自的档位和最高档位、标识文案。

**把关测试**：扫描 `assistant/dashboard/` 下所有调用钉钉发消息命令的地方，必须都在一张已知的清单里；清单里对外的两处必须调用了 `replypolicy.mark`。以后谁新加一条发送路径而没有过标识，这条测试会红。

### 4.2 时间预估

| 配置项 | 层 | 默认 | 含义 |
|---|---|---|---|
| `estimate.min_samples` | 个人 | 5 | 同一个"项目加操作类型"至少要有这么多次，才给具体时间 |
| `estimate.lookback_days` | 个人 | 90 | 只看最近这么多天的 |

```
estimate.samples(project, op, now=None) -> [秒]       助手做完的事项，从开始到结束的时长
estimate.estimate(project, op, now=None) -> {"kind": "precise", "median_s", "p80_s", "n"}
                                          或 {"kind": "coarse", "bucket": today / tomorrow / this_week, "n"}
estimate.phrase(est) -> 给回执用的一句话
```

样本不够时：这个项目没有就看同一种操作在所有项目上的样本，按 80 分位落到粗档（四小时内算今天内，一天内算明天，其余算本周）；一个样本都没有算本周。粗档不带任何具体数字。

接口：`GET /api/x/estimate?project=&op=`。

### 4.3 定时任务

| 配置项 | 层 | 默认 | 含义 |
|---|---|---|---|
| `schedule.items` | 个人 | 空 | 清单。每项：`{"name", "at": "HH:MM", "days": [1 到 7，空表示每天], "project", "op": 标准操作名, "params": {…}, "enabled": 是/否}` |
| `schedule.grace_min` | 个人 | 120 | 到点后这么多分钟内没跑成（例如电脑关着）就算了，不补跑 |

```
schedule.due(now) -> [到点、今天还没跑过的项]
schedule.run_item(item, now, deps=None) -> {"ok", "msg", "run": 运行编号}
    用第 5 步的操作目录解析参数、建运行记录、往下推。操作要确认的就停在预览，等使用者到指令页确认。
schedule.tick()      后台循环每分钟一次。指令没有开启时什么都不做。
```

每项一天最多跑一次，记在数据目录 `schedule_state.json`。失败（操作不存在、参数不全、某一步失败）记进出错记录并经扩展点里登记的桌面通知提醒一次。永远确认的规则照常生效：定时触发的发布类构建同样停下来等确认。

### 4.4 接管与交还

| 配置项 | 层 | 默认 | 含义 |
|---|---|---|---|
| `handback.explicit` | 个人 | 否 | 打开后，助手不再靠"对话停下来了"推断处理完，只认交还动作 |

```
handback.explicit_only() -> 是/否                  deskwork 推断前看它
handback.hand_back(did, deps=None) -> (ok, msg)
    对一条"桌面处理中"的跟踪做交还：复核一次（deps["recheck"]），发一张卡片（deps["card"]），记下。
    同一条在回到处理中之前再交还一次：不再复核、不再发卡片。
handback.state() -> {"explicit", "items": [正在桌面处理的]}
```

接口：`GET /api/x/handback`、`POST /api/x/handback {id}`。

复核和卡片的默认实现：复核用桌面续接已有的"这件事是不是还开着"的判断；卡片第一段没有接上（返回说明，不发）。

## 5. 步骤

- [x] 1　`replypolicy.py` 和测试；`reply.py`、`server.py` 两处加标识；把关测试
- [x] 2　`estimate.py` 和测试
- [x] 3　`schedule.py` 和测试
- [x] 4　`handback.py`、`deskwork.py` 一处、提示条和测试
- [x] 5　全量测试、把关测试、存补丁

做完后补记（2026-12-25），与上面写的不同的地方：

- 四个模块的测试合在一个文件里：`test_talk.py`（37 个）。
- 交还时复核的结论是"已经做完"的，直接结束这条跟踪，不再让使用者确认第二次；结论是"还开着"或者"看不出"的，留给桌面续接照原来的办法转成待确认。
- 交还提示条只在"只认明确的交还"打开时出现，关着时页面和原来一样。
- 顺手搬了一处写死的名字：研判里判断"工单系统通知"用的会话名和机器人名，改成团队层的两个配置项（`jira.notice_chats`、`jira.notice_senders`），原值放在团队模板里，行为不变。
- 全量测试 816 个，失败清单与基线的 14 条逐条相同。

## 6. 第二段（这次不做）

| 事 | 为什么留着 |
|---|---|
| 发送前用模型判断消息类型，按档位自动发收到回执和事实通知 | 花钱；类型判断的提示词要用真实消息调；自动对外发消息第一次要有人看着 |
| 回执里带上时间预估 | 要先有上一条 |
| 审批卡片上的"到对话里继续"、卡片和面板上的"交还"按钮 | 改卡片模板和大页面 |
| 交还后发卡片 | 发卡片要真实调用 |
| 每周汇总的发送迁到定时表 | 现在的发送本身默认关，没有迁的紧迫性 |

## 7. 验收

- 回复和催办发出的正文末尾都有标识；重复加不会出现两个；把关测试能抓到没过标识的新发送路径。
- 档位设不到最高档位以上；类型判断不出时按最严的算。
- 样本不够时预估不带任何具体数字。
- 定时项一天只跑一次；过了宽限时间不补跑；发布类构建定时触发时仍然等确认。
- 只认交还的开关关着时，桌面续接的行为与现在逐条相同；打开后空闲不再转成待确认；交还两次只复核一次。
- 全量测试的失败清单与基线相同。
