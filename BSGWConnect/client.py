"""BSGW Connect transport — use EDMC's bundled requests/certifi for HTTPS.

Only the two opted-in colonisation Journal events are exported. No general
Journal forwarding, no EDDN uploads (EDMC already owns that integration).
"""

from __future__ import annotations

import hashlib
import errno
import json
import logging
import os
import socket
import ssl
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import threading
from urllib.error import HTTPError, URLError


ENDPOINT = "https://bsgw-75.ru/api/v1/colonization/journal"
MAX_QUEUED = 2000
MAX_SPOOL_BYTES = 3 * 1024 * 1024
VERSION = "0.1.1-alpha.17"
EVENTS = {"ColonisationConstructionDepot", "ColonisationContribution"}
LOG = logging.getLogger("BSGWConnect")


def transport_diagnostic(exc):
    """Classify an HTTPS failure without recording URL, key, or payload.

    urllib can use Windows' registered proxy while another client (curl or a
    browser) takes a different route. Keep only a fixed category, standard
    exception class name and numeric OS error code; never log exception text.
    """
    reason = exc.reason if isinstance(exc, URLError) else exc
    code = getattr(reason, "winerror", None) or getattr(reason, "errno", None)
    if not isinstance(code, int):
        code = None
    description = str(reason).lower()  # Used only for classification; never returned or logged.
    reason_type = type(reason).__name__.lower()
    if (isinstance(reason, ssl.SSLCertVerificationError)
            or "certificate_verify_failed" in description or "certificate verify failed" in description):
        kind = "tls_certificate"
    elif isinstance(reason, ssl.SSLError) or "sslerror" in reason_type or "ssl handshake" in description:
        kind = "tls_handshake"
    elif "proxy" in reason_type or "proxy" in description or "tunnel connection failed" in description:
        kind = "proxy"
    elif (isinstance(reason, socket.gaierror) or code in (11001, getattr(socket, "EAI_NONAME", -1))
          or "name resolution" in description or "getaddrinfo failed" in description):
        kind = "dns"
    elif (isinstance(reason, (TimeoutError, socket.timeout)) or code in (10060, errno.ETIMEDOUT)
          or "timeout" in reason_type):
        kind = "timeout"
    elif (isinstance(reason, ConnectionRefusedError) or code in (10061, errno.ECONNREFUSED)
          or "connection refused" in description):
        kind = "refused"
    elif (isinstance(reason, ConnectionResetError) or code in (10054, errno.ECONNRESET)
          or "connection reset" in description):
        kind = "reset"
    elif isinstance(reason, PermissionError) or code in (10013, errno.EACCES):
        kind = "blocked"
    else:
        kind = "other"
    return {"kind": kind, "exception": type(reason).__name__, "code": code}


def journal_payload(cmdr, is_beta, system, station, entry, state):
    """Return a minimal whitelisted request, or None without reliable context."""
    if is_beta or not isinstance(cmdr, str) or not cmdr.strip() or not isinstance(entry, dict):
        return None
    name = entry.get("event")
    if name not in EVENTS or not isinstance(entry.get("timestamp"), str):
        return None
    if type(entry.get("MarketID")) is not int or entry["MarketID"] <= 0:
        return None
    state = state if isinstance(state, dict) else {}
    source = {"timestamp": entry["timestamp"], "event": name, "MarketID": entry["MarketID"]}
    payload = {"version": 1, "cmdr": cmdr.strip(), "isBeta": False, "event": source}
    if name == "ColonisationConstructionDepot":
        # A Journal depot event has no system or station name itself. Only
        # export when EDMC's nearby location context is unambiguous.
        # EDMC documents its state MarketID as Optional[str], whereas Journal
        # events normally use an int. Never ignore a mismatched string ID.
        known_market = state.get("MarketID")
        if known_market is not None:
            if (type(known_market) not in (str, int)
                    or not str(known_market).isdigit()
                    or int(known_market) != entry["MarketID"]):
                return None
        if state.get("IsDocked") is False:
            return None
        system_name = system or state.get("SystemName")
        station_name = state.get("StationName") or station
        if (isinstance(system, str) and system.strip()
                and isinstance(state.get("SystemName"), str)
                and state["SystemName"].strip()
                and system.strip().casefold() != state["SystemName"].strip().casefold()):
            return None
        if (isinstance(station, str) and station.strip()
                and isinstance(state.get("StationName"), str)
                and state["StationName"].strip()
                and station.strip().casefold() != state["StationName"].strip().casefold()):
            return None
        if (not isinstance(system_name, str) or not system_name.strip()
                or not isinstance(station_name, str) or not station_name.strip()
                or type(entry.get("ConstructionComplete")) is not bool
                or type(entry.get("ConstructionFailed")) is not bool):
            return None
        source["ConstructionComplete"] = entry["ConstructionComplete"]
        source["ConstructionFailed"] = entry["ConstructionFailed"]
        source["ResourcesRequired"] = _minimal_rows(entry.get("ResourcesRequired"), True)
        if source["ResourcesRequired"] is None:
            return None
        payload.update(system=system_name.strip(), station=station_name.strip())
    else:
        source["Contributions"] = _minimal_rows(entry.get("Contributions"), False)
        if source["Contributions"] is None:
            return None
    return payload


