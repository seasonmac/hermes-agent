# Agent 自进化与群体智能演进研究

2026-11-18 · 研究、待采纳的 v1 协议、P1 离线对照与 P2 账本验证。

建议从**可验证的技能与协作策略迁移**开始：运行时保持授权、验收、计费和恢复规则稳定，Agent 在隔离环境中提出改进，经过独立评估后，以不可变能力包传播给后续会话。群体的价值在于积累互补能力、共享有效经验并减少重复失败，不在于让每项任务都由多人讨论。

- [群体演进协议 v1 提案](proposed-v1.md)集中定义待采纳的对象、评估、晋升、迁移和回滚。
- [完整分析](report.md)覆盖 11 个论文／项目的机制、证据、开源边界、横向比较，以及对 001～008 的逐章映射。
- [宽覆盖调研](SURVEY.md)保留文献清单与历史设计方案。
- [逐项方法图解](illustrated.md)：paper-comic 方法总览与解释。
- [图片浏览页](gallery.html)：本地打开即可查看全部讲解图。
- [来源与版本记录](sources.md)：论文版本、官方仓库、已检查源码和安装信息。
- [绘图提示词](prompts/)：每张图的可复用内容规范。

[现有研究入口](../README.md)中的 000～008 定义当前架构合同。

## 离线 P1 fixture

以下命令在仓库根目录运行，使用 Python 3.11+ 标准库。`prepare` 仅取得预注册协议和开发集。它跑一次基线和两个候选，以开发质量、成本、配置顺序依次择优，把一个候选连同运行代码 hash、评分条件和保留集的字节承诺写入新文件。`evaluate` 打开冻结计划和保留集，在来源和接收方各跑一组同结构对照。执行函数只接收冻结输入和已绑定能力配置，评分比较结构化答案与预先固定的参考答案。

```bash
experiment=docs/research/agent-evolution-2026-11-18
run_dir=$(mktemp -d)
python3 -I "$experiment/offline_experiment.py" prepare \
  --protocol "$experiment/fixture/protocol.json" \
  --development "$experiment/fixture/development.json" \
  --out "$run_dir/frozen.json"
python3 -I "$experiment/offline_experiment.py" evaluate \
  --frozen "$run_dir/frozen.json" \
  --holdout "$experiment/fixture/holdout.json" > "$run_dir/result.json"
cat "$run_dir/result.json"
```

公开文件中的题目、答案、授权和成本全为合成数据。保留集的分阶段接口用于复现数据流，实际盲测需要另行保管。收据记录每个 Attempt 的配对输入 hash、实际加载 hash、激活检查、受保护审查、质量和成本。

| 检查 | 公开 fixture 的结果 |
|---|---|
| 开发与冻结 | 基线 `2/3`。口径检查候选 `3/3`，加双来源要求的候选 `2/3`。冻结口径检查候选。 |
| 保留集 | 来源与接收方各四对，分别从 `2/4` 到 `4/4`。候选每对触发口径检查。 |
| 准入与迁移 | 首次审批前阻断候选。来源获批后，接收方仍需自己的合格结果与模拟审批。第三作用域阻断。 |
| 回滚 | 来源后续新绑定默认回到基线且拒绝明确请求回滚的候选，原在途绑定保留候选 hash。 |
| 成本 | 两个作用域各自的同量部署成本为基线 `20`、候选 `24` 个合成单位。生命周期前期成本 `173`，其中手工录入 `31`、开发探测 `54`、保留集探测 `88`。无正的单位净节省，盈亏平衡次数为空。 |

用 `scripts/run_tests.sh "$experiment/test_offline_experiment.py" "$experiment/test_kernel_evolution.py"` 验证 fixture 和账本探针的行为契约。验收包括重复运行、保留集变动及重叠拒绝、已加载未触发时的 `inconclusive`，以及已知部署成本与未知生命周期费用的区分。

## P2 内核账本验证

[kernel_evolution.py](kernel_evolution.py)复用 P1 的冻结评估。`stage` 在临时 SQLite 中登记评估 Attempt、候选和保留集承诺、评估产物摘要及 `88` 个合成工作单位。`decide` 在另一个进程重开账本，并按产物摘要接受晋升提案。使用另一个角色、传错摘要或改动评估产物都会被拒绝。重放接受时账本仍只有 2 个 Attempt 和 1 条具名接受记录。

在 Hermes 仓库根目录执行，`runtime` 指向独立运行时的实际 checkout。

```bash
runtime=../collaboration-runtime
probe=docs/research/agent-evolution-2026-11-18/kernel_evolution.py
scratch=$(mktemp -d)
python3 -B "$probe" stage --runtime "$runtime" --work "$scratch/evolution" > "$scratch/staged.json"
artifact_sha256=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["artifact_sha256"])' < "$scratch/staged.json")
python3 -B "$probe" decide --runtime "$runtime" --work "$scratch/evolution" \
  --principal operator --expect-artifact-sha256 "$artifact_sha256"
python3 -B "$probe" status --runtime "$runtime" --work "$scratch/evolution"
```

`operator` 由本地验证器提供。

## 接收方采用与撤销的离线验证

`stage --receiver-holdout-sha256` 将接收方另一份合成保留集的原字节摘要和该次运行的独立标识写入来源评估输入。先按前面的 `decide` 接受来源评估，再令 `receiver-evaluate --holdout` 读取这份独立文件。与开发及旧保留集重叠的任务会被拒绝，改题号、改引文标识或颠倒资料顺序都不能通过。接收方的 SQLite 账本和来源账本各自保存。每次重开都核对原来源 Attempt 的输入摘要及接收保留集摘要。接收评估回执包含每对 B↔D 的冻结输入摘要、实际加载版本、候选触发、受保护审查和合成用量。

