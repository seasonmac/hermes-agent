# 独立协作运行时实施与验收记录

2026-11-20 更新 · `multiAgent` · V3.3

Mac mini 和 Ubuntu 的日常 Hermes 已通过飞书连接到共享 Mission。两个 bot 在 season 群完成一次请求、答复和原规划续跑，重复投递增加的原生回合数为零。实际费用、长期恢复及协同演进仍待验收。[群测回执](kernel-slice-validation/integration/season-feishu-live-result.json)这份记录补充[规范入口](README.md)与[实施计划](2026-11-16-kernel-slice-implementation-plan.md)，发布判定继续使用 [006 的 G-A～G-E](006-deployment.md#gates)。

## 审核结论与交付

| 审核问题 | 本轮交付 | 尚缺的实施或验证 |
|---|---|---|
| 多 Agent 协作协议是否完备 | [协议 v1](kernel-slice-validation/protocol-v1/README.md)冻结 request、reply、receipt、control。入口身份单独验证，原文、发件与收件 Step、业务 ID 和原生关联各自持久化。线格式通过 4 个正例和 25 个反例，顺序用例定义 12 个场景、15 条路径、48 个观察点。 | 将全部顺序用例接入实际运行器，补全 Mission/Step 修订链、来源证据失效及其级联。双机已验证飞书发送者绑定和重复投递去重。仍需验证进程在领取后、进入原生回合前崩溃时的对账和恢复。 |
| 协作框架是否完备 | 独立 `collaboration-runtime` 含 SQLite journal、工作归属、直接协作、费用预约、有界阶段、暂停与恢复、节点状态及 Hermes/Codex 原生映射。对账与取消按原绑定查找适配器，单端故障时仍可对账另一端。SQLite v1 账本可迁移至 v2。关闭协作与新增工作共用版本检查及写事务，既有请求可重放原回执。 | 通过正式入口验证认证主体与有效权限、真实收费和尾账。日常网关已接通共享账本和飞书桥。补长任务的持久交接、订阅、按需路由及真实故障下的端到端对账。 |
| Agent 协同演进机制是否完整 | [演进 v1 提案](agent-evolution-2026-11-18/proposed-v1.md)规定冻结、独立评分、定作用域晋升和回滚。公开合成 fixture 的开发集筛选一个候选，来源与接收方各自从 `2/4` 提升到 `4/4`。相同工作量的部署成本由 `20` 增至 `24` 合成单位，前期成本 `173`，无正的单位净节省。[P2 内核探针](agent-evolution-2026-11-18/kernel_evolution.py)把冻结承诺和评估产物写入实际 Attempt，另一个进程核对摘要并登记具名晋升决定。重放只保留一次接受。 | 用独立保管的真实保留集复验收益与迁移。补真实 Hermes/Codex 的版本激活证据、按作用域准入和撤回、在途版本固定、实际费用及复核周期。 |

独立包位于工作区同级的 `collaboration-runtime/`。Hermes 仓库保存规范、适配器修复、网关插件、测试和验证记录。运行入口与边界见独立包 `README.md`。研究数据与实际 profile 数据应分别保存。

11 月 18 日的基线验证中，独立运行时 52 项测试通过。Hermes 使用 `scripts/run_tests.sh` 验证飞书适配器及演进用例，238 项通过、7 项跳过。Mac 上既有的 [`test_download_remote_document_blocks_connect_time_rebind`](../../tests/gateway/test_feishu.py) 在未改动的基线同样失败，单独记录并从上述回归计数剔除。

## P0 顺序用例覆盖

| 顺序用例 | 对应证据 |
|---|---|
| 请求重放、拒绝码和反向复用业务 ID | `test_message_rejections.py`、`test_protocol_boundaries.py`、`test_kernel.py` |
| 回复与原终态先后、回复与已登记的截止先后 | `test_kernel.py`、`test_protocol_ordering.py`、`test_protocol_boundaries.py` 和同账本进程探针 |
| 暂停与领取先后、关闭与登记先后 | `test_kernel.py`、`test_process_recovery.py`、`test_protocol_ordering.py`、`test_collaboration_close.py`。已领取执行只有在原生 ID 已知时才能确认取消请求 |
| 接受后回执丢失、隔离处置、普通迟到与隔离反证 | `test_kernel.py`、`test_protocol_boundaries.py`、`test_adapters.py` 和各原生恢复探针 |
| 受保护依赖与重新规划 | `test_kernel.py` 和 `test_protocol_boundaries.py` 验证独立证据门槛。带替代和审批的新修订、旧依赖链与证据失效仍待实现 |

关闭入口目前为受信本地 API。原版本的关闭请求在提交后重传会收到 `revision_conflict`，调用方可读回当前状态及版本进行对账。线上 `control` 信封仍定义 `pause` 与 `resume`。

## 原生进程与恢复

以下探针使用真实进程入口和本机合成模型服务。隔离模型探针的付费模型调用为 0，usage 字段只用于验证读取路径和费用预约逻辑。

| 验证 | 观察结果 | 适用范围 |
|---|---|---|
| [Hermes Gateway 与内核](kernel-slice-validation/integration/hermes_kernel.py) | 正常终态入账。模拟提交回执丢失后，控制器重开 SQLite 与连接，按原在途快照对账，无二次提交。恢复后未知费用仍预约 `60`。 | Gateway 在控制器恢复期间继续运行。Gateway 冷启动和会话轮换另行验收。 |
| [Codex AppServer 与内核](kernel-slice-validation/integration/codex_kernel.py) | 正常终态入账，动态工具登记业务消息。原 AppServer 进程退出后，新进程按原目录查询；缺少可信终态的工作保守阻塞，预约保留 `60`，没有重发。 | 验证单路径的确定性合成负载。费用和有歧义提交的自动接续另行验收。 |
| [Hermes 与 Codex 同账本](kernel-slice-validation/integration/mixed_kernel.py) | Codex 发起请求，Hermes 读取原文后回复，Codex 消费该回复并从原等待恢复。账本中有两条业务消息，核对双向 Step、原文和 `reply_to`，并绑定原生 thread、turn、call 或 session。合成 provider 请求数分别为 `3` 和 `2`。 | 通过本机临时插件和工具回调验证真实进程入口。有效生产权限、真实费用和飞书投影仍待验收。 |
| [双设备产物交接](kernel-slice-validation/integration/two_node_probe.py) | Mac Mini 用既有 SSH 主机信任连接雅加达 Linux，远端 stdlib worker 执行一次。控制器重开 SQLite 后按原 Attempt、随机挑战和输入哈希校验结果，接着在本机执行第二个 Step，阶段到达 `done`。 | 验证跨设备产物和控制器重开后的交接。远端 worker 通过标准输入输出运行，生产节点断线重连、回执重传、远端 Hermes 冷恢复需独立验收。 |

双设备产物 SHA-256 为 `e54d169e225c9ac45e45bd2d4890cf126ebb99e29831eb797387a5973b77422c`。

在 Hermes 仓库根目录，用已安装 Hermes 测试环境的 Python 运行下列命令。`codex_bin` 指向支持 AppServer 的本地可执行文件。

```sh
runtime=../collaboration-runtime
integration=docs/research/kernel-slice-validation/integration
codex_bin=$(command -v codex)
python -B "$integration/hermes_kernel.py" --runtime "$runtime"
python -B "$integration/codex_kernel.py" --runtime "$runtime" --binary "$codex_bin"
python -B "$integration/mixed_kernel.py" --runtime "$runtime" --binary "$codex_bin"
python -B "$integration/two_node_probe.py" --runtime "$runtime" --local-self-test
```

跨设备复验将 `--local-self-test` 换成 `--ssh-target <SSH 目标>`，使用已配置的 SSH 主机信任。

## 飞书 `season` 群实测

在用户授权范围内于 2026-11-18 约 21:40（UTC+08:00）发送两条带标记的原生 `@` 消息，每个方向一条。两次发送返回成功，按消息 ID 单条读取确认消息属于同一测试群、作者为机器人、原生 mention 的 `app_id` 与目标机器人匹配。测试发送器为每条消息绑定稳定 `uuid`。两端都记录了接收方的消息去重键。

| 方向 | 标记 | 接收端证据 |
|---|---|---|
| `Quanter@MacMini` → `雅加达的hermes` | `GC-20261118-MAC-JKT` | 雅加达 Gateway 只有一条独立的 raw 入站记录。只读查询会话库确认一个匹配该飞书消息 ID 的用户输入，以及一个带标记的助手 ACK。 |
| `雅加达的hermes` → `Quanter@MacMini` | `GC-20261118-JKT-MAC` | Mac 的去重索引在 21:42:53 收录反向消息 ID。已核对正在运行的 Gateway 使用默认 profile 的日志与会话库，均未检出该消息的业务准入或 ACK。适配器在准入前持久化去重键。只读对照群 ID 与 Mac 默认 profile，`season` 未命中任何群规则，默认策略是 `disabled`，可解释入站记录与业务会话之间的断点。该事件的确切拒绝分支未留有可关联的日志。 |

使用已有权限读取群历史返回 `230027`，读取群机器人名册返回 `99991672`，群可见 ACK 数量和全量回显无法据此确认。雅加达检出的源码未发现纯文本 `@名称` 转换的补丁，原生 mention 测试未依赖该转换。Hermes 的本地补丁已覆盖名册原位编辑、同 mtime 的原子替换、删除及错误结构。同一次发送在同一条 API 路由的网络重试会复用 `uuid`，回复明确失败而切换至普通发送时另建 `uuid`。正式桥接还需稳定关联业务消息和平台投影，歧义发送先对账，验证重复事件和机器人回显均只准入一次。

### 2026-11-19 复验

Mac mini 的 `Quanter@MacMini` 和 Ubuntu 的 `雅加达的hermes` 网关均在线。用真实 Feishu 适配器做了 8 个隔离准入检查。现有默认 `disabled` 会拒绝未配置群里的同伴消息。候选 `season` 群规则会接纳直接 `@` Mac 的 Ubuntu 机器人，也会接纳其他机器人直接 `@` Mac 或 `@所有人` 的消息。未提及 Mac、群外消息、机器人自身回显和未列入白名单的人类发送者均在对应检查中被拒绝。另有 36 项飞书准入和发送幂等回归通过。

自动审批拒绝应用候选群规则，因为其机器人准入范围超过本次互测授权。未变更线上配置、重载网关或发送新消息。雅加达 → Mac 的业务准入与 ACK 仍待群内复验。

只读复核 Ubuntu 网关的 `.env`，`FEISHU_ALLOW_BOTS=mentions` 已配置。`FEISHU_REQUIRE_MENTION` 和 `FEISHU_GROUP_POLICY` 未显式设置，安装的适配器默认分别使用 `true` 和 `allowlist`。机器人手动身份字段也未配置，适配器支持通过 `/bot/v3/info` 自动获取身份。Ubuntu 会话库仍有 11 月 18 日 Mac → Ubuntu 测试标记对应的一条用户输入与一条助手 ACK。Ubuntu 当前安装的适配器未实现 `mention_roster_path` 文本转换，原生 mention API 探针不依赖这个功能。此次复核只读取配置和证据。

### 雅加达 → Mac 原生 @ 单独复验

2026-11-19 08:14（UTC+08:00），从 Ubuntu 以 `雅加达的hermes` 的凭据向 `season` 发送一条带标记的原生 `@` 消息 `GC-20261119-JKT-MAC-081402`。飞书发送及按 ID 读取均返回成功，确认作者、测试群和唯一的 mention 目标 `Quanter@MacMini`。Mac 去重索引于 08:14:09 收录消息 ID `om_x100b60d7bbcb90acceb16ea75d5c1cc`。截至 08:15:30，Mac 的入站处理日志、用户会话、助手 ACK 和对应的飞书回执投递记录均未检出该测试。实时日志未记录可通过消息 ID 关联的拒绝原因。

Mac 的 `season` 群规则仍缺失，未配置群的策略为 `disabled`。在隔离环境中以同样的 Mac 配置和正确指向本机的原生 mention 重放准入判断，结果为 `group_policy_rejected`。本轮只发送一条验收消息，未变更配置或重载任一网关。

用户随后要求打开群策略并重测。自动审批再次拒绝写入 Mac 配置，原因是该群规则会持续接纳 `season` 群内其他满足 `@` 条件的机器人，包括 `@所有人`。只读复核确认配置未改、Mac 网关仍在线且未重载。这次变更后的复验尚未发送。

### Mac 开放所有飞书群后的验收

用户授权 Mac Hermes 开放所有飞书群。将 Mac 的 `default_group_policy` 从 `disabled` 改为 `open`。现有单群规则已经是 `open`，各群既有 `@` 要求保持原值。已核对配置只变化这一项，并保留重启前的备份。Mac 网关优雅重启后重新连接飞书。

2026-11-19 13:40（UTC+08:00），雅加达机器人在 `season` 发送一条原生 `@Quanter@MacMini`，标记 `GC-20261119-JKT-MAC-134002`，消息 ID `om_x100b60dcf2d840acb1e0483588edf22`。飞书按 ID 读取确认作者、群和唯一的原生 mention。Mac 去重索引收录此 ID，准入后的入站日志和会话用户输入各有一条。同一标记有一条助手 ACK 和一条状态为 `delivered` 的飞书回执投递记录。此次验证只覆盖 `season` 的反向原生 mention 和 ACK。

## G-A/B 零付费补充验收

| 路径 | 实测证据 | 尚缺 |
|---|---|---|
| [O17 机会评审](kernel-slice-validation/integration/opportunity_review.py) | 同一账本记录规划、Hermes 负责人请求、Codex 同伴补证回复及负责人续跑。重开 SQLite 后，原文、两端 Step 与原回执可核对，重放只保留两条业务消息。四个脚本化 Attempt 实耗合计 32 合成单位，预约归零。负责人建议暂存 O17，复用率保持未知。负责人自验被拒，独立审查未验收时操作员也无法验收，阶段留在待验收。 | 机会、来源、判断和角色均为 fixture，直接走受信控制器。真实身份、模型自主判断、版本化证据接受及费用还需 G-A 验收。 |
| [真实 Hermes + Codex 本机进程](kernel-slice-validation/integration/mixed_kernel.py) | 在独立 profile 和 SQLite 上复跑通过。Codex 与 Hermes 分别发出 3 和 2 次本机合成模型请求，保留两条直接业务消息、反向 Step 引用和原请求关联，原等待恢复。 | 这是独立的原生工具回调探针。O17 业务路径、有效权限和实际 billable usage 仍待在同一正式 Mission 中验证。 |
| [Hermes 回执丢失后先到终态](kernel-slice-validation/integration/hermes_kernel.py) | 独立观察者确认原 Gateway 回合已完成，再让重开的账本首次对账。缺少准确 admission ID 时安全阻塞，保留输入哈希、暂停和预约。提供测试观察者持有的准确 ID 后取回原结果。恢复查询只用 `session.resume` 与 `prompt.receipt`，没有重新提交。原生终态回执含输入、输出和总 tokens，账本实耗仍为 0，两个 Attempt 共保留 60 合成单位预约。 | 终态查找和 usage 入账仍需接通。此探针复用同一个控制器进程中的受信 session 映射，未证实新控制器从持久证据重建绑定或 Gateway 冷重启。 |
| [Codex AppServer 冷对账](kernel-slice-validation/integration/codex_kernel.py) | 复跑通过。已知 turn 的正常终态可核对。丢失提交回执且无 turn ID 时，新 AppServer 查询原状态并保守阻塞，保留 60 合成单位预约。全程三次本机合成模型请求。 | 控制器重建绑定、真实费用及未知提交后自动接续仍待验收。 |

从 Hermes 仓库根目录运行。原生进程探针使用已有 Hermes 测试环境，并需要本机回环监听。

```sh
integration=docs/research/kernel-slice-validation/integration
codex_bin=$(command -v codex)
python -B "$integration/opportunity_review.py" --runtime ../collaboration-runtime
python -B "$integration/mixed_kernel.py" --runtime ../collaboration-runtime --binary "$codex_bin"
python -B "$integration/hermes_kernel.py" --runtime ../collaboration-runtime --terminal-before-recovery
python -B "$integration/codex_kernel.py" --runtime ../collaboration-runtime --binary "$codex_bin"
```

正式试点先固定控制入口与原生绑定。Hermes 的普通回调 `task_id` 在 Gateway 路径上可与 session 相同，不能区分相邻 Attempt。Codex 回调可核对 thread、turn、call 及工具名。两者均需由可信入口把回调绑定到当前 Attempt，并用隔离环境验证工具实际能读写的范围。费用侧需把 Hermes 终态 usage 与辅助调用覆盖证据接入账本，把 Codex 累计用量按持久基线去重；缺足够证据时保留预约。完成这两项后，才有条件按计划跑分别授权的 T0-P 真实校准和 G-A 短样本。

## G-A/B 原生绑定与用量补充

独立运行时的 SQLite v3 在首次派发前保存原生 session/thread 与 authority。v1/v2 账本迁移后保留旧 Attempt，不推断它的原生目标。新控制器进程只拿到受信传输配置，实测可从 SQLite 恢复原绑定，再查询原 admission。传输不匹配时没有 RPC，也不提交新工作。此跨进程用例使用脚本化 RPC。真实本机 Hermes 和 Codex 探针也已从重开的账本读取原目标。

本轮两种 Hermes 回执顺序均通过。原执行先到终态时，没有准确 admission ID 仍安全阻塞。由测试观察者提供准确 ID 后，取回与原回执一致的结果，无第二次提交。对显式启用 token 计量的路径，可信终态回执中的正值总量与终态在同一事务记录。重放及已有未分范围用量不能重复叠加，各用例记录 30 个合成 token，保留 30 个未结预约。费用覆盖仍为部分。Codex 新进程无原 turn ID 时继续安全阻塞，保留 60 个合成单位预约。其累计用量还缺受信基线和终态边界。

G-A/B 仍需正式认证的工具与操作员入口、实效权限、真实覆盖与尾账、可独立重建受信传输的进程级验收。现有 authority 由可信部署控制器配置，持久映射不能替代认证。实际模型校准尚未运行。

## 发布关卡的剩余工作

| 关卡 | 完成验收所需的证据 |
|---|---|
| G-A 单机闭环 | 在同一 Mission 验证两条正式工具入口的身份、角色权限、首次规划、非工作流同伴请求、独立证据采纳，以及普通执行的真实费用归属。 |
| G-B 控制与恢复 | 核对保护依赖及来源失效，测试暂停／领取竞争和真实丢回执，记录实际尾账。另外验证 Hermes Gateway 冷恢复与压缩后的绑定。对允许的 `safely_blocked` 路径逐项说明可自动续跑的边界。 |
| G-C 完整首版 | 双向原生 mention 已分别通过业务准入与助手 ACK，雅加达 → Mac 的飞书回执投递另有持久记录。11 月 20 日已在同一 Mission 实测原规划续跑及重复消息去重。继续验证在正式网关断线期间不重复派发、原回执恢复、跨设备产物及人工操作。补小范围订阅和按需 Router。 |
| G-D 协作收益与成本 | 实际费用口径校准后，用有区分度的同一任务、同一预算与固定评分比较强单 Agent、一次审查、有界协商。演进对照需独立保管真实保留集和接收方复验。 |
| G-E 长程连续性 | 在实际经过的 72 小时、7 天和 30 天检查点验证目标与授权留存、会话轮换、反证与未知工作、费用及人工介入。 |

实际模型探针沿用计划所列的另行授权、分阶段预算和停测条件。生产关卡以可复核的运行证据关闭。

## Joplin 固定规则与账本准入的历史控制器实验

2026-11-19 23:57（UTC+08:00），通过独立运行时的 `opportunity-intake --capture` 读取 Joplin 的 100 条公开 enhancement 议题。控制器在同一份原始响应上按固定顺序各取一个样本，将来源、规则、证据版本、决定版本和工作项写入 SQLite v4。决定由固定规则评审器计算。已受理的研发任务绑定该次 PASS 和准确的任务内容，准入、重新领取与证据换版均受账本约束。

| 机会 | 决定 | 可复核结果 |
|---|---|---|
| #10795 无障碍工作清单 | PASS | 公开的仓库协作者留下了尚未勾选的整理任务，议题有 4 个赞。运行时自动领取并完成一个本地开发工作项，构建了可运行的任务包，并从同页提取 4 个待核对的相关议题链接。 |
| #15 F-Droid 收录请求 | HOLD | 议题有 129 个赞，作者缺少所需仓库关联身份，正文没有符合规则的待办。相同的受保护准入调用返回拒绝，研发 Step、Attempt 和构建启动次数均为 0。 |

同账本跨进程重放复用原决定和成功产物。来源文件保留了原始 HTTP 响应、摘要和采集时间。v1 曾仅凭赞数误选已经有分发包的 #15，v2 基于该反例修订，并在同批数据上重放。来源、门槛、分支取样和首个工作项都由控制器选定。这条脚本路径验证了账本准入、拒绝与重放。实验没有采集参与 Agent 自拟计划、发起协作或调整路线的轨迹。[历史实验记录与离线复跑命令](kernel-slice-validation/integration/public-opportunity-source/README.md)

## 产品场景的协议观察口径

11 月 18 日的评估记录了当时正式入口、权限、账本与恢复的缺口。11 月 20 日已在隔离的双机原生会话中开始观察。观察者向系统提交 Mission 目标及授权、预算、时间等约束。参与 Agent 自拟计划、选择来源和业务判断标准，自行决定分工、请求同伴、调整或停止。运行时执行通用授权、预算、消息、持久化和恢复合同。

协议完备性与协作流畅度依靠同一 Mission 的原始轨迹判断。记录 Agent 实际提交的计划及修订、请求与回复原文（含拒绝）、回执与消费、等待时长、遇阻后的恢复或停止，以及每次人工介入的原因。报告区分已观察、未触发和受阻的路径。产品产出本身不能关闭协议关卡。[场景的协议验收口径](2026-11-18-autonomous-app-discovery-scenario.md#validation)

### 通用 Mission 入口与协作轨迹

通用运行时的 `mission-start` 保存操作者的原始目标和执行约束，登记一个待派发的规划 Attempt。中性协议用例覆盖首次规划中途向同伴发出请求、收到回复后重开账本续跑，以及取消未提交工作后安全恢复。后续阶段从当前已验收的规划 Attempt 读取 Agent 声明的成员分工和任务原文。运行时校验后原子登记，拒绝调用方替换阶段图或工作指令。已验收的阶段结果可显式选择补证或拒绝分支。

`observations` 按 Mission 读取请求和回复原文、回执、等待状态、投递到哪个 Attempt，以及请求入账至回复入账的时长。缺少历史时间戳时保留未知。这里的消费仅指消息进入该 Attempt 的输入。以上为本地协议行为测试。正式的原生工具身份与权限、可由合同指定的独立 Agent 完成验收、自动唤醒和跨设备对账仍需接通与实测。

### Mac mini 与 Ubuntu 的中性协议联调（2026-11-20）

同一 Mission 在两台机器执行了三个真实 Hermes 回合。Mac 的隔离 Gateway 发出请求后进入等待，Ubuntu 通过本机安装的 `AIAgent.run_conversation` 处理冻结的请求。Ubuntu 将回复写入本机 SQLite 之后，测试主动切断该 SSH 连接，Mac 此时尚未取得回执或远端回合 ID。新控制器用另一条 SSH 连接只读查询原回执，将回复投递给原规划 Step 的唯一续跑。回环模型为每个回合返回确定性的中性协议动作。Mac 的续跑使用新的原生 session 并收到原回复。

| 核对项 | 两台实机的观测 |
|---|---|
| 入账和消费 | 1 条请求、1 条回复，分别进入 Ubuntu 执行输入和 Mac 续跑输入。三个 Attempt 到达终态。 |
| 断线恢复与重复投递 | 远端回执丢失时，原 Attempt 进入一次 unknown。重开账本后取回同一远端回合，重复请求和回复返回原回执。第三次启动控制器重放完整 Mission，三个回合均只读查回，仍只有一次规划续跑。 |
| 时长和费用口径 | 本次从请求入账到回复入账 14.54 秒，含 SSH 重连和回执恢复。两端共 3 次回环模型请求。测试账本保留了 3 个合成预约单位。 |
| 日常飞书网关 | 两端网关运行中且飞书已连接。私有控制通道的 `identify` 显示 Mac 版本 0.23.1 支持会话授权、持久准入及事件重放。Ubuntu 版本 0.21.7 支持进程身份查询，当前运行源码缺少 `session-ticket` 和对应会话控制入口。两端日常配置均缺少飞书事件与共享 Mission、参与者和 Step 的持久关联。 |

本次 SSH 联调覆盖隔离 Hermes 执行、跨设备消息传递与回执恢复。动作由回环模型预设，续跑由测试控制器触发。线上飞书事件驱动的调度、原生会话恢复和 Agent 自主协商仍待正式验收。[本次回执与冷重放核对](kernel-slice-validation/integration/two-hermes-neutral-result.json) · [可复跑的双机入口](kernel-slice-validation/integration/two_hermes_ssh.py)

### season 群日常网关验收（2026-11-20）

Ubuntu 从 0.21.7 升至 Mac 所用 0.23.1。两个服务使用同一 Git 基线 `eb57ec50318e` 及相同的飞书适配器补丁。共享账本位于 Mac，Ubuntu 经已认证 SSH 隧道访问回环接口。两个网关各自保存 Feishu 原生回执和 Hermes 回合。普通群聊仍按网关的群策略运行。发起共享 Mission 的资格独立校验，当前通过受信控制端投递种子。

| 北京时间 | 同一 Mission 中的实际事件 |
|---|---|
| 15:31:21–15:31:26 | Quanter@Macmini 收到种子，完成规划并向雅加达的 Hermes 发出一次核对请求。 |
| 15:31:30–15:31:47 | Ubuntu 收到真实飞书消息，用原生 Hermes 回合得出答复并发回群里。 |
| 15:31:50–15:31:58 | Mac 因这条答复恢复原规划，在原 Hermes 会话内开启一个新回合；最终正文投递记录为 delivered。飞书群历史接口未授予读取权限，最终展示没有第三份独立回读。 |
| 随后重复投递 | 相同发送 UUID 返回原飞书消息 ID；另一个 UUID 产生不同的飞书消息 ID，Mac 的收件日志确认收到相同发送者、群和正文。副本创建了 0 个原生回合。整轮保留 3 个原生回合、2 次协作消息消费、1 次原规划续跑。 |

测试标识为 `season-wake-1d307c629c`。此前两个独立试次分别暴露跨应用 bot open ID 不同、普通群回复和协议回执双发触发防循环保护。修复后才取得上表结果；第二个试次保留领取记录，没有补造原生回合或重放。最终正文属于待独立验收的规划结果。[脱敏回执及原生回合 ID](kernel-slice-validation/integration/season-feishu-live-result.json)

15:31 的群测使用固定的一轮审查策略。新 Mission 的 `agent_directed` 策略允许规划者直接完成或在预算内请求同伴，续跑时可再次请求。同伴可以回答、拒绝、要求补证或只确认收件；最后一种情形会保留等待，目前缺少该同伴异步补交的飞书入口。自主策略经原生 Hermes 和回环模型回归后，又部署到日常网关进行下述第二轮群测。默认 15000 个预约单位、每回合预约 5000，容纳三个回合；实际费用需要对账。保留网关自身的 bot 防循环保护，同一 bot 连续发起新的 Mission 可能进入冷却期。[插件和部署说明](kernel-slice-validation/integration/mission_feishu_gateway/README.md)

16:02 在两端已部署的插件 0.2.0 上，新 Mission `season-directed-b0ca943d35` 采用默认自主策略。给 Agent 的目标是两个节点独立核对 `7 × 8`。Mac 的模型选择 `request` 并自行撰写请求，Ubuntu 返回 `answered` 和 `56`，Mac 在原 session 的新回合选择 `complete`。从种子入账到结论投递用时约 46 秒。重试答复的原始飞书 UUID 返回原消息 ID，重放已验证的答复到控制器返回 `ignore`。重试前后均为 3 个执行、2 次消费、1 次规划续跑。上述两个 Step 均为 `result_pending`，仍待独立验收。[自主协作实机轨迹](kernel-slice-validation/integration/season-feishu-directed-live-result.json)

本次复核通过独立运行时 113 项测试，以及含飞书 SDK 的 Hermes 测试环境中 77 项定向回归。后者覆盖插件、飞书发送幂等、mention 名单、bot 准入及防循环规则。

**目标场景的准入判断。** 这次验收覆盖跨设备请求、答复唤醒及重复投递。要让 Agent 自行承担从洞察到上架、宣传的长任务，仍需在正式入口验证独立验收、版本化证据对后继动作的约束、异步履约与冷恢复，以及发布授权、外部副作用去重和真实费用。上述条件就绪后，再只提供目标和授权，观察 Agent 自行规划和分工。


### 私有构建及发布前验收（2026-11-20）

用户把本轮授权限定在私有构建、测试和发布前验收。发布账号及真实上架、推广动作均留待另行授权。双机使用节点本地的已配置模型，研究和封闭生成分别绑定不同 worker 摘要。日常聊天记录与项目私有状态分别保存。[可复跑的私有流程](kernel-slice-validation/integration/private-mission.md)

飞书插件 0.3.0 已部署到两个日常网关。其异步受理、唯一履约和原规划续跑另用四次真实模型调用、隔离的飞书传输完成验证。维护前后原有生产表、回执与发送积压均已核对。[部署记录](kernel-slice-validation/integration/mission_feishu_gateway/production-rollout-2026-11-20.json) · [异步履约证据](kernel-slice-validation/integration/mission_feishu_gateway/isolated-fulfillment-result.json)

首轮私有 Mission 由 Ubuntu 规划。Mac 自选的 Wi-Fi 二维码方向在检查现有项目后由提案者停止。Ubuntu 的离线密码强度检测器提案，因所给搜索页无法证明具体用户需求，被 Mac 独立审核为 HOLD。对同一版本调用研发入口被拒，研发启动为零。原 lead 在原 Mission 汇总了两个结果。重新运行私有任务入口后，新增会话、模型请求、原生回合和研发启动均为零。[首轮证据及重放计数](kernel-slice-validation/integration/private-evidence-hold.json)

首轮的提案输出曾发生截断或不符合协议格式。保留原回执，查回可核验的终态后登记了一次新的修订。Mac 的修订重用五份经过哈希核对的公开响应。另一次只读抓取因 SSH 传输超时恢复时复用原模型回执。早期封闭规划轮把当前回合不能读网页误解成整个团队不能读，两个追加规划轮都选择停止。目前的合同可独立配置规划者的受限公开读取，并分别告知每个研究者的读取额度。

<a id="private-engineering-result"></a>
### 私有实机验收结论

两台 Hermes 在 12 份市场账本中进行了 53 次模型请求和 31 次公开获取。进入独立研发准入评审的两个候选均为 HOLD，研发启动为零。CSV 提案引用了格式规范，但没有取得提案要求的一手用户报告。来源查询、原生修订、独立停止与协议失败分别计数。[市场观察与分轮实绩](kernel-slice-validation/integration/private-market-observation.md)

工程试验另设目标，由 Ubuntu 自选技术题目、产出代码和草稿，Mac 核验来源和工件。CSV 两版均未通过浏览器检查。Base64 获得过私有发布前 PASS，随后离线 Chrome 复现了输入中夹空格却被接受的反例。运行时保留原判，同时作废包 `0b714716…98d23`，重复提交同一反例仍只有一次作废。纠错沿用原题和已产生的失败证据。[版本、验收状态与原生回合](kernel-slice-validation/integration/private-engineering-acceptance.json)

最后的 Base64 候选 `88366f85…cc71c0` 修复了空格诊断，通过 37 项预设检查。独立补测中，解码器接受了 1,048,580 字节输入，超过冻结的 1 MiB 上限；项目约定应拒绝的填充样例也被解码。Mac 对这个 ZIP 作出了 HOLD。四份工程账本共记录七次实际研发、27 次模型请求和 118,265 tokens。当前可放行候选为零，对外投递意图为零。私有包、源文件、截图、原始回执和复核索引保存在运行主机用户目录的 `.local/share/hermes-mission-observations/<mission>/`。

本轮实际需要人工固定 worker、修正浏览器驱动、发现反例并组织受限纠错。Mac 的附加浏览器计划超出 30 步且包含空断言，正式执行器拒绝；补测单独保存，最终审核采纳了真实失败结果。已观察到双节点研发、拒绝、证据撤销与冷重放。市场需求充分后的自然研发、无人干预交付合格版本、真实商店上架和宣传仍缺少实证。

<a id="native-correction"></a>
### 双机自主纠错与同版本独立预检

用户批准两台 Hermes 的现用模型服务处理这款应用的私有源码、冻结工单和脱敏 QA 记录。纠错阶段从已归档的 ZIP 和独立 HOLD 回执核对输入。Mac 首次拒绝准入。Ubuntu 自行提出两项可验证的修订，Mac 对新提案批准了私有研发。Ubuntu 产出两个连续候选，期间一次未确认的开发通过查询原生回合恢复。

最终包 `f1c706c8…40973` 通过 42 项冻结检查和 3 个可执行的历史分段。解码器拒绝了超过 1 MiB 的对齐输入和非规范填充。Mac 的新用例把 `é` 的 UTF-8 编码作为预期，应用按冻结的 Latin-1 字节配置得出 `6Q==`。开发阶段的综合门保留了这次阻塞，即使 Mac 的原生评审投了 PASS。

Codex 随后启动独立的只读预检。Mac 对原断言自行提出唯一一项修订，标准库独立确认字节 E9 的 Base64 为 `6Q==`。同一 HTML 上四组 31 步和 42 项冻结检查全部通过，原先被中断的 `€` 错误提示也完成验证。Mac 对实际结果投 PASS，新账本登记私有预检通过。两阶段合计 11 次模型请求、96,259 tokens，账单金额未知。独立预检新增开发为零，全部阶段对外授权和投递意图均为零。[阶段、包和回执摘要](kernel-slice-validation/integration/private-correction-observation.json)

本次验证器由 Codex 实现，独立预检也由 Codex 启动。未来合同可在首次派工前为该复核预留两个回合。正式入口自动派发、拒绝事后补授权及冷重放已通过隔离集成测试。此次实机纠错沿用已选工程题目，市场线的两次 HOLD 仍保留。[运行约定](kernel-slice-validation/integration/private-mission.md#private-correction)

<a id="fixed-market-sample"></a>
### 固定市场样本的双机复核（2026-11-21）

11 月 20 日两批公开市场观察及各自的第二意见合计 15 次模型请求、73,910 tokens。两批均在提案前停止。检查近期样本的原始响应发现，两台机器合计读过六题中的三篇正文，只有一题的回答列表完整。原先的两个停止决定保留；其依据能覆盖的题目以原始响应计。[原轮读取范围](kernel-slice-validation/integration/private-recent-sample-coverage.json)

11 月 21 日沿用同一批六题，采集器复用六份归档响应，从 Stack Exchange 官方 API 补取八份缺页。Ubuntu 与 Mac 的原生输入均包含六份正文、六份完整回答列表和四篇回答。Ubuntu 主动停止，正式入口自动把原判和同一快照交给 Mac。Mac 区分已有采纳方案的三题与尚无答复的三题，认为现有材料不足以支持本轮受限的离线应用调查。父账本登记维持停止。两台设备共执行三个原生回合、调用模型三次、24,098 tokens。正式准入投票、构建及浏览器 QA 均为零。禁用 worker 后重放，回执、原生回合和账本事件数量一致。[双机原生回执与计数](kernel-slice-validation/integration/private-public-demand-observation.json)

Codex 固定了渠道、取样规则和私有研发约束，补全采集通道并启动了这次同样本复核。两台 Hermes 自行判断是否派工和是否维持停止。当前已有市场证据不足时的实机闭环；真实市场需求自然触发研发并在同一条链上通过独立预检，仍待首次实际发生。

同一正式入口还做了一次可重复的正向对照。测试用合成回执指定 Ubuntu 派唯一 Mac 同伴、Mac 引用冻结问题并提案、Ubuntu 独立 PASS。账本只为获批的工单、证据和版本启动一次研发；私有包通过本机 Chrome 与非作者 QA，冷重放仍只有一次研发和零外部意图。该对照验证门禁和交付机制。两项固定样本约束在首次执行与恢复时共用校验：派工须交给同伴，补证所用的索引地址、成员顺序、原始响应和原生回执须与最初 Mission 对得上。[正向对照](kernel-slice-validation/integration/test_private_snapshot_positive_path.py) · [来源绑定](kernel-slice-validation/integration/test_private_snapshot_origin.py)

### 从 season 群目标到双机私有研发（2026-11-21）

已安装的共享控制器从飞书原生消息受理私有目标，固定消息、Mission、合同和原始回合。两轮均由 Ubuntu 在获授权群投递一条测试目标，Mac 接收。经 Feishu SDK 独立读取，两个终态回复的 parent_id 均指向各自的种子消息。整轮无人工转述。真实的人类身份入口另经隔离用例验证。

首轮 Mac 从公开索引选定 Feishin #47，Ubuntu 核对原始讨论、替代方案和相关 PR，随后提案。Mac 对冻结版本独立 PASS，Ubuntu 启动一次研发。供应商返回 HTTP 200 和 finish_reason=length，输出达到 5,200 tokens；部分响应有 15,745 字节，原生回合未得到完整的交付 JSON，工件及合格包均为零。原任务自动向群回复。[市场准入与失败构建的双机回执](kernel-slice-validation/integration/season-private-group-run-20261121.json)

另在首轮运行时备份了尚处于 claimed 的父汇总。备份当时没有终态回执。新进程从该副本打开原合同，在禁用提交和发送的条件下，向原 Mac worker 查回一次已完成的回执。原生 turn、供应商响应和最终观察与实机原账本一致。等待同伴提案、开发提交、等待 QA 三个中断时点另通过杀停测试进程、重新打开 SQLite、持久化模拟节点回执及真实离线 Chrome 核验。[跨进程恢复](kernel-slice-validation/integration/test_private_cross_stage_recovery.py)

第二轮在新合同中预先告知提案者和评审者浏览器能实际检验的范围。Mac 自行停止，Ubuntu 自动复核并维持停止。合计七次模型请求、35,342 tokens、零研发。两个群任务重放原事件均未产生新派工。[近期样本独立停止回执](kernel-slice-validation/integration/season-private-group-run-20261121-02.json)

私有静态 ZIP 渠道会核验同一版本的独立 QA，签名覆盖工件及说明和宣传草稿。真实 Base64 工程包已完成本地签发、签名复验、反馈记录和回滚演练。实际商店账号、公开推广渠道及用户行为数据尚待授权。供应商费用支持按响应 ID 及币种与逐条账单匹配，现有回执只提供用量。[签发、重放及回滚](kernel-slice-validation/integration/private-release-channel-observation.json)

<a id="first-three-group-goals"></a>

### 三个真实群目标的终态与 P1 核验边界（2026-11-21）

Ubuntu bot 在 season 群发起三个独立测试目标，Mac bot 各接收并准入一次，每个目标最终向原群回复一次。下表按群目标汇总父、子账本及续轮。公开来源 GET 次数含不同 Agent 对同一 URL 的独立获取。

| 群目标 | 研发准入及实际终态 | 供应商请求 | 回报 tokens | 原生 GET |
| --- | --- | ---: | ---: | ---: |
| [第一条群回执](kernel-slice-validation/integration/season-private-group-run-20261121.json) | Mac 批准，Ubuntu 实际启动研发一次。供应商以长度上限结束生成，worker 未收到完整可验收工件。未进入 QA。 | 11 | 73,269 | 10 |
| [第二条群回执](kernel-slice-validation/integration/season-private-group-run-20261121-02.json) | 候选涉及真实云盘账号和网络。Mac 决定停止，Ubuntu 复核后维持停止，研发启动零次。 | 7 | 35,342 | 7 |
| [第三条群回执](kernel-slice-validation/integration/season-private-group-run-20261121-03.json) | 同一群目标含原轮和两次有界续轮。依次为准入受阻、独立评审 HOLD、准入受阻。三个候选均未启动研发。 | 23 | 147,652 | 18 |
| **合计** | **一次研发启动，零个通过独立 QA 的私有包。** | **41** | **256,263** | **35** |

第三个群目标的原轮中，Mac 已获取 Software Recommendations 第 30375 题。Ubuntu 提案直接引用父任务的题目和回答接口，本轮获取次数为零。控制器最初反复中断。修复后由操作员重新驱动同一合同一次，Ubuntu 在原预算内接回补查任务，实际读取两个精确 URL 并冻结新提案。回答接口返回空列表，同样保留了原始回执。Mac 随后给出 PASS，但五条验收条件中有四条缺少匹配的操作与断言，账本未登记正式通过票。整组导出保留六次控制器失败、一次人工重新驱动和最终单条群回复。[群目标与恢复记录](kernel-slice-validation/integration/season-private-group-run-20261121-03.json) [补查实现与回归](kernel-slice-validation/integration/test_private_proposer_recheck.py)

P1 已有三种不同层次的记录。三个群目标的终态冷重放均无新增模型请求、私有派工或群发送。执行中的真实父汇总另有备份恢复记录。等待同伴、已提交模型、构建后等待 QA 的进程中断由隔离回归覆盖。账单核对工具按供应商响应 ID 和币种匹配逐条费用；以上 256,263 tokens 是供应商回报用量，当前未取得覆盖这些请求的逐条金额。实际应付金额仍待账单核对。[跨进程恢复回归](kernel-slice-validation/integration/test_private_cross_stage_recovery.py) [供应商对账](kernel-slice-validation/integration/private_provider_statement.py)

### 第四个群目标的跨任务接续

`season-private-3adcc218b7` 读取上个群目标的三份冻结工单及反证。Mac 选择第 79699 题，Ubuntu 提出新版离线软件更新跟踪器工单。两轮独立评审的 PASS 都未通过版本差异核验，第三轮 Ubuntu 停止提案。飞书 SDK 复查了唯一终态回复的父消息和正文。11 个原生回合共 16 次供应商请求、202,930 tokens、10 次公开读取、零研发。四个群目标累计 57 次供应商请求、459,193 tokens、45 次公开读取、一次研发启动、零个市场来源的合格私有包。此前单独验收的 Base64 工程包不计入这一数字。[第四条群回执](kernel-slice-validation/integration/season-private-group-run-20261121-04.json)

### 第五个群目标的开发与私有包

`season-private-38df890693` 由 Ubuntu bot 发起一次，Mac 接收。两个 Hermes 在上次三个原生候选中自行选择 Software Recommendations 第 30375 题。第一轮 Mac 提交了新的完整八字段版本评审，未通过逐项操作核验。第二轮 Ubuntu 再次实取原文并修订工单，Mac 独立通过，账本登记版本 `2cd13292…` 和本次有效决定。Ubuntu 生成首版和修订版两个实际 ZIP。修订版 SHA-256 为 `29e91953bf39f6734a1298d99905606a2d3c65b0892a4b829630fad67eb32542`。两个版本的作者冒烟脚本都找不到新增任务输入框，本群最终签发数为零。第三轮提案者没有获取所引原文，本轮规划者的原文也不匹配，控制器六次失败后由操作员在修复部署后重新驱动一次，以原提案回执归档并自动回复原消息。飞书 SDK 核实了父消息与正文。单组有 14 个原生回合、22 次供应商请求、265,480 tokens 和 11 次公开读取。五个群目标共 79 次请求、724,673 tokens、56 次公开读取、3 次研发执行（含 1 次修订）。[群回执、账本及冷重放](kernel-slice-validation/integration/season-private-group-run-20261121-05.json)

来源比较保留各个原始响应的 SHA-256。新合同可比较同一官方问题 URL 和真实问题内容，并单独识别 API 额度元数据变化。新评审的字段校验使用 worker 自身的一次有界格式纠正。若工单规定多步动作及控件，后续合同还可将冻结的动作数组逐项提供给评审者，以核对操作顺序、字面值和控件。[公开记录身份](kernel-slice-validation/integration/private_public_record_identity.py) · [真实浏览器及选择器合同回归](kernel-slice-validation/integration/test_private_ordered_inputs.py)

**同一 ZIP 的非作者复检。** 第五组归档后，由 Codex 发起两个独立、有限额的私有诊断合同。Mac Hermes 是非作者。首份合同保留原生计划并因表示不匹配登记 HOLD。第二份合同只读引用原计划，保留全部 5 个用例、24 对操作及断言，不再调用模型规划。项目浏览器在同一份修订 ZIP 上完整通过了四步冒烟回放；另外五个用例分别在填好列表名称、尚未点击新增时检查标题，均因找不到标题而终止。六个冻结条件都缺少通过的独立实测。Mac 基于实际回执给出 HOLD。两次专项共 2 个供应商请求、9,059 tokens，未改原群裁决、未签发该包。上述失败定位到独立用例的执行顺序，这些记录不足以判断应用的六项功能是否均有缺陷。新群合同可自动发起该复检；原第五组的专项由 Codex 发起。[独立计划与首份回执](kernel-slice-validation/integration/season-private-selector-qa-20261121.json) · [同包离线浏览器与 Mac 终审回执](kernel-slice-validation/integration/season-private-selector-qa-20261121-v2.json)
