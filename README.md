# MUNITY OS

模拟联合国会议管理系统 (Model United Nations Conference Management System)

## 功能特性

### 三级用户角色
- **管理员 (Admin)** - 管理学团账号、委员会配置
- **学团 (Staff)** - 会议控制、文件管理、投票表决、非对称消息管理
- **代表 (Delegate)** - 提交指令/文件、查看议程、接收更新、非对称消息收发

### 核心模块
- 📋 **议程管理** - 多层级议程设置与激活
- 📝 **点名系统** - 代表团出席记录
- 🎙️ **会议进行** - 动议管理、发言计时、发言名单
- 🗳️ **投票表决** - 绝对多数/简单多数/自定义规则
- 📄 **指令管理** - 代表提交指令，学团审核处理
- 📁 **文件管理** - 文件提交、发布、撤回、联署
- 📢 **局势更新** - 学团发布更新，支持文件附件
- 🕊️ **非对称消息** - 危机联动核心功能，支持公开/代表团/私密三级消息
- 🔔 **WebSocket 实时推送** - 新消息即时通知，无需手动刷新
- 📈 **服务器资源监控** - CPU/内存/磁盘历史曲线 + 每 2 秒实时推送
- ⏱️ **时间线** - 会议时间模拟
- 💾 **存档/恢复** - 点名存档恢复、全库自动快照和附件校验

### 技术栈
- **后端**: FastAPI + SQLAlchemy + SQLite
- **前端**: Vue 3 + Element Plus + Pinia
- **认证**: JWT + bcrypt
- **实时通信**: WebSocket

### 数据关系
删除委员会会级联清除其下全部关联数据：代表团、代表、议程、动议、发言名单、点名、
指令、文件、局势更新、发言记录、时间线、投票及投票记录、非对称消息、学团-委员会关联。
学团账号本身保留，仅解除与委员会的关联（学团可复用）。

## 快速开始

### 环境要求
- Python 3.11+（验证环境为 3.11）
- Node.js 20.19 至 20.x，或 22.12 及以上
- npm 10+

### 安装步骤

1. 克隆项目
```bash
git clone https://github.com/cyw0715/MUNITY.git
cd MUNITY
```

2. 安装后端依赖
```bash
python3 -m venv .venv
source .venv/bin/activate
cd backend
python -m pip install -r requirements.txt
```

3. 安装前端依赖
```bash
cd ../frontend
npm ci
```

4. 构建前端
```bash
npm run build
```

5. 启动服务
```bash
cd ../backend
python3 -m uvicorn main:app --host 127.0.0.1 --port 8000
```

6. 访问系统
打开浏览器访问 `http://localhost:8000`

### 默认账号
| 角色 | 用户名 | 密码 |
|------|--------|------|
| 管理员 | admin | 通过环境变量 DEFAULT_ADMIN_PASSWORD 设置（未设置时启动日志打印一次性随机密码） |
| 学团 | 由管理员创建 | 创建时设定 |

### 数据与会议规则

- 默认数据目录为 backend。服务启动时按 SQLite user_version 升级，旧库在 backups 下生成升级前副本。升级前仍须整体备份数据库、上传与配置。
- 自动快照每 30 秒运行，记录业务表与引用的附件，不含密码哈希。仅在所有业务表为空时尝试恢复。恢复前须设置 DEFAULT_ADMIN_PASSWORD。登录后由管理员重置学团密码，再由学团重置代表密码。普通重启保持已有密码。完整恢复及回滚见 [部署与恢复](deploy/README.md)。
- 手工存档的恢复按钮只覆盖点名。旧版仅记代表团、会场不符或名单发生变动的存档都会被拒绝。历史发言记录缺少唯一关联时标为待核对。删除动议会隐藏动议并保留发言历史。
- 公开消息默认只发当前会场。跨会场需明确选择，可按会场撤回或整批撤回。私密和代表团消息按接收者所在会场分发。
- 议程、时间线、指令和局势更新的独立功能入口受会场开关控制。关闭议程和指令时仍可主持、查看其他会议记录。
- 文件标题或正文修订会存下旧版本与联署记录，当前版本重新审批。变更文件类型或修改已发布稿件需重新提交。旧版纯文本发布记录无法可靠关联原文时，由学团在文件管理中按发布记录手动撤回。
- 简单多数按赞成票多于反对票判定。2/3 和自定义比例以有投票权的代表团总数为分母。保留提前结束和否决权规则，结束时提示尚未投票的团数。自定义比例范围为大于 0 至 100%。

### 环境变量（生产环境必读）

