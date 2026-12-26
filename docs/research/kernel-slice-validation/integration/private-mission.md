# 两节点私有 Mission 验收

操作者提供原始目标、两台已认证 Hermes 节点及资源上限。原生规划回合决定分工，研究节点自行选择公开来源、候选需求和证据标准。运行控制器只按冻结的身份、授权和证据决定哪些操作可以执行。该入口使用与日常飞书聊天隔离的 Hermes 会话。

## 运行边界

- 研究 worker 只允许匿名读取公开 HTTPS 资料，保存实际响应、摘要及抓取结果。模型的引用必须能在同一任务的可信来源记录中查回。
- 研发前由另一个节点在独立原生会话中评审冻结的提案、证据摘要和原始资料摘录。HOLD 归档；研发必须在提交时仍持有当前版本的 PASS。
- 封闭 worker 使用节点已有模型，适配器限制外联。开发结果通过受限文件适配器写入私有工作目录。浏览器在临时配置与离线策略下执行申报的交互并保存结果和截图。另一节点按同一个候选包摘要做最终评审。
- ZIP 内含应用、版本说明、宣传草稿和 manifest。公开发布和推广各有独立授权；本轮两种操作均未获授权。测试结果、发布草稿和公开送达各有单独记录。
- 按 Attempt 路由到原节点、原会话及精确输入。重启后优先查询现存回执；未知的提交保留等待。可以对已证明终止的错误申请有限的提案修订，对可核验的交互失败或发布前 HOLD 申请一次受限研发返工。
- 本入口记录模型服务端回执、实际 token 和研究读取；外部供应商金额需要独立账单。模型费用未知时保留未知。账本的回合预留值不等于供应商金额。

## 运行入口

从 Hermes checkout 根目录执行，使用其兼容的 Python 3.11–3.14。本机安装独立运行时的源码位于相邻的 `collaboration-runtime/src`。控制器和 SSH 对端的任务状态目录应由对应 OS 账号独占。先安装与合同 SHA 匹配的研究和封闭 worker。路由配置仅需节点主机名、已验证的 SSH 主机、解释器、checkout、worker、worker 摘要和私有状态目录。模型凭据由各自节点本地加载。

```sh
export PYTHONPATH=../collaboration-runtime/src
integration=docs/research/kernel-slice-validation/integration
python -B "$integration/private_mission.py" --config "$CONTRACT" --state "$STATE"
python -B "$integration/private_mission_observation.py" --state "$STATE" --output "$FIRST"
python -B "$integration/private_mission.py" --config "$CONTRACT" --state "$STATE"
python -B "$integration/private_mission_observation.py" --state "$STATE" --baseline "$FIRST" --output "$REPLAY"
```

`private_mission.py` 在首次使用时冻结合同。给同一状态目录传入修改后的目标、路由或预算会被拒绝。恢复已有提案时可显式提供经过摘要校验的新 worker 方案 `--recovery-config`。该选项只影响获准使用新版本的后续工作。私有目录含原始研究材料和模型回执；对外共享应使用脱敏导出器。

`private_mission_portfolio.py` 从已结清的试验读取原生派工、反馈及独立决定，允许原牵头节点在有界轮次内继续探索。已有决定及其证据保留在原账本。私有成品的计数要求核对真实 ZIP、浏览器凭据和同一版本的独立验收。

新建单轮市场 Mission 时，可在合同中设置 `planner_research: true`，并将通用公开需求索引的名称和 URL 列入 `public_request_channels`。牵头节点有最多 4 次公开读取，自选具体请求，按合同目标为同伴写调查工单，或记录自停的理由。设置 `parent_source_handoff: true` 后，研究工单会附上父回合已核对哈希的原文摘录。研究者仍须亲自读取用于正式提案的来源。

该类父 Mission 已完成原生汇总且零派工时，操作者可就原始证据中的具体疑点授权另一节点复核一次。调用 `private_stop_challenge.py`，传入 `--parent-state`、独立的 `--state`、与父合同一致的 `--routes` 以及记录问题的文本文件 `--fresh-stop-question`。父账本固定复核问题、同伴身份和原汇总。复核使用原来源摘录，可独立查阅回答、提出提案或维持自停；入口将终态回写父账本。

