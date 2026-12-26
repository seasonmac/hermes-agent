# D5 本地定时采集

已注册 macOS 用户级 LaunchAgent `com.hermes.d5-source-capture`。该服务每天当地时间 09:58 运行。当前时区为 Asia/Shanghai，首次计划触发为 **2026-11-24 09:58（01:58 UTC）**。采集按 UTC 日期封存，入口在 2026-11-24 UTC 前退出。

2026-11-23 02:14:37 UTC 的回读显示，系统已登记 `com.apple.launchd.calendarinterval`，Hour 为 9，Minute 为 58，运行次数为 0，从未退出。两个日志为空，归档中尚无 11 月 24 日记录。配置未开启 `RunAtLoad` 或 `KeepAlive`。[日历入口](schedule.py) · [配置与时间门槛回归](test_schedule.py)

## 数据与权限

定时任务只调用既有采集器。采集器匿名请求锁定的 GitHub 和 Stack Exchange 公共索引，依据原 UTC 日事务合并历史。调度直接运行 Python，不经 Hermes Agent 回合，不读取模型凭据或写入群消息。私有状态单独放在用户应用数据目录，外层与归档目录权限为 `0700`，SQLite、日志和 LaunchAgent 配置权限为 `0600`。现有控制器与首日原件保持原样。

| 核对项 | SHA-256 |
|---|---|
| 首日 SQLite 副本 | `f1194f546d809b16d6ace3b07b094614cde30163052ed9431c8c6e3de8765f8b` |
| 首日归档窗口 | `a4533c88ab5f9b3ec74fca777b1c0b3838d7d47bfb06cdb91546fb17eb314f7b` |
| 批准的索引配置 | `ccaa9a40377ea9a57777362348ab61a2d04db495478795ba0e429fa7db832e5c` |
| 已安装的 plist | `01e1ddd50fe05c482dd7a7e06ac5ba4035da43e530c9a5fe08007c98256d4752` |
| `schedule.py`，含日历触发回执 | `be5c5dfee77a272874039029638740c798a163a28ac91d007a796a1f77066c17` |
| `observe.py`，把日历回执绑定到账本、调度输出与原始响应重放 | `643dac4bb93954c270fe64eec08471696326b283d2a327ec0edbb9241ecffd4f` |
| `daily_source_capture.py` | `ec0a182a7d1479129e204ca4fca8da1625e054a008dd9d97b8772f344fde8779` |

## 复建与核验

- `schedule.py render STATE PYTHON INTEGRATION RUNTIME_SRC` 以绝对路径生成 plist。`schedule.py run STATE --check INTEGRATION RUNTIME_SRC` 只检查导入、授权配置和归档权限。实装使用 Python 3.14.9、当前工作区的集成源码和相邻独立运行时。准备状态目录时从首日原件复制 `history.sqlite` 与 `archive`，将原索引配置放入 `channels.json`，保持 owner-only 权限。
- `plutil -lint` 通过。用实际首日副本做了导入和日期门槛实跑，退出前后 SQLite 字节与归档相同。`scripts/run_tests.sh` 的定时入口、采集和增量历史三个文件共 12 项通过。测试没有访问公共索引。[首日实跑回执](../daily-source-checkpoint.json)
- `observe.py` 只读取已加载的 launchd 参数、日志和 SQLite，核对首日封存摘要、次日唯一 UTC 窗口、请求、原始响应字节和新增记录数。它区分待执行、完整覆盖、部分覆盖和失败。在 2026-11-23T03:06:21Z 的实际读取中，首日核验通过，次日窗口和 launchd 运行次数均为 0。采集与验收回归 20 项通过。[实机待运行回执](day2-pending.json) · [只读验收器](observe.py) · [验收回归](test_observe.py)

```sh
python3 -B docs/research/kernel-slice-validation/project-evidence/daily-source-schedule/observe.py \
  "$HOME/Library/Application Support/Hermes Source Capture" \
  "$HOME/Library/LaunchAgents/com.hermes.d5-source-capture.plist"
```

