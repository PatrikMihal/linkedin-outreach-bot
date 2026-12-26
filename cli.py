"""LinkedIn outreach bot.

  uv run cli.py serve              # dashboard at http://127.0.0.1:8765 (+ autopilot worker)
  uv run cli.py step               # run the next due action once, then exit
  uv run cli.py install-service    # keep it running in the background (macOS launchd)
  uv run cli.py uninstall-service
"""
import argparse
import logging
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from app import config

LABEL = "local.linkedin-outreach-bot"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def setup_logging() -> None:
    config.LOGS_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(config.LOGS_DIR / "outreach.log", encoding="utf-8")],
    )


def serve() -> None:
    import uvicorn
    print(f"Dashboard: http://{config.HOST}:{config.PORT}")
    uvicorn.run("app.server:app", host=config.HOST, port=config.PORT, log_level="warning")


def step() -> None:
    from app.db import DB
    from app.engine import Engine
    print(Engine(DB()).step(force=False))


def mac_only() -> None:
    """The background service uses launchd, which only exists on a Mac; elsewhere say so and stop."""
    if sys.platform != "darwin":
        sys.exit("The background service only works on a Mac. Here, run 'uv run cli.py serve' and keep that window open.")


def install_service() -> None:
    mac_only()
    uv = shutil.which("uv")
    if not uv:
        sys.exit("uv not found on PATH")
    config.LOGS_DIR.mkdir(exist_ok=True)
    plist = {
        "Label": LABEL,
        "ProgramArguments": [uv, "run", "--project", str(config.ROOT), "python", str(config.ROOT / "cli.py"), "serve"],
        "WorkingDirectory": str(config.ROOT),
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(config.LOGS_DIR / "launchd.out.log"),
        "StandardErrorPath": str(config.LOGS_DIR / "launchd.err.log"),
    }
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["launchctl", "unload", str(PLIST)], capture_output=True)
    PLIST.write_bytes(plistlib.dumps(plist))
    subprocess.run(["launchctl", "load", str(PLIST)], check=True)
    print(f"Installed. The dashboard and autopilot now run in the background whenever you're logged in:\n"
          f"  http://{config.HOST}:{config.PORT}\nTurn autopilot on in the dashboard.")


def uninstall_service() -> None:
    mac_only()
    if PLIST.exists():
        subprocess.run(["launchctl", "unload", str(PLIST)], capture_output=True)
        PLIST.unlink()
    print("Background service removed.")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["serve", "step", "install-service", "uninstall-service"])
    args = p.parse_args()
    setup_logging()
    {"serve": serve, "step": step, "install-service": install_service,
     "uninstall-service": uninstall_service}[args.command]()


if __name__ == "__main__":
    main()
