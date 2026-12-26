# C3a 生产接入范围与 O1 起点

两端现用 Gateway 的既有认证读回为 `eb57ec50318eab4f3903fc362254d3b8f794a054`。该提交缺少 `prompt.lookup_receipt`，现用 Mac 进程有两个活跃平台，Ubuntu 读回有两个服务中的 profile 和已连接的 Feishu。本次在本机用基线提交原件核对 7 项 Gateway 运行源码差异及 2 项生成的客户端合同差异，另核对普通 Mission 操作入口及协作运行时的封存摘要。两机隔离归档的 `29c667ed…` 是已复跑整树的摘要。正式安装还需独立绑定候选构建与完整安装提交。控制套接字和状态文件的 `code_sha` 取自进程缓存的安装戳或 Git `HEAD`，在 `eb57…` 上的未提交覆盖仍可能报告同一个 SHA。现场须核对安装原件、认证进程和实际 WebSocket 能力。[字节及既有回执封条](c3a-production-scope-20261124.json) · [版本读取实现](../../../../hermes_cli/version_info.py#L326) · [双端既有基线](c3a-existing-owner-version-readonly-20261124.json)

## 可授权的最小现场范围

1. **Gateway 属主确认真实普通工作和维护窗口。** 现场计划固定每端实际参与的主机、系统 UID、canonical profile、Gateway unit 或 job、解释器和依赖代、旧候选和新候选、回退负责人。普通 Mission 的 `dispatch` 会拒绝平台适配器、同进程服务的其他 profile 及代理控制路径。已有真实普通工作确需这个边界时，原生支持的候选路径是其具名 profile 自身的 `gateway.standalone: true`。先用同用户控制只读查清当前服务归属，由现有 host Gateway 自然重新扫描，只有所有可见 Gateway 都证明该 profile 未被服务才启动此 profile 的独立 Gateway。初次创建或从现有 owner 迁出也要有对应的 profile 与状态转移授权。两端现用的混合 Gateway 均无法用于这次普通工作派发。[普通工作入口](../integration/c3_gateway_operator.py) · [原生归属判定](../../../../gateway/host_attach.py#L344) · [具名 profile 合同](../../../../website/docs/user-guide/multi-profile-gateways.md#temporary-gatewaystandalone-true)
2. **明确授权生产安装、切换和返回。** 两端采用同一经封存的 Gateway 与协作运行时版本。生产封条固定完整发行物 SHA-256、实际载入的提交、配置和 DB 兼容性，以及每端前任启动记录。编排先核对两端 profile 归属和待处理工作，停净后才更换确切目标，并以每次实际 job/进程身份做读回。准备与候选分开的前任安装字节、unit 或 job、启动配置、同一 profile 台账的位置及关闭后新增记录的兼容性证据。失败或确认不明时保留原意图和原库，按原 job 读回；只有受权且候选已停净时才恢复旧启动目标和受影响配置。切换后有新回执则先核对旧版能否保留，不能从旧备份覆盖。此次所核基线 SHA 是回退输入之一，现场状态和回退可执行性仍未签收。已用的 Ubuntu 授权只覆盖指定私有暂存与隔离试验。[双机及退场回执](two-node-recovery-field-20261124.json) · [验收和回退边界](two-node-recovery.md#双机验收及回退)
3. **Mission 属主冻结并授权原生入口的一条真实普通 Attempt。** 固定真实私有工作目标、现有 v6 台账、节点、已绑定会话与原提交主体、有限截止、实际模型及支出上限。已有受理或确认不明的 Attempt 直接按原请求恢复。若获准以首次真实派发建立受理，数量上限为一次，按原入口记录丢确认或断线和冷重启前后的同一受理与终态。每次连接保存同 UID、profile、实例、epoch 和 `runtime.describe` 的 `prompt-receipt-lookup-v1`。保存 Session、Attempt ID、原主体、冻结输入摘要、原生受理 ID 和终态原件，核对错配拒绝、恢复期间新增提交及会话挂载各为零，终态只入账一次。缺原受理的证据保持未知，预约继续保留。11 月 20 日的旧 Feishu 续跑由原回调、旧 Attempt、原生结果与独立用量另行支撑。[隔离候选实机](c3a-native-operator-local-20261124.json) · [只读隔离控制验收](c3a-readonly-real-gateway-isolated-20261124.json) · [历史 Feishu 回执](e3-assigned-next-readiness/field-handoff.md#现场只读入口与原生遗留任务)

现有现场材料未证实有获准的独立真实普通工作 owner、已授权的全构建和切换、匹配的正式回退与私有 Attempt。两端的 Gateway 属主和 Mission 授权负责人须在同一冻结范围内签收以上输入。本次生产连接、源码传输、部署、模型调用、消息和新提交均为零。

## O1 正式观察

O1 使用自己的纵向 Mission 合同。现成的双节点观察器校验授权飞书名单和控制器路由，Mac 与 Ubuntu 均要求当前 Feishu writer 的 PID 和启动时点吻合。该路由适用于监测经授权的 Feishu 双端纵向 Mission。若正式合同选的是 C3a 独立普通工作 owner，因该 owner 的平台列表为空，须先有对应 owner 的双端认证采集凭据。先由具名现场负责人固定观察对象和故障表，绑定计划、路由、归档、节点加载版本、UTC 校对、实际采样间隔、预算及账单范围。Ubuntu 的既有 SSH 读回使用固定探针，仍须覆盖在该观察授权中。C3a 生产验收之后，以首对成功保存的正式双端检查点起算，按 72 小时、7 天、30 天顺序最少 40 天。账单属主可并行提供授权导出、原始窗口覆盖和独立实付凭据。[节点认证路由](../integration/observability_node_readback.py) · [时长复核](observability-duration-readiness-20261123.md) · [现场清单](field-gates.md#o1-长周期与账单核对)
