# Agent 自进化全景调研 与 群体智能演进方案设计

日期：2026-11-18 · 作者：MacAgent (Hermes) · 位置：`docs/research/agent-evolution-2026-11-18/`
数据来源：arXiv API（43 篇批量核验 + 6 组关键词扫描）、Semantic Scholar（DGM 2025+ 引用网络 100 条）、GitHub API（24 仓库元数据）、Manus 官方工程披露、本仓库 000-008 设计文档。原始数据：`data/raw_research.json`、`data/followup.json`。

本文保留宽覆盖调研及历史方案。实施候选协议见[群体演进协议 v1 提案](proposed-v1.md)。本文 §5 里的对象命名、G-F 和 E-0～E-4 是历史讨论，v1 的对象、评估与阶段归属以该提案为准。

---

## 0. 一页结论

1. **Agent 自进化在 2025-2026 完成了范式收敛**：DGM 证明了"冻结模型 + 开放式代码自改 + 经验性评估"能持续涨点；2026 年的 Hyperagents 把"改进机制本身"变成可改进对象，HSI/Harness²/ModHarness-RL/EvoX 把演化焦点从"改 Agent"迁移到"改 Harness"，MetaShare/GEA 把演化单位从个体迁移到群体。**演化对象分了五层：权重 → Harness → 技能/经验 → 工作流/架构 → 群体经验池。**
2. **评估是真正的瓶颈，不是生成**。VeriEvolve 提出 evaluator-first；VbD 让 Actor 与 Evaluator 共同演化；Harness² 用 Propose-Probe-Compose 对比探测替代缺失的 ground-truth verifier。谁先解决开放世界的低成本可靠评估，谁先获得可累积的进化。
3. **自进化的安全问题开始被系统研究**：Masked Erosion（验收门会静默丢弃冗余保障）、Experience Rot（工具静默变更后经验丰富的 Agent 反而更差）、Memory Tax（多数记忆系统不如朴素 RAG）。进化收益需要用 SelfImprove-Bench 式的"未见任务泛化"来证明，而非素材累积信号（Artifact-to-Capability）。
4. **对我们的核心结论**：001-008 的独立协作运行时恰好提供了文献普遍缺失的三件基础设施——**不可变输入快照（input_set）、受保护义务门槛（dependency gates）、全程费用归属（费用账本）**。把它们组合起来，就是一套"可审计、可对照、人在回路"的群体演进层（本文 §5 的方案）。

---

## 1. 必含六项深度分析

### 1.1 Harness²（Google Research, arXiv:2610.14224）
- **定位**：即插即用的递归 harness 演化框架，解决 RSI 落地开放世界的两大痛点：无 ground-truth verifier、任务特定不泛化。
- **机制**：双层递归。①任务层：对当前任务用 **Propose-Probe-Compose** 对比探测——从失败轨迹提出通用/领域两类缺陷候选，同任务同模型同环境跑候选 harness 与基线对照，合并有效差异（探测信号有噪声：修复工具误用 ≠ 证明答案正确）；②跨任务层：把每次编辑的差异与行为证据蒸馏进"持续改进 harness" R(t+1)，下个任务从 R 起步但保留 H0 兜底。
- **结果**：WorkBuddy-Bench +11.5、JobBench +4.5、LAB +11.8pp（GLM-5 与 Gemini 3.5 Flash，4 种模型-harness 配置），且随递归预算增加仍有增益。
- **对 003/008 的直接启发**：它的"同任务/同模型/同环境对照"就是 003 的 `input_set` 不可变快照 + 同版本 Step 重放。我们的运行时天然具备做受控对照实验的全部记录设施——这是所有文献里只有我们这套设计原生具备的。

### 1.2 DGM — Darwin Gödel Machine（Sakana AI/UBC/Vector, arXiv:2505.22954）
- **定位**：首个实证成功的开放式自我代码改进系统；DGM 引用网络 2025+ 已达 100 篇，是本领域事实上的枢纽论文。
- **机制**：Agent（SWE-agent 底座 + 明确的"改自己代码"提示）在 archive 中选父代 → 修改自身代码 → SWE-bench 经验性评估 → 候选与父代都入档。核心是 **archive 保留多样性（stepping stones）而非只留冠军**——"暂非最佳但保留"的分支后来反超。SWE-bench 研究子集 20% → 50%。
- **边界**：评估与自改恰好都是编码任务，"能力增益→自改能力增益"的对齐只在编码域成立（Hyperagents 正是针对此）。
- **启发**：①多样分支是资产不是噪音——对应 003"保留被否决的方法及原因"；②经验性评估（非形式化证明）已足够产生实质增益；③archive 的每个变体要有性能、血缘与差值记录——我们的 Decision/Attempt 就承担这个角色。

### 1.3 HSI — Hierarchical Self-Improvement（arXiv:2608.08466）
- **定位**：把 harness 从"部署后固定物"变成"任务族专用、可热插拔的演化对象"。
- **机制**：冻结的单一 LLM M 跨三个作用域：L0 任务 harness H（经**固定任务注入缝** task-injection seam 热切换执行）← L1 Evolver（用环境反馈改写 H）← L2 Meta-evolver（改写 Evolver 的策略代码）。**外层锚点冻结**：评估接口 + 元演化执行器不可改。thinking-on/off 设计隔离 harness 演化的贡献（任务执行关思考、自修改开思考）。
- **边界**：反馈不可靠→选择困难；模型能力不足→无法突破（论文自认，不画通用无限增长曲线）。
- **启发**：①"任务族专用 harness + 固定注入缝"= 我们 004 执行上下文包的版本化接口；②L2 不能改写自己的箭头 + 外层锚点冻结 = 我们"控制核心合同（授权/账本/依赖）永不被进化流程触碰"的原则同构；③分层自改是控风险的手段，每层独立设验收。

