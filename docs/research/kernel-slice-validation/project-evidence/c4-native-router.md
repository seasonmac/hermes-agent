# C4 本地原生 Router 接缝

本地入口消费 `RequestRouting` 已登记的 advisory Attempt，核对原请求人、Mission、Collaboration、原始执行、正文、候选成员、输入摘要和固定额度。移交前再次核对原协作版本、请求截止、当前候选范围及取消状态。临时台账冻结专用节点、authority、会话、提交主体、运行策略摘要与 token 上限。既有运行器只领取一次，持久移交记录落账后才调用配置的专用端口。移交前发生关闭时，无原生提交或查询。[入口](../integration/c4_native_router.py) · [原路由合同](../integration/request_routing.py)

适配器复用 `HermesAdapter`。已知原生 ID 和提交确认丢失均使用 `prompt.lookup_receipt`，绑定原会话、原 Attempt ID、原提交主体和输入摘要。回执另核对 profile、会话及已有原生 ID。领取后缺少本地移交事实时保留未知执行。回执冲突、工具活动（包含旧版 `function_call` / `function_calls` 元数据）、候选人越界或缺少可核对用量时保留未知状态和预留。合格终态写入限定的建议对象和已核对的部分用量。原请求人经现有 `apply_recommendation` 独立授权原文消息。

到达原请求截止时，派发或对账入口可在同一 SQLite 事务中处置仍待领取且无移交的原 Attempt。事务核对原授权、协作版本、当前来源和已冻结路由（若有），只释放该 Attempt 的预留并登记 `submitted=false`。已领取的原 Attempt 继续按原回执查询。精确绑定且超出上限的测量用量按原生用量 ID 记账一次，建议永久留在未知态。若用量重叠或 SQLite 整数总和无法安全表示，在同一事务记录确切测量及原因，并调用现有 Mission 暂停机制阻止新承诺，等待操作员对账。

## 本机复核

联合运行 16 个文件，146 项测试通过，其中 21 项为 Router 入口用例。提交夹具写入隔离的真实 Hermes 会话 SQLite。恢复经实际 `AuthorityConnection`、`prompt.lookup_receipt` 和 `SessionDB` 查询。同一建议执行只有一次原生登记，不恢复会话，不增加订阅。丢失确认和已知 ID 两路均按精确原输入查询。关闭发生在移交之前时提交和查询均为零。关闭后仍可对账已移交的执行。到期测试在 109 时保留全部 19 个 token，110 时仅释放 Router 预留的 12 个 token，保留另两笔共 7 个 token。独立用例核对超额原回执的 47 个 token 只记一次、矛盾的低用量回执无法解除拦截、冒用 ID 的超额回执无法记账或暂停，以及不可表示汇总的精确证据与暂停。模型结果和用量来自测试夹具。[Router 测试](../integration/test_c4_native_router.py) · [C3a 回归](../../../../tests/gateway/test_prompt_lookup_receipt.py)

| 文件 | SHA-256 |
| --- | --- |
| `c4_native_router.py` | `d06c666ccd9d8adc3bc19b27132c475ed4b607c2fbc1d8b4043f258d0143252b` |
| `test_c4_native_router.py` | `79bfdbfc5068bff22a7ba0d33b3436c31417e4231c76a3a94a7cfadcbde5f073` |
| `request_routing.py` | `c71cb7c52faf9d07eda1bca30973ff65c94a883f3f44e0b2ac41842334187556` |
| `session_admission_lookup.py` | `5ff2b50a1a1d60f5b8cfb1acf1b55ab5fb9516a1086f1eb9e87c2bfa47dabb56` |
| 本地运行时 `native.py` | `2593f7a434eb79c1a633474b08738668390790b7f5c3a054e669c97e9b0ad52f` |
| 本地运行时 `runner.py` | `9825d09dc0094751d62db04026a72d3638c0989b4433037a7e3778863aaf39a9` |

现场需要获准的专用认证端口，实际强制禁用工具及外发能力，并在执行端按冻结策略限制总 token。普通 Gateway 提交接口无法单独提供这两个保证。还需获准的同版双节点部署、真实原声明确认以及用量对账。此次无网络、生产配置、真实模型调用或消息发送。[现场验收条件](c4-field-readiness.md)

复核已使用的封闭 worker 后确认，冻结 `worker_limits.max_turns=1` 可将这类隔离回合限制为一次。现有守卫检查最终 HTTP 请求中的模型、格式和输出上限，供应商回执可提供事后用量。专用 Router 仍缺按确定模型和最终渲染配置核算输入 token 的可信计数入口。接入时须在派发前用该计数扣除输入额度，再设置剩余输出上限。当前环境没有已验证的专用账户、模型和计数绑定。[封闭 worker](../integration/native_generation_worker.py) · [请求守卫](../integration/native_mission_worker.py)