| 变量 | 说明 | 默认 |
|------|------|------|
| `MUNITY_DATA_DIR` | 数据库、上传、快照及监控数据的根目录 | backend 的绝对路径 |
| `SECRET_KEY` | JWT 签名密钥。**生产环境必须设置**，否则启动即退出 | 开发环境随机生成（重启后旧 token 失效） |
| `DEFAULT_ADMIN_PASSWORD` | 首次初始化及空库快照恢复使用，至少 8 位且不超过 72 个 UTF-8 字节 | 开发初始化可随机生成，空库恢复必须配置 |
| `ENV` | 设为 `production` 时启用生产校验（要求 SECRET_KEY、收紧 CORS） | 空 |
| `CORS_ORIGINS` | 允许的跨域来源，逗号分隔 | 开发环境放行 localhost |
| `LOGIN_RATE_LIMIT_PER_MINUTE` | 单 IP 每分钟登录尝试上限 | 5 |
| `LOGIN_LOCKOUT_SECONDS` | 超限后的锁定时长（秒） | 300 |
| `MAX_UPLOAD_BYTES` | 上传文件大小上限 | 20MB |

建议放在 `/etc/munity/munity.env`，由 systemd 的 `EnvironmentFile` 注入（见 `deploy/munity.service`）。

## 项目结构

```
mun-os/
├── backend/
│   ├── models/          # 数据模型（含非对称消息）
│   ├── routers/         # API 路由（含非对称消息 + WebSocket）
│   ├── services/        # 认证服务 + WebSocket 管理器
│   ├── utils/           # 工具函数（路径清洗、上传校验、登录限流）
│   ├── main.py          # 应用入口（含实时监控推送任务）
│   ├── monitor.py       # 服务器资源采集（历史归档 + 实时采样）
│   ├── database.py      # 数据库配置
│   ├── config.py        # 系统配置
│   └── auto_save.py     # 自动保存
├── frontend/
│   ├── src/
│   │   ├── views/       # 页面组件（含非对称消息页面）
│   │   ├── components/  # 公共组件
│   │   ├── stores/      # 状态管理
│   │   ├── router/      # 路由配置
│   │   ├── composables/ # 组合式函数（含 WebSocket 连接管理）
│   │   └── api/         # API 封装
│   └── dist/            # 构建输出
├── deploy/              # 部署配置
├── LICENSE              # PolyForm Shield License 1.0.0
└── README.md
```

## 非对称消息系统

非对称消息是危机联动模拟的核心功能，支持三种可见性级别：

| 可见性 | 说明 |
|--------|------|
| **公开 (public)** | 委员会内所有代表可见 |
| **代表团 (delegation)** | 仅指定代表团的成员可见 |
| **私密 (private)** | 仅指定代表可见 |

学团可发布、撤回非对称消息。代表收到消息后会通过 WebSocket 实时推送通知，无需手动刷新页面。

## API 文档

启动服务后访问:
- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
- WebSocket: `ws://localhost:8000/api/ws/{user_id}`

## 部署

参见 [部署与恢复说明](deploy/README.md)。后端、前端和迁移必须来自同一提交。计时同步请求须带有 timer-state 返回的 version。联署审批需提交当前 revision。升级后请刷新已打开的客户端。

## 回归测试

在仓库根目录执行，先激活项目虚拟环境。以下测试使用独立临时数据目录，不读取会议数据。迁移测试需要 Git 中存在被审计的 e348178 提交。

```bash
python -m pip install -r backend/requirements.txt httpx==0.28.1
npm ci --prefix frontend
python tests/check.py
python tests/lifespan.py
python tests/migration.py
node tests/ui-inventory.cjs
node tests/store-check.cjs
npm run build --prefix frontend
npm audit --prefix frontend
```

`tests/check.py` 输出 tests/checks.json 和 tests/routes.csv。前端测试使用实际 Vue、Pinia 与模拟时钟，结果在 tests/store-checks.json。Linux 下可安装 Nginx 并在构建完成后运行 `NGINX_BIN=/usr/sbin/nginx python tests/proxy.py`，通过本机临时端口测试真实 WebSocket 和上传链路。运行时 Python 版本锁来自 backend/requirements.in，可用 uv pip compile --universal --python-version 3.11 更新。

## 贡献指南

1. Fork 项目
2. 创建功能分支 (`git checkout -b feature/AmazingFeature`)
3. 提交更改 (`git commit -m 'Add some AmazingFeature'`)
4. 推送到分支 (`git push origin feature/AmazingFeature`)
5. 创建 Pull Request

## 许可证

PolyForm Shield License 1.0.0 — 详见 [LICENSE](./LICENSE)

本许可证允许个人、学习、研究等非竞争性使用。不得使用本软件提供与本项目竞争的产品或服务。具体条款见许可证全文。

## 联系方式

- 项目链接: https://github.com/cyw0715/MUNITY