新建市场 Mission 时，可在首次冻结的合同中加入 `"independent_stop_review_v1": {"slots": 5}`。该例单独给同伴子任务预留 5 次原生尝试，允许配置 1 至 8 次。合同须启用 `planner_research`、`public_request_channels`、`parent_source_handoff`、`private_research_v2` 和非作者浏览器 QA。父节点原生汇总确认零派工后，正常 `private_mission.py` 入口自动将原停止理由及经过摘要核对的来源摘录交给另一节点。固定问题请它独立核对停止依据，可进一步查证或同意停止。若提出工单，沿用独立研发准入、私有构建和发布前 QA；整个流程最多启动这一个同伴子任务。

父账本在首次原生规划前记录合同摘要、固定问题和预算，并在同伴返回后记录终态。授权的原生尝试已用完且后续环节仍需准入时，子任务可返回 `stop_review_budget_exhausted`。父目录旁的 `<父目录名>.stop-review/` 保存子账本。保留两个目录即可从原入口冷回放。已结清的复核无需联系 worker。若已登记的子账本或终态文件遗失，入口会报错并保留原有预算记录。[调度和复核实现](private_stop_challenge.py)

对于已有公开抓取、因末轮 JSON 缺必要字段而终止的单轮规划，可运行 `private_fresh_plan_repair.py --state "$STATE"`。入口核对原节点失败回执并绑定原有抓取，允许原牵头节点在封闭会话中修复一次格式。原始失败、修订结果和后续决策各自保留原生身份。回放与汇总查询以实际抓取回执确定读取次数。

### 固定样本读取覆盖

Software Recommendations 的零回答组与已采纳回答组可在观察导出时启用严格证据准入。归档父任务及其同伴的原始抓取后运行：

```sh
python -B "$integration/private_mission_observation.py" --state "$STATE" --require-fixed-sample --output "$EXPORT"
```

固定合同提供官方 `/questions/no-answers` 与 `/search/advanced?accepted=true` 索引，使用相同日期窗口、页面大小、第 1 页及创建时间倒序。检查器从牵头节点实际取得的两页完整原始 JSON 中读出问题编号，校验抓取 SHA、原始及最终 URL、所有查询参数和响应正文身份。导出的 `fixed_sample_coverage` 逐条列出问题正文以及连续回答分页的覆盖。零回答需要核对空回答页，含多页的回答需要全部页且数量与正文记录相符。全覆盖通过时退出码为 0。缺页或越界时仍输出结果并以 2 退出，归档损坏时核验报错。也可通过 `private_fixed_sample.py --state "$STATE"` 仅查看覆盖结果。

v8 会实际发送原生研究员选择的公开 GET；此模式在离线观察导出的证据准入阶段生效。研究员可保持自主停止，已读取的合规记录保留逐条标识。全覆盖只描述取得的资料范围；有关痛点、需求与放行的结论仍有各自证据和裁决。

同一批次可在单独目录补齐供后续使用的原始资料。传入已归档的父任务目录和新的快照目录。首次运行可用 `--collect` 开放补采，随后省略该选项即可离线重放。

```sh
python -B "$integration/private_sample_collect.py" --state "$STATE" --snapshot-dir "$SNAPSHOT" --collect
python -B "$integration/private_sample_collect.py" --state "$STATE" --snapshot-dir "$SNAPSHOT"
```

采集器从原生索引推导问题编号，复用合规、完整且 SHA 相符的响应，向官方 API 匿名 GET 缺失的正文或回答页。每页最多三个回答，每题最多八页，一份快照最多 32 次 GET；请求间隔至少一秒，遵守服务端 JSON `backoff`，长退避写入检查点供稍后恢复。重试与并发运行共用持久请求计数。每份原始响应存放在 `captures/<sha256>`，`requests.json` 记录采集尝试，`snapshot.json` 区分 `native_archive` 与 `deterministic_get`、记载时间和来源。只有完整、连续且答复数吻合才标记资料齐全。新快照仅作为后续来源材料。