从新的 `work` 目录开始。将 `receiver_holdout` 设为接收方预先准备的合成保留集路径。`runtime` 和 `probe` 沿用上一节的设置。

```bash
scratch=$(mktemp -d)
work="$scratch/evolution"
receiver_result="$scratch/receiver.json"
receiver_holdout_sha256=$(python3 -c 'from pathlib import Path; from hashlib import sha256; import sys; print(sha256(Path(sys.argv[1]).read_bytes()).hexdigest())' "$receiver_holdout")
python3 -B "$probe" stage --runtime "$runtime" --work "$work" --receiver-holdout-sha256 "$receiver_holdout_sha256" > "$scratch/staged.json"
artifact_sha256=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["artifact_sha256"])' < "$scratch/staged.json")
python3 -B "$probe" decide --runtime "$runtime" --work "$work" --principal operator --expect-artifact-sha256 "$artifact_sha256"
python3 -B "$probe" receiver-evaluate --runtime "$runtime" --work "$work" --holdout "$receiver_holdout" > "$receiver_result"
receiver_sha256=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["receiver_evaluation"]["artifact_sha256"])' < "$receiver_result")
python3 -B "$probe" receiver-adopt --runtime "$runtime" --work "$work" --principal receiver-operator --expect-artifact-sha256 "$receiver_sha256"
python3 -B "$probe" receiver-bind --runtime "$runtime" --work "$work" --slot in-flight --bundle candidate
python3 -B "$probe" receiver-withdraw --runtime "$runtime" --work "$work" --principal receiver-operator --expect-artifact-sha256 "$receiver_sha256"
python3 -B "$probe" receiver-bind --runtime "$runtime" --work "$work" --slot new
python3 -B "$probe" receiver-settle --runtime "$runtime" --work "$work" --slot in-flight
python3 -B "$probe" receiver-settle --runtime "$runtime" --work "$work" --slot new
python3 -B "$probe" receiver-status --runtime "$runtime" --work "$work"
```

本地接收方角色须按自己的回执摘要具名决策。撤销与取消尚未领取、无执行记录的候选 Attempt 一起入账。取消保留原输入摘要并解除该任务的合成准备额。已领取或启动的 Attempt 保留原绑定，已启动的回归任务按原输入摘要与候选版本完成。撤销后，新绑定默认回到仍有效的基线，并拒绝明确指向候选的请求。此回归使用一个宿主上的两个临时 SQLite 账本和确定性执行器。真实接收节点、独立保留集保管、认证授权、原生接入、实际费用和现场撤销仍待取证。[离线接收回归](test_kernel_evolution.py) · [演进协议](proposed-v1.md)

## 正常 Gateway 的本机加载与撤回

`receiver_native_probe.py` 在一次普通 Hermes Gateway 的隔离运行中，使用两份封存的合成 Markdown 技能。接收方决定和确切原生输入在同一接收账本上关联。同一原始 UTF-8 文本摘要和 `input_id` 查回确切原生受理和终态，错误摘要查询为空。两份真实回环请求分别证实候选 2.0.0 和基线 1.0.0 的完整技能字节进入请求，稳定前缀一致，持久策略工具集为空。每条托管 Attempt 的合成终态和测量用量只写入同一原 Attempt，实际账单留空。[探针](receiver_native_probe.py)

撤回发生时原受理仍为 `started`，此后按原回执完成。托管的新绑定默认使用基线，显式请求旧候选时接收账本与新 Gateway 会话均拒绝。重放同一创建请求返回原会话。另一次直接对旧 Gateway 会话发起的新输入仍使用旧技能，证明生产派工必须通过同一决策和准入检查，才能把撤回约束到后续新工作。保留旧在途内容也保护了会话冻结策略和缓存前缀。

只使用无项目 `.env` 的封存源码副本做 Gateway 验证。临时 profile 的合成凭据由实际回环请求验证，系统策略限制出站及 Unix socket，额外监听守卫只允许本机回环地址。探针可用该隔离源码及确切独立运行时，通过 `python -B docs/research/agent-evolution-2026-11-18/receiver_native_probe.py --runtime "$COLLABORATION_RUNTIME"` 复跑。真实接收者、实际业务盲测、付费成本及现场撤回仍分别需要证据。[版本、网络范围及原生凭据](../kernel-slice-validation/project-evidence/o2-native-skill-load-local-20261124.json)

### 托管派工入口的部署边界

普通 Gateway 在本机实际拒绝无票 WebSocket 和无身份的浏览器票据请求。同一 UID 下另起受 Seatbelt 限制的客户端，证明其不能连接实际 `0600` 控制套接字、不能读临时 profile，并核验没有继承的本地控制文件描述符。正常受信进程仍能按两条原始输入 ID 和文本摘要查回同一终态，撤回后托管入口拒绝新候选。[本机边界凭据](native-managed-boundary-local.json)

现场路径使用独立且获准的 OS 账号及单独 Gateway。只有受信托管控制器持有原生派工票据，普通使用者和执行者经已认证外侧入口访问，回执恢复仅按原输入、原主体、原作用域查询。现有 Feishu 群任务 grant 与 A2A 转发各有自己的用途和授权粒度。若需要在共享 Gateway 及同一 owner 下强制约束旧会话，须另外覆盖新输入、改写队列与分支等原生写入口。两账号、接收节点、入口独占和真实授权均须现场复核。
