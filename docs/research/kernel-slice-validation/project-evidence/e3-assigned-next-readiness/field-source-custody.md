# E3 离线来源计分和原件保管

常驻候选 `e0a0ed92` 使用 SHA-256 为 `80943596402b721aaa33a8e1366440ea5d8600b9778605f0ffbf3f033ae48d36` 的公用 worker。对成功的原采集，worker 在各自节点的私有 `route.state/<digest([mission, attempt])>/` 下保留两种原件。两种路径、字节数和摘要随原采集回执保留。 [候选源锁](../../reproducibility/releases/e0a0ed92/source-lock.json) · [尝试目录](../../integration/native_mission_worker.py#L1072)

| 原件 | worker 路径与写入时点 | 已有只读读取方法 |
| --- | --- | --- |
| 原 HTTP 响应正文 | `captures/<sha256>`。在解码和投影前按原响应字节写入。 | `Route.capture(packet, capture)`。先按原尝试和回执约束路径，收存方再核对回执中的字节数及 SHA-256。 [写入](../../integration/native_mission_worker.py#L451) · [读取](../../integration/private_mission_transport.py#L231) |
| 当时提交给规划模型的 UTF-8 文本 | `excerpts/<rendered_excerpt.sha256>`。按该采集原有字符上限裁剪，随后保存见证、进度及即将交给模型的内容。 | `Route.capture_excerpt(packet, capture, receipt=receipt)`。核对原终态、角色、收据内唯一采集项和原尝试目录，再读取属主私有的原文件并检查长度和摘要。 [写入](../../integration/native_mission_worker.py#L889) · [读取](../../integration/private_mission_transport.py#L256) |

完整冷导出器复核原入站、原帖结果、独立 QA 和回放，并链接原轮次、尝试和回执。规划交接能从原生回执和已交付的研究工单核对规划观察，但这些输出均不携带 worker 的两个文件。市场捕获归档命令可收存原 HTTP 字节，目标是运行状态下的 `market-sources/`，也没有模型显示文本的副本。作者曝光评分接受单独封存的摘录目录，它只覆盖作者实际所见。规划者与作者不同时仍需收存原规划者的摘录。 [完整冷导出](../../integration/private_feishu_observation.py#L307) · [规划交接](../../integration/private_round_review_handoff.py#L43) · [市场归档](../../integration/private_market_lead.py#L95) · [作者摘录核对](field_score.py#L313)

## 获准现场终态后的保管顺序

1. 用确切部署版的 `private_feishu_observation.py` 对原控制器、原网关和原 Mission 生成完整私有冷导出。保留其独立摘要、原角色台账、轮次结果、合同、原生回执和完整档案清单。公开脱敏副本可以复查零正例的历史范围。
2. 操作者按已有读取授权在原规划节点调用 `collect_planner_sources`。入口用该轮 `planning_observations.plan_attempt` 定位原尝试和确切索引采集，读取原 HTTP 正文与实际模型文本，在原运行目录外保存为属主私有附件。正文以它的 `sha256` 为文件名，模型文本以 `rendered_excerpt.sha256` 为文件名，两个文件的权限均为 `0400`。相同原件重跑核对并沿用原文件。只接受原本机路由，读取仅针对已经落盘的原件。 [规划观察来源](../../integration/private_round_review_handoff.py#L43) · [本机保管入口](field_planner_custody.py)
3. 从原预检的历史归档复算并保留主需求摘要列表。列表的去重计数及按行排序后的摘要须与原预检封条一致。保存原冻结 HTTP 正文和 GET 回执，以及实际常驻运行见证、独立启用授权、原切换回执和签发公钥。B 另保留 A 原冷导出及原角色归档用于去重。 [预检历史集合](verify.py#L116)
4. 用 `audit_source_window` 指向已经封存的全部原件。它调用 `field_review.review_field_release` 复验原 ZIP 和非作者的独立任务，然后生成带原任务、原浏览器回执和原包摘要的来源计分。独立封存该评分输出，按既有双窗结算接口提供其文件和摘要。 [同包核验](field_review.py#L79) · [离线来源入口](field_source_audit.py#L240) · [双窗结算](pair_settlement.py#L181)

计划读取异常时，worker 在原回执记错误并跳过摘录生成。即使此前在尝试目录残留了原始字节，缺少同一原生收据承诺也无法将它归到该次规划输入。成功的候选路径已经保存两种原件。本机保管入口复用上表两个方法，在确切原节点完成读取和对账，仅写独立附件目录。读取或封存失败时，保留缺证状态。 [失败回执和保存顺序](../../integration/native_mission_worker.py#L912)

目前可用的历次真实现场归档没有符合条件的正例。下一对窗口的实际安装、逐窗授权、原运行回执与独立签发、已获准的原节点附件读回仍是现场前置。此入口的局部正例使用隔离夹具验证来源连接，原历史 B 冷导出仍给出零计分。 [原历史结算](../../unseen-text-windows/field-evidence/settlement.json) · [来源合同测试](test_field_source_audit.py)
