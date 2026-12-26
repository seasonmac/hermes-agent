# 私有 Hermes worker 的部署、查回与用量

两台已验证节点在各自运行账户的 `$HOME/.local/share/hermes-mission-workers` 保留独立副本。研究入口是 `native_mission_worker.py`，封闭入口是 `native_generation_worker.py`。封闭入口执行前会验证同目录研究入口的哈希。两者均使用节点自己的 Hermes Python 环境和模型配置。

## 新 Mission 的路由

在控制器的私有 Mission 配置中引入下面这份 JSON 的 `nodes` 和 `closed_nodes`。文件包含主机名、SSH 连接目标、解释器、checkout、状态目录、入口和摘要，没有模型密钥或 SSH 密钥。Mission ID、目标、轮数等授权由调用者另行冻结。

```sh
worker_root="$HOME/.local/share/hermes-mission-workers"
routes_pin=04efa819383cfe1704cbaaf7f4988b468190c571782d1a266ade4976eb6ac7b6
routes_file="$worker_root/routes/$routes_pin/routes.json"
```

两端部署时均核验了文件身份和权限。worker 文件按研究入口完整 SHA-256 分目录存储，路径为 `by-sha256/<研究 SHA>/`。目录权限为 `0700`，文件权限为 `0600`。路由中的新状态目录是 `state/<v8 研究 SHA>/public_research` 和 `state/<v8 研究 SHA>/closed`。每个 Attempt 仍按 Mission 与 Attempt 身份单独建目录。运行期间升级时另建版本路径，旧 Mission 继续使用入场时冻结的路由、工件和原状态路径。

| 版次 | 研究入口 SHA-256 | 封闭入口 SHA-256 |
|---|---|---|
| v1 | `993803aea40cca7ac6e39f325d6d7bacd88f66a9d87361bdf5cdaf4b80afa789` | `7ec45567a024f52fa314a2325df2c30bb2609fc6c475ed05c08c6935bc763290` |
| v2 | `7fd9e618bd53ce059e9de621ea65b012d9ccaa04f1c34f1b1b0de9746dae0c7c` | `8b92fa4d7d916c2aadb854ab942bd90b5f18202dcd6256ee895413bb87eafcc3` |
| v3 | `1df41727e176b718a8d872d47f0e422d9770f64c25fb8e73b5b7e69be763f4dd` | `f3f12f680ccb0ce3f7766f065d0a800d1cb8ca09dadab470ed469d78f636530b` |
| v4 | `7a0b5f7d447aa422824a2191dd5ac73f3f46e21add0a323a5ecaf022da252ea5` | `e0370551e1124bbf47fe23fbbe2453e24478bc26ebd1a310a439ee85654da160` |
| v5 | `037b8ede2397e1dff59d346fd90731ebd578b0173d3dec680a2ef84572c5d40b` | `4aabd002c7203079269b6131b15856d89d7466c923383947c80f9f85595f7e1e` |
| v6 | `b16c3cabd655ac074d51ab97f42b18783a180fa02d734a12192b9c875b67a53e` | `7e99949272960e6c0dea16fc8ae2d65a6a6c905417d551ffa74865e43082e967` |
| v7 | `2e9926bc34dc2a44cd6294ff0ef263dbbb20d41bbbac2068161c160591c33ad0` | `0bb41a311c36a1136c5839a435c0b9bcaee22bf3fd176f49afe0f097f4d73dbb` |
| v8 | `480c8922609981930694b313ef57798b33dd227a6e49980d4641fe5271fa1f0c` | `e02afc224c47668004fb0a3dc59b05128b7ebe9cf91dc724421972b57b06af9b` |

v5 只在 `read_public` 对象上增加可选的 `rationale` 说明。它须为非空文本，最长 1,024 字符。抓取地址始终仅取 `urls`，每个动作仍限一至两个 HTTPS 地址。v4 的冻结路由继续保存在相同目录结构下，路由 SHA 为 `af49ef5bc4a70ac80f82184eb83bdd9e4350d5fe1c4ecd84f594e6caaf67bb78`。