现有 LaunchAgent 直接运行工作区的 `schedule.py`。在首次每日抓取前，调度进程核对 launchd 的配置路径、完整参数和当前 PID，再向 launchd 查询该 PID 的启动原因。确认是日历触发后，把 UTC 日期、运行序号、注册标识和 plist 摘要原子保存到私有的 `calendar-YYYY-MM-DD.json`，权限为 `0600`。已有当日记录时保留原件。正常采集照常执行。

终态验收自动读取对应回执，核对同一注册、运行序号和配置摘要后报 `calendar_confirmed`。如果系统在本机未给出可识别的启动原因，或回执无法存取，抓取仍继续，调度 stderr 留下简短状态。验收可结合 launchd stdout、数据库和归档报 `calendar_consistent`。已有的人工现场回读仍可通过 `--calendar-observation` 传入。

2026-11-23T03:31:47Z 只读复核确认实装 plist 摘要未变，launchd 运行次数为 0，次日窗口数为 0，首日归档通过校验。全部 24 项离线回归通过，覆盖进程身份不符、手动启动原因、回执写入失败以及已写回执保留。此轮未触发实装采集。

2026-11-23T11:51:30Z 再次核对已注册作业、原首日归档和空日志，运行次数与次日数据均为零。只有日历作业自己的回执与已核验归档、SQLite 和 stdout 的 UTC 采集时间一致，才记为 `calendar_confirmed`。实际日历启动若返回更早封存的数据，保留两个时间和已核验的覆盖结果，来源记为 `calendar_replayed`。4 个文件、26 项隔离回归通过。[时间绑定验收](test_observe.py) · [实机只读回执](day2-time-bound-pending.json)

北京时间 11 月 23 日 22:13，独立临时作业由实际 launchd 日历触发。按 PID 和按服务查询均只返回 `xpc event`，旧解析漏记回执。新解析要求已加载作业同时报告相同的直接原因、唯一日历流，并核对配置只声明已知日历入口。显式原因只接受确切日历描述，且与已加载作业的直接原因一致。22:23 复验自然触发成功写入回执。手动 `kickstart` 返回 `non-ipc demand` 且未写入回执。临时作业均已卸载，未运行采集。4 个文件、32 项回归通过。正式作业回读仍为零次运行、零第二日窗口。[实机正反例及版本](native-calendar-reason-20261123.json)

D5 已有安装和首日增量证据。下一真实日期的触发、结果覆盖及市场行为证据仍待观察。

11 月 23 日复现了晚到核验丢失早期结果的情况。新的作业运行、失败或重新注册时，launchd 摘要只反映当前作业。只读验收现使用原进程留下的日历回执，核对同一配置、确切 UTC 时刻、原归档和 SQLite 报告。在同日或次日重新注册都可复核既有结果。后续输出若重复原结果可以去重，若同一时刻的输出冲突则拒绝归属。定向 4 个文件、39 项通过，正式作业仍为首日已核实、次日未触发。[原回执冷复核与正式读回](day2-retained-readback-20261123.json)

11 月 24 日将两天的封存响应在临时库中按原 UTC 顺序重放。验收要求两份观察报告完整一致，并按原生记录身份求交集与差集。回归复现调度输出、报告及数据库能同时声称一个原文不存在的新增 ID，改后拒绝。独立重放首日真实原始响应仍为 12 条，原档及数据库摘要一致。联合 4 文件、41 项通过。锁定索引页的覆盖和同一原生身份的重复可核验，跨平台转载归并、真实受众行为另需原始凭据。02:54 实机作业仍待 09:58 初次触发。[重放、源码及实机状态](cold-delta-replay-20261124.json)

## 跨平台转载的独立归因

