"""Update check: asks GitHub whether a newer release exists and says so. It never downloads or installs anything.

The answer is cached for 24 hours in the data folder; every network problem is swallowed. The check can be turned
off with ``set_enabled(False)`` (a small JSON file in the data folder, ``update_check.json``).
"""

from __future__ import annotations

import json
import re
import time
import urllib.request

from app import GITHUB_REPO, VERSION, paths

TTL_SECONDS = 24 * 3600
RETRY_SECONDS = 3600                # after a failed check, wait an hour before trying again
TIMEOUT = 5
USER_AGENT = "Compass-update-check"
CACHE_NAME = "update_cache.json"
SETTING_NAME = "update_check.json"
_VERSION = re.compile(r"^v?(\d+(?:\.\d+)*)")


def parse_version(text) -> tuple[int, ...] | None:
    match = _VERSION.match(str(text or "").strip())
    if not match:
        return None
    parts = [int(p) for p in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_newer(latest, current) -> bool:
    a, b = parse_version(latest), parse_version(current)
    return a is not None and b is not None and a > b


def enabled() -> bool:
    try:
        data = json.loads((paths.data_dir() / SETTING_NAME).read_text(encoding="utf-8"))
        return data.get("enabled") is not False
    except (OSError, ValueError, AttributeError):
        return True


def set_enabled(value: bool) -> bool:
    target = paths.data_dir() / SETTING_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"enabled": bool(value)}), encoding="utf-8")
    return bool(value)


def _read_cache() -> dict:
    try:
        data = json.loads((paths.data_dir() / CACHE_NAME).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(data: dict) -> None:
    try:
        target = paths.data_dir() / CACHE_NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def fetch_latest(repo: str = GITHUB_REPO, timeout: float = TIMEOUT) -> dict | None:
    """``{"tag", "url"}`` of the latest release, or None on any failure."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/latest",
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            data = json.loads(resp.read(1_000_000))
        tag = str(data.get("tag_name") or "")
        if parse_version(tag) is None:
            return None
        return {"tag": tag, "url": str(data.get("html_url") or f"https://github.com/{repo}/releases")}
    except Exception:                      # noqa: BLE001 - an update check must never hurt the app
        return None


def check(*, fetch=fetch_latest, now=time.time, current: str = VERSION, repo: str = GITHUB_REPO) -> dict:
    """``{current, latest, url, available, enabled}``. Uses the cache while it is fresh."""
    result = {"current": current, "latest": None, "url": None, "available": False, "enabled": enabled()}
    if not result["enabled"] or repo.startswith("OWNER/"):
        return result
    cache = _read_cache()
    stamp = now()
    age = stamp - float(cache.get("checked_at") or 0)
    ttl = TTL_SECONDS if cache.get("ok") else RETRY_SECONDS
    if "checked_at" not in cache or not (0 <= age < ttl):
        found = fetch(repo)
        if found:
            cache = {"checked_at": stamp, "ok": True, "latest": found["tag"], "url": found["url"]}
        else:
            cache = {**cache, "checked_at": stamp, "ok": False}
        _write_cache(cache)
    latest = cache.get("latest")
    if latest:
        result["latest"] = str(latest).lstrip("v")
        result["url"] = cache.get("url")
        result["available"] = is_newer(latest, current)
    return result
