"""Opt-in, signed Connect updates. No token, no telemetry, no hot reload."""
from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time
from zipfile import ZipFile

ORIGIN = "https://bsgw-75.ru"
MANIFEST = "/connect/current.json"
VERSION_INFO = "/connect/version.json"
DOWNLOAD_PAGE = ORIGIN + "/connect/"
MAX_MANIFEST = 32 * 1024
MAX_ARCHIVE = 2 * 1024 * 1024
MAX_EXPANDED = 8 * 1024 * 1024
FILES = frozenset(("__init__.py", "client.py", "load.py", "overlay.py",
                   "overlay_names.json", "station_client.py", "updater.py", "README_RU.md"))
# Maintainer-owned RSA-3072 public modulus. Private signing key stays offline.
RSA_N = int(
    "9fbd56ed4c3a7eb14cabbd85e2d4f675d08f44bffda531d60e4d53051a65be5c"
    "e899456df96d0ff39a4dbedb436528bf1b00596e4b42191861303f18d03c77f5"
    "28ae6805eb86ea29647a17a67d1ff349688769e39e547be44353812fa75c4640"
    "e36d57491f0fc4c32ed7349b218f0449677019e90dd4f37b8e2a4a1183d13485"
    "61677b63cd262d5f3433d5151cb2a031e50cf5f9ffcf599fd29a7d6e1928e06d"
    "62d3578b8e0100423e74196d607f927524fba10d7a392ea282f66cc62bc7f709"
    "f93b15509718532a0bce24f2b8fabb7ac51369f8c189a82b06de2e1cfdfabd41"
    "b2446937792b155c14a61f6d107178c37a6e4c4969cceaf6508b2154898b005a"
    "f7abfe1703d205497b0b1149c719d1543e82e7920f5bdb2a22505d55bb409053"
    "fdf0eaffeb34e5957ae852adaa1dce9871e2a50376c102e35e94ae7890ab542a"
    "3c83f5502f36f407e159dcd0a82208cf0892b7d9372839660304a0fb212771b1"
    "d605a390307c3b307021088fd6b996be45cf31aea95082e8f2700e3deaf61bff"
    , 16)
RSA_E = 65537
LOG = logging.getLogger("BSGWConnect")
VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:-(alpha|beta|rc)\.(0|[1-9][0-9]{0,5}))?")
SHA_RE = re.compile(r"[0-9a-f]{64}")
SHA256_DER = bytes.fromhex("3031300d060960864801650304020105000420")


class UpdateError(ValueError):
    """Fixed diagnostic codes; do not expose raw remote text or local paths."""


def version_key(value):
    match = VERSION_RE.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise UpdateError("version")
    a, b, c, channel, number = match.groups()
    return int(a), int(b), int(c), {"alpha": 0, "beta": 1, "rc": 2, None: 3}[channel], int(number or 0)


def canonical(manifest):
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def verify_signature(data, signature, modulus=None):
    """Strict RSASSA-PKCS1-v1_5 SHA-256 verification; no third-party dependency."""
    n = RSA_N if modulus is None else modulus
    if type(n) is not int or n.bit_length() not in (3072, 4096) or not n & 1:
        raise UpdateError("key_unconfigured")
    k = (n.bit_length() + 7) // 8
    try:
        sig = base64.b64decode(signature, validate=True)
    except (ValueError, TypeError):
        raise UpdateError("signature") from None
    if len(sig) != k or int.from_bytes(sig, "big") >= n:
        raise UpdateError("signature")
    actual = pow(int.from_bytes(sig, "big"), RSA_E, n).to_bytes(k, "big")
    digest = SHA256_DER + hashlib.sha256(data).digest()
    expected = b"\x00\x01" + b"\xff" * (k - len(digest) - 3) + b"\x00" + digest
    if not hmac.compare_digest(actual, expected):
        raise UpdateError("signature")


def read_manifest(raw, *, modulus=None):
    if not isinstance(raw, bytes) or len(raw) > MAX_MANIFEST:
        raise UpdateError("manifest_size")
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise UpdateError("manifest")
            obj[key] = value
        return obj
    try:
        envelope = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(envelope, dict) or set(envelope) != {"manifest", "signature"}:
            raise UpdateError("manifest")
        m = envelope["manifest"]
        if not isinstance(m, dict) or set(m) != {"schema", "version", "path", "sha256", "size"}:
            raise UpdateError("manifest")
        if type(m["schema"]) is not int or m["schema"] != 1:
            raise UpdateError("schema")
        version_key(m["version"])
        if m["path"] != "/connect/releases/" + m["version"] + "/BSGWConnect.zip":
            raise UpdateError("path")
        if not isinstance(m["sha256"], str) or not SHA_RE.fullmatch(m["sha256"]):
            raise UpdateError("hash")
        if type(m["size"]) is not int or not 1 <= m["size"] <= MAX_ARCHIVE:
            raise UpdateError("archive_size")
        if not isinstance(envelope["signature"], str):
            raise UpdateError("signature")
        verify_signature(canonical(m), envelope["signature"], modulus)
        return m
    except (UnicodeError, TypeError, KeyError, json.JSONDecodeError, RecursionError):
        raise UpdateError("manifest") from None


