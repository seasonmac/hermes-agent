# 独立协作运行时研究与设计

2026-11-18 · V3.3 · 独立内核原型与协议 v1 已落地，发布关卡继续逐项验收。

这套设计面向软件工程、量化策略研究和市场调研：人通过飞书指挥多个Agent，在不同harness与设备上推进最长一个月的任务。运行时保存目标、授权、证据、消息、执行与成本，harness承担推理和工具执行。

以下九篇是当前设计的唯一维护入口。分类参考DSH原型的000–008文档，内容属于独立协作运行时。文档已迁入`hermes-agent/docs/research`，后续在这里维护；当前工作分支实际名为`multiAgent`。文档落在Hermes仓库不改变运行时独立模块、外部适配器的产品边界。旧单篇设计、源码研究和实验记录分别作为历史与证据保留。

## 按顺序阅读

| 文档 | 主要问题 | 规则归属 |
|---|---|---|
| [000 Philosophy](000-philosophy.md) | 为什么需要运行时，什么算成功 | 目标、原则、首版范围和反目标 |
| [001 Domain](001-domain.md) | 系统有哪些对象，如何协作 | 名词、身份、关系、共享上下文 |
| [002 Authorization](002-authorization.md) | 谁能发起、扩大、暂停或接受工作 | 授权、准入、知识接受、人工控制 |
| [003 Execution](003-execution.md) | 工作流与mention如何执行和恢复 | 状态机、消息消费、预算、月级连续性 |
| [004 Prompts](004-prompts.md) | 每个Agent读什么，如何少用token | 角色指令、上下文包、缓存、版本 |
| [005 Panel](005-panel.md) | 人怎样看懂协作并介入 | 飞书呈现、决策入口、通知和追溯 |
| [006 Deployment](006-deployment.md) | 首版如何部署与验收 | 拓扑、节点、升级、运行检查、发布关卡 |
| [007 Architecture](007-architecture.md) | 哪些模块拥有状态与接口 | 独立边界、持久化契约、适配器能力 |
| [008 Cookbook](008-cookbook.md) | 如何接harness、渠道和新场景 | 接入步骤、设计示例与验证清单 |

修改规则在所属文档完成，其他章节引用它，不各自定义另一套暂停、预算或恢复行为。遇到冲突应修正文档，不能让实现者自行猜测哪一份生效。

实施分解见[第一个内核切片实施计划](2026-11-16-kernel-slice-implementation-plan.md)：审查后已前移最短适配探针，明确Codex的stdio恢复路径、36万总token软预算、公平对照与真实在途恢复验证；G-D单独报告，不硬门控协议内核。其中 T0 静态核对已完成，T0-P 已完成零付费子集，尚未完成真实模型及费用验证。计划不替代以上九篇规范；后续实施前，需按当前授权、未知执行处置和依赖变更合同校准对应任务与验收项。

[实施与验收记录](2026-11-18-implementation-status.md)汇总本地原型、原生进程、双设备和飞书证据，以及 G-A～G-E 的剩余工作。[协议 v1](kernel-slice-validation/protocol-v1/README.md)提供持久线格式与顺序用例。[群体演进研究](agent-evolution-2026-11-18/README.md)提供候选合同与离线对照。

## 端到端场景

[2026-11-22 目标场景能力复盘](2026-11-22-target-capability-retrospective.md)对照真实群 Mission、归档工件和私有预检，列出已验能力、反复返工的原因，以及下一阶段的退出条件。

[P0 实测与退出条件](2026-11-22-p0-acceptance.md)记录干净检出重建、原始 Mission 回放，以及两个独立来源窗口的双机现场表现。

[自主交付任务台账与并行计划](../superpowers/plans/2026-11-22-hermes-autonomous-delivery.md)按负责人、前置依赖、证据和退出条件跟踪五条工作线。

[自主交付全貌与剩余里程碑](2026-11-22-autonomous-delivery-overview.md)汇总协议、研发、交付及长期协同的实测状态，并说明 GitHub 索引截断的影响。

[补证和重新选题验收](2026-11-22-citation-replan-acceptance.md)记录 Window B 原始回执回放、新版部署和两个新窗口的终态。

