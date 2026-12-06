import ast
import hashlib
import hmac
import inspect
import json
import os
import re
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import MagicMock, patch

try:
    import yaml
except ImportError:
    yaml = None

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from engine.alerter import AlertEngine
from engine.briefing import BriefingGenerator
from engine.config_utils import ENV_SECRET_SPECS, apply_env_overrides
from engine.telegram_listener import TelegramBotListener
from notifiers.manager import NotificationManager
from notifiers.webhook_notifier import WebhookNotifier

GB = 1024 ** 3


def make_mock_api_data(lvm_used_pct: float = 50.0, mem_used_pct: float = 40.0, stopped_ids=None) -> dict:
    stopped_ids = set(stopped_ids or [])
    lvm_total = 200 * GB
    lvm_used = int(lvm_total * lvm_used_pct / 100.0)
    mem_total = 32 * GB
    mem_used = int(mem_total * mem_used_pct / 100.0)
    storages = [
        {"storage": "local", "type": "dir", "active": 1, "total": 100 * GB, "used": 20 * GB, "avail": 80 * GB},
        {"storage": "local-lvm", "type": "lvmthin", "active": 1, "total": lvm_total, "used": lvm_used, "avail": lvm_total - lvm_used},
    ]
    return {
        "node_status": {
            "cpu": 0.18,
            "uptime": 90061,
            "memory": {"total": mem_total, "used": mem_used},
            "swap": {"total": 8 * GB, "used": 1 * GB},
            "cpuinfo": {"model": "Intel N100", "cores": 4, "cpus": 4},
            "pveversion": "pve-manager/8.2.2",
        },
        "latest_rrd": {"netin": 2 * 1024**2, "netout": 1 * 1024**2, "diskread": 5 * 1024**2, "diskwrite": 3 * 1024**2},
        "rrd_history": [
            {"time": 1700000000, "cpu": 0.12, "memused": 10 * GB, "loadavg": 0.5, "netin": 1024**2, "netout": 512 * 1024},
            {"time": 1700003600, "cpu": 0.35, "memused": 14 * GB, "loadavg": 1.2, "netin": 4 * 1024**2, "netout": 2 * 1024**2},
        ],
        "vms": [
            {"vmid": 101, "name": "router", "status": "stopped" if 101 in stopped_ids else "running", "mem": 2 * GB, "maxmem": 4 * GB, "netin": 10 * GB, "netout": 5 * GB},
            {"vmid": 104, "name": "nas", "status": "stopped" if 104 in stopped_ids else "running", "mem": 4 * GB, "maxmem": 8 * GB, "netin": 20 * GB, "netout": 12 * GB},
            {"vmid": 199, "name": "lab-vm", "status": "stopped", "mem": 0, "maxmem": 2 * GB},
            {"vmid": 900, "name": "ubuntu-tpl", "status": "stopped", "template": 1},
        ],
        "lxcs": [
            {"vmid": 105, "name": "docker-ct", "type": "lxc", "status": "stopped" if 105 in stopped_ids else "running", "mem": 1 * GB, "maxmem": 4 * GB, "netin": 3 * GB, "netout": 2 * GB},
        ],
        "storages": storages,
        "storage": storages,
        "vm_rrds": {
            101: {
                "day": [{"time": 1700000000, "cpu": 0.1, "mem": 2 * GB, "netin": 1024**2, "netout": 512 * 1024},
                        {"time": 1700003600, "cpu": 0.25, "mem": 2.5 * GB, "netin": 2 * 1024**2, "netout": 1024**2}],
                "week": [{"netin": 1024**2, "netout": 512 * 1024}, {"netin": 1024**2, "netout": 512 * 1024}],
                "month": [{"netin": 1024**2, "netout": 512 * 1024}, {"netin": 1024**2, "netout": 512 * 1024}],
            }
        },
        "usb_devices": [{"name": "SanDisk SSD", "id": "0781:5591", "speed": "USB 3.0", "passthrough": "[104] nas"}],
    }