在同样本的补证复核合同中，`snapshot_reassessment_v1` 绑定原状态目录 `original_state` 及 `private_snapshot_review.previous_stop` 从原父子账本计算的终态引用。搭配 `public_sample_snapshot`、`independent_stop_review_v1` 和 `summarize_planning_reads` 使用正式入口。规划与提案只读已经进入原生输入的完整快照，worker 在发出 HTTP 请求前执行零 GET 限额。提案可引用确切的问题正文或回答页 URL；控制器按冻结 SHA 校验原字节后交给独立准入。牵头节点可以自停，或把一个候选交给另一节点。账本在登记子任务前校验受派人和数量，首次执行与恢复共用此项检查。

首次规划和冷恢复都会从原 Mission 档案重算索引 URL、成员顺序、原生响应及回执摘要，并与补证快照相核对。迁移私有观察目录时，需要一并保留原任务、原停止复核、双方来源归档和补证目录。

启用 `summarize_planning_reads` 后，父汇总从原生回执提取规划者实际执行的请求数与 HTTP 状态。若规划曾做格式修订，仍读取原尝试的回执。若有外部采集器提供快照，`supplied_collector` 另列实际交给规划者的正文、完整回答列表、回答条数和文档数。一次真实的零 GET 规划可以使用完整的、事先取得的材料。[原生输入与终态](private-public-demand-observation.json)

新私有 Mission 可在首次冻结合同时指定 `"independent_browser_qa": true`，并为每个进入发布评审的候选额外预留一个同伴回合。开发者的浏览器检查通过后，另一节点读取冻结的工单和候选包中的 HTML，自选输入、边界和输出断言。运行时在离线 Chrome 执行这份计划，把候选摘要、独立回合及浏览器回执一起交给最终审查者。计划超限或断言失败会阻止发布前放行。旧合同按原约定重放。[独立浏览器检查](private_peer_browser.py)

独立 QA 通过后，项目结果中的 `independent_browser` 保留最终审查者看到的计划和浏览器回执。只读复核 `bundle_check(..., require_peer=True)` 从最终评审的原始输入取证，因此旧项目结果即使省略该字段也能复核。它核对非作者原生回合、候选字节、每组步骤、浏览器回执及截图；缺少所需材料的候选无法确认为私有就绪。[私有包复核](private_mission_portfolio.py)