Stage 2 候选可在已启用原证据交接、GitHub 和 Stack Exchange 身份核验的合同上配置 `group_d5_source_republication_v1`。可信合同入口提前登记独立评审人、归因回执路径和确切 SHA-256。回执引用封存的原始响应，并精确绑定两侧记录版本、转载方明确指向一手来源的声明，以及两边相同的用户需求原文。普通链接和文字相似度只供线索核查。无法验证原始正文或规范身份时，相关归因保持待证。

归因随评审输入冻结，准入从同一封存证据核对根。已证转载归入原创链，在缺起源材料时不能取得一手或新增信用。同一链中的重复会归到同一历史需求。对合成转载的原生评审 PASS 被挡在构建前。联合 86 项通过。由封存 `d6f93a33` 独立复建的两份 `92a4a4bb` 本机候选，各有 98 个文件。27 条原始 Mission 的两份输出逐字节一致，历史业务结果保持一致。首日真实档案的 12 条没有找到合格的跨平台转载样本。实际转载、市场行为和此候选的现场接入仍待验收。[归因校验](../../integration/d5_source_republication.py) · [本机候选、回放及范围](../d5-o1-source-attribution-local-20261124.json)

## 第二日自然采集

北京时间 11 月 24 日 09:58:03，已注册 LaunchAgent 自然触发一次并以 0 退出。原日历回执、两份原始响应、SQLite 和调度输出相互匹配。将首日与第二日原始响应在独立临时库重放，第二日 12 条中有 4 条新增、8 条重复。GitHub 锁定页成功封存，Stack Exchange 覆盖为部分，D5 仍需真实跨站转载归因和真实受众行为凭据。 [自然触发与冷验收](day2-natural-20261124.json)

项目负责人和子 Agent 分别以锁定查询重读两份原窗口及四份原响应。第二日 GitHub 首屏新增 4 条、重复 2 条，Stack Exchange 首屏 6 条均与首日重复。Stack Exchange 两天均返回 `has_more: true`，第二日配额剩 299，响应未报告错误或退避。部分覆盖来自锁定查询只采集首屏。GitHub 的 `captured` 表示锁定首屏采集成功，第二日原响应报告 115 条匹配，实际封存 6 条。

两日共 24 条带正文的观察和 16 个站内身份。按现有归因合同核对原文，没有找到受支持的一手归因声明。对方平台链接及规范化后同时匹配的标题和正文也均为零。上述结果只覆盖这两日的锁定首屏。跨平台转载仍需两侧可核验的原始版本及独立归因，真实市场行为仍需获准收件人与实际任务凭据。 [原响应范围核对](day2-source-scope-20261124.json)

## 第三日自然采集待验

下一次日历触发预计为北京时间 11 月 25 日 09:58（01:58 UTC）。独立只读核验器先复核前两日封存摘要、第二日的启动注册和运行序号、原始响应与覆盖状态。第三日证据要求原作业保存与抓取时刻一致的 `calendar-2026-11-25.json`，并匹配同一天唯一的 SQLite 窗口、封存请求和响应、调度输出。随后按 UTC 顺序将三日原档重放到临时数据库，新记录按前两日已知身份的并集计算。第三日的来源覆盖与实际结果单独登记。[核验器](observe_next.py) · [定向测试](test_observe_next.py) · [到期前实机只读凭据](day3-pending-20261124.json)

同一次原作业仍运行时，SQLite 已提交而 stdout 尚未完成的第三日记录保持待核验。日志只在该运行期容许唯一一条末尾未换行记录留待下次读取。作业退出后须核对完整终态、注册身份、原始资料及独立重放。2026 年 11 月 24 日 16:14 再次只读核对实机，第三日窗口仍为零，原启用注册保留。联合 6 组、76 项本机通过。 [最新读回及复验](day3-readonly-observer-20261124.json)

```sh
python3 -B docs/research/kernel-slice-validation/project-evidence/daily-source-schedule/observe_next.py \
  "$HOME/Library/Application Support/Hermes Source Capture" \
  "$HOME/Library/LaunchAgents/com.hermes.d5-source-capture.plist"
```
