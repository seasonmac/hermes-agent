# 私有 Mission 同机 worker 路由预检

2026-11-24 在 macOS、Python 3.14.9 下运行。标准运行器联合 transport、原生 worker、停止复核和提案恢复，共 12 个测试文件、63 项通过。其中 4 项新增用例覆盖以下隔离约定。 [本机测试](../integration/test_private_mission_local_profile_routes.py)

## 启动与身份

- 在新建隔离合同的 `nodes.mac` 和 `nodes.ubuntu` 中，分别用已有 `python` 字段指向各自的启动程序。两条路由都记录同一台机器的真实 `hostname`，省略 `ssh`，各自使用不同的绝对 `state` 目录。`closed_nodes` 合并原路由时继承同一成员的启动程序，并记录该成员对应的封闭 worker、摘要和状态目录。`mac` 和 `ubuntu` 在这份合同中是逻辑槽位。 [路由调用](../integration/private_mission_transport.py#L147) · [节点与封闭路由](../integration/private_mission.py#L296)
- 启动程序固定一个绝对 profile 路径和一个绝对 Python 路径，先验证 profile 目录及配置文件存在和属主匹配，再导出 `HERMES_HOME` 并以原参数 `exec` Python。预检拒绝空值、相对路径、缺失目录及目录别名。运维侧应将启动程序和配置置于属主私有目录并记录内容摘要。合同冻结程序路径，worker 校验固定的 worker 摘要。启动程序内容的核对由运维侧负责。 [预检启动程序](../integration/test_private_mission_local_profile_routes.py#L89) · [属主配置加载](../integration/private_feishu_service.py#L25)
- 原生 worker 使用真实 `get_hermes_home()` 读取启动程序绑定的 profile，并将解析后的路径作为 `--profile` 传给清空环境后的分离子进程。普通 Python 路由仍使用继承的 `HERMES_HOME`。两种方式继续沿既有 worker 摘要、输入和状态目录查回。 [原生分离入口](../integration/native_mission_worker.py#L1099) · [原生 profile 参数](../integration/native_mission_worker.py#L1131)

## 本机证据

- 从封存 ZIP 核对归档摘要和 worker 条目摘要后，用实际 `Route` 子进程执行研究与封闭各一次测试。每项用同一个 packet 分别提交第一 profile、同伴 profile 和普通解释器。分离子进程分别记录三份临时模型配置标记，状态目录独立。再次通过 worker 和直接读取持久终态均返回原回执，profile 目录仍只有原配置文件。把两个角色启动程序临时替换成普通解释器的负向对照中，两种模式均因读到继承的 profile 和模型标记而失败。
- 空值、相对路径、缺失目录和符号链接目录都在提交或查询入口以退出码 78 拒绝，未创建 attempt 状态。自动停止复核用同一套配置先验证不同 `hostname` 可受理，再验证相同 `hostname` 被拒绝。 [自动停止复核](../integration/private_stop_challenge.py#L32)
- 本次 provider 配置使用隔离夹具。真实 worker 到达配置解析后在构造模型 Agent 前结束，回执没有原生模型 ID 或提供方请求记录。没有模型、飞书、SSH 或外部读取。没有业务终态、独立验收或真实 E3 双窗凭据。E3 和现有真实双节点合同继续以各自的设备、渠道和原生回执核验。基础 transport 的两条路由可使用同一 `hostname`，自动停止复核和双设备探针仍要求不同主机。 [双设备探针](../integration/two_node_probe.py#L120)

| 验证对象 | 来源 | SHA-256 |
| --- | --- | --- |
| 私有 transport | 工作树，与 `c7ffb979` 源锁一致 | `6269c624e61dc11f2c9c6b2f280e03da1b3a0686395c515901318c36322d59ba` |
| 研究 worker | `c7ffb979` 封存 | `c23c8cb4e3a7ac8cdcfb84e152f14006e4aee77e91cfe525088c34f89ae36990` |
| 封闭 worker | `ebc954fb` 封存，与 `c7ffb979` 封闭入口相同 | `e1ab709af162034b3557d4ce57f310b4f0c3752a6e6bf000953ce9bd573d7046` |
| 封闭 worker 的研究实现依赖 | `ebc954fb` 封存 | `c8f02ad4d2849ecdeb146bccb2e2c7199a1562abd3a81e5e6d39d6383669fa69` |
| Hermes 路径解析 | `eb57ec50318eab4f3903fc362254d3b8f794a054` | `d2f4392d910ab29974bdea6a447f99aae1b996cf66fdc191cfc35bcc6e8e9fdb` |
| 本机新增用例 | 工作树 | `6a83559359f62cd2a80f63eae28cf07ce584350fae304e4df5a9cd76985c909a` |
