"""The bot must also start on Windows. These tests imitate the parts of Windows that differ (they don't need a Windows computer)."""
import subprocess
import sys
import types

import pytest

import cli
from app import config, engine, linkedin


def test_app_loads_without_the_mac_only_lock_module():
    """fcntl doesn't exist on Windows, so nothing may need it just to start."""
    code = "import sys; sys.modules['fcntl'] = None; import app.engine, app.linkedin, app.server, cli"
    r = subprocess.run([sys.executable, "-c", code], cwd=config.ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-600:]


def test_only_one_copy_of_the_bot_gets_the_lock(tmp_path):
    """A second copy is refused, so two bots never act on one account."""
    path = tmp_path / "worker.lock"
    first = engine.lock_file(path)
    assert first is not None and engine.lock_file(path) is None
    first.close()
    again = engine.lock_file(path)
    assert again is not None
    again.close()


def test_windows_lock_uses_the_windows_module(tmp_path, monkeypatch):
    """On Windows the lock goes through msvcrt, which raises OSError when another copy holds it."""
    calls = []
    fake = types.SimpleNamespace(LK_NBLCK=2, locking=lambda fd, mode, n: calls.append((mode, n)))
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(engine, "WINDOWS", True)
    engine.lock_file(tmp_path / "worker.lock").close()
    assert calls == [(2, 1)]

    def taken(fd, mode, n):
        raise PermissionError("locked by another process")
    fake.locking = taken
    assert engine.lock_file(tmp_path / "worker.lock") is None


def test_browser_signature_matches_the_computer():
    """Chrome on Windows must not introduce itself to LinkedIn as a Mac."""
    assert "Windows NT 10.0; Win64; x64" in config.user_agent_for("win32")
    assert "Macintosh" in config.user_agent_for("darwin") and "X11; Linux" in config.user_agent_for("linux")
    assert config.DEFAULT_USER_AGENT == config.user_agent_for(sys.platform)


def test_windows_waits_until_chrome_has_closed(tmp_path, monkeypatch):
    """Chrome on Windows keeps a file called 'lockfile' in its profile while it runs."""
    monkeypatch.setattr(config, "PROFILE_DIR", tmp_path)
    monkeypatch.setattr(linkedin, "WINDOWS", True)
    lock, naps = tmp_path / "lockfile", []
    lock.write_text("")
    monkeypatch.setattr(linkedin.time, "sleep", lambda s: (naps.append(s), len(naps) == 3 and lock.unlink()))
    linkedin._wait_profile_free(timeout=20)
    assert len(naps) == 3 and not lock.exists()


@pytest.mark.parametrize("command", ["install_service", "uninstall_service"])
def test_background_service_says_it_is_mac_only(command, monkeypatch, tmp_path):
    """A clear sentence instead of a crash on Windows and Linux."""
    monkeypatch.setattr(cli, "PLIST", tmp_path / "test.plist")          # never the real service file
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: pytest.fail("must not call launchctl"))
    monkeypatch.setattr(cli.sys, "platform", "win32")
    with pytest.raises(SystemExit) as e:
        getattr(cli, command)()
    assert "only works on a Mac" in str(e.value)
