# C3 / C3a 恢复矩阵

2026-11-23 在一台 Mac 上启动两个普通 Hermes Gateway 进程。每个进程有独立临时 profile 和回环模型。同一个控制器通过原生同用户票据打开 WebSocket，两路共用一份临时协作台账。断线后重新打开该台账，第二个 Gateway 保持原进程和原任务。两个进程以 Darwin、Python 3.14.9 运行。[机读结果](two-node-recovery-local.json) · [可复跑探针](two_node_recovery_probe.py)

| 条件 | 实际结果 |
|---|---|
| 先领取，原生接受后丢回执，控制连接断开 | 断线时按原请求查询仍得不到结果，Attempt 保留 `unknown`。节点在线状态须等持有原预约的 Attempt 对账，提前开放被拒绝。 |
| 先暂停，随后试图领取 | 暂停提交为控制版本 2。尚未领取的意图进入 `cancelled`，未调用派发端口，未调用模型。 |
| 正确重连，换会话并查原身份 | 新票据接续同一 Gateway。会话、主体、冻结摘要、请求各自的错误值都返回空回执。旧绑定拒绝更换目标，原四元组找回仍在运行的原生 ID。 |
| 请求取消与原生终态分开对账 | 对原会话及原生 ID 发出一次 `prompt.cancel`，确认后仍等原生终态，再追加一次终态。原台账中的 Step 保持 `blocked`，执行取消后用量覆盖不完整，账本保留 30 个尾账预约单位。 |
| 到期前及恰好到期的回复 | 两端各执行一条真实 Gateway 回合。控制器在回复持久化边界使用可控时钟，时刻 9 到达、截止 10，原 Step 为 `ready`。恰时刻 10 到达，重开台账处理到期后为 `waiting_human`。重复回复保持原回执，未新增消息或改变结果。 |

断线与取消用了一次合成模型回合，截止矩阵用了四次。恢复新增提交、付费模型调用和外部消息均为 0。用同一封存候选复跑独立的冷启动探针，输出与既有冷启动回执逐字节相同，覆盖了领取后尚未提交、已执行但证据不足、已终结而原生 ID 未知，以及已知 ID 四种边界。[冷启动证据](cold-recovery-verified.json)

## 复跑

```bash
"$HERMES_TEST_PYTHON" -B docs/research/kernel-slice-validation/project-evidence/two_node_recovery_probe.py \
  --runtime "$COLLABORATION_RUNTIME"

HERMES_PYTHON="$HERMES_TEST_PYTHON" scripts/run_tests.sh \
  tests/gateway/test_prompt_lookup_receipt.py \
  tests/gateway/test_prompt_cancel_started.py \
  tests/gateway/test_authority_pause_recovery.py \
  tests/gateway/test_authority_cold_route_recovery.py
```

Gateway 定向回归通过 39 项。本探针使用候选协作运行时对修复前的 Gateway 基线复跑，原生提交拒绝候选运行时传入的 `submission_principal` 字段，验证了这两部分必须同版部署。候选版本和摘要记录在机读凭据。

## 同版 Ubuntu 解释器预检

原封存候选的 4,592 个文件包含固定的 `uv.lock` 和 Gateway 夹具。封存源码在 Mac 的带空格临时目录用干净 POSIX shell 启动，锁定的 CPython 3.14.9 测试环境进入 Gateway 就绪状态，模型请求为 0。另一份隔离解释器缺少 `pytest`，原入口在就绪前以 `ModuleNotFoundError` 退出。[原封存候选预检](two-node-recovery-environment-20261123.json)

只读 SSH 核对了当前私有模板中两条 Ubuntu 路线共用的解释器。该解释器是 CPython 3.14.9。检查的 11 项依赖中，10 项与封存锁文件一致，唯一差异是缺少测试组要求的 `pytest==9.1.1`。探针仅读取包元数据，Ubuntu 上的候选 Gateway 启动和双机恢复仍待验收。[Ubuntu 元数据回执](two-node-recovery-ubuntu-metadata-20261123.json)

四份诊断源码的本机更新把恢复探针改到生产的同用户 Gateway 控制客户端。该客户端验证套接字及对端，并按原 profile 和实例签发票据。独立复建从原封存归档恢复到新目录，核对四个原文件摘要后只替换这四个诊断文件。冷启动和双 Gateway 矩阵都复用同一未安装 `pytest` 的 CPython 3.14.9 环境。本机探针成功，原生产部署候选及包未变更。[本机精确源码与复验](two-node-recovery-no-pytest-20261124.json)

双机运行须先取得获准的同版候选源码和上述确切诊断更新，再使用目标节点已有的匹配运行解释器。需要创建环境时，可在该 checkout 和已准备的开发 profile 中用仓库 PM 从获准缓存离线构建。执行标准回归套件的测试环境另用 `--group test`，按仓库测试入口启动。

