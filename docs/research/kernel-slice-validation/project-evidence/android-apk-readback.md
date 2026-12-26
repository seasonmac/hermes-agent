# E4 · Android 单 APK 冷核验

发布计划先独立固定签后 APK 的 SHA-256、Android 包名、`versionCode` 和完整签名证书 SHA-256 集合。Android SDK 和 Java 路径由操作员从已核实的本机环境提供。冷核验用同一份只读临时快照执行 `apksigner verify --verbose --print-certs` 和 `aapt2 dump badging`，在每个工具完成后再次核对完整包摘要。多签名包对每一枚获准证书重复提供 `--signer-sha256`。 [核验入口](../integration/android_apk_readback.py)

以下命令从仓库根目录对已有诊断 APK 复跑。`apk` 指向原诊断归档中经独立固定摘要的副本，`tools` 和 `java` 指向现有工具。验签只需要 APK 内公开证书。 [原工具链凭据](android-toolchain.json)

```sh
apk=/path/to/retained/probe.apk
tools="$HOME/Library/Android/sdk/build-tools/36.0.0"
java='/Applications/Android Studio.app/Contents/jbr/Contents/Home'
python3.14 -I -B docs/research/kernel-slice-validation/integration/android_apk_readback.py \
  --apk "$apk" --build-tools "$tools" --java-home "$java" \
  --apk-sha256 691ce11bf9824761316888ec861d084d7ed3972c8ed4432578e45183333e3593 \
  --package local.hermes.toolchainprobe --version-code 1 \
  --signer-sha256 8003cdf94309d39aabe0eedae1056b04bc918ec42ac2d1a1129124be917c1777
```

现有 SDK Build Tools 36.0.0 和 Android Studio JBR 对原诊断包返回 `artifact_verified`、`device_verified: false`、`distribution_verified: false`。实际运行拒绝了错误摘要、包名、版本及签名指纹。仅更改离线副本的 ZIP 注释后，`aapt2` 回读的包名及版本仍一致，冷核验因完整字节不同拒绝。原 APK 字节一致。标准测试入口另通过 11 项，包括签名者缺失、签名清单歧义、包元数据重复和快照改变。 [行为测试](../integration/test_android_apk_readback.py)

现场验收仍使用获准的实际候选与应用签名身份。非作者在获准目标设备上采集首次安装、启动、独立原任务、升级及恢复方式的原生凭据。渠道重签名或改变分发工件时，另核对实际分发映射和设备读回。当前只有 AVD 配置，缺本地可执行模拟器。 [设备与分发验收条件](release-channel-readiness.md#e4-android-候选补充项)
