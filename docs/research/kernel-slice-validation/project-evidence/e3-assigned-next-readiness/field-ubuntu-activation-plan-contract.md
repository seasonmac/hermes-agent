# E3 Ubuntu 原地启用计划合同

状态为草案。现场执行需要属主对一份包含下列全部绑定的私有计划另行授权。隔离暂存回执和本合同不构成该授权。

## 封存操作对象

- 保留 `season@100.121.114.19` 的既有严格 SSH 主机密钥绑定，仅操作 Ubuntu user unit `hermes-gateway.service`。计划保留经认证的 hostname、属主 UID、安装版本与解释器、实际服务 profile 和 unit 定义摘要。固定服务片段、drop-ins、`ExecStart`、`ExecStop`、`ExecStopPost`、cgroup 路径和重启策略。此前实机身份是 PID `2472373`、InvocationID SHA-256 `e2ae6c6aab3f3657c3e92728f263c1b47f19717433a0d6445e39557e82b7b8f2`，停机前仍须实测并匹配；身份改变须更新计划。 [预寅读回](site-ubuntu-preactivation-20261124.json)
- 两份输入均来自 `/home/season/.local/share/hermes-mission-workers/.e3-assigned-stage-20261124`，目录 `0700`、文件 `0600`，并固定独立暂存读回摘要 `e0908681de23467be573e34f356844928fec458ea548a9bda993c99fd17ebda3`。无须重新传输来源。 [隔离盘点](site-ubuntu-stage-verify-only-20261124.json)

| 目录内文件 | 字节 | SHA-256 | 唯一目的地 |
|---|---:|---|---|
| `native_mission_worker.py` | 63590 | `80943596402b721aaa33a8e1366440ea5d8600b9778605f0ffbf3f033ae48d36` | 原私有计划封存的 Ubuntu `by-sha256/<此 SHA-256>/native_mission_worker.py`，计划必须填写绝对路径 |
| `mission-feishu-gateway/__init__.py` | 37366 | `48eefdec6cb2882154d18d0de3404c0b446818984f15cc275f251c16cbf06980` | 该进程实际 profile 下 `plugins/mission-feishu-gateway/__init__.py`，计划必须填写绝对路径 |

- 正在使用的 `__init__.py` 原摘要为 `af7a9224dbf694e575f454a787aab75b6d1155dae46a159694d1be5b2d3a8c33`。计划固定其属主、权限、文件身份、备份绝对路径，原 `plugin.yaml`、`gateway.json`、私有 `gateway.sqlite` 身份，以及旧公用和闭合 worker 的路径与摘要。保留原 unit、配置、名单、凭据、消息和账本。 [旧 writer 基线](4f21b4e6-sender-gateway-local.json) · [worker 基线](site-ubuntu-workers-20261124.json)
- 私有计划绑定原激活计划 SHA-256、A/B 封存计划 SHA-256、独立现场预检 SHA-256、操作目录和回退边界。属主授权文件单独封存，含 `operation=activate_e3_ubuntu_sender`、`approved=true` 和该私有计划的 `plan_sha256`。执行方分别持有两个摘要。正常 Feishu 重连及既有正常入站属于服务恢复，E3 A/B GO 和原帖触发仍须逐窗另行授权。
- 单次观察维护拟用 16 文件包清单 `92a4c767`，并另行封存启动器、运行时授权和单一 drop-in。新包沿用原 drop-in 字节，原 unit `259ebf96` 和带 `Restart=no` 的预期观察 unit `7de4e898` 须从实机重新核对。计划分别记录启动命令中的 `bin/python3` 和其解析后可执行文件 `bin/python3.14`。停止前只读核对 PM 依赖仍为当前代、所选依赖已就绪、安装无进行中更新或恢复。 [当前封包与历史投影](../../reproducibility/ubuntu-observer/92a4c767/rebuild-proof.json) · [暂存批准与维护材料](ubuntu-observer-stage-maintenance-handoff-20261124.md)