class TestCoreBehavior(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.history_file = os.path.join(self.tmpdir.name, "alert_history.json")
        self.base_cfg = {
            "pve": {"node_name": "pve-home"},
            "alert_cooldown_minutes": 60,
            "thresholds": {
                "temperature": {"cpu_warning": 75, "nvme_warning": 60},
                "memory": {"usage_percent_warning": 90, "swap_percent_warning": 50},
                "storage": {"pools": ["local-lvm"], "warning_percent": 75, "critical_percent": 85},
                "vms": {"alert_on_stopped": True, "key_vm_ids": [101, 104, 105]},
            },
            "traffic": {"show_daily": True, "show_weekly": True, "show_monthly": True, "show_total": True},
        }

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_storage_two_level_thresholds_and_independent_cooldown(self):
        engine = AlertEngine(self.base_cfg, history_file=self.history_file)
        hw = {"temperatures": {"cpu_temp": 45.0, "nvme_temps": {"nvme0": 40.0}}}
        health = {"recent_oom_events": []}

        # 74%: below warning threshold -> no alert
        alerts_74 = engine.check_alerts(make_mock_api_data(lvm_used_pct=74.0), hw, health)
        self.assertEqual(alerts_74, [])

        # 76%: triggers warning alert
        alerts_76 = engine.check_alerts(make_mock_api_data(lvm_used_pct=76.0), hw, health)
        self.assertEqual([a["key"] for a in alerts_76], ["storage_warn_local-lvm"])

        # 76% again inside cooldown -> suppressed
        self.assertEqual(engine.check_alerts(make_mock_api_data(lvm_used_pct=76.5), hw, health), [])

        # 86%: bypasses 75% warning cooldown via independent critical key
        alerts_86 = engine.check_alerts(make_mock_api_data(lvm_used_pct=86.0), hw, health)
        self.assertEqual([a["key"] for a in alerts_86], ["storage_crit_local-lvm"])

        # 86% again inside critical cooldown -> suppressed
        self.assertEqual(engine.check_alerts(make_mock_api_data(lvm_used_pct=88.0), hw, health), [])

    def test_key_vms_temp_and_memory_alerts(self):
        engine = AlertEngine(self.base_cfg, history_file=self.history_file)
        api_data = make_mock_api_data(lvm_used_pct=50.0, mem_used_pct=92.5, stopped_ids=[101, 104, 105])
        hw = {"temperatures": {"cpu_temp": 78.5, "nvme_temps": {"nvme0": 63.0}}}
        health = {"recent_oom_events": []}

        keys = [a["key"] for a in engine.check_alerts(api_data, hw, health)]
        self.assertIn("cpu_temp_high", keys)
        self.assertIn("nvme_temp_high_nvme0", keys)
        self.assertIn("memory_high", keys)
        self.assertIn("vm_stopped_101", keys)
        self.assertIn("vm_stopped_104", keys)
        self.assertIn("vm_stopped_105", keys)
        self.assertNotIn("vm_stopped_199", keys)
        self.assertNotIn("vm_stopped_900", keys)

    def test_nordic_html_and_telegram_status_generation(self):
        gen = BriefingGenerator(node_name="pve-home")
        api_data = make_mock_api_data(lvm_used_pct=76.0)
        hw = {"temperatures": {"cpu_temp": 46.5, "nvme_temps": {"nvme0": 41.0}}, "disks_smart": [], "ups": {}}
        health = {"recent_oom_events": []}

        brief_dict = gen.build_briefing_data(api_data, hw, health, self.base_cfg)
        html_out = gen.generate_html(brief_dict, theme="nordic")
        md_out = gen.generate_markdown(brief_dict)
        tg_out = gen.generate_telegram_html(brief_dict)

        self.assertIn("NORDIC EDITORIAL", html_out)
        self.assertIn("local-lvm", html_out)
        self.assertIn("76.0%", html_out)
        self.assertIn("今日24h", md_out)
        self.assertIn("本周7d", md_out)
        self.assertIn("本月30d", md_out)
        self.assertIn("开机累计", md_out)
        self.assertIn("local-lvm", tg_out)

        status_text = TelegramBotListener.format_status_text(brief_dict)
        self.assertIn("PVE 实时状态", status_text)
        self.assertIn("local-lvm", status_text)
        self.assertIn("76.0%", status_text)

        # Verify TG /status command auth & dispatch
        mock_app = MagicMock()
        mock_app.generate_briefing.return_value = {"brief_dict": brief_dict, "tg_html": tg_out}
        tg_cfg = {"notifiers": {"telegram": {"enabled": True, "bot_token": "tok", "chat_id": "12345"}}}
        listener = TelegramBotListener(tg_cfg, mock_app)
        with patch.object(listener, "_send_reply") as mock_reply:
            listener._handle_command("99999", "/status")
            self.assertIn("未授权", mock_reply.call_args[0][1])
            listener._handle_command("12345", "/status")
            self.assertIn("local-lvm", mock_reply.call_args[0][1])

    def test_webhook_alert_only_and_custom_headers(self):
        cfg = {
            "notifiers": {
                "webhook": {
                    "enabled": True,
                    "briefing_enabled": False,
                    "alert_enabled": True,
                    "type": "generic",
                    "url": "https://example.invalid/webhook",
                    "headers": {"Authorization": "Bearer secret-tok", "X-Webhook-Secret": "s3cr3t"},
                }
            }
        }
        mgr = NotificationManager(cfg)
        self.assertEqual(len(mgr.notifiers), 1)
        self.assertIsInstance(mgr.notifiers[0], WebhookNotifier)

        with patch("notifiers.webhook_notifier.requests.post") as mock_post:
            mock_post.return_value = MagicMock(raise_for_status=MagicMock())

            # Briefing must NOT trigger webhook
            mgr.broadcast_briefing("daily title", "daily body", "<html></html>")
            mock_post.assert_not_called()

            # Alert MUST trigger webhook with custom headers
            mgr.broadcast_alert("storage crit", "local-lvm >= 85%", "<html></html>")
            mock_post.assert_called_once()
            _, kwargs = mock_post.call_args
            self.assertEqual(kwargs["headers"]["Authorization"], "Bearer secret-tok")
            self.assertEqual(kwargs["headers"]["X-Webhook-Secret"], "s3cr3t")
            self.assertIn("storage crit", kwargs["json"]["title"])
            self.assertEqual(kwargs["json"]["content"], "local-lvm >= 85%")

    def test_openbot_webhook_signature_and_payload(self):
        secret = "openbot-signing-secret"
        cfg = {
            "notifiers": {
                "webhook": {
                    "enabled": True,
                    "briefing_enabled": False,
                    "alert_enabled": True,
                    "type": "openbot",
                    "url": "https://example.invalid/openbot/hook",
                    "secret": secret,
                }
            }
        }
        mgr = NotificationManager(cfg)
        with patch("notifiers.webhook_notifier.requests.post") as mock_post:
            mock_post.return_value = MagicMock(raise_for_status=MagicMock())
            mgr.broadcast_briefing("daily", "body", "<html></html>")
            mock_post.assert_not_called()

            mgr.broadcast_alert("存储池 [local-lvm] 水位紧急告警", "local-lvm 86%", "<html></html>", event_type="storage_crit_local-lvm")
            mock_post.assert_called_once()
            _, kwargs = mock_post.call_args
            body_bytes = kwargs["data"]
            headers = kwargs["headers"]

            self.assertIsInstance(body_bytes, bytes)
            parsed = json.loads(body_bytes.decode("utf-8"))
            self.assertEqual(parsed["type"], "storage_crit_local-lvm")
            self.assertTrue(parsed["occurredAt"].endswith("Z"))
            self.assertIn("local-lvm", parsed["data"]["title"])
            self.assertEqual(parsed["data"]["content"], "local-lvm 86%")

            ts = headers["x-openbot-timestamp"]
            delivery_id = headers["x-openbot-delivery-id"]
            self.assertTrue(ts.isdigit())
            self.assertEqual(len(delivery_id), 32)
            expected_sig = "sha256=" + hmac.new(
                secret.encode("utf-8"),
                f"{ts}.{delivery_id}.".encode("utf-8") + body_bytes,
                hashlib.sha256,
            ).hexdigest()
            self.assertEqual(headers["x-openbot-signature"], expected_sig)

    def test_telegram_menu_commands_and_callback_dispatch(self):
        gen = BriefingGenerator(node_name="pve-home")
        brief_dict = gen.build_briefing_data(
            make_mock_api_data(lvm_used_pct=76.0),
            {"temperatures": {"cpu_temp": 46.5, "nvme_temps": {}}, "disks_smart": [], "ups": {}},
            {"recent_oom_events": []},
            self.base_cfg,
        )
        mock_app = MagicMock()
        mock_app.generate_briefing.return_value = {"brief_dict": brief_dict, "tg_html": gen.generate_telegram_html(brief_dict)}
        tg_cfg = {"notifiers": {"telegram": {"enabled": True, "bot_token": "tok123", "chat_id": "12345"}}}
        listener = TelegramBotListener(tg_cfg, mock_app)

        # 1. setMyCommands registers the 4 shortcut commands on start
        with patch("engine.telegram_listener.requests.post") as mock_post, \
             patch.object(listener, "_flush_old_updates"), \
             patch("engine.telegram_listener.threading.Thread"):
            listener.start()
            mock_post.assert_called_once()
            url, kwargs = mock_post.call_args[0][0], mock_post.call_args[1]
            self.assertTrue(url.endswith("/setMyCommands"))
            cmds = [c["command"] for c in kwargs["json"]["commands"]]
            self.assertEqual(cmds, ["status", "brief", "config", "menu", "help"])

        # 2. /menu & /start reply with 4-button inline_keyboard; /help mentions /menu and /config
        with patch("engine.telegram_listener.requests.post") as mock_post:
            listener._handle_command("12345", "/menu")
            payload = mock_post.call_args[1]["json"]
            buttons = [row[0] for row in payload["reply_markup"]["inline_keyboard"]]
            self.assertEqual([b["callback_data"] for b in buttons], ["cmd:/status", "cmd:/brief", "cmd:/config", "cmd:/help"])
            self.assertIn("/menu", listener.get_help_text())
            self.assertIn("/config", listener.get_help_text())

        # 3. callback_query rejects unauthorized chat_id and dispatches authorized callback via _handle_command
        with patch("engine.telegram_listener.requests.post") as mock_post:
            listener._handle_callback_query({"id": "cb-unauth", "message": {"chat": {"id": 99999}}, "data": "cmd:/status"})
            self.assertEqual(mock_post.call_count, 1)
            self.assertTrue(mock_post.call_args[0][0].endswith("/answerCallbackQuery"))
            mock_app.generate_briefing.assert_not_called()

            mock_post.reset_mock()
            listener._handle_callback_query({"id": "cb-ok", "message": {"chat": {"id": 12345}}, "data": "cmd:/status"})
            urls = [c[0][0] for c in mock_post.call_args_list]
            self.assertTrue(urls[0].endswith("/answerCallbackQuery"))
            self.assertTrue(urls[1].endswith("/sendMessage"))
            self.assertIn("local-lvm", mock_post.call_args_list[1][1]["json"]["text"])

    def test_telegram_config_and_set_hot_reload_and_validation(self):
        cfg_path = os.path.join(self.tmpdir.name, "config.yaml")
        cfg = {
            "pve": {"node_name": "pve-home"},
            "schedule": {"alert_interval_seconds": 120},
            "alert_cooldown_minutes": 60,
            "thresholds": {
                "temperature": {"cpu_warning": 75, "nvme_warning": 60},
                "memory": {"usage_percent_warning": 90, "swap_percent_warning": 50},
                "storage": {"pools": ["local-lvm"], "warning_percent": 75, "critical_percent": 85},
                "vms": {"alert_on_stopped": True, "key_vm_ids": [101, 104, 105]},
            },
            "notifiers": {
                "email": {"enabled": False, "briefing_enabled": True},
                "telegram": {"enabled": True, "briefing_enabled": True, "bot_token": "tok123", "chat_id": "12345"},
                "webhook": {"enabled": True, "briefing_enabled": False},
            },
        }
        mock_app = MagicMock()
        mock_app.alert_engine = AlertEngine(cfg, history_file=self.history_file)
        listener = TelegramBotListener(cfg, mock_app, config_file=cfg_path)

        with patch("engine.telegram_listener.requests.post") as mock_post:
            # 1. /config shows current summary & /set examples
            listener._handle_command("12345", "/config")
            cfg_msg = mock_post.call_args[1]["json"]["text"]
            self.assertIn("local-lvm", cfg_msg)
            self.assertIn("75°C", cfg_msg)
            self.assertIn("/set", cfg_msg)

            # 2. Valid /set updates memory, hot-reloads app hooks, and persists to config.yaml
            listener._handle_command("12345", "/set cpu 82")
            listener._handle_command("12345", "/set lvm 70 88")
            listener._handle_command("12345", "/set vms 101,105")
            listener._handle_command("12345", "/set cooldown 30")
            listener._handle_command("12345", "/set interval 90")
            listener._handle_command("12345", "/set notify email on")
            listener._handle_command("12345", "/set briefing telegram off")

            self.assertEqual(cfg["thresholds"]["temperature"]["cpu_warning"], 82)
            self.assertEqual(cfg["thresholds"]["storage"]["warning_percent"], 70)
            self.assertEqual(cfg["thresholds"]["storage"]["critical_percent"], 88)
            self.assertEqual(cfg["thresholds"]["vms"]["key_vm_ids"], [101, 105])
            self.assertEqual(mock_app.alert_engine.cooldown_minutes, 30)
            mock_app.update_alert_interval.assert_called_with(90)
            self.assertEqual(mock_app.reload_notifiers.call_count, 2)
            self.assertTrue(cfg["notifiers"]["email"]["enabled"])
            self.assertFalse(cfg["notifiers"]["telegram"]["briefing_enabled"])

            with open(cfg_path, "r", encoding="utf-8") as f:
                persisted_before_invalid = f.read()
            self.assertIn("82", persisted_before_invalid)
            self.assertIn("88", persisted_before_invalid)

            # 3. Invalid /set inputs are safely rejected without mutating memory or disk
            for bad_cmd in ("/set lvm 90 80", "/set cpu abc", "/set cpu 200", "/set vms 101,bad", "/set notify sms on", "/set cooldown 0"):
                listener._handle_command("12345", bad_cmd)
                reply = mock_post.call_args[1]["json"]["text"]
                self.assertIn("⚠️", reply)

            self.assertEqual(cfg["thresholds"]["storage"]["warning_percent"], 70)
            self.assertEqual(cfg["thresholds"]["storage"]["critical_percent"], 88)
            self.assertEqual(cfg["thresholds"]["temperature"]["cpu_warning"], 82)
            with open(cfg_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), persisted_before_invalid)

    @staticmethod
    def _load_yaml_text(raw: str) -> dict:
        if yaml is not None:
            return yaml.safe_load(raw) or {}

        def _strip_comment(line: str) -> str:
            in_quote = None
            for idx, ch in enumerate(line):
                if ch in ("'", '"'):
                    in_quote = None if in_quote == ch else (ch if in_quote is None else in_quote)
                elif ch == "#" and in_quote is None:
                    return line[:idx].rstrip()
            return line.rstrip()

        def _parse_scalar(val: str):
            val = val.strip()
            if val == "{}":
                return {}
            if val == "[]":
                return []
            if val in ("true", "True"):
                return True
            if val in ("false", "False"):
                return False
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                return val[1:-1]
            if val.startswith("[") and val.endswith("]"):
                inner = val[1:-1].strip()
                return [] if not inner else [_parse_scalar(p) for p in inner.split(",")]
            try:
                return int(val)
            except ValueError:
                try:
                    return float(val)
                except ValueError:
                    return val

        root: dict = {}
        stack: list[tuple[int, object]] = [(-1, root)]
        lines = [_strip_comment(ln) for ln in raw.splitlines()]
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            content = line.strip()
            while len(stack) > 1 and indent <= stack[-1][0]:
                stack.pop()
            parent = stack[-1][1]
            if content.startswith("- "):
                if not isinstance(parent, list):
                    raise ValueError(f"Unexpected list item at line {i + 1}: {line}")
                parent.append(_parse_scalar(content[2:]))
                continue
            key, sep, rest = content.partition(":")
            if not sep or not isinstance(parent, dict):
                raise ValueError(f"Invalid YAML line {i + 1}: {line}")
            key = key.strip()
            rest = rest.strip()
            if rest:
                parent[key] = _parse_scalar(rest)
            else:
                next_nonempty = next((ln for ln in lines[i + 1 :] if ln.strip()), "")
                next_indent = len(next_nonempty) - len(next_nonempty.lstrip(" "))
                container: object = [] if (next_indent > indent and next_nonempty.lstrip().startswith("- ")) else {}
                parent[key] = container
                stack.append((indent, container))
        return root

    @staticmethod
    def _extract_handled_telegram_commands() -> set[str]:
        src = textwrap.dedent(inspect.getsource(TelegramBotListener._handle_command))
        tree = ast.parse(src)
        cmds: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "cmd":
                for comp in node.comparators:
                    if isinstance(comp, ast.Constant) and isinstance(comp.value, str) and comp.value.startswith("/"):
                        cmds.add(comp.value)
                    elif isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                        for elt in comp.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str) and elt.value.startswith("/"):
                                cmds.add(elt.value)
        return cmds

    def test_readme_telegram_commands_match_listener_and_bot_commands(self):
        readme_path = os.path.join(ROOT_DIR, "README.md")
        with open(readme_path, "r", encoding="utf-8") as f:
            readme = f.read()

        section_match = re.search(r"^## Telegram Bot 指令.*?\n(.*?)(?=\n## |\Z)", readme, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(section_match, "README.md 缺少 Telegram Bot 指令章节")

        readme_all: set[str] = set()
        readme_primary: set[str] = set()
        for line in section_match.group(1).splitlines():
            stripped = line.strip()
            if not stripped.startswith("|") or stripped.startswith("| 指令") or stripped.startswith("| :---"):
                continue
            cols = [c.strip() for c in stripped.strip("|").split("|")]
            if not cols:
                continue
            found = re.findall(r"`(/[a-z_]+)(?:\s|`)?", cols[0])
            if found:
                readme_primary.add(found[0])
                readme_all.update(found)

        handled = self._extract_handled_telegram_commands()
        bot_commands = {"/" + item["command"] for item in TelegramBotListener._BOT_COMMANDS}

        self.assertEqual(readme_all, handled, "README.md 指令表与 TelegramBotListener._handle_command 不一致")
        self.assertTrue(bot_commands.issubset(handled), "_BOT_COMMANDS 包含未处理指令")
        self.assertEqual(
            readme_primary - {"/set"},
            bot_commands,
            "README.md 主指令与 TelegramBotListener._BOT_COMMANDS 不一致",
        )

    def test_config_example_and_readme_yaml_schema(self):
        cfg_path = os.path.join(ROOT_DIR, "config.example.yaml")
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = self._load_yaml_text(f.read())

        for section in ("pve", "schedule", "thresholds", "traffic", "alert_cooldown_minutes", "notifiers"):
            self.assertIn(section, cfg, f"config.example.yaml 缺少顶层配置段: {section}")

        storage = cfg["thresholds"].get("storage")
        self.assertIsInstance(storage, dict, "config.example.yaml 缺少 thresholds.storage")
        self.assertIsInstance(storage.get("pools"), list)
        self.assertIn("local-lvm", storage["pools"])
        self.assertTrue(1 <= storage["warning_percent"] < storage["critical_percent"] <= 99)

        email_cfg = cfg["notifiers"].get("email", {})
        self.assertEqual(email_cfg.get("theme"), "nordic")

        webhook_cfg = cfg["notifiers"].get("webhook")
        self.assertIsInstance(webhook_cfg, dict, "config.example.yaml 缺少 notifiers.webhook")
        self.assertEqual(webhook_cfg.get("type"), "openbot")
        self.assertIn("secret", webhook_cfg)
        self.assertIsInstance(webhook_cfg.get("headers"), dict)
        self.assertIsInstance(webhook_cfg.get("briefing_enabled"), bool)
        self.assertIsInstance(webhook_cfg.get("alert_enabled"), bool)

        # Verify README.md config snippet stays aligned with config.example.yaml
        readme_path = os.path.join(ROOT_DIR, "README.md")
        with open(readme_path, "r", encoding="utf-8") as f:
            readme = f.read()
        cfg_section = re.search(r"## 配置参考.*?```yaml\n(.*?)```", readme, re.DOTALL)
        self.assertIsNotNone(cfg_section, "README.md 缺少配置参考 YAML 代码块")
        readme_cfg = self._load_yaml_text(cfg_section.group(1))
        self.assertIn("storage", readme_cfg.get("thresholds", {}))
        self.assertEqual(readme_cfg["notifiers"]["email"].get("theme"), "nordic")
        self.assertEqual(readme_cfg["notifiers"]["webhook"].get("type"), "openbot")
        self.assertIn("secret", readme_cfg["notifiers"]["webhook"])
        self.assertIn("headers", readme_cfg["notifiers"]["webhook"])

    def test_env_secret_redaction_and_atomic_save_config(self):
        cfg_path = os.path.join(self.tmpdir.name, "config.yaml")
        cfg = {
            "pve": {"host": "127.0.0.1", "password": "old"},
            "notifiers": {
                "email": {"enabled": True, "password": "old"},
                "telegram": {"enabled": True, "bot_token": "old", "chat_id": "old"},
            },
        }
        env_vars = {
            "PVE_HOST": "10.0.0.8",
            "PVE_PASSWORD": "real-pve-secret-password",
            "TG_BOT_TOKEN": "123456:REAL_BOT_TOKEN",
            "TG_CHAT_ID": "987654321",
            "SMTP_PASSWORD": "real-smtp-auth-code",
        }
        with patch.dict(os.environ, env_vars, clear=False):
            apply_env_overrides(cfg)
            self.assertEqual(cfg["pve"]["host"], "10.0.0.8")
            self.assertEqual(cfg["pve"]["password"], "real-pve-secret-password")
            self.assertEqual(cfg["notifiers"]["telegram"]["bot_token"], "123456:REAL_BOT_TOKEN")
            self.assertEqual(cfg["notifiers"]["telegram"]["chat_id"], "987654321")
            self.assertEqual(cfg["notifiers"]["email"]["password"], "real-smtp-auth-code")

            listener = TelegramBotListener(cfg, MagicMock(), config_file=cfg_path)
            replace_calls = []
            real_replace = os.replace

            def spy_replace(src, dst):
                replace_calls.append((src, dst))
                self.assertEqual(os.path.dirname(src), os.path.dirname(dst))
                return real_replace(src, dst)

            with patch("engine.telegram_listener.os.replace", side_effect=spy_replace):
                listener._save_config()

            self.assertEqual(len(replace_calls), 1)
            self.assertEqual(replace_calls[0][1], cfg_path)
            # No leftover temp files in directory
            leftovers = [f for f in os.listdir(self.tmpdir.name) if f.endswith(".tmp")]
            self.assertEqual(leftovers, [])

            with open(cfg_path, "r", encoding="utf-8") as f:
                raw_saved = f.read()
            # Real secrets must never leak to disk; placeholders must be restored
            for secret_val in ("real-pve-secret-password", "123456:REAL_BOT_TOKEN", "987654321", "real-smtp-auth-code"):
                self.assertNotIn(secret_val, raw_saved)
            for _, _, placeholder in ENV_SECRET_SPECS:
                if placeholder is not None:
                    self.assertIn(placeholder, raw_saved)
            # Non-secret PVE_HOST is preserved and in-memory config stays intact
            self.assertIn("10.0.0.8", raw_saved)
            self.assertEqual(cfg["pve"]["password"], "real-pve-secret-password")

        # GMAIL_PASSWORD fallback also redacts email password
        gmail_cfg = {"notifiers": {"email": {"password": "old"}}}
        with patch.dict(os.environ, {"SMTP_PASSWORD": "", "GMAIL_PASSWORD": "real-gmail-pw"}, clear=False):
            apply_env_overrides(gmail_cfg)
            self.assertEqual(gmail_cfg["notifiers"]["email"]["password"], "real-gmail-pw")
            listener2 = TelegramBotListener(gmail_cfg, MagicMock(), config_file=cfg_path)
            listener2._save_config()
            with open(cfg_path, "r", encoding="utf-8") as f:
                saved_gmail = f.read()
            self.assertNotIn("real-gmail-pw", saved_gmail)
            self.assertIn("YOUR_EMAIL_AUTH_CODE", saved_gmail)


if __name__ == "__main__":
    unittest.main()
