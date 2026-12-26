# 私有静态包交付

正式 Mission 可把现有的离线 HTML ZIP 交给本机私有渠道。渠道为通过独立发布前验收的原始 ZIP 签发 Ed25519 分离签名说明，记录产品、版本、完整 ZIP 和四个文件的摘要、关联 QA 凭据。ZIP 中原有的发布说明与公告草稿随包核验。签名密钥属于本机私有测试渠道。

新建首次冻结的 Mission 前，准备目录外的测试密钥、保存打印的公钥，并将渠道配置加入合同。目录和密钥使用绝对路径。目录由运行时按 0700 创建；已有目录须仅当前用户可访问。

```sh
python "$integration/private_release_channel.py" keygen "$KEY"
python "$integration/private_release_channel.py" validate --directory "$CHANNEL" --key "$KEY"
```

```json
{
  "private_release_channel": {
    "directory": "/absolute/private/staging",
    "signing_key": "/absolute/private/staging.key"
  }
}
```

普通父 Mission 和停止复核子任务均从原生 QA 账本核验准入。正常入口会自动签发符合条件的私有包，并把签发回执写入观察记录的 `private_staging`。HOLD 或未开工的任务返回空列表。历史纠错的专项私有 PASS 可通过同一渠道的 `stage --state "$QA_STATE" --candidate "$SHA"` 核验。此入口需要保留源 Mission 的权威账本、专项 QA 和实时作废记录。

```sh
python "$integration/private_release_channel.py" export --directory "$CHANNEL" --key "$KEY" --product "$MISSION" --output "$NEW_DIRECTORY"
python "$integration/private_release_channel.py" verify --public-key "$TRUSTED_PUBLIC" --bundle "$NEW_DIRECTORY/bundle.zip" --envelope "$NEW_DIRECTORY/envelope.json"
python "$integration/private_release_channel.py" feedback --directory "$CHANNEL" --key "$KEY" --candidate "$SHA" --event "$EVENT" --text "$NOTE"
python "$integration/private_release_channel.py" list-feedback --directory "$CHANNEL" --key "$KEY" --candidate "$SHA"
python "$integration/private_release_channel.py" rollback --directory "$CHANNEL" --key "$KEY" --candidate "$SHA"
```

每个产品以包清单内的 Mission 为标识。SQLite 事务一次写入包、活动版本和投递回执。相同候选重放返回第一次签发的回执；回滚之后重放原签发动作也会保持此前的回滚结果。回滚会重新检查前一版的私有准入。若当前为首版，回滚后渠道为空。前一版的准入已失效或需要直接下线时，可用 `rollback --withdraw` 清空活动版本。每条反馈绑定候选和事件 ID，可保留迟到的版本反馈；同一 ID 的冲突内容会被拒绝。已经导出的副本保留原字节，撤回状态以渠道当前记录为准。

2026-11-21 使用先前经双机独立 QA 的 Base64 ZIP，在私有目录中实际完成签发、核验、测试反馈和回滚。更改 ZIP 或签名后校验均拒绝。重新打开渠道并重放三个动作，分别只有一条事件。反馈来自验收脚本；这次演练未产生商店投递、宣传发送或真实用户反馈。商店账号、分发渠道、公开操作和金额仍依赖单独授权。[签名说明与实测回执](private-release-channel-observation.json)