## 执行和取证

1. **同锁核对基线。** 使用计划内属主私有操作目录，按计划摘要排他锁定并保留回执。用 `/usr/bin/systemctl --user show` 核对固定 unit、无待处理 job、身份、cgroup 和稳定的 Feishu 心跳及唯一 writer。运行只读 `snapshot_journal()`，六项计数须为零，保留文件 `device/inode` 和全库逻辑摘要。确认运行态无活跃工作、未请求重启，且当前无发送 CLI 或其他独立 writer。重核两份暂存输入、已安装版本和所有目标；新 worker 路径仅接受缺失或确切、属主私有的同摘要文件。 [只读预检](field_ubuntu_rollout.py)
2. **核对已安装版本的独立启动预检。** 使用同一主机、unit、已安装版本和所有实际服务的 profile。按该版本的启动选择器核对重启通知、启用的 home-channel 通知、待投递记录、活跃及可恢复会话、`pending_messages`、原生或 webhook 待恢复队列，以及启用的后台完成、cron、API 或多 profile 恢复。报告实际会发出的通知或可恢复工作为零，或证明对应机制未启用。任一有效通知、待恢复工作或未知状态均暂停执行。该预检不得调用恢复、抢占或重放入口。现有 drain marker 可以抑制 home-channel 停机广播，无法阻断 Mission 插件在 drain gate 之前接收并登记消息。 [启动调度](../../../../../gateway/run_startup.py) · [入站顺序](../../../../../gateway/run_inbound.py)
3. **备份并停止旧实例。** 通过独立文件描述符取原插件唯一、属主私有的确切字节，将备份以独占方式写入计划指定位置并同步，回读 SHA-256 和 `0600` 权限。仅在确切旧身份仍匹配时持久登记 `stop_intent`，执行 `/usr/bin/systemctl --user stop hermes-gateway.service` 一次。观察 unit 为 `inactive/dead`、`MainPID=0`、无 pending job、旧进程已退出且原 cgroup 无进程；已确认移除的旧 cgroup 也满足。每次检查由只读 systemd 观察前后夹住。
4. **停机态再次核对后发布。** 在两次相同的停机观察之间，运行 `require_stopped_journal(before, path)` 并重读第 2 步启动义务。任一变化均停止更换，并保留现状供受权方处理。使用属主私有、无符号链接的目标父目录，按确切字节独占安装缺失的公用 worker。若已存在确切文件，保留其文件身份。原插件以同目录临时文件写入、同步及原子替换，旧文件替换前须再次匹配备份摘要和文件身份。两份目的地回读字节、属主、权限和链接数；核对只有预期插件会被加载，旧 `__init__` 字节码缓存无法被新解释器采用。保留暂存、旧 worker 与闭合 worker。
5. **只启动一次并现场结算。** 启动前再次确认处于同一停机态、目的地确切、账本未动，持久登记 `candidate_start_intent` 后从经验证的用户 systemd 总线向固定 unit 提交一次 `StartUnit`。在完成回执中保留本次请求、返回的 job 与新 InvocationID 的同源绑定。现有 unit 使用 `Type=simple`，其历史启动日志实测有同一行的 `JOB_ID`、`JOB_RESULT`、`USER_INVOCATION_ID`。当前 InvocationID 的匹配记录只用于证明可查询的格式。实际新启动仍须核验 journal 的可信 manager、时间及确切 job。回读同一 unit 的新 PID、启动时间、InvocationID、无待处理 job、稳定的 `NRestarts`，以及旧 writer 已退出。验证经信任加载观察器记录的实际编译源摘要、同一私有 journal、定向 CLI、两个保留 worker 及新 worker 摘要，并观察匹配新 PID 和启动时间的 Feishu `connected` 新鲜心跳与唯一 writer。符合条件后才形成 `hermes-e3-ubuntu-sender-deployment-v1` 回执。 [现有读回](field_ubuntu_readback.py) · [已安装 manager 凭据](site-ubuntu-native-maintenance-20261124.json) · [加载来源](field-sender-load-proof.md)

