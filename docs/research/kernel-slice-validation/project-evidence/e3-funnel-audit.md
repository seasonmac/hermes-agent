# E3 十二个真实窗口漏斗与补证提前结束

截至私有控制器 `c7ffb979`，六组盲封存共十二个窗口完成唯一一次验真启动。原帖回复 10 条，双端原生回读全部一致，两窗在原评审或原摘要的技术故障后未回复。人工重驱、研发启动、签名私有成品和同包未见输入通过均为 0。E3 仍需两个不同原始需求的自主私有正向交付。 [逐窗机器证据](e3-funnel-audit.json) · [最新双窗结算](../unseen-text-windows/field-evidence/settlement.json) · [当前控制器复建](../reproducibility/releases/c7ffb979/rebuild-proof.json)

| 环节与分母 | 可核验结果 |
| --- | --- |
| 12 个窗口，72 个预封存来源位置 | 每窗均有真实匹配的索引 GET。模型可见 68/72 个位置，10 窗各 6/6。两组早期 A 窗各显示 4/6。 |
| 12 个主调查窗口 | 9 窗进入原提案。主调查产生 9 个具体提案，重新规划产生 6 个。 |
| 18 次独立停止挑战 | 17 次明确停止，1 次提出候选并进入独立评审。 |
| 9 次有界原提案补证 | 7 次取齐已授权引用的精确响应。8 次最终被前置证据检查拦下。两次启动同作者引文补正，分别得到一个成功和一个失败结果。 |
| 8 次首次独立评审，另有 2 次引文补交 | 首次回执含 4 个原生 PASS、3 个 HOLD、1 次技术失败。账本只记录 3 个正式决策，均为 HOLD。 |
| 研发、验收与交付 | 0 次研发、0 个候选包、0 个签名包。两窗冻结开启文件验收，实际文件用例和同包未见输入均未触发。 |

计数以封存的真实 Mission、回执和账本为单位。可见率统计预封存位置，仍需另外核对研究者亲读原记录和引文材料。复核时逐字节核对了十二份私有运行清单，检查 SQLite 账本完整性，并对照原帖、签名频道和来源投影凭据。早期两窗的可见身份由已验真的规划投影重算。未公开私有原文、部署路径或模型返回内容。 [第一组 A](../source-windows/A-scorecard.json) · [第一组 B](../source-windows/B-scorecard.json) · [第二组投影](../fresh-source-windows/field-evidence/source-coverage.json) · [第三组投影](../prospective-index-windows/field-evidence/source-coverage.json) · [第四组结算](../capability-filtered-2024-windows/field-evidence/settlement.json) · [第五组结算](../file-processing-windows/field-evidence/settlement.json)

## 确认的可修复路径

`8bd05353` 与 `bcceea81` 的两个独立 A 窗都为同一作者冻结了 3 个待亲读的引用，预算为 3 次 GET、5 个回合。两窗的原调查者都在第一次原生输出请求编号 1、2，收到两个完整精确响应，随后在第 2 回合提交最终证据对象，未尝试编号 3。当前 `c7ffb979` 的原有 worker 与两份现场回执中的执行文件 SHA 一致。用该锁定源码重放原始动作和最终响应，worker 接受最终对象；控制器只能以缺少精确 GET 拦截。即使给现有格式修正消耗一回合，原作者仍有额度亲自选择尝试编号 3。 [第一份现场核验](../capability-filtered-2024-windows/field-evidence/citation-audit.json) · [第二份现场核验](../unseen-text-windows/field-evidence/A-citation-audit.json) · [两份脱敏离线重放](e3-funnel-audit.json)

本地候选开关 `group_proposer_assigned_reads_v1: true` 只在新合同显式启用。它依赖已启用的编号研究与引用交接，只给同作者补证包添加 `worker_limits.require_assigned_read_attempts: true`。原作者可看见尚未尝试的编号，并在既有预算及一次原生格式修正内自行发出读取动作或明确停止。重复提交缺少待取证编号的证据会形成可判定的技术失败回执。失败、截断及不精确的 GET 继续由原字节和引用门槛拒绝。无开关的历史包、编号、提示及运行规则保持旧行为。启用前还需单独核验两端公共读取 worker 的新版本。 [Worker 合同](../integration/native_mission_worker.py) · [控制器冻结入口](../integration/private_proposer_recheck.py) · [原生循环回归](../integration/test_native_assigned_reads.py)

两份原始最终输出在开启候选开关后都触发待取证错误，补证编号 3 和作者主动停止均可按既定合同提交。离线测试覆盖限额耗尽、重复提交、来源不可用、HTTP 503、供应商零可见输出和输出上限。8 个定向文件 73 项通过。候选目前只经历本地重放和回归，现场原结算仍为零交付。 [回执、测试和源码校验摘要](e3-funnel-audit.json)

## 证据不足的现场结论

`bcceea81` 的 B 窗实际取齐两个授权地址，但一条观察把主原文端点与未授权的查询参数混在一起，缺失对获准答案端点的对应。原文和答案是不同资源。此处继续要求精确地址匹配。B 的后续独立复核有原生 PASS，账本确认同一原始需求缺少可验证新证据，第二次独立挑战维持停止。早期两个窗口也各出现一次这类有效拦截。 [B 窗计分](../unseen-text-windows/B-scorecard.json) · [早期同类复核一](../source-windows/B-scorecard.json) · [早期同类复核二](../capability-filtered-2024-windows/A-scorecard.json)

`7312df53` 的 B 窗核验了同作者选段补正，随后独立评审 HOLD，原始工单需要当时无法独立验真的文档格式语义。后续有界文本能力只覆盖 UTF-8 文件输入输出。`7312df53` 的 A 窗读到了实际原文，独立评审的补交引文不连续，另有面向新合同的原文坐标机制。第四组 B 的原生评审输出上限与第六组 A 的零正文摘要是不同技术终止，后续版本分别做了原回执回放。三窗没有提出可执行主调查，记录只支持各自样本内的停止。 [B 窗文件能力核验](../file-processing-windows/field-evidence/B-file-capability-audit.json) · [独立引文补正](independent-review-coordinates/README.md) · [原生评审技术终止](../capability-filtered-2024-windows/field-evidence/B-technical-stop.json) · [摘要零正文技术结算](empty-summary-settlement/README.md)