v6 对 Agent 自选的 GitHub REST issue 和仓库搜索结果生成索引。按 API 原顺序列出可容纳的完整行，单个来源的模型摘录仍限 2,400 字符。正文、标题和描述中的省略用 `…` 标明，缺失值为 `null`。索引保留原始 API 和网页链接，issue 行另外列出评论链接、PR 标识及上游实际提供的互动字段。页内没有额外排名或过滤。截断来源只对完整解码的前缀条目生成索引，并保留截断状态。原始捕获的字节和 SHA 仍是后续审核依据。v5 冻结路由 SHA 为 `c0ae7907837b9ceda60c1a2e2385babca2970acfaa241b77558bf3cb205b776e`。[GitHub issue 搜索限定符](https://docs.github.com/en/search-github/searching-on-github/searching-issues-and-pull-requests)

v7 提供两个可选的 GitHub 读取动作。两者只向 `api.github.com` 发出匿名 GET，保留原响应，遇到重定向就记录其 HTTP 状态。v6 路由 SHA 为 `57c8dd44123092c9142b513429019b4c647b35b4dbe5f4262b1305343f35dbae`。

- `{"action":"read_issue","owner":"OWNER","repo":"REPO","number":123}` 也可仅给 `url`，接受原网页或 REST issue 链接。一次预检两次读取额度，分别抓工单正文及评论首页（至多 10 条）。每个已执行的读取独立计数和持久化，原回执含 URL、抓取时间、HTTP 状态、字节长度及 SHA。摘录保留 API 原序和原文换行，字段包括作者、关联、时间、反应数和网页定位。每一行的 `body_clipped` 以及页内的 `rows_omitted` 标记摘录省略，`capture_truncated` 标记原始抓取受字节上限影响。[GitHub 工单评论端点](https://docs.github.com/en/rest/issues/comments#list-issue-comments)
- `{"action":"search_issues","min_comments":3,"sort":"comments","order":"desc"}` 消耗一次读取。可选字段还有 `keywords`、`label`、`repo`（OWNER/REPO）、`min_reactions`、`open` 和 `per_page`（1–20，默认 5）。可以完全省略关键词。排序可取 comments、reactions、interactions、created、updated。有明确排序时可给 asc 或 desc。模型决定筛选条件和后续来源，搜索结果按 API 给定顺序呈现。[GitHub 搜索 API](https://docs.github.com/en/rest/search/search#search-issues-and-pull-requests)

v8 的合同可显式设置 `worker_limits.discovery_first=true`。开启后，首笔 GitHub 搜索只能是跨仓、零关键词的 `search_issues`，可自选开放状态、评论与反应门槛、排序和运行时列出的通用标签。搜索返回 HTTP 200 并向模型呈现真实候选行后，常规研究动作开放；失败或空搜索仍消耗原额度。合同也可用 `discovery_indexes` 冻结最多 8 个其他站点的可信索引 HTTPS URL，模型可以精确选择其中一个。宿主只验证该页直接返回 HTTP 200、保存了有正文的原始响应，索引身份与语义由冻结合同和证据审核负责。读取前，模型可凭非空 `stop_reason` 立即停止。模型预算、最终独立评审和候选来源归属仍由原合同管理。v7 冻结路由 SHA 为 `b7aa1e3a2119ea306084f748e3797cbf122a09612775ae6d7eff9054062d1946`。

两端各保留同一安装包 `installers/9339321042a8fdfdfb5cb26f087b62d0127cef90917c00bdc5e37db232101c19/private-workers.pyz`。重装到同一账户时先独立核对安装包的 SHA-256，再运行 `python3 -I -B "$worker_root/installers/$installer_pin/private-workers.pyz"`，其中 `installer_pin` 是本段给出的 SHA。安装包逐文件检查目标，已有内容、类型、所有者或权限不匹配就退出。写入新文件使用同目录临时文件和禁止覆盖的原子链接。包中路由适用于这两个已验证的账户；迁移到其他机器时需要新的路由及主机绑定。worker 包不包含 Hermes checkout、Python 环境、原始回执或凭据。

## 只读查回旧回执

使用原节点、冻结输入 JSON 和原 Attempt 状态目录。查询工具只读本地存储，不导入 Hermes、不连接模型、不派发回合。它重新校验对应版本的两个入口，并核对原 packet、指纹、主机、session、执行模式、原始来源 SHA 和终态。遇到缺失、非终态或不一致会报错。原始状态必须仍可读取；归档 worker 代码本身不能重建已丢失的输入、回执、来源字节或提供方记录。

```sh
reader_pin=884a534556b3b5ee33dc5062595043e5899fbe73d9bc6345e65de0bd7f95209c
python3 -I -B "$worker_root/tools/$reader_pin/query_worker_receipt.py" \
  --archive "$worker_root" --version "$original_version" --mode "$original_mode" \
  --entry-sha "$original_entry_sha" --state "$original_state" < "$frozen_packet"
```

`original_state` 是旧命令的 `--state` 父目录。模式取 `public_research` 或 `closed`。v2 起研究入口本身也支持 `--closed`；此时原始摘要仍取研究入口的 SHA。返回的 `receipt_replay=true` 仅标记只读重放。旧 v1 若曾将 Hermes 的预算耗尽提示记作完成，查回会忠实呈现原始状态；历史核查仍应对照当时的原生退出原因和日志。[查回工具](query_worker_receipt.py)

## 实际 token 与金额

1. **v2–v8 优先检查提供方的逐请求用量。** 在 `provider_requests[].provider_usage` 读取 `prompt_tokens`、`completion_tokens`、`total_tokens`。每条必须是可核对的非负整数，完整计量还要求总数为正。将所有原始请求求和，与终态的 `usage` 和最后一轮 `usage_cumulative` 核对。失败回合若返回了服务端用量，也应记入实耗。一个 session 内各回合快照是累计数，只计最终快照一次。不同 Attempt 即使相似也按各自唯一原生身份对账，查回同一 receipt 不增加实耗。
2. **v1 只能依赖 native SDK 的累计计数。** 缺逐请求凭据时，可单列来源为 Hermes SDK 的正数，终态与最后一轮仍须一致。SDK 的初始零值、口头声明、输出上限、估算器读数都不足以证明实际免费。v3–v8 的出站思考参数描述请求方式；如果需要核对推理 tokens，应优先采用提供方显式返回的明细。不要把隐藏思考文本当成计量凭据。
3. **区分发包、答复和计费。** `transport_entered` 是进入传输层，`body_sent` 表示客户端观测到请求体已发送，`http_status` 与 `provider_response_id` 可证明响应。是否产生费用和 token 数仍依赖提供方计量。计数缺失、格式不合法、累计不吻合，或已发包后超时且无法对账，都保留为未知。对多节点只报告已计量小计和未知 session 数，只在全部可核对时给完整总数。[用量汇总实现](private_mission_observation.py)
4. **货币金额保持未知。** 这些回执没有实际账单金额、适用的计费价格、套餐额度、缓存折扣和币种结算证据。报告写 `cost: null`。后续若取得账单，可按供应商实际提供的请求号、账户和时间窗口独立对账。模型 API、抓取流量和机器资源各自保留原始计量单位。

## v9 封闭开发回合（2026-11-21）

新合同可设置 `development_max_output_tokens`，取值为 1 至 16384 的整数。控制器将实际值写入绑定独立裁决和冻结工单的开发输入，worker 以该值配置原生 Agent 和 HTTP 请求上限，回执记录实际发送的上限及供应商提供的用量。未配置的回合沿用 5200。版本归档的研究实现 SHA-256 为 `1be16e9a99ba77cbc2e98f854be2aef5e7bda8022504271a78656ddd32345123`，封闭入口为 `873d5509a84584483ff2c96d91ac8dd44ae4cad0258ef8192060a97cde3ee790`。

Mac 和 Ubuntu 已分别安装并核验 20 个文件。新合同合入 `routes/f72d4404fa648cfc1b06f5d4abfbb6c587e6af550ba33e3a567c116e78dfff9d/routes.json`，该路由选择 v8 研究入口和 v9 封闭入口。安装包 SHA-256 为 `7147669124abbab6bb8bef5951a8019bd4b81a11bd694563a4e59f446dcadb4a`，只读回执查询器 SHA-256 为 `a0364cf68f6a55dfac0c7bb9edd6afef449b22f19b5369951199e2ddad043647`。在原合同上重放会继续使用原有路径。

## v10 公共索引读取（2026-11-21）

新合同设置 `numbered_public_indexes_v1: true` 后，规划和提案回合会收到事前冻结、按顺序编号的 `public_request_channels`。模型可以提交 `{"action":"read_index","ids":[1,2]}`，worker 把编号解析为冻结的完整地址，并对每条地址计一次 GET。同一索引端点上手抄变更的查询会返回格式提示；直接读取选中问题和回答仍可使用 `read_public`。编号读取关闭重定向，失败和重复请求沿用原生计数。

Software Recommendations 等 Stack Exchange 问题索引按来源顺序呈现 ID、标题、提问者、短摘要及问题和回答 API 地址。投影记录原始获取是否截断、完整条目数、显示预算省略行数，以及服务器返回的后续分页标记。已归档的原始字节与摘要可独立核验。用第二轮真实捕获离线重建后，六条均完整显示。正常入口的父子交接沿用原生回执标记的投影版本。[读取与测例](test_native_index_navigation.py)

两台机器分别核验 22 个安装归档文件。v10 研究 SHA-256 为 `c8f02ad4d2849ecdeb146bccb2e2c7199a1562abd3a81e5e6d39d6383669fa69`，封闭入口为 `e1ab709af162034b3557d4ce57f310b4f0c3752a6e6bf000953ce9bd573d7046`。本次两组 v10 路由为 `routes/108dc5bf8997197f17d915ba7511260fbd5bf6ff14f1c123d9663781d0d5ce5f/routes.json`，安装包为 `installers/5f323a3720e21564773d8cef350ded846755c5259fad3154f797c890dce7918c/private-workers.pyz`。历史合同继续按各自原路由查回。