启动 profile 存在 Feishu 通知目标字段。若经运行配置核对确定会产生 home-channel 停机广播，可单独批准该次原生静默 drain。只在同一旧进程确认为 `draining`、活跃工作为零并核对原生标记后停机，停净且复核其他启动义务后只清除该次标记。已有通知债务和会话通知仍需各自核对。 [静默 drain 封装](field_ubuntu_quiet_drain.py)

观察器版先在同一操作锁内核验完整包和独立授权。旧 unit 停净并确认 journal 及待恢复义务稳定后，提交仅本计划的 drop-in，至多请求一次用户管理器刷新。读回新 unit 的生效定义后，按同一新摘要调用启动并核对 Job。启动前复验包、授权和安装字节。回退在确切候选退场后重新核对同一现场，使用绑定该候选的专用回退授权恢复原 unit，保存刷新读回。旧 stock unit 及恢复后进程的实际插件装载仍需同进程证明。当前磁盘读回不能结算这两项。 [独立单元切换](field_ubuntu_unit_transition.py) · [维护组合](field_ubuntu_maintenance_operator.py)

## 旧版无装载凭据时的观察基线

现有旧网关缺实际编译来源凭据。本机维护入口在另行核准后才可使用。它保持原业务插件 `af7a9224`、配置、worker 和 journal，按原停净和 SQLite 条件切换到观察器 unit，由该次新 Job、进程、飞书心跳与进程内编译来源签发新的基线凭据。首次维护只生成基线凭据。若需恢复原 stock unit，仍须完成并事先批准停净与可用性恢复流程，实际装载来源继续记为未知。 [本机基线入口](field_ubuntu_baseline_bootstrap.py)

以已获见证的旧插件进程为前任，现已在隔离环境完成同一观察器 unit 内的 `af7a9224 → 48eefdec → af7a9224`。同一持久事务绑定候选原 Job、完整进程身份、进程内装载证据及独立回退和引用恢复授权。停净并复核原 journal 后切换引用、恢复旧插件，只启动一次旧版。对不确定的替换及启动仅按原意图读回。正式维护入口需要实机适配、当前权限和实际启动回退的原回执。长期自动恢复策略需另外验证。 [本机授权引用变更](field_ubuntu_observer_reference_transition.py) · [维护事务](field_ubuntu_activation.py) · [旧版和候选的认证读回](field_ubuntu_observer_readback.py)

实机旧 unit 的 `Restart=always` 间隔为 5 秒，生效的启动速率限制为零，退出码 `78` 可阻止自动重启。旧进程当前自动重启计数为零。单次观察先证明新 unit 已加载 `Restart=no`，再允许一次启动。启动观察器的配置错误会在进入正常 Gateway 之前返回 `78`。 [实机策略](site-ubuntu-systemd-restart-limits-20261124.json) · [本机复验](ubuntu-observed-baseline-local-20261124.json) · [systemd 启动限制](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html) · [systemd 退出码与重启](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)

### 原生读回接口

