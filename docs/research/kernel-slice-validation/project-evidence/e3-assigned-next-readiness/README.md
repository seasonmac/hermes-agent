# E3 · 6/1 停止后的下一对盲抽窗口

候选仍为 `67708046`。先前两次精确匿名读取分别返回 6 条和 1 条，整对在开跑前停止。已将该对的七个成员全部加入排除集，包括 B 唯一返回但未达整页门槛的成员。上一组窗口与本次预登记均没有 Mission 启动。 [上一组源回执](../e3-assigned-field-readiness/first-read-outcome.json) · [本次封存](preregistration.json)

本次真实来源预检已通过。两条冻结索引各匿名请求一次，两窗均为 6 条，既有候选投影器完整呈现，与两组历史排除集合及另一新窗均无重叠。两份原始响应及回执已封存。Mac 和 Ubuntu 的现行模板实际引用的公开 worker 均为 `c23c8cb4`，仍需换装已封存的 `aab95e07`；两端闭合 worker 的实际摘要与原记录一致。本次传输、派发、模型请求和群消息均为零。 [实际来源预检封条](source-preflight-outcome.json) · [两端文件读回](installed-worker-readback.json)

| 窗口 | 预登记 UTC 创建日期 | 来源资格 |
| --- | --- | --- |
| A | 2026-11-01 至 2026-11-22，共 22 天 | GitHub 公开开放的 `enhancement`，标题或正文匹配 `plain text`。 |
| B | 2023-07-01 至 2023-12-31，共 184 天 | Software Recommendations 高级搜索，开放且无采纳答案，标题含 `text`。 |

已启动的六对窗口与两次停止预检分别占用 GitHub 的 2024-01-01 至 2026-10-31、Software Recommendations 的 2024-01-01 至 2026-11-22，两来源各自没有可插入的日期缺口。确定性规则为 A 取 GitHub 截止预登记前一天的最新完整未用区间，B 取 Software Recommendations 不与任何已用区间相交的最新完整公历半年。A 保留可用的近期发现窗口，B 给此前覆盖不足的来源更宽的历史窗口。B 的历史创建日期和仍开放状态本身不足以证明现在的用户需求。实际主需求的证据和可交付性仍由原定验收规则核对。 [已启动窗口漏斗](../e3-funnel-audit.md) · [精确旧封条和规则](preregistration.json)

两窗保留同一编号补证、独立验收、同包未见输入及原帖规则。接口只变日期参数，按创建降序取固定第一页，各窗需恰好六条并可由钉住的 renderer 完整呈现。排除 85 个已取样身份及 16 个已知旧主需求身份，逐条核对两组排除集合的并集。任一窗资格、覆盖、身份或精确响应验证失败，整对停止。没有补页、改筛、递补或重驱。 [预登记时的只读核对结果](readiness.json)

现有离线校验器继续提供候选与 worker 摘要、历史证据解析、原生投影和新响应资格的检查。新入口只附加本轮日期规则与先前停止对的精确回执和身份封条。如下入口不取回任何来源，第二种调用只在独立许可已获得、原始响应已封存时检查所提供的只读文件。

```sh
python3 -B verify.py --stopped-archive "$STOPPED_PAIR_ARCHIVE" \
  --previous-archives "$PRIOR_EXPERIMENT_ARCHIVES"
python3 -B verify.py --stopped-archive "$STOPPED_PAIR_ARCHIVE" \
  --previous-archives "$PRIOR_EXPERIMENT_ARCHIVES" --exact-captures "$NEW_PAIR_CAPTURE_ARCHIVE"
```

源读取、远端 worker 转移、现场发送的既有许可分别适用。若后续真实响应都通过，仍应按现有协议绑定两端实际同摘要公共 worker、未改的闭合 worker、原私有组、已获准的任务特性和真实发送许可，才能把两次原始启动交给 Hermes。 [现有授权和发送检查](../e3-assigned-field-readiness/README.md)
