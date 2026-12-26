# 双机 Hermes 私有市场观察

2026-11-20，Mac 与 Ubuntu 通过真实 Hermes 会话调查小型离线应用的需求。**进入独立研发准入评审的两个候选（密码强度检测、离线 CSV 查看）均得到 HOLD。12 份市场账本合计研发启动 0 次、私有成品 0 个、浏览器验收 0 次、发布前独立验收 0 次。** 另行开展的私有工程预发布正向验收使用单独的目标和账本，本报告的统计范围仅覆盖下列市场轮次。

## 各账本实绩

“成功/失败”为实际公开 GET 回执数。成功表示 HTTP 2xx 且无获取错误，其中包括搜索索引。表中“会话/回合”按独立原生 session 和原生 turn ID 计。每行的研发启动数均为零，每行金额均为 **unknown**。

| 账本 | 会话/回合 | 获取成功/失败 | Tokens | 可复核结论 |
|---|---:|---:|---:|---|
| Pilot，v3 加 v4 修订 | 7/14 | 6/2 | 80,390 | Ubuntu 派两个项目。Mac 的 Wi-Fi 二维码方向在修订后自停。Ubuntu 的离线密码强度提案交 Mac 独立评审，得到 HOLD。两次失败的原提案仍在账本内。 |
| v4 封闭规划，第 1 轮 | 2/2 | 0/0 | 3,957 | Ubuntu 将本规划会话的零读取额度理解为后续研究员也无法读取，自停，零派工。 |
| v4 封闭规划，第 2 轮 | 2/2 | 0/0 | 3,848 | Ubuntu 再次以无可用来源额度为由自停，零派工。 |
| v4 开放规划，第 1 轮 | 1/2 | 0/0 | 6,088 | 两次原生响应都选了 URL。首条超出单次 URL 上限，末条带额外说明字段，触发协议拒绝。零抓取，原始编号以技术失败结清。 |
| v5，第 1 轮 | 2/4 | 2/0 | 16,575 | Ubuntu 获得两个 GitHub API 搜索结果，认为分账、配色对比候选只有单个贡献者表达意愿，自停，零派工。 |
| v5，第 2 轮 | 2/3 | 2/0 | 9,820 | 电池健康、饮水提醒的搜索结果分别命中硬件 PR 和音乐讨论，Ubuntu 自停，零派工。 |
| v6，第 1 轮 | 4/7 | 5/1 | 27,986 | Ubuntu 派 Mac 查一手请求。Mac 查到单人提交、缺乏其他用户印证，自停。Ubuntu 原汇总触及输出上限，改由同一 lead 的一次简短汇总修订结清。 |
| v6，第 2 轮 | 2/4 | 4/0 | 19,824 | Ubuntu 查 PowerToys、BinaryEye 原讨论，判断已有桌面与 Android 工作流不足以支持拟议用途，自停，零派工。 |
| v7，第 1 轮 | 2/4 | 4/0 | 27,698 | Ubuntu 查 Expensify 原 issue 和评论，发现产品内导航故障、机器人及开发者对话，自停，零派工。 |
| v7，第 2 轮 | 2/5 | 3/0 | 35,149 | Ubuntu 连续按番茄钟、Markdown、闪卡题词检索，判断实际命中记录不足，自停，零派工。 |
| v8，挂接 v7 第 2 轮的 Mac 第二意见 | 1/2 | 0/0 | 7,050 | 首条是 456 字节的协议外叙述，纠正回合 HTTP 200、`finish_reason=stop`、可见正文 0 字节，原生回合未完成。父任务记录技术失败，无有效第二意见。 |
| 独立 CSV 市场评审 | 2/4 | 2/0 | 15,220 | 操作方引入一条工程线索。Mac 独立取证并提案，Ubuntu 以缺少可归属的实际用户报告为由给出 HOLD。门禁记录 `current_pass_required`，零研发启动。 |
| **合计** | **29/53** | **28/3** | **253,605** | **53 次 provider 提交。输入 233,655 tokens，输出 19,950 tokens。** |

