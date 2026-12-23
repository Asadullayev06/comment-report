"""Run INSIDE the Hermes container to route its Telegram API through comment-report.

python connect_hermes_telegram.py --base-url http://COMMENT_REPORT_HOST:18891
Only Hermes config.yaml changes. No bot token, model setting or project code changes.
"""

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import urlsplit


def configure(config_path, base_url):
    import yaml  # Already a dependency of Hermes.
    parts = urlsplit(base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("Use the reachable comment-report base URL, without credentials, query or fragment.")
    config_path = Path(config_path).expanduser().resolve()
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("Hermes config must be a YAML mapping")
    extra = data.setdefault("platforms", {}).setdefault("telegram", {}).setdefault("extra", {})
    root = base_url.rstrip("/")
    if root.endswith("/telegram/bot"):
        root = root[:-len("/telegram/bot")]
    extra.update(base_url=root + "/telegram/bot", base_file_url=root + "/telegram/file/bot", local_mode=False)
    backup = None
    if config_path.exists():
        backup = config_path.with_name(config_path.name + ".before-comment-report-" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f"))
        shutil.copy2(config_path, backup)
        os.chmod(backup, 0o600)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".comment-report-", dir=config_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            yaml.safe_dump(data, output, sort_keys=False, allow_unicode=True)
        os.chmod(temporary, 0o600)
        os.replace(temporary, config_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return backup


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--config", default=str(Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))) / "config.yaml"))
    args = parser.parse_args()
    backup = configure(args.config, args.base_url)
    print("Hermes Telegram routing configured. Existing model settings and bot token were preserved.")
    if backup:
        print(f"Previous configuration saved at: {backup}")
    print("Restart the Hermes gateway/container, then send /monitor to your existing bot.")
