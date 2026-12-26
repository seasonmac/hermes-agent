# 离线 Chrome 文件输入与下载

本机 macOS 的 Chrome 158.0.8127.36 使用 CDP 1.3 完成了实际文件输入和下载。两个合成的纯文本分别为 6 和 22 字节。驱动核对浏览器原生文件路径、MIME、字节数和 SHA-256，再由可信夹具页用一个零字节连接两份内容。浏览器下载事件、实际落盘路径和独立预期均指向同一份 29 字节输出。[实机回执](real-chrome.json)

探针复用现有私有驱动的匿名 DevTools 管道、独立 Chrome 配置和离线请求拦截。固定夹具页及外层 iframe 在这次运行中启用下载，输入和输出目录由探针创建且仅属主可访问。DevTools 下载启动事件绑定夹具帧和 GUID，完成事件绑定同一 GUID，浏览器报告的下载路径也与预期相符。探针用目录描述符和禁止跟随符号链接的方式重新打开唯一的 GUID 文件，比较实际字节和独立计算结果。现有部署的驱动摘要和探针引用的基础驱动逐字节一致。[Chrome DOM 协议](https://chromedevtools.github.io/devtools-protocol/tot/DOM/#method-setFileInputFiles) · [Chrome 下载协议](https://chromedevtools.github.io/devtools-protocol/tot/Browser/#method-setDownloadBehavior)

真实 Chrome 反例把页面行为改为只显示成功文字，探针因缺少原生下载完成事件而拒绝。路径规则还拒绝上级路径、符号链接和 4097 字节输入。4096 字节是宿主重新打开文件时的上限。测试在固定的小文件和受控页面上完成，计为本机文件交互可行性。

## 任务级文本文件验收

`bcceea81` 在 Mac 私有控制器上发布了独立的 UTF-8 文本文件验收，默认合同保持原样，只在两个盲封存 Mission 中启用。独立评审在研发前封存两个实际输入和精确预期输出，验收只向浏览器执行路径提供所需文件。Chrome 的 profile、临时文件、输入及输出使用同一专用 64 MiB HFS+ 卷，下载验收对照原生事件及落盘字节。在隔离实测中确认字节与目录容量上限，测试浏览器完成下载后正常卸载。[受限存储](storage-proof.md) · [真实 Chrome 回执](bounded-real-chrome.json) · [部署](deployment.json)

用合成原生回执通过普通控制器入口运行，成功案例证明同包只在真实独立文件输出相符后接受。另复核回显、缺独立用例、原始回执无法确认、存储失败及篡改等边界，冷复核重查原用例、浏览器计划回执、三个源文件及输出字节。正常案例的父任务占用 2 回合、子任务占用 8 回合，各自沿用 10 回合上限。现场 E3 仍需真实来源、真实成品和未见输入，DOCX／ODT 的解析及回写也需另行验收。[普通入口凭据](complete-controller-synthetic.json) · [联合验证](integrated-tests.json)

从仓库根目录运行探针和回归。

```sh
python -B docs/research/kernel-slice-validation/integration/browser_file_capability.py
scripts/run_tests.sh docs/research/kernel-slice-validation/integration/test_browser_file_capability.py
```
