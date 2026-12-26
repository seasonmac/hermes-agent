# 补证修复与重新选题验收

## 从原始 Window B 回执复现

两次补正都由原调查者 Ubuntu 执行。第一轮有 2 条引用，选段出现次数为 2、1。出现 1 次的索引引用还用错了 JSON 路径，把数组行当作对象。第二轮有 1 条引用，回了 3 个选段。第三轮 Mac 的独立意见为 PASS。三轮都指向同一份 Markdown 笔记需求，新抓取的响应摘要不同，冻结的标题和正文摘要相同。第三轮的有效结果仍是未准入，0 次构建。[原控制器的回放](kernel-slice-validation/integration/archived-window-b/original-raw-result.json)

修复允许原调查者再进行一次受原预算约束的补正。它会收到逐 URL 的缺失、重复和无效选段诊断，以及原来实际读到的内容。补正只能提交一条有效选段给每条引用，已核验的条目保留。准确性、可见性、原提案哈希和后续独立评审仍需通过。

新一轮开始时，原规划者会看到已调查的请求、此前疑点和各自行的回执摘要。规划者可以换题，或者提供与此前疑点绑定的新证据供调查。如果可识别的派工再次选择同一需求且没有这种证据，控制器在派工前拒绝，原规划者可用剩余轮次换题。连续重复或额度耗尽时，原群消息收到缺少新证据的终态理由。无法从规划回执识别主请求时，仍由后续独立复核识别重复。[引用修复实现](kernel-slice-validation/integration/private_proposer_citation_repair.py) · [规划与停止实现](kernel-slice-validation/integration/private_repeat_replan.py)

## 回放与部署

用隔离的解释器和 652 份封存文件运行两版控制器。15 条已结算和 2 条冻结 Mission 的回放结果与记分逐条相同。Window B 的 45 份文件保持原样。用原生回执中的真实捕获字节做反事实核对，两个补正包都定位到了问题，符合约束的测试选段通过原有的严格证据校验。原来失败的原生回执依然失败。后两轮的原规划回执会在派工前命中重复条件。反事实仅验证证据对齐和派工护栏，不计入任何真实构建或预检。[候选版逐轮回放](kernel-slice-validation/integration/archived-window-b/candidate-raw-result.json) · [回放入口](kernel-slice-validation/integration/archived-window-b/replay.py)

专用 season 控制器已部署 `ebc954fbf3e588566509663c89d7a8aa2369eae1c47b97d3b8191c7995f550d3`，两项修复由新 Mission 的冻结配置启用。上线检查核对了旧共享账本、网关账本及历史工件摘要，也留下了可回滚的原服务配置与控制数据库备份。最终版本通过仓库运行器的 446 项协作与飞书回归。[部署凭据和文件清单](kernel-slice-validation/integration/archived-window-b/deployment-proof.json)

## 双机现场验收

两个窗口在打开候选正文前固定。A 取 2026 年第一季度 GitHub 的开放 enhancement issue，B 取 2026 年第二季度 Software Recommendations 的未答问题。各取按创建时间倒序的第一页 6 条，成员与上一轮的两个窗口以及现有明确提案记录不重合。每个窗口的种子内容相同，来源从各自冻结的 Mission 合同传入。专用群桥按原始投递绑定来源，然后在执行前恢复默认控制器。早期样本只能用于历史回放，申请者任务的正向交付需要来自本次新窗口。

### A · GitHub

Mission `season-private-test-8a4cf86b2a1b336b` 历时 218.667 秒。Mac 连续三轮决定不派工，Ubuntu 各自独立复核停止，最终原帖回复送达。两端读回并核对了父消息和正文。已认证的索引字节与预封存的 6 条成员逐项匹配，但给模型看的投影只显示了 4 条。Hermes 对可见的四条来源取得原文后，发现它们分别超出授权范围、依赖实时服务器、依赖第三方服务，或属于现有分析流程的性能改造。两端最后尝试从同一固定索引另取一页，访问校验在发出请求前拒绝了这些变体。剩余两条超出投影的记录没有调查结论。三次复核均未取得足够依据提前结束全窗口，调查按原轮次上限退出。引文补正与重复派工护栏在这个窗口均未触发。台账记录 0 次研发、0 个私有包和 0 次预检，19 次模型请求、10 次公开读取和 162,315 个报告 tokens。[A 记分](kernel-slice-validation/fresh-source-windows/A-scorecard.json) · [A 双机回执](kernel-slice-validation/fresh-source-windows/field-evidence/A-operations.json)

### B · Software Recommendations

Mission `season-private-test-bdfae0e00c68bb7b` 历时 199.528 秒。原生索引投影显示了全部 6 条。Hermes 逐一打开了三条原文，分别要求向 Chromecast 投屏、使用实际浏览器文件系统句柄处理任意大小文件并跨 Node 和浏览器流式转码，以及将外部整页网页保存为保留可选文本的 PDF。这些动作超出了当前离线 DOM 预检能直接验证的范围。其他三条经过标题和索引摘要筛选，未逐条打开原文。三个复核回合都未提供提前结束全窗口的证据，最后按原轮次上限退出。原规划者没有派发产品任务，Ubuntu 在三个原生回合复核停止。台账记录 0 次研发、0 个私有包和 0 次预检，14 次模型请求、8 次公开读取和 89,603 个报告 tokens。[B 记分](kernel-slice-validation/fresh-source-windows/B-scorecard.json) · [B 双机回执](kernel-slice-validation/fresh-source-windows/field-evidence/B-operations.json)

### 退出结果

两台 Hermes 都从一条通用群目标自行完成规划和停止复核。每个 Mission 有一次认证种子和一次登记的原帖回复，Mac 和 Ubuntu 均验证了原帖、回复内容和父消息关系。两次冷回放的共享 SQLite 状态一致，新增派工、发送和模型请求为零。两条任务共 33 次模型请求、18 次公开读取和 251,918 个报告 tokens。Codex 在派工后没有传递结果、修改门槛或重驱。候选未走到提案补正或重复派工，两项新机制的覆盖来自原始 Window B 回放和回归测试。[预封存规则](kernel-slice-validation/fresh-source-windows/protocol.json) · [来源成员](kernel-slice-validation/fresh-source-windows/membership.json) · [模型可见行与实际读到的原文](kernel-slice-validation/fresh-source-windows/field-evidence/source-coverage.json) · [A 冷回放](kernel-slice-validation/fresh-source-windows/field-evidence/A-cold.json) · [B 冷回放](kernel-slice-validation/fresh-source-windows/field-evidence/B-cold.json)

**本轮正向交付验收仍为 0/2。** 没有成品可供非作者用未见输入执行原任务。新的实测证明了双机可以自主完成并回报停止。对 GitHub 窗口，索引投影遗漏的两条记录使整个窗口的证据覆盖仍不完整。下一项已有直接回执支撑的工程工作是让 Agent 在既有预算内读取封存索引剩余成员，同时维持真实原任务与未见输入的独立验收门槛。