若独立 QA 在放行之后复现了缺陷，受信控制端可向 `ReleaseGate.invalidate_for_qa` 提交候选身份和可核验的浏览器失败证据。查询当前可交付状态时需同时查原验收和后续作废事件。已开始的外部操作继续按原有身份对账，新操作受作废状态约束。[实机验收记录](../../2026-11-18-implementation-status.md#private-engineering-result)

新合同可启用 `"private_acceptance_coverage_v1": true` 并配置非作者浏览器 QA。规划、提案人和评审者收到同一份实际浏览器能力清单。提案人从真实需求中选取可验证的功能范围，在冻结工单的 `acceptance_conditions` 中逐项记录行为、浏览器输入样例及预期可见输出。若需求依赖真实账号、文件目录、服务工作线程、流媒体播放或跨设备同步，独立评审需要说明现有工具可以观察什么；依赖无法核查时可以 HOLD。准入原生投票写 PASS 但缺少可核查的条目时，父任务归档原票、缺项和阻塞原因。正式决定登记与研发启动都检查账本中的覆盖记录；独立门禁实例复用同一回合也要通过该检查。最终评审逐项引用另一节点设计并实际执行的断言。控制器核对样例输入、预期输出和回执，保存未覆盖的条件编号并阻止发布前放行。新评审还为每项提供可执行的动作与断言，例如工单样例 `input="qz", expected="QZ"` 对应 `{"op":"fill","value":"qz"}` 和 `{"op":"assert_value","value":"QZ"}`。同伴 QA 使用真实选择器执行这些操作，最终验收比对动作类型和字面值。完整句子本身也可以是合法数据。语句是实际输入还是说明由独立评审判断。新准入回合的 `assert_text` 见证可从 `value` 读取文字并规范为 `contains`。同时提供两个字段时，只有值相同才接受。浏览器实际执行仍使用 `contains`。若要求状态变化，评审要说明前后有什么可观察差异。已入账的旧规划、提案和评审继续按原输入摘要回放。[准入与覆盖校验](private_acceptance_coverage.py)

新合同可同时启用 `private_acceptance_coverage_v1` 和 `private_ordered_inputs_v1`。单个输入沿用 `input`。需要多次录入、点击或选择时，提案人在 `inputs` 顺序列出操作及字面值，可以用 `selector` 指定控件。独立准入在 `actions` 中复核整个序列。放行时，浏览器回执须在同一用例内按该顺序执行所有操作，保留重复操作，随后断言预期结果。对于排序，录入顺序应与预期结果不同，以便区分已排序和原样展示。[多步骤浏览器实测](test_private_ordered_inputs.py)

新合同可设置 `private_development_resubmit_v1: true`，并启用独立浏览器 QA。原批准工单的首个构建若有可核对的终态、供应商输出截断回执且没有完整工件，控制器封存该回执。原作者可用同一子任务的一个剩余额度重新提交完整工件，也可明确返回停止理由。工单、版本、证据与验收条件沿用原决定；再次截断会结束本轮。重新启动控制器时按原 attempt 恢复。成功的重交仍须经过浏览器和另一节点的独立验收。[截断重交回归](test_private_development_resubmit.py)

若同一子任务的原构建和一次研发修订在相同冒烟步骤均记录 `selector count 0`，可在单独目录启动只读原包的选择器复核。指定 `private_selector_preflight.py --source <原轮次目录> --child <子任务> --candidate <修订包摘要> --state <新目录> --protocol 2`。非作者独立决定是否纠正选择器，在同一 ZIP 的 HTML 上重跑整个原计划，再运行覆盖冻结工单的独立用例。新阶段单独记录 PASS 或 HOLD。若旧 V1 阶段仅因格式停止，V2 可用 `--reuse-plan <原 V1 目录>` 核对原生回执，逐项展开原有的 action/assertion 对，保留顺序与每个断言，只为最终非作者评审申请一个回合。加 `--audit-only` 可以无模型调用地核对原工件、回执和新裁决。[选择器复核](private_selector_preflight.py)

可在初始合同中配置本机私有签名渠道，自动将通过验收的静态 ZIP 入库，并保存版本、素材、签名与独立 QA 指针。渠道支持离线验签、冷重放、回滚与按版本检索反馈。[私有渠道与实测回执](private-release-channel.md)

### Replay browser evidence after a driver upgrade

The controller records each new browser driver digest in the Mission journal before executing the archived source at `browser-drivers/<sha256>.py`. It records the resulting receipt digest against that exact development attempt. Cold replay verifies the driver, artifact, prescribed steps, receipt and interaction evidence. Existing repair admissions use the original driver bytes. Keep the ledger, artifacts and browser-driver archive together.

Use the original state directory for read-only verification. This command prints the status and digests of each recorded development result. It never starts a browser or a model.

```sh
PYTHONPATH=../collaboration-runtime/src python3 -B \
  docs/research/kernel-slice-validation/integration/private_browser_replay.py \
  --state "$mission_state" --mission "$mission_id"
```

For older runs, an admitted release-review payload or an admitted browser-failure repair can bind the receipt to its build. The two historical driver files in `browser-driver-history/` are addressed by their full SHA-256. A cached receipt, standalone export or a matching driver digest alone cannot establish a historical result. The verifier labels an older result without an independent receipt pin `legacy/unanchored`. Any later browser execution belongs in a separate evidence directory and does not revise that historical status.

<a id="private-correction"></a>
### 继续已被独立审核 HOLD 的私有候选

新阶段授权文件给出新的 `mission`、父阶段的 `contract_sha256`，以及 `parent` 下的 `mission`、`package_sha256`、`ledger_sha256` 和 `hold_native_id`。入口从原始账本核对这些引用，只向原作者和独立评审者分配有界回合。现有回放支持此次 Base64 实验归档的冻结用例和边界证明格式。运行和 QA 的状态路径应分别设在私有用户目录下长期保存；核验当前判定时还需读取原权威账本，检查是否出现更新或作废记录。

```sh
PYTHONPATH=../collaboration-runtime/src python3 -B \
  docs/research/kernel-slice-validation/integration/private_correction_stage.py \
  --authorization "$AUTHORIZATION" --archive "$PARENT_ARCHIVE" --state "$STATE" --through release
```

新阶段可在授权文件中提供 `qa_followup`，其中 `scope` 为 `peer_expectation_review`、`slots` 为 2、`state` 为独立的绝对路径。控制器在首次派工前将授权摘要写入账本。只有一个原生测试预期与独立参考计算冲突、实测与参考一致且其余放行条件满足时，入口才可派发只读预检。目前实现的参考计算是工单指定的 Latin-1 字节到 Base64 的转换。QA 作者须提交确切的修改位置及依据，然后重跑全部交互和冻结回归。专项 PASS 的权力范围仅为私有预检。[自动派发入口](private_correction_followup.py) · [独立预检](private_peer_preflight.py)

### 中断恢复、尝试额度和供应商费用

用原配置和原状态目录重启 `private_mission.py`。提交过的 Attempt 沿原节点、原会话和输入查询回执。从接单节点返回提案、模型服务已接收开发请求、构建后等待同伴 QA 三处终止控制进程，再从新进程打开同一 SQLite，隔离验收均完成一次构建和一次子结果回传。该故障验收使用落盘的模拟节点回执与本机离线 Chrome。[跨进程验收](test_private_cross_stage_recovery.py)

普通子 Mission 的尝试预留已经全数占用、各 Attempt 都有可核验的原生终态时，运行器把 `release_blocked=budget_exhausted` 和实际研发数回传给父任务。父任务使用自己的剩余额度汇总。若父汇总额度也耗尽，结果通过 `parent_exit.reason=budget_exhausted` 记录。存在未决执行时需继续查询原回执。此处 `slots` 的单位是原生尝试次数。

只读导出器可核对与此 Mission 对应的供应商净计费明细。将提供方的逐请求明细整理成 UTF-8 CSV，表头依次为 `provider,provider_response_id,currency,amount`，每行对应一条模型响应的净账单金额。保留供应商原始明细供核查。响应标识缺失、重复归属或账单覆盖不全时，导出结果列出已匹配小计，并将总金额保留为未知。不同货币分别合计。没有逐响应账单时，导出仍报告 token 和可匹配请求数量。[对账校验](private_provider_statement.py)

```sh
python -B "$integration/private_mission_observation.py" --state "$STATE" --statement "$STATEMENT" --output "$EXPORT"
```

若使用带编号渠道的群合同，提案者引用了父规划确实取得的原始 URL，而自己的原生回执缺少这些读取，常规入口会在子任务剩余额度内为原提案者登记一次独立补查。补查绑定旧提案、分工、父来源和冻结 criteria。提案者用编号重新取得自己缺少的确切 URL，并自行调整可执行的验收示例或返回停止理由；非作者的独立研发准入仍单独执行。缺页、超出来源范围或擅改准入 criteria 时，补查结果以 `unverified_proposer_sources` 留档。重放从旧提案与修订各自的原始输入及回执恢复。[来源绑定](private_proposer_recheck.py) · [冷恢复验收](test_private_proposer_recheck.py)

新群目标可在首次合同中启用 `group_source_supplement_v1: true`，搭配编号公开索引、父来源交接、原生独立停止复核及有界续轮使用。提案者在原预算内最多补查一次。可补查的地址来自本轮父节点已核验的原文、同域公开索引投影中列出的精确记录链接，或同一群目标的先前轮次实际读取成功的原文。提案者亲自读取引用资料后可修订工单或说明停止理由。新工单仍须交给另一节点独立评审。缺少出处的引用以 `unverified_proposer_sources` 结清。

牵头者可以在首轮返回空分工、停止整个目标的明确意见和依据。若同伴独立维持停止，且本目标该轮有成功读取或访问失败的回执，控制器即可把结论交回原 Mission，节省剩余调查额度。未取得正文时只能据实说明访问限制。原生回执、双方理由和回合链均可离线核查。[正常入口与重放用例](test_private_group_source_supplement.py)
