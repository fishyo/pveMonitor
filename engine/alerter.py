import datetime
import json
import logging
import os

logger = logging.getLogger("pveMonitor.engine.alerter")
HISTORY_FILE = "logs/alert_history.json"


class AlertEngine:
    """Alert evaluation engine with persistent cooldown tracking across restarts."""

    def __init__(self, config: dict, history_file: str = HISTORY_FILE):
        self.config = config
        self.thresholds = config.get("thresholds", {})
        self.cooldown_minutes = config.get("alert_cooldown_minutes", 60)
        self.history_file = history_file
        self._alert_history = {}
        self._load_history()

    def _load_history(self):
        if not self.history_file or not os.path.exists(self.history_file) or os.path.getsize(self.history_file) == 0:
            return
        try:
            with open(self.history_file, "r", encoding="utf-8") as f:
                self._alert_history = {k: datetime.datetime.fromisoformat(v) for k, v in json.load(f).items()}
        except (OSError, ValueError, TypeError) as e:
            logger.warning(f"读取告警历史记录失败: {e}")

    def _save_history(self):
        if not self.history_file:
            return
        try:
            if os.path.dirname(self.history_file):
                os.makedirs(os.path.dirname(self.history_file), exist_ok=True)
            with open(self.history_file, "w", encoding="utf-8") as f:
                json.dump({k: v.isoformat() for k, v in self._alert_history.items()}, f, ensure_ascii=False, indent=2)
        except (OSError, TypeError) as e:
            logger.warning(f"保存告警历史记录失败: {e}")

    def _emit(self, alerts: list, key: str, title: str, content: str):
        last = self._alert_history.get(key)
        if last and (datetime.datetime.now() - last).total_seconds() / 60.0 < self.cooldown_minutes:
            return
        alerts.append({"key": key, "title": title, "content": content})
        self._alert_history[key] = datetime.datetime.now()
        self._save_history()

    def check_alerts(self, api_data: dict, hw_data: dict, health_data: dict) -> list:
        """Evaluate temperature, memory, storage, VM/CT, and OOM thresholds."""
        alerts = []

        # 1. CPU & NVMe temperature
        temp_th = self.thresholds.get("temperature", {})
        cpu_warn, nvme_warn = temp_th.get("cpu_warning", 75), temp_th.get("nvme_warning", 60)
        temps = hw_data.get("temperatures", {})
        cpu_temp = temps.get("cpu_temp")
        if isinstance(cpu_temp, (int, float)) and cpu_temp >= cpu_warn:
            self._emit(alerts, "cpu_temp_high", "CPU 温度过高警报", f"🔥 CPU 温度 **{cpu_temp}°C** (阈值 {cpu_warn}°C)，请检查散热！")
        for name, val in temps.get("nvme_temps", {}).items():
            if isinstance(val, (int, float)) and val >= nvme_warn:
                self._emit(alerts, f"nvme_temp_high_{name}", "NVMe 固态硬盘过热", f"🔥 NVMe [{name}] 温度 **{val}°C** (阈值 {nvme_warn}°C)。")

        # 2. Host RAM & Swap
        mem_th = self.thresholds.get("memory", {})
        node = api_data.get("node_status", {})
        for field, key, title, th_key, default_th in (
            ("memory", "memory_high", "物理内存吃紧预警", "usage_percent_warning", 90),
            ("swap", "swap_high", "Swap 交换空间高占用预警", "swap_percent_warning", 50),
        ):
            tot, used = node.get(field, {}).get("total", 0), node.get(field, {}).get("used", 0)
            if tot > 0:
                pct = (used / tot) * 100
                if pct >= mem_th.get(th_key, default_th):
                    self._emit(alerts, key, title, f"宿主机 {field.upper()} 占用 **{pct:.1f}%** ({used / (1024**3):.1f}GB / {tot / (1024**3):.1f}GB)。")

        # 3. Storage pool two-level watermark (default: local-lvm 75% warn / 85% crit)
        st_th = self.thresholds.get("storage", {})
        pools = st_th.get("pools", ["local-lvm"])
        st_warn, st_crit = st_th.get("warning_percent", 75), st_th.get("critical_percent", 85)
        raw_st = api_data.get("storage") if api_data.get("storage") is not None else api_data.get("storages", [])
        for s in raw_st or []:
            if not isinstance(s, dict) or not s.get("active", True):
                continue
            name = s.get("storage") or s.get("name", "")
            tot, used = s.get("total", 0), s.get("used", 0)
            if not name or (pools and name not in pools) or tot <= 0:
                continue
            pct = (used / tot) * 100
            used_gb, tot_gb = used / (1024**3), tot / (1024**3)
            if pct >= st_crit:
                self._emit(alerts, f"storage_crit_{name}", f"存储池 [{name}] 水位紧急告警", f"🚨 **{name}** 使用率 **{pct:.1f}%** ({used_gb:.1f}GB / {tot_gb:.1f}GB，紧急阈值 {st_crit}%)，请立即清理或扩容！")
            elif pct >= st_warn:
                self._emit(alerts, f"storage_warn_{name}", f"存储池 [{name}] 水位预警", f"⚠️ **{name}** 使用率 **{pct:.1f}%** ({used_gb:.1f}GB / {tot_gb:.1f}GB，预警阈值 {st_warn}%)。")

        # 4. Monitored VM/CT stopped
        vm_th = self.thresholds.get("vms", {})
        if vm_th.get("alert_on_stopped", True):
            key_vms = vm_th.get("key_vm_ids", [])
            for g in api_data.get("vms", []) + api_data.get("lxcs", []):
                if g.get("template") == 1:
                    continue
                gid = g.get("vmid") or g.get("id")
                if (not key_vms or gid in key_vms) and g.get("status") != "running":
                    self._emit(alerts, f"vm_stopped_{gid}", f"关键虚拟机/容器离线 [{gid}]", f"🔴 实例 **[{gid}] {g.get('name', 'Unknown')}** 当前停机 (`{g.get('status')}`)！")

        # 5. Kernel OOM killer
        oom_events = health_data.get("recent_oom_events", [])
        if oom_events:
            self._emit(alerts, "oom_event_detected", "系统触发 OOM 内存溢出", f"⚠️ 近 10 分钟触发 OOM Killer：\n`{oom_events[0]}`")

        return alerts
