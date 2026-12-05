"""Settings, all read from environment variables. Nothing is ever sent anywhere."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def home() -> Path:
    """Where the browser profile and cache live. Only on this computer."""
    override = os.environ.get("CLASSROOM_MCP_HOME")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "classroom-mcp"
    return Path.home() / ".config" / "classroom-mcp"


def profile_dir() -> Path:
    return home() / "chrome-profile"


def cache_dir() -> Path:
    return home() / "cache"


def account_index() -> int:
    """Which signed-in Google account to use (the N in classroom.google.com/u/N/)."""
    try:
        return int(os.environ.get("CLASSROOM_MCP_ACCOUNT", "0"))
    except ValueError:
        return 0


def base_url() -> str:
    return f"https://classroom.google.com/u/{account_index()}/"


def headless() -> bool:
    """Set CLASSROOM_MCP_SHOW_BROWSER=1 to watch the browser work."""
    return not _flag("CLASSROOM_MCP_SHOW_BROWSER", False)


def submissions_enabled() -> bool:
    """Set CLASSROOM_MCP_READ_ONLY=1 to remove the turn-in / unsubmit tools entirely."""
    return not _flag("CLASSROOM_MCP_READ_ONLY", False)


def browser_path_override() -> str | None:
    return os.environ.get("CLASSROOM_MCP_BROWSER") or None


def idle_close_seconds() -> int:
    """Close the background browser after this long without a request, so the profile is free again."""
    try:
        return max(10, int(os.environ.get("CLASSROOM_MCP_IDLE_SECONDS", "120")))
    except ValueError:
        return 120


def max_download_bytes() -> int:
    try:
        mb = int(os.environ.get("CLASSROOM_MCP_MAX_DOWNLOAD_MB", "100"))
    except ValueError:
        mb = 100
    return mb * 1024 * 1024


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path
