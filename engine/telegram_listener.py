import html
import json
import logging
import os
import tempfile
import threading
import time
import requests

from engine.config_utils import redact_env_secrets

try:
    import yaml
except ImportError:
    yaml = None

CONFIG_FILE = "config.yaml"
logger = logging.getLogger("pveMonitor.telegram_bot")


def _num(raw: str):
    v = float(raw)
    return int(v) if v.is_integer() else v


class TelegramBotListener:
    """Minimal Telegram Bot long-polling listener for /status, /brief, /config, /set, /menu, and /help."""

    _BOT_COMMANDS = [
        {"command": "status", "description": "实时状态与存储池水位"},
        {"command": "brief", "description": "完整状态简报"},
        {"command": "config", "description": "查看与修改监控配置"},
        {"command": "menu", "description": "打开快捷按钮面板"},
        {"command": "help", "description": "查看指令帮助"},
    ]
    _MENU_MARKUP = {
        "inline_keyboard": [
            [{"text": "📊 实时状态与水位", "callback_data": "cmd:/status"}],
            [{"text": "📋 完整每日简报", "callback_data": "cmd:/brief"}],
            [{"text": "⚙️ 监控配置与阈值", "callback_data": "cmd:/config"}],
            [{"text": "❓ 帮助", "callback_data": "cmd:/help"}],
        ]
    }
    _NUM_RULES = {
        "cpu": (("thresholds", "temperature", "cpu_warning"), 30, 110, "CPU 温度阈值", "°C"),
        "nvme": (("thresholds", "temperature", "nvme_warning"), 30, 100, "NVMe 温度阈值", "°C"),
        "mem": (("thresholds", "memory", "usage_percent_warning"), 10, 99, "内存告警阈值", "%"),
        "swap": (("thresholds", "memory", "swap_percent_warning"), 5, 99, "Swap 告警阈值", "%"),
    }

    def __init__(self, config: dict, app_instance, config_file: str = CONFIG_FILE):
        self.config = config
        self.app = app_instance
        self.config_file = config_file
        tg_cfg = config.get("notifiers", {}).get("telegram", {})
        self.enabled = tg_cfg.get("enabled", False)
        self.bot_token = tg_cfg.get("bot_token", "")
        self.chat_id = str(tg_cfg.get("chat_id", ""))
        self.offset = 0
        self.running = False
        self.thread = None
        self.start_time = 0
        self.last_status_time = 0

    def start(self):
        if not self.enabled or not self.bot_token:
            logger.info("Telegram Bot 未启用或未配置 token，跳过监听。")
            return
        self.running = True
        self.start_time = time.time()
        self._flush_old_updates()
        self._register_commands()
        self.thread = threading.Thread(target=self._poll_updates, daemon=True)
        self.thread.start()
        logger.info("Telegram Bot 指令监听已启动...")

    def stop(self):
        self.running = False

    def _is_authorized(self, chat_id) -> bool:
        return bool(self.chat_id) and str(chat_id) == self.chat_id

    def _register_commands(self):
        try:
            requests.post(f"https://api.telegram.org/bot{self.bot_token}/setMyCommands", json={"commands": self._BOT_COMMANDS}, timeout=10)
        except requests.RequestException as e:
            logger.warning(f"Telegram Bot 注册快捷命令失败: {e}")

    def _flush_old_updates(self):
        try:
            resp = requests.get(f"https://api.telegram.org/bot{self.bot_token}/getUpdates", params={"offset": -1, "timeout": 5}, timeout=10)
            if resp.status_code == 200:
                updates = resp.json().get("result", [])
                if updates:
                    self.offset = updates[-1]["update_id"] + 1
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            logger.warning(f"Telegram Bot 清理历史消息队列失败: {e}")

    def _send_reply(self, chat_id: str, text: str, parse_mode: str = "HTML", reply_markup: dict = None):
        payload = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            requests.post(f"https://api.telegram.org/bot{self.bot_token}/sendMessage", json=payload, timeout=10)
        except requests.RequestException as e:
            logger.error(f"Telegram 回复消息失败: {e}")

    def _answer_callback(self, callback_query_id: str, text: str = ""):
        if not callback_query_id:
            return
        try:
            requests.post(f"https://api.telegram.org/bot{self.bot_token}/answerCallbackQuery", json={"callback_query_id": callback_query_id, "text": text}, timeout=10)
        except requests.RequestException as e:
            logger.error(f"Telegram 应答 callback query 失败: {e}")

    def _save_config(self):
        if not self.config_file:
            return
        dump_cfg = redact_env_secrets(self.config)
        parent = os.path.dirname(self.config_file)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=parent or ".",
                prefix=".config.",
                suffix=".tmp",
                delete=False,
            ) as f:
                tmp_path = f.name
                if yaml:
                    yaml.safe_dump(dump_cfg, f, allow_unicode=True, sort_keys=False)
                else:
                    json.dump(dump_cfg, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.config_file)
        except OSError:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    @staticmethod
    def format_status_text(brief_dict: dict) -> str:
        """Format compact /status snapshot including storage pool (local-lvm) usage."""
        lines = [
            f"🖥️ <b>PVE 实时状态 · {html.escape(str(brief_dict['node_name']))}</b>",
            f"⏱️ 在线: <code>{html.escape(str(brief_dict['uptime']))}</code> · 🟢 {brief_dict['running_count']} 运行 / 🔴 {brief_dict['stopped_count']} 停止",
            f"⚡ CPU: <code>{brief_dict['cpu_usage']}</code> · 🌡️ 温度: <code>{html.escape(str(brief_dict['cpu_temp']))}</code>",
            f"🧠 内存: <code>{brief_dict['mem_used_str']} / {brief_dict['mem_total_str']}</code> ({brief_dict['mem_percent']})",
            f"💾 Swap: <code>{brief_dict['swap_used_str']} / {brief_dict['swap_total_str']}</code> ({brief_dict['swap_percent']})",
        ]
        if brief_dict.get("storage_info"):
            lines.append("\n<b>存储池水位</b>")
            for s in brief_dict["storage_info"]:
                lines.append(f"• <b>{html.escape(str(s['name']))}</b>: <code>{s['pct']}</code> ({s['used_str']} / {s['total_str']}, 余 {s['avail_str']})")
        return "\n".join(lines)

    def format_config_text(self) -> str:
        th = self.config.get("thresholds", {})
        t_th, m_th, s_th, v_th = th.get("temperature", {}), th.get("memory", {}), th.get("storage", {}), th.get("vms", {})
        pools = s_th.get("pools", ["local-lvm"])
        vms = v_th.get("key_vm_ids", [])
        interval = self.config.get("schedule", {}).get("alert_interval_seconds", 120)
        cooldown = self.config.get("alert_cooldown_minutes", 60)
        notifiers = self.config.get("notifiers", {})

        def _ch(name: str) -> str:
            c = notifiers.get(name, {})
            en = "🟢" if c.get("enabled", False) else "🔴"
            br = "开" if c.get("briefing_enabled", True) else "关"
            return f"{en}(简报:{br})"

        return (
            "⚙️ <b>当前监控配置</b>\n\n"
            f"• 温度阈值: CPU <code>{t_th.get('cpu_warning', 75)}°C</code> | NVMe <code>{t_th.get('nvme_warning', 60)}°C</code>\n"
            f"• 内存阈值: RAM <code>{m_th.get('usage_percent_warning', 90)}%</code> | Swap <code>{m_th.get('swap_percent_warning', 50)}%</code>\n"
            f"• 存储水位: 池 <code>{', '.join(pools) if pools else '全部'}</code> | 提醒 <code>{s_th.get('warning_percent', 75)}%</code> / 紧急 <code>{s_th.get('critical_percent', 85)}%</code>\n"
            f"• 重点实例: <code>{', '.join(str(x) for x in vms) if vms else '全部'}</code>\n"
            f"• 轮询/冷却: 每 <code>{interval}s</code> 检测 | 冷却 <code>{cooldown}m</code>\n"
            f"• 通知开关: Email {_ch('email')} | TG {_ch('telegram')} | Webhook {_ch('webhook')}\n\n"
            "<b>常用热修改示例</b>:\n"
            "<code>/set cpu 80</code> · <code>/set lvm 75 85</code>\n"
            "<code>/set vms 101,104,105</code> · <code>/set pools local-lvm</code>\n"
            "<code>/set cooldown 30</code> · <code>/set interval 60</code>\n"
            "<code>/set notify email on</code> · <code>/set briefing telegram off</code>"
        )

    @staticmethod
    def get_help_text() -> str:
        return (
            "🤖 <b>pveMonitor 指令帮助</b>\n\n"
            "• <code>/status</code> — 查看宿主机实时状态与存储池（含 local-lvm）水位\n"
            "• <code>/brief</code> — 立即生成并发送完整 PVE 状态简报\n"
            "• <code>/config</code> — 查看当前生效配置与阈值\n"
            "• <code>/set &lt;项&gt; &lt;值...&gt;</code> — 热修改阈值/轮询/通知开关并持久化\n"
            "• <code>/menu</code> — 打开快捷按钮面板\n"
            "• <code>/help</code> — 查看本帮助说明"
        )

    def _apply_set_command(self, args: list) -> str:
        if len(args) < 2:
            return "⚠️ 用法: <code>/set &lt;项&gt; &lt;值...&gt;</code>，发送 <code>/config</code> 查看示例。"
        key = args[0].lower()
        try:
            if key in self._NUM_RULES:
                path, lo, hi, label, unit = self._NUM_RULES[key]
                val = _num(args[1])
                if not (lo <= val <= hi):
                    return f"⚠️ {label}需在 {lo}~{hi}{unit} 之间。"
                cur = self.config
                for p in path[:-1]:
                    cur = cur.setdefault(p, {})
                cur[path[-1]] = val
                msg = f"✅ {label}已更新为 <code>{val}{unit}</code>"
            elif key == "lvm":
                if len(args) < 3:
                    return "⚠️ 用法: <code>/set lvm &lt;warn%&gt; &lt;crit%&gt;</code>"
                w, c = _num(args[1]), _num(args[2])
                if not (1 <= w < c <= 99):
                    return "⚠️ 存储水位需满足 <code>1 &lt;= warn &lt; crit &lt;= 99</code>。"
                st = self.config.setdefault("thresholds", {}).setdefault("storage", {})
                st["warning_percent"], st["critical_percent"] = w, c
                msg = f"✅ 存储池水位已更新为提醒 <code>{w}%</code> / 紧急 <code>{c}%</code>"
            elif key == "pools":
                raw = args[1].strip()
                pools = [] if raw.lower() == "all" else [p.strip() for p in raw.split(",") if p.strip()]
                if raw.lower() != "all" and not pools:
                    return "⚠️ 请提供存储池名（逗号分隔）或 <code>all</code>。"
                self.config.setdefault("thresholds", {}).setdefault("storage", {})["pools"] = pools
                msg = f"✅ 监控存储池已更新为 <code>{', '.join(pools) if pools else '全部'}</code>"
            elif key == "vms":
                raw = args[1].strip()
                if raw.lower() == "all":
                    vm_ids = []
                else:
                    parts = [p.strip() for p in raw.split(",") if p.strip()]
                    if not parts or any(not p.isdigit() or int(p) <= 0 for p in parts):
                        return "⚠️ 实例 ID 需为正整数列表（逗号分隔）或 <code>all</code>。"
                    vm_ids = [int(p) for p in parts]
                self.config.setdefault("thresholds", {}).setdefault("vms", {})["key_vm_ids"] = vm_ids
                msg = f"✅ 重点监控实例已更新为 <code>{', '.join(str(x) for x in vm_ids) if vm_ids else '全部'}</code>"
            elif key == "cooldown":
                val = int(args[1])
                if not (1 <= val <= 1440):
                    return "⚠️ 冷却时间需在 1~1440 分钟之间。"
                self.config["alert_cooldown_minutes"] = val
                if getattr(self.app, "alert_engine", None):
                    self.app.alert_engine.cooldown_minutes = val
                msg = f"✅ 告警冷却时间已更新为 <code>{val} 分钟</code>"
            elif key == "interval":
                val = int(args[1])
                if not (30 <= val <= 86400):
                    return "⚠️ 轮询间隔需在 30~86400 秒之间。"
                self.config.setdefault("schedule", {})["alert_interval_seconds"] = val
                if hasattr(self.app, "update_alert_interval"):
                    self.app.update_alert_interval(val)
                msg = f"✅ 告警轮询间隔已更新为 <code>{val} 秒</code>"
            elif key in ("notify", "briefing"):
                if len(args) < 3 or args[1].lower() not in ("email", "telegram", "webhook") or args[2].lower() not in ("on", "off"):
                    return f"⚠️ 用法: <code>/set {key} &lt;email|telegram|webhook&gt; &lt;on|off&gt;</code>"
                ch, state = args[1].lower(), args[2].lower() == "on"
                field = "enabled" if key == "notify" else "briefing_enabled"
                self.config.setdefault("notifiers", {}).setdefault(ch, {})[field] = state
                if hasattr(self.app, "reload_notifiers"):
                    self.app.reload_notifiers()
                msg = f"✅ <code>{ch}</code> {'通知' if key == 'notify' else '简报'}已切换为 <code>{'开启' if state else '关闭'}</code>"
            else:
                return f"⚠️ 未知配置项 <code>{html.escape(key)}</code>，发送 <code>/config</code> 查看支持项。"
        except ValueError:
            return "⚠️ 参数格式无效，请检查数值后重试。"

        if getattr(self.app, "alert_engine", None):
            self.app.alert_engine.thresholds = self.config.setdefault("thresholds", {})
        self._save_config()
        return f"{msg}（已热生效并写入配置）"

    def _handle_command(self, chat_id: str, text: str):
        if not self._is_authorized(chat_id):
            logger.warning(f"拒绝未经授权的 Telegram 请求, Chat ID: {chat_id}")
            self._send_reply(chat_id, "⛔ 未授权的 Chat ID，拒绝操作。")
            return

        parts = text.strip().split()
        cmd = parts[0].lower().split("@")[0]
        if cmd in ("/menu", "/start"):
            self._send_reply(chat_id, "🎛️ <b>pveMonitor 快捷面板</b>\n请选择要执行的操作：", reply_markup=self._MENU_MARKUP)
        elif cmd == "/help":
            self._send_reply(chat_id, self.get_help_text())
        elif cmd == "/config":
            self._send_reply(chat_id, self.format_config_text())
        elif cmd == "/set":
            self._send_reply(chat_id, self._apply_set_command(parts[1:]))
        elif cmd in ("/status", "/pve"):
            now = time.time()
            if now - self.last_status_time < 15:
                self._send_reply(chat_id, "⚠️ 查询过于频繁，请稍后再试。")
                return
            self.last_status_time = now
            try:
                brief_data = self.app.generate_briefing()
                self._send_reply(chat_id, self.format_status_text(brief_data["brief_dict"]))
            except (requests.RequestException, OSError, KeyError, ValueError, TypeError, RuntimeError) as e:
                self._send_reply(chat_id, f"❌ 状态采集失败: {html.escape(str(e))}")
        elif cmd in ("/brief", "/briefing"):
            try:
                brief_data = self.app.generate_briefing()
                self._send_reply(chat_id, brief_data["tg_html"])
            except (requests.RequestException, OSError, KeyError, ValueError, TypeError, RuntimeError) as e:
                self._send_reply(chat_id, f"❌ 简报生成失败: {html.escape(str(e))}")

    def _handle_callback_query(self, cb: dict):
        cb_id = cb.get("id", "")
        chat_id = cb.get("message", {}).get("chat", {}).get("id")
        data = cb.get("data", "")
        if not self._is_authorized(chat_id):
            logger.warning(f"拒绝未经授权的 Telegram 按钮回调, Chat ID: {chat_id}")
            self._answer_callback(cb_id, "⛔ 未授权操作")
            return
        self._answer_callback(cb_id)
        if data.startswith("cmd:"):
            self._handle_command(chat_id, data[4:])

    def _poll_updates(self):
        url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
        while self.running:
            try:
                resp = requests.get(url, params={"offset": self.offset, "timeout": 10}, timeout=15)
                if resp.status_code == 200:
                    for update in resp.json().get("result", []):
                        self.offset = update["update_id"] + 1
                        if "callback_query" in update:
                            threading.Thread(target=self._handle_callback_query, args=(update["callback_query"],), daemon=True).start()
                            continue
                        msg = update.get("message", {})
                        msg_date = msg.get("date", 0)
                        if self.start_time and msg_date and msg_date < (self.start_time - 10):
                            continue
                        chat_id = msg.get("chat", {}).get("id")
                        text = msg.get("text", "")
                        if text and chat_id:
                            threading.Thread(target=self._handle_command, args=(chat_id, text), daemon=True).start()
            except (requests.RequestException, ValueError, KeyError, TypeError) as e:
                logger.warning(f"Telegram Bot 轮询异常: {e}")
                time.sleep(5)
            time.sleep(1)
