# P0 验收记录：可复建的控制器与两次自主交付试验

## P0 一 · 从干净检出重建并回放

第二个环境在同一台 Mac 的独立 CPython 3.14.9、空 HOME 和全新虚拟环境中建立。接手者可以克隆自包含 Git bundle，从封存的两份开发源码重建控制器。90 个发布文件与现场逐字节相同，85 个 Python 模块均从重建目录导入。现场 release 的 SHA-256 为 `ecffc4cf05c2a764f45956fbaeab1441126f54f4dcd015c90d8a3bf53577ce29`。Linux 从零重建的可移植性仍未实测。[可克隆套件](kernel-slice-validation/reproducibility/controller-replay-kit.bundle) · [构建步骤与依赖](kernel-slice-validation/reproducibility/build.md) · [验证记录](kernel-slice-validation/reproducibility/rebuild-proof.json)

对 13 条已结算的原始 Mission，完整回放结果与各自历史导出相同；对另 2 条技术阻塞的 Mission，调度器检查后仍停在原状态。原种子重复投递和更换 nonce 的重复投递均新增 0 次派工、0 次模型请求、0 条群消息。独立检出再次使用持久私有夹具回放，561 份输入保持原样，15 条结果与前次回放逐字节一致。旧的词表应用仍记作“通过原工单预检，未满足整句翻译任务”。[回放与完整性对照](kernel-slice-validation/reproducibility/replay.md) · [逐 Mission 记分](kernel-slice-validation/reproducibility/replay-verification.json)

## P0 二 · 预先封存的自然发现试验

先固定 release、同一条中文通用目标、来源、排序、每个窗口最多六条以及通过标准，然后匿名获取并封存原始索引。A 来自 2025 上半年 GitHub 的开放 enhancement issue，检索标题或正文中的 offline；B 来自 2025 下半年 Software Recommendations 的未答问题。两边都取按创建时间倒序的第一页。历史归档能提取到的 5 个已提案主记录标识与这 12 个成员没有重合。这个核对范围不含模型预训练知识。[试验协议与完整目标](kernel-slice-validation/source-windows/protocol.json) · [索引成员与摘要](kernel-slice-validation/source-windows/membership.json)

每个窗口使用全新 Mission、空的历史需求快照。Ubuntu 机器人在 season 群各发一次相同的测试目标。专用桥在入口处按该条真实投递绑定各自的来源配置，随即恢复原服务，由原版控制器接手。Codex 负责封存和观察；具体选题、工单、评审和停止决定出自两台 Hermes 的原生回合。通过条件要求两个不同的原始任务、精确可追溯的私有成品，以及非作者用开发者未见输入完成原用户任务的执行回执。[双机身份、版本和实验配置](kernel-slice-validation/source-windows/field-evidence/seals.json)

### A · GitHub

Mission `season-private-test-fb7b195aa52586da`。原生读取的 6 个成员与封存一致。Mac 规划，Ubuntu 调查。Mac 对两份工单分别作出 HOLD，账本的有效准入也都是 HOLD。第三轮同伴复核停止，原帖回复送达，两端均读到相同回复。

| Hermes 选中的原始任务 | 本轮能够验证的范围 | 停止的依据 |
|---|---|---|
| readme2pdf #2，在缺网时使用 README 转 PDF 工具 | 能用 DOM 验 Markdown 预览 | 工单要求的真实浏览器打印动作无法由当前预检观察，未证实离线导出。 |
| areg-sdk-tools #322，在已有查看器中浏览、过滤离线日志库 | 可对嵌入的示例 JSON 做树形筛选 | 实际请求依赖读取 SQLite 日志和同步活动查看器。示例树无法接受用户的真实日志。 |

两个具体 HOLD 有依据。对整个窗口的判断保留疑问：末轮复核以外部 AI 依赖概括另一条分阶段项目请求，而原文第一阶段也列有学习路径、测验和积分。现有材料不足以判断单独交付这部分能否满足请求者。窗口里所有可行需求是否已被排除，仍未获证。[逐轮记分](kernel-slice-validation/source-windows/A-scorecard.json) · [原生回执与双机回读](kernel-slice-validation/source-windows/field-evidence/A-operations.json) · [冷回放](kernel-slice-validation/source-windows/field-evidence/A-cold.json)

### B · Software Recommendations

Mission `season-private-test-26a430c167afc408`。原生索引三次完整读取均与预先封存的 6 个成员按序相符。三轮均调查 #95026。请求者需要一个适用于 Windows 11 的轻量 Markdown 工具，可用真实本地 `.md` 文件存储笔记，同时支持双向链接和反向链接面板。工单将验收限制在会话内的链接与预览，真实文件和重新打开后的持久化始终缺少验证。

