# C4 交接与订阅的入口授权

当前飞书入口可以识别原生个人启动事件，也可以认证控制器调用节点。交接和订阅仍需一个能验证个人、Mission、动作和版本的入口。检查了既有飞书 Bridge 及 Gateway 的公开插件接缝，未添加服务包装层或修改权限。[原入口核验](c4-field-readiness.md)

| 接缝 | 实际可用的身份与范围 |
|---|---|
| 飞书 `native_packet` → `Bridge.inbound` | SDK 事件携带原 app、群、消息、发送者和原生 mention。现有解析只受理 Mission 启动和已登记投影。HTTP Bearer 认证的是注册节点。人类 allowlist 和限于确切目标的单次授权用于启动合同。后者在首次使用时绑定原发送者，启动记录没有授予后续交接或订阅权限。 |
| Gateway `pre_gateway_dispatch` / `post_gateway_admission` | 前者可访问原生事件，在消息通用鉴权前调用。后者通过通用入站鉴权后收到 `source.to_dict()`、消息 ID 和普通文本，没有原生 SDK 事件，也没有 C4 动作的 Mission 授权。后者处理失败时会回到普通对话。 |
| 插件 `register_rpc` | 网关以 `session:control` 执行会话级检查。已发布的 handler 接收客户端 `params` 与核验后的 `session_id`，会话连接的 `actor.subject` 未传入。 |
| `WorkHandoff` / `ContextSubscriptions` | 运行在可信控制器本地。已有合同检查成员、目标、版本和本地授权元组。参数 `principal` 需要调用端从经验证的权限主体取得。普通分享群的节点名和消息正文中的身份字段不能获得个人授权。 |

代码接缝为 [Gateway 插件的原生入站](../integration/mission_feishu_gateway/__init__.py:57)、[一次性启动授权](../integration/private_human_grant.py)、[入口 Hook](../../../../gateway/run_inbound_hooks.py:74)、[通用入站后的插件接口](../../../../gateway/run_inbound_consumer.py:30)、[插件 RPC 调用](../../../../gateway/session_plugin_rpc.py:37)、[所有权交接](../integration/work_handoff.py) 和 [只读订阅](../integration/context_subscription.py)。

## 接通前需具备的事实

1. 由已选定入口验证一次原生事件和发起人，保留租户、接收 app、群、原始消息或操作 ID。控制器能够独立核对该原生凭据与完整命令，或从同一已鉴权调用上下文取得个人身份。
2. 权威授权将该个人映射到具体 Mission、Collaboration 和成员身份，分开批准交接提议、接任确认、订阅操作及读取。授权绑定目标 Step 或 topic、有效期和预期版本。控制器在同一事务核对主体、权限、版本和重放身份，再调用已有本地合同。订阅读取返回至已验证的个人会话。
3. 在共享台账按 `private_group_jobs` 等实际工作归属核对并拒绝私有研究聚合。支持交接的普通工作要先具备已安装的 verified Workflow Step。外层聚合的同名或同群身份不能取得子工作授权。
4. 用同版隔离入口重放原生身份及操作，验证旧启动授权、仅节点凭据、其他个人、错 Mission 或 topic、过期版本以及私有聚合均产生零新业务写入。合法提议与接受各保留原生回执，同一次回调重放只查原记录，订阅输出不产生模型回合、投影或业务派发。

本次使用 Hermes 标准入口重跑封存飞书入口、私有飞书服务、交接、订阅和 Gateway 插件回归，5 个文件共 66 项通过。运行范围为本地夹具、回环 HTTP 和临时台账。[入口边界测试](../integration/test_c4_field_boundary.py) · [交接回归](../integration/test_work_handoff.py) · [订阅回归](../integration/test_context_subscription.py)

## 本机原生命令验真

可信控制器可用新入口，将一条已捕获的飞书 SDK 事件与接收应用读回的同一原始消息对照。入口要求租户、应用、群、原生个人标识、消息 ID、时间、机器人提及和完整命令摘要绑定。两侧文本均须准确匹配同一条命令，允许 JSON 编码空白不同。回调依赖经认证的原生捕获，消息读回依赖接收应用的独立凭据。事务中使用预先批准的个人授权快照和原命令，已失效授权、错身份和不匹配回执均拒绝。生产仍需接入当前可撤销授权、原始 SDK 捕获和具名个人会话。 [实现](../integration/c4_feishu_command_intake.py) · [飞书消息字段](https://open.feishu.cn/document/server-docs/im-v1/message/intro)

使用 SDK 1.7.5 的实际模型和查询请求构造器，在临时 v6 台账分别登记负责人提议和接任者确认。原负责人的授权移用于接任确认时，查询次数为零。冷启动重复确认返回原回执，两项动作各入账一次，新增 Attempt 为零。读回适配器绑定自建应用，SDK 授权或解码失败返回固定拒绝码且不落账。封存 C4 底座和工作区分别复验，报告逐字节一致。与既有 Gateway 和授权命令联合三文件、84 项通过，回执来自本机替身。 [本机原生形状与封存复验](c4-native-command-intake-local-20261124.json)

同一 v6 台账现可持久登记当前个人授权。可信控制方独立核验原批准摘要与确切规范化授权摘要，再登记唯一授权。原生入口在读飞书原消息前核对，提交或只读返回时在同一台账事务再次核对。撤回期间到达的 SDK 结果不会落账。原批准不能换 ID、改主体或延期限复用，旧入口也受同一台账上的当前授权约束。已封存代码与工作区各复验一次，撤回后的原确认在调用消息读回前即被拒绝。联合六文件、110 项通过。当前授权均为隔离夹具，正式仍需真实批准人和已认证的捕获与私下结果通道。 [当前授权与原确认](c4-individual-grant-binding-local-20261124.json)
