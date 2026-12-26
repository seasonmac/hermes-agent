# 同机双 profile 的普通 Mission 路由

## 实机只读核对

- 生产 `mission-feishu-gateway` 只有一份有效的 `gateway.json`，位于 `default` profile。已安装插件为 `af7a9224dbf694e575f454a787aab75b6d1155dae46a159694d1be5b2d3a8c33`。其 App、群、bearer 和 peer mention 与旧控制器 Mac 节点匹配。`reverse-engineering` 的插件目录为空，其 App 与 `default` 不同，且缺席旧控制器名册。两者在 `season` 群的真实普通 @ 双向送达已有独立凭据。 [同机飞书凭据](local-two-hermes-feishu-smoke-20261124.json)
- launchd 配方仍指向 `c7ffb979` 的私有服务及原回环端口 `28741`。原账本是 v5，名册为 `mac` 和 `ubuntu`。控制器将接收 App、群、伙伴和操作者写入 SQLite 单例绑定，当前账本无法直接更换名册。原续跑依然等待同一原生尝试的终态及费用凭据，5,000 单位预约沿用原记录。 [控制器读回](e3-assigned-next-readiness/site-mac-postboot-readiness-20261124.json) · [原尝试](e3-assigned-next-readiness/legacy-claim-route-transcript-fallback-20261124.json)
- 已安装的旧插件会在群过滤前检查所有飞书入站对应的原发送待办。因此，独立私群可以隔开 Mission 准入，仍可能唤醒旧插件已有的待投递项。原网关 SQLite 的只读快照显示待登记结果、待执行接受回执、待登记发件各为零，当时没有 WAL 文件。实际启用前须重新核对。此处三个计数来自网关 journal，控制器的原尝试仍按其独立凭据结算。

## 隔离验证

先从封存源包冷建 `c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f`，运行普通 `Bridge` 的真实回环 HTTP 和新 v5 SQLite。初版用例 SHA-256 为 `336e5b02b2ff48f5c2417b24f0111a79f57b77ea22a8abd11ef9f140a9e75d7a`，两套临时 profile 各加载 `48eefdec6cb2882154d18d0de3404c0b446818984f15cc275f251c16cbf06980`。标准运行器专项通过 1 项，错误 bearer 返回 HTTP 403，错误接收 App 被拦截。

初版以操作者原生格式启动，四条模拟投影均有发件与收件记录，五条 SDK 类型入站分别重放，重开网关 journal 并重复排空维持原计数。初版会话 ID 由夹具提供。

加入 profile 守卫后的验证使用插件 `9ae2fef740f225289b5f1610951f1a8af3f9b53c787c5979a376fc1019349c19` 和用例 `aa4ba76337d1d0dac4bc732679e917882eb813cb6435dfb3b4dc24ac3ac6754f`。标准运行器联合两个测试文件，38 项通过。启动由 `reverse-engineering` 代发控制器准备的投影。该投影重复请求复用原模拟 ACK。之后规划请求、同伴接受、同伴履约、原规划继续分别使用四个已结算尝试。五条带唯一 UUID 的投影都能对应控制器发件确认和接收记录，逐条重复送入原 SDK 类型回调并重开各自 journal 后仍是五条模拟发送。控制器将后续规划绑定到最初规划 attempt，Gateway `SessionStore` 为原规划和后续规划选择了同一实际生成的临时 session，为同伴两个回合选择了另一个临时 session。命名 profile 自身的输出配置与自己的凭据通过 Gateway 入站钩子、原请求构建器及 SDK 夹具核对。飞书 SDK I/O、模型输出和回合 ID 由夹具提供。 [控制器封存源锁](../reproducibility/releases/c7ffb979/source-lock.json) · [隔离用例](../../../../tests/plugins/test_mission_local_pair_controller.py)