9 份有效原生规划中，2 份合计派出 3 项调查，7 份选择零派工。3 个受派项目中，2 个由研究者自停，1 个获得独立 HOLD。v8 是另计的一次停止复核。CSV 由操作方单独引入市场评审，占第 2 次正式 HOLD。3 次失败获取分别来自 pilot 的两次 Reddit 403 和 v6 的一个仓库 API 404。31 次获取覆盖 31 个不同的实际请求/结果 URL；HTTP 200 本身不能证明市场需求。所有 token 来自各独立会话末端的累计计数。账本未提供可核验的实际账单金额。

## 原始证据与人工介入

- **Pilot 的准入决定。** Mac 审核指出，密码强度提案引用的是通用搜索页，未取得支持该痛点的具体用户请求，也未核实现成离线工具这一排除条件。审核回合为 `hm-80a832531899c14ee878aabee9be3d75a6042ccb003ea515827e41676be9fa25:5d2ae195-8a5d-4dc2-8342-35a412597962:323b9686`，审核理由 UTF-8 SHA-256 为 `cfd0ea15d630d5a9b7b5374825382865a33f8d0306da865d599f6dbdcc463e05`。[提案实际引用的搜索页](https://github.com/search?q=offline+mobile+web+app+tool+daily+life&type=issues)
- **一手记录。** v6 的 Mac 于 11:39:14 UTC 取得 Kojima #11 正文，SHA-256 为 `dbbb20182b390bdf12fb20df5eecd7bbb749bd723dc30436fa118be13a39cfd6`。v7 的 Ubuntu 于 11:50:07 UTC 取得 Expensify #104161，正文 SHA-256 为 `9b4910f59fbea940213e1b6e776c03e9eae1b906363f8970059a6be9463ba4f6`，并于下一秒取得评论。链接可查看原记录，摘要对应当时保存的响应字节。[Kojima #11](https://api.github.com/repos/rexxAman/kojima/issues/11) · [PowerToys #18596 的评论](https://api.github.com/repos/microsoft/PowerToys/issues/18596/comments) · [Expensify #104161](https://api.github.com/repos/Expensify/App/issues/104161) · [当次评论页](https://api.github.com/repos/Expensify/App/issues/104161/comments?per_page=10&page=1)
- **恢复和协议修订。** 操作方固定双机 worker 版本，核对原始 packet、回执、节点及哈希后，授权同一 owner 修订失败提案。Mac 可重用 5 份经过哈希校验的原始获取，Ubuntu 的无获取提案只获得有界研究。随后操作方明确各节点读取额度，修正带说明字段的读取协议，增加来源优先、议题正文及评论读取，并在 SSH 超时后重连以核验 v6 汇总失败。每次修订都保留原生失败记录。
- **停止复核。** 操作方给原 v7 父任务追加一次独立 Mac 调查授权，允许其自行同意停止或在浏览真实请求后提案。v8 末轮为 `hm-ae95b5859bc687c170b9d6c8c4e371fb5af90f234b57485fe666b0d1673196e9:8bbee614-58ff-4ed7-bba9-8aed0db23f86:0e06b2b5`。两次 provider 请求均有回执，查回原节点终态后记为 `independent_worker_failed_without_opinion`。候选、来源、投票及原生文本均取自实际参与节点。

- **独立 CSV 市场 HOLD。** 新市场账本只引用原工程提案的不可变指针。Mac 实际读取 RFC 4180 原文（12,931 字节）与 W3C 的 UTF-8 BOM 说明（9,676 字节）。Ubuntu 判断这两份资料能够说明格式和编码问题，尚缺提案自己要求的、可归属到实际用户的移动或离线 CSV 查看困难报告。评审回合为 `hm-e64f586837502a18a6272dba108807988762c54d37c28412367eb35ca15ec694:cdc57377-bec6-43af-a25c-6a8951a77b29:d508cf34`，审核理由 SHA-256 为 `96f95e4cd028f13cdf3a70a277d9c62f4e99f0776411d74752d14a38a0116706`。两份响应原始字节、冻结提案与独立裁决已核对。[RFC 4180](https://www.rfc-editor.org/rfc/rfc4180.txt) · [W3C BOM 说明](https://www.w3.org/International/questions/qa-utf8-bom.en.html)

## 去重与重跑核验

各行分别从 SQLite 的 attempts、独立评审决定和研发启动记录，以及该账本的 worker receipts 复核。29 个 session ID、53 个 turn ID 和 53 个 provider 提交标识分别全局唯一。父组合中嵌入的 pilot 快照和汇总副本不另计。v8 沿用 v7 第 2 轮的父 Mission ID，仅统计其专属子账本中的 1 个新 session。CSV 只计 Mac 提案和 Ubuntu 市场评审两个新 session；工程提案来源、工程验收和工件均不计入。

Pilot、v5 的两轮、v8 和 CSV 共 5 份账本在原状态上比对了重跑前后的独立基准。CSV 入口命中已结清结果，复核时关闭了 worker 调用。其余 7 份以已结清账本副本执行组合重跑，worker 边界设为一旦调用即报错。两组逐账本比对的 session、原生回合、provider 提交和研发启动均新增 0、缺失 0。v4 开放规划的副本返回原有的 `superseded` 状态。仓库内保留逐账本的脱敏证据，包括原回执摘要、单会话用量、公开来源获取时间与哈希、两次独立裁决原文和重跑差额。[12 份账本证据](private-market-evidence.json) · [只读证据导出器](private_mission_observation.py) · [组合执行入口](private_mission_portfolio.py)

<details>
<summary>账本定位</summary>

| 阶段 | Mission ID |
|---|---|
| Pilot | `season-private-acceptance-9bd84307` |
| v4 封闭规划 | `private-3503042b9e23ee08bf6121df.r1`、`.r2` |
| v4 开放规划 | `private-b9c7c22b219904cd0e2d2808.r1` |
| v5 | `private-14a6723e38b599bb27c8fa32.r1`、`.r2` |
| v6 | `private-fb11bafec4532ff2a2a55a7e.r1`、`.r2` |
| v7 | `private-03e18033e14c820336cb6257.r1`、`.r2` |
| v8 第二意见 | 父任务 `private-03e18033e14c820336cb6257.r2`，专属子账本 `private-03e18033e14c820336cb6257.r2.1` |
| 独立 CSV 市场评审 | `market-lead-6acebd7987b4daadb962463d` |

</details>

## 后续公开市场观察（11 月 20–21 日）

上表统计最初 12 份账本。后续两批新观察采用 Software Recommendations 与 Hacker News 公开来源，原轮及其第二意见合计 7 个原生会话、15 次模型请求、73,910 tokens 和 13 次公开读取。首批的离线地图问题已有多条实际产品建议；这些历史答复只能说明当时列举的方案。第二批按事前冻结的时间区间取三条未答问题、三条有采纳答案的问题。原轮直接覆盖三篇正文和一份完整回答列表，两次变动筛选条件的查询被排除。[原轮覆盖逐项核对](private-recent-sample-coverage.json)

同样本补证复用六份原始响应，新增八次匿名 GET，构成 14 份经过 SHA 核对的材料。两台模型均收到了六题的全部正文与四篇回答，并分别得出停止的结论。三个有采纳答案的问题分别涉及 FAQ、需求管理和线框图；无答复的问题涉及云端照片迁移、长期归档和隔离 C++ 开发环境。停止适用于这组证据及当前私有离线应用约束。补证复核单计三次模型请求、24,098 tokens，模型新增 GET、正式准入投票、研发及 QA 均为零。准入前停止和历史两个正式 HOLD 在账本中分别记录。[回执摘要、范围与计数](private-public-demand-observation.json)
