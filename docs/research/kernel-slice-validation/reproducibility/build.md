# 从固定源码重建控制器

发布树为 `ecffc4cf05c2a764f45956fbaeab1441126f54f4dcd015c90d8a3bf53577ce29`。源档的 90 个文件来自原始构建器实际读取的两个开发目录，包含两个 worker、当前浏览器驱动、两份历史驱动、运行时 SQL 和规则。源档保留原仓库路径；构建程序把两个源码根映射到发布目录。[源文件及目标路径](source-lock.json) · [环境及运行时清单](runtime-inventory.json) · [可移植合同](contract-portable.json)

Hermes 父提交为 `eb57ec50318eab4f3903fc362254d3b8f794a054`。采集时集成源文件尚未纳入该提交，旁边的 collaboration-runtime 也没有 Git 元数据。每个输入文件的 SHA-256 和内容寻址 ZIP 共同固定这次源码；单独检出该父提交不足以复建控制器。

## 从干净检出构建

独立套件可直接用 Git 克隆到新目录。套件不依赖远端仓库或现有 Git 对象。

```sh
git clone /path/to/controller-replay-kit.bundle clean-release
cd clean-release
```

使用 CPython 3.14.9。在本目录或私有发布套件的检出根目录执行以下命令。`work` 是新建的临时目录。`-I -B` 在隔离模式下运行并禁止向发布树写入字节码。产品 Hermes 环境和开发目录均无需放入 Python 路径。

```sh
kit=$(pwd -P)
work=$(mktemp -d)
mkdir "$work/home" "$work/wheels"
python3.14 -I -m venv --copies "$work/venv"
py="$work/venv/bin/python"
env -i HOME="$work/home" PATH=/usr/bin:/bin "$py" -I -B "$kit/rebuild.py" build --output "$work/out"
```

构建只使用标准库。导入与私有账本回放需要三个固定依赖。先通过公开索引下载校验过的 wheel，再从本地安装。在离线环境可以直接使用已有的、匹配本机架构的 wheel 目录。锁文件给出 CPython 3.14 普通 GIL 构建在 macOS arm64、glibc Linux x86_64/arm64 上的候选哈希；本次独立复建验证了 macOS arm64。

```sh
env -i HOME="$work/home" PATH=/usr/bin:/bin PIP_CONFIG_FILE=/dev/null "$py" -I -m pip download \
  --disable-pip-version-check --no-cache-dir --only-binary=:all: --require-hashes \
  --index-url https://pypi.org/simple --dest "$work/wheels" -r "$kit/requirements-replay.txt"
env -i HOME="$work/home" PATH=/usr/bin:/bin PIP_CONFIG_FILE=/dev/null "$py" -I -m pip install \
  --disable-pip-version-check --no-index --find-links="$work/wheels" --only-binary=:all: \
  --require-hashes -r "$kit/requirements-replay.txt"
release=ecffc4cf05c2a764f45956fbaeab1441126f54f4dcd015c90d8a3bf53577ce29
env -i HOME="$work/home" PATH=/usr/bin:/bin "$py" -I -B "$kit/verify_imports.py" "$work/out/$release"
```

导入校验覆盖发布树中全部 85 个 Python 模块，检查运行时路径并执行临时 Ed25519 密钥签名验签。浏览器、原生 worker、真实模型及飞书发送在历史记录回放中均无需启动。浏览器清单中的二进制摘要只描述采集时本机安装的版本。两端 worker 的历史比对来自部署时的健康回执，此次重新读取了本机 worker。

## 源档与发布树的校验规则

如仍持有两个原始开发目录，可在另一个空目的地运行以下命令重做采集。源目录变化导致发布摘要偏离时，命令会终止；输出目录应与源档目录分开。

```sh
"$py" -I -B "$kit/rebuild.py" capture \
  --hermes /path/to/hermes-agent --runtime /path/to/collaboration-runtime --output "$work/recapture"
cmp "$work/recapture/source-lock.json" "$kit/source-lock.json"
archive=source-644f695ca66d257990ecdb53fc22a11c5d8c1faf37fd17efd18c93d516d88909.zip
cmp "$work/recapture/$archive" "$kit/$archive"
```

源档采用不压缩 ZIP，按路径排序，时间、Unix 模式和文件名编码固定。发布 SHA-256 的输入是按包内 POSIX 路径排序的 `UTF-8(path) + NUL + SHA256(file_bytes)` 拼接，单文件摘要使用 32 字节原始值。该发布协议覆盖路径和内容；文件系统时间与权限不参与计算。