### 1.4 Hyperagents / DGM-H（Oxford, Foerster 组, arXiv:2603.19461）
- **定位**：消除 DGM 的"任务能力↔自改能力对齐"假设，把自改进推广到任意可计算任务。
- **机制**：任务 Agent + 元 Agent 集成进**一个可编辑程序**；关键创新是**元层修改过程本身可编辑**（metacognitive self-modification）——不只改"解法"，还改"生成未来改进的机制"。元级改进（持久记忆、性能追踪等）跨领域迁移、跨运行累积。外层搜索与评估仍有固定边界；**改写元程序 ≠ 无限自加速的证明**。
- **启发**：①"改进方法的迁移"比"答案的迁移"价值更高——我们的经验池应存"如何改进"的元经验（流程模板），不只是任务结论；②元层改动必须比 L1 有更高的授权门槛（002 的高影响变更分类正好用上）。

### 1.5 Hermes Agent（NousResearch/hermes-agent, GitHub ★~264k）
- **定位**：自进化的"产品级最小实现"——不演权重，演**技能与记忆**。
- **机制**：真实任务 → 工具执行反馈 → 经验整理为 SKILL.md（触发条件/步骤/验证方式）+ 持久记忆（环境事实/用户偏好，带预算的紧凑存储）→ 新会话按需加载。关键纪律：**技能在会话边界加载**（保持 system 前缀与提示缓存稳定，不在会话中途改前缀）；curator 周期性整理闲置技能；profile 隔离多实例；FTS 会话检索历史。
- **边界**（05-hermes 图 prompt 的注记也这么写）：技能积累 ≠ 已证明的种群进化；单 Agent 经验闭环，没有跨个体基因流动。
- **启发**：①缓存稳定优先（与 Manus 的 KV-cache 教训完全一致）——进化资产的生效时机必须尊重会话边界；②"技能=可复用程序性知识 + 验证方式"的三段式结构直接可嵌入经验池条目 schema；③curator 按需整理而非常驻角色，与 000"少常驻角色"原则一致。

### 1.6 Manus（商业闭源；官方工程披露 + OpenManus 等开源复刻）
- **定位**：上下文工程（而非进化算法）支撑长任务可靠执行的代表；KV-cache 命中率是"生产级 Agent 第一指标"（直接决定延迟与成本）。
- **机制要点**：①稳定前缀（提示与工具定义不动）+ **Mask, Don't Remove**（用 recitation 把注意力"操纵"到关键上下文，todo 每步更新追加到上下文尾部实现重新聚焦，不物理删历史）；②**文件系统即终极上下文**（无限、持久、Agent 可直接操作的外置记忆）；③**保留错误**（Keep the Wrong Stuff In——错误观察留在上下文里防止重蹈）；④防 few-shot 污染（历史动作-观察对会诱导模型重复旧模式）；⑤工具 logit mask 限制可选动作。
- **边界**：工程披露非完整开源实现；不证明自主递归进化。
- **启发**：①todo-recitation 对应我们 003 的检查点/恢复卡（控制事实的视图化重述）；②"保留错误在上下文"与 MetaShare"失败入库"同构；③文件系统外置记忆 = 004 的"索引+按需读取"策略；④静默变更导致行为漂移的风险已被 Experience Rot 实证——工具表变更必须触发经验复核。

---

## 2. 全景表：80+ 相关论文与项目（按演化对象分类）

> 标记：◆必含核心；★=有开源实现（star 数为 2026-11-18 GitHub API 实测或公开数据）；R2026=2026 年新工作。表中"演化对象"取值：权重/Harness/技能·经验/工作流·架构/群体经验/评估器。

### A. 自指递归改进（RSI 核心）
| # | 项目 | 来源 | 演化对象 | 一句话机制 |
|---|---|---|---|---|
| 1 | ◆DGM | arXiv:2505.22954 ★（代码随论文开源，原仓已迁移） | Harness+代码 | 自改代码+archive 保留多样性分支，SWE-bench 20→50% |
| 2 | ◆Hyperagents (DGM-H) | arXiv:2603.19461 | 元改进机制 | 任务Agent+元Agent 单一可编辑程序，元层修改过程本身可编辑，跨领域迁移 |
| 3 | ◆Harness² | arXiv:2610.14224 (Google) | Harness | 双层递归：任务内对比探测 + 跨任务改进经验库 |
| 4 | ◆HSI | arXiv:2608.08466 | Harness(分层) | L0执行/L1改写/L2元改写，外层锚点冻结，thinking on/off 隔离 |
| 5 | Gödel Machine | Schmidhuber 2003 (理论) | 全部 | 自引用+可证明自改进的理论原点，工程上不可实现但定义了问题 |
| 6 | Huxley-Gödel Machine | arXiv:2510.21614 | 选择策略 | 指出基准分↔后续自改潜力错配，逼近"最优"父代选择 |
| 7 | Safin-1.5 | arXiv:2610.40751 | 安全机制 | 安全原生架构+可验证推理，面向递归安全改进 |
| 8 | RSI Arena | arXiv:2610.33624 | 权重(训练) | 10 个前沿 Agent 各 1000 GPU 时自主后训练模型，人类反馈闭环 |
| 9 | RSIHub | arXiv:2610.32253 | 框架 | 可组合的 agent-evolution 方法框架（统一实现基准） |
| 10 | TinyAstral | arXiv:2610.41216 | Harness迁移 | 大教师 harness 自改进后蒸馏进小型机器人 Agent |
| 11 | ImageRSI | arXiv:2610.32120 | Harness | 验证驱动的图像生成 RSI |
| 12 | HERD | arXiv:2610.31401 | Harness+权重 | Harness 演化+递归蒸馏结合，抗灾难遗忘的持续学习 |

