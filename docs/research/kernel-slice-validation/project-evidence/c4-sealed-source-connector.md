# C4 封存来源接缝

本地入口只受理 GitHub 单条 Issue 的确切 API 地址。可信控制器提供采集者身份、原生命令范围和独立保存的完整回执摘要。授权固定 Mission、Collaboration 及其版本、已验收 Attempt、原生捕获所属的确切地址、操作、事件和期望来源版本。入口重新核对封存回执及原始响应字节，使用既有的抓取验真和初始来源身份校验。搜索索引、其他 Issue、重定向或截断响应不作为来源版本。[入口](../integration/c4_sealed_source_connector.py) · [原始字节校验](../integration/private_evidence_handoff.py) · [主来源身份](../integration/private_primary_evidence_identity.py)

首次绑定要求已经验收的 Attempt 结果明确保留确切地址、原始内容摘要及原生回执摘要。后续观察核对同一原始决策、既有连接器收据和当前 SQLite 版本，再按确切 UTC 捕获时间推进。相同内容只登记观察。变更内容调用既有失效栅栏。在同一事务中核对当前开放的 Collaboration 及其版本，再处理重放或封存操作收据。关闭后拒绝延迟观察和既有事件重放。收据写入失败时，版本和依赖处置一起回滚。[来源失效合同](../integration/source_revalidation.py) · [联合回归](../integration/test_c4_sealed_source_connector.py)

## 本机操作入口

`c4_source_observer.py EVENT_ID` 从当前 Hermes profile 的 `c4-source-observer` 目录读取属主私有的 `policy.json` 和其摘要绑定的 `manifest.json`。策略指定现有普通 v6 台账的确切路径，以及同一主机的 native worker 目录、主机和源码摘要。`manifest.json` 按原事件登记具名主体、封存来源范围、有效 UTC 区间、原 Mission、原 Attempt、原生 ID、原请求及原回执摘要。命令行只选择事件，不传主体、权限、文件路径或时间。使用现有 Hermes 和独立运行时的 Python 环境运行。[本机命令](../integration/c4_source_observer.py)

入口从原工作目录读取已保留的请求、终态及原始捕获。它核对原生回执、确切 URL 和内容摘要，在普通 v6 台账的同一写事务内核对已验收决定并推进来源版本。重复事件读回原结果。使用中的 SQLite WAL 保持原事务语义；已检测到的库身份变化导致回滚。读取过程无需网络或重跑 worker。正式接入仍需真实授权事件、双端发布和专用 Router。[本机行为回归](../integration/test_c4_source_observer.py) · [现场接入条件](c4-field-readiness.md)

## 既有真实归档只读回放

从持有者的 `season-p0-prospective-index-windows-20261122` 封存件读取两份原生回执与同一直接 Issue 的原始字节。两次实际捕获均发生于 2026-11-22。两个原生回执在输入前均与独立记录的摘要比对。以这组原件为依据，在临时 SQLite 上登记测试验收和测试授权。

| 凭据 | 实测值 |
| --- | --- |
| 确切 API 地址摘要 | `b7ecaa2d6c510e1f8912f26ee032ed0ee30484cabc8b04b9e9084433b2693358` |
| 两次捕获的原始响应摘要 | `1e94a87bd21ce76956eccf8ec76306595e2afa223566bfb05c62cb6f62caae4c` |
| 15:49:10.303964 UTC 原生回执摘要 | `5d9c5a04fcb1ea00b2785ac9a51331f51d8298903445d81a547754d233fd7538` |
| 15:51:50.560431 UTC 原生回执摘要 | `b54e56476d26040e7fc24516a6b3104f80d7ea02d84d43bc4bca4d29415a09bb` |
| 本地绑定与后续观察 | 版本均为 1，失效工作为 0 |
| 冷重放和输入回读 | 开放时重放新增写入为 0，合法关闭后拒绝重放且无新增写入，三份原件摘要一致 |

14 个文件、120 项联合测试通过。15 项来源连接器用例包含合成的同址内容变化，验证版本 1→2、未领取依赖撤销、原接受结果保留和故障注入时的全事务回滚，并拒绝缺授权、篡改回执、错误原件、不同身份、索引、失效版本及协作关闭后的迟到观察。真实归档中的两个捕获内容相同，变更分支凭据来自合成用例。

| 源码 | SHA-256 |
| --- | --- |
| `c4_sealed_source_connector.py` | `c8b44afa7323044600325195b09d564e9ea4a0de0c58fb5fe280e2e57b55ace6` |
| `test_c4_sealed_source_connector.py` | `5159cc2ac00c77e493ff6cbd9403180bca4dda2de74022a82005e1aa0d6e4b0a` |

C4 现场仍需真实来源读取权限、独立封存及授权入口、确切 accepted Attempt 对接，以及两台节点的同版验证。此次没有新的来源请求或生产更改。[现场前置与验收](c4-field-readiness.md)
