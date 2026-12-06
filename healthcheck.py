import os
import sys
import time
import yaml

CONFIG_FILE = "config.yaml"
HEARTBEAT_FILE = "logs/heartbeat"


def check_health():
    if not os.path.exists(CONFIG_FILE):
        print("HEALTHCHECK FAIL: config.yaml not found")
        sys.exit(1)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            if not isinstance(yaml.safe_load(f), dict):
                print("HEALTHCHECK FAIL: config.yaml is invalid")
                sys.exit(1)
    except (OSError, yaml.YAMLError) as e:
        print(f"HEALTHCHECK FAIL: config.yaml parse error: {e}")
        sys.exit(1)

    if not os.path.exists(HEARTBEAT_FILE):
        try:
            if os.path.exists("/proc/uptime"):
                with open("/proc/uptime", encoding="utf-8") as uf:
                    if float(uf.read().split()[0]) > 60:
                        print("HEALTHCHECK FAIL: Heartbeat file missing after grace period")
                        sys.exit(1)
        except (OSError, ValueError, IndexError):
            pass
    else:
        elapsed = time.time() - os.path.getmtime(HEARTBEAT_FILE)
        if elapsed > 600:
            print(f"HEALTHCHECK FAIL: Heartbeat stale ({elapsed:.0f}s ago)")
            sys.exit(1)

    print("HEALTHCHECK OK: Service process is healthy")
    sys.exit(0)


if __name__ == "__main__":
    check_health()