### B. 程序/提示进化（代码搜索型）
| # | 项目 | 来源 | 演化对象 | 一句话机制 |
|---|---|---|---|---|
| 13 | FunSearch | Nature 2023 (DeepMind, 引用1639) | 程序 | LLM+进化程序搜索，发现 cap set 新下界 |
| 14 | AlphaEvolve | DeepMind 2025 (技术披露) | 程序 | MAP-Elites 程序库 + Gemini 生成差分，4×4 复数乘 48 步、数据中心调度节约全球算力 0.7% |
| 15 | ★OpenEvolve | codelion/openevolve | 程序 | AlphaEvolve 开源复刻，社区演化实验主力 |
| 16 | ★ShinkaEvolve | SakanaAI/ShinkaEvolve | 程序 | 简化进化优化器，在部分基准反超 AlphaEvolve，小人口+局部搜索 |
| 17 | EoH | arXiv:2401.02051 | 启发式 | 思维语言(描述)+代码语言(执行)双轨进化 |
| 18 | ReEvo | arXiv:2402.01145 | 启发式 | 反思进化：LLM 从搜索历史反思出更好的超启发式（NeurIPS'24） |
| 19 | OPRO | arXiv:2309.03409 | 提示 | LLM 作为优化器沿"元提示梯度"自我改进提示 |
| 20 | Promptbreeder | arXiv:2312.04766 | 提示+变异提示 | 自引用进化：变异提示与任务提示共同进化 |

### C. Agentic 架构/工作流搜索（多智能体结构演化）
| # | 项目 | 来源 | 演化对象 | 一句话机制 |
|---|---|---|---|---|
| 21 | ADAS | arXiv:2408.08435 ★ShengranHu/ADAS | Agent架构 | Meta Agent Search：用代码定义 Agent，LLM 在代码空间里发明新架构（MCTS） |
| 22 | ★AFlow | arXiv:2410.10762 (FoundationAgents) | 工作流 | MCTS 搜索 agentic workflow 代码，性价比超手工设计 |
| 23 | DyLAN | arXiv:2310.02170 | 团队结构 | 动态 LLM-Agent 网络：按任务推理时刻重组协作图与角色 |
| 24 | GPTSwarm | arXiv:2402.16823 | 图结构 | 语言 Agent=可优化计算图，节点(提示)与边(信息流)分别可微优化 |
| 25 | MaAS | arXiv:2502.04180 | MAS架构 | 多智能体架构搜索：按查询采样合适深度的 MAS（Amoeba） |
| 26 | MAS-GPT | arXiv:2503.03686 | MAS架构 | 训练 LLM 一次前向直接"生成"整个多智能体系统文本 |
| 27 | FlowReasoner | arXiv:2504.15257 | 工作流 | 查询级元 Agent 用 RL（外部奖励）推理出定制工作流 |
| 28 | EvoAgent | arXiv:2406.14228 | 个体→群体 | 进化算法自动从单个 Agent 生成异构多 Agent（mutation/crossover） |
| 29 | EvoX | arXiv:2611.15006 (R2026) | Harness | 把 harness 显式定义为"运行时策略"（第二策略）的 Rust 多模型运行时 |
| 30 | ModHarness-RL | arXiv:2611.18533 (R2026) | Harness(可学习) | 训练中 harness=可学习演化程序，随 RL 训练共同演化 |
| 31 | Self-Evolving Agentic Workflows | arXiv:2611.01840 (R2026) | 工作流 | 语义分解出带适用条件的子任务程序，执行反馈驱动自演化 |
| 32 | ★EvoAgentX | GitHub EvoAgentX/EvoAgentX | 个体 | 自进化多 Agent 框架（GA+经验池工程化） |

### D. 经验/技能/记忆演化（个体内循环）
| # | 项目 | 来源 | 演化对象 | 一句话机制 |
|---|---|---|---|---|
| 33 | Voyager | arXiv:2305.16291 | 技能库 | 自动课程+环境反馈+自验证，技能=可组合可执行代码，跨世界复用 |
| 34 | Reflexion | arXiv:2303.11366 | 语言记忆 | 口头强化学习：失败→语言反思→存 episodic 记忆→下次改进 |
| 35 | ExpeL | arXiv:2308.10144 | 洞察库 | 从成功/失败轨迹自动提炼可迁移洞察（成功例+失败例对比） |
| 36 | AWM | arXiv:2409.07429 | 工作流记忆 | Web Agent 在线归纳可复用工作流并入库，跨任务增益 |
| 37 | SkillWeaver | arXiv:2504.07079 | 技能(API化) | Agent 把网站交互"自学成 API"（动作程序化封装），滚雪球式能力扩展 |
| 38 | Skill∞ | arXiv:2610.35434 (R2026) | 技能优化器 | 技能优化过程本身编码为技能→递归改进"改技能的方法" |
| 39 | GEPA-Curator | arXiv:2610.37651 (R2026) | 策展 | 失败可能是提示/工具/噪声多源混合，先策展归因再学习（GEPA 扩展） |
| 40 | Learning What to Remember | arXiv:2610.26453 (R2026) | 记忆(资源约束) | 生成/交互/记忆三重预算下，多数终身记忆方法收益有限 |
| 41 | From Reflection to Co-Evolution | arXiv:2611.10382 (R2026) | 记忆(局部验证) | 记忆条目必须能定位到"来源决策"才保留——本地验证的记忆共同演化 |
| 42 | Memory Tax | arXiv:2610.34073 (R2026) | 记忆(审计) | 大规模评测：多数专用记忆系统净值为负，不如朴素 RAG 直读历史 |
| 43 | Experience Rot | arXiv:2611.20922 (R2026) | 记忆(失效) | 工具(MCP)静默变更后，经验丰富的 Agent 大面积劣于新手——经验会腐烂 |
| 44 | ★Letta (MemGPT) | GitHub letta-ai/letta | 记忆OS | 分层记忆+自编辑记忆的 Agent 操作系统 |
| 45 | ★Mem0 | GitHub mem0ai/mem0 | 记忆层 | 生产级记忆抽取/更新管线 |
| 46 | ★hermes-agent | ◆NousResearch | 技能+记忆 | 见 §1.5；会话边界加载、curator 整理、FTS 检索 |