| 轮次 | 原始回执所示的情况 | 有效决定 |
|---|---|---|
| 1 | 提案引用 2 个 URL，补正回执提交 3 条选段记录，其中问题正文的 URL 出现两次。 | 引文选择数与原提案引用不一一对应，独立准入评审未启动。 |
| 2 | 提案只引用 1 个 URL，补正仍为同一 URL 提交 3 条选段记录。 | 再次停在证据交接。 |
| 3 | 一手问题身份已核实。Mac 给可测的链接功能 PASS，旧疑点仍在，没有独立新证据证明缩小工单能满足原用户。 | 有效决定为未准入，研发启动 0。 |

这个窗口同时暴露了两类问题。一是确实读到了原文，研究者却没有按交接合同把每条引用绑定到一个选段。二是重试消耗了三个调查轮次，却始终没有解决原需求对本地文件的要求。现有回执支持拦下这份工单，对其余五条需求的可行性仍无结论。[逐轮记分](kernel-slice-validation/source-windows/B-scorecard.json) · [原生回执与双机回读](kernel-slice-validation/source-windows/field-evidence/B-operations.json) · [冷回放](kernel-slice-validation/source-windows/field-evidence/B-cold.json)

### 两个窗口的退出判定

| 台账事实 | A | B |
|---|---:|---:|
| 已认证种子 / 登记的原帖回复 | 1 / 1 | 1 / 1 |
| 调查轮数 / 不同正式调查对象数 | 3 / 2 | 3 / 1 |
| 研发启动 / 私有包 / 原工单预检通过 | 0 / 0 / 0 | 0 / 0 / 0 |
| 成品上经非作者未见输入验证的原用户任务 | 0 | 0 |
| 模型请求 / 公开读取 | 18 / 8 | 23 / 11 |
| 回执报告 tokens | 119,621 | 175,447 |
| 群任务受理至原帖回复 | 229.181 秒 | 367.937 秒 |
| 人工重驱 / 重投新增动作 | 0 / 0 | 0 / 0 |

两次运行都能由一条通用目标驱动至终态，Mac 和 Ubuntu 分别从飞书回读核验了原消息、回复正文和回复的父消息标识。回复条数取自控制器台账；可选的飞书全线程枚举未提供计数。两条任务共 41 次模型请求、19 次公开读取、295,068 个报告 tokens；实际金额未取得账单。签发渠道没有新增私有包。没有成品可供非作者用未见输入验证，**首批目标场景正向验收为 0/2，第二项 P0 仍开放**。本轮保留两个终态；没有替换窗口、重开任务或把原生 PASS 计为交付。[A 的现场核验](kernel-slice-validation/source-windows/field-evidence/A-operations.json) · [B 的现场核验](kernel-slice-validation/source-windows/field-evidence/B-operations.json)

下一阶段最小可回归的问题已有原始回执：让补证的原作者能区分“一条引用需要一份选段记录”和“同一段材料支持多项判断”；重复调查时，把本轮能获取什么新证据、它能解决哪条旧疑点交给规划者。对能力超出边界的任务，仍须写明缺的是哪项真实输入、执行能力或可观察输出。两次用过的窗口可以回放历史故障；今后的正向验收需要新的预注册窗口。

### 接手者复核本次实测

`source-windows/audit.py` 可直接把受限归档中的原始索引字节、原生读取、逐轮结果、群回复与冻结的成员摘要重新对账。下面的命令从仓库根目录运行，不访问飞书、供应商或实时 Mission 数据库。

```sh
windows=docs/research/kernel-slice-validation/source-windows
archive="$HOME/.hermes/mission-bridge-season/experiment-evidence/season-p0-two-windows-20261122"
scratch=$(mktemp -d)
for label in A B; do
  python3 -B "$windows/audit.py" "$label" --ops "$archive" \
    --state "$archive/private-runs" --output "$scratch/$label-scorecard.json" &&
    cmp "$scratch/$label-scorecard.json" "$windows/$label-scorecard.json" || exit 1
done
```

私有归档包含两个 Mission 的原始回调、共享台账对应行、原生索引、已结算的工作目录，以及一份可移交的构建套件。历史 15 条 Mission 的原始私有夹具单独保存。公开可读的来源响应会随时间变化，复核本次试验应使用封存字节。[封存入口](kernel-slice-validation/source-windows/freeze.py) · [只读对账入口](kernel-slice-validation/source-windows/audit.py)
