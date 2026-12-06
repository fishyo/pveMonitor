import glob
import json
import logging
import os
import subprocess

logger = logging.getLogger("pveMonitor.collectors.hardware")


class HardwareCollector:
    """Local hardware sensors, disk S.M.A.R.T health, and UPS metrics collector."""

    def __init__(self, config: dict):
        self.config = config

    def get_temperatures(self) -> dict:
        """Fetch CPU, NVMe, and HDD temperatures in Celsius via lm-sensors or sysfs."""
        temps = {"cpu_temp": None, "cpu_cores": [], "nvme_temps": {}, "hdd_temps": {}}

        try:
            res = subprocess.run(["sensors", "-j"], capture_output=True, text=True, timeout=3)
            if res.returncode == 0 and res.stdout:
                sensor_data = json.loads(res.stdout)
                core_temps = []
                for chip_name, chip_val in sensor_data.items():
                    if any(k in chip_name for k in ("coretemp", "k10temp", "zenpower")):
                        for k, v in chip_val.items():
                            if not isinstance(v, dict):
                                continue
                            for prop_k, prop_v in v.items():
                                if "input" not in prop_k:
                                    continue
                                if any(tag in k for tag in ("Package", "Tdie", "Tctl")):
                                    temps["cpu_temp"] = round(float(prop_v), 1)
                                elif "Core" in k:
                                    core_temps.append(round(float(prop_v), 1))
                    elif "nvme" in chip_name:
                        for k, v in chip_val.items():
                            if not isinstance(v, dict):
                                continue
                            for prop_k, prop_v in v.items():
                                if "input" in prop_k and ("Composite" in k or "Sensor 1" in k):
                                    temps["nvme_temps"][chip_name] = round(float(prop_v), 1)

                if core_temps and temps["cpu_temp"] is None:
                    temps["cpu_temp"] = round(sum(core_temps) / len(core_temps), 1)
                temps["cpu_cores"] = core_temps
                return temps
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            pass

        try:
            for zone in glob.glob("/sys/class/thermal/thermal_zone*"):
                type_file = os.path.join(zone, "type")
                temp_file = os.path.join(zone, "temp")
                if os.path.exists(type_file) and os.path.exists(temp_file):
                    with open(type_file, "r") as tf, open(temp_file, "r") as pf:
                        z_type = tf.read().strip()
                        raw_temp = float(pf.read().strip()) / 1000.0
                    if "x86_pkg_temp" in z_type or "acpitz" in z_type or "cpu" in z_type.lower():
                        if temps["cpu_temp"] is None or raw_temp > temps["cpu_temp"]:
                            temps["cpu_temp"] = round(raw_temp, 1)
        except (OSError, ValueError) as e:
            logger.warning(f"从 sysfs 读取温度失败: {e}")

        return temps

    def get_smart_health(self) -> list:
        """Fetch local NVMe/HDD disk S.M.A.R.T health via smartctl."""
        disks_info = []
        try:
            for disk in glob.glob("/dev/sd[a-z]") + glob.glob("/dev/nvme[0-9]n[0-9]"):
                res = subprocess.run(["smartctl", "-A", "-j", disk], capture_output=True, text=True, timeout=4)
                if res.returncode in (0, 4) and res.stdout:
                    data = json.loads(res.stdout)
                    nvme_health = data.get("nvme_smart_health_information_log", {})
                    wearout = max(0, 100 - nvme_health["percentage_used"]) if "percentage_used" in nvme_health else None
                    disks_info.append({
                        "device": os.path.basename(disk),
                        "model": data.get("model_name", "Unknown"),
                        "smart_passed": data.get("smart_status", {}).get("passed", True),
                        "wearout_remaining": wearout,
                        "temperature": data.get("temperature", {}).get("current"),
                    })
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError) as e:
            logger.debug(f"Smartctl 无法获取磁盘状态: {e}")
        return disks_info

    def get_ups_status(self) -> dict:
        """Fetch UPS battery and load status via upsc."""
        ups_info = {"connected": False, "status": "Unknown", "battery_charge": None, "load_percent": None}
        try:
            res = subprocess.run(["upsc", "myups@localhost"], capture_output=True, text=True, timeout=2)
            if res.returncode == 0:
                ups_info["connected"] = True
                for line in res.stdout.splitlines():
                    if ":" not in line:
                        continue
                    k, v = (part.strip() for part in line.split(":", 1))
                    if k == "ups.status":
                        ups_info["status"] = v
                    elif k == "battery.charge":
                        ups_info["battery_charge"] = float(v)
                    elif k == "ups.load":
                        ups_info["load_percent"] = float(v)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        return ups_info

    def collect_from_pve_collector(self, pve_collector) -> list:
        """Fallback: fetch disk SMART metrics from PVE REST API."""
        disks_info = []
        try:
            raw_disks = pve_collector.get_disks_list()
            if isinstance(raw_disks, list):
                for d in raw_disks:
                    if isinstance(d, dict):
                        health = d.get("health", "PASSED")
                        disks_info.append({
                            "device": d.get("devpath") or d.get("name", "Unknown"),
                            "model": d.get("model", "Disk"),
                            "smart_passed": health == "PASSED",
                            "wearout_remaining": d.get("wearout"),
                            "health": health,
                        })
        except (OSError, ValueError, TypeError, AttributeError) as e:
            logger.warning(f"通过 PVE API 获取磁盘 SMART 失败: {e}")
        return disks_info

    def collect_all(self, pve_collector=None) -> dict:
        """Collect all hardware metrics (temperatures, SMART, UPS)."""
        smart_info = self.get_smart_health()
        if not smart_info and pve_collector:
            smart_info = self.collect_from_pve_collector(pve_collector)
        return {
            "temperatures": self.get_temperatures(),
            "disks_smart": smart_info,
            "ups": self.get_ups_status(),
        }