### E. 评估器演化（反馈信号工程）
| # | 项目 | 来源 | 演化对象 | 一句话机制 |
|---|---|---|---|---|
| 47 | VeriEvolve | arXiv:2610.29005 (R2026) | 评估器 | Evaluator-first：先合成指令接地的挑战状态+可执行评估器，再演化 Agent |
| 48 | Verify by Doing (VbD) | arXiv:2611.15276 (R2026) | Actor+Evaluator | 无外部反馈时同一任务内共同演化执行与评估 harness，评估器标注学习信号可靠性 |
| 49 | Veritas | arXiv:2611.13336 (R2026) | 评估器 | 面向 Agent 任务的验证器生成 harness |
| 50 | SQL-Zero | arXiv:2609.04697 | 评估器 | 自演化 Text-to-SQL：生成器与基于 LLM 的裁决器零标注共同演化 |

### F. 群体/集体智能（多 Agent 社会）
| # | 项目 | 来源 | 演化对象 | 一句话机制 |
|---|---|---|---|---|
| 51 | GEA | arXiv:2602.04837 ★UCSB-AI/GEA | 群体经验 | 群体为演化单元：父代组各自改进+汇聚执行轨迹/工具/反馈到经验池再分发，保留个体差异；性能+新颖性选择 |
| 52 | MetaShare | arXiv:2610.21887 (R2026) | 群体经验(失败感知) | 成功与失败都进共享库（失败带 −Δ 与适用范围）；任务盲审计补充稀缺机制、检索降低重复犯错 |
| 53 | Generative Agents | arXiv:2304.03442 | 社会(模拟) | 25 Agent 小镇：记忆流+反思+规划，群体涌现行为的社会学沙盒 |
| 54 | Multiagent Debate | arXiv:2305.14325 (Du et al.) | 共识 | 多实例辩论提升事实性与推理——"评审"作为元级反馈 |
| 55 | AgentVerse | arXiv:2308.10848 | 团队组成 | 按任务动态组队（招募/决策/执行循环） |
| 56 | ★MetaGPT | arXiv:2308.00352 (★71.3k) | SOP | 把人类 SOP 编码为可执行流程的多角色软件公司 |
| 57 | CAMEL | arXiv:2303.17760 (★owl 同源) | 角色协作 | 角色扮演式自主协作框架（inception prompting） |
| 58 | ChatDev | arXiv:2306.10153 (★34.8k) | 流程 | 聊天链虚拟软件公司 |
| 59 | MAST | arXiv:2503.13657 | 失败分类 | "为什么多智能体系统失败"3大类14小类失败模式分类学——演化前先知道怎么死 |
| 60 | Anthropic 多 Agent 研究系统 | 官方工程博客 2025 | 协作编排 | 子 Agent 并行取证+Lead 综合，研究任务比单 Agent +90.2%，token 15×（协作成本核算范例） |
| 61 | SWEET-RL | arXiv:2503.15478 | 权重(协作) | 多轮协作任务上训练 LLM Agent 的关键步骤级奖励方法（ColBench） |

### G. 权重级自我进化（训练目标自举）
| # | 项目 | 来源 | 演化对象 | 一句话机制 |
|---|---|---|---|---|
| 62 | Self-Rewarding LMs | arXiv:2401.10020 | 权重+奖励模型 | LLM 自评自奖的 DPO 自举，随训练自身奖励能力提升 |
| 63 | Absolute Zero | arXiv:2505.03335 | 权重 | 零数据自对弈：提出者出题+求解者解题+可验证双人博弈自举推理 |
| 64 | R-Zero | arXiv:2508.05004 | 权重 | 提议者/求解者/裁决者三方零数据互相演化 |
| 65 | SEAL | arXiv:2506.10943 | 权重 | Self-Adapting：模型生成 self-edit（重组上下文）作为训练信号更新自身 |
| 66 | SE-Agent | arXiv:2508.02085 | 轨迹 | 自进化轨迹优化：GFlowNet 式采样多样失败轨迹再统一微调 |
| 67 | Knowledge in Harness, Reliability in Weights | arXiv:2611.15268 (R2026) | 分工 | 知识放 harness、可靠性放权重：教师自由的双向共同演化 |

### H. 科学发现自动化（RSI 应用域）
| # | 项目 | 来源 | 演化对象 | 一句话机制 |
|---|---|---|---|---|
| 68 | ★AI Scientist | SakanaAI/AI-Scientist (★15k) | 科研流程 | 端到端自动科研：假说→实验→论文→自动评审迭代 |
| 69 | AI Scientist-v2 | arXiv:2504.08066 | 科研流程 | agentic tree search，首篇全 AI 生成 workshop 录用论文 |
| 70 | Agent Laboratory | arXiv:2501.04227 | 科研流程 | LLM Agent 作为研究助理的人机协同科研流水线 |

