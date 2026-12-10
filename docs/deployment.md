# 金颜 Agent 部署与恢复

## 上线前

1. 记录服务器身份、当前发布提交、Web/Worker 和 Nginx 配置。核对本次候选包含当前线上渠道版本。确认磁盘可以容纳新代码、临时文件和完整快照，另外留出至少 5 GiB 或总量的 10%（取较大值）。
2. 验证供应商和凭据来源。使用 ToAPIs 时保留 `JINYAN_VIDEO_PROVIDER=toapis` 和服务的 `LoadCredential=toapis.key:…`；仍有方舟或 RunningHub 在途任务时，保留各自原凭据。迁移应用数据库期间可用 `--check-key` 检查当前视频渠道的鉴权。本地托管的凭据文件单独备份和恢复，数据库快照包含通过后台保存的加密凭据及配套密钥。
3. 记录旧版在途任务和已登记素材。先停止新单入口并让已有任务跑完。暂停期间，仍可查询和归档已提交任务。提交结果不明的任务保留原业务单号，核实后恢复查询或由超级管理员登记依据、终止并释放预留积分。确认回滚窗口内先保留上一份可用代码和旧入口配置。
4. 停止旧 Worker 后建立最终快照，核验后恢复到独立目录做迁移。除节点中断外，停机期间产生的写入也应停止。示例中的路径须根据主机实际目录确认。

```bash
python -m jinyan_backend --data-dir /var/lib/jinyan-agent --backup-workspace /var/backups/jinyan/pre-upgrade
python -m jinyan_backend --verify-workspace /var/backups/jinyan/pre-upgrade
python -m jinyan_backend --data-dir /var/lib/jinyan-agent-next --restore-workspace /var/backups/jinyan/pre-upgrade
python -m jinyan_backend --data-dir /var/lib/jinyan-agent-next --migrate-db
python -m jinyan_backend --data-dir /var/lib/jinyan-agent-next --init-admin administrator
```

首个应用超级管理员接管旧版未分配所有者的资料。已有托管账号的数据库只需升级。通过终端为首个管理员设置独立密码，逐个核对内部和外部账号及授权素材。验证新版本时，用独立数据目录和端口，避免两套服务同时处理同一商用队列。

## 公网入口

应用启动参数包含 `--production --secure-session`，通过 HTTPS 登录。Web 和 Worker 运行在同一个应用进程，监听 `127.0.0.1:18800`，同一数据目录仅能运行一个调度进程。生产服务保留现有供应商环境变量、凭据文件、独立系统账号和数据目录访问权限。

在 Nginx 的现有 HTTPS 虚拟主机里将页面、登录和 API 统一转发给应用。删除旧网关重写 `/login`、覆盖应用 Cookie 和再次套用统一账号验证的配置。以下是需要按实际域名和证书接入的模板。先通过 `nginx -t`，再验证经公网登录收到 Secure 和 HttpOnly 会话 Cookie。

```nginx
# http context
limit_req_zone $binary_remote_addr zone=jinyan_login:10m rate=6r/m;
map $http_origin $jinyan_origin {
    default $http_origin;
    "https://jinyan.example.com" "http://127.0.0.1:18800";
}

# HTTPS server context
server_name jinyan.example.com;
client_max_body_size 202m;
proxy_set_header Host 127.0.0.1:18800;
proxy_set_header Origin $jinyan_origin;
proxy_set_header Cookie $http_cookie;

location = /api/account/login {
    limit_req zone=jinyan_login burst=6 nodelay;
    limit_req_status 429;
    proxy_pass http://127.0.0.1:18800;
}

location / {
    proxy_pass http://127.0.0.1:18800;
}
```

## 验收、备份和回退

- 切换后验证公网首页和登录页、管理权限、应用会话、旧资料归属和原渠道历史。使用隔离测试账号验证上传、生成归档和下载，重发同一请求核对单号和积分。核对当前提交、Web、Worker、磁盘和日志。
- `/api/health` 用于判断 Web 是否可达，`/api/ready` 检查数据库、磁盘和 Worker，JSON 同时分别报告当前生成渠道、上传和转换配置。管理员从运行总览查看排队时间、待核对、重试和归档积压；有变化时服务日志也会记录告警。用 systemd journald 或已使用的日志收集服务配置轮转和容量上限，外部告警由部署方接入已授权的通知渠道。
- 每日将 `--backup-workspace` 输出到独立受限目录，再执行 `--verify-workspace`。保留最近 7 天的已验证备份和最近一个升级前恢复点，定期恢复到新目录并检查素材播放。除了主机本地副本，应保留单独故障域的备份。核对日期、哈希和恢复点可读性后才轮换旧备份。
- 回滚时先暂停接单并停止新进程，保留新版数据和日志。若升级后尚无有效新业务写入，切回旧代码、旧入口和升级前数据。已经接单或发生积分变动时，先核对和导出这些增量，由负责人决定如何恢复后再切换。独立核对外部供应商已经受理的任务，避免重复提交。

### 使用发布包验收

本地和 CI 都用固定 Git 提交生成 ZIP。服务器安装到独立目录后，先核验文件哈希，再演练数据库升级。正式服务启动可加 `--require-current-db`，把迁移和接流量分开。

```bash
python -m pip install -r requirements.txt -c requirements-lock.txt
python tools/release.py build /tmp/jinyan-candidate.zip --revision HEAD
python tools/release.py verify-bundle /tmp/jinyan-candidate.zip
python tools/release.py check-host /srv/jinyan/current /var/lib/jinyan-agent --backup /var/backups/jinyan/pre-upgrade
python tools/release.py smoke https://jinyan.example.com --revision "$RELEASE_SHA"
python tools/release.py rollback-check /var/lib/jinyan-agent /var/backups/jinyan/pre-upgrade
```

- 需要白模时，为 `smoke` 加 `--white-model`。它检查业务能力、Worker 和指定版本。供应商账号鉴权及成片质量仍通过对应的实单验收。
- `rollback-check` 校验恢复点和已登记素材，并比较两个数据库共同字段中的业务行。出现差异时保存新版数据库，与原供应商回执、用户积分和素材一起核对。不同版本新增字段的变更需要另行核对。
- 同一供应商账号定期换 Key 时，可在受控配置中预先设置稳定的 `JINYAN_ARK_ACCOUNT_ID`、`JINYAN_TOAPIS_ACCOUNT_ID` 或 `JINYAN_RUNNINGHUB_ACCOUNT_ID`。切换供应商账号时同步更新账号标识，并先核对原账号的在途任务。首次设置账号标识前先处理已按原 Key 绑定的任务。
- TOS 桶如启用对象生命周期，规则仅限金颜的专用前缀，并覆盖任务队列、签名和恢复时限。启用前核对仍在使用的引用与现有桶规则。

### 离线浏览器与并发验收

```bash
python -m unittest discover -s tests -v
python tools/smoke_server.py --port 18857 --data-dir /tmp/jinyan-browser-fixture
playwright-cli -s=jinyan-test open http://127.0.0.1:18857/login --browser=chromium
playwright-cli -s=jinyan-test run-code --filename tools/browser-smoke.js
python tools/load_check.py /tmp/jinyan-load-fixture
```

模拟环境使用独立数据目录和合成输入。需要更接近生产的负载数据时，另测供应商限流、归档带宽和高分辨率完整解码。
