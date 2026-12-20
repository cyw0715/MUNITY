# MUNITY 单机部署与恢复

适用范围为使用 systemd、Nginx 和 SQLite 的专用 Linux 主机。应用只运行一个 Uvicorn worker，WebSocket 会场订阅和定时任务保存在进程内。发布前从可信提交构建，先在测试机演练。安装器管理 /etc/nginx/conf.d/munity.conf 和 /etc/systemd/system/munity.service。已有自定义站点须先核对端口、路径和配置差异。

## 首次部署

1. 预装 Python 3.11+（含 venv 和 pip）、Node 20.19 至 20.x 或 ≥22.12、npm、Nginx、curl、tar 和 util-linux。确认 sudo 环境也能找到 node 与 npm，端口 8000 与 8080 可用，Nginx 在 http 块内包含 conf.d/*.conf。
2. 先处理旧数据。全新部署运行 `sudo bash deploy/deploy.sh`。也可从任意目录通过绝对路径运行。兼容入口 deploy_server.py 调用同一个脚本。脚本向 /opt/munity/releases 下独立构建，完成后切换 current 链接。它不会在原源码上生成后端文件。
3. 首次运行创建仅 root 可读的 /etc/munity/munity.env，内含随机 SECRET_KEY 和 DEFAULT_ADMIN_PASSWORD。已有配置原样保留，应含 ENV=production、MUNITY_DATA_DIR=/var/lib/munity 和上述两个非空值。默认管理员名为 admin。首次登录后改密码，另行保管恢复凭据。部署脚本不支持自定义 DATABASE_URL。
4. 只有在 nginx -t、systemd 服务、反代健康检查及首页检查均通过后，安装脚本才报告成功。完成后再运行一次，核对账号和数据未重置。应用数据在 /var/lib/munity，属主 munity，权限 0700。安装单元和站点配置时使用 0644。
5. 默认仅监听回环地址。外层 HTTPS 入口转发到 127.0.0.1:8080，保留原始 Host、Upgrade 与 Connection，禁记带认证查询参数的日志。各层请求体上限至少为 21 MiB，应用对 DOCX 的实际限制为 20 MiB。自定义上限时同步调整外层。开发代理使用同源 Host 并支持 WS。

## 迁入旧库

先停掉旧服务，确认实际数据库位置。请勿将空目录覆盖到现有实例。将旧库和完整 uploads、archives、auto_saves 分别复制到受保护的独立备份目录，保留可能存在的 SQLite -wal 和 -shm。另存旧版本、配置和站点文件。

在空的 /var/lib/munity 下按原层级放置旧 mun_os.db 和以上目录，并将数据目录及文件属主设置为 munity。首次手工迁入可预先用 useradd --system --user-group --home-dir /var/lib/munity --no-create-home --shell /usr/sbin/nologin munity 创建服务用户。旧部署如已设置 DATABASE_URL，请先完成迁移并在环境文件中移除该覆盖。运行安装器。旧版仅有 JSON 而没有数据库时请保留旧环境进行人工导出，程序不会用信息不全的旧档初始化。

启动自动执行 backend/migrate.py。也可停服后以服务账户运行该脚本，显式设置 MUNITY_DATA_DIR=/var/lib/munity。仅支持 SQLite，升级前自动备份非空旧库，拒绝未知缺失字段或比程序新的 schema。执行后检查数据库的 PRAGMA integrity_check、PRAGMA foreign_key_check、账号数量、联署状态及附件下载。历史无附件发布无法唯一关联时请在文件管理里逐项核对。不要按同名标题自动关联。

## 备份与恢复

- 计划备份应在停服状态整体复制数据目录、配置和对应代码版本。备份包含口令哈希、密钥和会议文件，须限制访问并另存到独立介质。每次部署前脚本在 /var/backups/munity 下保留停服时的 state.tar、配置及上次版本指针。检查磁盘容量并按会务留存政策轮换。
- 自动快照用于空库应急。保留整个 auto_saves 目录，含当前与上一份清单及 objects 附件。仅在隔离的空数据目录恢复，配置 DEFAULT_ADMIN_USERNAME 与新的 DEFAULT_ADMIN_PASSWORD，启动同一版本。当前清单或附件校验失败会尝试上一份，若已有文件冲突则停止。核实恢复时间并登录管理员，重设其他账号口令，复核公告、投票、实时连接和附件。快照不包含手工存档、监控历史、临时上传或口令哈希。请勿通过删除现有数据库触发恢复。
- 学团的独立上传进入 staging，以会场隔离。删除会场时，已无引用的附件和该会场暂存文件转入 retired。手工存档、旧备份和快照对象保留。定期在停服备份后，按会务留存期核对再清理。不要清理快照或留存备份仍引用的对象。
- 管理员首页显示保存失败提醒。可通过登录后的 /api/system/status 查看最近成功时间及错误类型。服务日志用 journalctl -u munity 查看。

## 失败与回滚

构建失败不切换版本。启动或健康检查失败时，先停止 munity，保存失败版本的完整状态和日志。找到本次部署输出的备份目录，将当前数据目录改名留存，在新的空目录解包 state.tar 并检查属主权限。将 current 指向 release 文件记录的上一版目录，恢复备份的服务单元、站点配置和环境文件。首次迁移需按原机路径恢复旧部署。执行 systemctl daemon-reload、nginx -t，成功后启动服务并重载 Nginx。不要直接用旧程序连接升级后的库。

验收应包括服务重启、/api/health、首屏、登录、两端接收单次会场事件、WS 101 升级、2 MiB 有效 DOCX 和超限上传、代表端撤回、快照落盘及隔离恢复。通过后再切换外部流量。
