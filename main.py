import argparse
import logging
import os
import sys
import time
import yaml
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from collectors.hardware import HardwareCollector
from collectors.pve_api import PVECollector
from collectors.system_health import SystemHealthCollector
from engine.alerter import AlertEngine
from engine.briefing import BriefingGenerator
from engine.telegram_listener import TelegramBotListener
from notifiers.manager import NotificationManager

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", handlers=[logging.StreamHandler(sys.stdout)])
logger = logging.getLogger("pveMonitor")
CONFIG_FILE, EXAMPLE_CONFIG_FILE = "config.yaml", "config.example.yaml"


def load_config() -> dict:
    if not os.path.exists(CONFIG_FILE):
        if not os.path.exists(EXAMPLE_CONFIG_FILE):
            logger.error("配置文件不存在且未找到模板 config.example.yaml！")
            sys.exit(1)
        with open(EXAMPLE_CONFIG_FILE, "r", encoding="utf-8") as src, open(CONFIG_FILE, "w", encoding="utf-8") as dst:
            dst.write(src.read())

    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}

    for env_key, path in (("PVE_HOST", ("pve", "host")), ("PVE_PASSWORD", ("pve", "password")),
                          ("TG_BOT_TOKEN", ("notifiers", "telegram", "bot_token")), ("TG_CHAT_ID", ("notifiers", "telegram", "chat_id"))):
        if os.getenv(env_key):
            target = cfg
            for part in path[:-1]:
                target = target.setdefault(part, {})
            target[path[-1]] = os.getenv(env_key)
    smtp_pw = os.getenv("SMTP_PASSWORD") or os.getenv("GMAIL_PASSWORD")
    if smtp_pw:
        cfg.setdefault("notifiers", {}).setdefault("email", {})["password"] = smtp_pw
    return cfg


class PVEMonitorApp:
    """Main application orchestrator for PVE monitoring service."""

    def __init__(self, config: dict):
        self.config = config
        self.pve_collector = PVECollector(config)
        self.hw_collector = HardwareCollector(config)
        self.health_collector = SystemHealthCollector(config)
        self.briefing_gen = BriefingGenerator(node_name=config.get("pve", {}).get("node_name", "pve"))
        self.alert_engine = AlertEngine(config)
        self.notifier_mgr = NotificationManager(config)
        self.scheduler = None
        self.tg_listener = TelegramBotListener(config, self)
        self.tg_listener.start()

    def update_alert_interval(self, seconds: int):
        if not self.scheduler:
            return
        if self.scheduler.get_job("alert_check"):
            self.scheduler.reschedule_job("alert_check", trigger="interval", seconds=seconds)
        else:
            self.scheduler.add_job(self.run_alert_check_job, trigger="interval", seconds=seconds, id="alert_check")
        logger.info(f"告警轮询间隔已热更新为 {seconds} 秒")

    def reload_notifiers(self):
        self.notifier_mgr._init_notifiers()

    def _collect_snapshot(self) -> tuple:
        return self.pve_collector.collect_all(), self.hw_collector.collect_all(pve_collector=self.pve_collector), self.health_collector.collect_all()

    def generate_briefing(self) -> dict:
        api_data, hw_data, health_data = self._collect_snapshot()
        b = self.briefing_gen.build_briefing_data(api_data, hw_data, health_data, self.config)
        theme = self.config.get("notifiers", {}).get("email", {}).get("theme", "nordic")
        return {
            "title": f"[{b['node_name']}] 运行 {b['running_count']}/{b['total_guests']} · CPU {b['cpu_usage']} · 内存 {b['mem_percent']}",
            "brief_dict": b,
            "markdown": self.briefing_gen.generate_markdown(b),
            "html": self.briefing_gen.generate_html(b, theme=theme),
            "tg_html": self.briefing_gen.generate_telegram_html(b),
        }

    def run_briefing_job(self):
        try:
            b = self.generate_briefing()
            self.notifier_mgr.broadcast_briefing(b["title"], b["markdown"], b["html"], tg_html=b["tg_html"])
        except Exception as e:
            logger.error(f"生成状态简报过程出错: {e}", exc_info=True)

    def run_alert_check_job(self):
        try:
            api_data, hw_data, health_data = self._collect_snapshot()
            node_name = self.config.get("pve", {}).get("node_name", "pve")
            for alert in self.alert_engine.check_alerts(api_data, hw_data, health_data):
                logger.warning(f"触发警报通知: {alert['title']}")
                self.notifier_mgr.broadcast_alert(alert["title"], alert["content"], self.briefing_gen.generate_alert_html(alert, node_name=node_name), event_type=alert.get("key"))
        except Exception as e:
            logger.error(f"预警检测过程出错: {e}")


def main():
    parser = argparse.ArgumentParser(description="Proxmox VE 状态简报与告警服务")
    parser.add_argument("--test-briefing", action="store_true", help="立即运行一次简报发送测试")
    parser.add_argument("--test-alert", action="store_true", help="发送一次测试异常告警")
    args = parser.parse_args()

    config = load_config()
    app = PVEMonitorApp(config)
    if args.test_briefing:
        return app.run_briefing_job()
    if args.test_alert:
        alert = {"key": "test_alert", "title": "PVE 监控服务测试告警", "content": "测试告警消息，通知渠道配置正常！"}
        return app.notifier_mgr.broadcast_alert(alert["title"], alert["content"], app.briefing_gen.generate_alert_html(alert, node_name=app.briefing_gen.node_name), event_type=alert["key"])

    scheduler = BackgroundScheduler()
    app.scheduler = scheduler
    sched_cfg = config.get("schedule", {})
    cron = sched_cfg.get("briefing_cron", "0 8 * * *")
    try:
        scheduler.add_job(app.run_briefing_job, trigger=CronTrigger.from_crontab(cron), id="daily_briefing")
    except Exception as e:
        logger.error(f"解析 briefing_cron [{cron}] 失败: {e}")

    interval = sched_cfg.get("alert_interval_seconds", 120)
    if interval > 0:
        scheduler.add_job(app.run_alert_check_job, trigger="interval", seconds=interval, id="alert_check")

    os.makedirs("logs", exist_ok=True)
    if sched_cfg.get("briefing_on_start", False):
        app.run_briefing_job()

    scheduler.start()
    logger.info("pveMonitor 监控服务已启动...")
    try:
        while True:
            with open("logs/heartbeat", "w", encoding="utf-8") as f:
                f.write(str(time.time()))
            time.sleep(5)
    except (KeyboardInterrupt, SystemExit):
        scheduler.shutdown()


if __name__ == "__main__":
    main()