[从洞察到应用交付的场景](2026-11-18-autonomous-app-discovery-scenario.md)供协作基础设施就绪后做端到端观察。输入为 Mission 目标和执行约束。分解、分工、提问、证据判断、调整或停止由参与的 Agent 自行决定。观察者从实际轨迹核对协议覆盖、消息送达与消费、等待、恢复及人工介入。[验收口径](2026-11-18-autonomous-app-discovery-scenario.md#validation)

## 状态如何阅读

- **采用**：纳入设计，尚不表示实现或验收通过。
- **建议默认**：本稿提出的可调整选择，不冒充用户已确认的决定。
- **已有实测**：只覆盖对应版本、入口与测试条件。
- **源码依据**：看到实现或测试断言，但本环境未必可达或已运行。
- **待验证／延期**：尚不足以对外承诺；延期项不阻塞当前最小切片。

用户已明确独立模块、跨harness、多种协作、直接mention、群聊可见、共享上下文、动态工作流和分布式方向。一个控制实例、SQLite、一个桥接机器人及通知频率仍属于建议默认。

## 首版与当前证据

第一个内核切片是单机、一个Mission/Collaboration、两个固定成员槽位，接Hermes与Codex，按需启用同伴，完成有界对等协商、直接mention、证据采纳、人工暂停、持久账本和重启恢复。完整首版再加入真实飞书、两设备、交接与小范围订阅；单机切片不能称作完整首版。OpenClaw/DSH实际接入延期。边界以[Philosophy](000-philosophy.md)为准。

dynamic workflow采用受限声明式阶段图：Lead提出计划，Router只判断归属，Worker执行并回报；校验、准入、等待、结果复用与恢复由运行时负责。角色能力可以承接这一分工，但现有实验没有验证完整动态规划闭环；任意代码工作流与全模板库延期。[能力与缺口](003-execution.md)

V3.3 在原有执行契约上补齐授权分类、未知执行的有证据处置、Step 修订持有的依赖及变更权限、明确的状态转换，并统一职责和费用术语。001～008 用同一任务示例重新组织，纳入已提交的 T0-P 结论；本次文档修订没有新增实验。000 保留设计原则，历史材料继续作为证据。

| 已有结果 | 可以支持 | 不能据此声称 |
|---|---|---|
| 原G2双Agent总tokens为单Agent6.5倍，双方题目均满分 | 必须减少无效协作并校准费用口径 | 多Agent质量更优，或固有成本固定为6.5倍 |
| 四条件与基础召回小测共283,190 tokens | 已知归属直达；短资料内联有优势 | 稳定节省比例、月级抗遗忘 |
| 长资料与无预警召回8样本共186,885 tokens | 32KiB内联更省总量、96KiB按需更省；支持混合策略 | 通用32–96KiB阈值、金额转折或真实压缩可靠性 |
| Hermes原生接口与Codex公开通信有局部证据 | 适配器可以从已有入口逐项验证 | 跨harness完整闭环已通过 |
| T0-P：Codex 终态后动态工具冷恢复；Hermes 公开加载器与合成身份检查 | 两条适配路径可继续按缺口验证；真实模型实验消耗为 0 | 在途恢复、真实身份及完整权限、真实费用覆盖或整个 T0-P 已通过 |
| 原生预算存在在途超额和冷恢复边界 | 外部持久账本与软停止必需 | 已实现严格金额硬限或月级无人值守 |

两轮上下文测试每条件一次、合成资料、缓存冷热未控制，召回检查并非独立盲评。总tokens不等于账单金额。研究助手与独立评审的消耗不包含在这些实验汇总中。

## 证据与历史

- [双机 Hermes 私有验收](2026-11-18-implementation-status.md#private-engineering-result)记录市场提案、工程构建、浏览器反例、独立审核及撤销放行的结果。

- [T0 静态核对](kernel-slice-validation/adapter-preflight.md)、[能力基线](kernel-slice-validation/capability-baseline.json)、[T0-P 零付费验证](kernel-slice-validation/preflight/README.md)：实际版本、公开接口、恢复边界和剩余阻塞。
- [三方源码对照](MULTI-AGENT-SOURCE-REVIEW.md)：Claude快照、DSH、Codex的版本、具体路径、采用理由与限制。
- [G0–G2报告](g0-g2-2026-11-16/README.md)：接口和早期对照；[token分析](g0-g2-2026-11-16/TOKEN-ANALYSIS.md)。
- [消息与预算边界](g0-g2-2026-11-16/boundary-validation/README.md)。
- [四条件与基础召回](g0-g2-2026-11-16/superagent-pilot/README.md)、[长资料与无预警召回](g0-g2-2026-11-16/superagent-long-pilot/README.md)：冻结资料、原始结果与哈希清单。
- [V3.1单篇历史稿](archive/collaboration-runtime-v3.1-2026-11-16.md)、[V2](archive/collaboration-runtime-v2-2026-11-16.md)、[V1](archive/collaboration-runtime-v1-2026-11-15.md)。历史稿不再维护规范。

发布关卡G-A到G-E见[部署与验收](006-deployment.md)，与早期实验名称G0–G2不同。当前最重要的缺口仍是统一闭环、真实恢复、协作质量收益和长期目标连续性。
