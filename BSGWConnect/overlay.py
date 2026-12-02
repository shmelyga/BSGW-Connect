"""Opt-in construction HUD for Windows/EDMC; no injection or game memory access."""
from __future__ import annotations

import json
import math
import os
import re
import threading
from collections.abc import Mapping
import time
from datetime import datetime
from pathlib import Path

NAMES = json.loads(Path(__file__).with_name("overlay_names.json").read_text(encoding="utf-8"))


def stamp(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.timestamp() if dt.tzinfo else 0
    except (AttributeError, ValueError, OverflowError, OSError):
        return 0


def commodity(raw):
    if not isinstance(raw, str):
        return ""
    match = re.fullmatch(r"\$([a-z0-9_]+)_name;?", raw, re.I)
    key = match[1] if match else raw
    return key.lower() if re.fullmatch(r"[a-z0-9_'-]{2,80}", key, re.I) else ""


def label(key, english=False):
    row = NAMES.get(re.sub(r"[^a-z0-9]", "", key.lower()), {})
    return row.get("en" if english else "ru") or row.get("en") or key


def target_key(system, market_id):
    if (not isinstance(system, str) or not 2 <= len(system.strip()) <= 90
            or not system.isprintable() or any(c in system for c in "/?#")):
        return None
    value = str(market_id)
    if not re.fullmatch(r"[1-9][0-9]{0,15}", value) or int(value) > 2**53 - 1:
        return None
    return system.strip(), value


def normalize_site(raw, target):
    if not target or not isinstance(raw, dict):
        return None
    key = target_key(raw.get("system"), raw.get("marketId"))
    if not key or key[0].casefold() != target[0].casefold() or key[1] != target[1]:
        return None
    name, observed, status = raw.get("name"), raw.get("requirementAt"), raw.get("status")
    if (not isinstance(name, str) or not 1 <= len(name) <= 120 or not name.isprintable()
            or not stamp(observed) or status not in ("active", "completed", "failed")):
        return None
    source_rows = raw.get("requirements")
    if not isinstance(source_rows, list) or not 1 <= len(source_rows) <= 100:
        return None
    rows = {}
    for item in source_rows:
        if not isinstance(item, dict):
            return None
        key = commodity(item.get("id"))
        required, provided = item.get("required"), item.get("provided")
        if (not key or key in rows or type(required) is not int or type(provided) is not int
                or not 0 <= provided <= required <= 1_000_000_000):
            return None
        rows[key] = (required, provided)
    return {"target": target, "name": name, "observed": observed,
            "status": status, "rows": rows}


def local_site(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("event"), dict):
        return None
    event = payload["event"]
    if event.get("event") != "ColonisationConstructionDepot":
        return None
    target = target_key(payload.get("system"), event.get("MarketID"))
    rows = event.get("ResourcesRequired")
    if not target or not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        return None
    status = ("failed" if event.get("ConstructionFailed") else
              "completed" if event.get("ConstructionComplete") else "active")
    return normalize_site({"system": target[0], "marketId": target[1],
        "name": payload.get("station"), "requirementAt": event.get("timestamp"),
        "status": status, "requirements": [
            {"id": row.get("Name"), "required": row.get("RequiredAmount"),
             "provided": row.get("ProvidedAmount")} for row in rows]}, target)


def shortages(site):
    if not site or site["status"] != "active":
        return []
    return sorted(((key, required - provided) for key, (required, provided)
                   in site["rows"].items() if required > provided),
                  key=lambda item: (-item[1], item[0]))


def select_offer(payload, target, pad="L", now=None):
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return None
    now = time.time() if now is None else now
    candidates = []
    for row in payload["items"]:
        if not isinstance(row, dict):
            continue
        station, system = row.get("station"), row.get("system")
        volume, distance = row.get("volume"), row.get("distance_ly")
        observed = row.get("observed_at") or row.get("reported_at")
        when = stamp(observed)
        if (not all(isinstance(s, str) and 1 <= len(s) <= 120 and s.isprintable()
                    for s in (station, system))
                or type(volume) is not int or volume <= 0
                or type(distance) not in (int, float) or not math.isfinite(distance)
                or not 0 <= distance <= 150.2
                or not when or not -300 <= now - when <= 7 * 86400
                or str(row.get("market_id")) == target[1] or row.get("carrier") is True
                or (pad in ("M", "L") and
                    (type(row.get("pad")) is not int or row["pad"] < (3 if pad == "L" else 2)))):
            continue
        source = row.get("source") or payload.get("source") or ""
        source = source.lower() if isinstance(source, str) else ""
        arrival = row.get("arrival_ls")
        if type(arrival) not in (int, float) or not math.isfinite(arrival) or arrival < 0:
            arrival = None
        candidates.append({"arrival_ls": arrival, "station": station, "system": system, "market_id": str(row.get("market_id") or ""), "volume": volume,
                           "distance": distance, "observed": observed,
                           "source": "BSGW" if "bsgw" in source else
                           "EDDN" if "eddn" in source or "ardent" in source else "?"})
    return min(candidates, key=lambda x: (x["distance"], -x["volume"])) if candidates else None


def distance_text(offer, english=False):
    if not offer:
        return ""
    def fmt(value, places):
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            return "—"
        return f"{value:,.{places}f}".replace(",", " ")
    return (fmt(offer.get("distance"), 1) + (" ly" if english else " св.л.") +
            " / " + fmt(offer.get("arrival_ls"), 0) + (" ls" if english else " св.с."))


class CargoState:
    """Only local, current-ship HUD state; never included in an upload."""
    def __init__(self):
        self.ship = None
        self.capacity = None
        self.inventory = None

    def observe(self, cmdr, entry, state):
        if not isinstance(entry, Mapping) or not isinstance(state, Mapping):
            return
        kind = entry.get("event")
        if kind in ("Shutdown", "ShutDown", "Died", "JoinACrew") or state.get("Captain") or state.get("Taxi") or state.get("Dropship"):
            self.ship = self.capacity = self.inventory = None
            return
        if kind == "Cargo" and entry.get("Vessel", "Ship") != "Ship":
            return
        ship_id = state.get("ShipID")
        if type(ship_id) is not int or ship_id <= 0 or not cmdr:
            return
        identity = (cmdr, ship_id)
        if identity != self.ship:
            self.ship, self.capacity, self.inventory = identity, None, None
        cap = state.get("CargoCapacity")
        if type(cap) is int and 0 <= cap <= 100000:
            self.capacity = cap
        raw = state.get("Cargo")
        if not isinstance(raw, Mapping):
            return
        # A default empty dict before the first ship cargo snapshot is not proof of an empty hold.
        if self.inventory is None and not raw and kind != "Cargo":
            cargo_json = state.get("CargoJSON")
            if not isinstance(cargo_json, Mapping) or cargo_json.get("Vessel") != "Ship" or cargo_json.get("Count") != 0:
                return
        normalized = {}
        for name, count in raw.items():
            key = re.sub(r"[^a-z0-9]", "", commodity(name))
            if not key or type(count) is not int or not 0 <= count <= 100000:
                return
            normalized[key] = normalized.get(key, 0) + count
        self.inventory = normalized

    def snapshot(self):
        return self.capacity, None if self.inventory is None else dict(self.inventory)


def cargo_summary(rows, capacity, inventory):
    total = sum(need for _, need in rows)
    aboard = None if inventory is None else sum(inventory.values())
    held = None if inventory is None else sum(min(need, inventory.get(re.sub(r"[^a-z0-9]", "", key), 0)) for key, need in rows)
    trips = math.ceil(total / capacity) if capacity else None
    return aboard, held, trips


# Settings accept a single key or modifier+key; "off"/empty disables a binding.
KEY_CODES = {"PGUP": 0x21, "PGDN": 0x22, "HOME": 0x24, "END": 0x23,
             "INSERT": 0x2d, "DELETE": 0x2e, "UP": 0x26, "DOWN": 0x28,
             "LEFT": 0x25, "RIGHT": 0x27, "SPACE": 0x20}
KEY_CODES.update({f"F{i}": 0x6f+i for i in range(1, 25)})
KEY_CODES.update({key: ord(key) for key in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
MOD_CODES = {"CTRL": 0x11, "ALT": 0x12, "SHIFT": 0x10}


def parse_hotkey(value):
    parts = str(value or "").strip().upper().split("+")
    if len(parts) == 1 and parts[0] in ("", "OFF", "NONE", "НЕТ"):
        return None
    if not parts or parts[-1] not in KEY_CODES or any(p not in MOD_CODES for p in parts[:-1]) or len(set(parts[:-1])) != len(parts[:-1]):
        return None
    return KEY_CODES[parts[-1]], frozenset(MOD_CODES[p] for p in parts[:-1])


def key_pressed(binding, down):
    return bool(binding and down(binding[0]) and
                all(down(code) == (code in binding[1]) for code in MOD_CODES.values()))


def grouped_pages(rows, offers, capacity, now=None, sort="near"):
    """Stable supplier blocks; capacity counts station headers and commodity rows."""
    now = time.time() if now is None else now
    capacity = max(3, capacity)
    groups = {}
    for key, need in rows:
        offer = offers.get(key)
        if offer and not -300 <= now - stamp(offer["observed"]) <= 7 * 86400:
            offer = None
        group = (offer["system"], offer["station"], offer.get("market_id", "")) if offer else None
        groups.setdefault(group, []).append((key, need, offer))
    pages, current, used = [], [], 0
    def group_order(group):
        if group is None:
            return (1, 0, "", "", "")
        system, station, market = group
        distances = [offer.get("distance") for _, _, offer in groups[group] if offer]
        known = [d for d in distances if type(d) in (int, float) and math.isfinite(d) and d >= 0]
        distance = min(known) if known else None
        if sort == "name":
            return (0, 0, station.casefold(), system.casefold(), market)
        # Missing distances follow known ones even when descending.
        order = (distance if sort != "far" else -distance) if distance is not None else math.inf
        return (0, order, system.casefold(), station.casefold(), market)
    for group in sorted(groups, key=group_order):
        entries = groups[group]
        # Keep small station blocks together, repeat the header for longer blocks.
        if current and len(entries) + 1 <= capacity and used + len(entries) + 1 > capacity:
            pages.append(current)
            current, used = [], 0
        while entries:
            if capacity - used < 2:
                pages.append(current)
                current, used = [], 0
            count = min(len(entries), capacity - used - 1)
            current.append((group, entries[:count]))
            used += count + 1
            entries = entries[count:]
            if entries:
                pages.append(current)
                current, used = [], 0
    if current:
        pages.append(current)
    return pages or [[]]


class ManualPages:
    def __init__(self):
        self.target = None
        self.index = 0
        self.held = False

    def choose(self, target, count, previous=False, following=False):
        if target != self.target:
            self.target, self.index = target, 0
        count = max(1, count)
        self.index = min(self.index, count - 1)
        if not self.held and previous != following:
            self.index = (self.index + (1 if following else -1)) % count
        self.held = bool(previous or following)
        return self.index


def fetch_json(path, params):
    import requests
    if path not in ("/api/v1/colonization/sites", "/api/v1/trade/search"):
        raise ValueError("Invalid overlay route")
    with requests.get("https://bsgw-75.ru" + path, params=params,
                      timeout=(5, 15), verify=True, allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise OSError("Overlay API unavailable")
        body = bytearray()
        for chunk in response.iter_content(65536):
            body.extend(chunk)
            if len(body) > 5 * 1024 * 1024:
                raise ValueError("Overlay response too large")
        return json.loads(body)


def normalize_connect_targets(payload):
    raw = payload.get("targets") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        raise ValueError("invalid_targets")
    out = {}
    for scope in ("personal", "fleet"):
        rows = raw.get(scope)
        if not isinstance(rows, list) or len(rows) > 5000:
            raise ValueError("invalid_targets")
        seen, result = set(), []
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = target_key(row.get("system"), row.get("marketId"))
            name = row.get("name")
            if not key or not isinstance(name, str) or not 1 <= len(name) <= 120 or not name.isprintable():
                continue
            identity = (key[0].casefold(), key[1])
            if identity not in seen:
                seen.add(identity)
                result.append((key, name))
        out[scope] = result
    return out


def fetch_connect_targets(token):
    import requests
    if not isinstance(token, str) or not token or len(token) > 160:
        raise ValueError("missing_key")
    with requests.get("https://bsgw-75.ru/api/v1/auth/connect/targets",
                      headers={"Authorization": "Bearer " + token},
                      timeout=(5, 15), verify=True, allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise OSError("targets_unavailable")
        body = bytearray()
        for chunk in response.iter_content(16384):
            body.extend(chunk)
            if len(body) > 2 * 1024 * 1024:
                raise ValueError("targets_too_large")
        return normalize_connect_targets(json.loads(body))


class OverlayData:
    def __init__(self, fetch=fetch_json):
        self.fetch = fetch
        self.lock = threading.Lock()
        self.enabled = self.visible = self.busy = False
        self.pinned = self.target = self.site = None
        self.offers = {}
        self.pad = "L"
        self.next_poll = 0
        self.cancel = threading.Event()
        self.cargo = CargoState()

    def observe_cargo(self, cmdr, entry, state):
        with self.lock:
            self.cargo.observe(cmdr, entry, state)

    def cargo_snapshot(self):
        with self.lock:
            return self.cargo.snapshot()

    def _reset(self, target):
        self.cancel.set()
        self.cancel = threading.Event()
        self.target, self.site, self.offers = target, None, {}
        self.next_poll = 0

    def configure(self, enabled, pinned=None, pad="L"):
        with self.lock:
            pad = pad if pad in ("any", "M", "L") else "L"
            if pinned != self.pinned or pad != self.pad:
                self._reset(pinned or self.target)
            if not enabled:
                self._reset(pinned)
            self.enabled, self.pinned, self.pad = enabled, pinned, pad

    def observe(self, payload):
        site = local_site(payload)
        if not site:
            return
        with self.lock:
            if not self.enabled or (self.pinned and site["target"] != self.pinned):
                return
            if self.target != site["target"]:
                self._reset(site["target"])
            if not self.site or stamp(site["observed"]) >= stamp(self.site["observed"]):
                self.site = site

    def set_visible(self, visible):
        with self.lock:
            if self.visible and not visible:
                self.cancel.set()
                self.cancel = threading.Event()
                self.next_poll = 0
            self.visible = visible

    def snapshot(self):
        with self.lock:
            return self.target, self.site, {k: v[1] for k, v in self.offers.items()}

    def poll(self):
        with self.lock:
            if (not self.enabled or not self.visible or not self.target or self.busy
                    or time.monotonic() < self.next_poll):
                return
            self.busy = True
            self.next_poll = time.monotonic() + 60
            args = (self.target, self.pad, self.cancel)
        threading.Thread(target=self._refresh, args=args, daemon=True,
                         name="BSGW overlay reader").start()

    def _refresh(self, target, pad, cancel):
        try:
            if cancel.is_set():
                return
            try:
                reply = self.fetch("/api/v1/colonization/sites", {"system": target[0]})
                candidates = reply.get("data", {}).get("sites", [])
                sites = [normalize_site(r, target) for r in candidates]
                newest = max((s for s in sites if s), key=lambda s: stamp(s["observed"]),
                             default=None)
                with self.lock:
                    if cancel.is_set():
                        return
                    if newest and (not self.site or
                                   stamp(newest["observed"]) > stamp(self.site["observed"])):
                        self.site = newest
            except Exception:
                pass
            with self.lock:
                rows = shortages(self.site)
            for key, amount in rows:
                if cancel.is_set():
                    break
                with self.lock:
                    previous = self.offers.get(key)
                    if previous and time.monotonic() - previous[0] < 300:
                        continue
                try:
                    result = self.fetch("/api/v1/trade/search",
                        {"commodity": key, "reference": target[0], "radius": 150,
                         "mode": "buy", "min_volume": 1, "max_age": 7,
                         "carriers": "exclude", "pad": pad, "sort": "distance"})
                    offer = select_offer(result, target, pad)
                except Exception:
                    offer = previous[1] if previous else None
                with self.lock:
                    if not cancel.is_set():
                        self.offers[key] = (time.monotonic(), offer)
                if cancel.wait(1.5):
                    break
        finally:
            with self.lock:
                self.busy = False


def age_text(value, english):
    when = stamp(value)
    if not when:
        return "?"
    minutes = max(0, int((time.time() - when) / 60))
    if minutes < 60:
        return f"{minutes} " + ("min" if english else "мин")
    if minutes < 1440:
        return f"{minutes // 60} " + ("h" if english else "ч")
    return f"{minutes // 1440} " + ("d" if english else "дн")


def is_game_window(executable, title, window_class):
    # Known game binary, or the exact public game window class and title.
    # Never accept arbitrary launcher/browser window titles.
    exe = str(executable or "").replace("\\", "/").rsplit("/", 1)[-1].casefold()
    if exe in ("elitedangerous64.exe", "elitedangerous.exe", "elitedangerous32.exe"):
        return True
    title = str(title or "").strip().casefold()
    return (title == "elite - dangerous (client)" or title == "elite dangerous"
            or title == "elite: dangerous" or title == "elite - dangerous") and str(window_class or "").casefold() == "frontierdevelopmentsappwinclass"


class WindowsGame:
    """Only public window/process identification; no memory reads or hooks."""
    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w
        self.c, self.w = c, w
        self.u = c.WinDLL("user32", use_last_error=True)
        self.k = c.WinDLL("kernel32", use_last_error=True)
        self.reason = "waiting_game"
        self.last_game_probe = ""
        self.probes = 0
        self.last_hwnd = self.last_pid = None
        self.u.GetForegroundWindow.restype = w.HWND
        self.u.IsWindow.argtypes = [w.HWND]
        self.u.IsWindowVisible.argtypes = [w.HWND]
        self.u.IsIconic.argtypes = [w.HWND]
        self.u.GetCursorPos.argtypes = [c.POINTER(w.POINT)]
        self.u.WindowFromPoint.argtypes = [w.POINT]
        self.u.WindowFromPoint.restype = w.HWND
        self.u.GetAsyncKeyState.argtypes = [c.c_int]
        self.u.GetAsyncKeyState.restype = c.c_short
        self.u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
        self.u.GetWindowTextW.restype = c.c_int
        self.u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
        self.u.GetClassNameW.restype = c.c_int
        self.u.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
        self.u.GetWindowThreadProcessId.restype = w.DWORD
        self.u.GetAncestor.argtypes = [w.HWND, w.UINT]
        self.u.GetAncestor.restype = w.HWND
        self.u.GetClientRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
        self.u.ClientToScreen.argtypes = [w.HWND, c.POINTER(w.POINT)]
        self.u.GetWindowLongW.argtypes = [w.HWND, c.c_int]
        self.u.GetWindowLongW.restype = c.c_long
        self.u.SetWindowLongW.argtypes = [w.HWND, c.c_int, c.c_long]
        self.u.SetWindowLongW.restype = c.c_long
        self.u.SetWindowPos.argtypes = [w.HWND, w.HWND, c.c_int, c.c_int,
                                        c.c_int, c.c_int, w.UINT]
        self.k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        self.k.OpenProcess.restype = w.HANDLE
        self.k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR,
                                                     c.POINTER(w.DWORD)]
        self.k.CloseHandle.argtypes = [w.HANDLE]

    def foreground(self):
        c, w, u, k = self.c, self.w, self.u, self.k
        self.reason = "waiting_game"
        self.probes += 1
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return None
        title_buf, class_buf = c.create_unicode_buffer(512), c.create_unicode_buffer(128)
        u.GetWindowTextW(hwnd, title_buf, len(title_buf))
        u.GetClassNameW(hwnd, class_buf, len(class_buf))
        title, window_class = title_buf.value, class_buf.value
        pid = w.DWORD()
        u.GetWindowThreadProcessId(hwnd, c.byref(pid))
        process = k.OpenProcess(0x1000, False, pid.value)
        executable = ""
        if process:
            try:
                buffer = c.create_unicode_buffer(1024)
                size = w.DWORD(len(buffer))
                if k.QueryFullProcessImageNameW(process, 0, buffer, c.byref(size)):
                    executable = os.path.basename(buffer.value)
            finally:
                k.CloseHandle(process)
        game_hint = ("elite" in title.casefold() or "elite" in executable.casefold()
                     or window_class.casefold() == "frontierdevelopmentsappwinclass")
        if game_hint:
            # Store only classification flags, not window titles/paths of other apps.
            self.last_game_probe = ("exe=" + ("known" if is_game_window(executable, "", "") else "other" if executable else "unavailable")
                                    + ", title=" + ("elite" if "elite" in title.casefold() else "other")
                                    + ", class=" + ("frontier" if window_class.casefold() == "frontierdevelopmentsappwinclass" else "other"))
        if not is_game_window(executable, title, window_class):
            if game_hint:
                self.reason = "game_unrecognized"
            elif not process:
                self.reason = "process_access"
            elif not executable:
                self.reason = "process_name"
            return None
        self.last_hwnd, self.last_pid = hwnd, pid.value
        return self._bounds(hwnd)

    def _bounds(self, hwnd):
        c, w, u = self.c, self.w, self.u
        rect, point = w.RECT(), w.POINT(0, 0)
        if not u.GetClientRect(hwnd, c.byref(rect)) or not u.ClientToScreen(hwnd, c.byref(point)):
            self.reason = "game_rect"
            return None
        if rect.right < 640 or rect.bottom < 480:
            self.reason = "game_size"
            return None
        self.reason = "game_detected"
        return point.x, point.y, rect.right, rect.bottom

    def settings_bounds(self, windows):
        """Keep HUD only for explicitly registered EDMC settings/control windows."""
        c, w, u = self.c, self.w, self.u
        hwnd = u.GetForegroundWindow()
        if not hwnd or not self.last_hwnd:
            return None
        owned = []
        for widget in windows:
            try:
                if widget.winfo_exists() and widget.winfo_viewable():
                    owned.append(u.GetAncestor(widget.winfo_toplevel().winfo_id(), 2))
            except Exception:
                continue
        if hwnd not in owned or not u.IsWindow(self.last_hwnd) or not u.IsWindowVisible(self.last_hwnd) or u.IsIconic(self.last_hwnd):
            return None
        pid = w.DWORD()
        u.GetWindowThreadProcessId(self.last_hwnd, c.byref(pid))
        if pid.value != self.last_pid:
            return None
        return self._bounds(self.last_hwnd)

    def copy_pointer(self, window):
        c, w, u = self.c, self.w, self.u
        down = bool(u.GetAsyncKeyState(1) & 0x8000)
        point = w.POINT()
        if not down or not u.GetCursorPos(c.byref(point)):
            return down, None
        hit = u.WindowFromPoint(point)
        wrapper = u.GetAncestor(window.winfo_id(), 2)
        if not hit or not wrapper or u.GetAncestor(hit, 2) != wrapper:
            return down, None
        return down, (point.x, point.y)

    def controls(self, bindings):
        # Only sampled while the recognized game is foreground. No hook or injection.
        down = lambda code: bool(self.u.GetAsyncKeyState(code) & 0x8000)
        return tuple(key_pressed(binding, down) for binding in bindings)

    def apply(self, window, interactive=False):
        # Realize Tk's native wrapper before inspecting or changing its styles.
        window.update_idletasks()
        child = window.winfo_id()
        hwnd = self.u.GetAncestor(child, 2)
        if not hwnd:
            raise OSError(self.c.get_last_error(), "overlay_wrapper")
        style = self.u.GetWindowLongW(hwnd, -20)
        # NOACTIVATE + LAYERED + TOOLWINDOW always; TRANSPARENT only outside
        # explicit Ctrl+Alt interaction. Never make the HUD the foreground window.
        mandatory = 0x08080080
        wanted = (style | mandatory) & ~0x40000
        wanted = (wanted & ~0x20) if interactive else (wanted | 0x20)
        if wanted != style:
            self.c.set_last_error(0)
            previous = self.u.SetWindowLongW(hwnd, -20, wanted)
            code = self.c.get_last_error()
            if not previous and code:
                raise OSError(code, "overlay_style")
        actual = self.u.GetWindowLongW(hwnd, -20)
        if (actual & mandatory != mandatory or actual & 0x40000
                or bool(actual & 0x20) == bool(interactive)):
            raise OSError(0, "overlay_style")
        return hwnd

    def position(self, hwnd, x, y):
        if not self.u.SetWindowPos(hwnd, -1, x, y, 0, 0, 0x0051):
            raise OSError(self.c.get_last_error(), "overlay_position")


class OverlayWindow:
    def __init__(self, parent, data):
        self.parent, self.data = parent, data
        self.window = self.timer = self.game = self.drawn = None
        self.english = False
        self.opacity, self.scale, self.offset = 0.82, 100, (24, 72)
        self.closed = False
        self.status = "waiting_game"
        self.last_game_status = ""
        self.last_error = ""
        self.phase = "init"
        self.ticks = 0
        self.pages = ManualPages()
        self.collapsed = False
        self.collapse_held = False
        self.interactive = False
        self.copied_until = 0.0
        self.copied_value = None
        self.supplier_sort = "near"
        self.sort_callback = None
        self.hotkey_names = ("F10", "F9", "off", "off")
        self.bindings = tuple(parse_hotkey(v) for v in self.hotkey_names)
        self.interaction_held = False
        self.page_count = 1
        self.settings_windows = []
        self.settings_mode = False
        self.settings_mouse_held = False
        self.copy_widgets = []
        self.source = "manual"
        if os.name == "nt":
            try:
                self.game = WindowsGame()
            except Exception as exc:
                self.status = "window_init_failed"
                self._record_error(exc)
        else:
            self.status = "unsupported_platform"

    def _record_error(self, exc):
        # Fixed stage, exception class and numeric code only; never raw text.
        code = getattr(exc, "winerror", None)
        if not isinstance(code, int):
            code = getattr(exc, "errno", None)
        self.last_error = self.phase + ": " + type(exc).__name__
        if isinstance(code, int):
            self.last_error += " (" + str(code) + ")"

    def toggle_collapsed(self):
        self.collapsed = not self.collapsed
        self.drawn = None

    def _click_toggle(self, event=None):
        if self.interactive:
            self.toggle_collapsed()
        return "break"

    def register_settings(self, widget):
        self.settings_windows = [w for w in self.settings_windows if w is not widget]
        self.settings_windows.append(widget)

    def _settings_click(self):
        down, point = self.game.copy_pointer(self.window)
        if down and not self.settings_mouse_held and point:
            x, y = point
            for widget, value in self.copy_widgets:
                if (widget.winfo_rootx() <= x < widget.winfo_rootx() + widget.winfo_width()
                        and widget.winfo_rooty() <= y < widget.winfo_rooty() + widget.winfo_height()):
                    self._copy_system(value)
                    break
        self.settings_mouse_held = down

    def _copy_system(self, system, event=None):
        if self.settings_mode and event is not None:
            return "break"
        if (self.interactive or self.settings_mode) and isinstance(system, str) and system:
            try:
                self.window.clipboard_clear()
                self.window.clipboard_append(system)
                if self.last_error.startswith("clipboard:"):
                    self.last_error = ""
                self.copied_until = time.monotonic() + 2.0
                self.copied_value = system
                self.drawn = None
            except Exception as exc:
                self.phase = "clipboard"
                self._record_error(exc)
        return "break"

    def configure_sort(self, value, callback=None):
        value = value if value in ("near", "far", "name") else "near"
        if value != self.supplier_sort:
            self.supplier_sort = value
            self.pages.index = 0
            self.drawn = None
        self.sort_callback = callback

    def _click_sort(self, event=None):
        if self.interactive:
            order = ("near", "far", "name")
            value = order[(order.index(self.supplier_sort) + 1) % len(order)]
            self.supplier_sort = value
            self.pages.index = 0
            self.drawn = None
            if self.sort_callback:
                self.sort_callback(value)
        return "break"

    def _click_page(self, delta, event=None):
        if self.interactive and not self.collapsed:
            self.pages.index = (self.pages.index + delta) % self.page_count
            self.drawn = None
        return "break"

    def configure_hotkeys(self, interaction, collapse, previous, following):
        self.hotkey_names = (interaction, collapse, previous, following)
        bindings = tuple(parse_hotkey(v) for v in self.hotkey_names)
        seen = set()
        self.bindings = tuple(None if b in seen else (seen.add(b) or b) for b in bindings)
        self.interactive = False
        self.interaction_held = False
        self.drawn = None

    def configure(self, english, opacity=82, scale=100, x=24, y=72):
        self.english = english
        self.opacity = min(95, max(40, opacity)) / 100
        self.scale = min(130, max(70, scale))
        self.offset = (min(1500, max(0, x)), min(1000, max(0, y)))
        self.drawn = None

    def start(self):
        if self.game and self.timer is None and not self.closed:
            self.timer = self.parent.after(45 if self.settings_mode else 200, self.tick)

    def hide(self):
        if self.window:
            self.window.withdraw()

    def stop(self):
        self.closed = True
        self.data.set_visible(False)
        if self.timer is not None:
            self.parent.after_cancel(self.timer)
            self.timer = None
        if self.window:
            self.window.destroy()
            self.window = None

    def tick(self):
        self.timer = None
        if self.closed:
            return
        self.ticks += 1
        try:
            self.render()
        except Exception as exc:
            self.status = "render_error"
            self.last_game_status = self.status
            self._record_error(exc)
            self.data.set_visible(False)
            try:
                self.hide()
            except Exception:
                pass
        finally:
            self.start()

    def render(self):
        self.phase = "foreground"
        game = self.game.foreground() if self.data.enabled else None
        self.settings_windows = [w for w in self.settings_windows if w.winfo_exists()]
        settings = self.game.settings_bounds(self.settings_windows) if self.data.enabled and not game and self.settings_windows else None
        was_settings = self.settings_mode
        self.settings_mode = bool(settings)
        if self.settings_mode != was_settings:
            self.interactive = False
            self.interaction_held = False
            self.settings_mouse_held = True
            self.drawn = None
        game = game or settings
        target, site, offers = self.data.snapshot()
        self.data.set_visible(bool(game and target))
        if not game or not target:
            self.status = ("disabled" if not self.data.enabled else
                           "waiting_target" if game else self.game.reason)
            if game or self.status not in ("waiting_game", "disabled"):
                self.last_game_status = self.status
            self.pages.held = False
            self.collapse_held = False
            self.interaction_held = False
            self.interactive = False
            self.hide()
            return
        self.phase = "data"
        self.data.poll()
        x, y, width, height = game
        rows = shortages(site)
        font_size = max(8, round(10 * self.scale / 100))
        capacity = min(16, max(3, (height - 180) // (font_size * 3)))
        pages = grouped_pages(rows, offers, capacity, sort=self.supplier_sort)
        page_count = len(pages)
        self.page_count = page_count
        interaction_key, collapse_key, previous, following = ((False, False, False, False)
            if self.settings_mode else self.game.controls(self.bindings))
        if interaction_key and not self.interaction_held:
            self.interactive = not self.interactive
        self.interaction_held = interaction_key
        if collapse_key and not self.collapse_held:
            self.toggle_collapsed()
        self.collapse_held = collapse_key
        page = self.pages.choose(target, page_count, previous and not self.collapsed,
                                 following and not self.collapsed)
        subset = pages[page]
        cargo_capacity, inventory = self.data.cargo_snapshot()
        aboard, held, trips = cargo_summary(rows, cargo_capacity, inventory)
        copied = time.monotonic() < self.copied_until
        display = (target, site, subset if not self.collapsed else None, page, page_count,
                   self.english, self.opacity, self.scale, width, self.collapsed,
                   self.copied_value if copied else None, self.interactive, cargo_capacity, inventory,
                   self.supplier_sort, self.settings_mode, self.source, int(time.time() // 60))
        self.phase = "tk_create"
        import tkinter as tk
        if not self.window:
            self.window = tk.Toplevel(self.parent)
            self.window.withdraw()
            self.window.overrideredirect(True)
            self.drawn = None
        w = self.window
        self.phase = "tk_draw"
        if self.drawn != display:
            w.attributes("-alpha", self.opacity)
            w.attributes("-topmost", True)
            w.configure(bg="#101b25", padx=10, pady=8)
            self.copy_widgets = []
            for child in w.winfo_children():
                child.destroy()
            bg, fg, gold, green = "#101b25", "#dce8ee", "#e2bb86", "#81cdb0"
            en = self.english
            def cell(text, row, col, color=fg, span=1, bold=False, align="w", wrap=0, action=None):
                item = tk.Label(w, text=text, bg=bg, fg=color, justify="left",
                         font=("Segoe UI", font_size, "bold" if bold else "normal"),
                         wraplength=wrap, anchor=align)
                item.grid(row=row, column=col, columnspan=span, sticky="ew", padx=5, pady=1)
                if action:
                    item.configure(cursor="hand2")
                    item.bind("<Button-1>", action)
                return item
            def copy_part(parent, text, value, bold=False):
                # Intrinsic-width label with its adjacent vector icon (3 px gap).
                group = tk.Frame(parent, bg=bg)
                group.pack(side="left", anchor="w")
                action = lambda event: self._copy_system(value, event)
                item = tk.Label(group, text=text, bg=bg, fg=green, anchor="w",
                                font=("Segoe UI", font_size, "bold" if bold else "normal"),
                                cursor="hand2", padx=0, pady=0)
                item.pack(side="left")
                item.bind("<Button-1>", action)
                size = max(11, round(font_size * 1.35))
                icon = tk.Canvas(group, width=size, height=size, bg=bg,
                                 highlightthickness=0, bd=0, cursor="hand2")
                icon.pack(side="left", padx=(3, 0))
                if copied and self.copied_value == value:
                    icon.create_line(size*.15, size*.52, size*.40, size*.78,
                                     size*.88, size*.20, fill=green, width=2)
                else:
                    icon.create_rectangle(size*.12, size*.10, size*.68, size*.68,
                                          outline=green, width=1)
                    icon.create_rectangle(size*.34, size*.32, size*.90, size*.90,
                                          outline=green, fill=bg, width=1)
                icon.bind("<Button-1>", action)
                self.copy_widgets.extend(((item, value), (icon, value)))
            def copy_row(row):
                line = tk.Frame(w, bg=bg)
                line.grid(row=row, column=0, columnspan=5, sticky="w", padx=5, pady=1)
                return line
            def plain_part(parent, text, color=fg):
                tk.Label(parent, text=text, bg=bg, fg=color, padx=0, pady=0,
                         font=("Segoe UI", font_size)).pack(side="left")
            source_label = {"personal": (" · PERSONAL" if en else " · ЛИЧНАЯ"), "fleet": (" · FLEET" if en else " · ШТАБ")}.get(self.source, "")
            cell("BSGW // COLONIZATION" + source_label, 0, 0, gold, 4, True)
            control = ("[+]" if self.collapsed else "[−]")
            cell(control, 0, 4, green, bold=True, align="e", action=self._click_toggle)
            cell((site["name"] if site else
                  ("Waiting for depot data" if en else "Ожидаем данные стройки")),
                 1, 0, gold, 5, True, wrap=min(620, width - 80))
            info = copy_row(2)
            copy_part(info, target[0], target[0])
            plain_part(info, "  ·  ")
            copy_part(info, "ID: " + target[1], target[1])
            if site:
                plain_part(info, "  ·  " + age_text(site["observed"], en))
            if site:
                required = sum(q[0] for q in site["rows"].values())
                provided = sum(q[1] for q in site["rows"].values())
                percent = int(provided * 100 / required) if required else 0
                total = sum(v for _, v in rows)
                summary = (f"{percent}% · Remaining {total:,} t" if en else
                           f"{percent}% · Осталось {total:,} т").replace(",", " ")
                if site["status"] == "completed":
                    summary = "Construction complete" if en else "Стройка завершена"
                elif site["status"] == "failed":
                    summary = "Construction failed" if en else "Стройка отменена"
                cell(summary, 3, 0, gold, 5, True)
            cargo = f"{aboard if aboard is not None else chr(8212)}/{cargo_capacity if cargo_capacity is not None else chr(8212)}"
            cargo_line = ("Hold " if en else "Трюм ") + cargo + (" t" if en else " т")
            if aboard is not None and cargo_capacity is not None and aboard <= cargo_capacity:
                cargo_line += (" · free " if en else " · свободно ") + str(cargo_capacity - aboard)
            if trips is not None and site and site["status"] == "active":
                cargo_line += (" · min. trips " if en else " · мин. рейсов ") + str(trips)
            cell(cargo_line, 4, 0, green, 5, True)
            if held is not None and not self.collapsed and site and site["status"] == "active":
                cell(("Required cargo aboard: " if en else "Для стройки в трюме: ") + str(held) + (" t" if en else " т"), 5, 0, fg, 5)
            if subset and not self.collapsed:
                headings = ("Commodity", "Need t", "Aboard t", "Stock t", "Age") if en else (
                            "Товар", "Нужно, т", "В трюме", "Запас, т", "Возраст")
                for col, heading in enumerate(headings):
                    cell(heading, 6, col, gold, bold=True)
                index = 7
                for group, entries in subset:
                    if group:
                        system, station, _ = group
                        line = copy_row(index)
                        plain_part(line, station + " · ", gold)
                        copy_part(line, system, system, True)
                        plain_part(line, "  ·  " + distance_text(entries[0][2], en))
                    else:
                        cell("No fresh offers" if en else "Нет свежих предложений", index, 0, gold, 5, True)
                    index += 1
                    for key, need, offer in entries:
                        cell(label(key, en), index, 0, wrap=min(210, width // 4))
                        cell(f"{need:,}".replace(",", " "), index, 1, gold, align="e")
                        owned = None if inventory is None else inventory.get(re.sub(r"[^a-z0-9]", "", key), 0)
                        cell("—" if owned is None else str(owned), index, 2, green if owned else fg, align="e")
                        if offer:
                            cell(f"{offer['volume']:,}".replace(",", " "), index, 3, green, align="e")
                            cell(offer["source"] + " " + age_text(offer["observed"], en), index, 4)
                        else:
                            cell("—", index, 3, align="e")
                            cell("—", index, 4)
                        index += 1
                footer = f"Page {page + 1}/{page_count}" if en else f"Стр. {page + 1}/{page_count}"
                sort_text = ({"near":"Distance ↑","far":"Distance ↓","name":"Name A–Z"} if en else {"near":"Ближе ↑","far":"Дальше ↓","name":"По названию"})[self.supplier_sort]
                cell("["+sort_text+"]", index, 0, green, 5, True, action=self._click_sort)
                index += 1
                if page_count > 1:
                    cell("[◀]", index, 0, green, bold=True, action=lambda event: self._click_page(-1, event))
                    cell(footer, index, 1, fg, 3, align="center")
                    cell("[▶]", index, 4, green, bold=True, align="e", action=lambda event: self._click_page(1, event))
                else:
                    cell(footer, index, 0, fg, 5)
            hint = ("Copied" if en else "Скопировано") if copied else ((("HUD active · " if en else "HUD активен · ") if self.interactive else "") + self.hotkey_names[0] + (" mouse · " if en else " мышь · ") + self.hotkey_names[1] + (" collapse" if en else " свернуть"))
            if self.settings_mode and not copied:
                hint = "Copy system / MarketID" if en else "Копирование в настройки EDMC"
            cell(hint, index+1 if subset and not self.collapsed else 5, 0, green if copied or self.interactive or self.settings_mode else fg, 5)
            w.update_idletasks()
            self.drawn = display
        self.phase = "native_style"
        hwnd = self.game.apply(w, self.interactive or self.settings_mode)
        if w.state() == "withdrawn":
            self.phase = "tk_show"
            w.deiconify()
            self.phase = "native_style"
            hwnd = self.game.apply(w, self.interactive or self.settings_mode)
        left = x + min(self.offset[0], max(0, width - w.winfo_reqwidth()))
        top = y + min(self.offset[1], max(0, height - w.winfo_reqheight()))
        self.phase = "native_position"
        self.game.position(hwnd, left, top)
        if self.settings_mode:
            self._settings_click()
        self.status = "visible" if site else "waiting_data"
        self.last_game_status = self.status
        if not self.last_error.startswith("clipboard:"):
            self.last_error = ""
