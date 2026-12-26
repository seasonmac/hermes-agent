# C3a/C4 台账 v6 回退预演

以已封存的 `2c2a12b4a15cedf73f7160b967db0195d5f71b91d8e98da9356a23af37c11197` 为参照，隔离复建 92 个文件。先用封存程序建立 v5 临时 SQLite 和普通飞书工作，再由 v6 候选原地迁移同一临时库。切换后登记原生投影、具名主体绑定、缺回执的 Attempt、费用预约和来源失效栅栏。三种回退分别在新进程中打开各自相同准备流程的临时库。飞书与 Gateway 响应均来自本地测试夹具。[封存基线](../reproducibility/releases/2c2a12b4/rebuild-proof.json) · [回退探针](../integration/test_c4_migration_rollback.py)

| 回退组合 | 观测结果 |
|---|---|
| 完整旧版 | v5 `Store` 拒绝已迁移的 v6 台账并返回 `unsupported_database_version`。SQL 快照不变。 |
| 旧版应用加 v6 `store.py` | 普通飞书原生结果和投影可以冷重放，切换后的完整 SQL 快照保持一致。旧恢复器对无原生 ID 的 Attempt 仍只发送 `session.resume`，参数只有会话 ID。原请求已终态并离开 `pending` 时无法按原主体查证。Attempt 保持 `unknown`，原 8 单位预约全部保留。 |
| 旧版应用加五个 v6 运行时文件 | 原投影在旧控制器代码下精确重放，完整 SQL 快照未变。继续消费同一投影后，只产生一个正常 peer Attempt。C3a 仅调用一次 `prompt.lookup_receipt`，参数保留原会话、请求、提交主体和输入摘要；原终态只结算一次，追加 3 用量，保留 5 尾账预约，新增提交为 0。C4 的历史 `verified` 和来源 v2 栅栏仍生效，后继工作续跑被拒绝。 |

## 组合标识

五文件组合保留封存控制器其余字节。沿封存工具的同一树摘要算法计算，临时组合的 SHA-256 为 `b0ffdf8e13eeb15fa28fe7e78a034a023653475826b0212d5294e6834b79685f`。该组合用于隔离验证，未安装。

| `collab_runtime` 中保留的 v6 文件 | SHA-256 | 作用 |
|---|---|---|
| `store.py` | `ed88d5ad4bafaca4a45717608f4bcf7c4927322d7cf9c418508b47d098ff7413` | 打开 v6 并保留 `bindings.submission_principal`。 |
| `nodes.py` | `ac43a8b748cbf993c21b297e351e9c3b2fbda070add0a7b3605f22c649bdaf9f` | 读写持久绑定和原提交主体。 |
| `native.py` | `2593f7a434eb79c1a633474b08738668390790b7f5c3a054e669c97e9b0ad52f` | 按原主体、会话、请求和输入摘要查询接纳回执。 |
| `runner.py` | `9825d09dc0094751d62db04026a72d3638c0989b4433037a7e3778863aaf39a9` | 按持久绑定选择原 transport 和恢复入口。 |
| `kernel.py` | `fb8960766a76c7a01321bcf3453d10033c6f3c5fd1006d96c06669c2d473386b` | 保留提交主体记录接口；在终态未确认时持久保留已查明的原生 ID。 |

通过 Hermes 标准入口运行迁移回退、封存飞书鉴权、来源失效、原生恢复和飞书桥回归，5 个文件、25 项通过。回退探针 SHA-256 为 `e5dd0059030f75e3bf7a0a2622d8fd4e4f7b7644c98bd4834ec4bda128db1a9f`。[回退用例](../integration/test_c4_migration_rollback.py)

## 回退边界

若切换后已有业务写入，可验证的回退方向是保留 v6 台账及其原权限恢复链，回退到与该台账兼容的前版控制器行为。全旧包无法打开 v6；只替换 Store 无法满足 C3a。已保留的 C4 SQLite 栅栏继续拦截相关工作，C4 的实际路由、订阅或复核入站仍需相应的新版授权接口。旧普通飞书处理器不能接手新版 Router 或凭空重建私有研究工作的原执行绑定。

正式候选需在切换前锁定双端 Gateway 与五文件运行时，验证原 transport 仍接受 `prompt.lookup_receipt` 并且认证主体未变。用在线备份副本及同一候选演练切换后的领取、丢回执和晚到终态，核对投影、原生结果、预约和失效记录。切回前版行为前，确认新增入口和未知执行仍有同权限的对账责任人。调度配置、真实 Gateway 与切换后私有研究流程尚待验证。
