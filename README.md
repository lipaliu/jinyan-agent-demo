# 金颜 Agent · 视频复刻工作台

金颜通过参考视频和人物、穿搭、场景等素材调用 Seedance，生成 MP4 短片。创作端可调时长、清晰度和画幅。Seedance 2.0 支持 4–15 秒，2.5 支持 4–30 秒。后端用 SQLite 保存任务、原供应商单号、积分和归档状态。

## 启动

安装 Python 3.12 和 FFmpeg，并确保终端可以执行 ffmpeg 和 ffprobe。在项目目录中运行：

```powershell
python -m pip install -r requirements.txt -c requirements-lock.txt
python -m jinyan_backend --data-dir D:/Mira/local-data/jinyan-agent/workbench --init-admin administrator
python -m jinyan_backend --data-dir D:/Mira/local-data/jinyan-agent/workbench --port 18800
```

然后访问 [本地工作台](http://127.0.0.1:18800/) 并登录。首个超级管理员接管旧版工作台里尚未分配所有者的任务和素材。管理员可以在「用户管理」新增普通账号。用户的历史、成片、参考素材和反馈按账号隔离。

仅本机单人演示可加 --local-demo，继续使用原来的工作台表单。正式服务默认启用账号。管理员遗忘密码时，可在主机终端用 --reset-admin-password 指定账号重设。

- 爆款复刻可设置参考视频、穿搭、人物、场景、姿势、任务名称和复刻要求。
- 爆款库由本地模板组成，可搜索、按类型筛选并带入工作台。使用模板后仍需选择参考视频。
- 场景库提供示例描述，也可保存自己的参考图。选择图片后下一单会使用原图作为模型参考。
- 左侧「参考图库」可浏览 RuiC-PoseAtlas 的完整在线姿势、衣装、人像图鉴，按分类、视角等筛选，预览原图并选入对应的复刻参考。索引与缩略图由浏览器按需从上游加载。
- 任务记录可按状态、名称或单号查找，支持预览、下载和异常恢复。
- 复刻草稿按账号保存在当前浏览器，包含填写内容和已选的本地素材。清除浏览器数据会清除草稿。任务提交后可直达详情，从详情进入反馈时会自动带入任务号。
- 工作台模板可以配置已授权的 HTTPS MP4 或 WebM 视频直链，用户可在爆款库观看示例并查看模板会带入哪些设置。

部署在服务器时加上 `--production`。公网 HTTPS、旧数据迁移、升级回退和日常运维见[部署与恢复](docs/deployment.md)。

## 管理后台

管理员从工作台左下角进入后台配置、积分与计费、日志管理、用户管理、公告管理和反馈处理。所有账号都可以从同一位置打开自己的账户与安全。

- 「用户管理」支持按账号名、角色、计费类型和启用状态筛选。账号详情显示最近登录、有效会话及任务数量，并连接相应的任务、积分或审计记录。停用账号和重置密码会撤销旧会话。普通管理员只能编辑普通用户，角色提升、计费类型调整及供应商素材授权由超级管理员处理。

- 「运行总览」检查 Worker、数据库、磁盘和连接状态。方舟验证仅查询任务列表，TOS 验证仅检查 Bucket。验证和保存分开，已有待恢复任务时应处理完再更换方舟账号凭据。
- 「生成配置」管理开放模型、默认模型与时长、音频默认值、工作台提示词、排队与并发、查询和重试参数、参考签名时效。提示词预览使用模拟素材，直接运行同一套提示词拼装。已有任务保留提交时的创作配置和重试规则。视频生成共享全站在途额度（默认 4），单账号竞争时优先额度默认 2，空闲时可借余量。RunningHub 白模有独立额度（默认 1）。同渠道默认至少间隔 1 秒提交一次，明确限流时按供应商给出的等待时间和退避策略重试原请求。暂停接单后继续查询和归档已受理的任务。
- 「复刻模板」发布金颜自己的模型、时长、音频与复刻要求，发布后从创作端爆款库带入表单。「素材管理」管理共享场景和已保存的方舟授权人物引用。
- 「全部任务」按状态、账号、任务名称和单号查找。管理员可以核对结果不明的原方舟单号，任务所有者可恢复已有单号的查询和归档。用量只展示方舟实际返回的字段，无凭证时标记为暂无用量。
- 「积分与计费」分别核对用户积分和供应商成本。超级管理员可以设置各模型每秒积分、查看或调整账号积分、登记供应商费用及凭证。账单明细或零费用依据经核实后登记，修改记录保留凭证版本。缺少凭证的供应商记录保持待核账，可按账号、任务号、凭证和核账状态查询。
- 积分规则按模型启用。内部账号可先运行并保留用量记录，外部账号须有启用的模型价格和足额余额。提交时按当时报价预留积分，成片归档后扣除一次。明确失败、取消或过期会释放预留。查询或归档暂时失败时可用原单号恢复。超级管理员核实无法交付并填写依据后可终止任务，供应商账单继续独立核查。历史任务保留原记录。
- 超级管理员可以发布积分套餐。用户从「账户与安全」申请订单并与管理员线下核对付款，超级管理员按实收金额和独立收款流水号核款后发放积分。订单保留创建时的金额和积分，重复确认同一流水不会重复发放。
- 「公告与反馈」负责发布消息及跟进用户反馈。「日志管理」可按分类、操作、账号或请求编号查找记录。超级管理员可更改服务凭据、计费规则和权限，普通管理员可处理公告、反馈、模板和普通账号。
- 如需解析抖音、小红书、快手公开单条视频，在总览保存专用 TikHub 凭据，并在生成配置开启。解析仅从提供方取视频地址，使用普通直链或上传文件仍沿用原流程。解析凭据验证需要实际调用提供方，测试环境可以用模拟响应验证。

## ToAPIs 中转

新任务使用 ToAPIs 时，服务端设置 `JINYAN_VIDEO_PROVIDER=toapis`，通过 systemd
`LoadCredential` 提供 `toapis.key`，或在本地通过 `JINYAN_TOAPIS_API_KEY` 提供密钥。
`python -m jinyan_backend --check-key` 验证同一把 Key 可访问 `seedance-2` 和 `seedance-2-5`。
每条任务保存原生成渠道，切换新任务的渠道后仍用原渠道查询和归档。中转建单响应不明确时，可以按原请求核对。

ToAPIs 接受视频文件和公网 HTTPS 直链。上传视频限 2–15 秒、50 MB，上传的图片和视频使用
ToAPIs 素材接口。经 ToAPIs 认证的人物图片可填写 HTTPS 直链和真人认证组 ID。
方舟素材 ID 对应方舟渠道。托管账号使用供应商素材前，由超级管理员通过 `PUT /api/admin/users/<账号ID>/provider-assets` 设置 `provider`、`reference` 和 `enabled`。方舟授权填写素材 ID，ToAPIs 授权填写真人认证组 ID。

## 方舟专用 Key

在 [火山方舟 API Key 管理](https://ark.volcengine.com/region:cn-beijing/apikey) 选择目标项目，创建普通模型调用 Key，并开通 Seedance 2.0 和 2.5。可将 Key 权限限制为这两个模型。正式启用账号后，到「管理后台 → 运行总览」验证并保存密钥。已有密钥管理设施可以通过 JINYAN_ARK_API_KEY 提供初始值，后台保存后优先使用已保存的配置。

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
- 管理员可保存上海或北京的私有 TOS 配置。
- 展开「姿势参考」即可浏览和搜索 [RuiC-PoseAtlas](https://hruiccc.github.io/RuiC-PoseAtlas/?lang=zh)。在卡片上切换视角并点「设为起始」或「设为结束」，也可点缩略图应用到当前姿势位置。选择结束会切换到「动态动作」，提交时会读取所选原图，并随参考视频一起发送。 [原作者使用规则](https://ai-pose-gallery.pages.dev/)
- 「人像图鉴」可预览原图并带入可编辑的发型、风格描述。「指定同一人物」可填写方舟可信虚拟人像或已授权真人素材的主要视角，另选填同一人的侧面和斜侧素材 ID。提交时会分别引用各视角并说明它们属于同一人物。素材权限和最终人物一致性分别以方舟素材状态和成片验收为准。 [人像原站](https://ai-portrait-gallery.pages.dev/) · [方舟肖像指南](https://docs.volcengine.com/docs/ark/seedance-portrait-asset-guide?lang=zh)
- 在「爆款参考视频」选一段原视频后点「转白模」即可调用 Mira 使用的 RunningHub 视频转白模工作流。支持上传 MP4 或 MOV、已接入的分享链接及其视频文件直链。任务记录可预览、下载白模 MP4，也可主动将它设为复刻参考。白模结果供 Seedance 使用时仍由私有 TOS 暂存。
- 方舟渠道的本地视频可复用北京或上海的私有 TOS 桶。由超级管理员在「运行总览」保存 TOS 配置，或通过 `JINYAN_TOS_REGION`、`JINYAN_TOS_BUCKET`、`JINYAN_TOS_AK`、`JINYAN_TOS_SK` 和 `JINYAN_TOS_TOKEN` 提供。未指定地域时默认北京。ToAPIs 渠道使用自身的素材上传接口。
- 配置验证需要桶级 HeadBucket 权限，生成需要专用前缀 jinyan/references/ 的 PutObject 和 GetObject 权限。方舟通过有效期 24 小时的预签名链接读取视频。上海桶使用公网签名。使用北京桶且已验证方舟能访问内网端点时，可将 JINYAN_TOS_INTERNAL 设为 1。 [TOS 预签名说明](https://docs.volcengine.com/docs/torch-object-storage/generalpresigned-python-sdk?lang=zh)

## RunningHub 白模

给金颜进程设置 `JINYAN_RUNNINGHUB_API_KEY`。该 Key 需要有 Mira 白模 AI App 的使用权限。默认应用为 `2100619095136890881`，上传节点为 `85`，字段为 `file`，使用普通队列。管理员可以通过 `JINYAN_RUNNINGHUB_WHITE_APP_ID`、`JINYAN_RUNNINGHUB_WHITE_NODE_ID`、`JINYAN_RUNNINGHUB_WHITE_VIDEO_FIELD`、`JINYAN_RUNNINGHUB_WHITE_INSTANCE_TYPE` 和 `JINYAN_RUNNINGHUB_WHITE_PERSONAL_QUEUE` 对齐所用环境。RunningHub 使用自定义归档域名时可设置 `JINYAN_RUNNINGHUB_OUTPUT_HOSTS`，多个域名用逗号分隔。

上传、提交、查询和归档使用任务记录。Seedance 与 RunningHub 各自分开处理提交、查询和归档。已拿到 RunningHub 单号时，重启可继续查询，归档失败可用原任务重试。提交响应不明确时可先到 RunningHub 控制台核对原请求。

## 素材图处理

用已有方舟 Key 开通图片生成模型，并设置 `JINYAN_SEEDREAM_MODEL` 为已开通的 Seedream 模型 ID。例如 `doubao-seedream-4-5-251128`。启用后可从工作台操作：

- 「身材设置」的身高、体重、肩宽、胸部、腰部和臀部会写入试衣和视频生成提示词。肩、胸、腰、臀显示的是 0–100 的相对轮廓，选定预设后可继续微调。
- 有穿搭参考图时可生成分件平铺图或按体型试衣。试衣同时读取当前体型图。把试衣图带回视频生成时，匹配当前体型的试衣图还提供轮廓和服装贴合参考。调整体型后，原试衣图继续提供穿搭参考。
- 选中上传的场景图或场景库中的图片后可生成无人空镜。输出是生成式编辑的候选图，使用前请检查背景还原。
- 内部账号每次确认后调用一次 Seedream，结果可下载，或设为本次复刻的参考图。白模和图片编辑目前仅向内部账号开放。

## 任务和数据

工作台按真实建单、上游排队、生成、下载归档等阶段显示进度。浏览器刷新和后端重启后可以继续查看历史。SQLite 记录、本地上传和 MP4 成片位于指定数据目录。服务仅监听本机，同一数据目录只可运行一个工作进程。后台保存的凭据在 SQLite 中加密，备份和恢复时需同时保留数据目录下的 configuration.key，禁止把密钥文件加入 Git。

SQLite 首次启动时按数据库版本升级。已有账号默认保留为内部账号，最早启用的管理员继承超级管理员权限。可以在启动前单独检查、备份、升级，也可以恢复到一个新目录验证：

```powershell
python -m jinyan_backend --data-dir D:/Mira/local-data/jinyan-agent/workbench --check-db
python -m jinyan_backend --data-dir D:/Mira/local-data/jinyan-agent/workbench --backup-workspace D:/Mira/local-data/jinyan-agent/backup-before-upgrade
python -m jinyan_backend --verify-workspace D:/Mira/local-data/jinyan-agent/backup-before-upgrade
python -m jinyan_backend --data-dir D:/Mira/local-data/jinyan-agent/workbench --migrate-db
python -m jinyan_backend --data-dir D:/Mira/local-data/jinyan-agent/restore-check --restore-workspace D:/Mira/local-data/jinyan-agent/backup-before-upgrade
```

在线备份保存 SQLite 一致性快照、已登记的素材和成功归档的成片。含加密配置时一并保存配置密钥。恢复先校验哈希、数据库外键和密钥，目标须为全新目录。

Web 与 Worker 可以分别运行。两者使用同一发布目录、数据目录和供应商配置。先完成备份和数据库迁移，再分别启动以下命令。Web 重启期间 Worker 可以继续归档。就绪接口要求 Worker 心跳与 Web 发布版本一致。默认的 `--role all` 保留合并运行方式。

```powershell
python -m jinyan_backend --role worker --production --require-current-db
python -m jinyan_backend --role web --production --require-current-db
```

费率可分别配置清晰度、音频与参考视频时长。管理端留空清晰度专项时沿用默认每秒积分。启用参考时长费率时，提交前需使用已上传视频或已经服务端核验的来源，用核验时长计算精确报价。兼容预览按需生成 H.264 副本，原片可独立下载，图片处理结果可在任务记录内筛选和下载。

后台配置可查看并调整兼容预览配额，默认全站 1024 MiB、每账号软配额 256 MiB。空间充足时账号可借用空闲容量。Worker 在转码前预留空间，缓存吃紧时优先按最近播放时间回收超额账号的旧预览。清理后重新打开预览可以生成，下载原片使用单独的归档目录。

支持来源的直链预检返回任务回执，由独立 Worker 读取并核验。重复提交同一检查时返回正在处理的回执或最近 5 分钟的有效结果。等待期间可修改其它创作参数。待处理的直链使用数据目录的配置密钥加密，完成或过期后清除链接内容。运行总览与指标接口显示预检和转码队列的积压量、最长等待和执行时间。两组告警阈值可在生成配置中调整。

供应商实测与调度页面显示故障采集启用后近 7 天的完整任务、阶段 P95、在途峰值、失败与超时。重试后交付的任务仍计入受影响任务，失败与超时各自显示，合计受影响数按任务去重。至少有 10 条处于完整采集期的成功时序才生成建议。最近 15 分钟出现限流、超时或两单受影响，或者窗口内受影响率达到 10% 时暂停应用实测建议。超级管理员可确认建议或手动配置，仍受工作台共用容量限制。升级后从新的故障采集窗口开始累积建议样本。

`tools/release.py acceptance` 依次核验候选包、安装文件、数据库、恢复点、剩余空间以及内外部 Web 就绪状态。`maintenance-plan` 生成预览清理和备份保留清单。`quarantine-previews` 在 Worker 停止且获得独占锁时执行预览隔离。

提交响应不明确时，任务显示「提交结果待核对」并保留本地单号。如果方舟已有对应视频任务，在记录里填入方舟单号，金颜会核对模型、创建时间和单号归属，再继续查询原任务。未开始上传或提交的本地任务可以取消。

取得方舟单号后，状态查询和归档会自动重试。超过自动重试次数后，可手动恢复查询或重新归档，继续使用原单号。方舟成片下载链接有效期为 24 小时，建议及时归档。任务记录展示素材准备、提交、上游受理和归档时点。上游明确返回生成进度时才展示生成百分比。归档核对 MP4、成片时长和画面比例并完整解码。主地址失败且供应商提供备用地址时，继续下载并校验同一单的备用成片。已结束的视频任务可按原参数确认报价后再生成一条。

```
python -m unittest discover -s tests -v
```
