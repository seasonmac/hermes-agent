# C4 本地协作验收

2026-11-23 在 Mac 本机运行，Hermes 基线 `eb57ec50318eab4f3903fc362254d3b8f794a054`，另含下列集成源码。独立 `collaboration-runtime` 版本为 `0.1.0`，SQLite 台账版本为 `6`，Python 为 `3.14.9`。C4 的冷重开由新 Kernel 实例打开原测试台账。独立运行时的 CLI 回归另用实际 Python 子进程。C4 现场验收保持待办。

| 验收项 | 本地结果 | 凭据 |
|---|---|---|
| 负责人交接、只读订阅 | 有授权的未派发 Step 原子交接，重复确认沿用原回执。订阅按成员、主题和版本访问，撤回或到期即停止读取。 | [交接回归](../integration/test_work_handoff.py) · [订阅回归](../integration/test_context_subscription.py) |
| 确定性路由 | 明确成员及同一发送工作中的已知请求负责人走原 SQLite 消息事务，原文入库，不登记 Router Attempt。跨 Mission 或 Collaboration、无有效来源 Attempt 或无模糊路由授权的请求不会启动 Router。 | [路由实现](../integration/request_routing.py) · [路由回归](../integration/test_request_routing.py) |
| 授权的模糊路由 | 在同一事务给单个 advisory Attempt 登记固定额度。请求、原文、候选人和回执可冷重放。建议与业务消息分步提交，应用时重新检查原授权、期限和可用成员。越界建议与 advisory 主体发起业务请求均被拦截。 | [路由回归](../integration/test_request_routing.py) |
| 已知依赖级联 | 可信主体对应的来源摘要变化，版本和失效记录同事务提交。经已知验收依赖和已安装计划的来源关系级联。先变更时撤销未领取 Attempt、释放其预约，先领取时保留预约和执行事实。旧 `verified` 仍可追溯，在途可记录回执、输出和用量，相关结果验收和工作流推进受 SQLite 约束。无关 Step 和其他 Mission 继续。 | [来源实现](../integration/source_revalidation.py) · [冷重开、竞争、收件和越界回归](../integration/test_source_revalidation.py) |
| 复核 | 只由配置授权的交付主体确认。独立、已验收的复核 Attempt 必须绑定当前摘要、版本和受影响工作的具体产物 Attempt。活跃执行或其他来源失效仍阻塞相关路径，重复确认返回原回执。 | [复核回归](../integration/test_source_revalidation.py) |

## 复跑和版本识别

从 Hermes 根目录，以可导入 `pytest` 和独立 `collab_runtime` 的测试解释器运行。解释器需对子进程也能导入 `collab_runtime`。实测为专用临时解释器的 `site-packages` 提供相邻独立运行时的 `src` 路径。

```sh
HERMES_PYTHON=/path/to/test/python scripts/run_tests.sh --file-retries 0 -j 8 \
  docs/research/kernel-slice-validation/integration ../collaboration-runtime/tests
```

112 个测试文件，599 项通过，0 失败。其中新 C4 路由 8 项，来源失效与复核 7 项。新增四个 Python 文件的 `ruff check` 和 `ruff format --check` 均通过。

| 文件 | SHA-256 |
|---|---|
| `collab_runtime/kernel.py` | `fb8960766a76c7a01321bcf3453d10033c6f3c5fd1006d96c06669c2d473386b` |
| `collab_runtime/messaging.py` | `9625ff0724bc3554e3030d648b78bd89b098f7e17cc877f1a69a3dd94952a059` |
| `collab_runtime/store.py` | `ed88d5ad4bafaca4a45717608f4bcf7c4927322d7cf9c418508b47d098ff7413` |
| `collab_runtime/workflow.py` | `31c0c2dae18e32d79a903efc054d782f521edd580bd7abeccd1fb6510e55e4b2` |
| `request_routing.py` | `c71cb7c52faf9d07eda1bca30973ff65c94a883f3f44e0b2ac41842334187556` |
| `test_request_routing.py` | `18c5e682bae9efd8d86a4a80695dad6a158ffa27912764e6f032d14334e3cfca` |
| `source_revalidation.py` | `0f2aea054109fa67549891fd0f4c7b98fb7c290941116acc4d8cac0fdec1ada7` |
| `test_source_revalidation.py` | `c98e3ca3ceee20e8ca73feff1e3982e39c5000c7727bfe52d30053333a5d9649` |

## 现场待验收

- 真实飞书认证入口需从可信账号和租户范围解析发言者、原生 mention 及事件关联，再将授权交接、订阅和路由请求绑定到同版 Gateway 与台账。当前本地入口以预先认证的主体运作。
- Router 需安装在专用建议运行器，验证其只有原文和候选范围的输入、没有业务动作工具，并实测同 Mission 费用与会话恢复。当前本地验证包括额度预约和预置终态入账。
- 来源连接器还需提供可核验版本、观测时间及读取范围，与实际依赖绑定。当前覆盖显式验收边及计划来源，复核支持确认现有结果可继续使用。新版结果替换、完整 Step revision 链及黑盒读取适用性依赖正式运行时合同。
- 双节点需按同版部署后从真实来源变化触发重验证，记录领取、观察、恢复及复核。现场关闭条件仍沿 [G-C](../../006-deployment.md#gates) 和任务台账执行。
