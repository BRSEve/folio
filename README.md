# Folio 证据工作台

Folio 是局域网共享文件库。Graphon Cloud 保存原件、建立索引并检索证据，DeepSeek V4.1 Flash 根据文字、图片和视频采样帧回答问题。FastAPI 同时提供 API 和网页。桌面浏览器与手机无需安装客户端。

## 安装与启动

在仓库根目录运行。需要 Python 3.11、启用索引的 Graphon Cloud 私有桶、该工作区的 editor 应用密钥、DeepSeek API 密钥，以及到两个服务的网络连接。浏览器也需能直连 Graphon 的 HTTPS 预签名上传地址。

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r apps/evidence_desk/requirements.txt
cp apps/evidence_desk/.env.example apps/evidence_desk/.env
```

使用 uv 时也可以用 `uv venv --python 3.11 .venv` 创建环境，再用 `uv pip install --python .venv/bin/python -r apps/evidence_desk/requirements.txt` 安装同一组依赖。

用编辑器填写配置，也可以在启动进程的环境中设置。环境变量优先。已有配置可用 `FOLIO_ENV_FILE` 指向工作台静态目录以外的文件。

| 配置 | 用途 |
| --- | --- |
| `GRAPHON_WORKSPACE_ID` | Graphon 工作区 ID |
| `GRAPHON_BUCKET_ID` | 已启用索引的桶 ID |
| `GRAPHON_API_KEY` | 工作区 editor 应用密钥 |
| `DEEPSEEK_API_KEY` | 调用 `deepseek-flash` 的密钥 |

需要新建桶时，可用 Graphon CLI 的 `graphon whoami` 核对当前账号，然后执行 `graphon --workspace WORKSPACE_ID buckets create BUCKET_NAME --permission private --indexing enabled`，再用 `buckets get BUCKET_NAME` 读取 ID。

**局域网共享。** 将下例中的 IP 换成主机连接该局域网的 IPv4。macOS 可在「系统设置 → 网络 → 当前连接 → 详细信息 → TCP/IP」查看，Linux 可用 `ip -brief -4 addr`。启动器会打印完整手机访问地址。

```sh
export FOLIO_LAN_IP=192.168.1.50
.venv/bin/python -m apps.evidence_desk.run_lan
```

同一局域网的手机在浏览器打开 `http://192.168.1.50:8371/`（替换为实际 IP）。主机防火墙需允许 TCP 8371，Wi-Fi 需允许客户端之间通信。所有可连接此端口的私网客户端共享同一文件库，均可上传、查看、下载、移除文件和消耗模型配额。部署在受信任的网络，HTTP 流量在传输中是明文。服务绑定指定私网地址，校验实际连接对端、Host、浏览器 Origin 和上传长度、类型与文件名。浏览器写请求使用同源 JSON。浏览器只收到限对象和操作的预签名上传地址，两项服务密钥由后端持有。

**仅在主机访问。** 在仓库根目录运行以下命令，然后打开 `http://127.0.0.1:8371/`。

```sh
unset FOLIO_LAN_IP
.venv/bin/python -m uvicorn apps.evidence_desk.app:app --host 127.0.0.1 --port 8371 --no-proxy-headers
```

## 文件、聊天与引用

- 文件库支持拖放和多选上传，单文件上限为 100 MiB。文件行展示 Graphon 的索引状态、索引错误、下载和移除确认。文件使用独立 UUID。移除影响所有库访问者。
- 证据问答支持新建、切换、重命名、删除会话。手机点「聊天列表」展开或收起。会话、草稿、已选文件与每条回答的证据保存在该浏览器的 IndexedDB 中，上次选中的会话保存在同源本地存储中。不同设备、浏览器配置和访问地址的聊天分别保存。清除站点数据会删除本地聊天。
- 后端按请求使用当前会话最近八轮完整问答来理解追问。默认「全库问答」使用 DeepSeek 规划清点、逐文件概述或内容取证。清点遍历 `desk/` 清单的全部分页，按文件键计数；逐项概述记录每个原件的摘要或失败原因。内容问题按取证对象分别做 Graphon Cloud 混合检索，再按命中版本读取原件、转写或正文。小型 UTF-8 文本可以直接精读。回答引用保留原始键、版本和片段，当次读取的证据文本同会话保存。打开原件始终请求记录的版本，仍需 Graphon 保留该版本。
- 选中 JPG、PNG、WebP、MP4、WebM 或 MOV 后可以直接问画面问题。后端先按键和版本查 Graphon 的相关片段，读取可用索引文字；同时读取同一版本的原件。图片缩放后交给 DeepSeek；视频根据索引时间段和视频时间线选取最多 20 个采样帧，以真实显示时间戳标记。DeepSeek 会接收当前问题、有限历史、证据文字和这些图像。长视频或快速动作可能落在帧间，回答可为「资料不足」。身份、精确动作起点均需证据。
- 点击回答中的数字引用，可以查看该次证据、打开原图、播放指定时刻或下载固定版本。视频在浏览器内通过 HTTP Range 播放；可播放的编码取决于浏览器。上限为 4K、一小时。超出处理范围的媒体仍可作为文件存储和下载。

