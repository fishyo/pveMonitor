import subprocess


class SystemHealthCollector:
    """Host kernel OOM killer event scanner."""

    def __init__(self, config: dict):
        self.config = config

    def scan_recent_oom_events(self, minutes: int = 10) -> list:
        """Scan system journal for recent Linux kernel Out-Of-Memory events."""
        oom_events = []
        try:
            cmd = ["journalctl", f"--since={minutes} min ago", "-k", "-g", "Out of memory|killed process"]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
            if res.returncode == 0 and res.stdout:
                oom_events = [
                    line.strip()
                    for line in res.stdout.splitlines()
                    if "Out of memory" in line or "Killed process" in line
                ]
        except (OSError, subprocess.SubprocessError):
            pass
        return oom_events

    def collect_all(self) -> dict:
        return {"recent_oom_events": self.scan_recent_oom_events(minutes=10)}
