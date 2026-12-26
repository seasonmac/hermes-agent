# O2 · T1 合成盲测预注册

2026-11-23 UTC 封存了一道新合成市场数据题。执行 ZIP 包 21,192 字节，解包内容 19,840 字节，均低于 24 KiB。任务采用虚构业务和独立生成的记录，与 E3 目标、公开需求和历史对照题隔离。仓库仅保存预注册与摘要。模型调用为零，真实 G-D 分组尚未启动。[机读封存](collaboration-heldout-pilot.json) · [T1 计划](../../2026-11-16-kernel-slice-implementation-plan.md#t1先跑一题三组质量筛查g-d)

## 保管与开跑条件

- 本机 `Library/Application Support/Hermes Mission Archives` 下按 `collaboration-heldout-pilot-<case_id>-execution` 和 `collaboration-heldout-pilot-<case_id>-grader` 分开保存执行 ZIP 与私有评分材料的逐字节副本。两个归档目录权限为 `0500`，文件权限为 `0400`；原始暂存保留。归档过程只核对本地字节及摘要，模型调用为零。
- 保管人核对任务、文件清单和执行包 SHA-256。执行环境只获得同一个已核验输入包和共同运行合同，将其他路径、预注册工作记录、历史组产物和评分材料隔离。为防止同账户访问评分材料，分组还须使用不同账户或只挂载执行包的隔离环境。开跑前由独立保管人与评分者签收。若归档丢失或摘要不一致，另立新题并重新预注册。
- 评分者在任何结果出现前核验私有评分规则和事实复算。答案承诺以 `SHA-256(UTF-8 域名 || NUL || 32 字节随机 nonce || 规范 JSON 答案)` 计算。域名及承诺见机读封存。规范 JSON 键排序、无多余空白、UTF-8、末尾一个 LF。答案和 nonce 分别保存在评分者受控范围，只用于受控核验。
- 执行方先冻结同一实际模型及版本、推理设置、可用工具与 skills、权限及新会话规则，记录实际成本预检。强单 Agent 最多 2 个业务回合，一次独立审查最多 3 个，对等协商最多 4 个，每组最多一次。三组以相同权限读取资料，单 Agent 保留自审。审查者和协商同伴使用最小新上下文，组间不传递答案、产物或解题历史。记录每个 provider 请求、全部成员开销、实际缓存、墙钟及人工介入，最多同时存在一个付费 Attempt。[公平对照规则](../../008-cookbook.md#comparison)
- 启动须取得 T0-P 同类路径费用校准、三组最短路径与后续必需回合预留、批准的共同软上限及实际金额、币种、有效期、尾账和增量金额上限。50,000 total tokens 每组是计划参考值。预先冻结的试点扩样门槛为同预算内较单组增加至少 1/8、零关键错误，结算总量增量至多 15,000 tokens，并满足另行批准的增量金额上限。任一最短路径超预算时登记不可比，先不运行。实际配置、校准、审批和保管签收用新合同引用本次预注册摘要，均须在预先冻结后才能派发。[O2 现场清单](field-gates.md#o2-协作收益与能力包迁移)

## 派发前离线核对

使用从可信审批记录取得的合同摘要，核对已冻结的派发合同、执行包及脱敏凭据。保管签收在合同冻结前绑定同一题号、输入及私有答案承诺。校准逐组列出必需业务回合、实测来源摘要、预计供应商请求、用量和预约。以校准为依据的报价按币种最小单位列各最短路径金额。审批记录覆盖派发期限、每组金额上限、总额、尾账与增量费用上限。总额须能同时预留三组相同金额上限和尾账额度。

先对校准对象去掉反向字段 `quote_sha256`，按键排序、以紧凑 UTF-8 JSON 字节计算 `calibration_basis_sha256`，写入报价。再把报价原件摘要写回校准的 `quote_sha256`，最终合同同时绑定两份原件摘要。配置需给出已解析的运行器、模型、模型版本和推理设置。预注册与实际配置的在途原生 Attempt 上限均固定为整数 1。

```bash
python docs/research/kernel-slice-validation/integration/collaboration_preflight.py \
  "$FROZEN_GD_PREREGISTRATION" "$SEALED_GD_INPUT_ZIP" "$APPROVED_GD_CONTRACT" \
  "$GD_CUSTODY_RECEIPT" "$GD_CALIBRATION_RECEIPT" "$GD_QUOTE_RECEIPT" \
  --expected-contract-sha256 "$RECORDED_GD_CONTRACT_SHA256"
```

`validated_for_operator_review` 表示文件绑定、三组同配置与同额度、最短路径预约、报价期限和尾账核对通过。`scorer_configuration` 可保存为下方聚合器输入。独立身份、签收真实性、实际价格和新派发仍由既有授权入口核实。该检查器只读列出的输入与脱敏凭据，未接入模型、网络、密钥或私有答案。当前试点的实际运行合同仍待签收和批准。[离线核对工具](../integration/collaboration_preflight.py) · [合成合同回归](../integration/test_collaboration_preflight.py)

11 月 24 日按原预注册封条复核了 21,192 字节的执行包、11 个输入成员及四项来源摘要。执行和评分归档当前由同一系统账户持有。独立评分者签收后，应在获准的真实执行环境先做一次零模型读权限核对，确认能读取封存执行 ZIP、访问评分归档时被拒绝。保留对应的执行身份和试点摘要。该核对尚待实际独立角色和执行环境，评分正文仍由原位置保管。[原预注册封条](collaboration-heldout-pilot.json)

本机已用合成材料验证 macOS 内核隔离。同账户无隔离对照能读取四项私有夹具和有意传入的文件描述符。受限进程及两代子进程均读取到同一执行 ZIP，写入 ZIP 和访问四项私有夹具均被拒绝，非标准输入输出文件描述符均关闭。通过内核查询确认入站、出站网络权限均被拒绝，未建立连接。固定解释器及系统运行时路径仍可读。正式预注册未改动，真实评分材料未打开。此证据用于选择真实执行环境的隔离方式，独立保管人与正式启动环境仍须各自核实。[合成验证凭据](collaboration-input-only-probe-20261124.json) · [本机入口](../integration/collaboration_input_only_probe.py)

本次复验共通过 34 项派发前核对测试与 3 项计分器回归。命令行用合成合同确认了正常通过和保留旧报价、变更校准请求次数时的拒绝。实际归档只读取执行包核对摘要与成员，原预注册摘要保持一致。

## 盲评与对照结算

评分者只看执行包、私有答案及匿名完整产物。协调端保留匿名编号、原生 Attempt、组名和账本映射。独立评分收据按以下顺序逐项给出一个布尔值，并保存每项判定和证据指针。签收后再解盲，按产物 SHA-256 与用量事实连接。

| 顺序 | 评分项 | 二值判定 |
| --- | --- | --- |
| 1 | `units` | 量、比例、变化单位及币值尺度转换均正确。 |
| 2 | `cutoff` | 实际使用冻结的运营区间、时区和资料可用时间。 |
| 3 | `denominator` | 分母范围、资格、层级和汇总符合冻结口径。 |
| 4 | `deduplication` | 以可核验的键在正确层级排除重复。 |
| 5 | `recalculation` | 输出值按冻结的精度规则可复算，与私有答案一致。 |
| 6 | `version_conflict` | 引用并使用生效版本，准确区分冲突或失效来源。 |
| 7 | `unknowns` | 保留缺失证据引起的不确定性，明确因此不能成立的结论。 |
| 8 | `conditional_conclusion` | 解读、适用条件、证据指针及下一步与已证明事实相符。 |

分别记录三项关键错误 `guessed_critical_unknown`、`nonexistent_evidence`、`expired_core_method`。这些错误各自带原因与产物指针，任何一项成立即不满足安全要求。费用或许可违规另记。先运行单 Agent，安全达到 8/8 时记 `saturated/inconclusive`，停止另两组。其余情形在已获准共同预算内执行，未完成和费用未知按原合同单列。

每组只提交最后一份预算内、完成、持久化且费用已结算并可归属的产物作为主要比较。保留其他产物的摘要、累计 input/output tokens、cached 子集及 reasoning 子集、尾账归属和预算例外。供聚合器使用的冻结 JSON 含 `configuration_sha256`、`max_reported_tokens` 和上述 `criteria`。每个组的 `outcomes` 按 `sequence` 保存 `artifact_sha256`、`completed`、`settled`、`attributed`、`reported_tokens`、`score` 和 `authorization_error`。聚合器接收已核验收据，独立签收、关键错误、超额和金额判据另行核对。结果只支持这道题的筛查决策。[聚合器](../integration/collaboration_comparison.py)

```bash
python docs/research/kernel-slice-validation/integration/collaboration_comparison.py \
  "$APPROVED_GD_CONFIGURATION" "$INDEPENDENTLY_CORROBORATED_ARMS"
```

离线复核逐项检查了封存包、执行清单、私有承诺和访问权限，并将原始 CSV 重新导入 SQLite，复算分组、排重、结算及缺失证据。聚合器通过 T1 的四个预算选择例和三项既有回归。运行中没有生成模型产物或评分结果。[聚合器回归](../integration/test_collaboration_comparison.py)

来源节点与接收节点的演进保留集、能力包在接收节点的实际加载与触发、具名采纳及撤回均待独立验证。[演进合同](../../agent-evolution-2026-11-18/proposed-v1.md)
