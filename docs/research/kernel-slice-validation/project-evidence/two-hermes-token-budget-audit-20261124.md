# 双节点 Hermes 用量审计

2026-11-24 复算仓库内脱敏现场回执。范围为 11 月 20 日旧 Mac 飞书续跑、11 月 22 日私有 worker 尝试历史及已归档现场窗口。审计在本机读取源档和回执，新增本页。网络访问、模型请求、现场发送、台账写入、配置修改及预算变更均为零。

## 预约和模型限制

- 旧 Mac `one_round` 续跑的 Mission 冻结额度是 **15,000 个账本单位**。原 Attempt 的 `reserve_units=5000`、`recorded_units=0`、`coverage_complete=false`，还缺绑定的原生终态。封存的 `4f21b4e6` 源包中 `collab_runtime/kernel.py` 的 `_budget` 和 `_admit` 分别计算未覆盖余额和检查新预约。直接 Feishu 结果在 `collab_runtime/feishu_bridge.py` 通过 `kernel.finish` 结转终态，这个入口没有把模型用量传入。旧额度仍须根据原身份、终态和用量证据处理。 [原续跑读回](e3-assigned-next-readiness/4f21b4e6-live-admission-readback-20261123.json#L54) · [封存源包](../reproducibility/releases/4f21b4e6/) · [部署记录](../integration/mission_feishu_gateway/production-rollout-2026-11-20.json#L31)
- 飞书控制器的 `budget`、`reserve` 和 `prepare-start --budget --reserve` 约束新合同的账本准入。15,000 / 5,000 可供三个预约。主节点发起、同伴 ACK、同伴履约、主节点继续四步至少需预留 `4 × reserve`，按原单次值为 20,000。私有 worker 流程以 `slots` 计 Attempt，每次 `reserve=1`，另行保留供应商用量。 [飞书控制器合同](../integration/mission_feishu_gateway/README.md#L24) · [私有 Mission 派工实现](../integration/private_mission.py#L402)
- 两台 Hermes 按各自会话构造系统提示。完整输入包含该次有效系统提示、当前任务、回放历史、工具定义及工具结果（若启用）。同一前缀可能多次进入模型请求，缓存命中仍属于输入。Hermes 分别统计未缓存输入、缓存读、缓存写和输出，推理用量按供应商字段记录，勿与已包含它的输出相加。应按唯一供应商响应汇总实际请求，或按会话只取最终累计快照一次。Gateway 已落盘快照的 `total_tokens` 使用未缓存输入加输出，需取 `prompt_tokens + completion_tokens` 才含已记录的缓存输入。实付仍需独立账单。 [系统提示构造](../../../../agent/system_prompt.py#L751) · [最终请求](../../../../agent/turn_context.py#L1530) · [用量归一](../../../../agent/usage_pricing.py#L655) · [Gateway 快照](../../../../gateway/session_usage.py#L208) · [终态用量对账](../integration/private_mission_observation.py#L88)
- `model.context_length` 描述单请求上下文窗口。请求的 `max_tokens` 或 `max_completion_tokens` 约束单次生成。私有 worker 默认输出上限 5,200，`worker_limits.max_turns` 与 `max_reads` 分别约束回合和读取。仅带独立批准及冻结工单的封闭开发可设 `development_max_output_tokens`，范围 1–16,384，已有封存可移植合同取值 12,288。专用 C4 单次请求总额度另需可信最终输入计数和供应商确认全部生成用量都受输出上限约束，现有验证限于本机。 [上下文配置](../../../../agent/agent_init.py#L1675) · [worker 上限](../integration/native_mission_worker.py#L583) · [回合检查](../integration/native_mission_worker.py#L728) · [封存配置](../reproducibility/contract-portable.json#L22) · [C4 边界](c4-native-router.md#L24)

## 历史实测

复算 `integration/season-*20261122-live.json` 的 `ledgers[].attempts[]`，取正整数 `reported_tokens`，逐条核验 `receipt_sha256` 非空且唯一。八份匹配文件中七份有可测条目，数量分别为 citation-handoff 12、demand-alignment 10、empty-review 7、evidence-handoff 10、primary-identity 10、quote-ledger 10、stack-identity 12。review-evidence-handoff 无满足条件的条目。下表按步骤汇总供应商报告的输入加输出，包括各 Attempt 的所有已记录调用。 [引用核验样本](../integration/season-citation-handoff-20261122-live.json#L302) · [评审与构建样本](../integration/season-empty-review-20261122-live.json#L118)

| 阶段 | 已测 Attempt | 报告 tokens 范围 | 中位数 | 超 5,000 |
| --- | ---: | ---: | ---: | ---: |
| 规划 | 19 | 7,530–35,242 | 17,478 | 19 |
| 提案 | 19 | 6,602–49,287 | 17,406 | 19 |
| 独立评审 | 4 | 4,496–13,940 | 6,085 | 3 |
| 总结 | 19 | 1,616–3,136 | 2,736 | 0 |
| 全部阶段 | 71 | 1,616–49,287 | 8,161 | 45 |
| 其中供应商仅响应一次 | 41 | 1,616–13,940 | 3,285 | 15 |

一次原始独立评审记录 9,914 输入、5,200 输出，共 15,114。输出中 5,199 为推理 tokens，可见文本为空，该次以 `length` 结束。十个已原帖回复的现场窗口共 191 个供应商响应，报告 1,490,311 tokens。单窗 89,603–221,682，中位数 155,869.5。十窗的最近秩 P95 等于样本最大值 221,682，适合作历史量级参考。另两个未回复技术终止窗口共 20 个响应和 116,346 tokens，单独归档。两个系统提示的分项大小、新合同的确切用量和实付金额仍未知。 [评审原始用量](../capability-filtered-2024-windows/field-evidence/B-technical-stop.json#L33) · [十窗回执](observability-usage-coverage-bcceea81.json#L145) · [技术终止归档](observability-technical-submission-custody-20261123.json#L34)

## 新窗口的预算依据

把 5,000 当作两台 Hermes 整条 Mission 的输入加输出上限，低于全部十个历史窗口，也低于样本全部规划与提案 Attempt。规划与提案可先按各自历史范围估量，随后用确切模型、各自冷会话的最终输入和下一阶段必须留出的生成空间校准。完整窗口可用历史约 9 万至 22 万 tokens 做授权讨论，含开发、返修和独立验收的新窗口需另核。首窗应在获准后记录每次请求的模型、唯一响应 ID、输入缓存拆分、输出、推理及终止原因。达到告警、用量覆盖不明或后续必需阶段缺额度时暂停新增派工，并按原回执对账。需要供应商硬上限时，以已核验的最终输入上界、生成上限、调用次数及重试约束实施。