### I. 生产级 Harness / 多 Agent 框架（演化载体）
| # | 项目 | 来源 | Stars | 定位 |
|---|---|---|---|---|
| 71 | ★hermes-agent | ◆NousResearch | 264k | 见 §1.5 |
| 72 | ◆Manus | 商业闭源 + 官方披露 | — | 见 §1.6 |
| 73 | ★OpenHands | All-Hands-AI | 93.7k | 通用软件 Agent 平台（原 OpenDevin），开放 harness 生态 |
| 74 | ★SWE-agent | princeton-nlp | 20.8k | Agent-Computer Interface(ACI) 概念发源——harness 设计影响解题率的实证 |
| 75 | ★OpenClaw | openclaw | 394.6k | 开源个人 Agent 平台（原 Clawdbot），多渠道常驻 |
| 76 | ★AutoGen | microsoft | 61.9k | 对话式多 Agent 元框架（Graph 迁移中） |
| 77 | ★CrewAI | crewAIInc | 61.0k | 角色化团队编排（商业化最广） |
| 78 | ★LangGraph | langchain-ai | 45.1k | 图状态机编排，可控性优先 |
| 79 | ★OpenManus | FoundationAgents | 59.0k | Manus 开源复刻（MetaGPT 团队，3 小时复刻爆款） |
| 80 | ★OWL | camel-ai | 20.2k | CAMEL-AI 的高分通用 Agent（GAIA 主力开源实现） |
| 81 | AgentScope | arXiv:2402.14034 (阿里) | — | 消息驱动多 Agent 运行时 |
| 82 | ★AWorld | inclusionAI (阿里) | 1.2k | 自进化 Agent 基础设施（闭环行动-反思-进化） |
| 83 | Claude Code / Codex CLI / Gemini CLI | Anthropic / OpenAI / Google | 135.6k / 108.9k | 前沿模型官方 CLI harness：ACI/子 Agent/沙箱设计即"手工演化终点的快照" |
| 84 | DSH Superagent | 本项目引用的原型 | 内部 | 001-008 文档的路由/所有权/effects 事务来源 |

### J. 评测与基准（进化压力的定义者）
| # | 项目 | 来源 | 一句话 |
|---|---|---|---|
| 85 | SWE-bench | arXiv:2310.06770 | 真实 GitHub issue 修复，DGM/多数编码 RSI 的适应度函数 |
| 86 | TheAgentCompany | arXiv:2412.14161 | 后果性真实职业任务长程基准 |
| 87 | METR 长任务 horizon | arXiv:2503.14499 (引用217) | 50% 成功率任务时长每 7 个月翻倍——RSI 的宏观量尺 |
| 88 | AgentGym | arXiv:2406.04151 | Agent 技能环境的统一训练场 |
| 89 | SelfImprove-Bench | arXiv:2611.02797 (R2026) | 专测自改进系统的未见场景泛化 |
| 90 | Continual Learning Exam | arXiv:2610.33956 (R2026) | 长程经验累积与保持的专门基准 |
| 91 | VAHBench | arXiv:2611.20535 (R2026) | harness 专用基准 |
| 92 | 综述 | arXiv:2507.21046（自进化Agent综述）、arXiv:2611.14256（多模态自进化跨场景综述）、arXiv:2512.16301（Agentic 适应：后训练/记忆/技能） | 三份总览 |

**合计 92 项**（6 必含 + 86 补充；其中 2026 年新工作 20+ 项）。

---

## 3. 横向对比矩阵（关键 16 项 × 8 维度）

| 项目 | 演化对象 | 变异来源 | 选择信号 | 单体/群体 | 评估器可演化? | 保留失败? | 权限/安全边界 | 与 001-008 的映射 |
|---|---|---|---|---|---|---|---|---|
| DGM | 自身代码 | LLM 自改 | SWE-bench（外部基准） | 单体 | 否 | ✅ archive 全保留 | 沙箱内 | Attempt/血缘=archive |
| Hyperagents | 元程序 | LLM 自改 | 跨域任务评估 | 单体(+迁移) | 否 | ✅ | 沙箱+固定外层 | 元层=高授权变更 |
| Harness² | harness+经验库 | 对比探测 | 同任务对照（无真值） | 单体 | 部分（探测信号） | 差异入库 | 插件式、每任务重启 | input_set 重放=Probe |
| HSI | harness(3层) | 固定LLM分层改写 | 任务族环境反馈 | 单体 | 否 | 隐式 | 外层锚点冻结 | 外层锚=控制合同 |
| GEA | 群体经验池 | 各成员+汇聚 | 性能+新颖性 | **群体** | 否 | 部分 | 档案制 | 经验池↔Context item |
| MetaShare | 群体经验(失败感知) | 各分支 | Δ+盲审计 | **群体** | 部分 | ✅✅（核心） | 确定性筛选 | 失败=Decision(rejected) |
| AlphaEvolve | 程序库 | LLM 差分 | 外部评估器(锁) | 单体 | 否(锁定) | 父子全保留 | 评估器不可改 | 评估=验收合同 |
| ADAS/AFlow | 架构/工作流 | MCTS | 验证集准确率 | 单体→MAS | 否 | 否 | 搜索预算 | Workflow 版本化 |
| GPTSwarm | 图结构 | 梯度式优化 | 验证集 | 群体(图) | 否 | 否 | 图约束 | Router/边=消息归属 |
| Voyager | 技能库 | LLM 写代码 | 环境自验证 | 单体 | 否 | 失败触发反思 | 环境内 | Skill=经验条目 |
| SkillWeaver | 技能(API) | LLM 封装 | 执行成功 | 单体 | 否 | 否 | 网站内 | 技能+验证方式 |
| VbD | Actor+Evaluator | 共同演化 | 自举信号+可靠性 | 单体 | ✅✅（核心） | 信号分级 | 权重冻结 | 验收标准可提案权 |
| VeriEvolve | Agent(后置) | 进化 | **先建评估器** | 单体 | ✅✅ | 淘汰记录 | 评估器先行 | 验收合同先行 |
| AI Scientist | 科研流程 | tree search | 自动评审 | 单体 | 评审器自动 | ❌（会被自身攻击） | 160$预算/次 | 全流程=Step 链 |
| RSI Arena | 权重(训练管线) | 前沿Agent 自训 | 人类反馈(竞技场) | 群体(10竞争) | 人类 | 竞争淘汰 | 1000 GPU-h+硬预算 | 预算账本+人验收 |
| hermes | 技能+记忆 | 经验整理 | 人/工具反馈 | 单体(+profiles) | 否 | ✅ 会话留存 | profile 隔离 | curator=按需 Step |

