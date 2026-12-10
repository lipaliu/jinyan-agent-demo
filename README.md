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

- 参考视频使用公开可访问的 HTTPS 文件直链、方舟视频素材 ID，或上传 MP4 / MOV。分享页链接需要先取得有权使用的源文件。上传单个视频的时长为 2–15 秒（2.0）或 2–30 秒（2.5），最大 200 MiB。
- 穿搭、场景和静态姿势参考图支持 PNG、JPEG 或 WebP，单张最多 8 MiB。服务校验图片后将原图作为参考传给 Seedance。内置姿势、身材、场景描述、配饰与胶片颗粒通过文字指令传递。
- 在「姿势参考」选择「静态参考 / 起始姿」，可从 [RuiC-PoseAtlas](https://hruiccc.github.io/RuiC-PoseAtlas/?lang=zh) 选择姿势和视角。姿势图引导开场体态，参考视频提供后续动作节奏和运镜。 [原作者使用规则](https://ai-pose-gallery.pages.dev/)
- 图鉴虚构人像从原站按编号引用，提交后由方舟审核。真人素材使用现有的授权 ID 入口。 [人像原站](https://ai-portrait-gallery.pages.dev/) · [方舟肖像指南](https://docs.volcengine.com/docs/ark/seedance-portrait-asset-guide?lang=zh)
- 使用真人形象先在方舟完成授权，并填入相应的素材 ID。素材权限取决于方舟项目和授权配置。 [素材授权说明](https://docs.volcengine.com/docs/ark/seedance-portrait-asset-guide?lang=zh)
- 本地视频上传可复用华北 2（北京）或华东 2（上海）的私有 TOS 桶。在工作台「本地视频上传」填写地域、桶名、AK、SK 和可选 STS Token。表单凭据只存进程内存。服务进程也可读取 JINYAN_TOS_REGION、JINYAN_TOS_BUCKET、JINYAN_TOS_AK、JINYAN_TOS_SK 和 JINYAN_TOS_TOKEN。未指定地域时默认北京。
- 配置验证需要桶级 HeadBucket 权限，生成需要专用前缀 jinyan/references/ 的 PutObject 和 GetObject 权限。方舟通过有效期 24 小时的预签名链接读取视频。上海桶使用公网签名。使用北京桶且已验证方舟能访问内网端点时，可将 JINYAN_TOS_INTERNAL 设为 1。 [TOS 预签名说明](https://docs.volcengine.com/docs/torch-object-storage/generalpresigned-python-sdk?lang=zh)

## 任务和数据

工作台按真实建单、上游排队、生成、下载归档等阶段显示进度。浏览器刷新和后端重启后可以继续查看历史。SQLite 记录、本地上传和 MP4 成片位于指定数据目录。服务仅监听本机，同一数据目录只可运行一个工作进程。

提交响应不明确时，任务显示「提交结果待核对」并保留本地单号。如果方舟已有对应视频任务，在记录里填入方舟单号，金颜会核对模型、创建时间和单号归属，再继续查询原任务。未开始上传或提交的本地任务可以取消。

取得方舟单号后，状态查询和归档会自动重试。超过自动重试次数后，可手动恢复查询或重新归档，继续使用原单号。方舟成片下载链接有效期为 24 小时，建议及时归档。归档通过 MP4 校验后，工作台提供预览和下载。

```
python -m unittest discover -s tests -v
```
