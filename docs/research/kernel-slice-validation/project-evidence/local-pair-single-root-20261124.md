# 同机普通 Mission 单次准入

独立回环控制器固定一个操作者、接收 App、群、原生话题、Mission ID 和目标正文。首次匹配的真人消息须在 UTC 截止时间前到达。原控制器在同一 SQLite 写事务中建立初始规划预约及原生触发记录。此后，拥有同一消息 ID、原文和投递 nonce 的未结算重试可取回原决定，服务重启和截止时间经过后也适用。不同 Mission ID、第二个原生消息、同一消息改字和换话题都无法取得预约。 [准入实现](../integration/mac_pair_pilot_controller.py#L124)

## 启动合同

先按源锁冷建完整的 `c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f` 目录。启动器核对全树摘要，每次用同一冷建目录和同一配置。两个 profile 使用独立的 `mission-feishu-local-pair` 插件目录、journal 和 bearer，插件沿用封存的 `263f8a61`。在两个 profile 同时使用相同的获准命名空间。 [控制器源锁](../reproducibility/releases/c7ffb979/source-lock.json) · [插件源锁](../reproducibility/mac-pair/263f8a61/source-lock.json) · [话题和配置](../integration/mission_feishu_gateway/README.md#start-a-namespaced-mission-in-an-existing-feishu-topic)

```sh
"$CONTROLLER_PYTHON" -I -B "$PILOT_LAUNCHER" \
  --release-dir "$COLD_RELEASE_DIR" --config "$PILOT_STATE/controller.json" serve
```

`PILOT_LAUNCHER` 指向本次启动脚本。配置和数据库位于同一个专用目录，使用绝对规范路径，由运行账户拥有。文件采用 `0600`，专用目录采用 `0700`。选择独立端口，服务只监听 `127.0.0.1`。使用全新的试验数据库路径。第一次启动记录配置指纹。服务重启复用已绑定的原库和原配置。已有但缺少试验绑定的数据库在只读检查中拒绝。 [启动脚本](../integration/mac_pair_pilot_controller.py)

| JSON 字段 | 用法 |
| --- | --- |
| `database`, `port` | 专用 SQLite 的绝对路径、专用回环端口。 |
| `lead`, `budget`, `reserve` | `lead` 为 `default`。正整数 `budget = 4 × reserve`。这是控制器的原生回合预约口径。 |
| `nodes` | 键为 `default` 和 `reverse-engineering`。各节点的字段为 `app_id`、`chat_id`、`token`、`self_ids`、`peer_mention_id`、`peer_sender_ids`、`operator_ids`。`peer_sender_ids` 只含另一 App ID。牵头节点的 `operator_ids` 只含批准的真人，另一节点为空。bearer 各自独立，与对应插件私有配置一致。 |
| `pilot` | `mission_id`、`goal`、`operator_open_id`、`chat_id`、`thread_id`、`expires_at`。操作者 Open ID 取自牵头 App 的接收命名空间。话题为 Feishu 原生 `omt_…`，截止时间为 UTC Unix 整秒。 |

获准操作者从现有原生话题中通过原生 @ 选择牵头 App 并发送一次 `[Mission:<namespace> <mission_id>] <goal>`。插件将标记转换成控制器的标准帧，保留原生话题和锚点。机器人发件身份仍由收到消息的插件用所属 App 凭据读取该条原件。插件现有 SDK 发送回执核对群和原生话题，控制器继续使用各节点的 bearer、原 UUID 及确认。 [原作者读回](../integration/mission_feishu_gateway/__init__.py#L178) · [话题发送](../integration/mission_feishu_gateway/__init__.py#L210)

启用前按方向复核两条原生 @ 记录。发送方的 `peer_mention_id` 沿用该方向成功送达时的目标，接收方的 `self_ids` 取自自己的 App 与入站交付。Open ID 按 App 命名空间解释，跨 App 的同一身份可能有不同值。控制器按另一端的 `app_id` 固定对端发件身份，原发送与接收凭据核对各方向的 mention。 [飞书身份说明](https://open.larksuite.com/document/home/user-identity-introduction) · [双向原生 @ 凭据](local-two-hermes-feishu-smoke-20261124.json) · [原件精确读回](local-pair-feishu-exact-message-preflight-20261124.json)

## 隔离验收

- 基线冷建 `c7ffb979`，同一已登记操作者并行提交不同 ID，普通启动器对两个根都返回 `turn`。启用新启动器后，只有获准根写入预约。并行测试、其他用户或接收 App、群、话题、过期、改字、第二个原生消息、未经授权的 bearer、无此路由的操作以及改配置重开原库均有检查。既有非试验 SQLite 字节保持一致。错填其他私有目录后，启动器拒绝并保留该目录为空。 [回环可执行用例](../integration/test_mac_pair_pilot_controller.py)
- 使用封存插件客户端和真实回环 HTTP 复验原生 nonce 冷重试、重复结果的 UUID、错误话题的回执及履约拒绝。正确话题完成规划、接单、履约和原规划续跑。四条原生尝试各结算一次。标准运行器联合控制器、预算和三组既有插件用例，5 个文件 72 项通过。运行解释器为 `/private/tmp/hermes-mission-pair-tests.M8Y8wB/bin/python`，Python 3.14.9，Darwin arm64。
- 启动器 SHA-256 为 `c9b91efc17bd9e7aacaf890b3861394cb0345504b08a004f1311cb0a97eb2158`，专项用例 SHA-256 为 `a16bf698d9751715ebf905810e0a98ee2b305651ca380b74198c407b9d0d793e`。原生消息和模型结果使用夹具。本轮真实飞书发送、模型调用、现场配置写入、服务切换和 E3 合格交付均为零。费用和正式 E3 使用其独立验收条件。 [额度测量](local-pair-pilot-budget-20261124.md) · [E3 台账](../../../superpowers/plans/2026-11-22-hermes-autonomous-delivery.md)
