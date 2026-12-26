# 独立评审选定原文连续坐标

`7312df53` 文件窗口 A 的原评审给出 PASS 但缺少引用。同一评审的补交把两个不连续原文片段拼接在一起，台账拒绝准入。两个片段和间隔均已按捕获字节核对，现场无构建。[原始回执核查](../../file-processing-windows/field-evidence/A-review-quote-audit.json)

`af42dab3` 在新冻结合同中启用 `group_review_quote_coordinates_v1`。补交仍由原评审者在一次闭合尝试内完成，使用原工单、原投票摘要和原来源摘要。评审者可自行选择单个已显示段落内的连续区间、撤回为 HOLD 或给出停止原因。控制器从已固定文本按坐标重建字面引文，拒绝拼接、超界及来源视图变化。评审票和独立需求、能力及验收门槛沿用原合同。旧合同仍使用原提示和字面校验。

A 原生回执及来源字节的离线复跑保留了旧合同输入与拒绝原因。候选侧回放拒绝旧的拼接回复，并用一个测试用连续区间验证坐标还原。定向回归 55 项通过，复建 92 文件并读回 25 条旧结论。该 Mac 私有控制器切换通过健康核验，两端 worker 未改变。新版的坐标路径仍待真实评审触发。[A 回放](window-a-replay.json) · [部署记录](deployment.json) · [发布复建](../../reproducibility/releases/af42dab3/rebuild-proof.json)

```sh
python -I -B replay.py "$AUTHORIZED_A_ARCHIVE" "$SEALED_7312DF53_DIRECTORY" "$CANDIDATE_QUOTE_MODULE"
```

回放脚本校验原控制器树、原生受理和来源摘要，拒绝网络及子进程调用。原件在授权的本机私有归档中。[脚本](replay.py)