## 最终请求预算限制

准备入口绑定确切 HTTPS 路径、模型、渲染配置、计数器源码和允许额度。只接受非流式、单结果、纯文本的 JSON 请求，推理参数须与独立批准的值一致。可信计数器接收最终模型输入的规范字节。输出上限取请求值与剩余额度的较小值。启用前要核实供应商把推理用量计入同一输出上限，并确认输出上限字段不改变模型输入的计数。[准备入口](../integration/c4_advisory_wire.py)

专用 HTTP 边界只接受一次确切 POST。安装后的派发按原样发送封存字节，任何非预期路径、重试或重定向都被拒绝。原派发边界先持久保存预算见证。收到响应时先保存 HTTP 状态，再独立保留报告用量和响应编号。正文截断会留下 HTTP 回执，响应格式错误会保留已报告的费用。报告用量超出批准上限，或响应附带工具、旧式函数指令时，保留已收到的证据并拒绝采用建议。5 个文件、118 项本机回归通过。[HTTP 边界](../integration/c4_advisory_boundary.py) · [版本与回执](c4-advisory-wire-boundary-20261124.json)

## 专用 worker 与原始回执

`c4_advisory_worker.py` 通过标准输入接收原请求。由可信调用方传入独立封存的 `hermes-c4-advisory-worker-authority-v1` 授权文件路径和摘要。授权固定请求摘要、节点、UTC 到期、原 worker、专用 profile 和凭据文件、计数器、边界源码、适用模型、最终地址、允许地址和 token 上限。专用入口在模型初始化前锁住进程和网络操作，封闭执行只允许一轮、零读取，并保存原派发标记和原始结果。`--query-only` 按原身份冷读回执，无需重新派发或载入已移除的凭据。[worker 入口](../integration/c4_advisory_worker.py) · [独立进程测试](../integration/test_c4_advisory_worker.py)

本机用真实 Hermes Agent 和内存 HTTP 发现，通用 Chat Completions 线路会在 GLM‑5.2 的显式思考开关之外加入默认 `reasoning_effort`，并选用 `max_tokens`。专用入口抑制通用参数和内部恢复循环，保持明确批准的思考参数。本地复验只发出一次符合预算的夹具请求，完成原回合。联合 7 文件、127 项通过。生产仍需专用账户、可信计数和供应商限额证明、操作系统隔离，以及控制器按原请求对账的接入。[真实 Agent 隔离回归](../integration/test_c4_advisory_actual_wire.py) · [版本与验证范围](c4-sealed-advisory-worker-20261124.json)

## 控制器派发与冷恢复

可信控制器为获准 C4 路由构造 `AdvisoryWorkerTransport`，把独立保管的授权和入口摘要传入现有 `dispatch_advisory` 和 `reconcile_advisory`。派发在普通 v6 台账核对原主体、原请求、输入摘要、封存策略、期限和额度，先保存本地受理再调用专用进程。受理号和 worker 的实际回合 ID 分别保存。本地受理号只对应实际本机台账。重复派发保留原受理，冷恢复只运行原请求的 `--query-only`，读取和封存实际原始回执。[控制器端口](../integration/c4_advisory_transport.py) · [原生回执核对](../integration/c4_advisory_receipt.py)

控制器只在原任务身份、单轮封闭终态、精确回复和用量见证都吻合时接收建议。已保管的原回合 ID、供应商响应编号、用量和终态互相绑定，后续矛盾读回不能覆盖它们。若结果未知而原回执已证实超额用量，按原受理登记一次；超过数据库可表示范围时保留原数字并暂停新承诺。发送原消息仍由原请求人另行走已有确认入口。[超额和原身份测试](../integration/test_c4_native_router.py) · [完整本机流程](../integration/test_c4_advisory_transport_end_to_end.py)

原请求期限约束 worker 的授权截止。原查询明确缺失或无输出时，控制器重新校验同一受理的封存回执。部分输出、格式错乱、冲突或本机授权文件无法核验时保留未结状态。联合 10 个文件、184 项通过，包含原确认丢失和原查询不可用后的实机子进程回放。测试使用替身供应商，现场仍待确切双机路由、不可变执行文件、主机隔离和生产额度验证。[独立回执和联合验收](c4-controller-cold-integration-20261124.json)

C4 独立发行树 `18391148` 已归档。用干净环境复建 35 个文件，在拒绝入站、出站和开发工作区读取的环境下验证从包内派发和冷恢复。包内来源观察器及普通 v5 台账迁移已另行复验。实际启用继续需要独立提供 Hermes Core、生产账户与计数器和现场网络规则。[源码发行包](../reproducibility/c4-release/README.md) · [复建后的验收证据](../reproducibility/c4-release/local-integration-proof.json)
