# C4 飞书入口与部署前置条件

核对范围为已封存的 season 控制器 `8bd05353353f4180ea80e75de390cf335d21230390a058616f5c2af7d4b9b675`、独立运行时当前候选，以及本地 C4 合同。旧控制器从 92 个锁定源码文件复建。回归使用临时 SQLite、回环 HTTP 和专用测试身份。[复建封条](../reproducibility/releases/8bd05353/rebuild-proof.json) · [入口边界探针](../integration/test_c4_field_boundary.py) · [C4 本地验证](c4-local-collaboration.md)

Hermes 标准测试入口运行 5 个文件，共 54 项通过。其中 4 项从封存控制器启动真实本机 HTTP 或独立 Python 进程，覆盖认证拒绝且 SQL 无变更、原事务直达、私有群工作隔离和旧版本回退限制。探针 SHA-256 为 `30f1be53ee3c5a61f1c78550f633bfe72b44a34a40889b7395811151a9a1e971`。

## 已具备的认证与事务边界

- Gateway `GatewayBridge.ingress` 从原生 Feishu SDK 事件确认接收 app、群和消息 ID，从原生 mention 表确认实际被提及者。机器人路径还通过接收 app 查回原消息，绑定规范作者 app ID；控制器重核发送投影 ACK、消息 ID、正文、发收端及回调 nonce。控制器 HTTP Bearer 凭据只认证注册节点，普通人类启动另查当前 receiving node 的 `operator_ids`。一次性私有目标授权在接受同一目标时消耗。后续操作权限需要独立的授权记录。[Gateway 插件](../integration/mission_feishu_gateway/__init__.py) · [既有认证合同](../integration/mission_feishu_gateway/README.md)
- `Bridge.result` 在同一写事务匹配认证节点、群、`attempt_id` 和原 `trigger_message_id`，保留终态指纹。它在 `kernel.accept` 之后、`kernel.finish` 之前按固定 `self.peer` 寻址。这一位置可通过 `Bridge._transaction_kernel` 复用现有 RequestRouting 的确定性分支。测试在旧控制器的真实 `result` 内替换本地调用，确认原消息和投影各留一份、重放取原回执、Router 零预约。当前固定同伴分支已经具备该直达行为。[直达等价探针](../integration/test_c4_field_boundary.py)
- 旧 API 的操作为 `inbound`、`result`、`fulfill`、`project`、`outbox` 和 `held`。原始 `request` 完成时会同步冻结发送 Attempt 并转入等待，C4 `apply_recommendation` 在该 Attempt 已终态后拒绝受理。新增模糊路由若复用一般请求语义，需要专用的持久等待与恢复点，绑定原始 Attempt、请求、正文摘要、受理主体和额度，不能在回调后直接重开原 Attempt。[模糊路由实现](../integration/request_routing.py) · [入口边界探针](../integration/test_c4_field_boundary.py)
- `PrivateBridge.inbound` 在原群入站事务登记 `private_group_jobs` 和私有目录，返回 `private_queued` 并抑制普通规划。原群 Attempt 负责聚合出站，实际工作由私有目录内的独立 SQLite 和预约执行。普通 `/v1/result` 对这类 Attempt 拒绝 `private_native_result_required`。其私有控制器从冻结任务、原工作绑定和已验证的工作节点回执生成聚合结论。两套 Mission 的标识、额度和工作责任分别核对。[私有入口](../integration/private_feishu_service.py) · [私有执行](../integration/private_mission.py)

## 候选接入所需工作

| 能力 | 接入前置条件 |
|---|---|
| 交接 | 圈定普通协作中的 Workflow 路径，由 `Workflow.install_from_planning` 生成基于原 verified 规划的工作合同。现有固定对话和私有群聚合都未向 `WorkHandoff` 注册可交接计划。新增具名单次命令和接任者确认，权限来自可信配置或具名授权，分别绑定 Mission、Collaboration、Step revision、owner version、原范围和费用确认。保持已领取、未知执行和独立评审的原约束。 |
| 订阅 | 从获认证的成员进入只读 `ContextSubscriptions`，把 publisher、subscriber 和 topic 列入单独授权。使用既有写事务记录同意和撤回，按版本和有效期读取。当前投影 outbox 用于唤醒，订阅需要自己的只读返回服务，不经过群广播或派发。 |
| 模糊路由 | 现有结构化 Gateway 消息仅允许 lead 的 `request`/`complete` 和 peer 的 `reply`。加入受版本约束的请求等待状态及建议结果校验，冻住原调用者与输入。专用 Router 绑定须接入只给建议的执行器，配套原调用对账与预算。现有通用 NativeRoutes 只支持 Hermes/Codex，普通飞书轮次没有该 Router runner。注册节点的 token 和模型 JSON 都不能扩充业务权限。 |
| 来源失效 | 在可信来源采集器已保存原始字节、身份、时间和版本的接缝产生带授权的观察。关联具体已验收的决策 Attempt、下游依赖和受影响工作。启用持久失效栅栏与独立具名复核，避免从日报摘要、网页文字或群内自述触发授权。已修改合同的新版结果还需 Step revision 与替代链。 |