## 可选的出镜人物比对

在主机执行 `.venv/bin/python -m pip install -r apps/evidence_desk/requirements-video.txt`。在静态目录之外设置 `FOLIO_FACE_HOME`。其中放入两个 OpenCV 模型，以及 `refs/<姓名或身份标签>/` 中每人至少两张独立、经授权且只有一张清晰人脸的 JPG/PNG 参考照。

| 主机文件 | 下载源 | SHA-256 |
| --- | --- | --- |
| `yunet.onnx` | [OpenCV YuNet](https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx) | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` |
| `sface.onnx` | [OpenCV SFace](https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx) | `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` |

文件行的「出镜人物」支持最多 120 秒的单轨 H.264 MP4。在主机抽帧并比对参考人脸，输出标签或「未知」、时间段和证据帧。参考照和特征在主机处理。

## 测试

离线单元测试可直接运行。浏览器联调需要运行中的服务、可用配额与 Node.js，测试会上传合成样本。图片和无声动画由脚本生成，文件名不含答案。测试会保存实际问题、回答、版本、截图和视频播放位置到本机输出目录。

```sh
.venv/bin/python -m unittest discover -s apps/evidence_desk/tests -v
npm install --prefix apps/evidence_desk/tests
apps/evidence_desk/tests/node_modules/.bin/playwright-core install chromium
.venv/bin/python apps/evidence_desk/tests/make_media.py output/media
export DESK_URL=http://127.0.0.1:8371
DESK_REPORT_DIR=output/chat-check node apps/evidence_desk/tests/chats.cjs output/media
DESK_REPORT_DIR=output/text-check node apps/evidence_desk/tests/browser.cjs
```

对 LAN 实例将 `DESK_URL` 换成启动器打印的地址。聊天验收包括同会话追问、跨会话上下文隔离、确认删除、刷新、关闭浏览器后恢复、另一浏览器的空会话和历史版本回看。竖屏用桌面 Chromium 的触控模拟。若需验证手机系统键盘、文件选择器及其视频解码器，需要另行使用真机。

接口资料：[Graphon Cloud Search](https://docs.graphon.ai/api/search/search-objects.md)、[Graphon Read Spans](https://docs.graphon.ai/api/search/read-spans.md)、[DeepSeek 视觉输入](https://api-docs.deepseek.com/guides/vision/)。

## 全库问答的证据范围

直接提问即可；手动选择文件会把取证限定到该文件。文件清点的数量由分页清单生成。逐项概述依次读取符合类型的文件，保留每个文件的结果和固定版本引用，大库耗时随文件数增加。清点期间并发上传或移除可能改变随后看到的清单。

事实问答每次最多拆为四个检索问题。带类型的查询每批最多 50 个对象，Cloud 混合检索每批取 20 个片段，再读取每个子问题的前六个候选文件。多个子问题可以分别读取录音和表格。图片和视频无需先命中文字。正文保留可用页码，带时间的转写可播放；视频采样和单文件大小限制见上文。全库单次视觉输入合计最多 32 MiB，每个子问题的文字输入最多 60,000 字。事实检索存在漏检的可能。逐文件清点不受这些候选数限制。

XLSX、XLSM 与 UTF-8 CSV/TSV 可按版本读取原表。引用卡展示工作表、单元格范围、表头、数值与原始格式；下载链接对应当次版本。解析使用工作簿保存的公式缓存值，未缓存的公式不能提供计算结果。原表上限为 12 MiB、解压 64 MiB、累计 20,000 行和 256 列；每次优先读取与问题相关的 24 行。旧版 XLS 和 ODS 依赖 Cloud 可用索引。当前后端调用 Cloud workspace 的 search/read-spans 与 storage 的 objects/presign。Engine collection 接口需要独立部署和密钥。

浏览器验收脚本为 `tests/library.cjs`。先准备原有 make_media.py 的两份样本、合成会议录音和工作簿并上传。录音说 Juniper 核定金额为 46,800 USD；原表「决议」的第二行写入 Juniper、46200、USD。文件分别取名 item-c.wav、item-d.xlsx。macOS 可用 `.venv/bin/python apps/evidence_desk/tests/make_budget.py output/media` 生成这两份样本，需安装 ffmpeg；上传时保留同一份本地 XLSX 供下载摘要比对。清点用例需要库内超过八个真实文件。以下命令从项目根目录运行，报告包含每次问题、实际回答、覆盖对象、打开的版本和播放器时间。

```sh
export DESK_URL=http://127.0.0.1:8371
export DESK_REPORT_DIR=output/library-check DESK_TEST_SHEET=output/media/item-d.xlsx
node apps/evidence_desk/tests/library.cjs videos count image video budget unknown
```
