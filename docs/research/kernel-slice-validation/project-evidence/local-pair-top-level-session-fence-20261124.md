# 飞书顶层真人 Mission 的会话边界

## 隔离读回

Gateway 代码基准为 `eb57ec50318eab4f3903fc362254d3b8f794a054`。`gateway/run_plugin_injection.py` 的 SHA-256 为 `185f323253ebce8edba41cadc435fc3a77316f644ebcdd6526acdd60689a1685`，`gateway/session.py` 为 `356314688fb547a556e8de0108bb2d0c1b485fd62c4f9df2a1d962b599550a7c`。

在临时 home 和 SQLite 内，以真实 `PluginContext`、Gateway 调度器和 `SessionStore` 创建顶层群操作者会话。用同一房间的同伴 bot 来源生成另一条会话键。在同一事件循环中，按操作者会话键调用 `inject_message` 得到 `True`，随后在让出循环前执行 `SessionStore.reset_session`。假适配器捕获一条严格定向的内部消息。捕获事件的来源保留操作者的 open ID 和 union ID，事件自身的原生消息 ID 为空。

| 观察值 | SHA-256 |
|---|---|
| 原会话 ID | `4645511a4f98d1e4bf31e581779e2895623ec95ce2407941e7c7ab14534d2052` |
| 重置后会话 ID | `29f1e5a8033c36374f886f0fb4f102e17dc8477dfacfae5a340e8dce2c8a3a88` |
| 交给适配器的 `gateway_session_id` | `29f1e5a8033c36374f886f0fb4f102e17dc8477dfacfae5a340e8dce2c8a3a88` |

独立运行下列标准测试，3 个文件共 8 项通过。诊断使用假适配器和隔离授权夹具，实际飞书发送、生产重放和模型请求均为零。

```sh
scripts/run_tests.sh tests/gateway/test_plugin_message_injection.py \
  tests/gateway/test_plugin_origin_injection_authority.py tests/gateway/test_native_ingress_trust.py \
  -k 'stored_origin or current_authorization or exact_session or derived_session_mismatch or durable_fifo or chat_holds_a_human_turn or cannot_mint_callback_provenance'
```

## 顶层会话修复候选

上面的原版本在异步投递时读取会话键当时指向的 ID，因此重置或压缩切换可以把续跑送到替代会话。工作区候选以 `eb57ec50318e` 为基准，新增可选 `expected_session_id`。使用它的插件把原物理会话 ID 和获准真人的已提交消息贯穿调度、持久 FIFO 写入、认领及回合准备。原会话轮换后，FIFO 可结算过期请求。原身份也不会被同一会话里更新的另一位群成员覆盖。 [插件合同](../../../../website/docs/user-guide/features/plugins.md#inject_message) · [回归用例](../../../../tests/gateway/test_plugin_exact_session_injection.py)

候选 `gateway/run_plugin_injection.py` 的 SHA-256 为 `61b6f4e6d40b5e6af570abca375fb82452322d42ebb0a3a64d5adbc41680e58b`，专项用例 SHA-256 为 `de4ac8d023282ba364601dd32c107279f0e3cfae2627f07a59dd7453c1eb581b`。子 Agent 使用标准运行器通过 13 文件、100 项离线回归，其中 12 项专项。范围含入队前和认领前轮换、调度过程中会话对象原地变化、认领后压缩、话题重绑定以及服务恢复。主 Agent 使用标准运行器独立复验 4 文件、33 项通过，含消息注入、来源授权和原生入站的兼容检查。候选待接入 Mission 原生同伴消息因果 ID 和可查询的持久结果，尚未加载到现场。 [回调来源](../../../../gateway/session_ingress_context.py#L92)

## 同机现场路径

真人原生话题继续适用于同机试验。让获准操作者在已有且独立的飞书话题内发一条目标并原生提及 lead，保持默认群按发件人隔离和话题共享设置。候选 `263f8a61` 的隔离验证已观察到真人初始规划和同伴回复后的 lead 续跑复用同一个 Gateway 会话，并各自保留真实形状的来源。实际话题和正式双机 E3 仍按现场回执验收。 [同机话题证据](local-pair-mission-route-20261124.md#同群分流与真人话题的后续验证) · [操作合同](../integration/mission_feishu_gateway/README.md#two-profiles-on-one-mac)
