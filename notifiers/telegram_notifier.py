import logging
import requests
from .base import BaseNotifier

logger = logging.getLogger("pveMonitor.notifiers.telegram")


class TelegramNotifier(BaseNotifier):
    """Telegram Bot notification dispatcher."""

    def __init__(self, config: dict):
        self.config = config.get("notifiers", {}).get("telegram", {})
        self.enabled = self.config.get("enabled", False)
        self.briefing_enabled = self.config.get("briefing_enabled", True)
        self.alert_enabled = self.config.get("alert_enabled", True)
        self.bot_token = self.config.get("bot_token", "")
        self.chat_id = self.config.get("chat_id", "")

    def _send_msg(self, title: str, content: str) -> bool:
        if not self.enabled or not self.bot_token or not self.chat_id:
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        try:
            resp = requests.post(
                url,
                json={"chat_id": self.chat_id, "text": f"<b>{title}</b>\n\n{content}", "parse_mode": "HTML"},
                timeout=10,
            )
            resp.raise_for_status()
            return True
        except requests.RequestException as e:
            logger.warning(f"Telegram HTML 发送失败 ({e})，回退纯文本重试...")
            try:
                resp = requests.post(
                    url,
                    json={"chat_id": self.chat_id, "text": f"[{title}]\n\n{content}"},
                    timeout=10,
                )
                resp.raise_for_status()
                return True
            except requests.RequestException as fe:
                logger.error(f"Telegram 纯文本发送失败: {fe}")
                return False

    def send_briefing(self, title: str, markdown_content: str, html_content: str = None, tg_html: str = None) -> bool:
        if not self.briefing_enabled:
            return False
        return self._send_msg(f"📊 {title}", tg_html or markdown_content)

    def send_alert(self, title: str, markdown_content: str, html_content: str = None, tg_html: str = None) -> bool:
        if not self.alert_enabled:
            return False
        return self._send_msg(f"⚠️ {title}", tg_html or markdown_content)