`contract-portable.json` 保留当时模板中的功能开关、轮数、研究范围和准入规则；机器路径、登录目标和签名密钥位置用绑定占位符表示。原模板的字节摘要保存在运行时清单。历史任务的实际合同来自独立保管的私有回放证据。构建套件和三个依赖只覆盖控制器构建、导入和离线回放；运行新的真实任务还需要 Hermes 主机环境、提供方接入和业务授权。

## 复核已结算与暂停记录

`private_fixture` 指向独立保管的冻结证据目录，`reference` 指向其对应的 `replay_reference.json`。两者都由证据保管方单独提供。下列摘要对应本次归档。回放入口重新校验 561 个私有输入文件、发布树和预期回执；它为可写的 SQLite 副本分配新的临时目录。

```sh
private_fixture=/path/to/retained/private-fixture
reference=/path/to/retained/replay_reference.json
seal=8142a80d05a08481b7878cd681bc575df47c9911e793481ac2d5f6422f3c1029
env -i HOME="$work/home" PATH=/usr/bin:/bin "$py" -I -B "$kit/replay.py" \
  --bundle "$work/out/$release" --fixture "$private_fixture" \
  --fixture-sha256 "$seal" --reference "$reference"
```

## 重建 season 当前部署 ebc954fb

当前版本的两个开发目录源文件已经按发布树和已安装文件核对后封存。复建使用同一台 Mac 上的新工作目录、空 HOME 和独立虚拟环境，三个依赖用本地固定 wheel 安装。92 个文件逐字节匹配部署版，87 个模块从重建目录导入。17 条历史 Mission 的隔离回放与部署时的记分逐字节相同，两个批次的 4 条现场记分也都能从各自私有归档复现。最初的 `ecffc4cf` 源包及默认命令仍可独立使用。[当前版本源锁](releases/ebc954fb/source-lock.json) · [复建与回放记录](releases/ebc954fb/rebuild-proof.json)

在本目录执行，沿用上面的独立解释器 `py` 和新输出目录 `work`。

```sh
release=ebc954fbf3e588566509663c89d7a8aa2369eae1c47b97d3b8191c7995f550d3
"$py" -I -B rebuild.py build --source releases/ebc954fb --output "$work/out" --release "$release"
"$py" -I -B verify_imports.py "$work/out/$release" --lock releases/ebc954fb/source-lock.json
```

## 重建后续部署 c5914443

将上节的 `release` 设为 `c59144433ac2a5ac0a6a025b53ef6bdb88f9d41dd938a6717d244962431545bc`，将 `--source` 改为 `releases/c5914443`，同时使用对应的 `--lock`。同机独立解释器验证 92 个文件与部署一致，导入 87 个模块。新版本的隔离回放与部署前封存的 19 条原始 Mission 输出逐字节一致。[新版源锁](releases/c5914443/source-lock.json) · [重建记录](releases/c5914443/rebuild-proof.json)

## 重建选段补正版本 8bd05353

沿用同一离线构建命令，使用 `--source releases/8bd05353`、对应的 `--lock` 和发布摘要 `8bd05353353f4180ea80e75de390cf335d21230390a058616f5c2af7d4b9b675`。该包以 `c5914443` 的封存运行时为底，仅覆盖四个引用修复文件。验证 92 个发布文件与当前部署逐字节一致，21 条历史任务的离线回放一致。[源锁](releases/8bd05353/source-lock.json) · [复建与部署结果](releases/8bd05353/rebuild-proof.json)

11 月 23 日追加两版，均沿用同一离线构建命令、各自 `source-lock.json` 里的完整树摘要及同一 92 文件清单。`2c2a12b4` 修复空评审达到输出上限后的收尾，`7312df53` 补充受控的原文坐标。两版各独立导入 87 个模块。使用 944 份封存输入复跑 23 条历史 Mission，新旧版除发布摘要字段外结果一致，没有新增派工、模型请求或外发。候选均经过 Mac 隔离复建及同主机回放，Linux 的复建环境未验收。[空评审修复复建](releases/2c2a12b4/rebuild-proof.json) · [原文坐标修复复建](releases/7312df53/rebuild-proof.json)

