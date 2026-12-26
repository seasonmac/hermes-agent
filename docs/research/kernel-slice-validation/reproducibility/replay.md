# 原始 Mission 的离线重放与统一验收

2026-11-22 在同一台 Mac 的独立 Python 环境中，从干净 Git 克隆重建已部署控制器，再用冻结的私有证据重放原回调。13 个已结算 Mission 的**完整终态导出**逐个命中原版本摘要，覆盖回调、原生 worker 回执、轮次链、候选状态与最终回信。两个暂停的 Mission 重投原 nonce 与新 nonce 后再推进一次调度器，均保持暂停。15 份 SQLite 状态在重复投递前后相同，新增派工、原生或供应商请求、群发送均为零。第二次从干净克隆回放持久副本，生成了字节相同的结果文件。独立环境与原现场共用物理主机。 [构建说明](build.md) · [可核验的逐 Mission 结果](replay-verification.json)

最新 Mission `season-private-test-ae22530dfeaa18e3` 的两次调查停止和一次独立 HOLD 对应离线整句翻译、音乐下载播放、扩展捕获网页。三轮均无私有包。22 个原始供应商请求累计报告 181,315 tokens，群队列受理到终态回信为 231.265 秒，记录中有零次人工重驱。重放重新验证了触发消息、回复标识、正文摘要与原先两端原生读回记录的一致性。原端点读回发生于原现场，重放没有访问飞书。 [原生读回](../integration/season-citation-handoff-20261122-feishu.json) · [原始终态导出](../integration/season-citation-handoff-20261122-live.json)

### 接手者运行步骤

按构建说明得到干净检出的代码、验证过的运行时目录和独立解释器。取得授权后，将只读私有夹具和独立参考清单放在代码目录之外。2026-11-22 的持久夹具位于操作员账户下的 `Library/Application Support/Hermes Mission Archives/p0-20261122/private-fixture`。目录权限为 0700，证据文件为 0400。它含私有消息、合同、原始捕获及原生回执，单独保存在本机。参考清单和下列封条可用于核验授权交接的副本。 [独立参考清单](replay_reference.json)

在包含重放脚本的目录中运行以下命令。将前三个变量分别设为重建解释器、重建包目录、私有夹具目录。任意工作目录均可作为输出位置。

```sh
PYTHON="/path/to/clean/venv/bin/python"
BUNDLE="/path/to/rebuilt/ecffc4cf05c2a764f45956fbaeab1441126f54f4dcd015c90d8a3bf53577ce29"
FIXTURE="/path/to/private-fixture"
"$PYTHON" -I -B replay.py --bundle "$BUNDLE" --fixture "$FIXTURE" \
  --reference replay_reference.json \
  --fixture-sha256 8142a80d05a08481b7878cd681bc575df47c9911e793481ac2d5f6422f3c1029 \
  > /tmp/mission-replay-verification.json
cmp /tmp/mission-replay-verification.json replay-verification.json
```

本次夹具包含 561 个受摘要保护的输入，重建包有 90 个文件。验收输出文件 SHA-256 为 `de538554148e3a133a97d4fd9d95785830377239ab7946df86451f6392f81f02`。原生回执引用的旧绝对路径在文件和 SQLite 读取处映射到副本，保留原合同、状态和历史引用里的字符串及其摘要。每个 Mission 用单独的临时 SQLite 副本取得调度锁。控制器的节点标识从原始绑定记录恢复，网关认证字段使用临时随机值。 [重放入口](replay.py)

解释器用 `-I -B` 和独立的 HOME、TMPDIR、进程环境启动。运行时执行三个拒绝探针，分别尝试建立 socket、启动子进程、读取允许范围外的测试文件。探针通过后再启动可信的已封存控制器。对照实验分别改动了一份临时原生回执、最新 Mission 的预期终态摘要、预期控制器摘要，三次均以失败退出。回放前后复核所有输入文件。探针范围为这份经过内容校验的 Python 程序，并非操作系统级代码隔离。

若需从同一时间点的静止、完成 checkpoint 的原始数据重新生成夹具，可在私有证据主机上使用以下入口。它从共享数据库复制状态，按已归档 Mission 的 trigger 从网关抽取回调，逐文件复制对应的历史状态，再核对源文件摘要。原始路径属于部分历史摘要，用归档时的路径生成夹具可以复现原封条。已搬迁的接手环境可直接使用既有夹具。

```sh
python3 -I -B replay_freeze.py --shared /private/archive/season.sqlite \
  --gateway /private/archive/gateway.sqlite --states /private/archive/private-runs \
  --out /private/evidence/new-fixture
```

### 统一记分口径

每个 Mission 在结果文件的 `original_mission_scorecards` 中有一行。将 `missions` 下同名回放记录与这一行对应，即可从协议幂等、私有工单和请求者任务三个层次检查同一个结果。

| 字段 | 证据与解释 |
| --- | --- |
| `requester_task`、`mission_goal_sha256` | 请求者动作或原档只能确认的调查范围，附原群目标摘要。老案例中尚未定位具体用户动作的行保留调查范围。 |
| `gate_results` | 每一子候选的原生意见、有效准入、研发启动数与原工单独立预检。历史报告缺少的信息保持空值。 |
| `development_starts`、`package_sha256`、`frozen_order_passes` | 分别查原生研发尝试、实际包、原冻结验收。将有包、按订单通过和请求者实际完成分开统计。 |
| `stop_class`、`stop_basis` | 有能力边界依据的停止、证据不足、技术冻结、开发或 QA 失败、缩小工单后通过分别标记。未观察到市场真值的证据停止保留这一限制。 |
| `task_outcome`、`externally_confirmed_user_completions` | 针对原始任务的保守人工判读及外部用户完成凭据数。15 个历史样本的用户完成凭据累计为 0。短语表通过了工单，原始需求和同包未收录句子的反例仍显示核心任务不匹配。 [同包与原需求核查](../integration/season-demand-alignment-20261122-archived.json) |
| `seed_origin`、`operator_redrives`、`unlogged_human_assistance` | 目标由预备 peer 或人提供，另列原日志中的人工重驱次数。日志外协助缺少可审计工时，保留 null。 |
| `cost`、`runtime_seconds` | 原始请求次数、回执报告的 tokens、原生取证次数与用量未报告的尝试数。金额须账单才能核对，空值保留；时长为群工作入队到终态回信或冻结的墙钟时间。重驱等待包含在内。 |

15 个原始 Mission 汇总有 252 次已记录供应商请求、1,964,479 个报告 tokens。4 次研发启动产出 3 个包，1 个通过冻结工单的私有预检。该组历史样本未以盲测方式抽样。定性任务判断和停止依据集中在独立参考清单，程序从原始数据库与回执重算计数，再与原控制器完整导出交叉核对。 [记分实现](replay_scorecard.py) · [逐案判读与原终态摘要](replay_reference.json)
