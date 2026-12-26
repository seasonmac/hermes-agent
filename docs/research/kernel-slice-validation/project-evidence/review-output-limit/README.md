# 独立评审达到输出上限后的恢复

2026-11-23，窗口 B 的原评审仅调用供应商一次，HTTP 200，`finish_reason=length`，可见正文为零字节。原生运行报 `interrupted_during_api_call`。控制器 `8bd05353` 能确认原尝试已失败，但只把 `stop` 归入空正文补正。窗口 B 六次自动查询同一原生回执后技术终止，未回复原帖，研发启动为零。[原始现场状态](../../capability-filtered-2024-windows/field-evidence/B-technical-stop.json)

候选版从原授权、原评审、原工单和原回执核验。确认一次闭合评审在输出上限耗尽、零可见正文、零工具调用后，原评审可消耗既有额度做一次补正。仍无有效独立决定则写入技术终态，研发和发布保持关闭。部分输出和不确定的传输结果不符合这项重试条件。

- 使用 B 原始回执和只读 SQLite 验证，新旧版都找到同一失败原生尝试，旧版不接受补正，新版接受。将 B 的副本交给模拟补正回执，验证原工单、原评审和 worker 摘要固定，登记一次补正，重复执行仅查询原补正回执，终止一致，零准入、构建和候选。此步骤实际新增模型请求和外发均为零。[旧版原件核对](original-receipt-8bd05353.json) · [新版原件回放](original-receipt-2c2a12b4.json)
- 评审定向回归 42 项通过。新建 92 文件发布，隔离导入 87 个模块，23 条历史 Mission 的结果一致。真实性验证包含 A 的回复归档和 B 原有的无回复技术终态。[复建、范围和回滚](../../reproducibility/releases/2c2a12b4/rebuild-proof.json)
- Mac 私有控制器已切换至 `2c2a12b4`，健康回读通过。两个 worker 的源码摘要、现有合同、历史记录均保持一致。B 保持历史状态，无人工重驱或重新发帖。新版本还需另一个真实任务触发该回执才能验收现场恢复。[部署记录](deployment.json)

使用复建后且经过摘要确认的控制器目录，以及获准的原始私有归档，复跑两次并比对上述 JSON。

```sh
python -I -B replay.py "$SEALED_CONTROLLER_DIRECTORY" "$AUTHORIZED_FIELD_ARCHIVE"
```

工具核验发布树和原始回执，候选复跑在临时 SQLite 中使用模拟补正收据。执行时禁止网络和子进程。[复跑脚本](replay.py)