## 版本、权限与验收

封存控制器的 `Store` 打开 SQLite `user_version=5`。本地 C3a 候选会迁移至 `6`，加入 `bindings.submission_principal`；归档控制器对迁移后的临时库返回 `unsupported_database_version`。C4 的确定性事务接缝在 v5 的临时库通过。组合候选需要固定部署版本并演练在线备份还原或提供兼容前版的回退方案。发生新业务写入后，回退须保全新增回执、支出和未知执行。直接恢复旧副本会丢失这些记录。[迁移与回退探针](../integration/test_c4_field_boundary.py)

当前封存构建清单未纳入四个 C4 集成模块。正式候选要将其纳入控制器和相关节点的源码锁，生成控制器、Gateway、运行时和 worker 的实际 SHA-256 及配置版本回执。沿可信部署路径授权候选版本与两个目标节点，再对临时副本验证兼容性和冷恢复。此前 Ubuntu 源码传输被自动审批拒绝，双机现场验证仍需要获准的发布路径。[封存构建入口](../reproducibility/rebuild.py)

11 月 24 日复核了 11 份控制器源锁，包括实际运行的 `c7ffb979`、现场计划绑定的 `4f21b4e6` 及本地候选 `d6f93a33`。没有一份纳入交接、订阅、路由、来源复核和专用入口的七个模块。`submit_advisory` 与 `lookup_advisory_receipt` 目前仅有测试端口，`apply_sealed_capture` 仅由测试调用。发布前需将两条路径接进正常入口。Router 的认证端口须在派发前按冻结策略限制输入和输出 token 总量，并禁用工具和外发。来源入口须从真实已验收的 Attempt 取得确切 Issue，绑定请求者及独立观察授权。[Router 端口](../integration/c4_native_router.py) · [来源入口](../integration/c4_sealed_source_connector.py) · [候选源锁](../reproducibility/releases/d6f93a33/source-lock.json)

同日新增控制器本机的来源命令。它读取属主批准的原生证据，用同一普通 v6 账本提交来源绑定或版本变更，已覆盖使用中的 WAL、冷重复和撤权回滚。正式部署需把该入口加入发布源锁，并绑定真实采集和具名授权。专用 Router 和来源变化的双机验收仍开放。[命令与证据格式](c4-sealed-source-connector.md#本机操作入口)

最新独立候选 `18391148` 已纳入来源命令、负责人命令、Router worker 和传输适配器。逐文件核对完整 35 文件源锁。其 17 个运行时和 schema 文件与 C3 双机恢复树一致，18 个 C4 集成文件仅在此候选；Gateway 原受理查询模块随 C3 树。正式发布仍需在两端绑定这组兼容的组件、真实工作流入口和授权。负责人命令需要认证入口核验真实 SDK 事件、映射原 Step 与动作版本，并将订阅结果返回给原授权主体。来源命令已可复用；D5 第二日 8 个重复索引身份的标题正文均未变化，正式失效验收需要同一个真实已验收决策的两份直接 Issue 原件。 [独立候选源锁](../reproducibility/c4-release/source-lock.json) · [C3 恢复树](two-node-recovery-field-20261124.json) · [D5 响应范围](daily-source-schedule/day2-source-scope-20261124.json)

现场验收需要同一候选版本记录下列事实：

1. 同一真实命令的原生 actor、接收 app、群、native message ID 和回执可从两端独立核对。错误节点、跨群旧回执、复用启动授权均不产生新业务写入。
2. 受权负责人和接任者对同一未派发 Step 交接，竞争领取仅一方生效。其后接任者按原指令及额度领取。订阅只访问同一 topic 和版本，撤回后不可读，观察到零新增派发。
3. 明确 mention 和已有负责人直达原范围，零 Router 调用。未确认 Mission 和无费用授权两例零登记。一次获准的模糊路由使用一次有上限的建议回合，重启后按原绑定对账。越界、过期和撤回的建议零应用。
4. 受控真实来源产生一个新版本，阻止未领取后继，已领取执行保留原预约与输入；记录其结果但拒绝直接验收。独立复核原产物与当前来源，在保留旧历史的情况下恢复获准进展。

此次核验只验证可用的本地接缝、认证拒绝、私有边界和回退约束。当前线上路由、权限和工件保持原样。
