"""Manual GitHub release checks. No token, download, install or telemetry."""
from __future__ import annotations

import json
import re
import threading
import time

DOWNLOAD_PAGE = "https://github.com/shmelyga/BSGW-Connect/releases"
RELEASES_API = "https://api.github.com/repos/shmelyga/BSGW-Connect/releases?per_page=100"
MAX_RESPONSE = 2 * 1024 * 1024
VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:-(alpha|beta|rc)\.(0|[1-9][0-9]{0,5}))?")


class UpdateError(ValueError):
    """Fixed diagnostic codes; never show untrusted remote text."""


def version_key(value):
    match = VERSION_RE.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise UpdateError("version")
    a, b, c, channel, number = match.groups()
    return int(a), int(b), int(c), {"alpha": 0, "beta": 1, "rc": 2, None: 3}[channel], int(number or 0)


def fetch_releases():
    import requests
    deadline = time.monotonic() + 35
    with requests.Session() as session:
        session.trust_env = False
        with session.get(RELEASES_API, headers={"User-Agent": "BSGWConnect", "Accept": "application/vnd.github+json"},
                         timeout=(5, 10), verify=True, allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise UpdateError("http_" + str(response.status_code))
            body = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                if time.monotonic() > deadline:
                    raise UpdateError("timeout")
                body.extend(chunk)
                if len(body) > MAX_RESPONSE:
                    raise UpdateError("size")
            return bytes(body)


def latest_version(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_RESPONSE:
        raise UpdateError("size")
    data = json.loads(raw)
    if not isinstance(data, list):
        raise UpdateError("release_info")
    candidates = []
    for item in data:
        if not isinstance(item, dict) or item.get("draft") is not False:
            continue
        tag = item.get("tag_name")
        if not isinstance(tag, str) or not tag.startswith("v"):
            continue
        version = tag[1:]
        try:
            key = version_key(version)
        except UpdateError:
            continue
        assets = item.get("assets")
        if not isinstance(assets, list):
            continue
        # A tag without an uploaded installable ZIP is not a release for pilots.
        if any(isinstance(asset, dict) and asset.get("name") == "BSGWConnect-" + version + ".zip"
               and asset.get("state") == "uploaded" and type(asset.get("size")) is int
               and asset["size"] > 0 for asset in assets):
            candidates.append((key, version))
    return max(candidates)[1] if candidates else None


class ManualUpdateChecker:
    def __init__(self, installed, fetch=fetch_releases):
        self.installed = installed
        self.fetch = fetch
        self.lock = threading.Lock()
        self.status = "idle"
        self.available = None
        self.thread = None

    def snapshot(self):
        with self.lock:
            return self.status, self.available

    def check(self):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return False
            self.status = "working"
            self.available = None

            def run():
                try:
                    version = latest_version(self.fetch())
                    installed = version_key(self.installed)
                    if version is None:
                        status = "no_release"
                    else:
                        latest = version_key(version)
                        status = "available" if latest > installed else "current" if latest == installed else "ahead"
                    with self.lock:
                        self.available = version
                        self.status = status
                except UpdateError as exc:
                    with self.lock:
                        self.status = str(exc)
                except Exception:
                    with self.lock:
                        self.status = "network_or_io"

            self.thread = threading.Thread(target=run, daemon=True, name="BSGW Connect version check")
            self.thread.start()
            return True
