# C4 当前封存版与本地 v6 入口复核

2026-11-23 在 Mac 上从源码锁复建控制器 `c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f` 的 96 个文件。该版本对应当前控制器部署回执，SQLite 版本为 5。单独的 `python -I -B` 子进程导入相邻的本地 `collaboration-runtime`，确认 SQLite 版本为 6。两个进程分别核对 `feishu_bridge` 和 `runner` 的实际导入路径。封存版清单未包含四个 C4 业务模块。[部署回执](empty-summary-settlement/deployment.json) · [复建封条](../reproducibility/releases/c7ffb979/rebuild-proof.json) · [入口探针](../integration/test_c4_current_entrypoints.py)

| 核对项 | 实测结果 | 适用范围 |
| --- | --- | --- |
| 节点认证与明确路由 | 回环 HTTP 拒绝未注册节点、越权回调和 Router 结果扩权。将确定性路由接入原 `Bridge.result` 事务进行本地核对，首次结果只写一条原文消息和一份投影，回放返回原回执，Router 预约为零。 | 封存版和本地 v6。接缝由测试注入。 |
| 私有群研究 | 原入口登记私有队列，普通 `result` 回调被拒绝，原 Attempt 保持已领取。 | 封存版。 |
| Router 原生入口 | 将 C4 advisory Attempt 绑定到具名的 harness、node、authority 与 session，并在真实 `NativeRoutes` 注册同一传输。运行时仍返回 `adapter_unavailable`，Attempt 保持未领取，传输调用为零。 | 封存版和本地 v6。 |
| Router 恢复接缝 | 本地可信适配器夹具在原提交记录写入后丢失 ACK。以新 Kernel 打开同一 SQLite 后，真实 `runner.reconcile` 使用只查接口取得原回执。应用建议前消息为零，同一获准建议重复应用后仍只有一条消息和一份 Router 预约记录。 | 本地 v6，单独注入的离线适配器。 |
| 真实来源归档回读 | 既有 GitHub 抓取归档通过原始字节摘要和投影校验。替换临时归档原始字节时被拒绝。完整摘要提供给无来源授权的 C4 调用时，返回 `unauthorized_source_observation`，来源与失效记录均为零。 | 本地 v6，真实既有原件只读重放。 |

Hermes 标准测试入口复核 12 个文件，共 77 项通过。其中新增 9 项覆盖上述封存版和 v6 进程、认证、原事务和运行器。首次测试请求的自动审批超时，第二次同范围请求获准并执行。所有状态写入落在临时 SQLite 和临时夹具目录。来源回放没有外部 GET，其他测试只使用合成身份和本机回环，无模型调用或消息发送。

| 凭据 | SHA-256 |
| --- | --- |
| 封存源码锁 | `f59c08889c60b18f039a9928d2b537ef0b0efdaf092c91eed500e3f565b0d3df` |
| 本地 v6 `feishu_bridge.py` | `88ed5d7babbe4cd79a8178fe50f87131afb419522dd7f8b9e62a5d3571ebc5c1` |
| 本地 v6 `runner.py` | `9825d09dc0094751d62db04026a72d3638c0989b4433037a7e3778863aaf39a9` |
| 已重放的来源快照文件 | `55feae3192e28bde75e0e13e2e6abbad3b8bbab4a6e26dd97ce72c90f675cdeb` |
| 快照绑定的原始响应 | `7c18e1a01bc3d6f0ecb9d31eead5f58ae8388ae9e286eca1bac68e7a389aa6c2` |
| 本轮入口探针 | `95aa6168f9a9eae2582f67b4f54d2a90098866d8c6a72e761a4ea484f52f3dbc` |

C4 现场接入仍依赖真实个人到 Mission、动作和版本的授权映射，能绑定原调用和额度的专用 Router 传输及恢复点，以及把来源身份、版本和原始字节关联到已验收决策的可信连接器。两台实机还需同版候选和获准部署路径。[个人授权边界](c4-auth-entry.md) · [现场验收条件](c4-field-readiness.md)
