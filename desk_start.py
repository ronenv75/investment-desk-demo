"""One-command startup: python -B desk_start.py [--port N].

Every security setting is validated before the server binds. Missing, invalid or
overridden settings stop the start. Output carries codes only, never values or paths.
"""

import argparse
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import desk_security
import uat_paths

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / ".streamlit" / "config.toml"
FLAGS = [
    "--server.address", "127.0.0.1",
    "--server.headless", "true",
    "--browser.gatherUsageStats", "false",
    "--client.showErrorDetails", "none",
    "--logger.level", "warning",
]  # fmt: skip


def reject(code):
    print(f"startup rejected · {code}")
    return 1


def from_file(path):
    cfg = tomllib.loads(Path(path).read_text(encoding="utf8"))

    def get(option):
        section, key = option.split(".")
        return cfg[section][key]

    return get


def port(text):
    if not text.isdigit() or not 1024 <= int(text) <= 65535:
        raise argparse.ArgumentTypeError("port")
    return int(text)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="desk_start.py", allow_abbrev=False)
    parser.add_argument("--port", type=port, default=8601)
    args = parser.parse_args(argv)  # any other option or argument exits with code 2
    if any(k.upper().startswith("STREAMLIT_") for k in os.environ):
        return reject("environment")
    try:
        bad = desk_security.violations(from_file(CONFIG))
    except (OSError, ValueError, KeyError, TypeError):
        return reject("config")
    if bad:
        return reject("config")
    env = os.environ.copy()
    if env.get("DESK_ENV", "UAT").strip().upper() != "UAT":
        return reject("environment")
    env["DESK_ENV"] = "UAT"
    env.setdefault("DESK_ENTRY", "business")  # open straight on the morning findings
    home = env.get("DESK_HOME", "").strip() or str(
        Path(env.get("LOCALAPPDATA", "")) / "InvestmentDeskAI" / "RealUAT" / "Home"
    )
    try:
        env["DESK_HOME"] = str(uat_paths.location(home))
    except ValueError as exc:
        return reject(str(exc).split(" ", 1)[0] or "home")
    cmd = [
        sys.executable, "-B", "-m", "streamlit", "run", "dashboard.py",
        *FLAGS, "--server.port", str(args.port),
    ]  # fmt: skip
    print(f"http://127.0.0.1:{args.port}  (Ctrl+C to stop)")
    return subprocess.run(cmd, cwd=ROOT, env=env, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