def _minimal_rows(rows, depot):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        return None
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("Name"), str):
            return None
        fields = ("Name", "RequiredAmount", "ProvidedAmount") if depot else ("Name", "Amount")
        item = {key: row.get(key) for key in fields}
        if any(type(item[key]) is not int or item[key] < 0 for key in fields[1:]):
            return None
        result.append(item)
    return result


def _default_send(payload, token, *, endpoint=ENDPOINT):
    # EDMC explicitly recommends requests rather than urllib: its bundled
    # certifi roots are kept current independently of Windows' Python roots.
    # Import here so pure-Python offline tests can replace the HTTP sender.
    try:
        import requests
    except ImportError as exc:
        raise URLError("EDMC requests dependency unavailable") from exc
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json", "Authorization": "Bearer " + token,
        "User-Agent": f"BSGW-Connect/{VERSION} (EDMC plugin)",
    }
    try:
        response = requests.post(endpoint, data=data, headers=headers,
                                 timeout=8, verify=True, allow_redirects=False)
    except requests.exceptions.RequestException as exc:
        raise URLError(exc) from exc
    if not 200 <= response.status_code < 300:
        # Preserve the existing queue's HTTP classification (400/401/429/503).
        # Never pass the Authorization header or body to any exception/log.
        raise HTTPError(endpoint, response.status_code, "BSGW API rejected request", response.headers, None)
    return True