def fetch_bytes(path, limit, *, user_agent="BSGWConnect"):
    """Read only fixed-origin HTTPS endpoints, never forward an API key."""
    import requests
    if path not in (MANIFEST, VERSION_INFO) and not re.fullmatch(r"/connect/releases/[0-9a-z.\-]+/BSGWConnect\.zip", path):
        raise UpdateError("path")
    deadline = time.monotonic() + 35
    with requests.Session() as session:
        # Do not let netrc or caller credentials silently authenticate update requests.
        session.trust_env = False
        with session.get(ORIGIN + path, headers={"User-Agent": user_agent, "Accept-Encoding": "identity"},
                         timeout=(5, 10), verify=True, allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise UpdateError("http_" + str(response.status_code))
            body = bytearray()
            for chunk in response.iter_content(chunk_size=16384):
                if time.monotonic() > deadline:
                    raise UpdateError("timeout")
                body.extend(chunk)
                if len(body) > limit:
                    raise UpdateError("size")
            return bytes(body)


def declared_version(data):
    tree = ast.parse(data)
    assignments = [node.value for node in tree.body if isinstance(node, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "VERSION" for t in node.targets)]
    if len(assignments) != 1 or not isinstance(assignments[0], ast.Constant):
        raise UpdateError("archive_version")
    value = assignments[0].value
    version_key(value)
    return value


def validate_archive(raw, manifest):
    if len(raw) != manifest["size"] or len(raw) > MAX_ARCHIVE:
        raise UpdateError("archive_size")
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), manifest["sha256"]):
        raise UpdateError("hash")
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            expected = {"BSGWConnect/" + name for name in FILES}
            if len(members) != len(expected) or {i.filename for i in members} != expected:
                raise UpdateError("archive_members")
            if sum(i.file_size for i in members) > MAX_EXPANDED:
                raise UpdateError("archive_size")
            result = {}
            for info in members:
                if info.is_dir() or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG) or info.flag_bits & 1:
                    raise UpdateError("archive_members")
                name = info.filename.split("/")[1]
                data = archive.read(info)
                if name.endswith(".py"):
                    ast.parse(data)
                result[name] = data
            if any(declared_version(result[name]) != manifest["version"] for name in ("load.py", "client.py")):
                raise UpdateError("archive_version")
            return result
    except UpdateError:
        raise
    except Exception:
        raise UpdateError("archive_invalid") from None


def safe_paths(plugin_dir, data_dir, local_appdata):
    """Only update the conventional Windows EDMC install; no arbitrary folders."""
    root = Path(local_appdata).resolve(strict=True) / "EDMarketConnector"
    expected = root / "plugins" / "BSGWConnect"
    data = root / "BSGWConnect"
    if Path(plugin_dir).absolute() != expected or Path(data_dir).absolute() != data:
        raise UpdateError("manual_install")
    for path in (root, root / "plugins", expected, data):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)() or path.resolve() != path:
            raise UpdateError("manual_install")
    if not expected.is_dir():
        raise UpdateError("manual_install")
    return expected, data


