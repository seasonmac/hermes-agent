# 67708046 双窗口现场预登记

预登记阶段未访问网络。候选 `67708046` 的本地源包及两个 worker 的期望摘要已核验。预登记时的状态为 `send_ready=false`。 [窗口承诺](preregistration.json) · [只读核对](readiness.json) · [候选复建](../../reproducibility/releases/67708046/rebuild-proof.json)

**首次读取已经结算。** 2026 年 11 月 23 日 13:16（北京时间）两处公开索引各匿名读取一次，均返回 HTTP 200。A 首屏 6 条，候选投影器显示 6 条且与既有成员及已知主需求无重叠。B 只有 1 条，整对按预登记规则停在预检。没有递补、重读、部署或启动 Mission。原始响应及回执另存本机仅所有者可读档案。 [实际预检封条](first-read-outcome.json)

| 窗口 | 固定 UTC 创建日期 | 冻结来源及筛选 |
| --- | --- | --- |
| A | 2026-10-01 至 2026-10-31 | GitHub 搜索，公开、开放、`enhancement`、标题或正文匹配短语 `plain text`。 |
| B | 2026-11-01 至 2026-11-22 | Software Recommendations 高级搜索，标题含 `text`、开放且无采纳答案。 |

GitHub 样本接在同来源过去的 9 月 30 日截止日之后。Software Recommendations 样本接在先前未启动预检的 10 月 31 日截止日之后，并提前一天止于预登记日期。两窗所在日期、接口和查询字符串在取回前冻结。保留来源按创建时间降序返回的第一页，各窗恰好六条，整页按原顺序接受。覆盖未知，包括近期 B 可能不足六条。若出现不足、来源漂移、成员重叠、读取或投影失败，保存该次失败并停止本对窗口。没有递补或调筛。 [过去空窗](../../capability-filtered-2024-windows/field-evidence/prior-empty-window-preflight.json) · [12 窗投影漏斗](../e3-funnel-audit.md)

## 何时可以进入现场核对

1. 在取得指定来源读取范围后，用预登记的两个精确 URL 各取得并封存首个有效响应，保留请求及最终 URL、HTTP 状态、是否截断和响应体摘要。操作者只处理数量、资格和摘要，候选需求仍由 Hermes 自主选取。实际响应经过 `67708046` 公共读取 worker 的相同投影器，两窗各需呈现全部六条。只读去重对照六组旧盲样本、未启动预检已封存成员及原证据索引，当前基线为 78 个已取样位置和 16 个已知此前主需求身份。真实成员的交集目前未知。 [可执行离线核对](verify.py)
2. 在取得单一远端公共读取 worker 转移授权并完成部署后，使用现有只读节点探针核对 Mac `custom/glm-5.3` 和 Ubuntu `alibaba-cn/glm-5.2`。两端实际公共 worker 必须为 `aab95e07…`，闭合 worker 为原 `e1ab709a…`，控制器进程树为完整 `67708046…`。核对原私有双节点名单、两端 Feishu 连接和作用域、路由摘要、预算和未结任务，确认本次唯一触发未被消费、两个新 Mission 均未启动。从已认证的历史快照提取的期望不能代替这次回执。 [期望摘要](preregistration.json) · [上一组只读健康事实](../../unseen-text-windows/field-evidence/seals.json)
3. 单独冻结现场特性范围。启用 `group_proposer_assigned_reads_v1: true` 仅限这两个新合同。若本轮明确获准启用 `private_file_acceptance_v1`，也只在这两个合同固定。保留默认模板以及既有预算、关闭范围和其他条款。读取范围、worker 转移及现场发送各取其明确授权，预登记不创建发送标记。 [候选行为](../e3-funnel-audit.md) · [文件验收合同](../browser-file-capability/README.md)
4. 在单独审查实际发送前，将确切采样和成员摘要、现用控制器与两端路由摘要、两份冻结合同和同一个带测试标记的历史目标摘要绑到唯一协议摘要。在各自启动前保存签名渠道原基线，检查无原帖或既有派发。获准后按现有方式各发送一次，A 真实结算后才可发送 B。保留原输入、收件和回复关系，两端能回读时独立核对；技术停止保留原回执和原因。原始任务的确切签名包、开发前封存的非作者未见输入和同包通过各要单独验真。 [上一轮原帖与候选包门槛](../../unseen-text-windows/field-evidence/settlement.json)

## 离线核对入口

```sh
python3 -B verify.py --previous-archives "$ARCHIVE_ROOT"
python3 -B verify.py --previous-archives "$ARCHIVE_ROOT" --exact-captures "$CAPTURE_DIR"
```

第二条命令只处理已经通过授权取回的 `A.json`、`B.json` 和其 `A-source-receipt.json`、`B-source-receipt.json`。文件由操作者在私有目录封存成只读文件。回执字段为 `requested_url`、`final_url`、`status`、`truncated`、`body_sha256`。输出只有形态、数量、成员摘要，原始内容只送给固定版本的投影器，脚本没有取回或发送入口。两组惰性夹具各验证了六条可见和五条拒绝，真实预检仍待授权取得响应。这个入口不签发许可，也不把提供的本地回执当作两端的实时状态。 [核对脚本](verify.py)
