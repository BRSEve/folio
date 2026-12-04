# Folio 证据工作台

Folio 在主机的私有目录保存原件、不可变版本和聊天。每个账户使用独立的 Graphon Cloud 私有索引桶。DeepSeek V4.1 Flash 根据 Graphon Cloud 返回的命中与片段回答。浏览器通过 HTTPS 登录，同一账户可从手机或电脑恢复聊天和引用。

## 安装与建号

在仓库根目录操作。需要 Python 3.11、Graphon 工作区应用密钥、DeepSeek API 密钥和主机到两项服务的网络连接。

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r apps/evidence_desk/requirements.txt
```

将 `.env.example` 复制到 `apps/evidence_desk/.env` 并用编辑器填写。可以用 `FOLIO_ENV_FILE` 指向主机上的私有配置文件。进程环境优先。

| 配置 | 用途 |
| --- | --- |
| `GRAPHON_WORKSPACE_ID` | Graphon Cloud 工作区 ID |
| `GRAPHON_API_KEY` | 主机应用密钥，使用能读写对象的 editor 权限 |
| `DEEPSEEK_API_KEY` | `deepseek-flash` 模型密钥 |
| `FOLIO_DATA_DIR` | 私有持久卷路径，默认 `apps/evidence_desk/data`。目录仅服务账户可访问，模式 `0700` |
| `FOLIO_TRACE_FILE` | 可选的私有 JSONL 计时路径。记录请求标识、状态、阶段耗时与计数 |

管理员为每人预建一个私有、启用索引的桶。核对工作区、桶的权限及索引设置后，用桶 ID 建号。密码由终端交互输入。每个桶 ID 只能分配一次。

```sh
graphon --workspace WORKSPACE_ID buckets create ACCOUNT_BUCKET --permission private --indexing enabled
graphon --workspace WORKSPACE_ID buckets get ACCOUNT_BUCKET
export FOLIO_DATA_DIR=/path/to/private/folio
.venv/bin/python -m apps.evidence_desk.admin add-user ACCOUNT --bucket BUCKET_ID
```

## HTTPS 启动

将证书和私钥放在静态目录外。证书 SAN 包含要访问的局域网 IP 或主机名，手机和电脑都要信任签发证书的 CA。用 DNS 名访问时设置 `FOLIO_TLS_NAME`，并让局域网 DNS 将该名称指向下方绑定的 IP。

```sh
export FOLIO_LAN_IP=192.168.1.50
export FOLIO_TLS_CERT=/path/to/folio-cert.pem
export FOLIO_TLS_KEY=/path/to/folio-key.pem
.venv/bin/python -m apps.evidence_desk.run_lan
```

手机打开启动器打印的 HTTPS 地址。主机防火墙需允许所用局域网的 TCP 8371，Wi-Fi 需允许客户端间通信。启动器只绑定指定私网 IPv4，使用实际连接对端与 Host 校验，要求所有写操作来自同源。浏览器登录使用 `Secure`、`HttpOnly`、`SameSite=Strict` 会话 Cookie。

本机开发可以使用含 `127.0.0.1` SAN 的测试证书和独立端口。

```sh
unset FOLIO_LAN_IP
.venv/bin/python -m uvicorn apps.evidence_desk.app:app \
  --host 127.0.0.1 --port 18372 --no-proxy-headers \
  --ssl-certfile /path/to/dev-cert.pem --ssl-keyfile /path/to/dev-key.pem
