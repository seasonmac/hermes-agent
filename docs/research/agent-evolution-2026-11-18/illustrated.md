# Agent 自进化方法图解

2026-11-18 · paper-comic · 中文 paper-figure · 11 张

配合[完整报告](report.md)阅读；全部图片是解释性重绘。[来源与版本](sources.md)记录证据边界，[提示词目录](prompts/)保留生成与校正说明。

## 1. Harness²：无标准答案时的对照探针

[原始来源](https://arxiv.org/html/2610.14224v1) · [PNG 原图](images/01-harness2.png) · [提示词](prompts/01-harness2.txt)

![Harness²方法图解](images/01-harness2.png)

读图从基线执行开始：两类候选分别运行，再根据行为差异决定采用、合并或保留原版。跨任务积累的是带证据的改进经验。

**阅读边界：** 必须区分任务内循环与跨任务学习。探针反映行为变化，不能证明交付答案正确。

## 2. DGM：多分支档案与踏脚石

[原始来源](https://arxiv.org/html/2505.22954v3) · [PNG 原图](images/02-dgm.png) · [提示词](prompts/02-dgm.txt)

![DGM方法图解](images/02-dgm.png)

先选父代，再自改、评估、归档。中间的 A2 虽非最佳，仍可能通向有价值的 A4。

**阅读边界：** 图中“有效候选”不要求每次超过冠军；可运行且符合实验有效性条件的分支也有保留价值。20%→50%是论文指定 SWE-bench 子集结果。

## 3. HSI：分层编辑边界

[原始来源](https://arxiv.org/html/2608.08466v1) · [PNG 原图](images/03-hsi.png) · [提示词](prompts/03-hsi.txt)

![HSI方法图解](images/03-hsi.png)

L0 执行业务，L1 改写 L0，L2 改进 L1 的演化策略；外层评估接口与元演化执行锚点冻结。

**阅读边界：** 热换发生在受控迭代之间；不能据此在 Hermes 活动会话中途改写缓存前缀。

## 4. Hyperagents：可编辑任务程序与元程序

[原始来源](https://arxiv.org/pdf/2603.19461v2) · [PNG 原图](images/04-hyperagents.png) · [提示词](prompts/04-hyperagents.txt)

![Hyperagents方法图解](images/04-hyperagents.png)

橙色 meta agent 可修改 task agent，也可修改自己的改进程序；外部循环负责选择与评估。

**阅读边界：** 外层仍有固定部分。跨领域元策略迁移，不等于已证明无限自加速。

## 5. Hermes Agent：经验到技能的持久复用

[原始来源](https://github.com/NousResearch/hermes-agent) · [PNG 原图](images/05-hermes.png) · [提示词](prompts/05-hermes.txt)

![Hermes Agent方法图解](images/05-hermes.png)

执行经验经整理成为 Skill 或持久记忆，在后续工作中按需复用；冻结的记忆快照跨会话更新。

**阅读边界：** Skill 索引变化可通过追加 turn note 告知当前会话，不必重建前缀。默认 profile 隔离不排斥经授权的外部共享。

## 6. Manus：稳定前缀与文件化上下文

[原始来源](https://www.manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus) · [PNG 原图](images/06-manus.png) · [提示词](prompts/06-manus.txt)

![Manus方法图解](images/06-manus.png)

固定提示前缀，观察与错误追加，长资料和 todo 外置，再把当前工作带回模型注意范围。

**阅读边界：** 图中的“更新目标”指更新任务进度与当前子目标，不表示 Agent 获得修改用户授权目标的权力。依据是工程披露，不是内部源码。

## 7. GEA：从个体谱系到群体经验共享

[原始来源](https://arxiv.org/html/2602.04837v1) · [PNG 原图](images/11-gea.png) · [提示词](prompts/11-gea.txt)

![GEA方法图解](images/11-gea.png)

父代组的各成员贡献不同经验，子代利用共享池再分别改进；性能与新颖性共同影响选择。

**阅读边界：** 检索、代码、分析角色只是说明互补性的示例，不是论文固定角色设定。群体演化不要求每项业务都进行群聊。

## 8. MetaShare：保留有效策略，也记住条件性失败

[原始来源](https://arxiv.org/html/2610.21887v1) · [PNG 原图](images/07-metashare.png) · [提示词](prompts/07-metashare.txt)

![MetaShare方法图解](images/07-metashare.png)

正负改进记录分路检索；多样性机制补充候选方向，程序筛选后再做领域评估。

**阅读边界：** ±Δ 表示正负表现差的记录结构，不是具体实验数字。失败记录应附条件，不能把一次环境异常泛化成永久禁用规则。

## 9. GPTSwarm：同时优化节点与协作边

[原始来源](https://arxiv.org/abs/2402.16823) · [PNG 原图](images/08-gptswarm.png) · [提示词](prompts/08-gptswarm.txt)

![GPTSwarm方法图解](images/08-gptswarm.png)

节点优化改提示，边优化改信息流；任务反馈帮助选择更有效的计算图。

**阅读边界：** 下方独立取证示例是对本项目的设计启发。计算图的边不等同授权边，也不能删除受保护的验收依赖。

## 10. Voyager：自动课程与可组合技能库

[原始来源](https://arxiv.org/abs/2305.16291) · [PNG 原图](images/09-voyager.png) · [提示词](prompts/09-voyager.txt)

![Voyager方法图解](images/09-voyager.png)

课程选择下一任务，检索技能后生成代码；环境失败回到修订，成功方法保存并组合复用。

**阅读边界：** 专用世界里的技能闭环不能直接证明跨 harness 团队治理；课程探索仍须受我们的 Mission 范围约束。

## 11. AlphaEvolve：外部评估驱动的程序搜索

[原始来源](https://arxiv.org/abs/2506.13131) · [PNG 原图](images/10-alphaevolve.png) · [提示词](prompts/10-alphaevolve.txt)

![AlphaEvolve方法图解](images/10-alphaevolve.png)

从数据库选程序，模型提出修改，先检验正确性再比较目标指标，有价值的程序进入后续搜索。

**阅读边界：** 底部为机制示意，无实测数值。官方已有最小本地评估实现，但不能等同全部生产系统。

