# 自主交付项目的隔离验收

## 工件预检与签发

冻结的短语表 ZIP 在离线 Chrome 中用已收录短语通过断言，未收录的法语整句返回找不到译文。候选 SHA-256、浏览器版本、实际输出和回执摘要均已记录。此回放检验原用户任务的反例。Base64 ZIP 的原 Ed25519 签名和全部 4 个内部成员摘要通过核对，换包、追加字节和替换签名均被拒绝。8 个测试文件的 45 项通过，含独立评审、验收、私有签发、发布授权与演进相关回归。真实的新 Mission 正向交付仍待验证。[离线对照结果](offline-acceptance.json)

## 协同进化的离线对照

能力包演进夹具在来源和接收方的保留集上，各自从 2/4 改善到 4/4。两边单次部署消耗均由 20 增加至 24 个合成单位，生命周期开销为 173 个合成单位，夹具没有得到成本回收点。实际模型、长周期恢复和供应商账单需另行验证。[离线对照结果](offline-acceptance.json) · [演进规范](../../agent-evolution-2026-11-18/proposed-v1.md)

## Gateway 与共享台账的冷启动

临时 Gateway 和独立 SQLite 台账覆盖了领取后尚未提交、接受后丢回执、首次恢复前已完成却缺少原生 ID，以及已持有原生 ID 四种情形。按原认证主体、会话、请求和冻结输入查询后，尚未提交的尝试继续未知，在途尝试保留原生 ID 并继续阻塞，两条已完成尝试各结算一次。重放保持暂停和原输入摘要，消耗 30 个合成 tokens，保留 90 个预约单位。恢复新增提交、外部消息和付费调用均为 0。[修复后的冷启动回执](cold-recovery-verified.json) · [修复前的基线与退出用例](cold-recovery.json)

在 Hermes 仓库根目录，用具备测试依赖的 Python 运行。探针建立临时资料目录、独立台账和本机回环模型。

```bash
probe_home=$(mktemp -d)
env -i HOME="$probe_home" PATH="$PATH" LANG=C.UTF-8 TZ=UTC \
  "$HERMES_TEST_PYTHON" -B docs/research/kernel-slice-validation/project-evidence/cold_recovery_probe.py \
  --runtime "$COLLABORATION_RUNTIME"
```

`HERMES_TEST_PYTHON` 指向 Hermes 测试解释器，`COLLABORATION_RUNTIME` 指向同版协作运行时目录。[冷启动探针](cold_recovery_probe.py)

## 六个现场窗口的计费凭据覆盖

把六个已结算 Mission 的原生回执按字节摘要与各自冷回放核对，共有 115 次供应商请求、893,914 个报告 tokens。115 次请求都有供应商和响应编号，未见歧义或缺号。没有逐响应账单时实付金额保持未知。对账入口可接受操作员提供的账单 CSV，沿用私有 Mission 的同一核算逻辑。[覆盖结果](window-billing-coverage.json) · [只读对账入口](audit_billing.py)

## Android 交付工具链

用当前 Mac 的 Android SDK、JBR 和临时诊断证书完成 APK 编译、对齐、签名和验签。包名、启动 Activity 和摘要已经核对。当前只有 AVD 配置，缺本地可执行模拟器。针对真实产品的真机安装、运行和版本回退仍需目标设备，以及已准入的候选和签名身份。[可复跑的工具链检查](android-toolchain-smoke.sh) · [产物摘要](android-toolchain.json)

## 最新窗口与选段补正

`c5914443` 在原有两台 Hermes 上完成了两条真实群 Mission。全部六次索引捕获均与预封存的成员按序一致，每次显示 6/6。两条原帖回复经双端原生回读，重复投递的冷回放没有新增派工、模型调用或群发送。A 的两份提案所用引用数量各自准确，选段路径或类型未通过校验，原有补正只覆盖数量不一致。B 打开全部六条原文，随后选择停止。两条任务均零构建、零私有包。[A 记分](../prospective-index-windows/A-scorecard.json) · [B 记分](../prospective-index-windows/B-scorecard.json) · [来源覆盖](../prospective-index-windows/field-evidence/source-coverage.json)

选段补正继续使用原调查者、冻结来源和零 GET 的单次闭合回合。只允许修改存在问题的选段，原提案、有效选段、说明和疑点仍保留。离线回放了两次原停档，用同一捕获验证了试验用对齐结果及篡改反例。正式准入仍经独立评审。[回放凭据](citation-selectors/window-a-replay.json) · [离线回放入口](citation-selectors/replay.py)

`8bd05353` 已由空闲的 season 专用控制器启用。21 条历史任务和 866 份封存输入通过回放，原工作节点路由经核对保持一致。只发布四个引用修复模块。相关集成和 Gateway 验证 490 项通过，1 项按平台跳过；Gateway 恢复和交接的生产验证单独登记。[部署封条](citation-selectors/deployment.json) · [当前版复建记录](../reproducibility/releases/8bd05353/rebuild-proof.json)

## 日常采集首日

独立采集调用既定公开索引各一次，归档 12 条记录及原始响应摘要。Stack Exchange 返回还有后续页，覆盖继续标注为部分。同日把抓取函数替换为防止联网的断言后重放，结果和 SQLite 核对一致。原件保存在本地私有验收目录。下一真实日的执行和市场行为验证仍在 D5 台账。[采集命令](../integration/daily_source_capture.py) · [首日实跑](daily-source-checkpoint.json)

## 11 月 23 日的双窗实测与版本更新

新两窗一条原帖回复、一次技术终止、零构建和私有验收。两端来源可见性和原调查者补正都有回执。Mac 控制器已启用 `2c2a12b4` 修复独立评审因输出上限导致零正文的收尾。该版本复建了 92 个文件并保留 23 条原始历史结论。D5 已有独立定时入口，C4 路由和失效级联、O1 观察工具及 O3 反馈归档已有隔离复验。[新窗口结算](../capability-filtered-2024-windows/field-evidence/settlement.json) · [空评审修复](review-output-limit/README.md) · [D5 调度](daily-source-schedule/README.md) · [C4 合同](c4-local-collaboration.md) · [O1](observability.md) · [O3](feedback-observation.md)
