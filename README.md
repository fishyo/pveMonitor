# pveMonitor

Proxmox VE 状态监控、每日简报与异常预警服务。通过 PVE REST API 采集节点、虚拟机、容器、磁盘 SMART 及外接硬件状态，支持邮件、Telegram 与 Webhook 多渠道推送。

## 特性

- **免特权采集**：基于 PVE REST API，无需宿主机特权模式或挂载系统目录。
- **定时简报**：支持 Cron 定时生成节点与虚拟机状态简报（HTML 邮件、Markdown、Telegram 消息）。
- **实时告警**：支持 CPU/NVMe 温度、内存、Swap、存储池（含 `local-lvm`）双级水位及关键实例停机告警，内置冷却防刷屏机制。
- **Telegram 交互**：支持通过 Telegram Bot 实时查询状态与存储池水位、发送完整简报、查看与热修改配置阈值及快捷按钮面板。
- **多渠道分发**：支持 SMTP 邮件（`nordic` 主题）、Telegram Bot 及主流 Webhook（OpenBot、通用 JSON、飞书、钉钉、企业微信、Server酱、Bark、PushDeer 等）。

## 快速部署

### 1. 准备配置

下载配置模板并保存为 `config.yaml`：

```bash
curl -fsSL https://raw.githubusercontent.com/fishyo/pveMonitor/master/config.example.yaml -o config.yaml
```

根据实际环境修改 `config.yaml` 中的 PVE 连接信息及通知渠道。

### 2. 使用 Docker Compose 运行

创建 `docker-compose.yml`：

```yaml
version: '3.8'

services:
  pve-monitor:
    image: ghcr.io/fishyo/pvemonitor:latest
    container_name: pve-monitor
    restart: unless-stopped
    volumes:
      - ./config.yaml:/app/config.yaml
    environment:
      - TZ=Asia/Shanghai
    healthcheck:
      test: ["CMD", "python", "healthcheck.py"]
      interval: 30s
      timeout: 5s
      retries: 3
```

启动服务：

```bash
docker compose up -d
```

## 配置参考

`config.yaml` 核心配置结构如下：

```yaml
pve:
  host: "192.168.1.100"
  port: 8006
  node_name: "pve"
  verify_ssl: false
  auth_type: "token"          # 可选: token 或 password
  user: "root@pam"
  token_id: "pvemonitor"
  token_secret: "YOUR_TOKEN_SECRET"

schedule:
  briefing_cron: "0 8 * * *"   # 每天 08:00 发送简报
  briefing_on_start: false     # 启动时是否立即发送一次简报
  alert_interval_seconds: 120  # 告警轮询间隔（秒），设为 0 暂停

thresholds:
  temperature:
    cpu_warning: 75
    nvme_warning: 60
  memory:
    usage_percent_warning: 90
    swap_percent_warning: 50
  storage:
    pools: ["local-lvm"]       # 重点监控存储池列表；留空表示监控全部活跃存储池
    warning_percent: 75        # 水位提醒阈值 (%)
    critical_percent: 85       # 水位紧急阈值 (%)，独立冷却立即告警
  vms:
    alert_on_stopped: true
    key_vm_ids: [101, 104, 105] # 重点监控实例 ID；留空则监控全部非模板实例

traffic:
  show_daily: true             # 24h 日流量
  show_weekly: true            # 7天 周流量
  show_monthly: true           # 30天 月流量
  show_total: true             # 开机至今累计总流量

alert_cooldown_minutes: 60     # 同一告警冷却时间（分钟）

notifiers:
  email:
    enabled: false
    briefing_enabled: true
    alert_enabled: true
    theme: "nordic"            # 简报邮件主题风格: nordic (北欧暖纸)
    smtp_host: "smtp.example.com"
    smtp_port: 465
    use_ssl: true
    username: "user@example.com"
    password: "YOUR_PASSWORD"
    sender: "pveMonitor <user@example.com>"
    receivers:
      - "user@example.com"

  telegram:
    enabled: true
    briefing_enabled: true
    alert_enabled: true
    bot_token: "YOUR_TELEGRAM_BOT_TOKEN"
    chat_id: "YOUR_TELEGRAM_CHAT_ID"

  webhook:
    enabled: false
    briefing_enabled: false    # 仅告警触发 Webhook，简报默认不推送
    alert_enabled: true
    type: "openbot"            # 支持: openbot, generic, feishu, dingtalk, wechat, serverchan, bark, pushdeer
    url: ""
    secret: ""                 # type 为 openbot 时的 HMAC-SHA256 签名密钥
    headers: {}                # 可选自定义请求头（如 Authorization / X-Webhook-Secret）
```

支持通过环境变量覆盖敏感凭据：`PVE_HOST`、`PVE_PASSWORD`、`TG_BOT_TOKEN`、`TG_CHAT_ID`、`SMTP_PASSWORD`（兼容 `GMAIL_PASSWORD`）。

## Telegram Bot 指令

| 指令 | 说明 |
| :--- | :--- |
| `/status`（别名 `/pve`） | 实时拉取并回复节点状态与存储池（含 `local-lvm`）水位 |
| `/brief`（别名 `/briefing`） | 立即生成并发送完整 PVE 状态简报 |
| `/config` | 查看当前生效的监控阈值、轮询间隔、冷却时间与通知开关 |
| `/set <项> <值...>` | 热修改阈值/轮询/冷却/通知开关并持久化写入 `config.yaml`（支持 `cpu`/`nvme`/`mem`/`swap`/`lvm`/`pools`/`vms`/`cooldown`/`interval`/`notify`/`briefing`） |
| `/menu`（别名 `/start`） | 打开快捷按钮面板（一键触发状态、简报、配置与帮助） |
| `/help` | 查看指令帮助说明 |

## 常用测试命令

```bash
# 触发一次测试简报发送
docker compose exec pve-monitor python main.py --test-briefing

# 触发一次测试告警发送
docker compose exec pve-monitor python main.py --test-alert

# 执行容器健康检查
docker compose exec pve-monitor python healthcheck.py

# 执行单元测试套件
python -m unittest discover -s tests -p "test_*.py"
```

## 许可证

[MIT License](LICENSE)