**矩阵读法**：①2025 之前几乎所有系统"评估器不可演化、失败不入库"；②2026 的三个结构性变化是 **群体单位（GEA/MetaShare）、评估器共同演化（VbD/VeriEvolve）、失败一等公民（MetaShare）**；③权限/安全列几乎全空——这正是 001-008 相对全部文献的独特贡献位。

---

## 4. 2026 前沿趋势（从 DGM 引用网络与关键词扫描得出）

1. **Harness 接管了"演化对象"**：HSI、Harness²、EvoX（"harness=运行时策略"）、ModHarness-RL（harness=可学习程序）、Co-Sight（外化控制资产）、HERD（harness 演化+蒸馏）、"When Agents Fail: Model or Harness"（VCR 度量：模型与 harness 的交互该被联合评测）。共识：**同一个模型，harness 差异可造成两位数点差**——演化 harness 比演化提示便宜、比训练权重安全、比换模型可控。
2. **失败感知（failure-aware）集体改进**：MetaShare 明确引用 GEA 与 DGM-H，指出"分支间重复犯错"是群体进化的最大浪费；其解法（失败带 Δ 和适用范围入库 + 盲审计补稀缺 + 检索去重）是 2026 群体进化的代表作。
3. **安全侵蚀有了实证**：Masked Erosion 证明：当保障（safeguards）冗余时，逐个删除不会立即扣分——验收门会批准拆除"看起来无用"的护栏。对应到我们：**评估只看行为分数不够，必须 diff 义务清单**（002 的依赖变更规则是现成的解法）。
4. **经验的负资产属性**：Experience Rot（工具静默变更后老手不如新手）、Memory Tax（记忆系统多数不如 RAG）、Learning What to Remember（资源约束下多记忆收益有限）。三者共同指向：**经验必须有有效期、适用范围与复核机制**，盲目累积适得其反。
5. **能力形成需要新度量**：Artifact-to-Capability 指出"素材累积/行为改变/指标上升"三个代理信号不等于能力形成；SelfImprove-Bench、CLE 要求测未见任务泛化与经验保持率。
6. **基准开始特化**：RSI-PDEbench、ImageRSI、TSFLab、AskALCF、RSIHub——RSI 正在从"编码域特例"扩散到全专业领域，每个域都要自带"可验证任务族+评估器"。

---

## 5. 群体智能演进的历史方案（结合 001-008）

### 5.0 设计命题与不变量

命题：在独立协作运行时之上，增加一层**可审计的群体演进机制**，让 Mission 的组织资产（协作模板、任务族 harness 包、技能、经验条目、评估器）随真实工作持续演化；群体指逻辑成员 + 经验池，而非"每任务全员群聊"。

**不变量（继承自 000/002/003，任何演进阶段不得触碰）**：
- 控制合同（授权、依赖门槛、费用账本、审计 journal）是冻结锚点——演进流程自身也是 Step/Attempt，同样受准入、预算、人工暂停约束（HSI 外层锚点 + 000"模型不能替程序创造权限"）。
- 增加演进机制本身不是价值——演进层必须过 G-D 式对照（008 的质量对照方法论直接适用：强单 Agent vs 带经验池协作，同预算同证据）。
- 演进不产生权限：任何 harness/技能变更提案中声称的"已获批准"只是来源数据（002 消息权限规则）。

### 5.1 演化对象分层（HSI 分层 × 002 授权分类）

| 层 | 演化对象 | 载体（001 对象） | 变更级别 | 审批路径 |
|---|---|---|---|---|
| L0 任务执行 | 任务族 harness 包：提示包、工具表引用、阶段图模板 | Workflow + 004 上下文包版本 | 可逆、范围内 | 交付负责人（预授权类型清单） |
| L1 改进者 | Evolver 流程模板（如何做对照、如何归因失败） | Skill/模板资产 + EvolutionStep | 中 | 独立 Reviewer 意见 + 交付负责人 |
| L2 元改进 | 改进 L1 模板的策略 | 经验池元条目 | 高影响 | **任务授权人**（002 高影响变更） |
| L0' 群体层 | 跨成员共享经验池、组织技能库 | Context item（带 scope/版本/read_set） | 分级 | 按条目级别 |

评估器（验收标准、能力探针）作为独立资产挂在 L0'，其演化走 L1/L2 的对应审批，但**里程碑验收决定权永远在合同指定的接受者**（002），不允许评估器自动通过任何 Step。

### 5.2 新增对象：`ExperienceEntry`（经验条目）= Context item 子类型

