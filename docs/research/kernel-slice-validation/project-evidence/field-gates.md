# 长周期、协作收益与发布的现场验收清单

本清单供现场负责人在开跑前核对输入，在结束后登记回执。先固定 Mission、控制器与节点版本、实验或渠道负责人、UTC 起止时间和证据保存位置。已有离线命令只使用测试替身和封存记录。实际运行以各项授权和前置条件为准。[项目台账](../../../superpowers/plans/2026-11-22-hermes-autonomous-delivery.md) · [离线验收](README.md)

## O1 长周期与账单核对

- [ ] 开跑前核对 C3 的恢复验收，包括 C3a 的原主体与原请求只读查证。固定任务合同版本及 hash、目标、授权范围、运行和退出截止、总预算、费用单位、尾账预留、账单读取权限和人工处置人。校对两节点时钟，统一按 UTC 记录检查点，登记开始时的会话、控制版本和账本余额。
- [ ] 在隔离环境按故障表逐项走查，再按 72 小时、7 天、实际 30 天逐关运行。为每个时间窗口登记真实开始、结束和故障插入时刻，记录触发前后的状态和影响。提前终止时保留实际时长及原因。[G-E](../../006-deployment.md#gates) · [连续性合同](../../003-execution.md#continuity)

| 预先固定的场景 | 现场回答与退出证据 |
|---|---|
| 领取后尚未提交、已接收后丢回执、远端先结算再恢复、节点断线重连 | 恢复按原主体、会话和请求查询。保存 Attempt ID、`binding`、`payload_hash`、原生 ID、提交与查询日志及迁移前后账本。可核实终态只入账一次。证据不足的 Attempt 保持未知并占住预约，恢复期间新增提交为零。 |
| 暂停或截止与派发竞争，随后重启或会话轮换 | 保存 `control_version`、`paused`、领取与取消回执，核对未领取动作被阻断。对已领取动作保存原请求和迟到结果，核对轮换前后的目标、许可、反证和未决项，登记实际人工介入。 |
| 缓存、辅助调用、失败、重试与迟到费用 | 按稳定响应或观察 ID 对账，或按累计计数的 `epoch`、基线和序列算差额。保留 input、output、cached 与 reasoning 的覆盖和包含关系。核对 `used`、`reserved`、供应商账单行、结算期间、币种、实付与差额原因。未知金额填写 `null` 并附缺口和未结责任。 |

归档每个时间窗的检查点和故障表、原生回执摘要、进展及人工介入、费用对账单和退出结论。离线覆盖可先跑 `scripts/run_tests.sh ../collaboration-runtime/tests/test_native_recovery.py ../collaboration-runtime/tests/test_collaboration_close.py`。测试需相邻运行时检出和 Hermes 测试环境。[费用合同](../../003-execution.md#budget)

## O2 协作收益与能力包迁移

- [ ] **G-D 组间对照。** 由独立评分者先冻结任务与证据 hash、模型及版本、工具、skills、权限、8 项评分规则、各组相同的预算、最小有用收益和增量成本上限。按强单 Agent、一次审查、有界对等协商运行同题，在各自新会话记录使用的配置和缓存。首轮既有方案是三组最多 2、3、4 个业务回合，每组 50,000 tokens 的默认软上限，实际额度由获准预算确定。先验证三组最短路径能在同额内完成。[G-D 评分和预算](../../008-cookbook.md#comparison)
- [ ] 保存每组预算内最后一个已完成且费用可归属的产物 hash、盲评分项、原生回合及供应商请求数、延迟和用量/账单覆盖。强单 Agent 已无缺口地达到满分时登记题目饱和。超额前未完成记 `budget_incomplete`，无法核对费用记 `cost_unknown`，保留原始结果。用预注册的质量差和增量费用决定要不要扩样。
- [ ] **演进对照。** 独立保管开发集、来源保留集和接收方保留集的承诺及去重结果。开发后冻结一个候选，在每个作用域成对运行 B↔D，只改变能力包。保存配对输入、基线与候选 hash、实际加载和触发凭据、受保护规则检查、原始分项和成本。关键覆盖缺失按规范记 `inconclusive`，未过明确门槛的候选记 `rejected`。迁移需接收节点自己的评估和具名决定。撤销后验证新绑定回到有效基线，旧在途保持原 hash。按实际授权另行核对开发、评估、维护与部署费用。[演进评估与撤销](../../agent-evolution-2026-11-18/proposed-v1.md)

开跑依赖 C1 的可用执行基线、隔离的独立保留集、可独立使用的接收节点和明确的模型费用批准。离线先跑 `scripts/run_tests.sh docs/research/agent-evolution-2026-11-18/test_offline_experiment.py docs/research/agent-evolution-2026-11-18/test_kernel_evolution.py`。归档冻结合同、逐对结果、迁移与撤销决定、原生回执和实际账单，以对应结果关闭现场验收。[演进夹具入口](../../agent-evolution-2026-11-18/README.md)

## R2 商店与宣传的接入准备

- [ ] 准备一份渠道合同，逐项填写 `publish` 与 `promote` 各自的 `operator`、`account`、`channel`、`scope`、`unit`、`max_units`，以及实际金额、币种、有效期、退出预留和授权人。对候选保存 `candidate_sha256`、同包非作者 `review_attempt`、签名和文案摘要。确定目标平台、可安装或访问的验收设备、审核查询、撤回或停用权限、回退目标和负责人。正式授权从认证的操作入口登记。
- [ ] 用本地替身检查缺独立 PASS、HOLD、候选过期或作废、缺动作授权、缺路线、单位不符与超限时均不外发。让提交回执丢失一次，核对只查询原 `request_id`，落盘 `reserved` 与派发事实，保持原账户和渠道。验签和发布意图测试可跑 `scripts/run_tests.sh docs/research/kernel-slice-validation/integration/test_private_release_channel.py ../collaboration-runtime/tests/test_release_gate.py`。[私有渠道](../integration/private-release-channel.md)
- [ ] 各动作准备一份接收格式。意图记录 `request_id`、`candidate_sha256`、`action`、`account`、`channel`、`scope`、`review_attempt`、`reserved_units`，原生回执附 `native_id` 和 `state`。发布另验上传受理、审核、真实可用、独立安装或访问，以及该版本与已验候选的关联。推广在可用性验证后核对获批文案、原生送达和撤回回执。撤回后核对外部可用性和实际费用，保留尚未结清的责任。`submitted` 对应提交阶段，需独立核实可用与送达。

R2 交付渠道合同、费用与退出条件、回执字段映射和本地验收凭据。R3 的真实执行依赖 R1、对应设备的 E4 与另行取得的公开渠道、发送和费用授权。[授权合同](../../002-authorization.md#contract) · [资源退出](../../2026-11-18-autonomous-app-discovery-scenario.md#resource-exit)

O3 接收真实体验反馈时，在获准的数据范围内按候选版本与事件 ID 归档，使用预先固定的分母及时间窗形成继续、修订或停止的决定。[真实使用观察](../../2026-11-18-autonomous-app-discovery-scenario.md#stages)

### 现场收据的可比性检查

`integration/collaboration_comparison.py` 检查已由评审与用量台账分别核实的脱敏收据。输入包括冻结配置 SHA-256、共同预算、八个评分项和三组已结算产物序列。它按顺序选取预算以内的可评分产物，单独标记饱和、费用未知和预算未完成。离线用例覆盖超额产物、费用未知、单 Agent 满分和混用配置。真实 G-D 数据需从执行端与独立评审各自留存后再输入。[计分器](../integration/collaboration_comparison.py) · [离线计分测试](../integration/test_collaboration_comparison.py)