普通群会话默认按发件人隔离。测试证实，操作者直接发的启动消息与同伴 bot 的回传会得到不同会话键。由同伴代发准备好的启动投影让启动和回传共享该收件 App 所见的发件人身份。旧现场普通 Mission 的 `start` 投影和相同的 planner session 提供独立佐证。 [群会话键](../../../../gateway/session.py#L722) · [原现场回执](../integration/season-feishu-directed-live-result.json)

独立复查后恢复了单 profile Gateway 的既有待发重试行为。其他房间的普通飞书事件可唤醒已保存的出站 ACK，仍沿用原投影和原消息。多 profile 保留接收 App、群、传输和运行归属门禁。确切候选 `31855dd1952a20a040a96eeadb1cd93e804a0fd815ca2659f4fdc02af75185f5` 由主 Agent 联验，7 文件共 145 项通过，含上述双 profile 完整路由、单 profile 兼容回归、Gateway 路由权限和输出配置、封存 Ubuntu 发送端加载与激活。 [当前实现](../integration/mission_feishu_gateway/__init__.py#L689) · [单 profile 回归](../../../../tests/plugins/test_mission_feishu_gateway.py#L282) · [Ubuntu 原件归档](../reproducibility/ubuntu-sender/48eefdec/source-lock.json)

## 现场启用的依赖

- 双向普通 Mission 可复用现有网关实例及两个 App。在新的获准私群，为默认 profile 加挂独立插件标识和配置，为命名 profile 装入同版插件，并通过配置各自的 App、native mention 和群绑定接入独立回环控制器、账本和 journals。现有 Gateway 提供按已托管 home 重载插件的控制入口。旧插件在原 App 和群内会识别 `[Mission ...]` 与 `[MissionBridge ...]`，同群增加第二套默认插件会重叠。候选接入需明确获准的私群、成员及操作者，独立端口和身份，核对当前运行版的定向重载及两边实际插件加载，再验收一次真实原帖和各自原生会话。 [生产设置合同](../integration/mission_feishu_gateway/README.md) · [按 profile 重载](../../../../gateway/run_plugin_rewire.py#L82)
- 私有产品队列还可由命名 profile 的单一飞书入口收件，再由新控制器调两个独立 worker。该方案需要每个 worker 显式固定各自模型 profile 和独立状态目录。原 worker 接受 `--profile`，既有 `Route` 当前仅传 `--repo` 和 `--state`。私有 Mission 的合同成员固定为 `mac` 和 `ubuntu`。这条路径需要另行验证 worker 身份和非作者验收，正式 E3 的双窗实机交付继续按原台账结算。 [私有队列入口](../integration/private_feishu_service.py#L372) · [worker 调用](../integration/private_mission_transport.py#L156) · [worker 参数](../integration/native_mission_worker.py#L1131)

## 同群分流与真人话题的后续验证

- 候选 `263f8a61` 与封存原插件在同一 App 和房间共载。`[Mission:season-pair …]` 和 `[MissionBridge:season-pair …]` 只在飞书传输层变换，控制器仍收标准格式。只有旧插件处于加载状态、且其属主私有配置的 App 和群都匹配才交给旧插件。新 journal 固定标记，改标记和移除标记均拒绝。出站唤醒异常时受控帧停在入口，普通对话仍可继续。 [候选及独立清单](../reproducibility/mac-pair/263f8a61/source-lock.json) · [同群回归](../../../../tests/plugins/test_mission_feishu_wire_namespace.py)
- 新标记的真人目标在已有原生飞书话题内启动。Gateway `SessionStore` 为初始规划和同伴回复后的续跑选择同一个会话。期间保留真人身份和各 bot 的原生身份。同伴使用另一会话。四条投影沿各自真实形状回执中的话题、锚点及 UUID，已受理但丢确认后仍按同一 UUID 和锚点核对。顶层普通群会话继续按发件人区分。话题所在 Gateway 会话过期、重置或迁移后的精确恢复仍待验证。 [复验用例](../../../../tests/plugins/test_mission_local_pair_controller.py#L242) · [飞书话题标识](https://open.feishu.cn/document/server-docs/im-v1/message/intro)
- 主 Agent 用标准运行器核对确切候选，9 个文件共 166 项通过。飞书和模型 I/O 使用夹具，正式双机与现场工作各按原凭据验收。同机下一轮需要一个独立于旧 Mission 的原生话题、获准的两个 profile 加载操作、独立控制器和试验预算。 [同机操作合同](../integration/mission_feishu_gateway/README.md#two-profiles-on-one-mac) · [私有 worker 预检](local-pair-private-worker-preflight-20261124.md)

## 现用版本、精确读回与撤回

- 将封存候选 `263f8a61` 的源文件装入 `eb57ec50318eab4f3903fc362254d3b8f794a054` 的干净临时源码树。重叠路由夹具使用 Mac 实际已安装的旧插件 `af7a9224dbf694e575f454a787aab75b6d1155dae46a159694d1be5b2d3a8c33` 的源与清单，双 profile 回路夹具冷建 `c7ffb979`。标准运行器 3 个文件、56 项通过。此处核对的是现用源码版本的兼容性，真实 Gateway 插件重载仍须在获准启用时读回。 [候选源锁](../reproducibility/mac-pair/263f8a61/source-lock.json) · [现用 Gateway 版本读回](c3a-existing-owner-version-readonly-20261124.json)
- 两个接收 profile 分别调用封存候选真正使用的 `GetMessage`，按上次测试消息 ID 回读，均验证原发件 App 和同一 `season` 群。两条都是既有顶层普通 @，该次读回证明现有账号可查单条同伴消息。真正的话题回复和最终用户可见结论仍需本次试验原件。 [精确原件读回](local-pair-feishu-exact-message-preflight-20261124.json)
- 在同一临时源码树另做 1 项撤回回归。卸载独立试验插件的注册后，旧插件仍可接受自己的标准 Mission。迟到的试验帧此时会走 Gateway 普通处理，实际撤回应先停止该话题的新请求，核对原尝试、两个 journal 和发送 ACK，再移除试验插件的注册。原 controller、旧插件文件和旧 journal 沿用各自持有状态。 [撤回回归](../../../../tests/plugins/test_mission_feishu_wire_namespace.py#L164)
- 正式加载前固定批准的独立话题、操作者与唯一 Mission ID。加载两份同版本的独立插件，核对两个 profile、旧路由、并行回环控制器与各自 journal。一次试验四个派工预约可以覆盖完整回路。实际费用授权仍需独立决定。普通模型的一次主迭代在隔离请求观测中可另发总结请求，因此四个预约和各次输出上限无法作为总量硬上限。 [试验额度与现场回执](local-pair-pilot-budget-20261124.md) · [顶层原因及边界](local-pair-top-level-session-fence-20261124.md)

本轮新增飞书发送、模型调用、现场配置写入、服务重启和 E3 合格交付均为零。