def install_files(target, data_dir, files, installed, version):
    """Replace only this known package at shutdown. Preserve old directory for recovery.

    Caller has checked conventional Windows paths and verified the signed archive.
    A failed second rename rolls back the first. A power loss between renames may
    require manual restoration from the uniquely named backup outside plugins.
    """
    target, data_dir = Path(target), Path(data_dir)
    if set(files) != FILES or version_key(version) <= version_key(installed):
        raise UpdateError("archive_version")
    if target.is_symlink() or not target.is_dir():
        raise UpdateError("manual_install")
    if declared_version((target / "load.py").read_bytes()) != installed:
        raise UpdateError("installed_changed")
    for child in target.iterdir():
        if child.is_symlink() or getattr(child, "is_junction", lambda: False)():
            raise UpdateError("manual_install")
        if child.name == "__pycache__" and child.is_dir():
            continue
        if child.name not in FILES or not child.is_file():
            raise UpdateError("manual_install")
    data_dir.mkdir(parents=True, exist_ok=True)
    if data_dir.is_symlink() or data_dir.resolve() != data_dir.absolute():
        raise UpdateError("manual_install")
    work = Path(tempfile.mkdtemp(prefix="connect-update-", dir=data_dir))
    new, backup = work / "new", work / "previous"
    new.mkdir()
    moved = False
    try:
        for name, body in files.items():
            with (new / name).open("xb") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
        # Preserve rollback instructions outside the plugin scan directory.
        (work / "restore.txt").write_text(
            "Close EDMC. Move the current BSGWConnect plugin folder aside, then move "
            "the previous folder from this directory back to plugins/BSGWConnect.\n"
            + "Previous version: " + installed + "\nNew version: " + version + "\n",
            encoding="utf-8")
        os.rename(target, backup)
        moved = True
        try:
            os.rename(new, target)
        except OSError:
            try:
                os.rename(backup, target)
                moved = False
            except OSError:
                LOG.error("BSGW Connect update rollback failed; restore previous folder from local update backup")
                raise UpdateError("restore_required") from None
            raise UpdateError("install_failed") from None
        return backup
    finally:
        if not moved:
            shutil.rmtree(work, ignore_errors=True)


class UpdateController:
    """One bounded worker; no Tk or EDMC configuration access from the worker."""
    def __init__(self, installed, fetch=fetch_bytes):
        self.installed = installed
        self.fetch = fetch
        self.lock = threading.Lock()
        self.status = "idle"
        self.available = None
        self.manifest_raw = None
        self.archive = None
        self.thread = None

    def snapshot(self):
        with self.lock:
            return self.status, self.available

    def _start(self, task, *, checking=False):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return False
            if checking:
                if self.status in ("prepared", "installing"):
                    return False
                self.available = None
                self.manifest_raw = None
                self.archive = None
            elif self.status != "available":
                return False
            self.status = "working"
            def run():
                try:
                    task()
                except UpdateError as exc:
                    with self.lock:
                        self.status = str(exc)
                except Exception:
                    with self.lock:
                        self.status = "network_or_io"
            self.thread = threading.Thread(target=run, daemon=True, name="BSGW Connect update")
            self.thread.start()
            return True

    def check(self):
        def task():
            raw = self.fetch(MANIFEST, MAX_MANIFEST)
            m = read_manifest(raw)
            with self.lock:
                self.archive = None
                self.manifest_raw = raw
                self.available = m["version"]
                self.status = "available" if version_key(m["version"]) > version_key(self.installed) else "current"
        return self._start(task, checking=True)

    def download(self):
        with self.lock:
            if self.status != "available" or self.manifest_raw is None:
                return False
            raw = self.manifest_raw
        def task():
            m = read_manifest(raw)
            if version_key(m["version"]) <= version_key(self.installed):
                raise UpdateError("archive_version")
            archive = self.fetch(m["path"], m["size"])
            validate_archive(archive, m)
            with self.lock:
                self.archive = archive
                self.status = "prepared"
        return self._start(task)

    def cancel(self):
        with self.lock:
            if self.status != "prepared":
                return False
            self.archive = None
            self.manifest_raw = None
            self.status = "idle"
            self.available = None
            return True

    def apply(self, target, data_dir):
        with self.lock:
            if self.status != "prepared" or self.archive is None:
                return None
            raw, archive = self.manifest_raw, self.archive
            self.status = "installing"
        try:
            m = read_manifest(raw)
            files = validate_archive(archive, m)
            backup = install_files(target, data_dir, files, self.installed, m["version"])
        except Exception:
            with self.lock:
                self.status = "install_failed"
            raise
        with self.lock:
            self.archive = None
            self.status = "installed"
        return backup


class ManualUpdateChecker:
    """Information only. Never fetch an archive or modify installed files."""
    def __init__(self, installed, fetch=fetch_bytes):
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
                    raw = self.fetch(VERSION_INFO, 4096)
                    if len(raw) > 4096:
                        raise UpdateError("size")
                    info = json.loads(raw)
                    if not isinstance(info, dict) or set(info) != {"schema", "version"} or type(info["schema"]) is not int or info["schema"] != 1:
                        raise UpdateError("version_info")
                    version = info["version"]
                    latest = version_key(version)
                    installed = version_key(self.installed)
                    with self.lock:
                        self.available = version
                        self.status = "available" if latest > installed else "current" if latest == installed else "ahead"
                except UpdateError as exc:
                    with self.lock:
                        self.status = str(exc)
                except Exception:
                    with self.lock:
                        self.status = "network_or_io"

            self.thread = threading.Thread(target=run, daemon=True, name="BSGW Connect version check")
            self.thread.start()
            return True
