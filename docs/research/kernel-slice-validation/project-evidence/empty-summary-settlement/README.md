# 原生摘要零正文后的技术结算

`bcceea81` 的窗口 A 已封存为未回复的历史现场。Mac 原主理人的闭合摘要只有一次供应商响应，HTTP 200，`finish_reason=stop`，可见正文零字节，无工具调用。旧控制器能查询同一原生回执，但摘要保持 `unknown`，六次控制器回查后技术终止。研究未通过前置原文核验，研发、打包和私有预检均为零。[真实终态](../../unseen-text-windows/field-evidence/A-summary-terminal.json)

新合同的 `group_empty_summary_settlement_v1` 依赖账本摘要协议。它只接受可核验的原主理人、原任务、原闭合请求、原 worker 和单一零正文终态。由一致的已冻结台账生成技术回复，明示摘要失败，同时列出可核实的研发和私有预检结果。原始回执若有字节冲突、发送事实欠缺或执行不明，则仍保留原证据和待核对状态。

对 A 的 15 项原始文件校验摘要后，在隔离副本只增加候选开关，从真实原始回执还原失败状态和技术回复，随后复验一致。模拟查询使用同一原回执，模型新增调用、提交和外发均为零。完整本机回归覆盖发送端确认丢失后重用原帖和同一 UUID、封存回执冲突、冷检查不再派工和已验收成品保留。当前缺口是自然触发该故障时的真实两端回信。[原件离线验证](window-a-replay.json) · [回归用例](../../integration/test_private_empty_summary.py)

`c7ffb979` 已部署至 Mac 私有控制器，仅对后续合同启用本规则。部署前后保持 27 条历史 Mission、两端 worker 与默认文件验收范围一致。96 文件隔离复建验过 1,117 份封存输入，127 个定向测试文件共 735 项通过。A 的未回复终态保持封存。[部署](deployment.json) · [复建](../../reproducibility/releases/c7ffb979/rebuild-proof.json) · [联合回归](integrated-tests.json)

```sh
python -I -B replay.py "$AUTHORIZED_FIELD_ARCHIVE" "$SEALED_BCCEEA81_DIRECTORY" "$CANDIDATE_INTEGRATION_DIRECTORY"
```
