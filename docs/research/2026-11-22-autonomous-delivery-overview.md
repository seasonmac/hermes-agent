# Hermes 双机协作与自主应用交付全貌

> 下文保留 11 月 22 日的复盘范围。11 月 23 日以来的版本、现场窗口、D5 调度及各卡的剩余依赖见持续项目台账。[持续项目台账](../superpowers/plans/2026-11-22-hermes-autonomous-delivery.md) · [双窗结算](kernel-slice-validation/capability-filtered-2024-windows/field-evidence/settlement.json)

**当前阶段是双机协作原型已上线，私有交付链有工程对照，仍在验证陌生需求能否由 Hermes 从发现一路交付。** season 群中，Mac mini 和 Ubuntu Hermes 已能接收一条目标、分工、调查、作出停止决定并回复原消息。按给定工单构建、同包独立预检和私有签发都有实机记录。当前最重要的验收缺口是让同一条通用目标自主产生一个满足原始用户任务的成品。最近两批共四个独立来源窗口，研发启动、私有包和原任务验收均为零。[目标场景](2026-11-18-autonomous-app-discovery-scenario.md#stages) · [第一批现场记录](2026-11-22-p0-acceptance.md) · [最新现场记录](2026-11-22-citation-replan-acceptance.md)

## GitHub 索引投影截断

这里的“索引”是本次 GitHub 搜索返回的候选列表。“投影”是 Hermes 从每条候选中抽取标题、正文短摘录、原文链接等字段，压缩成给模型阅读的摘要。“截断”发生在摘要层。程序按原顺序添加完整记录，达到 2,400 字符的上限时撤掉装不下的一整行，并记录 `rows_omitted`。这样能保住 JSON 和链接的完整性，减少模型输入开销。[索引投影代码](kernel-slice-validation/integration/native_mission_worker.py#L157)

最新 GitHub 窗口的原始响应完整保存了预先封存的 6 条记录，三轮摘要都只展示同样的前 4 条。后两条连链接也没有进入模型视图或后续的索引链接交接。两端尝试改变搜索参数继续读时，固定来源入口拒绝了这些请求。该约束原本用于确保评估始终基于同一批封存成员。此次结果能支持已打开的四条被筛掉，另外两条的自主调查结论缺失。Software Recommendations 窗口则展示了 6 条，Hermes 主动挑出 3 条读原文。[来源覆盖凭据](kernel-slice-validation/fresh-source-windows/field-evidence/source-coverage.json) · [固定索引入口](kernel-slice-validation/integration/native_mission_worker.py#L746) · [链接交接代码](kernel-slice-validation/integration/private_parent_sources.py#L129)

修复的价值是让来源覆盖可判断。Agent 应至少能发现每个已封存成员，并在现有预算内打开值得复查的原文。如果没有读到，终态应该留下“未覆盖”的事实。否则，前几条较长的记录会让按时间排序的候选永久漏看，重复调同一个索引也不会补齐。小改动是给该页每条记录保留短标题、稳定标识和原文入口，或让 Agent 分段读取**同一份已封存响应**。现有一手证据和独立验收门槛继续约束每次准入。即使可见性补齐，窗口内仍可能没有合格需求。[最新现场验收](2026-11-22-citation-replan-acceptance.md)

## 从通用目标到真实用户反馈

| 阶段 | 已实现与验证程度 | 还缺什么 |
|---|---|---|
| 群入口、协作协议与任务接续 | 两个真实 Hermes 接到共享 Mission。已验证身份绑定、原生 mention、同伴回复唤醒原规划、重复投递去重、一次性真人入口、带凭据的原帖回复。SQLite 台账保存任务、尝试、消息和结论。 | 在途崩溃、断线重连、认领与暂停竞争、证据失效后依赖级联还缺完整的故障矩阵。真实交接、订阅、按需路由和动态组队需要单独验收。[协议 v1](kernel-slice-validation/protocol-v1/README.md) · [关卡与现场回执](2026-11-18-implementation-status.md) |
| 机会发现与持续取证 | 能从给定的公开窗口自行搜寻、读原文、识别 GitHub 或 Stack Exchange 的网页与 API 是同一记录，并保留来源字节、直引、解释、反证和疑点。 | 补齐固定窗口中模型可见成员的覆盖。之后扩展到持续增量采集、跨来源合并和去重。当前短周期群任务尚未验证长期主动发现。[来源覆盖](kernel-slice-validation/fresh-source-windows/field-evidence/source-coverage.json) · [长期发现设计](2026-11-18-autonomous-app-discovery-scenario.md#stages) |
| 版本化决定、补证与研发准入 | 冻结原文、工单、验证标准和独立裁决。缺 owner、有界评审重试、原调查者逐项补正引文和原规划者换题或停止均已有实现。最新修复已部署，原始回执回放与回归通过。观察账本分别记录原生 PASS、有效准入、构建和预检。 | 新修复还需要一次自然任务实际触发完整补正或换题。验证通过准入的真实需求能保住核心用户动作。公开求助能证明个别请求，市场采用、复用或付费需用户行为证据。[最新复验及部署](2026-11-22-citation-replan-acceptance.md) |
| 私有研发、纠错与独立预检 | 离线单页 HTML、私有 ZIP、候选哈希、实际 Chrome 用例、非作者复核和版本作废均有实机记录。给定 Base64 工单的对照包通过 42 项冻结检查和独立 4 组 31 步，最后一次独立预检由 Codex 发起。此前一次自主选题的离线翻译应用取得旧工单 PASS，未收录的整句输入实际失败。 | 由 Hermes 自主完成陌生任务的证据、工单、构建和非作者未见输入验收。现有预检主要验证页面交互及可观察输出。真实文件、外设和移动安装要有对应的可观察执行环境。[工程对照](2026-11-18-implementation-status.md#native-correction) · [离线翻译原包复验](kernel-slice-validation/integration/season-demand-alignment-20261122-archived.json) |
| 私有交付、商店上架与主动宣传 | 本地签发渠道实际核验过私有 Base64 包的签名与版本关联，演练过回滚和测试反馈。发布说明和宣传草稿已有产出能力。 | 真实私有体验交付需用户能访问或安装并完成任务。公开阶段需单独授权后接通商店、宣传渠道和账号，取得递交、审核、上架可用、宣传送达及撤回回执。当前授权覆盖私有构建与发布前验收。[私有签发实测](kernel-slice-validation/integration/private-release-channel.md) |
| 真实反馈、长期运营与协同进化 | 有预算和轮次限制、终态回放、部分恢复证据。能力包已有独立评分、定范围晋升、迁移和回滚设计及离线探针。 | 验证真实用户行为能推动下一版本或停止。完成 72 小时、7 天、30 天运行和费用对账。用同题同预算比较单 Agent 和双 Agent，并在未见任务和另一节点实测能力迁移与撤回。[长期发布关卡](006-deployment.md#gates) · [协同进化设计](agent-evolution-2026-11-18/proposed-v1.md) |

## 当前里程碑与退出条件

1. **P0 版本复建与历史回放已通过约定的同机隔离验收。** 原基线 `ecffc4cf` 用同一台 Mac 上的独立解释器、空 HOME 和干净 Git 检出重建，90 个文件与部署版逐字节相同。最新部署 `ebc954fb` 在封存副本上复验了 15 条已结算任务和 2 条冻结任务，两版回放结果一致。Linux 从零复建尚无现场记录。[干净重建凭据](kernel-slice-validation/reproducibility/rebuild-proof.json) · [新版部署凭据](kernel-slice-validation/integration/archived-window-b/deployment-proof.json)
2. **P0 自主交付仍开放。** 先补来源可见性。优先保持离线单页应用这个可验收的范围，继续沿用两个新独立来源窗口、每窗口一次通用目标的口径。达标要看到两个不同的合格需求，均由 Hermes 自行完成工作，并由非作者在各自确切的私有成品上用开发者未见的输入完成原任务。证据不足或超出能力时停止，原帖说明依据，研发启动保持零。已用窗口可做回归。[P0 退出标准](2026-11-22-target-capability-retrospective.md#4-剩余工作按什么顺序推进) · [新窗口预封存规则](kernel-slice-validation/fresh-source-windows/protocol.json)
3. **P1 扩一条产品交付通道，并验证长期运行。** 如果目标品类是手机应用，先证明一个移动平台的私有构建、安装、真机验收和版本回退。并行验证在途故障、长周期运行、账单对账以及双 Agent 相对强单 Agent 的质量与成本收益。[P1 退出标准](2026-11-22-target-capability-retrospective.md#4-剩余工作按什么顺序推进)
4. **P2 验证公开交付和反馈闭环。** 在另行授权范围内把一个已私有验收的产品送过真实商店和宣传渠道，核对可用性、宣传送达、版本化反馈、退出和费用。最终观察反馈是否驱动继续、修订或停止。[发布与反馈阶段](2026-11-18-autonomous-app-discovery-scenario.md#stages)
