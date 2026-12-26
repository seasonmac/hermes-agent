# O1 观察时长与费用证据

`bcceea81` 新窗口结算后，十个已经回复原帖的任务含 191 个可归属的供应商响应和 1,490,311 个报告 tokens。两条未回复的技术终止另计，分别 12 和 8 次请求。至今金额保持未知，未把短现场任务算作长周期关卡。[十窗口汇总](observability-usage-coverage-bcceea81.json)

`7312df53` 两窗结算后再次核对历次原件。九个已回复窗口共 172 个可定位的供应商响应和 1,334,916 个报告 tokens。旧版未回复技术终止的 12 次请求另计。供应商金额和各阶段实际运行时长仍未获凭据。[九窗口汇总](observability-usage-coverage-7312df53.json)

截至 2026-11-23，重读七个已结算现场窗口的原生回执，逐个与原冷回放里的字节摘要和冻结记分核对。134 次供应商响应全部能按供应商和响应编号定位，报告用量为 1,050,565 tokens。较前一份六窗口记录增加 19 次响应和 156,651 tokens，来自 2024 年能力筛选 A 窗口。尚无供应商逐响应结算单或支付凭据，金额仍为 `null`。这些窗口是短任务，未能满足 72 小时、7 天或 30 天现场观察时长。[七窗口汇总](observability-usage-coverage.json) · [A 窗口记分](../capability-filtered-2024-windows/A-scorecard.json) · [六窗口基线](window-billing-coverage.json)

## 归档核对

```bash
python docs/research/kernel-slice-validation/integration/observability.py "$ARCHIVED_O1_MANIFEST"
```

在独立归档目录内准备清单。清单包含 `scope`（真实现场用 `field`，夹具用 `fixture`）、`mission`、`contract_sha256`、`controller_sha256`、`node_versions` 和 `windows`。节点版本为按设备标识索引的版本对象。每个窗口包括 `gate`（`72h`、`7d` 或 `30d`）、按批准方案固定的 `max_gap_seconds`、`checkpoints` 和可选 `exit_reason`。检查点用归档相对 `path` 与 `sha256` 引用，文件内容包含同一 Mission、合同、控制器、两节点版本，以及 UTC `observed_at`。最早与最晚的有效检查点给出观察边界，结果报告真实覆盖时长和最大采样间隙。早停和缺检查点不能补计为完整覆盖。

未来现场窗口使用通过既有授权入口在观察前登记的计划摘要。清单新增 `observation_plan` 文件引用。该文件的 `schema` 为 `hermes-o1-observation-plan-v1`，包含同一 `scope`、Mission、合同、控制器和节点版本，并固定 `frozen_at`、`authorized_until`、按关卡索引的 `maximum_gap_seconds`，以及按节点索引的 `node_identities`。每个节点身份是其经认证的稳定身份摘要，两个节点身份必须不同。检查点同时保存 `scope`、同一 `node_identities` 和 `observation_plan_sha256`。Gateway 重启或会话轮换仍用原节点的稳定身份。

## 单次双节点采集

新计划将 `node_readback_receipts` 固定为 `hermes-o1-node-readback-v1`。单次入口用分别封存的计划和路由摘要，从本机认证控制器、Mac Gateway 和已登记的 Ubuntu SSH 路径读取状态。路由文件使用 `hermes-o1-node-route-v1`，绑定同一计划摘要、控制器的 plist、配置、策略、源码树及文件数、两节点的精确路径和 Ubuntu 探针摘要。两台节点在各自进程内写 UTC，控制器另记采集上下界。配置、源码和路由摘要由获准操作员在首个检查点前另行保管。[单次入口](../integration/observability_tick.py) · [节点读取](../integration/observability_node_readback.py)

从 Hermes 工作区根目录用已安装的受信 Python 运行。`O1_E3_READBACK_DIR` 指向本项目的 `project-evidence/e3-assigned-next-readiness`，`O1_RUNTIME_SRC` 指向独立运行时的 `src`。

```bash
PYTHONPATH="$PWD:$O1_RUNTIME_SRC:$O1_E3_READBACK_DIR" python -B \
  docs/research/kernel-slice-validation/integration/observability_tick.py \
  "$O1_ARCHIVE/manifest.json" "$O1_ARCHIVE/observation-plan.json" \
  --plan-sha256 "$O1_PLAN_SHA256" --route "$O1_ROUTE" \
  --route-sha256 "$O1_ROUTE_SHA256" --gate 72h
```