```bash
"$UBUNTU_PM_PYTHON" -m pm.build_env \
  --source "$APPROVED_UBUNTU_CHECKOUT" --out "$C3_ISOLATED_PROBE_ENV" \
  --group dev --offline --cache "$APPROVED_UBUNTU_PACKAGE_CACHE"
```

在探针启动前，用该解释器核对候选锁文件和启动所需包。以下检查只读取 checkout 与解释器依赖。

```bash
"$UBUNTU_PROBE_PYTHON" -I -B - "$APPROVED_UBUNTU_CHECKOUT" <<'PY'
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
import sys
import tomllib

from websockets.asyncio.client import connect

lock = (Path(sys.argv[1]) / "uv.lock").read_bytes()
assert sha256(lock).hexdigest() == "d0ae8bfd20db7a8ca0e75418df718315c58088b120366227cc62ee8fe25d4274"
assert sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 14)
required = {"aiohttp", "cryptography", "fastapi", "openai", "pydantic",
            "rich", "ruamel-yaml", "starlette", "truststore", "websockets"}
locked = {row["name"]: row["version"] for row in tomllib.loads(lock.decode())["package"]
          if row["name"] in required}
assert locked.keys() == required and all(version(name) == pin for name, pin in locked.items())
print("C3a candidate lock and pilot dependencies verified")
PY
```

## 双机验收及回退

11 月 23 日的 Ubuntu SSH 只读基线显示，生产 Gateway 为 0.23.1，源码基线为 `eb57ec50318e`，当时另一个 checkout 为 `427d605d4985`，两者均缺少 C3a 查询实现。该时点核对的私有飞书控制器 `8bd05353` 覆盖选段补正。首次候选源码传输因缺该私有节点的明确授权被审批拒绝。次日收到确切范围的许可后，传输及隔离验收执行情况见下。 [飞书控制器发布封条](citation-selectors/deployment.json)

1. 在 Ubuntu 的私有临时目录准备同一 Gateway 候选 checkout，放入本探针、冷启动探针和它们引用的现有测试夹具。核对两端审计摘要及兼容解释器。Mac 用匹配的协作运行时源码。两个 Gateway 交给探针创建，关闭 multiplex，无生产凭据、飞书配置和生产数据库。
2. 在 Mac 运行下列命令。Launch SSH 会话为 Ubuntu 临时 Gateway 签发同用户票据，另一个 SSH 会话只转发回环 WebSocket。探针关闭转发会话引入断线，打开新会话后按相同原始授权主体恢复。保存探针输出、候选版本、断线与重连时间及节点版本。两端各执行冷启动探针并按相同标准核对冷启动证据中的约束。
3. 失败或结束时关闭探针和转发，检查它们创建的进程退出。探针通过自己的 launch stdin 持有两端临时 Gateway，正常退出会回收本次临时 profile。保留已脱敏结果及哈希，清理本次临时 checkout 时只处理该路径。用只读 Gateway 状态再次核对生产版本。现有飞书控制器、Gateway 服务与台账全程保持原路由。若后续还需要启用生产版，单独确定空闲窗口、前一版本、数据库迁移方案、回退负责人及授权，并重复同版矩阵。

```bash
"$HERMES_TEST_PYTHON" -B docs/research/kernel-slice-validation/project-evidence/two_node_recovery_probe.py \
  --runtime "$COLLABORATION_RUNTIME" \
  --ubuntu "$PRIVATE_UBUNTU_HOST" \
  --ubuntu-source "$APPROVED_UBUNTU_CHECKOUT" \
   --ubuntu-python "$UBUNTU_PROBE_PYTHON"
```

## 2026-11-24 双机现场验收

收到明确授权后，向 Ubuntu `0700` 私有临时目录传输原归档和四份已验证的诊断更新。Mac 和 Ubuntu 各复建 4,592 个文件，整树摘要一致，两端使用 CPython 3.14.9，Ubuntu 现有解释器的十项运行依赖与锁文件一致。

真实跨主机 SSH 隧道断开并重新认证。已领取任务在断线时保留未知，重连后按原主体、会话、请求和输入找回同一原生受理，取消与终态均只结算一次。暂停先发生时零派发。未知用量保留 30 个合成预约单位，恢复新增提交为零。截止边界使用夹具的控制时钟。两端冷启动报告逐字节相同，并与原基线一致。Ubuntu 回环替身服务在主动断开时记录 `BrokenPipeError`，矩阵及两个冷启动探针均以 0 退出，终态与预约核对通过。