后者的持久私有夹具保存在 Mac 操作员本地 `Library/Application Support/Hermes Mission Archives/p0-20261123-7312df53/private-fixture`。该目录在写入时核对了全部 944 份输入文件，封条 SHA-256 为 `586d8b060d7bf62082147f7da2103b97c823ba53f97bb261f1fc235a24cb8c28`。使用同一上级目录中的 `reference-<完整版本摘要>.json` 和 [离线回放入口](replay.py) 即可复跑。需要授权读取私有归档。

两个真实窗口在 `7312df53` 上结算后，保存了一份追加夹具在 `Library/Application Support/Hermes Mission Archives/p0-20261123-7312df53-after-field/private-fixture`。该夹具封存 1,050 份原始输入，25 条历史 Mission 的两次冷回放逐字节一致，前 23 条的原有结果也逐项一致。沿用同一发布包，改用追加夹具、同目录上一级的参考清单及其封条 `90e3d046dcd8ac3190ef8490192bca13b08a8bdb412cf5b38e40300f5457934e`。[最新回放摘要](releases/7312df53/final-field-replay.json)

`af42dab3` 的独立评审坐标修复仍为 92 文件。`bcceea81` 增加封存文件验收、浏览器子进程和专用卷三份源码，发布包为 95 文件，隔离导入 90 个模块。两版均用相同的 1,050 份原始输入复核 25 条历史业务结论。做新版回放时，以追加夹具目录的原参考清单作为副本，并只替换其 `release` 为对应新锁的完整摘要。[引文修复复建](releases/af42dab3/rebuild-proof.json) · [文件验收复建](releases/bcceea81/rebuild-proof.json)

`bcceea81` 两条现场任务结束后，追加夹具保存在本机 `Library/Application Support/Hermes Mission Archives/p0-20261123-bcceea81-after-field/private-fixture`，含 1,117 份原始输入。27 条历史 Mission 两次冷回放结果逐字节一致。`c7ffb979` 包含 96 文件、隔离导入 91 模块，并保留这 27 条历史结果。复跑时使用追加夹具和同目录上一级的参考清单副本，封条为 `e71bfa8b9a777083ac2d390382e82687c45401f3893be1c816f340d9e319da98`。[27 条现场回放](releases/bcceea81/final-field-replay.json) · [摘要修复复建](releases/c7ffb979/rebuild-proof.json)

定向补查候选 `67708046` 基于 `c7ffb979` 源档，仅更换三个经审阅文件。同机空 HOME、独立 Python 3.14.9 环境重建 96 文件并验证 91 个模块。沿用相同的 1,117 份冻结输入，候选两次冷回放逐字节相同，与当前部署相比只变更发布摘要字段，27 条历史业务结果一致。新合同的补查能力需要两台调查路线匹配新的 worker 摘要后才能启用。此候选尚未部署。[源锁](releases/67708046/source-lock.json) · [复建及回放凭据](releases/67708046/rebuild-proof.json)

选段封存候选 `4f21b4e6` 从 `67708046` 源档只替换公用 worker 和原生回执读取端。两个新目录各自得到相同的 96 文件构建，独立解释器验证 91 个模块。沿用相同的 1,117 份输入，两次冷回放逐字节相同，和 `67708046` 的 27 条业务结果逐项一致。新投影器重新核对先前封存的 A、B 各 6 条来源成员。该候选已封存于本地。观察器和新版 worker 的独立验收见现场交接。[源锁](releases/4f21b4e6/source-lock.json) · [复建及回放凭据](releases/4f21b4e6/rebuild-proof.json) · [现场交接](../project-evidence/e3-assigned-next-readiness/field-handoff.md)

父规划失败收尾的本地候选 `d6f93a33` 基于 `4f21b4e6` 封存源码，两份源码打包逐字节相同。把 `rebuild.py build` 的 `--source` 指向 `releases/d6f93a33`，`--release` 使用源锁的完整版本摘要。复建 96 个文件并在隔离解释器中验证 91 个模块；以相同的 1,117 份输入独立回放 27 条原始 Mission，业务结果完全一致。16 项针对性测试覆盖已核实的父规划失败、原帖回复去重和数据库初始化中断。现场计划仍绑定 `4f21b4e6`，`d6f93a33` 尚未部署。[源锁](releases/d6f93a33/source-lock.json) · [复建及回放凭据](releases/d6f93a33/rebuild-proof.json)