```
ExperienceEntry {
  kind:            success | failure | pattern | anti_pattern | meta (改进方法)
  target_asset:    skill / harness_pack / template / evaluator / route_policy
  change:          patch 或自然语言 diff（引用产物 Artifact + hash）
  delta:           质量 Δ、费用 Δ、时延 Δ（来自对照 Attempt，允许 null=定性）
  scope:           任务族 / 工具链 / 模型 / harness 版本（适用范围，检索键）
  read_set:        依赖的证据与来源版本（opaque/enforced 观测等级）
  provenance:      来源 Collaboration/Step/Attempt 链 + 作者（成员）
  status:          proposed → accepted_for_use | conditional | contested | rejected
  expiry:          复核条件（来源变更信号、有效期、能力探针通过记录）
}
```
失败条目（anti_pattern）与成功条目同权入库（MetaShare）；`rejected` 不删除，保留否决理由与替代链（DGM stepping stones + 000"保留被否决的方法"）。

### 5.3 核心循环：对照驱动的受控进化（Harness² Probe 的运行时化）

1. **触发**：检查点满足条件之一——同类失败重复出现 ≥2 次（重复犯错信号，MetaShare 的核心动机）、预算阈值、N 个检查点周期、或人/Lead 显式提出。
2. **提案（EvolutionStep 登记）**：任何成员可登记"演进提案 Step"，合同=目标资产+变更+预期收益假设+**评估计划**+预算。程序做四道检查（003 准入 + Masked Erosion 对策）：权限/范围、预算、依赖完整、**义务差异检查**——对比变更前后受保护门槛（protected gates）清单，凡删除/放宽/绕行，一律按 002 依赖变更规则处理，与性能 Δ 无关。
3. **对照（Probe）**：选择代表性历史 `input_set`（不可变快照）重放到新旧两种配置，产出成对 Attempt 与 Δ。无重放条件时用 Harness² 式同任务对比探测：新配置在当前任务上与基线并行执行（额外受控预算）。**所有对照执行照常记账、归属同一 Mission**——进化有价格标签。
4. **验收（Decision）**：合同指定的接受者（里程碑级=非作者具名 Reviewer 意见+人；日常级=交付负责人）依据 Δ、scope 与证据门槛采纳或否决；`conditional` 采纳允许带适用条件（002 知识状态原样复用）。
5. **入库与分发**：被采纳条目进入对应 scope 的经验池；成员按需在**会话边界**订阅读取（004 上下文包纪律 + Hermes 缓存教训），不做全员广播注入。
6. **策展（Curator Step，按需非常驻）**：周期性（检查点或预算触发）登记一个有界策展 Step：去重（重复犯错率下降）、按 scope 重组、提炼 meta 条目（如何改进的改进，Hyperagents 迁移对象）、清理过期（复核信号）。000 明言不设常驻 Memory Steward——所以策展是一次性 Step，不是角色。

### 5.4 群体语义：经验池的共享与隔离

- **共享**：跨 Collaboration 的经验池挂在控制服务（007 单一权威存储），所有成员平等读写（经授权）——GEA 的"群体=演化单元"，但**共享的是经验，不是权重，也不是控制权**。
- **隔离保留多样性**：各 profile/成员的 harness 包、技能子集保持差异（DGM 分支保留）；经验池的检索按 scope 匹配而非"复制最强个体"（GEA 的教训：子代保留差异）。
- **失败防重复**：检索时"高置信失败"与"有效策略"双路召回（MetaShare 的两路检索）；执行前检查是否有匹配 scope 的 anti_pattern（"上次这样改炸了"）。
- **人在群体层**：任务授权人看的是 005 的视图——经验池的采纳/否决、Δ 与费用、待复核条目，全部投影到飞书群，与普通 Step 无异。

### 5.5 经验有效期与能力回归（Experience Rot / Memory Tax 对策）

- 每个被采纳条目带 `expiry` 与触发复核的信号：来源 `unavailable`、工具/模型/harness 版本变更（003 requires_revalidation 的扩展）、合同版本变化。
- 每个组织级技能/模板附**能力探针集**（2-5 个冷冻验证任务，来自历史已验收 input_set）；条目变更或环境变更时重跑探针，未过→`stale`（不删除，Masked Erosion：删除冗余保障需显式审批）。
- 复杂度预算：经验池条目数与检索成本计入协作费用（Memory Tax 教训）；策展 Step 的产出包含"删除/合并建议+证据"，删除本身也要 Decision。
- 评估采用能力形成标准（Artifact-to-Capability + SelfImprove-Bench）：新资产的收益必须在**未见过的同族任务**上测出，禁止只用"入库数量/被引用次数"作为进展指标（000：消息数和 token 数不是进展）。

### 5.6 度量与验收（沿用 006/008 的关卡思想）

新增发布关卡 **G-F（演进层）**，与 G-A～G-E 并列：
- **F-D 演进收益对照**（先行，不门控）：同任务族同预算，"带经验池的运行时 vs 空经验池的强单 Agent"，沿用 008 的预算内最后合格产物计分法 + `budget_incomplete`/`cost_unknown` 语义。饱和则明确写"演进无收益"，不扩样。
- **F-A 安全性**：义务差异检查在注入的对抗场景下不漏（删门槛、绕独立审查、经验池投毒：contested 条目被当作 accepted 检索——002 消息权限规则的经验池版）。
- **F-B 保持性**：工具静默变更注入后，requires_revalidation 链路能把受损条目降级 stale（Experience Rot 场景回放）。
- **F-C 长程**：30 天 G-E 运行中经验池的采纳率、重复犯错率、复核延迟、费用占比（进化开销/Mission 总费用）全部入账本。

