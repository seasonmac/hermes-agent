# O3 真实反馈归档核对

当前已实测的私有 Base64 渠道反馈来自验收脚本。原回执提供产品、包摘要、反馈事件 ID 和文本，能够验证回执保存与复写保护。O3 仍缺符合 E3 的成品、真实受众使用及由独立负责人作出的版本决定。公开反馈还需要 R3 和相应数据授权。[现有私有回执](../integration/private-release-channel-observation.json) · [Stage 7](../../2026-11-18-autonomous-app-discovery-scenario.md#stages)

该检查器读取离线记录，核验交付归属、签名和统计口径。私有渠道保存原反馈。获准的观察来源保存可追溯的签名使用记录，独立交付核验人以原渠道回执和收件人确认核对可访问版本。当前证据来自离线行为测试。[检查器](../integration/feedback_observation.py) · [行为测试](../integration/test_feedback_observation.py)

## 观察方案与归档

1. 在窗口开启前冻结 `o3-feedback-v2` 方案。填写 `product`、确切的 `candidate_sha256` 与人可读 `version`、`scope`（`private` 或 `public`）、`evidence_class`（`field` 或 `fixture`）、作者 `author`、UTC `frozen_at`、`period_start` 和 `period_end`。用 `delivery_receipt_sha256` 固定已签发的交付核验正文，用 `data_authorization_sha256` 固定原数据授权。将批准时取得的规范 JSON SHA-256 单独登记。
2. 使用经批准的数据范围列出 `eligible_subjects`。每个元素是同一窗口内可稳定匹配的去标识化 64 字符摘要，由观察源保管映射。冻结 `min_observed` 和 `min_completion_bps`。核心任务完成分子按在窗口内至少完成一次的不同用户计，分母始终为冻结名单中不同用户数。采用符合产品假设的名单和阈值。单一用户的私有体验只作为该体验的证据。
3. 在冻结方案前，由 `delivery_attestor` 对与产品、候选摘要、版本、公开或私有范围和数据授权一一相符的交付证据签发 `o3-delivery-v1`。正文填写签名 `principal`、UTC `verified_at`，以及 `recipients`。每条收件人证据包含 `participant`、原生交付 `recipient_receipt_sha256`、独立确认可访问的 `access_ack_sha256` 及 UTC `received_at`。私有渠道可在核对 R1 的接收方验签和原包后归档，公开渠道以获准的实际可用回执及接收方的版本凭据核对。收件人逐条核验后进入证据清单。未确认的获准受众仍留在冻结分母内。[R1 签收](../integration/private_release_access.py)
4. 归档获准观察源签发的 `o3-observation-v1`。签名主体的身份和 Ed25519 公钥由方案 `observer` 定义。签名正文包括计划摘要、主体、UTC `exported_at`、`events`，以及 v2 方案所需的 UTC 来源覆盖 `covered_from` 和 `covered_through`。覆盖区间为左闭右开，结束时间须晚于起点，且不晚于导出时间。每条记录包含原生稳定 `event_id`、样本摘要 `participant`、产品和版本字段、UTC `observed_at` 与 `kind`。计入的记录还要引用该参与者的 `recipient_receipt_sha256`，且发生时间不早于收件人确认。对实际核心任务用 `verified_use`，并登记 `outcome` 为 `completed` 或 `failed`。真实反馈用 `user_feedback`，验收脚本或测试观察用 `qa`。文本和原始渠道身份留在访问受控的原始凭据里。
5. 窗口结束后，具名核对人签发 `o3-decision-v1`，其身份和公钥由方案 `reviewer` 定义。作者、交付核验人、观察源和核对人各自独立。正文绑定计划和观察摘要、主体、UTC `decided_at`、`action`（`continue`、`revise`、`stop`）、`reason` 和 `evidence_event_ids`。继续还要求达到冻结门槛并附经独立核对的 `cost_review_sha256`。签收人核实该摘要指向符合预定收益和成本标准的原件。决定落实后把结论反馈到发现循环，停止时按现有授权记录资源退出和剩余义务。

私有观察源可用 `project_private_feedback` 将 R1 签名回执转成 `user_feedback` 行。调用方从可信记录独立取得频道公钥和冻结计划摘要，提供独立签发的交付确认。入口核对产品、确切候选、数据授权、原取件回执及 UTC 窗口，从交付确认推导去标识化受众。投影仅保留必要字段和原反馈签名回执摘要，再由观察源按上述方案核对覆盖并独立签发。实际任务完成或失败仍须独立的 `verified_use` 观察。[投影入口](../integration/feedback_observation.py) · [取件到观察的本机回归](../integration/test_feedback_observation.py)

签名信封使用 `{"body": ..., "signature": "..."}`，签名字节和公钥用小写十六进制，正文和方案的摘要使用协作运行时 `canonical`。相同回执重放一次计数，冲突事件 ID 拒绝。同一使用者重复完成不会增加分子。窗口为左闭右开，其他版本、窗口外、非样本及 QA 的观察保留在原始凭据中。反馈文字和沉默都不能代替实际完成。报告只输出摘要、按版本汇总的计数和选定决定，原反馈和参与者标识保留在原归档。

```bash
PYTHONPATH="$COLLABORATION_RUNTIME/src" "$HERMES_TEST_PYTHON" -B \
  docs/research/kernel-slice-validation/integration/feedback_observation.py \
  --plan "$FROZEN_O3_PLAN" --plan-sha256 "$APPROVED_O3_PLAN_SHA256" \
  --delivery "$ATTESTED_O3_DELIVERY" --observation "$ATTESTED_O3_EXPORT" \
  --decision "$SIGNED_O3_DECISION"
```

等待观察或独立决定时可省略决定文件。统计仅计入来源覆盖和冻结窗口重叠期间的记录。来源覆盖必须包含整个冻结窗口才能核验决定。若窗口已结束但来源覆盖不全，返回 `waiting_for_source_coverage`，即使导出晚于窗口结束且样本已达标。样本不足返回待补证，且到期后不会延长现有窗口。旧版计划可回读历史统计，缺收件人交付和覆盖绑定的现场记录返回 `legacy_unbound_delivery`。现场负责人保有对批准摘要、公钥、授权及原渠道确认、真实使用、来源实际覆盖、费用和决定原件的核验责任。

对私有 v2 方案可在同一命令加上以下三个选项，启用原反馈回执冷复核。可信核验人先从独立记录取得原频道目录、公钥和当前获准的数据用途摘要，摘要须与冻结方案一致。

```sh
--private-feedback-directory "$APPROVED_PRIVATE_CHANNEL_DIRECTORY" \
--private-feedback-public-key "$PINNED_PRIVATE_CHANNEL_PUBLIC_KEY" \
--private-feedback-authorization-sha256 "$CURRENT_DATA_AUTHORIZATION_SHA256"
```

该模式在核验独立决定前，对观察窗内且能匹配原签收的每条不同私有反馈只读查回原签名信封，按精确版本和签收重新生成观察行。观察方签名中的行、原事件 ID 和原反馈摘要必须逐项一致。重复递交的同一原回执只核对一次，换用事件 ID 和改写来源摘要均拒绝。频道已撤回或签发密钥已移除时仍可核对历史信封。结果增加 `verified_private_feedback_events`，实际任务仍只从独立的 `verified_use` 统计。频道反馈原文不进入报告。本机回归覆盖撤回后冷读、重复反馈及确切原决定，使用隔离台账、一次性签名和合成任务观察。[冷复核入口](../integration/feedback_observation.py) · [原决定回归](../integration/test_feedback_observation.py)

标准测试入口联合四组通过 59 项，其中 28 项检查 O3。回归覆盖旧版交付缺口、版本或范围错配、错用收件人回执、迟到的部分覆盖、交叉覆盖的计数、无效或未签名的覆盖修改，以及独立决定必须引用最终完整导出。命令行使用临时封存文件验证部分覆盖和完整覆盖两种结果，输出不含原收件人或事件。使用一次性签名和临时归档，O3 的真实交付及实际观察仍待验收。
