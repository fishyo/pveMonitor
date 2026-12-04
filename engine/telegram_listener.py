import html
import logging
import threading
import time
import requests

logger = logging.getLogger("pveMonitor.telegram_bot")


class TelegramBotListener:
    """Minimal Telegram Bot long-polling listener for /status, /brief, /menu, and /help."""

    _BOT_COMMANDS = [
        {"command": "status", "description": "实时状态与存储池水位"},
        {"command": "brief", "description": "完整状态简报"},
        {"command": "menu", "description": "打开快捷按钮面板"},
        {"command": "help", "description": "查看指令帮助"},
    ]
    _MENU_MARKUP = {
        "inline_keyboard": [
            [{"text": "📊 实时状态与水位", "callback_data": "cmd:/status"}],
            [{"text": "📋 完整每日简报", "callback_data": "cmd:/brief"}],
            [{"text": "❓ 帮助", "callback_data": "cmd:/help"}],
        ]
    }

    def __init__(self, config: dict, app_instance):
        self.config = config
        self.app = app_instance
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
        url = f"https://api.telegram.org/bot{self.bot_token}/setMyCommands"
        try:
            requests.post(url, json={"commands": self._BOT_COMMANDS}, timeout=10)
        except Exception as e:
            logger.warning(f"Telegram Bot 注册快捷命令失败: {e}")

    def _flush_old_updates(self):
        url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
        try:
            resp = requests.get(url, params={"offset": -1, "timeout": 5}, timeout=10)
            if resp.status_code == 200:
                updates = resp.json().get("result", [])
                if updates:
                    self.offset = updates[-1]["update_id"] + 1
        except Exception as e:
            logger.warning(f"Telegram Bot 清理历史消息队列失败: {e}")

    def _send_reply(self, chat_id: str, text: str, parse_mode: str = "HTML", reply_markup: dict = None):
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            requests.post(url, json=payload, timeout=10)
        except Exception as e:
            logger.error(f"Telegram 回复消息失败: {e}")

    def _answer_callback(self, callback_query_id: str, text: str = ""):
        if not callback_query_id:
            return
        url = f"https://api.telegram.org/bot{self.bot_token}/answerCallbackQuery"
        try:
            requests.post(url, json={"callback_query_id": callback_query_id, "text": text}, timeout=10)
        except Exception as e:
            logger.error(f"Telegram 应答 callback query 失败: {e}")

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
        storages = brief_dict.get("storage_info", [])
        if storages:
            lines.append("\n<b>存储池水位</b>")
            for s in storages:
                lines.append(
                    f"• <b>{html.escape(str(s['name']))}</b>: <code>{s['pct']}</code> "
                    f"({s['used_str']} / {s['total_str']}, 余 {s['avail_str']})"
                )
        return "\n".join(lines)

    @staticmethod
    def get_help_text() -> str:
        return (
            "🤖 <b>pveMonitor 指令帮助</b>\n\n"
            "• <code>/status</code> — 查看宿主机实时状态与存储池（含 local-lvm）水位\n"
            "• <code>/brief</code> — 立即生成并发送完整 PVE 状态简报\n"
            "• <code>/menu</code> — 打开快捷按钮面板\n"
            "• <code>/help</code> — 查看本帮助说明"
        )

    def _handle_command(self, chat_id: str, text: str):
        if not self._is_authorized(chat_id):
            logger.warning(f"拒绝未经授权的 Telegram 请求, Chat ID: {chat_id}")
            self._send_reply(chat_id, "⛔ 未授权的 Chat ID，拒绝操作。")
            return

        cmd = text.strip().split()[0].lower().split("@")[0]
        if cmd in ("/menu", "/start"):
            self._send_reply(chat_id, "🎛️ <b>pveMonitor 快捷面板</b>\n请选择要执行的操作：", reply_markup=self._MENU_MARKUP)
        elif cmd == "/help":
            self._send_reply(chat_id, self.get_help_text())
        elif cmd in ("/status", "/pve"):
            now = time.time()
            if now - self.last_status_time < 15:
                self._send_reply(chat_id, "⚠️ 查询过于频繁，请稍后再试。")
                return
            self.last_status_time = now
            try:
                brief_data = self.app.generate_briefing()
                self._send_reply(chat_id, self.format_status_text(brief_data["brief_dict"]))
            except Exception as e:
                self._send_reply(chat_id, f"❌ 状态采集失败: {html.escape(str(e))}")
        elif cmd in ("/brief", "/briefing"):
            try:
                brief_data = self.app.generate_briefing()
                self._send_reply(chat_id, brief_data["tg_html"])
            except Exception as e:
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
            except Exception:
                time.sleep(5)
            time.sleep(1)