全部探针关闭后，本次暂存工作目录下的 Ubuntu 进程数为零。暂存已清理，生产网关的进程实例在前后读回中一致。C3 双机恢复矩阵通过。C3a 已补齐隔离双机的原身份查询凭据，生产实际工作流入口仍待验收。 [双机及退场凭据](two-node-recovery-field-20261124.json)

## C3a 生产入口复核

11 月 24 日 02:56:53 UTC，只读的 Mac 本机 Gateway 状态文件报告 0.23.1、源码版 `eb57ec50318e` 和运行中的心跳。查该源码版确认只有 `prompt.receipt`，缺少 `prompt.lookup_receipt` 所用的原受理查询模块。该状态文件用于定位当前版本，生产验收仍需认证的接口和原工作回执。Ubuntu 的 C3 验收前后为同一生产实例。

现用和预演的私有飞书控制器走封存 worker 的只读结果路径。C3a 候选的 Gateway 接口则依赖普通提交时固定的授权主体、会话、请求与输入摘要。生产验收应在同版 Gateway 上选用真实提交方的这条入口，按原身份查回一条确切受理和终态，并核对恢复新增提交为零。11 月 20 日旧续跑继续按原飞书回调、尝试、原生结果及用量凭据单独对账。 [当前续跑回执状态](e3-assigned-next-readiness/field-handoff.md#现场只读入口与原生遗留任务)

### 普通 Mission 操作入口

新增操作入口复用正式 Gateway 客户端及 v6 运行时的 `NativeRoutes`。它选择一条已登记 Attempt，要求绑定的节点、当前系统主体、Gateway profile 和本地会话一致。派发前按原建会话回执核对确切本地目标，并核对独立运行、无平台适配器和无其他服务配置。只读预检通过并领取后才挂载会话。恢复用新认证连接按原请求与负载摘要查回结果，已知和未知受理 ID 都走 `prompt.lookup_receipt`，异域回执保留原台账状态。 [操作入口](../integration/c3_gateway_operator.py)

从 Hermes 工作区根目录执行。数据库、节点和 profile 由原 Mission 绑定与现场许可固定。第一次申请派发使用 `dispatch`。已派发或确认不明的原 Attempt 使用 `reconcile`。

```sh
PYTHONPATH="$PWD:$COLLABORATION_RUNTIME/src" "$HERMES_PYTHON" -B \
  docs/research/kernel-slice-validation/integration/c3_gateway_operator.py \
  --database "$AUTHORIZED_MISSION_DB" --profile-home "$ORDINARY_GATEWAY_PROFILE" \
  --node "$NODE" reconcile "$ORIGINAL_ATTEMPT"
```

最终候选运行在本机真实隔离 Gateway。确认丢失后，首次查回同一在途受理。结束原 Gateway 并启动新实例后，第二次仍用原身份查回同一终态。全程提交一次、恢复提交零、恢复挂载会话零、台账终态一次。七个范围及顺序回归在相应修改前失败，最终联合四文件、52 项通过。现场仍需获准独立普通工作 profile 和真实工作流回执。混用飞书的 Gateway 和旧续跑沿用各自流程。 [本机候选与原生验证](c3a-native-operator-local-20261124.json)

再次从 C3 双机已核验的 4,592 文件封存树启动本机隔离 Gateway，使用该树里的 v6 运行时和单独固定摘要的操作入口。断线及冷重启探针的输出与工作区原证据逐字节相同，复验前后封存树摘要一致。本次新增的是封存底座的本机兼容性凭据，生产验收仍待真实流程。 [同版封存底座复验](c3a-native-operator-local-20261124.json)

新增独立只读预检，供实际获准的普通工作 profile 使用。在同用户控制套接字上前后绑定唯一实例、完整安装提交 SHA、同一进程和单 profile 运行范围。缺少套接字时不修复旧锁，也不会签发会话票据或触碰 Mission 台账。联合本机 30 项通过。认证查询能力和原 Attempt 的同一受理及终态随后分别核验。 [预检入口](c3a_gateway_preflight.py) · [隔离凭据](c3a-readonly-control-preflight-local-20261124.json)

用仓库现有隔离夹具实际启动本机 Gateway，再使用新预检读同一进程的控制套接字。确切范围通过，故意提供的错误提交被拒，未签发票据、执行会话或调用本机模型夹具。该次仅验证控制预检，生产普通 Mission 的原始查询回执仍待取得。 [真实隔离网关读回](c3a-readonly-real-gateway-isolated-20261124.json)

已按既有认证基线封存候选 Gateway 运行源码差异、客户端合同差异及普通工作原生入口摘要，并核对独立具名 profile 的原生服务归属条件。生产候选完整构建、实际普通工作 profile、启动与回退授权、真实原 Attempt 尚待现场属主签收。[生产接入范围与封条](c3a-production-scope-20261124.md)
