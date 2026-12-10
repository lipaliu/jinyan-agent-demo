# 金颜 Agent · 视频复刻工作台

金颜通过参考视频和人物、穿搭、场景等素材调用火山方舟 Seedance，生成新的竖屏短片。浏览器通过本地 Flask 服务提交任务，后端用 SQLite 保存任务、方舟单号和归档状态。输出为 720p、9:16 的 MP4。

## 启动

安装 Python 3.12 和 FFmpeg，并确保终端可以执行 ffprobe。在项目目录中运行：

```powershell
python -m pip install -r requirements.txt
python -m jinyan_backend --data-dir D:/Mira/local-data/jinyan-agent/workbench --port 18800 --prompt-key
```

然后访问 [本地工作台](http://127.0.0.1:18800/)。

- 爆款复刻可设置参考视频、穿搭、人物、场景、姿势、任务名称和复刻要求。
- 爆款库由本地模板组成，可搜索、按类型筛选并带入工作台。使用模板后仍需选择参考视频。
- 场景库提供示例描述，也可保存自己的参考图。选择图片后下一单会使用原图作为模型参考。
- 左侧「参考图库」可浏览 RuiC-PoseAtlas 的完整在线姿势、衣装、人像图鉴，按分类、视角等筛选，预览原图并选入对应的复刻参考。索引与缩略图由浏览器按需从上游加载。
- 任务记录可按状态、名称或单号查找，支持预览、下载和异常恢复。

部署在服务器时加上 --production，使用 Waitress 处理 HTTP。服务监听回环地址，可通过 SSH 加密转发访问。/api/health 检查 Web，/api/ready 检查任务进程和数据库，并单独报告方舟和 TOS 配置状态。

## 方舟专用 Key

在 [火山方舟 API Key 管理](https://ark.volcengine.com/region:cn-beijing/apikey) 选择目标项目，创建普通模型调用 Key，并开通 Seedance 2.0 和 2.5。可将 Key 权限限制为这两个模型。移除启动命令中的 --prompt-key 后，也可在本机工作台的密码框输入密钥。后端先查询任务列表验证鉴权，成功后只保存在进程内存，重启需重新输入。已有密钥管理设施可以通过进程环境变量 JINYAN_ARK_API_KEY 提供密钥。

| 工作台选项 | 方舟模型 ID |
| --- | --- |
| Seedance 2.0 | doubao-seedance-2-0-260128 |
| Seedance 2.5 | doubao-seedance-2-5-260628 |

可用下列命令验证任务列表接口的鉴权。它只查询，不建生成单；模型可用性和出片质量以实际提交后的结果为准。

```powershell
python -m jinyan_backend --check-key --prompt-key
```

## 支持的参考素材

- 「爆款参考视频」支持粘贴抖音、小红书、快手的公开作品分享文案，也支持 HTTPS 视频直链、方舟视频素材 ID 和 MP4 / MOV 上传。分享链接依赖服务端配置 `JINYAN_TIKHUB_API_KEY`。解析失败可改用上传。上传单个视频的时长为 2–15 秒（2.0）或 2–30 秒（2.5），最大 200 MiB。只添加有权使用的参考视频。
- 穿搭、场景和静态姿势参考图支持 PNG、JPEG 或 WebP，单张最多 8 MiB。服务校验图片后将原图作为参考传给 Seedance。内置姿势、身材、场景描述、配饰与胶片颗粒通过文字指令传递。
- 展开「姿势参考」即可浏览和搜索 [RuiC-PoseAtlas](https://hruiccc.github.io/RuiC-PoseAtlas/?lang=zh)。在卡片上切换视角并点「设为起始」或「设为结束」，也可点缩略图应用到当前姿势位置。选择结束会切换到「动态动作」，提交时会读取所选原图，并随参考视频一起发送。 [原作者使用规则](https://ai-pose-gallery.pages.dev/)
- 「人像图鉴」可预览原图并带入可编辑的发型、风格描述。「指定同一人物」可填写方舟可信虚拟人像或已授权真人素材的主要视角，另选填同一人的侧面和斜侧素材 ID。提交时会分别引用各视角并说明它们属于同一人物。素材权限和最终人物一致性分别以方舟素材状态和成片验收为准。 [人像原站](https://ai-portrait-gallery.pages.dev/) · [方舟肖像指南](https://docs.volcengine.com/docs/ark/seedance-portrait-asset-guide?lang=zh)
- 在「爆款参考视频」选一段原视频后点「转白模」即可调用 Mira 使用的 RunningHub 视频转白模工作流。支持上传 MP4 或 MOV、已接入的分享链接及其视频文件直链。任务记录可预览、下载白模 MP4，也可主动将它设为复刻参考。白模结果供 Seedance 使用时仍由私有 TOS 暂存。
- 本地视频上传可复用华北 2（北京）或华东 2（上海）的私有 TOS 桶。在工作台「本地视频上传」填写地域、桶名、AK、SK 和可选 STS Token。表单凭据只存进程内存。服务进程也可读取 JINYAN_TOS_REGION、JINYAN_TOS_BUCKET、JINYAN_TOS_AK、JINYAN_TOS_SK 和 JINYAN_TOS_TOKEN。未指定地域时默认北京。
- 配置验证需要桶级 HeadBucket 权限，生成需要专用前缀 jinyan/references/ 的 PutObject 和 GetObject 权限。方舟通过有效期 24 小时的预签名链接读取视频。上海桶使用公网签名。使用北京桶且已验证方舟能访问内网端点时，可将 JINYAN_TOS_INTERNAL 设为 1。 [TOS 预签名说明](https://docs.volcengine.com/docs/torch-object-storage/generalpresigned-python-sdk?lang=zh)

## RunningHub 白模

给金颜进程设置 `JINYAN_RUNNINGHUB_API_KEY`。该 Key 需要有 Mira 白模 AI App 的使用权限。默认应用为 `2100619095136890881`，上传节点为 `85`，字段为 `file`，使用普通队列。管理员可以通过 `JINYAN_RUNNINGHUB_WHITE_APP_ID`、`JINYAN_RUNNINGHUB_WHITE_NODE_ID`、`JINYAN_RUNNINGHUB_WHITE_VIDEO_FIELD`、`JINYAN_RUNNINGHUB_WHITE_INSTANCE_TYPE` 和 `JINYAN_RUNNINGHUB_WHITE_PERSONAL_QUEUE` 对齐所用环境。RunningHub 使用自定义归档域名时可设置 `JINYAN_RUNNINGHUB_OUTPUT_HOSTS`，多个域名用逗号分隔。

上传、提交、查询和归档使用任务记录。RunningHub 的转换进程和方舟的生成进程分别处理任务。已拿到 RunningHub 单号时，重启可继续查询，归档失败可用原任务重试。提交响应不明确时可先到 RunningHub 控制台核对原请求。

## 素材图处理

用已有方舟 Key 开通图片生成模型，并设置 `JINYAN_SEEDREAM_MODEL` 为已开通的 Seedream 模型 ID。例如 `doubao-seedream-4-5-251128`。启用后可从工作台操作：

- 有穿搭参考图时可生成单张分件平铺图，或打开身材设置后生成试衣图。试衣使用所选体型的白模图及身高体重作为参考。
- 选中上传的场景图或场景库中的图片后可生成无人空镜。输出是生成式编辑的候选图，使用前请检查背景还原。
- 每次在弹窗中确认后调用一次 Seedream，结果可下载，或设为本次复刻的参考图。关闭弹窗前可先下载需要留存的结果。

## 任务和数据

工作台按真实建单、上游排队、生成、下载归档等阶段显示进度。浏览器刷新和后端重启后可以继续查看历史。SQLite 记录、本地上传和 MP4 成片位于指定数据目录。服务仅监听本机，同一数据目录只可运行一个工作进程。

提交响应不明确时，任务显示「提交结果待核对」并保留本地单号。如果方舟已有对应视频任务，在记录里填入方舟单号，金颜会核对模型、创建时间和单号归属，再继续查询原任务。未开始上传或提交的本地任务可以取消。

取得方舟单号后，状态查询和归档会自动重试。超过自动重试次数后，可手动恢复查询或重新归档，继续使用原单号。方舟成片下载链接有效期为 24 小时，建议及时归档。归档通过 MP4 校验后，工作台提供预览和下载。

```
python -m unittest discover -s tests -v
```