一次采集只有收到匹配的两份节点回执才更新台账。原始节点字节及检查点均按内容摘要保存，清单原子替换。冷复核重新读取两份原件，核对节点、加载版本、原 UTC、时间范围及完成条件。缺少节点、版本冲突和截断都会保留旧清单。当前在线读取遇到节点失联会返回失败，故障证据从现场故障计划的原记录留档。完成需显式 `--complete`，并由当前实际时长、采样间隔和两节点健康证明通过；提前停止使用 `--terminate` 和原因。该入口用于获准正式调度。C3/C3a 现场恢复、UTC 校对、预算和故障计划仍按现场清单确认。[采集器](../integration/observability_capture.py) · [冷复核](../integration/observability.py) · [正式开跑条件](field-gates.md#o1-长周期与账单核对)

入口绑定任何节点前先检查现有清单、封存计划与关卡状态。已结束或尚未解锁的关卡直接退出。提交时在同一档案锁下复核，冷审计拒绝与前次采集重叠的时间区间。

## 定时采集

`observability-schedule/schedule.py` 从同一个属主私有归档读取 `hermes-o1-schedule-v1` 设置。设置固定一个 `gate`、小于计划最大采样间隔的 `interval_seconds`、归档中的清单文件名 `manifest`，以及带相对 `path` 和 `sha256` 的 `plan`、`routes` 引用。按独立保管的设置摘要渲染 plist，渲染过程只读本地配置。[定时入口](observability-schedule/schedule.py)

```bash
python -I -B docs/research/kernel-slice-validation/project-evidence/observability-schedule/schedule.py \
  render "$O1_ARCHIVE/schedule.json" --settings-sha256 "$O1_SCHEDULE_SHA256" --python "$O1_PYTHON"
```

渲染出的 Mac 用户级作业每次只尝试当前 UTC 的一次采集。`StartInterval` 和 `ThrottleInterval` 都取封存的采样间隔，冷审计仍按实际间隔核验。同一归档的两个实例不能并行采集，授权窗口外不访问节点。丢失一端时，把协调端采集失败归档到 `scheduler-events`，保留上次成功清单。采样间隔只按有效回执计算，睡眠后的运行不补记错过的时间。每个作业仅处理一个关卡，由获准操作员封存终态、卸载原作业并安排下一关卡。正式调度登记仍依赖 C3/C3a 双机恢复、操作员和纵向运行授权。[现场开跑条件](field-gates.md#o1-长周期与账单核对)

11 月 24 日在实际 Mac 上用临时作业复现，系统默认节流使 6 秒设置实际约每 10.09 秒启动。将节流与批准间隔一致后，实际自然触发间隔约为 6.08 秒。5 次运行产生 3 次配对采样、1 次保留上份清单的单端失败，以及 1 次到期退出。真实 launchd 使用合成节点，两份临时作业均已卸载。联合 5 文件、76 项通过。[实机调度凭据](observability-schedule/native-launchd-proof-20261124.json)

## 结算归档

```bash
python docs/research/kernel-slice-validation/integration/observability.py \
  "$ARCHIVED_O1_MANIFEST" --expected-plan-sha256 "$RECORDED_O1_PLAN_SHA256"
```

每个现场窗口在最后一份封存检查点的 `terminal` 对象中登记本窗口的 `gate` 和 `status`。正常完成写 `completed`，提前退出写 `terminated` 并附 `exit_reason`。检查器从封存检查点读取 `terminal_status` 并保留实际停止原因。最后检查点缺终态时，仍可核算 `duration_status`，本窗口及其后续关卡的现场时长资格保持空。

`field_duration_eligible_gates` 只列通过已登记计划的身份、授权时间、采样间隔、关卡顺序和完成终态检查的真实范围候选。现场负责人继续核对真实来源、准入和故障演练与前后回执。未提供已登记计划及实际检查点时，72 小时、7 天、30 天的正式观察时钟仍未开始。[归档起点复核](observability-duration-readiness-20261123.md)

2026-11-23 的本地回归用合成序列验证三段依次累计最少 40 天，7 天窗口丢失检查点时，7 天和 30 天均不取得资格。删除清单中的停止原因时，封存检查点仍能给出停止原因。命令行复核拒绝事后放宽采样间隔，合成范围的 72 小时连续数据保持现场资格为空。[回归用例](../integration/test_observability.py)

可选的 `billing` 引用一份同样带摘要的 JSON。该文件用 `mission`、`contract_sha256`、`observed_from` 和 `observed_until` 绑定对应窗口，`reconciliation` 原样保存现有账单对账结果（历史窗口用 `audit_billing.py`，单个 Mission 可用 `private_mission_observation.py --statement`）。匹配后按币种报告供应商结算金额。若账务提供了已支付发票或实际结算凭据，把原件作为 `payment_evidence` 的相对路径及摘要归档。工具验证文件摘要并列为待独立核对，实付金额仍由有权查看账务的人从原件确认。供应商结算期间、币种、实际付款和可解释差额应随该次核对登记。[既有账单对账入口](audit_billing.py) · [检查器](../integration/observability.py)

检查器只读指定归档。它不调用 Gateway、供应商或模型，不使用文件修改时间补齐观察，不以账单匹配推出实付。通过结构核对后，人仍需查证归档来自实际运行，核验故障时刻、恢复对账、人工介入、权限与未结责任，并用原始付款凭据签收。三段实际时长和相应恢复证据均须现场提供。

### 在新归档中按窗重算供应商账单

没有正式冻结计划的历史 `billing.reconciliation` 仍可冷读为已报告汇总。正式窗口须提供独立摘要和归属原件。在 `manifest.json` 增加 `billing_evidence` 相对路径及 SHA-256 引用，并由授权保管人独立留存同一摘要。

1. `hermes-o1-billing-evidence-v1` 清单固定原 `scope`、`mission`、`contract_sha256`、`controller_sha256`、`observation_plan_sha256`。`observation` 引用原私有 Mission 完整冷导出，`receipts` 引用冷导出 `attempts` 内全部原生回执，`windows` 按关卡索引各自的账单文件引用。所有引用都是归档内 `{path, sha256}`。`coverage` 引用由授权人员签收的 `hermes-o1-billing-coverage-v1`，固定实际冷导出的 `observation_sha256` 和同一 `observation_plan_sha256`。记录 UTC `complete_through`、`observed_at`、`signed_off_at`，三个时点须依次不减且不晚于冷审计时间。工具核对原件绑定和时序，实际完整性由有权人员签收。只有结束时点落在完整覆盖内的窗口才可重算。
2. 各关卡的 `billing` 必须引用同一份 `hermes-o1-window-billing-v1` 账单文件。文件包含 `gate`、`mission`、`contract_sha256`、`observation_plan_sha256` 和原检查点给出的 `observed_from`、`observed_until`，以及 `statement`、`provider_statement_evidence` 和可选 `payment_evidence`。`statement` 引用按 `provider,provider_response_id,currency,amount` 归一的 CSV。`provider_statement_evidence` 保留对应的原供应商导出。操作员继续核对账户、结算期间和归一过程。
3. 在取得原窗口终态后，按下列方式运行冷审计。起点包含，终点排除。相邻窗口可引用同一份供应商账单，同一个供应商响应只能归属一个窗口。发送按原生回执的 UTC `body_sent` 归属，只有完整、有序的 HTTP 回执及 2xx 响应可核对响应编号。证据不足时，受影响窗口的 `statement_amounts` 保持 `null`。已进入传输却无法确认发送时点时，整个范围保持未结。付款引用供独立核查，`paid_amounts` 仍为 `null`。

```bash
python -B docs/research/kernel-slice-validation/integration/observability.py \
  "$O1_ARCHIVE/manifest.json" --expected-plan-sha256 "$RECORDED_O1_PLAN_SHA256" \
  --expected-billing-evidence-sha256 "$RECORDED_O1_BILLING_EVIDENCE_SHA256"
```

首次采用时使用具有完整原生回执的原冻结计划。保留旧归档的已报告金额及原始时间，新增重算仅作用于带独立证据摘要的归档。`response_attribution` 为 `verified` 表示原件匹配的供应商金额重新核算完成，`unverified` 和 `unresolved` 分别保留缺独立摘要和证据不足的状态。各关卡的真实时长资格仍按原检查点和故障证据审核。

## 仍需现场解锁

- C3 已通过 Mac 与 Ubuntu 双机隔离恢复。C3a 仍需同版 Gateway 在获准生产入口取得真实工作流的原身份回查凭据。 [双机和生产入口](two-node-recovery.md#c3a-生产入口复核)
- 由现场负责人冻结合同、预算、停机规则和 UTC 采样节奏，依次取得真实 72 小时、7 天、30 天观测。需要按规定的故障矩阵保存前后检查点。
- 供应商账单只读访问或授权操作员提供导出。至少需要逐响应结算行（或可审计的累计计数），以及确认实付的独立凭据。缺失或未结算的部分保留未知金额和未结责任。[现场验收清单](field-gates.md)
