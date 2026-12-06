import datetime
import hashlib
import hmac
import json
import logging
import time
import uuid
import requests
from .base import BaseNotifier

logger = logging.getLogger("pveMonitor.notifiers.webhook")

_PAYLOAD_BUILDERS = {
    "feishu": lambda t, c: {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": t}},
            "elements": [{"tag": "markdown", "content": c}],
        },
    },
    "dingtalk": lambda t, c: {"msgtype": "markdown", "markdown": {"title": t, "text": f"### {t}\n{c}"}},
    "wechat": lambda t, c: {"msgtype": "markdown", "markdown": {"content": f"### {t}\n{c}"}},
    "wechat_work": lambda t, c: {"msgtype": "markdown", "markdown": {"content": f"### {t}\n{c}"}},
    "serverchan": lambda t, c: {"title": t, "desp": c},
    "bark": lambda t, c: {"title": t, "body": c},
    "pushdeer": lambda t, c: {"text": t, "desp": c},
    "generic": lambda t, c: {"title": t, "content": c},
}


class WebhookNotifier(BaseNotifier):
    """Multi-platform webhook dispatcher with native OpenBot HMAC signing and custom headers."""

    def __init__(self, config: dict):
        self.config = config.get("notifiers", {}).get("webhook", {})
        self.enabled = self.config.get("enabled", False)
        self.briefing_enabled = self.config.get("briefing_enabled", True)
        self.alert_enabled = self.config.get("alert_enabled", True)
        self.webhook_type = self.config.get("type", "generic").lower()
        self.url = self.config.get("url", "")
        self.secret = str(self.config.get("secret", "") or "")
        raw_headers = self.config.get("headers") or {}
        self.custom_headers = {str(k): str(v) for k, v in raw_headers.items()} if isinstance(raw_headers, dict) else {}

    def _build_openbot_request(self, title: str, markdown_content: str, event_type: str) -> tuple:
        ts = str(int(time.time()))
        delivery_id = uuid.uuid4().hex
        payload = {
            "type": event_type,
            "occurredAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "data": {"title": title, "content": markdown_content},
        }
        body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sig_msg = f"{ts}.{delivery_id}.".encode("utf-8") + body_bytes
        sig = "sha256=" + hmac.new(self.secret.encode("utf-8"), sig_msg, hashlib.sha256).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "x-openbot-timestamp": ts,
            "x-openbot-delivery-id": delivery_id,
            "x-openbot-signature": sig,
            **self.custom_headers,
        }
        return body_bytes, headers

    def _send(self, title: str, markdown_content: str, event_type: str = "pve.event") -> bool:
        if not self.enabled or not self.url:
            return False

        try:
            if self.webhook_type == "openbot":
                body_bytes, headers = self._build_openbot_request(title, markdown_content, event_type)
                resp = requests.post(self.url, data=body_bytes, headers=headers, timeout=10)
            else:
                headers = {"Content-Type": "application/json", **self.custom_headers}
                builder = _PAYLOAD_BUILDERS.get(self.webhook_type, _PAYLOAD_BUILDERS["generic"])
                resp = requests.post(self.url, json=builder(title, markdown_content), headers=headers, timeout=10)
            resp.raise_for_status()
            logger.info(f"Webhook [{self.webhook_type}] 发送成功")
            return True
        except (requests.RequestException, ValueError, TypeError) as e:
            logger.error(f"Webhook [{self.webhook_type}] 发送失败: {e}")
            return False

    def send_briefing(self, title: str, markdown_content: str, html_content: str = None, event_type: str = "pve.briefing") -> bool:
        if not self.briefing_enabled:
            logger.info(f"Webhook [{self.webhook_type}] 简报推送已被设置禁用，跳过发送")
            return False
        return self._send(f"📊 {title}", markdown_content, event_type=event_type)

    def send_alert(self, title: str, markdown_content: str, html_content: str = None, event_type: str = "pve.alert") -> bool:
        if not self.alert_enabled:
            logger.info(f"Webhook [{self.webhook_type}] 告警推送已被设置禁用，跳过发送")
            return False
        return self._send(f"⚠️ {title}", markdown_content, event_type=event_type)
