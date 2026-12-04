import logging
from typing import List
from .base import BaseNotifier
from .email_notifier import EmailNotifier
from .telegram_notifier import TelegramNotifier
from .webhook_notifier import WebhookNotifier

logger = logging.getLogger("pveMonitor.notifiers.manager")


class NotificationManager:
    """Notification orchestrator across configured channels."""

    def __init__(self, config: dict):
        self.config = config
        self.notifiers: List[BaseNotifier] = []
        self._init_notifiers()

    def _init_notifiers(self):
        self.notifiers.clear()
        for cls, label in ((EmailNotifier, "Email"), (TelegramNotifier, "Telegram"), (WebhookNotifier, "Webhook")):
            notifier = cls(self.config)
            if notifier.enabled:
                self.notifiers.append(notifier)
                logger.info(f"初始化 Notification: {label} 已激活")
        if not self.notifiers:
            logger.warning("未开启任何通知渠道，所有简报和告警将仅输出到控制台日志！")

    def _broadcast(self, method: str, title: str, markdown_content: str, html_content: str = None, tg_html: str = None, event_type: str = None):
        for n in self.notifiers:
            fn = getattr(n, method)
            if isinstance(n, TelegramNotifier):
                fn(title, markdown_content, html_content, tg_html=tg_html)
            elif isinstance(n, WebhookNotifier) and event_type:
                fn(title, markdown_content, html_content, event_type=event_type)
            else:
                fn(title, markdown_content, html_content)

    def broadcast_briefing(self, title: str, markdown_content: str, html_content: str = None, tg_html: str = None):
        logger.info(f"广播发送简报: {title}")
        self._broadcast("send_briefing", title, markdown_content, html_content, tg_html, event_type="pve.briefing")

    def broadcast_alert(self, title: str, markdown_content: str, html_content: str = None, tg_html: str = None, event_type: str = None):
        logger.info(f"广播发送告警: {title}")
        self._broadcast("send_alert", title, markdown_content, html_content, tg_html, event_type=event_type or "pve.alert")