```

每个数据目录运行一个服务进程。SQLite 使用 WAL，已保存的文件、索引任务和聊天会跨重启恢复。后台以版本固定的对象键同步，通过重试查询现有对象和索引状态。若 Graphon 仍报告已同步对象的索引失败，界面显示服务返回的原因，主机保留该版本供下载与重试核对。

## 文件和问答

- 文件上传先写入 Folio 私有目录并记录 SHA-256，单文件上限 100 MiB。界面单独显示原件已保存和索引状态。文件行可上传新版本，已有引用仍打开保存时的版本。
- 提问、追问、清点和逐项摘要都使用同一条聊天链路。Folio 把当前问题与有权限的对话历史发送给 Graphon Cloud。Graphon 的搜索接口最多接受 32,000 字符，超出时保留最近上下文和完整的当前问题。
- 个人文件、单文件和全库问答对每个所选库检索一页混合排序结果（10 个 passage）。Folio 核对访问权限和版本，读取这页全部命中的正文与原始片段，并跟完片段续页。DeepSeek 收到原始排名、位置、正文、转写、媒体引用和聊天上下文。个人相册或共享视频版本清单已保存的拍摄时间以 `folioCapturedAt` 附在引用旁。搜索结果代表这次召回范围，全库文件数可从文件库查看。
- 聊天正文逐字展示 DeepSeek 的最终回答。独立的「召回证据」区按回包顺序列出证据片段和可打开的原件版本。作答提示词按题目所问的字段和精度组织答案，查找 ATM-Bench 记忆时使用召回对象的原始记忆 ID。提示词是 Folio 的实现选择，参考了 [ATM-Bench 评分规则](https://github.com/JingbiaoMei/ATM-Bench/blob/main/memqa/utils/evaluator/README.md)和[公开榜单答案](https://atmbench.github.io/docs/graphon-v1/deep-deepseek-v4.1-flash/predictions.json)。
- DeepSeek 直接读取支持的图片。PDF 等文档片段通过 DeepSeek Files API 上传，解析后的附件保留一小时。支持的 WAV、Ogg 录音通过 DeepSeek ASR 转写。每个命中的视频版本额外调用一次 Graphon `ask`（HTTP `/answer`），请求描述命中时间段的画面、逐字辨认可见文字并标明时间引用。DeepSeek 同时收到原片段、可用转写、Graphon 的完整描述和来源。描述失败时会标明原因，原始命中仍会传递。其他仅能传递链接的格式也会在聊天中标明。
- 聊天显示并保存 DeepSeek 返回的回答。数字引用打开对应文件版本。上游请求失败时，该轮显示失败原因，可以重试。
- 点击引用可查看文字与位置、打开原图、查看视频证据帧，或者用 HTTP Range 跳转播放。支持 JPG、PNG、WebP、MP4、WebM、MOV 和常见音频的浏览器预览。可解码的视频上限为 4K 和一小时。
- 「移除」会将文件从当前清单和检索候选中移除。保留的版本仍可从自己的历史引用打开。按策略需要永久清理时，由管理员核对账户、文件 ID 和版本后执行 `admin purge-version ACCOUNT FILE_ID VERSION_ID --confirm-version VERSION_ID`。引用显示「版本已删除」，后台清理该版本的原件、缓存和 Cloud 对象。

### 仅 ATM-Bench 的结构化聊天

线上共享库使用 `atm-bench-raw-meta-v1`。将 `FOLIO_ATM_BENCH_OBJECT_CATALOG` 指向该桶的完整入库清单，并与桶 ID、访问账户、DeepSeek 授权一起配置。清单格式为 `{"bucket":"桶 ID","objects":[{"id":"原始记忆 ID","key":"对象键","version":"对象版本"}]}`，每个媒体原件、附文和邮件各占一项。发布新桶版本时同时更新清单。清单只保存对象身份和版本。

选择「仅 ATM-Bench」后，首轮检索保留提交题面的首尾空白，追问携带已授权的对话上下文。`retrieval.query` 保存实际搜索文本。每轮向 Graphon 发送一次整桶混合对象搜索，取前 50 个对象。按原排名保留首次出现的 10 个不同记忆 ID，候选不足时使用实际数量。邮件按固定版本读取完整 UTF-8 原文。照片和视频从同 ID 的固定版本附文读取完整字段，无附文的媒体读取原件的对象元数据并校验版本。已有的视频拍摄时间取自同版本清单。进程可复用已读取的不可变版本。

DeepSeek 输入包含按入选顺序排列的 `memories` 和 `question`。作答模型为 `deepseek-flash`，请求显式设置 `thinking.type=enabled`、`reasoning_effort=high`。聊天保存和展示模型的最终正文。每轮的 `retrieval.results` 保存全页排名、对象键、版本和记忆 ID，`retrieval.selectedMemoryIds` 保存实际输入顺序。`generation` 记录提供方响应 ID、用量和结构化用户消息的 SHA-256。证据卡保留原件入口、版本、首次命中排名，以及用于补全的附文版本。

### 接入 ATM-Bench

管理员在 Folio 的 `.env` 中加入以下两项并重启服务。示例桶 ID 对应本工作区的原始素材桶 `atm-bench-raw-v1`。请按实际工作区和账户替换配置。

```sh
FOLIO_ATM_BENCH_BUCKET_ID=bkt4mK0k34P3w
FOLIO_ATM_BENCH_USERS=alice,bob
```

获授权账户在「文件库」看到只读的「ATM-Bench 文件库」，可以按邮件、图片或视频分页浏览、查看索引状态和下载固定版本。默认「全库问答」同时检索个人文件和 ATM-Bench。也可选择「仅 ATM-Bench」或「仅个人文件库」。两个库分别保持 Graphon 返回的顺序，结果合并交给 DeepSeek。ATM-Bench 的完整目录可在文件库分页查看。

ATM-Bench 原件保存在 Graphon。数据所有者允许把召回的全部内容（含图片、视频片段链接、正文和其他附件）交给 DeepSeek 后，管理员设置 `FOLIO_ATM_BENCH_ALLOW_DEEPSEEK=1` 并重启服务。该设置仅对已获共享库访问权限的账户生效。关闭时，全库问答仍可使用个人文件。

若主机已有经过确认的 ATM-Bench 视频原件，可以设置 `FOLIO_ATM_BENCH_LOCAL_VIDEO_MANIFEST` 指向主机私有 JSON 文件。它包含 `bucket`、`root` 和按 Graphon 对象键索引的 `versions`，每项记录 `version`、`size`（字节）、`sha256` 和可选 `capturedAt`。Folio 对 Graphon 给定的桶、键和版本核对本地快照的大小与 SHA-256，再从快照处理播放范围。没有已核验的同版本副本时通过 Graphon 读取原件。

工作区的应用密钥由 Folio 持有。账户授权撤回或来源桶变更后，对应历史回答和原件访问停止提供。

ATM-Bench 桶只能用作共享来源。为各账户建号时仍需各自的私有桶。

可选出镜人物比对使用 `requirements-video.txt`。在私有的 `FOLIO_FACE_HOME/<账户ID>/` 放置 YuNet、SFace 权重及经授权的 `refs/<标签>/` 参考照，每人至少两张。该功能读取所属账户的固定版本 MP4，支持最多 120 秒的单轨 H.264。模型文件分别命名 `yunet.onnx` 和 `sface.onnx`。

## 旧库与聊天迁移

主机已有相册原件时，可以把已核对的清单导入指定个人账户。清单是 JSON 数组，每项包括相对于原件根目录的 `path`、原文件名 `name`、媒体类型 `mime`、字节数 `size`、`sha256` 和可选 ISO 拍摄时间 `capturedAt`。优先从相册的资产记录解析原件，排除派生预览和应用数据。

```sh
.venv/bin/python -m apps.evidence_desk.admin import-album ACCOUNT --root /path/to/originals --manifest /path/to/album.json
.venv/bin/python -m apps.evidence_desk.admin import-album ACCOUNT --root /path/to/originals --manifest /path/to/album.json --apply --report /private/path/import-receipt.jsonl
```

使用服务的 `FOLIO_DATA_DIR`。该命令验证原件哈希，把原件写入私有存储并排入常规 Graphon 索引队列。重复运行同一清单时复用账户内同内容的版本。导入的版本按需参与问答，导入和索引阶段不调 DeepSeek 生成摘要。可用 `FOLIO_BACKGROUND_WORKERS` 调整后台并行数，默认 2，上限 16。

以经确认的归属清单作为输入。清单每行提供账户、旧对象键和旧版本，可加原件预期 SHA-256。一个旧文件的多个版本按从旧到新的顺序排列，最后一项成为当前版本。

```json
[
  {
    "owner": "ACCOUNT",
    "key": "desk/00000000000000000000000000000001/item.txt",
    "version": "ver_example"
  }
]
```

先预览，再应用。进程使用同一个 `FOLIO_DATA_DIR`。

```sh
.venv/bin/python -m apps.evidence_desk.admin migrate --bucket OLD_BUCKET_ID --manifest /private/path/manifest.json
.venv/bin/python -m apps.evidence_desk.admin migrate --bucket OLD_BUCKET_ID --manifest /private/path/manifest.json --apply
```

迁移逐条校验旧版本和新增字节，保存旧到新版本映射，并排队同步到目标私有桶。重复执行同一清单会复用已迁移版本。切换前核对哈希、索引状态和引用。

旧聊天要从**原访问地址及原浏览器配置**打开 `/legacy-export.html`，主动下载 JSON。HTTPS 与旧 HTTP 地址各有独立 IndexedDB。完成文件与版本映射后，在新版聊天列表选「导入旧聊天」。服务端逐一验证引用归属。涉及无法核对引用的回复保留问题和状态提示。导出文件含聊天与证据，请放在私有目录。

### 回滚

切换前停止写入并备份整个 `FOLIO_DATA_DIR`，同时记录旧桶、目标桶映射、代码版本和证书配置。旧共享桶保留作只读迁移来源。新旧服务可用独立端口和卷并行验收，完成归属核对前继续使用旧入口。

切换后的回滚先暂停新版写入，备份切换后的 SQLite、原件和映射，再切回已验证的账户隔离版本及其数据副本。恢复数据备份时需保留并核对备份点后的新增操作。若只有旧共享版可用，可进入维护窗口从私有备份恢复新版。避免把私人文件卷配置给共享版。

## 测试与计时

```sh
.venv/bin/python -B -m unittest discover -s apps/evidence_desk/tests -v
npm install --prefix apps/evidence_desk/tests
apps/evidence_desk/tests/node_modules/.bin/playwright-core install chromium
```

测试账户各使用一个隔离 Graphon 桶。`DESK_TEST_ACCOUNTS` 为仅本机可读的目录，包含 `account-a.json`、`account-b.json`，字段为 `username` 和 `password`。下列脚本使用测试 HTTPS 证书与合成素材。

```sh
export DESK_URL=https://127.0.0.1:18372
export DESK_REPORT_DIR=/path/to/test-output
export DESK_TEST_ACCOUNTS=/path/to/private/test-accounts
FOLIO_BENCH_MODE=after node apps/evidence_desk/tests/benchmark.cjs
node apps/evidence_desk/tests/private.cjs prepare
# 重启同一测试实例后
node apps/evidence_desk/tests/private.cjs restart
```

`benchmark.cjs` 读取报告目录的 `fixtures/` 和 `fixture-manifest.json`，用默认全库入口记回答、引用、打开原件和播放时间。设置 `FOLIO_TRACE_FILE` 后可按 `X-Folio-Trace` 拼接服务端阶段记录。`private.cjs` 针对已准备 `item-b.mp4`、`item-e.txt` 的测试库，创建测试聊天、更新素材版本并验证账户间拒绝、同账户换浏览器和重启恢复。原有 `browser.cjs`、`chats.cjs`、`library.cjs` 保留供旧流程复现。

接口使用 Graphon Cloud workspace 的 `search`、`read-spans` 和 storage 的 `objects`、`presign`。聊天按 Graphon 返回的固定版本读取召回片段。文件下载、预览和后台文件摘要有各自的原件读取路径。
