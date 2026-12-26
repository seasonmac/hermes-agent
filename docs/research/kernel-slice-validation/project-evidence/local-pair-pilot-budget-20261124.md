# 同机双 Hermes Mission 的试验额度与验收

适用于普通飞书 Mission 插件 `263f8a61`、独立控制器 `c7ffb979` 和 Mac 上现有的 `default`、`reverse-engineering` 两个 profile。涉及的 Hermes Agent 和 Gateway 限制核对代码基线为 `eb57ec50318eab4f3903fc362254d3b8f794a054`。2026-11-24 冷建控制器 96 个文件，核对插件封存摘要，并在临时目录和内存 HTTP 上完成 6 文件、34 项验证。实际飞书发送、模型调用、生产配置写入和服务启停均为零。 [插件源锁](../reproducibility/mac-pair/263f8a61/source-lock.json) · [控制器源锁](../reproducibility/releases/c7ffb979/source-lock.json) · [同机路由证据](local-pair-mission-route-20261124.md)

## 能限制的范围

| 层级 | 已核对行为 | 可用于试验的范围 |
| --- | --- | --- |
| 独立控制器账本 | `budget=4, reserve=1` 为每个 Mission 设四个预约。对应使用原单位的 `budget=20000, reserve=5000`。终态入口 `Bridge.result` 不传用量，`Kernel._budget` 继续保留未覆盖额度。 | 四个启动机会覆盖初始规划、同伴确认、履约和原规划续跑。模型也可选择直接回复或合规停止。新合同 `budget=3, reserve=1` 接到同伴确认后的负向对照为仅余 1、至少需 2，控制器不生成该确认投影。新合同是隔离账本操作。 [预约回归](../integration/test_mac_pair_pilot_budget.py) · [完整四步](../../../../tests/plugins/test_mission_local_pair_controller.py) |
| Gateway 的工具与循环 | `platform_toolsets.feishu` 是该 profile 的飞书工具集合同，`[]` 会阻止默认 MCP 合并，少量指定工具还须用 `no_mcp` 或独立核对最终工具面。普通 `channel_overrides` 仅有模型、供应商、system prompt、静默策略。bot 循环护栏按承载 profile、平台、群记录事件，并非每个话题、Mission 或模型请求。插件先取得控制器预约，再由 Gateway 执行常规 bot 护栏。 | 沿用有效护栏。对共享的两个现有 profile 调整 Feishu 工具集或 bot 参数会覆盖各自该范围的其他对话。配置及最终 `tools[]` 需要在真正隔离的执行或 provider 边界核验。 [工具解析](../../../../hermes_cli/tools_config.py#L572) · [房间配置字段](../../../../gateway/config.py#L400) · [入站顺序](../../../../gateway/run_inbound.py#L220) · [护栏范围](../../../../gateway/authz_mixin.py#L807) |
| Hermes 模型控制 | `agent.max_turns` 限制每轮主迭代。异常恢复和重试可以在迭代内调用供应商，迭代耗尽可另发摘要，摘要为空还可再试一次。普通 Chat Completions 摘要沿用工具定义。`context_length` 用于上下文管理，每次输出字段只约束该请求的生成。 | 可缩小常规运行规模。真正的总输入加输出上限仍要覆盖每次最终请求、所有重试、备用路由、工具结果和辅助模型。 [运行器](../../../../gateway/run_turn_runner.py#L1366) · [异常恢复循环](../../../../agent/conversation_loop.py#L1583) · [迭代后摘要](../../../../agent/turn_finalizer.py#L131) · [摘要请求](../../../../agent/chat_completion_helpers.py#L2235) |
| C4 专用模型守卫 | 本机实际 Agent 的内存 HTTP 回归只允许一次 POST。守卫在发送前按可信输入上界扣减额度并设置输出上限。它拒绝工具、额外请求和重定向。 | 可复用计数、预约和原生回执的设计。直接套到普通飞书 Mission 会拒绝多回合和工具交互。现场仍需确切模型的计数器、供应商输出字段及推理计量验证。 [C4 HTTP 合同](c4-native-router.md#最终请求预算限制) · [实际 Agent 回归](../integration/test_c4_advisory_actual_wire.py) |

普通 `AIAgent` 的内存 HTTP 对照设主迭代上限为 1、每次生成上限为 64。夹具供应商在主迭代提出一个待办工具调用。真实 Agent 执行后又发出摘要请求，带同一工具定义和新增工具结果，两个请求都各有 64 的输出上限。回合返回的主迭代 `api_calls` 仍为 1，HTTP 边界共收到两次 POST。 [出站边界回归](../integration/test_mac_pair_pilot_budget.py#L89)

## 额度判断

两个现有 profile 各有一次普通原生 @ 的实测。`default` 为 15,263 输入、517 输出，合计 15,780。`reverse-engineering` 为 12,875 输入（含 1,024 缓存读）和 115 输出，合计 12,990。合计 28,770，两个输入各自超过 5,000。把同样两次单请求用量各算两遍，四次是 57,540 tokens 的量级参考。命名空间、Mission 提示、同会话续跑、工具结果和重试会改变用量。旧续跑的 5,000 仍是原账本预约。完整公开需求研究及交付的历史量级见原审计。 [双向实测](local-two-hermes-feishu-smoke-20261124.json) · [历史统计及单位](two-hermes-token-budget-audit-20261124.md)

对普通业务工具保持全开启的同机 Mission，现有线路无法保证试验总 tokens 硬上限。若必须按 tokens 硬限制，需要覆盖两边全部模型出站的专用路由。每次按冻结模型和最终发送内容做可信计数，为输入和完整生成（含推理）原子预约，共享剩余额度不足时发送前拒绝。重试也须预约，未知用量保留原预约，按供应商唯一请求账单对账。辅助路由和工具可能拥有另一套凭据，须一并纳管，或在试验隔离环境禁用。鉴权按实际试验执行归属，普通对话不能消耗同一试验配额。计数、拒绝、并发、失败后覆盖不明及回读都须有可测试凭据。 [C4 回执合同](c4-native-router.md#控制器派发与冷恢复)

若只要求现金硬上限，可用两端共用、专供此试验且已核实会在规定余额内拒绝新增或并发请求的供应商项目。由账户属主先确认实际计费、覆盖所有路由和工具以及可能的超额条款。某些用量看板或事后告警只能提供观察。若接受一次**监测试验**，授权中应明确一个原始话题与根消息、允许的工具范围、确切模型和费率、复核阈值以及在途超出阈值的处理。57,540 可作为商量阈值的参考。需要承诺有限最高费用时，仍须有可信的供应商拒绝机制或专用出站预算守卫。旧额度、现有订阅或历史模型名都不足以推算本轮实付。

## 一次真实试验的凭据

1. **启用前。** 冻结两个 App、两个 profile、已存在的独立原生话题、原操作者、唯一 Mission ID 与获准目标。保存独立回环端口、四预约合同、两套新 journal、启用插件和运行版本摘要。核对有效静默与流模式、话题会话隔离、当前工作无未处置积压，以及专用模型路由和计费保护。候选按 App、群和命名空间识别入站，现场只授权发出一次该话题中的真人原始目标。原控制器按每个新 Mission 分别给额度，操作者需要防止第二个不同 Mission ID 消耗另一份额度。 [配置和话题路由](../integration/mission_feishu_gateway/README.md#two-profiles-on-one-mac)
2. **渠道。** 现用两个 App 已分别用封存候选的 `GetMessage` 核对上次普通 @ 的准确发件 App、消息 ID 和同一 `season` 群。已有普通 @ 试验的 `ListMessage` 返回 `230027`，尚未取得独立平台回复 ID。真实试验仍须核对该次原生话题、发件主体验证、接收方回读、消息 ID、锚点、稳定 UUID 和重试凭据。以一个真人原始触发开始，完成后从平台回读一次可见原回复。 [收到即核验原作者](../integration/mission_feishu_gateway/__init__.py#L178) · [双边精确原件读回](local-pair-feishu-exact-message-preflight-20261124.json)
3. **执行及用量。** 把控制器 attempt、原生触发、profile、Gateway session/turn、两端插件 journal 与供应商请求关联。同伴会话与牵头不同，原规划和续跑的牵头会话一致。记录模型、唯一供应商请求或响应 ID、输入缓存拆分、输出和已包含在输出中的推理、结束原因、计费状态。总结或重试也单独归属。若只有 Gateway 累计快照，每个新会话只取最终累计一次，用 `prompt_tokens + completion_tokens`，标注供应商覆盖仍待确认。出现未确认请求或阈值触发时，暂停新的出站预约，保留原回执，按原引用冷对账。 [Gateway 用量口径](../../../../gateway/session_usage.py#L208) · [私有回合对账先例](../integration/private_mission_observation.py#L88)
4. **结算。** 真人发出目标后，两个 Hermes 自行作出规划、接单、履约及终结决策。记录实际分支、原回复内容、预算或证据不足时的终止原因，以及人工重驱次数。若只完成本机 Mission 路由试验，验收范围止于该次真实话题和原生回执。E3 继续要求台账中两个独立现场正向成品和非作者验收。 [正式 E3 台账](../../../superpowers/plans/2026-11-22-hermes-autonomous-delivery.md)
