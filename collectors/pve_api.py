import logging
import threading
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
logger = logging.getLogger("pveMonitor.collectors.pve_api")


class PVECollector:
    """Proxmox VE REST API metrics collector."""

    def __init__(self, config: dict):
        self.config = config.get("pve", {})
        self.traffic_cfg = config.get("traffic", {})
        self.host = self.config.get("host", "localhost")
        self.port = self.config.get("port", 8006)
        self.node_name = self.config.get("node_name", "pve")
        self.verify_ssl = self.config.get("verify_ssl", False)
        self.base_url = f"https://{self.host}:{self.port}/api2/json"
        self.auth_type = self.config.get("auth_type", "token")
        self.headers, self.cookies = {}, {}
        self._reauth_lock = threading.Lock()
        self._setup_auth()

    def _setup_auth(self):
        if self.auth_type == "token":
            user, tid, sec = self.config.get("user", ""), self.config.get("token_id", ""), self.config.get("token_secret", "")
            self.headers["Authorization"] = f"PVEAPIToken={user}!{tid}={sec}"
            logger.info("已配置 PVE API Token 认证")
        else:
            self._login_with_password()

    def _login_with_password(self):
        try:
            resp = requests.post(
                f"{self.base_url}/access/ticket",
                data={"username": self.config.get("user", "root@pam"), "password": self.config.get("password", "")},
                verify=self.verify_ssl,
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json().get("data", {})
            self.cookies["PVEAuthCookie"] = data.get("ticket")
            self.headers["CSRFPreventionToken"] = data.get("CSRFPreventionToken")
            logger.info("PVE 密码登录认证成功")
        except (requests.RequestException, ValueError, TypeError) as e:
            logger.error(f"PVE 密码登录认证失败: {e}")

    def _get(self, endpoint: str, params: dict = None):
        url = f"{self.base_url}{endpoint}"
        try:
            for attempt in range(2):
                resp = requests.get(
                    url, headers=self.headers, cookies=self.cookies, params=params, verify=self.verify_ssl, timeout=10
                )
                if resp.status_code == 401 and self.auth_type == "password" and attempt == 0:
                    logger.info("PVE 登录票据已过期，正在自动重新认证")
                    with self._reauth_lock:
                        self._login_with_password()
                    continue
                resp.raise_for_status()
                return resp.json().get("data", {})
        except (requests.RequestException, ValueError, TypeError) as e:
            logger.error(f"请求 PVE API 失败 [{endpoint}]: {e}")
        return {}

    def get_disks_list(self) -> list:
        return self._get(f"/nodes/{self.node_name}/disks/list")

    def collect_all(self) -> dict:
        """Collect and aggregate all PVE API metrics."""
        prefix = f"/nodes/{self.node_name}"
        node_status = self._get(f"{prefix}/status")
        rrd_data = self._get(f"{prefix}/rrddata", params={"timeframe": "day"})
        rrd_history = rrd_data if isinstance(rrd_data, list) else []
        vms = [v for v in (self._get(f"{prefix}/qemu") or []) if isinstance(v, dict)]
        lxcs = [c for c in (self._get(f"{prefix}/lxc") or []) if isinstance(c, dict)]
        storages = [s for s in (self._get(f"{prefix}/storage") or []) if isinstance(s, dict)]
        tasks = self._get(f"{prefix}/tasks", params={"limit": 15})
        raw_usb = self._get(f"{prefix}/hardware/usb")

        timeframes = [
            tf for tf, key in (("day", "show_daily"), ("week", "show_weekly"), ("month", "show_monthly"))
            if self.traffic_cfg.get(key, True)
        ]
        vm_rrds, usb_map = {}, {}
        for v in vms:
            vmid = v.get("vmid")
            if not vmid:
                continue
            if v.get("status") == "running":
                vm_rrds[vmid] = {tf: self._get(f"{prefix}/qemu/{vmid}/rrddata", params={"timeframe": tf}) for tf in timeframes}
            cfg = self._get(f"{prefix}/qemu/{vmid}/config")
            if isinstance(cfg, dict):
                for k, val in cfg.items():
                    if k.startswith("usb") and isinstance(val, str) and "host=" in val:
                        usb_map[val.split("host=", 1)[1].split(",", 1)[0].strip().lower()] = f"[{vmid}] {v.get('name', '')}"

        usb_devices = []
        for dev in raw_usb if isinstance(raw_usb, list) else []:
            if not isinstance(dev, dict):
                continue
            vend, prod = str(dev.get("vendid", "")).lower(), str(dev.get("prodid", "")).lower()
            if vend and vend not in ("1d6b", "8087"):
                key, speed = f"{vend}:{prod}", dev.get("speed", "")
                speed_str = "USB 3.0" if speed == "5000" else ("USB 2.0" if speed == "480" else f"{speed}M")
                usb_devices.append({
                    "name": f"{dev.get('manufacturer', '')} {dev.get('product', 'USB Storage')}".strip(),
                    "id": key, "speed": speed_str, "passthrough": usb_map.get(key),
                })

        return {
            "node_status": node_status,
            "latest_rrd": rrd_history[-1] if rrd_history else {},
            "rrd_history": rrd_history,
            "vms": vms, "lxcs": lxcs,
            "storages": storages, "storage": storages,
            "tasks": tasks, "vm_rrds": vm_rrds, "usb_devices": usb_devices,
        }