class JournalQueue:
    """A crash-safe, bounded queue; network work never runs on EDMC's UI thread."""

    def __init__(self, path, *, send=None, events=EVENTS, snapshots=("ColonisationConstructionDepot",), bind_token=False):
        self.path = Path(path)
        self.events = frozenset(events)
        self.snapshots = frozenset(snapshots)
        self.bind_token = bind_token
        self.owner_digest = ""
        self.send = send or _default_send
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self.enabled = False
        self.paused = False
        self.token = ""
        self.pending = self._read_spool()
        self.thread = None
        self.status = "disabled"
        self.last_accepted = None
        self.last_event = None
        self.last_network_issue = None

    def _read_spool(self):
        try:
            if not self.path.exists() or self.path.stat().st_size > MAX_SPOOL_BYTES:
                return []
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("events"), list):
                if self.bind_token:
                    self.owner_digest = data.get("ownerDigest", "")
                return [item for item in data["events"][-MAX_QUEUED:]
                        if isinstance(item, dict) and isinstance(item.get("event"), dict)
                        and item["event"].get("event") in self.events]
        except (OSError, UnicodeError, ValueError):
            LOG.warning("BSGW Connect: can't read the previous queue")
        return []

    def _persist(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        spool = {"events": self.pending}
        if self.bind_token:
            spool["ownerDigest"] = self.owner_digest
        data = json.dumps(spool, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(data) > MAX_SPOOL_BYTES:
            raise OSError("BSGW Connect queue reached its size limit")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="wb", dir=self.path.parent,
                                             prefix=".bsgw-connect-", delete=False) as handle:
                temporary = Path(handle.name)
                if hasattr(os, "fchmod"):
                    os.fchmod(handle.fileno(), 0o600)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def configure(self, *, enabled, token, paused=False):
        with self.lock:
            self.paused = bool(paused)
            self.enabled = bool(enabled and isinstance(token, str) and len(token) >= 32)
            self.token = token if self.enabled else ""
            if self.bind_token and self.enabled:
                digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
                if self.pending and self.owner_digest != digest:
                    self.enabled, self.token, self.status = False, "", "key_changed"
                    self.wake.set()
                    return
                self.owner_digest = digest
            self.status = "ready" if self.enabled else ("missing_key" if enabled else "disabled")
            self.last_network_issue = None
            if not enabled:
                # Withdrawing consent removes unsent personal journal data.
                self.pending.clear()
                self.owner_digest = ""
                try:
                    self._persist()
                except OSError:
                    LOG.warning("BSGW Connect: couldn't clear local queue")
            if self.enabled and (self.thread is None or not self.thread.is_alive()):
                self.thread = threading.Thread(target=self._run, name="BSGW Connect uploader", daemon=True)
                self.thread.start()
            self.wake.set()

    def snapshot(self):
        """Safe user-facing diagnostics: never expose the personal key."""
        with self.lock:
            return {"status": "paused" if self.paused and self.enabled else self.status, "queued": len(self.pending),
                    "last_accepted": dict(self.last_accepted) if self.last_accepted else None,
                    "last_event": dict(self.last_event) if self.last_event else None,
                    "network_diagnostic": (dict(self.last_network_issue)
                                           if self.status == "network_error" and self.last_network_issue else None)}

    def note_skipped(self, entry):
        """An allowed game event had insufficient trusted context for upload."""
        with self.lock:
            if self.enabled and isinstance(entry, dict) and entry.get("event") in self.events:
                self.status = "skipped_context"
                self.last_event = {"type": entry.get("event"), "time": entry.get("timestamp"),
                                   "market_id": entry.get("MarketID")}

    def enqueue(self, payload, *, allow_paused=False):
        if not isinstance(payload, dict) or not self.enabled:
            return False
        with self.lock:
            if not self.enabled or (self.paused and not allow_paused):
                return False
            previous = list(self.pending)
            event = payload.get("event", {})
            if event.get("event") not in self.events:
                return False
            if event.get("event") in self.snapshots:
                # Only a NEWER queued snapshot may supersede an older one.
                # Compare actual timestamps (fractional seconds included).
                def event_time(item):
                    try:
                        raw = item["event"]["timestamp"]
                        return datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw.endswith("Z") else None
                    except (KeyError, TypeError, ValueError):
                        return None
                same = [item for item in self.pending if (
                    item.get("event", {}).get("event") == event.get("event")
                    and item.get("cmdr") == payload.get("cmdr")
                    and item.get("event", {}).get("MarketID") == event.get("MarketID"))]
                if same and (event_time(payload) is None or any(
                        event_time(item) is not None and event_time(item) >= event_time(payload)
                        for item in same)):
                    return False
                self.pending = [item for item in self.pending if not (
                    item.get("event", {}).get("event") == event.get("event")
                    and item.get("cmdr") == payload.get("cmdr")
                    and item.get("event", {}).get("MarketID") == event.get("MarketID"))]
            if len(self.pending) >= MAX_QUEUED:
                LOG.warning("BSGW Connect queue full; no new event collected")
                self.pending = previous
                return False
            self.pending.append(payload)
            try:
                self._persist()
            except OSError:
                self.pending = previous
                LOG.exception("BSGW Connect: couldn't save journal queue")
                self.status = "disk_error"
                return False
            self.last_event = {"type": event.get("event"), "time": event.get("timestamp"),
                               "system": payload.get("system"), "station": payload.get("station"),
                               "market_id": event.get("MarketID")}
            self.status = "queued"
            self.wake.set()
            return True

    def _run(self):
        retry = 4
        while not self.stopping.is_set():
            with self.lock:
                payload = self.pending[0] if self.pending and self.enabled and not self.paused else None
                token = self.token
                if payload is not None:
                    self.status = "sending"
            if payload is None:
                self.wake.wait(timeout=10)
                self.wake.clear()
                continue
            try:
                success = self.send(payload, token)
            except HTTPError as exc:
                if exc.code in (400, 413, 415):
                    # Invalid event, not safe to retry indefinitely.
                    LOG.warning("BSGW Connect: server rejected event (%s)", exc.code)
                    with self.lock:
                        self.status = f"rejected_{exc.code}"
                    success = True
                elif exc.code == 401:
                    LOG.warning("BSGW Connect: authorization denied; check your pilot key")
                    with self.lock:
                        self.enabled = False
                        self.token = ""
                        self.status = "unauthorized"
                    continue
                else:
                    with self.lock:
                        self.status = f"http_{exc.code}"
                    success = False
            except (OSError, URLError, ValueError) as exc:
                diagnostic = transport_diagnostic(exc)
                LOG.warning("BSGW Connect: HTTPS failed (%s, %s, code=%s)",
                            diagnostic["kind"], diagnostic["exception"], diagnostic["code"])
                with self.lock:
                    self.last_network_issue = diagnostic
                    self.status = "network_error"
                success = False
            if success:
                with self.lock:
                    # A newer depot snapshot may have superseded the one sent.
                    if self.pending and self.pending[0] is payload:
                        self.pending.pop(0)
                        try:
                            self._persist()
                        except OSError:
                            LOG.warning("BSGW Connect: receipt persisted on next retry")
                    if self.status not in ("rejected_400", "rejected_413", "rejected_415") and self.enabled:
                        event = payload.get("event", {})
                        self.last_accepted = {"type": event.get("event"), "time": event.get("timestamp"),
                                              "system": payload.get("system"), "station": payload.get("station"),
                                              "market_id": event.get("MarketID"),
                                              "received": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}
                        self.status = "accepted"
                    retry = 4
                continue
            self.wake.wait(timeout=retry)
            self.wake.clear()
            retry = min(60, retry * 2)

    def stop(self):
        self.stopping.set()
        self.wake.set()
        if self.thread is not None:
            self.thread.join(timeout=1)