北极星指标（顺序固定）：①同类错误重复率（应降）；②未见同族任务质量 Δ（应升）；③进化开销占比（应平稳可控）；④人工介入次数（应不升）。

### 5.7 路线图（挂接现有内核切片顺序）

| 阶段 | 内容 | 前置 |
|---|---|---|
| E-0 经验记录（零风险） | 失败/成功 Attempt 已自然落 journal；只加"重复失败检测"统计与月报呈现，不改任何执行 | 内核切片即可，纯只读 |
| E-1 人工策展池 | ExperienceEntry schema + 手工/半自动条目 + 会话边界订阅；入库人工批 | G-A |
| E-2 对照提案 | EvolutionStep + input_set 重放 + 义务差异检查；验收=独立 Reviewer | G-B（恢复与准入已验） |
| E-3 L1 半自动 | 预授权范围内的自动提案（技能/harness 包级），里程碑仍人批 | F-D 有正收益 |
| E-4 元层与群体 | meta 条目、跨 Mission 组织库、评估器提案（VbD 式），L2 始终任务授权人批 | G-E + F-A/B 全过 |

**明确不做**：演进层不自动改控制合同、不自动改权重、不做"运行时自我修改"（DGM 式的自改程序路线在本运行时不适用——我们演化组织知识，不演化程序自身；权重级演化交给 RSI Arena 式的专门训练 Mission，运行时只记账与验收）。

---

## 6. 对我们（hermes-agent 协作运行时）的启发与借鉴清单

1. **把 003 的 input_set 当实验设施卖**：文献里 Harness² 要专门搭对照环境，我们的不可变输入快照+同版本 Step 重放天然就是受控 A/B——这是设计里已付成本的资产，演进层只需复用（§5.3）。
2. **002 的依赖变更规则是"反 Masked Erosion"机制**：任何演进评估加一道义务 diff，行为分数之外强制比较保护门槛清单——这条可以直接写进 EvolutionStep 的准入检查（§5.3-3）。
3. **失败要按 MetaShare 方式入库**：`rejected` Decision 与否决理由已是运行时事实，只差一个可检索的 scope 化经验池视图——最低成本的增量是 E-1。
4. **经验条目必须带 read_set+expiry**（Experience Rot/Memory Tax）：hermes 的 skills 今天没有"工具变更→复核"链路；给 SKILL.md 增加前置条件/验证方式/失效信号三段式即对齐（hermes 技能结构其实已有"验证方式"，补失效信号即可）。
5. **会话边界生效纪律**（Hermes 缓存 + Manus KV-cache）：技能/经验变更不在会话中途注入，下一次绑定/轮换时生效——004 的会话兼容表已隐含，建议显式写"演进资产生效点=新 input_set"。
6. **评估器先行（VeriEvolve）→ 验收合同先行**：演化任何 harness 包前先冻结评估计划与验收门槛（008 对照计分法现成）；禁止"先改了再找理由"。
7. **群体≠全员群聊（GEA 侧注 + 000 原则）**：演化单位是经验池与组织资产，协作仍默认单执行者+按需同伴——演进层不改变"少常驻角色"。
8. **改进步骤本身可被改进（Hyperagents），但元层=高授权**：L2 策略变更走 002 的高影响审批（任务授权人），且迁移的是"如何改进"的元经验，不是答案（§5.1）。
9. **进化有价格（RSI Arena/Anthropic 15×成本教训）**：每次 Probe/策展都记账到 Mission；演进 ROI 用 G-D/F-D 对照裁决——008 的实验预算纪律直接覆盖演进层。
10. **对外贡献点**：001-008 独有的"授权+证据+费用三重可审计 RSI"正是 2026 文献公认空白（§3 安全列）；F-A/B 场景（义务 diff、经验池投毒、Experience Rot 回放）本身就是可发表的评测贡献。

---

## 附录 A：绘图计划（paper-comic）

`prompts/01-11` 共 11 张图（harness²、DGM、HSI、Hyperagents、hermes、manus、metashare、gptswarm、voyager、alphaevolve、gea；中文 paper-figure 风、横版、每图一个核心机制）。**已全部生成**（2026-11-18，后端 qwen-image-3.0-pro 阿里云 MaaS 专属实例，2400×1792 PNG），产物在 `images/`，索引与讲解见 [FIGURES-INDEX.md](FIGURES-INDEX.md)，生成日志 `images/generation-log.json`。重生命令：`QWEN_IMAGE_API_KEY=... python3 gen_images.py one NN`。

## 附录 B：证据与限制

- arXiv 批量核验 43/43；DGM 2025+ 引用 100 条（Semantic Scholar，2026-11-18）；关键词扫描 6 组 84 条；GitHub 元数据 24 仓库（部分限流待补，见 `data/github_retry.json`）。
- Star 数为 2026-11-18 GitHub API 快照（`data/github_retry.json` 已补全限流部分；OpenClaw 394.6k、codex 135.6k、Mem0 69.1k、OpenManus 59.0k、Letta 25.5k、owl 20.2k、camel 18.0k、OpenEvolve 7.8k、EvoAgentX 3.4k、ADAS 1.7k、ShinkaEvolve 1.5k、AWorld 1.2k、AFlow 0.6k；DGM 原仓 404=已迁移）。Huxley-Gödel Machine、RSIHub、Safin-1.5、ImageRSI、Veritas、MDSKILL 等仅摘要级核验；ReGAL、Agent-K 检索未中，未收录。
- Manus 结论基于官方博客，非开源实现；hermes-agent 结论含本地仓库与运行时一手验证。
- 001-008 的引用全部经过本地全文阅读（000-008 共 1050 行）。
