# 来源、版本与可复核边界

核验日期：2026-11-18（Asia/Shanghai）。论文数字是作者报告；本次未运行这些项目的付费演化实验或基准复现。研究建议与现有运行时规范分别保存。

## 论文与官方资料

| 对象 | 阅读版本／资料 | 官方代码或项目 | 本次证据层级 |
|---|---|---|---|
| Harness² | [2610.14224v1](https://arxiv.org/html/2610.14224v1)，2026-10-09 | [google-research/harness2](https://github.com/google-research/harness2) | 方法、实验、限制；源码定点核验 |
| DGM | [2505.22954v3](https://arxiv.org/html/2505.22954v3)，首次 2025-05-29，v3 为 2026-03-12 | [jennyzzt/dgm](https://github.com/jennyzzt/dgm) | 方法、实验协议／子集；父代选择与档案源码 |
| HSI | [2608.08466v1](https://arxiv.org/html/2608.08466v1)，2026-08-09 | [TailinZhou/hsi](https://github.com/TailinZhou/hsi) | 分层方法、Setup A/B、表格；loader 与边界源码 |
| Hyperagents | [2603.19461v2](https://arxiv.org/pdf/2603.19461v2)，首次 2026-03-19，v2 为 2026-11-01 | [facebookresearch/HyperAgents](https://github.com/facebookresearch/HyperAgents) | v2 正文／附录、任务划分；执行循环与选择源码 |
| Hermes Agent | 本地仓库 README、skills/memory 文档、skills_index_delta.py | [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent) | 本地代码／文档，不代表存活服务版本 |
| Manus | [2025-07-18 上下文工程](https://www.manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus)；[2026-10-30 内部实践](https://www.manus.im/blog/rebuilding-manus-with-manus) | 官方产品披露 | 未审计完整内部实现，不用第三方 OpenManus 代替 |
| GEA | [2602.04837v1](https://arxiv.org/html/2602.04837v1)，2026-02-04 | [UCSB-AI/GEA](https://github.com/UCSB-AI/GEA)、[项目页](https://group-evolving-agents.github.io/) | 方法、实验与成本附录；未运行代码 |
| MetaShare | [2610.21887v1](https://arxiv.org/html/2610.21887v1)，2026-10-15 | 本次未从原文核验官方代码仓库 | 原文；不将代码可复现性标为已具备 |
| GPTSwarm | [2402.16823](https://arxiv.org/abs/2402.16823) | [metauto-ai/GPTSwarm](https://github.com/metauto-ai/GPTSwarm) | 原论文方法概述与官方仓库；未逐模块审计 |
| Voyager | [2305.16291](https://arxiv.org/abs/2305.16291) | [MineDojo/Voyager](https://github.com/MineDojo/Voyager) | 原论文方法概述与官方仓库；未运行环境 |
| AlphaEvolve | [2506.13131](https://arxiv.org/abs/2506.13131)、[官方介绍](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/) | [google-deepmind/alphaevolve](https://github.com/google-deepmind/alphaevolve)、[结果仓库](https://github.com/google-deepmind/alphaevolve_results) | 官方 README 已列最小本地实现；不等于生产全系统 |

## 已克隆并检查的固定源码

研究副本位于临时目录，只读检查，未安装／执行其依赖与模型任务。链接使用完整 commit，避免默认分支继续变化。

| 仓库 | SHA | 核验位置 |
|---|---|---|
| Harness² | `6868817518876de8fd170c6a8354daca273b6191` | [core/library.py](https://github.com/google-research/harness2/blob/6868817518876de8fd170c6a8354daca273b6191/harness2/core/library.py)、README、代码目录结构 |
| DGM | `a565fd2d1dca504ef5104a7cc0f3bdc4ab9b4fd2` | [DGM_outer.py](https://github.com/jennyzzt/dgm/blob/a565fd2d1dca504ef5104a7cc0f3bdc4ab9b4fd2/DGM_outer.py)：choose_selfimproves、update_archive |
| HSI | `97a022b9a9c260c0498806fc9826ebf22e753ed9` | [harness_loader.py](https://github.com/TailinZhou/hsi/blob/97a022b9a9c260c0498806fc9826ebf22e753ed9/src/react_loop/utils/harness_loader.py)、framework_contract.md、meta_evolve.py 的范围处理位置 |
| Hyperagents | `59a68f672dfb92c74aeb7e61535d776fb36e172d` | [generate_loop.py](https://github.com/facebookresearch/HyperAgents/blob/59a68f672dfb92c74aeb7e61535d776fb36e172d/generate_loop.py)、select_next_parent.py |
| Hermes 本地 | `eb57ec50318eab4f3903fc362254d3b8f794a054` | README、skills/memory 文档、agent/skills_index_delta.py；研究规范 000～008 |

特别注意：Hyperagents 论文与某个函数默认实现不能自动互换。核验版本的 select_next_parent 最终随机选择有效父代，而改进系统可能进一步修改相关程序；报告没有将其泛化为所有论文实验路径的固定实现。

## 本地架构输入

通读 [000](../000-philosophy.md)、[001](../001-domain.md)、[002](../002-authorization.md)、[003](../003-execution.md)、[004](../004-prompts.md)、[005](../005-panel.md)、[006](../006-deployment.md)、[007](../007-architecture.md)、[008](../008-cookbook.md)及[研究入口](../README.md)。

沿用其 V3.3 状态说明：独立运行时未实现，T0-P 只是局部适配证据；未将 fixture 成功改写为真实模型、在途恢复或长期运行通过。当前报告属于研究提案，不是新的规范权威。

## 技能安装与绘图

- 上游：[zsyggg/paper-craft-skills](https://github.com/zsyggg/paper-craft-skills)。
- 安装固定版本：`3be47a2a53cc35a411c587bca5231a08de57287a`。
- 安装方式：Codex skill-installer，三个独立技能目录安装至 `/Users/season/.codex/skills/`。
- 技能：[paper-analyzer](/Users/season/.codex/skills/paper-analyzer/SKILL.md)、[paper-comic](/Users/season/.codex/skills/paper-comic/SKILL.md)、[paper-deck](/Users/season/.codex/skills/paper-deck/SKILL.md)。本次方法图解实际使用 paper-comic 与内置 imagegen，没有使用 deck 生成幻灯片。
- 图解采用中文 paper-figure 方法总览。每个研究对象有一张图；原始提示词保存于 [prompts](prompts/)。图为解释性重绘，不是原论文插图，也不作为实验结果的独立证据。
- 图片源文件由内置工具保存到 Codex generated_images，交付副本保存在本目录 images；不依赖临时目录交付。

本次只安装 Codex 技能，未向 Hermes 用户 profile 写入技能或配置。已安装技能可在下一次对话自动发现；本次通过读取其说明完成图解流程。