- `read_profile(system, unit)` 可接现有属主私有控制套接字的 `identify`、`status`、`active-work`，以 Linux peer PID/UID 绑定同一次 systemd 观察。核对实际多 profile 名单、进程启动时刻、活跃工作、重启请求以及该次进程的 Feishu 心跳。唯一 writer 还需复核对应 Feishu app 的原有本地取得锁、各实际 profile 的属主状态及独立发送者边界。静默 drain 期间继续使用同一控制套接字读会话活动。装载挑战只在网关就绪时可用，按原事务及已封存选择器调用旧版或候选专用读回。两种装载证明的对应对象都是该次真实 systemd writer。 [控制读回](field_ubuntu_quiet_drain.py#L94) · [同进程装载取证](field_ubuntu_observer_readback.py#L31)
- Feishu app 保留记录与两套 profile 的内核锁可以共同证明常驻 adapter 的归属。旧插件的独立 CLI 未取得这些锁，候选的 SQLite 投递锁只序列化单次投递。后续现场门槛应按实际 app、profile 和 journal，令维护与所有已登记的独立发送入口共用一个稳定的属主锁。真正能发送的子进程应持有继承的文件描述符，直到送达确认或进程退出。持久维护阶段仍须禁止正常启动入口另起实例，并由原 Job、退场和 journal 凭据复核。该门槛依赖受信任的 OS 属主和完整的正常执行入口登记。 [原版本双进程回放](ubuntu-exact-sender-process-lock-replay-20261124.json) · [adapter 和 profile 锁读回](field_ubuntu_writer_witness.py)
- 受控维护与定向发送现在可绑定同一封存范围摘要。范围固定真实 app 配置、profile、journal 和锁 inode。维护先取得排他锁并持久暂停，再执行服务动作。发送在读取凭据前取得共享锁、核对确切就绪回执，并把锁描述符交给实际子进程。原 ACK 读取只走原投影、存档及进程核验。维护锁释放后，未结的暂停仍然生效。基线与后续切换使用不同计划时，交接先核对旧进程和封存基线，再把暂停移交给新计划。已有原生动作的恢复只读原交接记录。 [共用锁与持久阶段](field_ubuntu_sender_fence.py) · [受控维护入口](field_ubuntu_maintenance_operator.py) · [定向发送](field_sender_operator.py)
- `read_stock_scope(system)` 仍需接入同一安装版本的配置选择器、实际服务 profile、环境来源以及当时启用的 transport。已有实机记录覆盖原进程、两份 profile 队列抽样及通知字段存在。待核对通知实际目标、投递账本路由、启动 hooks、恢复窗口、cron 和 Kanban 范围，以及 PM 当前代。停机态以获封存的运行态来源和配置代为起点，在同锁中重新核对磁盘来源和 SQLite。统计入口只接受此前已核实的 scope。 [现场队列读回](site-ubuntu-both-profile-queues-20261124.json) · [PM 读回](site-ubuntu-stock-pm-startup-20261124.json) · [启动义务扫描](field_ubuntu_stock_obligations.py#L344)
- 恢复原 stock unit 的可用性凭据应单独保留原生 Job、不同的恢复进程身份、Feishu 新鲜心跳、唯一 writer 和同一 journal，装载来源记为未知。观察器 unit 给出的旧插件编译来源凭据仅适用于其自身的启动进程。维护入口目前分别依赖外部读回实现和独立授权。 [观察基线](field_ubuntu_baseline_bootstrap.py#L139) · [正式回退仍要求装载来源](field_ubuntu_activation.py#L507)

## 回执丢失与回退

- 每个停止、替换和启动意图先同步到操作目录，随后保留观察结果，记录中仅保存身份、计数和摘要。传输中断时先只读对账同一操作标记、unit 候选身份及文件和 journal。已运行的确切候选只补读回执；若启动意图已写但无法证明 systemd 未受理，保持未结，禁止重复 `start` 或改用 `restart`。意图、unit 与实况不一致同样保持未结。
- 只有计划授权的回退才可执行。先识别并安静停止确切候选或验证该 unit 已完全停止；存在新工作、未知发送、无法确认的自动重启或 journal 变化时先保全并对账。再次确认停止及旧 writer 无残留后，以原备份原子恢复插件并回读摘要。保留候选版本化 worker 和所有账本作为核对凭据。记录 `rollback_start_intent` 后至多启动一次旧版本，确认旧插件摘要、同一 journal、唯一恢复 writer 和新 Feishu 心跳，保留反向结算；回退回执不授予 A/B 启动。
