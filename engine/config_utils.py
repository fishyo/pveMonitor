import copy
import os

# Single source of truth for environment-variable config overrides and on-disk secret redaction.
# Each entry: (env_var_names, nested_config_path, placeholder_when_saving_or_None)
ENV_SECRET_SPECS = (
    (("PVE_HOST",), ("pve", "host"), None),
    (("PVE_PASSWORD",), ("pve", "password"), "YOUR_PVE_PASSWORD"),
    (("TG_BOT_TOKEN",), ("notifiers", "telegram", "bot_token"), "YOUR_TELEGRAM_BOT_TOKEN"),
    (("TG_CHAT_ID",), ("notifiers", "telegram", "chat_id"), "YOUR_TELEGRAM_CHAT_ID"),
    (("SMTP_PASSWORD", "GMAIL_PASSWORD"), ("notifiers", "email", "password"), "YOUR_EMAIL_AUTH_CODE"),
)


def apply_env_overrides(cfg: dict) -> dict:
    """Apply environment variable overrides into config dict in place."""
    for env_keys, path, _ in ENV_SECRET_SPECS:
        value = next((os.getenv(k) for k in env_keys if os.getenv(k)), None)
        if not value:
            continue
        target = cfg
        for part in path[:-1]:
            target = target.setdefault(part, {})
        target[path[-1]] = value
    return cfg


def redact_env_secrets(cfg: dict) -> dict:
    """Return a deep copy of config with env-injected secrets restored to placeholders."""
    dump_cfg = copy.deepcopy(cfg)
    for env_keys, path, placeholder in ENV_SECRET_SPECS:
        if placeholder is None or not any(os.getenv(k) for k in env_keys):
            continue
        cur = dump_cfg
        for part in path[:-1]:
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        if isinstance(cur, dict) and path[-1] in cur:
            cur[path[-1]] = placeholder
    return dump_cfg
