# E3 Ubuntu 观察器暂存与维护交接

截至 2026-11-24，Mac 可从封存源码冷建 `92a4c767`。可单独批准 Ubuntu 的静态暂存。已有实机证据尚不足以安全停止旧网关。本交接只核对本地文件和已有凭据。 [冷建封条](../../reproducibility/ubuntu-observer/92a4c767/rebuild-proof.json) · [现有启用合同](field-ubuntu-activation-plan-contract.md)

## 当前可独立批准的暂存

- **授权对象**为 16 个已构建文件，清单 SHA-256 `92a4c767623b9ec9c583379e651898673616cbc7f830fb3e5db1763a9f9543de`。目标为既有严格 SSH 主机密钥绑定的 `season@100.121.114.19`，仅交付到 `/home/season/.local/share/hermes-e3-startup-observer/20261124`。16 个名称、长度及完整 SHA-256 取自封条的 `bundle_files`。源 ZIP 及其 15 个构建输入留在 Mac 冷建。此次申请范围至静态文件封存和独立回读为止。 [逐件清单](../../reproducibility/ubuntu-observer/92a4c767/rebuild-proof.json)
- **验收**须在传输前后用独立的只读观察记录路径、祖先的所有权和变动、可写性、组成员及 ACL。历史读回中专用父目录和版本目录均缺失。检查与预期一致后独占创建，拒绝符号链接及覆盖。最终专用父目录为属主私有，版本目录为 UID 1000 的 `0500`，16 个成员均为同属主、`0400`、单链接常规文件。回读完整目录及逐项长度和 SHA-256，并核对现有 unit、PID、InvocationID 和运行中的旧插件未变化。传输确认丢失时只读核对同一目标和原清单。 [历史路径盘点](site-ubuntu-observer-stage-destination-20261124.json) · [封包校验](field_sender_startup_package.py#L94)
- **两份业务源码已暂存**在 `/home/season/.local/share/hermes-mission-workers/.e3-assigned-stage-20261124`。目录为 `0700`，`80943596…` 公用 worker 和 `48eefdec…` 定向发送插件均为 `0600`。正式启用计划沿用独立回读文件摘要 `e0908681de23467be573e34f356844928fec458ea548a9bda993c99fd17ebda3`。原批准的对象就是此处两份业务源码。 [原授权范围及回读](site-ubuntu-stage-20261124.json) · [独立只读核对](site-ubuntu-stage-verify-only-20261124.json)
- **静态传输原件已封存。** 从源锁分别冷建两个包并生成逐字节相同的归档，16 个常规文件逐项核对摘要。Mac 临时目录用 `tar` 解包，再校验 `0500` 目录、`0400` 文件和原 manifest。传输包为 57,812 字节，摘要 `065e81a0…`，内容范围与 `92a4c767` 的 16 件清单一致。现场仍待此次确切暂存授权和远端原件读回。 [传输封条](../../reproducibility/ubuntu-observer/92a4c767/transport-lock.json)

## 首次维护尚缺的输入和批准

| 所需材料 | 现有证据与验收缺口 |
|---|---|
| **实际 stock 启动范围及 PM 当前性** | 从确切安装提交 `eb57ec50318eab4f3903fc362254d3b8f794a054` 的选择器和实际服务配置生成 `stock_scope_sha256()` 所需的输入。封存两个服务 profile、有效 transport 与通知目标数、投递账本及路由、启动 hooks、会话恢复范围及窗口、cron、Kanban 范围和安装源码身份。所查队列为零、通知字段存在、记录的依赖代存在均已有实机证据。选中依赖代当前性、安装分类和有效通知尚缺证。由获准的本机属主提供读回并使 `read_stock_scope` 在运行、停净后返回同一封存 scope。运行态和停净态各收存 `hermes-e3-stock-obligations-v1`。保留 held/unknown 项，阻断所有有效义务，唯一可按原合同覆盖的是由本次原生静默 drain 抑制的预期 home 通知。 [两 profile 盘点](site-ubuntu-both-profile-queues-20261124.json) · [PM 部分读回](site-ubuntu-stock-pm-startup-20261124.json) · [现有取证入口](field_ubuntu_stock_obligations.py#L344) |
| **完整 writer 范围与停净原件** | 现有 Feishu app 保留记录和两个 profile flock 仅覆盖原常驻进程。属主须批准并封存同一私有锁 inode、真实 app 和配置摘要、profile、原 journal 身份及所有正常启动和独立发送入口。实际发送子进程持有继承的锁 FD，维护在排他锁内持久暂停。运行读回须覆盖独立发送者，实际停止后 `read_quiescence` 须给出同一 fence 摘要、精确退场 PID、`all_profile_gateways_absent=true` 和 `sender_cli_absent=true`。在两次实机 systemd 观察间核对 inactive/dead、PID 0、空 cgroup、无 pending Job 和同一 SQLite inode、逻辑摘要、六类计数。拟启动观察器时 `read_startup` 另提供所选角色、插件、插件 manifest 和启动授权的前置来源证明。实际来源待新进程挑战。停净原件只能在获准停止后获得。 [已有 app 归属](site-ubuntu-feishu-adapter-lock-partial-20261124.json) · [停止态读回合同](field_ubuntu_live_profile.py#L203) · [共享锁](field_ubuntu_sender_fence.py) |
| **原 stock unit 可用性恢复** | 停旧前须准备并单独批准原 unit 恢复路径，绑定原始 unit、drop-in 去除与刷新、适用的退场证据、原 journal 和确切启动意图。现场旧 unit 为 `Restart=always`、5 秒重试、启动限速关闭。须明确获准的原生重试边界及如何控制和取证额外启动。恢复时以原 Job、不同恢复进程身份、该进程新鲜 Feishu 心跳、唯一 writer 和同一 journal 结算，保留 `loaded_plugin_sha256` 未知。当前缺可执行的现场恢复入口、批准及恢复原件。 [实机重启策略](site-ubuntu-systemd-restart-limits-20261124.json) · [恢复合同](field-ubuntu-activation-plan-contract.md#原生读回接口) |

同一现场维护包内须分别封存 `hermes-e3-ubuntu-observer-baseline-plan-v1`、其 `bootstrap_e3_ubuntu_observer_baseline` 许可（`exclusive_service_operator=true`）、该原进程的 `quiet_drain_e3_ubuntu` 计划和许可（`exclusive_marker_writer=true`）、`hermes-e3-ubuntu-unit-transition-v1` 及其 `apply_e3_ubuntu_observer_unit` 许可（`manager_reload=true`）、旧插件角色的 `observe_e3_ubuntu_sender_startup` 启动许可和私有选择文件。启动许可的 `manifest_sha256` 是插件 `plugin.yaml` 的摘要。观察计划的 `package_sha256` 固定 16 文件清单。维护组合、stock 与停净读回代码、锁及其配置属于现场接入范围，须列出精确目标和字节另行批准。 [基线计划校验](field_ubuntu_baseline_bootstrap.py#L30) · [静默许可](field_ubuntu_maintenance_operator.py#L93) · [unit 计划](field_ubuntu_unit_transition.py#L18) · [运行时授权](field_sender_startup_observer.py#L20)

首次获准维护保持 `af7a9224…` 原插件和原 journal。停净后仅加载封存的 drop-in，先读回同一 unit 的 `Restart=no`，再提交一次 StartUnit。该 Job 与新 InvocationID、稳定重启计数、新鲜心跳、同一私有 journal 和进程实际编译源的挑战回执共同签发 `hermes-e3-ubuntu-observed-baseline-v1`。原 stock 进程的装载来源保持未知。确认丢失只对账原意图和 Job。 [基线结算](field_ubuntu_baseline_bootstrap.py#L142) · [确切启动 Job](field_ubuntu_start_job.py)

## 此后才可办理的正式发送端切换

以真实观察基线作为前任，另行批准 `activate_e3_ubuntu_sender`、`switch_e3_ubuntu_observer_reference` 及候选启动许可。回退按实际候选身份另行固定 `rollback_e3_ubuntu_sender`、`restore_e3_ubuntu_observer_reference` 和针对候选的静默 drain，恢复同一观察 unit 下的旧角色装载凭据。`maintain_ubuntu_controlled` 的 `observed_baseline` 分支现已接到原生 systemd Job、认证控制套接字与共享发送锁。入口仍须由属主提供四类现场见证读回，分别核对 stock 启动范围、唯一 writer、停净排他和拟启动源码。隔离测试覆盖正向和独立回退，现有事务输出仍为 `forward_only` 或 `rolled_back_local`，正式 A/B 发送端门禁需要另取认证部署回执。首次 stock unit 恢复路径与可用性验收仍开放。 [原生维护入口](field_ubuntu_maintenance_operator.py#L639) · [同 unit 引用及回退授权](field_ubuntu_observer_reference_transition.py#L72) · [A/B 现场交接](field-handoff.md)

## 正式发送端回执的阻塞

`60219077` 的同 unit 正向事务保留 `forward_only`。候选的原始 StartUnit 意图、Job 受理和完成记录可以绑定 PID、InvocationID 与进程出生时间。同进程的认证控制套接字挑战可以核对原候选启动授权、有效 unit、确切装载摘要、装载标识及运行实例。两类证据都须取自真实原事务。轮询后的 PID、磁盘摘要、Feishu 心跳或旧版 Job 的历史日志各自只覆盖其观测事实。 [原生 Job 回执](field_ubuntu_start_job.py#L214) · [进程内挑战](field_ubuntu_observer_readback.py#L91) · [事务结算](field_ubuntu_activation.py#L419)

现有 Feishu app 保留记录和两个 profile flock 的原生读回仍明确返回 `sender_cli_absent=false`。`48eefdec` 封存的 `mission_feishu_gateway/__init__.py` 第 606–612 行只持有独立的投递 SQLite 锁，第 629–664 行在该锁内写入并交付原生投影，第 700–713 行直接提供 `project-prepared` 和 `recover`。这两个命令都可在常驻进程之外进入同一发送路径。受控 A/B 包装器会把共享维护锁的 FD 传给子进程，直接调用封存 CLI 时该步骤缺失。进程列表与原生 app、profile 锁的瞬时读回无法证明整个结算区间的排他性。 [原生锁读回合同](field_ubuntu_writer_witness.py#L74) · [确切发送端源锁](../../reproducibility/ubuntu-sender/48eefdec/source-lock.json) · [同版本跨进程回放](ubuntu-exact-sender-process-lock-replay-20261124.json) · [受控发送包装器](field_sender_operator.py#L182)

下一份可验收材料应为属主独立封存的 writer 管控与回读凭据。须绑定现场主机、UID、app 配置摘要、服务 profile、原 journal 和共享锁 inode，以及所有有效发送入口和凭据持有者。先验证维护锁独占时各入口受阻、取得允许的共享锁后仅原投影可发、包装器退出后在途子进程仍持锁。原 stock 和回退角色也须覆盖。若保留 `48eefdec`，须由现场访问隔离控制所有可达的 CLI、app 凭据和可写 journal。若站点无法提供这个边界，须封存新发送端，使 `project-prepared` 与 `recover` 在任何写入、SDK 或控制器调用之前强制验证实际共享锁与持久就绪态，再补齐前任和回退角色的现场限制。替换版本需另行封包、验证、批准并独立暂存。已有 `48eefdec` 暂存凭据和仍待批准的 `92a4c767` 观察器静态暂存各自沿用原批准范围。 [共享锁合同](field_ubuntu_sender_fence.py#L1) · [现有暂存原件](site-ubuntu-stage-verify-only-20261124.json)

原现场排他凭据可用后，由独立结算入口在同一维护排他锁下复核正向事务仍为候选 `active`、原暂停交接仍匹配，按原计划和批准读回候选 Job、实际启动进程、有效 unit、已选启动许可、装载身份及原 journal。正式回执另绑定原 A/B 计划、原 Mac 启用计划和属主的现场结算许可。发送恢复沿用独立的 `resume_e3_ubuntu_sender` 许可，授权对象为正式回执的确切摘要。Mac 最后封存带同一锁范围、确切 helper 摘要和正式回执摘要的受控部署记录，并以该记录冻结常驻 A/B 路线。现有证据仍只支持隔离维护结果。 [发送恢复门禁](field_ubuntu_sender_ready.py#L50) · [受控正式部署记录校验](field_sender_operator.py#L266) · [Mac 常驻 A/B 路线](field_resident_launch.py#L137)

待封存候选的子进程可复用 `hold_inherited_sender_fence()`。它复制实收 FD，从 Linux 的逐 FD 内核记录核对该打开文件描述确实持有同一 inode 的共享 flock，并复核属主、journal 路径和就绪回执。候选的两个 CLI 子命令须从实际插件源推导 journal 目录，在 `configured()` 前进入守卫，把整条执行路径放在守卫内。包装器退出时关闭自己的 FD，不显式解锁。封存值由独立批准的运行配置提供。还需在隔离 Linux 上实际复验守卫、封存新候选并核验全部现场发送入口。 [继承锁守卫](field_ubuntu_sender_fence.py) · [独立进程回归](test_field_ubuntu_sender_fence.py)
