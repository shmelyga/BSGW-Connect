"""BSGW Connect 0.1.1 alpha: voluntary colonisation telemetry for EDMC.

Install the entire BSGWConnect folder in EDMC's third-party plugin directory.
EDMC's built-in EDDN exporter remains the sole EDDN sender.
"""

from __future__ import annotations

from pathlib import Path
import os
import re
import tkinter as tk
import queue
import json
import threading
import time
import webbrowser

import myNotebook as nb
from config import config

from .client import JournalQueue, journal_payload
from .hud_data import HudData, display_site_name
from .hud_settings import preferences as hud_preferences, open_settings as open_hud_settings, COLLAPSED as HUD_COLLAPSED, font_preference, VIEW as HUD_VIEW, view_preferences
from .overlay import OverlayData, OverlayWindow, target_key, fetch_connect_targets, sync_cooperative, fetch_cooperative_cargo, connect_request, find_joinable_sites, change_participation
from .station_client import StationQueue, StationTracker, from_capi, from_market_file
from .carrier_client import CarrierQueue,CarrierTracker,market_packet
from .carrier_backfill import CarrierBackfill
from .overlay import connect_request, parse_hotkey
from .updater import ManualUpdateChecker, DOWNLOAD_PAGE
from .powerplay_lane import Lane, bound_key
from .planetary import Navigator
from uuid import uuid4

_planet = _nav_dialog = None


VERSION = "0.1.1-alpha.30"
_PP_SHARE = "BSGWConnectPowerPlaySharing"
_PP_INSTALL = "BSGWConnectPowerPlayInstallation"
_PP_OWNER = "BSGWConnectPowerPlayKeyDigest"
_pp_lane = None
_module_window = None
_pp_window = None

_carrier_queue=None
_carrier_tracker=CarrierTracker()
_carrier_var=None
_carrier_due=0
_CARRIERS="BSGWConnectCarrierSync"
_CONTROL = None
_SOURCE = "BSGWConnectOverlaySource"
_SYNC = "BSGWConnectSharedTarget"
_SHARE = "BSGWConnectShareCargo"
_PRESENCE = "BSGWConnectSharePresence"
_NAVIGATION = "BSGWConnectShareNavigation"
_navigation_busy=False
_navigation_due=0
_navigation_previous=None
_navigation_sent=None
_navigation_results=queue.Queue()
_presence_busy = False
_presence_due = 0
_presence_previous = None
_presence_result = queue.Queue()
_presence_status = ""
_sync_state = None
_sync_token = None
_sync_busy = False
_sync_command = None
_sync_sent = None
_sync_due = 0
_sync_generation = 0
_sync_status = ""
_sync_timer = None
_sync_parent = None
_sync_results = queue.Queue()
_live_seen = False
_ENABLED = "BSGWConnectColonisationEnabled"
_PAUSED = "BSGWConnectColonisationPaused"
_module_var = None
_updater = None
_TOKEN = "BSGWConnectPilotToken"
_ENGLISH = "BSGWConnectEnglishUI"
_queue = None
_enabled_var = None
_english_var = None
_token_var = None
_status_label = None
_station_queue = None
_station_tracker = StationTracker()
_station_var = None
_sharing = None
_market_file_var = None
_STATIONS = "BSGWConnectStationMarketsEnabled"
_MARKET_FILE = "BSGWConnectMarketFile"


def _market_file():
    return config.get_str(_MARKET_FILE) or str(Path.home() / "Saved Games" / "Frontier Developments" / "Elite Dangerous" / "Market.json")
_overlay_data = None
_hud_data = None
_overlay_window = None
_overlay_vars = {}
_OVERLAY = 'BSGWConnectOverlay'
_OVERLAY_FIELDS = {'system': '', 'market': '', 'pad': 'auto', 'opacity': '82',
                   'scale': '100', 'x': '24', 'y': '72', 'interact': 'F10', 'collapse': 'F9', 'prev': 'off', 'next': 'off', 'sort': 'near'}


def _overlay_option(key):
    return config.get_str(_OVERLAY + key) or _OVERLAY_FIELDS[key]


def _module_paused():
    # Missing key migrates existing installations without changing their opt-ins.
    return bool(config.get_int(_PAUSED))


def _persist_hud_setting(key,value):
    if key=='collapsed':config.set(HUD_COLLAPSED,int(bool(value)))
    elif key=='view':
        config.set(HUD_VIEW,json.dumps(value))
        for name in ('x','y'):config.set(_OVERLAY+name,str(value['geometry'][name]))
    elif key in ('scale','opacity','sort'):config.set(_OVERLAY+key,str(value))


def _configure_overlay():
    if _overlay_data is None:
        return
    target = target_key(_overlay_option('system'), _overlay_option('market'))
    enabled=not _module_paused() and bool(config.get_int(_OVERLAY))
    if config.get_int(_SYNC):
        active=_sync_state["key"] if _sync_state and _sync_token==(config.get_str(_TOKEN) or "") and _sync_state["status"]=="active" else None
        _overlay_data.configure_server(enabled,active,_overlay_data.effective_pad(_overlay_option('pad')))
    else:
        _overlay_data.configure(enabled,target,_overlay_data.effective_pad(_overlay_option('pad')))
    if _hud_data is not None:
        state=_sync_state if _sync_token==(config.get_str(_TOKEN) or "") else None
        expected=(state['accountId'],state['revision'],state['key']) if state else None
        _hud_data.configure(enabled,bool(config.get_int(_SYNC)),config.get_str(_TOKEN) or "",_overlay_option('pad'),hud_preferences(config),expected)
    if _overlay_window is not None:
        _overlay_window.hud=_hud_data
        _overlay_window.hud_persist=_persist_hud_setting
        _overlay_window.hud_settings=lambda section='supply':_open_control(_overlay_window.parent,section)
        values = []
        for key in ('opacity', 'scale', 'x', 'y'):
            try:
                values.append(int(_overlay_option(key)))
            except ValueError:
                values.append(int(_OVERLAY_FIELDS[key]))
        _overlay_window.configure(_english(), *values)
        _overlay_window.configure_font(font_preference(config))
        _overlay_window.configure_hotkeys(*(_overlay_option(k) for k in ("interact", "collapse", "prev", "next")))
        _overlay_window.configure_sort(_overlay_option("sort"), _save_overlay_sort)
        _overlay_window.update_view(persist=False,**view_preferences(config))
        _overlay_window.source = "server" if config.get_int(_SYNC) else config.get_str(_SOURCE) or "manual"


def _presence_tick(token):
    global _presence_busy,_presence_due,_presence_previous,_presence_status
    enabled=bool(config.get_int(_PRESENCE)) and not _module_paused() and token.startswith("bsgwc_")
    try:
        while True:
            used,sharing,ok=_presence_result.get_nowait()
            _presence_busy=False
            if sharing:
                _presence_previous=used if ok else _presence_previous
            elif ok and _presence_previous==used:
                _presence_previous=None
            if used==token:
                _presence_status=_label("Связь подтверждена","Connection confirmed") if sharing and ok else ""
            if used!=token or sharing!=enabled:
                _presence_due=0
    except queue.Empty:
        pass
    if _presence_busy:
        return
    if _presence_previous and (_presence_previous!=token or not enabled):
        # Best effort withdrawal; expired reports disappear automatically if unavailable.
        used,sharing=_presence_previous,False
    elif enabled and time.monotonic()>=_presence_due:
        used,sharing=token,True
    else:
        return
    if not sharing and time.monotonic()<_presence_due:
        return
    _presence_busy=True
    _presence_due=time.monotonic()+30
    def worker():
        try:
            result=connect_request(used,"presence",{"sharing":sharing})
            ok=isinstance(result,dict) and result.get("ok") is True
        except Exception:
            ok=False
        _presence_result.put((used,sharing,ok))
    threading.Thread(target=worker,daemon=True,name="BSGW connection heartbeat").start()


def _navigation_tick(token):
    # Event-driven scalar frames share the existing tick; no new heartbeat/timer.
    global _navigation_busy,_navigation_due,_navigation_previous,_navigation_sent
    enabled=bool(config.get_int(_NAVIGATION)) and bool(token) and _live_seen and not _module_paused()
    try:
        while True:
            used,signature,sharing,ok=_navigation_results.get_nowait();_navigation_busy=False
            if ok:
                if sharing:_navigation_previous=used;_navigation_sent=(used,signature)
                elif _navigation_previous==used:_navigation_previous=None;_navigation_sent=None
            if used!=token or sharing!=enabled:_navigation_due=0
    except queue.Empty:pass
    if _navigation_busy or time.monotonic()<_navigation_due:return
    if _navigation_previous and (_navigation_previous!=token or not enabled):
        used=_navigation_previous;frame={'sharing':False,'shipId':0,'observedAt':0,'fields':{}};signature='clear'
    elif enabled:
        frame=_overlay_data.navigation_snapshot() if _overlay_data else None
        if not frame:return
        signature=json.dumps(frame,sort_keys=True,separators=(',',':'));used=token
        if _navigation_sent==(used,signature):return
    else:return
    if frame['sharing']:_navigation_previous=used # withdraw even if acknowledgement is lost
    _navigation_busy=True;_navigation_due=time.monotonic()+30
    def worker():
        try:
            result=connect_request(used,'navigation',frame);ok=isinstance(result,dict) and result.get('ok') is True
        except Exception as e:ok=not frame['sharing'] and getattr(e,'code',None) in (401,403)
        _navigation_results.put((used,signature,frame['sharing'],ok))
    threading.Thread(target=worker,daemon=True,name='BSGW own ship observations').start()


def _sync_tick():
    # Tk thread owns configuration and widget changes. Network workers return results.
    global _sync_state,_sync_token,_sync_busy,_sync_command,_sync_sent,_sync_due,_sync_generation,_sync_status,_sync_timer
    token=config.get_str(_TOKEN) or ""
    if _planet and _planet.owner and _pp_lane:
        # Only read the already authenticated reply. No navigation upload or extra poll.
        if (token and _pp_lane.enabled and not _pp_lane.paused and _pp_lane.consent_token==token
                and getattr(_pp_lane,"cmdr",None)==_planet.cmdr):
            _planet.operation(_pp_lane.operation)
    _presence_tick(token)
    _navigation_tick(token)
    global _carrier_due
    if _carrier_queue is not None and _carrier_queue.enabled and not _module_paused() and time.time()>=_carrier_due:
        _carrier_due=time.time()+30
        def carrier_context():
            try:
                _carrier_tracker.set_context(connect_request(token,'carriers'))
            except Exception:pass
            return None
        _carrier_queue.submit(carrier_context)
    enabled=bool(config.get_int(_SYNC)) and not _module_paused() and bool(token)
    if _sync_token!=token or not enabled:
        if _sync_state is not None or _sync_token!=token or _sync_command is not None:
            _sync_generation+=1
            _sync_state=None
            _sync_command=None
            _sync_sent=None
            _sync_due=0
            _sync_token=token
            _configure_overlay()
    try:
        while True:
            generation, result=_sync_results.get_nowait()
            _sync_busy=False
            if generation!=_sync_generation or not enabled:
                continue
            if result is None:
                _sync_status=_label("Нет связи с сервером","Server unavailable")
                _sync_state=None
            else:
                _sync_state,_sync_sent,status,report=result
                _sync_status=_label("Цель изменилась на сервере; повторите выбор","Target changed on server; select again") if status=="conflict" else _label("Синхронизировано","Synced")
            _configure_overlay()
            if _overlay_data is not None:
                _overlay_data.set_cooperative_report(report if result is not None else None)
                if _sync_state is not None:
                    _overlay_data.set_supplier_locks(_sync_state.get("locks"))
    except queue.Empty:
        pass
    if enabled and not _sync_busy and (_sync_command is not None or time.monotonic()>=_sync_due):
        _sync_busy=True
        _sync_due=time.monotonic()+30
        command=_sync_command
        _sync_command=None
        cargo,observed,capacity,pad=_overlay_data.cooperative_ship_snapshot() if _overlay_data and _live_seen else (None,0,None,None)
        sharing=bool(config.get_int(_SHARE)) and _live_seen
        args=(token,_sync_state,command,sharing,cargo,observed,_sync_sent)
        generation=_sync_generation
        def worker():
            try:
                state,sent,status=sync_cooperative(*args,capacity=capacity,pad=pad)
                try:
                    report=fetch_cooperative_cargo(token,state)
                except Exception:
                    report=None
                result=(state,sent,status,report)
            except Exception:
                result=None
            _sync_results.put((generation,result))
        threading.Thread(target=worker,daemon=True,name="BSGW shared target").start()
    if _sync_parent is not None:
        _sync_timer=_sync_parent.after(1000,_sync_tick)


def _save_overlay_sort(value):
    config.set(_OVERLAY + "sort", value)
    if "sort" in _overlay_vars:
        _overlay_vars["sort"].set(value)


def _plain_frame(parent):
    """Unlike nb.Frame, this frame does not pre-grid a spacer child."""
    from tkinter import ttk
    style = parent.cget("style") or "TFrame"
    return ttk.Frame(parent, style=style)


def _main_update_button(frame):
    """One shared checker, UI-only polling; no HTTP on the Tk thread."""
    timer=None
    def click():
        if _updater is None:return
        state,_=_updater.snapshot()
        if state=='available':webbrowser.open(DOWNLOAD_PAGE)
        else:_updater.check()
        refresh()
    button=tk.Button(frame,text=_label('Проверить обновления','Check for updates'),command=click)
    button.grid(row=0,column=2,sticky='w',padx=(4,0),pady=2)
    def refresh():
        nonlocal timer
        if timer is not None:
            try:frame.after_cancel(timer)
            except tk.TclError:pass
            timer=None
        if _updater is None or not frame.winfo_exists():return
        state,_=_updater.snapshot()
        labels={'working':('Проверка…','Checking…'),'available':('Скачать обновление','Download update'),'current':('Актуально · проверить','Current · check'),'ahead':('Новее релиза · проверить','Ahead · check'),'idle':('Проверить обновления','Check for updates')}
        button.configure(text=_label(*labels.get(state,('Ошибка · повторить','Error · retry'))),state='disabled' if state=='working' else 'normal')
        timer=frame.after(250,refresh)
    def destroy(event):
        nonlocal timer
        if event.widget is frame and timer is not None:
            try:frame.after_cancel(timer)
            except tk.TclError:pass
            timer=None
    frame.bind('<Destroy>',destroy,add='+');refresh()
    return button


def plugin_app(parent):
    global _overlay_window,_sync_parent,_sync_timer
    if _overlay_data is not None:
        _overlay_window = OverlayWindow(parent.winfo_toplevel(), _overlay_data)
        _overlay_window.navigator=_planet
        _overlay_window.nav_edit=lambda: _open_navigation(parent)
        _overlay_window.nav_cancel=lambda: _cancel_navigation(parent)
        _overlay_window.rhino_ready=lambda: bool(_pp_lane and _pp_lane.surface_available())
        _overlay_window.rhino_mark=lambda: _mark(parent)
        _overlay_window.collapsed=bool(config.get_int(HUD_COLLAPSED))
        _configure_overlay()
        _overlay_window.start()
        _sync_parent=parent.winfo_toplevel()
        _sync_timer=_sync_parent.after(1000,_sync_tick)
    # EDMC themes the classic Tk widgets returned by plugin_app automatically.
    # myNotebook widgets are intended for the light preferences notebook.
    frame = tk.Frame(parent)
    tk.Button(frame, text="BSGW Connect", command=lambda: _open_modules(parent.winfo_toplevel())).grid(row=0, column=0, sticky="w", padx=4, pady=2)
    tk.Label(frame, text="v" + VERSION).grid(row=0, column=1, sticky="w", padx=(2, 4), pady=2)
    _main_update_button(frame)
    from .modules import apply_fonts
    apply_fonts(frame)
    return frame


def _powerplay_status():
    if _pp_lane is None:
        return _label("PowerPlay недоступен. Проверьте диагностику EDMC.", "PowerPlay unavailable. Check EDMC diagnostics.")
    state = _pp_lane.journal.snapshot()
    details = _pp_lane.diagnostics()
    consent = {"withdrawal_pending": "Ожидает отзыва", "confirmed": "Подтверждено",
               "confirmation_pending": "Ожидает подтверждения", "disabled": "Выключено"}[details["consent"]]
    return ("Очередь PowerPlay: " + str(state["queued"]) + " · " + state["status"] +
            "\nСогласие: " + consent +
            ("\nШрифт модулей: " + getattr(_module_window,"_bsgw_module_font_family", "—") if _module_window else "") +
            ("\nОперация: " + (details["operation"].get("label") or details["operation"].get("toolId", "—")) if details.get("operation") else "") +
            ("\nДля завершения отзыва нужен прежний ключ" if details["withdrawalsNeedPreviousKey"] else "") +
            ("\n" + details["error"] if details["error"] else ""))




def _powerplay_allowed(token):
    return bool(token and config.get_int(_PP_SHARE) and config.get_str(_PP_OWNER) == bound_key(token))


class _SharingDraft:
    """EDMC settings remain local until Apply. Only explicit choices can add a scope."""

    def __init__(self, token, depots, stations):
        self.token, self.depots, self.stations = token, depots, stations
        self.power = tk.IntVar(value=int(_powerplay_allowed(token.get().strip())))
        self.all = tk.IntVar(value=0)
        self.flags = (depots, stations, self.power)
        self.owner = bound_key(token.get().strip())
        self.saved_choice = self.power.get()
        self.token.trace_add("write", self.key_changed)
        for flag in self.flags:
            flag.trace_add("write", self.sync)
        self.sync()

    def sync(self, *args):
        self.all.set(int(all(flag.get() for flag in self.flags)))

    def key_changed(self, *args):
        token = self.token.get().strip()
        owner = bound_key(token)
        if owner != self.owner:
            # Undoing a typo must not revoke the current owner's pending choice.
            saved = bound_key(config.get_str(_TOKEN) or "")
            if self.owner == saved:
                self.saved_choice = self.power.get()
            self.owner = owner
            self.power.set(self.saved_choice if owner == saved else 0)

    def toggle(self):
        value = self.all.get()
        if value and (_pp_lane is None or not self.token.get().strip()):
            self.sync()
            return
        for flag in self.flags:
            flag.set(value)

    def clear(self):
        for flag in self.flags:
            flag.set(0)

    def summary(self):
        count = sum(bool(flag.get()) for flag in self.flags)
        state = (_label("Выключено", "Off") if not count else
                 _label("Выбрано всё", "All selected") if count == 3 else
                 _label("Частично", "Partial") + f" ({count}/3)")
        if not self.token.get().strip():
            return state + _label(" · Для PowerPlay сначала введите ключ", " · Enter a key first for PowerPlay")
        if _pp_lane is None:
            return state + _label(" · PowerPlay недоступен", " · PowerPlay unavailable")
        if self.token.get().strip() != (config.get_str(_TOKEN) or ""):
            return state + _label(" · Новый ключ ещё не применён", " · New key not applied yet")
        if _module_paused():
            return state + _label(" · Передача на паузе", " · Uploads paused")
        status = _pp_lane.diagnostics()["consent"]
        if status == "withdrawal_pending":
            return state + _label(" · Ожидается отзыв PowerPlay", " · PowerPlay withdrawal pending")
        queues = [q.snapshot()["status"] for q in (_queue, _station_queue, _pp_lane.journal) if q]
        if "unauthorized" in queues:
            return state + _label(" · Сервер отклонил ключ", " · Server rejected the key")
        if "network_error" in queues:
            return state + _label(" · Ошибка сети, будет повтор", " · Network error, will retry")
        if status == "confirmation_pending":
            return state + _label(" · Ожидается ответ PowerPlay", " · PowerPlay confirmation pending")
        if status == "confirmed":
            return state + _label(" · Сервер подтвердил согласие PowerPlay", " · PowerPlay consent confirmed")
        if "accepted" in queues:
            return state + _label(" · Сервер принял событие", " · Event accepted by server")
        if "sending" in queues or "queued" in queues:
            return state + _label(" · Есть события в очереди", " · Events queued")
        return state + _label(" · Ожидание событий" if "ready" in queues else " · Передача выключена",
                              " · Waiting for events" if "ready" in queues else " · Uploads off")


def _configure_powerplay():
    if _pp_lane is None:
        return
    token = config.get_str(_TOKEN) or ""
    enabled = _powerplay_allowed(token)
    _pp_lane.configure(enabled, token, paused=_module_paused())
    try:
        from monitor import monitor
        state=monitor.state
        _pp_lane.source_hint(monitor.logfile,monitor.is_live_galaxy(),state.get('GameVersion'),state.get('GameBuild'),state.get('SystemAddress'),state.get('MarketID'))
    except (ImportError,AttributeError,TypeError):pass


def _set_powerplay(enabled):
    token = config.get_str(_TOKEN) or ""
    if enabled and token and _pp_lane is not None:
        config.set(_PP_INSTALL, _pp_lane.installation)
    config.set(_PP_SHARE, int(bool(enabled and token)))
    config.set(_PP_OWNER, bound_key(token) if enabled and token else "")
    _configure_powerplay()


def _open_powerplay(parent):
    global _pp_window
    from .modules import powerplay_settings
    if _pp_window is not None and _pp_window.winfo_exists():
        _pp_window.deiconify()
        _pp_window.lift()
        return _pp_window
    owner = config.get_str(_TOKEN) or ""
    def change(enabled):
        if owner == (config.get_str(_TOKEN) or "") and (not enabled or (owner and _pp_lane is not None)):
            _set_powerplay(enabled)
            if _sharing is not None:
                _sharing.saved_choice = int(_powerplay_allowed(owner))
                if _sharing.token.get().strip() == owner:
                    _sharing.power.set(_sharing.saved_choice)
    _pp_window = powerplay_settings(parent, _powerplay_allowed(owner), change,
                                     _powerplay_status, bool(config.get_int(_ENGLISH)),lambda:_mark(parent),
                                     available=bool(owner and _pp_lane is not None))
    return _pp_window


def _bind_navigation_owner(cmdr, token):
    global _nav_dialog
    previous = _planet.owner
    _planet.bind(cmdr,token)
    if previous != _planet.owner:
        if _overlay_window:
            _overlay_window.show_supply=False
            _overlay_window.drawn=None
        if _nav_dialog is not None:
            try:
                if _nav_dialog.winfo_exists():
                    _nav_dialog.destroy()
            except tk.TclError:
                pass  # The EDMC root may already have been destroyed at shutdown.
            _nav_dialog=None


def _open_navigation(parent):
    global _nav_dialog
    from .modules import navigation_dialog
    if _nav_dialog is not None and _nav_dialog.winfo_exists():
        _nav_dialog.deiconify()
        _nav_dialog.lift()
        return _nav_dialog
    _nav_dialog=navigation_dialog(parent,_planet,_overlay_window)
    return _nav_dialog


def _cancel_navigation(parent):
    from tkinter import messagebox
    if _planet and _planet.goal:
        try:
            _planet.select(None)
        except (ValueError,OSError) as exc:
            messagebox.showwarning("Навигация",str(exc),parent=parent)


def _open_modules(parent):
    global _module_window
    from .modules import launcher
    if _module_window is not None and _module_window.winfo_exists():
        _module_window.deiconify()
        _module_window.lift()
        return _module_window
    _module_window = launcher(parent, {"navigation": lambda: _open_navigation(parent),
                                      "colonization": lambda: _open_control(parent),
                                      "powerplay": lambda: _open_powerplay(parent),
                                      "diagnostics": lambda: _open_control(parent, "diagnostics")},
                              VERSION, bool(config.get_int(_ENGLISH)))
    return _module_window


def _open_control(parent,section="supply"):
    from tkinter import ttk
    global _CONTROL
    if _CONTROL is not None and _CONTROL.winfo_exists():
        _CONTROL.deiconify()
        _CONTROL.lift()
        _CONTROL._bsgw_select(section)
        return _CONTROL
    from .hud_control import shell,Panels
    control=shell(parent,_overlay_window,config,VERSION)
    window=control.window;_CONTROL=window;ttk=control.widgets
    frame=ttk.Frame(control.supply)
    frame.grid(row=0,column=0,sticky='ew')
    control.supply.columnconfigure(0,weight=1)
    panels=Panels(control,_overlay_window,_hud_data,config,_configure_overlay,lambda:not _module_paused())
    window._bsgw_panels=panels
    control.select(section)
    frame.columnconfigure(0, weight=1)
    if _overlay_window:
        _overlay_window.register_settings(window)
    enabled = tk.BooleanVar(window,value=bool(config.get_int(_OVERLAY)))
    shared = tk.BooleanVar(window,value=bool(config.get_int(_SYNC)))
    share_cargo = tk.BooleanVar(window,value=bool(config.get_int(_SHARE)))
    share_navigation=tk.BooleanVar(window,value=bool(config.get_int(_NAVIGATION)))
    presence = tk.BooleanVar(window,value=bool(config.get_int(_PRESENCE)))
    advanced = tk.BooleanVar(window,value=False)
    system = tk.StringVar(window,value=_overlay_option("system"))
    market = tk.StringVar(window,value=_overlay_option("market"))
    selection = tk.StringVar(window)
    message = tk.StringVar(window)
    active = tk.StringVar(window,value="—")
    results = queue.Queue()
    choices = []
    list_token = None
    busy = False
    timers = {}
    last_refresh = 0
    participation_busy = False
    join_rows = []
    join_system = tk.StringVar(window)
    join_selection = tk.StringVar(window)
    join_open = tk.BooleanVar(window,value=False)

    def later(name, delay, callback):
        timers[name] = window.after(delay, callback)

    def cancel_timers(event=None):
        if event is not None and event.widget is not window:
            return
        for timer in timers.values():
            try:
                window.after_cancel(timer)
            except tk.TclError:
                pass
        timers.clear()

    def close():
        cancel_timers()
        window.destroy()

    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Destroy>", cancel_timers, add="+")

    def chosen():
        idx = picker.current()
        return choices[idx][0] if 0 <= idx < len(choices) else None

    def same(a,b):
        return bool(a and b and a[0].casefold()==b[0].casefold() and a[1]==b[1])

    def populate(rows, preserve=None):
        choices[:] = sorted(rows,key=lambda p:(p[0][0].casefold(),p[1].casefold(),p[0][1]))
        picker.configure(values=[key[0]+" · "+display_site_name(name) for key,name in choices])
        selection.set("")
        if preserve:
            idx=next((i for i,(key,_) in enumerate(choices) if same(key,preserve)),None)
            if idx is not None:
                picker.current(idx)

    def refresh():
        nonlocal busy,list_token,last_refresh
        if busy or participation_busy:
            return
        last_refresh=time.monotonic()
        token=config.get_str(_TOKEN) or ""
        if _module_paused() or not token:
            list_token=None
            populate([])
            message.set(_label("Включите модуль и укажите ключ в настройках EDMC.","Enable module and enter key in EDMC settings."))
            return
        old=chosen() if list_token==token else None
        busy=True
        list_token=None
        populate([])
        message.set(_label("Загрузка списка…","Loading depots…"))
        def worker():
            try:
                results.put((token,fetch_connect_targets(token)))
            except Exception:
                results.put((token,None))
        threading.Thread(target=worker,daemon=True,name="BSGW target list").start()
        def receive():
            nonlocal busy,list_token
            if not window.winfo_exists():
                return
            try:
                used,data=results.get_nowait()
            except queue.Empty:
                later("receive",100,receive)
                return
            busy=False
            if _module_paused() or used!=(config.get_str(_TOKEN) or "") or data is None:
                populate([])
                message.set(_label("Список недоступен. Проверьте ключ и сервер.","List unavailable. Check key and server."))
                return
            list_token=used
            current=_sync_state["key"] if _sync_state and _sync_token==used else None
            populate(data.get("personal",[]),old or current)
            message.set(_label("Выберите стройку.","Select a depot.") if choices else _label(
                "Нет личных строек. Найдите стройку или откройте сайт.","No personal depots. Find a depot or open the website."))
        later("receive",100,receive)

    def copy(value):
        if value:
            try:
                window.clipboard_clear()
                window.clipboard_append(value)
                message.set(_label("Скопировано","Copied"))
            except tk.TclError:
                message.set(_label("Буфер обмена недоступен","Clipboard unavailable"))

    def overlay_option():
        config.set(_OVERLAY,int(enabled.get()))
        _configure_overlay()

    def sync_options():
        global _sync_due,_sync_generation,_sync_state,_sync_command
        changed=bool(config.get_int(_SYNC))!=bool(shared.get())
        if changed:
            _sync_generation+=1
            _sync_state=_sync_command=None
        config.set(_SYNC,int(shared.get()))
        config.set(_SHARE,int(shared.get() and share_cargo.get()))
        if not shared.get():
            share_cargo.set(False)
        consent.configure(state="normal" if shared.get() else "disabled")
        _sync_due=0
        _configure_overlay()

    def apply():
        global _sync_command,_sync_due
        key=chosen()
        token=config.get_str(_TOKEN) or ""
        if list_token!=token or not key or busy or _module_paused():
            message.set(_label("Сначала выберите личную стройку.","Select a personal depot first."))
            return
        if not shared.get():
            shared.set(True)
            sync_options()
            message.set(_label("Синхронизация включена. Повторите выбор после подключения.","Sync enabled. Select again after connection."))
            return
        if not _sync_state or _sync_token!=token or _sync_busy:
            message.set(_label("Дождитесь подключения к серверу.","Wait for server connection."))
            return
        _sync_command=("set",key,_sync_state["revision"])
        _sync_due=0
        message.set(_label("Сохраняем цель…","Saving target…"))

    def clear_shared():
        global _sync_command,_sync_due
        if shared.get() and _sync_state and _sync_state["key"] and not _sync_busy and _sync_token==(config.get_str(_TOKEN) or ""):
            _sync_command=("clear",None,_sync_state["revision"])
            _sync_due=0

    def participation_task(action, key=None):
        nonlocal participation_busy
        token = config.get_str(_TOKEN) or ""
        if participation_busy or busy or _module_paused() or not token:
            message.set(_label("Подключите Connect или дождитесь обновления.", "Connect or wait for refresh."))
            return
        query = join_system.get().strip()
        if action == "search" and not target_key(query, "1"):
            message.set(_label("Введите название системы.", "Enter a system name."))
            return
        if action != "search" and not key:
            message.set(_label("Выберите стройку.", "Select a depot."))
            return
        participation_busy = True
        message.set(_label("Запрос к серверу…", "Contacting server…"))
        def worker():
            try:
                result = find_joinable_sites(query) if action == "search" else change_participation(token, action, key)
                response = (True, result)
            except Exception:
                response = (False, None)
            operation_result.put(response)
        operation_result = queue.Queue()
        threading.Thread(target=worker, daemon=True, name="BSGW participation").start()
        def receive():
            nonlocal participation_busy
            if not window.winfo_exists():
                return
            try:
                ok, result = operation_result.get_nowait()
            except queue.Empty:
                later("participation", 100, receive)
                return
            participation_busy = False
            if _module_paused() or token != (config.get_str(_TOKEN) or ""):
                join_rows.clear()
                join_picker.configure(values=[])
                join_selection.set("")
                refresh()
                return
            if not ok:
                message.set(_label("Запрос не выполнен. Проверьте связь, статус стройки и лимит участия.", "Request failed. Check connection, depot status and participation limit."))
                return
            if action == "search":
                join_rows[:] = result
                join_picker.configure(values=[name for _, name in join_rows])
                join_selection.set("")
                if join_rows:
                    join_picker.current(0)
                message.set(_label("Выберите стройку для участия.", "Choose a depot to join.") if join_rows else _label("Нет подтверждённых активных строек.", "No confirmed active depots."))
            else:
                global _sync_due
                _sync_due = 0
                refresh()
        later("participation", 100, receive)

    def join_selected():
        idx = join_picker.current()
        if 0 <= idx < len(join_rows):
            participation_task("join", join_rows[idx][0])

    def leave_selected():
        from tkinter import messagebox
        key = chosen()
        if key and list_token == (config.get_str(_TOKEN) or "") and messagebox.askyesno(
                _label("Прекратить участие", "Leave depot"),
                _label("Убрать выбранную стройку из личного списка? Вклад сохранится.", "Remove selected depot from your list? Contributions are retained."),
                parent=window):
            participation_task("leave", key)

    def manual_apply():
        key=target_key(system.get(),market.get())
        if not key and (system.get().strip() or market.get().strip()):
            message.set(_label("Укажите систему и MarketID.","Enter system and MarketID."))
            return
        shared.set(False)
        sync_options()
        config.set(_OVERLAY+"system",key[0] if key else "")
        config.set(_OVERLAY+"market",key[1] if key else "")
        config.set(_SOURCE,"manual")
        _configure_overlay()
        message.set(_label("Ручная цель сохранена.","Manual target saved."))

    ttk.Label(frame,text=_label("Активная цель HUD","Active HUD target")).grid(row=0,column=0,sticky="w")
    ttk.Label(frame,textvariable=active,wraplength=420).grid(row=1,column=0,sticky="w",pady=(0,8))
    ttk.Label(frame,text=_label("Мои стройки","My depots")).grid(row=2,column=0,sticky="w")
    picker=ttk.Combobox(frame,textvariable=selection,state="readonly",width=48)
    picker.grid(row=3,column=0,sticky="ew",pady=3)
    buttons=ttk.Frame(frame)
    buttons.grid(row=4,column=0,sticky="ew")
    ttk.Button(buttons,text=_label("Выбрать цель","Select target"),command=apply).pack(side="left")
    ttk.Button(buttons,text=_label("Снять цель","Clear target"),command=clear_shared).pack(side="left",padx=3)
    ttk.Button(buttons,text=_label("Обновить","Refresh"),command=refresh).pack(side="right")
    ttk.Checkbutton(frame,text=_label("Оверлей включён","Overlay enabled"),variable=enabled,command=overlay_option).grid(row=5,column=0,sticky="w",pady=(8,0))
    ttk.Checkbutton(frame,text=_label("Синхронизировать цель с сайтом","Sync target with website"),variable=shared,command=sync_options).grid(row=6,column=0,sticky="w")
    consent=ttk.Checkbutton(frame,text=_label("Передавать нужный груз и вместимость трюма","Share required cargo and own capacity"),variable=share_cargo,command=sync_options)
    consent.grid(row=7,column=0,sticky="w")
    def presence_changed():
        global _presence_due
        config.set(_PRESENCE,int(presence.get()))
        _presence_due=0
    ttk.Checkbutton(frame,text=_label("Показывать статус связи участникам и эскадре","Share connection status with participants and squadron"),
                    variable=presence,command=presence_changed).grid(row=8,column=0,sticky="w")
    consent.configure(state="normal" if shared.get() else "disabled")
    def navigation_changed():
        global _navigation_due
        config.set(_NAVIGATION,int(share_navigation.get()));_navigation_due=0
        if _overlay_data and not share_navigation.get():_overlay_data.observe_navigation(None,None,None,False)
    ttk.Checkbutton(frame,text=_label('Передавать мне параметры корабля для маршрутов (топливо, FSD, масса)','Share own route parameters (fuel, FSD, mass)'),variable=share_navigation,command=navigation_changed).grid(row=9,column=0,sticky='w')
    hud_actions=ttk.Frame(frame);hud_actions.grid(row=10,column=0,sticky="w",pady=(5,0))
    ttk.Button(hud_actions,text=_label("Открыть снабжение на сайте","Open supply website"),command=lambda:webbrowser.open("https://bsgw-75.ru/#my-colonization")).pack(side="left")
    ttk.Button(hud_actions,text="Настройки HUD",command=lambda:control.select("hud")).pack(side="left",padx=6)
    ttk.Label(frame,textvariable=message,wraplength=420).grid(row=11,column=0,sticky="w",pady=4)
    status=ttk.Label(control.diagnostics,wraplength=390)
    status.grid(row=0,column=0,sticky="w")
    membership=ttk.Frame(frame)
    membership.grid(row=15,column=0,sticky="ew")
    membership.columnconfigure(0,weight=1)
    search_line=ttk.Frame(membership)
    search_line.grid(row=0,column=0,sticky="ew")
    ttk.Entry(search_line,textvariable=join_system,width=30).pack(side="left",fill="x",expand=True)
    ttk.Button(search_line,text=_label("Найти стройки","Find depots"),command=lambda:participation_task("search")).pack(side="left")
    join_picker=ttk.Combobox(membership,textvariable=join_selection,state="readonly",width=48)
    join_picker.grid(row=1,column=0,sticky="ew")
    ttk.Button(membership,text=_label("Участвовать","Join"),command=join_selected).grid(row=2,column=0,sticky="w")
    ttk.Button(membership,text=_label("Прекратить участие в выбранной личной стройке","Leave selected personal depot"),command=leave_selected).grid(row=3,column=0,sticky="w")
    def show_membership():
        if join_open.get():
            membership.grid()
        else:
            membership.grid_remove()
    ttk.Checkbutton(frame,text=_label("Добавить / открепить стройку","Join / leave depot"),variable=join_open,command=show_membership).grid(row=14,column=0,sticky="w")
    show_membership()
    manual=ttk.Frame(frame)
    manual.grid(row=13,column=0,sticky="ew")
    for row,title,var in ((0,_label("Система","System"),system),(1,"MarketID",market)):
        ttk.Label(manual,text=title).grid(row=row,column=0,sticky="w")
        line=ttk.Frame(manual)
        line.grid(row=row,column=1,sticky="ew")
        ttk.Entry(line,textvariable=var,width=28).pack(side="left",fill="x",expand=True)
        ttk.Button(line,text=_label("Копировать","Copy"),command=lambda v=var:copy(v.get())).pack(side="left")
    manual.columnconfigure(1,weight=1)
    ttk.Button(manual,text=_label("Использовать ручную цель","Use manual target"),command=manual_apply).grid(row=2,column=0,columnspan=2,sticky="w")
    def show_manual():
        if advanced.get():
            manual.grid()
        else:
            manual.grid_remove()
    ttk.Checkbutton(frame,text=_label("Ручная цель / расширенные параметры","Manual target / advanced"),variable=advanced,command=show_manual).grid(row=12,column=0,sticky="w")
    show_manual()

    def update_status():
        nonlocal list_token
        if not window.winfo_exists():
            return
        token=config.get_str(_TOKEN) or ""
        if list_token is not None and list_token!=token:
            list_token=None
            populate([])
        target=_sync_state["key"] if shared.get() and _sync_state and _sync_token==token else (_overlay_data.snapshot()[0] if _overlay_data and not shared.get() else None)
        name=next((display_site_name(name) for key,name in choices if same(key,target)),None)
        active.set((name+" · "+target[0] if name else target[0]) if target else "—")
        count=_queue.snapshot()["queued"] if _queue else 0
        presence.set(bool(config.get_int(_PRESENCE)))
        status.configure(text=_label("Очередь Journal: ","Journal queue: ")+str(count)+("\n"+_sync_status if shared.get() else "")+
                         ("\n"+(_presence_status or _label("Ожидаем подтверждение связи","Waiting for heartbeat")) if presence.get() else ""))
        if token and not _module_paused() and time.monotonic()-last_refresh>=60:
            refresh()
        panels.refresh()
        status.configure(text=_status_text()+"\n"+_sync_status)
        later("status",1000,update_status)
    refresh()
    update_status()
    return window


def _english():
    return bool(config.get_int(_ENGLISH))


def _label(ru, en):
    return en if _english() else ru


def plugin_start3(plugin_dir):
    global _queue, _overlay_data, _station_queue, _updater,_carrier_queue,_hud_data,_carrier_backfill,_pp_lane
    _updater = ManualUpdateChecker(VERSION)
    _overlay_data = OverlayData()
    _hud_data = HudData(_overlay_data)
    _configure_overlay()
    # Avoid undocumented EDMC config.app_dir_path. Windows LocalAppData is
    # stable across EDMC updates and separate from the replaceable plugin folder.
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    folder = (Path(local_appdata) / "EDMarketConnector" / "BSGWConnect"
              if local_appdata else Path(plugin_dir))
    global _planet
    _planet=Navigator(folder)
    _carrier_backfill=CarrierBackfill(folder / "carrier-journal-cache.json")
    _carrier_queue=CarrierQueue(folder / "pending-carriers.json")
    _carrier_queue.configure(bool(config.get_int(_CARRIERS)),config.get_str(_TOKEN) or "",paused=_module_paused())
    _station_queue = StationQueue(folder / "pending-stations.json")
    _station_queue.configure(bool(config.get_int(_STATIONS)), config.get_str(_TOKEN) or "", paused=_module_paused())
    _queue = JournalQueue(folder / "pending-journal.json")
    _queue.configure(enabled=bool(config.get_int(_ENABLED)), token=config.get_str(_TOKEN) or "", paused=_module_paused())
    installation = config.get_str(_PP_INSTALL) or uuid4().hex
    try:
        _pp_lane = Lane(folder / "pending-powerplay.json", installation,source_required=True)
        _configure_powerplay()
    except OSError:
        _pp_lane = None
    return "BSGW Connect"


def plugin_stop():
    global _queue, _overlay_window, _overlay_data, _station_queue, _CONTROL, _updater,_sync_parent,_sync_timer,_sync_generation,_sync_state,_sync_command,_sync_sent,_live_seen,_pp_lane,_module_window,_pp_window
    for window in (_module_window, _pp_window):
        if window is not None:
            try:
                window.destroy()
            except tk.TclError:
                pass
    _module_window = _pp_window = None
    if _pp_lane is not None:
        _pp_lane.stop()
        _pp_lane = None
    _sync_generation+=1
    _sync_state=_sync_command=_sync_sent=None
    _live_seen=False
    if _planet:_bind_navigation_owner(None,"")
    if _sync_parent is not None and _sync_timer is not None:
        try:
            _sync_parent.after_cancel(_sync_timer)
        except tk.TclError:
            pass
    _sync_parent=_sync_timer=None
    if _CONTROL is not None:
        try:
            _CONTROL.destroy()
        except tk.TclError:
            pass
        _CONTROL = None
    if _hud_data is not None:_hud_data.stop()
    if _carrier_queue is not None:
        _carrier_queue.stop()
        _carrier_tracker.reset()
    if _station_queue is not None:
        _station_queue.stop()
        _station_queue = None
    _station_tracker.context = None
    if _overlay_window is not None:
        _overlay_window.stop()
        _overlay_window = None
    if _overlay_data is not None:
        _overlay_data.configure(False)
        _overlay_data = None
    if _queue is not None:
        _queue.stop()
        _queue = None
    _updater = None


def plugin_prefs(parent, cmdr, is_beta):
    global _sharing, _enabled_var, _english_var, _token_var, _status_label, _station_var, _market_file_var, _module_var,_carrier_var
    frame = nb.Frame(parent)
    if _overlay_window is not None:
        _overlay_window.register_settings(frame)
    _enabled_var = tk.IntVar(value=int(bool(config.get_int(_ENABLED))))
    _english_var = tk.IntVar(value=int(_english()))
    _token_var = tk.StringVar(value=config.get_str(_TOKEN) or "")
    _module_var = tk.IntVar(value=int(not _module_paused()))
    _carrier_var=tk.IntVar(value=int(bool(config.get_int(_CARRIERS))))

    nb.Label(frame, text="BSGW Connect · " + _label("Версия ", "Version ") + VERSION).grid(row=1, column=0, sticky="w", padx=8, pady=(6, 3))
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(2, weight=1)
    pages = {name: _plain_frame(frame) for name in ("home", "general", "colony", "hud", "keys", "data", "updates", "diagnostics", "bgs", "power", "explore")}
    def show(name):
        for page in pages.values():
            page.grid_remove()
        pages[name].grid(row=2, column=0, sticky="nw")
        if name in ("general","diagnostics"):
            _refresh_status()
    def back(page, title, target="home"):
        nav = _plain_frame(page)
        nav.grid(row=0, column=0, columnspan=2, sticky="ew", padx=8, pady=(3, 5))
        nb.Button(nav, text=_label("Назад", "Back"), command=lambda: show(target)).pack(side="left")
        nb.Label(nav, text=title).pack(side="left", padx=8)
    home, general, colony, hud, keys = (pages[n] for n in ("home", "general", "colony", "hud", "keys"))
    modules = (
        ("colony", _label("Колонизация", "Colonisation"), _label("Стройки · снабжение · HUD", "Depots · supply · HUD")),
        ("bgs", _label("БГС", "BGS"), _label("В разработке", "Coming later")),
        ("power", "PowerPlay", _label("Наблюдения · передача", "Observations · sharing")),
        ("explore", _label("Исследования", "Exploration"), _label("В разработке", "Coming later")),
    )
    for index, (name, title, desc) in enumerate(modules):
        tile = _plain_frame(home)
        tile.grid(row=index // 2, column=index % 2, sticky="nsew", padx=4, pady=4)
        nb.Button(tile, text=title, width=24, command=lambda n=name: show("data" if n=="power" else n)).pack(fill="x")
        nb.Label(tile, text=desc).pack(anchor="w", padx=4)
        if name == "colony":
            nb.Checkbutton(tile, text=_label("Работа Connect", "Connect active"), variable=_module_var).pack(anchor="w")
        elif name != "power":
            nb.Checkbutton(tile, text=_label("Выключен", "Disabled"), state="disabled").pack(anchor="w")
            back(pages[name], title)
            nb.Label(pages[name], text=_label("Модуль ещё не подключён.", "Module not implemented yet.")).grid(row=1, column=0, sticky="w", padx=8)
    nb.Button(home, text=_label("Подключение", "Connection"), command=lambda: show("general")).grid(row=2, column=0, columnspan=2, sticky="ew", padx=4, pady=5)
    for row,name,title in ((4,"data",_label("Передача данных","Data sharing")),(5,"updates",_label("Обновления","Updates")),(6,"diagnostics",_label("Диагностика","Diagnostics"))):
        nb.Button(home,text=title,command=lambda n=name:show(n)).grid(row=row,column=0,columnspan=2,sticky="ew",padx=4,pady=2)
        back(pages[name],title)
    _station_var = tk.IntVar(value=int(bool(config.get_int(_STATIONS))))
    _sharing = _SharingDraft(_token_var, _enabled_var, _station_var)
    draft = _sharing
    controls = _plain_frame(home)
    controls.grid(row=3, column=0, columnspan=2, sticky="ew", padx=4)
    master = nb.Checkbutton(controls, text=_label("Передавать игровые данные в BSGW CIC","Share game data with BSGW CIC"),
                            variable=draft.all, command=draft.toggle)
    master.pack(side="left")
    nb.Button(controls, text=_label("Снять выбор", "Clear selection"), command=draft.clear).pack(side="right")
    scope_label=nb.Label(home,text="",wraplength=415,justify="left")
    scope_label.grid(row=7,column=0,columnspan=2,sticky="w",padx=4)
    scope = _label("Стройки, сдачи, посещения, рынки и PowerPlay (включая ранг, грузы, операции и приватные координаты добычи Rhino). Остальные согласия отдельно.",
                   "Depots, deliveries, visits, markets and PowerPlay (including rank, cargo, operations and private Rhino mining coordinates). Other consents are separate.")
    def sync_sharing(*args):
        ready = bool(draft.token.get().strip()) and _pp_lane is not None
        master.configure(state="normal" if ready or all(v.get() for v in draft.flags) else "disabled")
        scope_label.configure(text=draft.summary()+"\n"+scope)
    def refresh_sharing():
        nonlocal timer
        if home.winfo_ismapped():
            sync_sharing()
        timer = home.after(1500, refresh_sharing)
    for flag in (*draft.flags, _token_var):
        flag.trace_add("write",sync_sharing)
    sync_sharing()
    timer = home.after(1500, refresh_sharing)
    def close_sharing(event):
        global _sharing
        if event.widget is home:
            home.after_cancel(timer)
            if _sharing is draft:
                _sharing = None
    home.bind("<Destroy>", close_sharing, add="+")
    def save_connect():
        if prefs_changed(cmdr,is_beta) is False:
            note=_label('Проверьте формат ключа и сочетания клавиш. Изменения не сохранены.',
                        'Check key format and shortcuts. No changes were saved.')
        else:
            note=_label('Настройки Connect применены.','Connect settings applied.')
            sync_sharing()
            if not config.get_str(_TOKEN):note+=_label(' Ключ не задан.',' No key set.')
        save_message.set(note)
    save_message=tk.StringVar(value=_label('Общая кнопка OK в EDMC также применяет настройки.','EDMC OK also applies settings.'))
    for page,row in ((home,8),(general,10),(pages['data'],13)):
        nb.Button(page,text=_label('Применить Connect','Apply Connect'),command=save_connect).grid(row=row,column=0,columnspan=2,sticky='ew',padx=4)
        nb.Label(page,textvariable=save_message,wraplength=410).grid(row=row+1,column=0,columnspan=2,sticky='w',padx=4)
    home.columnconfigure(0, weight=1)
    home.columnconfigure(1, weight=1)
    back(general, _label("Подключение", "Connection"))
    back(colony, _label("Колонизация", "Colonisation"))
    back(hud, _label("Отображение HUD", "HUD display"), "colony")
    nb.Checkbutton(pages['data'],text=_label('Синхронизация ФК и экспериментального товарного банка','Carrier and experimental bank sync'),variable=_carrier_var).grid(row=11,column=0,columnspan=2,sticky='w',padx=8)
    nb.Label(pages['data'],text=_label('Только данные ФК и изменения товаров; без токенов Frontier и полных журналов.','Carrier data and commodity changes only; no Frontier tokens or complete journals.'),wraplength=460).grid(row=12,column=0,columnspan=2,sticky='w',padx=8)
    back(keys, _label("Управление HUD", "HUD controls"), "colony")
    nb.Checkbutton(colony, text=_label("Работа Connect", "Connect active"), variable=_module_var).grid(row=1, column=0, columnspan=2, sticky="w", padx=8)
    nb.Label(colony, text=_label("Снимите галочку для общей паузы. Очереди и согласия сохранятся.", "Pausing preserves queues and upload consents."), wraplength=420).grid(row=2, column=0, columnspan=2, sticky="w", padx=8)
    nb.Label(general, text=_label("Личный ключ из кабинета (bsgw-75.ru/account.html):",
                                "Personal key from account (bsgw-75.ru/account.html):"))\
        .grid(row=2, column=0, columnspan=2, sticky="w", padx=8, pady=(8, 2))
    nb.EntryMenu(general, textvariable=_token_var, show="*", width=48)\
        .grid(row=3, column=0, columnspan=2, sticky="ew", padx=8)
    nb.Checkbutton(general, text=_label("Английский интерфейс (English interface)",
                                     "English interface"), variable=_english_var)\
        .grid(row=4, column=0, columnspan=2, sticky="w", padx=8, pady=(8, 0))
    nb.Label(general, text=_label("EDDN: используется стандартная передача EDMC, без дублей.",
                                "EDDN: use EDMC's built-in exporter; no duplicate uploads."))\
        .grid(row=6, column=0, columnspan=2, sticky="w", padx=8, pady=(3, 8))
    _status_label = nb.Label(pages["diagnostics"], text="", justify="left", wraplength=480)
    _status_label.grid(row=7, column=0, columnspan=2, sticky="w", padx=8, pady=(3, 3))
    nb.Button(pages["diagnostics"], text=_label("Обновить статус", "Refresh status"), command=_refresh_status)\
        .grid(row=8, column=0, sticky="w", padx=8, pady=(0, 8))
    links = _plain_frame(general)
    links.grid(row=9, column=0, columnspan=2, sticky="w", padx=8)
    nb.Button(links, text=_label("Сайт CIC", "CIC website"), command=lambda: webbrowser.open("https://bsgw-75.ru/")).pack(side="left", padx=(0, 4))
    nb.Button(links, text="GitHub", command=lambda: webbrowser.open("https://github.com/shmelyga/BSGW-Connect")).pack(side="left")
    _update_panel(pages["updates"], row=1)
    nb.Checkbutton(pages["data"], text=_label("Отправлять стройки и сдачи в BSGW CIC",
                                     "Upload depots and contributions to BSGW CIC"),
                   variable=_enabled_var).grid(row=3, column=0, columnspan=2, sticky="w", padx=8)
    power_choice = nb.Checkbutton(pages["data"], text=_label("Наблюдения PowerPlay", "PowerPlay observations"),
                                  variable=draft.power)
    power_choice.grid(row=8,column=0,columnspan=2,sticky="w",padx=8)
    def update_choice(*args):
        available = _pp_lane is not None and bool(draft.token.get().strip())
        power_choice.configure(state="normal" if available or draft.power.get() else "disabled")
    for flag in (draft.token, draft.power):
        flag.trace_add("write", update_choice)
    update_choice()
    nb.Label(pages["data"], text=_label("Отключение очищает неотправленные события категории. Для перерыва выберите паузу.",
        "Opting out clears unsent events for that category. Pause instead for a temporary stop."),
        wraplength=415,justify="left").grid(row=10,column=0,columnspan=2,sticky="w",padx=8)
    nb.Label(pages["data"], text=_label(
        "PowerPlay включает ранг, мериты, торговлю, партии, бой, добычу и частные координаты Rhino. Прежняя история сохраняется. Публикация отметки требует подтверждения.",
        "PowerPlay includes rank, merits, trade, cargo, combat, mining and private Rhino coordinates. History is retained. Publishing a mark requires confirmation."),
        wraplength=415,justify="left").grid(row=9,column=0,columnspan=2,sticky="w",padx=8)
    def changed(*args):
        save_message.set(_label("Есть несохранённые изменения.","Unsaved changes."))
    for flag in (_token_var,*draft.flags,_module_var,_carrier_var,_english_var):
        flag.trace_add("write",changed)
    _market_file_var = tk.StringVar(value=_market_file())
    nb.Checkbutton(pages["data"], text=_label("Передавать посещения и рынки в BSGW CIC",
                                     "Upload station visits and markets to BSGW CIC"),
                   variable=_station_var).grid(row=4,column=0,columnspan=2,sticky="w",padx=8)
    nb.Label(pages["data"],text=_label("Файл рынка (если папка Journal перенесена)", "Market file (if Journal folder relocated)"),
             wraplength=460).grid(row=5,column=0,columnspan=2,sticky="w",padx=8)
    nb.EntryMenu(pages["data"],textvariable=_market_file_var,width=48).grid(row=6,column=0,columnspan=2,sticky="ew",padx=8)
    nb.Label(pages["data"],text=_label("Согласие на коллективный груз и вместимость меняется в основном окне Connect. EDDN работает через EDMC.","Change cargo-sharing consent in the main Connect window. EDDN remains in EDMC."),wraplength=420).grid(row=7,column=0,columnspan=2,sticky="w",padx=8)
    _overlay_vars["enabled"] = tk.IntVar(value=int(bool(config.get_int(_OVERLAY))))
    nb.Checkbutton(hud, text=_label("Игровой оверлей стройки (Windows, запросы CIC)",
                                     "Construction overlay (Windows, CIC lookups)"),
                   variable=_overlay_vars["enabled"]).grid(row=1, column=0, columnspan=2, sticky="w", padx=8)
    nb.Label(hud, text=_label("Пустые система и MarketID — последнее депо. Клавиша взаимодействия включает мышь HUD; повторное нажатие выключает.",
                                "Empty system and MarketID: last depot. Interaction key toggles HUD mouse mode."),
             wraplength=460).grid(row=2, column=0, columnspan=2, sticky="w", padx=8)
    for row, (key, title) in enumerate((
        ("system", _label("Система (закрепить)", "System (pin)")),
        ("market", "MarketID"), ("pad", _label("Площадка (auto / any / M / L)", "Pad (auto / any / M / L)")),
        ("opacity", _label("Непрозрачность %", "Opacity %")),
        ("scale", _label("Масштаб %", "Scale %")),
        ("x", _label("Отступ слева, px", "Left offset, px")),
        ("y", _label("Отступ сверху, px", "Top offset, px"))), 3):
        _overlay_vars[key] = tk.StringVar(value=_overlay_option(key))
        nb.Label(hud, text=title).grid(row=row, column=0, sticky="w", padx=8)
        nb.EntryMenu(hud, textvariable=_overlay_vars[key], width=22).grid(
            row=row, column=1, sticky="ew", padx=8)
    for row, (key, title) in enumerate((("interact", _label("Взаимодействие с HUD", "HUD interaction")),
        ("collapse", _label("Свернуть / развернуть", "Collapse / expand")),
        ("prev", _label("Предыдущая страница", "Previous page")),
        ("next", _label("Следующая страница", "Next page"))), 1):
        _overlay_vars[key] = tk.StringVar(value=_overlay_option(key))
        nb.Label(keys, text=title).grid(row=row, column=0, sticky="w", padx=8)
        nb.EntryMenu(keys, textvariable=_overlay_vars[key], width=22).grid(row=row, column=1, sticky="ew", padx=8)
    nb.Label(keys, text=_label("Клавиши: F9, F10, Ctrl+F8, Shift+PgUp; off — выключено. Выбирайте свободные сочетания.", "Keys: F9, F10, Ctrl+F8, Shift+PgUp; off disables. Choose unused bindings."), wraplength=460).grid(row=5, column=0, columnspan=2, sticky="w", padx=8)
    _overlay_vars["sort"] = tk.StringVar(value=_overlay_option("sort"))
    nb.Label(keys, text=_label("Сортировка станций (near / far / name)", "Station sort (near / far / name)")).grid(row=6, column=0, sticky="w", padx=8)
    nb.EntryMenu(keys, textvariable=_overlay_vars["sort"], width=22).grid(row=6, column=1, sticky="ew", padx=8)
    def use_current():
        target = _overlay_data.snapshot()[0] if _overlay_data else None
        if target:
            _overlay_vars["system"].set(target[0])
            _overlay_vars["market"].set(target[1])
    nb.Button(hud, text=_label("Подставить текущую стройку HUD", "Use current HUD depot"), command=use_current).grid(row=10, column=0, columnspan=2, sticky="w", padx=8)
    nb.Button(colony, text=_label("Отображение и цель HUD", "HUD display and target"), command=lambda: show("hud")).grid(row=7, column=0, columnspan=2, sticky="ew", padx=8, pady=(8, 2))
    nb.Button(colony, text=_label("Горячие клавиши и сортировка", "Hotkeys and sorting"), command=lambda: show("keys")).grid(row=8, column=0, columnspan=2, sticky="ew", padx=8, pady=2)
    for page in (general, colony, hud, keys, pages["data"], pages["updates"], pages["diagnostics"]):
        page.columnconfigure(0, weight=1)
    show("home")
    from .modules import apply_fonts
    apply_fonts(frame)
    return frame



def _update_panel(parent, row):
    """Update worker is independent of preferences lifetime; Tk only polls it."""
    area = _plain_frame(parent)
    area.grid(row=row, column=0, columnspan=2, sticky="ew", padx=8, pady=(8, 3))
    nb.Label(area, text=_label("Обновления", "Updates")).pack(anchor="w")
    status = nb.Label(area, text="", wraplength=430, justify="left")
    status.pack(anchor="w")
    buttons = _plain_frame(area)
    buttons.pack(anchor="w")
    check = nb.Button(buttons, text=_label("Проверить обновления", "Check for updates"),
                      command=lambda: _updater and _updater.check())
    check.pack(side="left", padx=(0, 3))
    nb.Button(buttons, text=_label("Скачать версию", "Download release"),
              command=lambda: webbrowser.open(DOWNLOAD_PAGE)).pack(side="left")
    timer = None
    def refresh():
        nonlocal timer
        timer = None
        if _updater is None or not area.winfo_exists():
            return
        state, version = _updater.snapshot()
        messages = {
            "idle": ("Установка новой версии вручную.", "Install new releases manually."),
            "working": ("Проверка версии…", "Checking version…"),
            "current": ("Установлена актуальная версия.", "You have the current version."),
            "available": ("Доступна новая версия: ", "New version available: "),
            "ahead": ("У вас сборка новее опубликованной: ", "Your build is newer than the published release: "),
            "http_404": ("Публичная сборка пока недоступна.", "Public release not available yet."),
            "no_release": ("Публичная сборка пока недоступна.", "Public release not available yet."),
            "network_or_io": ("Не удалось проверить версию.", "Version check failed."),
        }
        pair = messages.get(state, ("Не удалось проверить версию.", "Version check failed."))
        label = _label(*pair)
        if state in ("available", "ahead"):
            label += version or ""
        status.configure(text=label)
        check.configure(state="disabled" if state == "working" else "normal")
        timer = area.after(250, refresh)
    def destroy(event):
        if event.widget is area and timer is not None:
            try:
                area.after_cancel(timer)
            except tk.TclError:
                pass
    area.bind("<Destroy>", destroy, add="+")
    refresh()


def _status_text():
    """Called only by Tk's UI thread, never by the sender thread."""
    if _queue is None:
        return "BSGW Connect " + VERSION
    data = _queue.snapshot()
    names = {
        "disabled": ("Передача выключена", "Upload disabled"),
        "paused": ("Модуль приостановлен", "Module paused"),
        "missing_key": ("Нужен личный ключ", "Personal key required"),
        "ready": ("Ожидание события Journal", "Waiting for Journal event"),
        "queued": ("Событие в очереди", "Event queued"),
        "sending": ("Отправка на BSGW", "Uploading to BSGW"),
        "accepted": ("Сервер принял событие", "Server accepted event"),
        "unauthorized": ("Ключ отклонён (401); проверьте настройки", "Key rejected (401); check settings"),
        "network_error": ("Ошибка сети, будет повтор", "Network error, will retry"),
        "disk_error": ("Ошибка сохранения очереди", "Cannot save queue"),
        "skipped_context": ("Событие пропущено: не подтверждены данные депо", "Event skipped: depot context not verified"),
    }
    code = data["status"]
    state = names.get(code, (f"Ответ сервера: {code}", f"Server response: {code}"))
    text = (state[1] if _english() else state[0]) + _label(
        f" · В очереди: {data['queued']}", f" · Queued: {data['queued']}")
    if code == "network_error" and isinstance(data.get("network_diagnostic"), dict):
        issue = data["network_diagnostic"]
        hints = {
            "tls_certificate": ("Сертификат HTTPS", "HTTPS certificate"),
            "tls_handshake": ("Соединение TLS", "TLS handshake"),
            "proxy": ("Прокси", "Proxy"),
            "dns": ("DNS", "DNS"),
            "timeout": ("Таймаут", "Timeout"),
            "refused": ("Соединение отклонено", "Connection refused"),
            "reset": ("Соединение сброшено", "Connection reset"),
            "blocked": ("Доступ заблокирован", "Access denied"),
            "other": ("Другая сетевая ошибка", "Other network error"),
        }
        explanation = hints.get(issue.get("kind"), hints["other"])
        text += " · " + (explanation[1] if _english() else explanation[0])
        if issue.get("kind") == "other":
            # Only a Python exception class, never its raw text or URL.
            text += " (" + str(issue.get("exception", "Error")) + ")"
        if type(issue.get("code")) is int:
            text += _label(" · код ", " · code ") + str(issue["code"])
    latest = data.get("last_accepted")
    if latest:
        detail = " / ".join(str(latest[key]) for key in ("system", "station") if latest.get(key))
        text += _label("\nПринято: ", "\nAccepted: ") + str(latest.get("time", ""))
        if detail:
            text += " · " + detail
        text += " · MarketID " + str(latest.get("market_id", ""))
        text += _label(" · получено ", " · received ") + str(latest.get("received", ""))
    elif data.get("last_event"):
        item = data["last_event"]
        text += _label("\nПоследнее событие: ", "\nLatest event: ") + str(item.get("time", ""))
        text += " · MarketID " + str(item.get("market_id", ""))
    if _station_queue is not None:
        market = _station_queue.snapshot()
        market_status = market["status"]
        if market_status == "key_changed":
            market_text = _label("Очередь принадлежит прежнему ключу", "Queue belongs to previous key")
        else:
            pair = names.get(market_status, (market_status, market_status))
            market_text = pair[1] if _english() else pair[0]
        text += _label("\nСтанции и рынки: ", "\nStations and markets: ") + market_text + _label(f" · В очереди: {market['queued']}", f" · Queued: {market['queued']}")
    if _overlay_data is not None:
        target, _, _ = _overlay_data.snapshot()
        hud = _overlay_window
        codes = {
            "disabled": ("выключен", "disabled"),
            "waiting_game": ("ожидание активного окна Elite Dangerous", "waiting for active Elite Dangerous window"),
            "waiting_target": ("нет выбранной стройки", "no selected depot"),
            "waiting_data": ("окно показано, ожидаем данные стройки", "window shown, waiting for depot data"),
            "visible": ("окно показано", "window shown"),
            "process_access": ("нет доступа к процессу игры", "cannot open foreground process"),
            "process_name": ("не удалось определить процесс", "cannot identify foreground process"),
            "game_unrecognized": ("обнаружено похожее окно, но не распознано как игра", "similar window found, not recognized as game"),
            "game_rect": ("не удалось определить размеры окна", "cannot read game window bounds"),
            "game_size": ("окно игры слишком мало", "game window too small"),
            "window_init_failed": ("ошибка инициализации Windows HUD", "Windows HUD initialization failed"),
            "unsupported_platform": ("только Windows", "Windows only"),
            "render_error": ("ошибка показа", "display error"),
            "no_window": ("окно HUD не создано EDMC", "EDMC did not initialize HUD")}
        code = "disabled" if not _overlay_data.enabled else hud.status if hud else "no_window"
        pair = codes.get(code, (code, code))
        text += _label("\nОверлей: ", "\nOverlay: ") + _label(*pair)
        if target:
            text += " · " + target[0] + " / " + target[1]
        if hud and hud.last_game_status and hud.last_game_status != code:
            pair = codes.get(hud.last_game_status, (hud.last_game_status, hud.last_game_status))
            text += _label("\nПоследнее состояние в игре: ", "\nLast in-game state: ") + _label(*pair)
        if hud:
            text += _label("\nШрифт HUD: ", "\nHUD font: ") + getattr(getattr(hud,"hud_view",None),"family","—")
            text += _label("\nЦиклы HUD: ", "\nHUD ticks: ") + str(hud.ticks)
            if hud.game and hud.game.last_game_probe:
                text += " · " + hud.game.last_game_probe
        if hud and hud.last_error:
            text += "\n" + hud.last_error
        if hud and hud.last_warning:
            text += "\n" + hud.last_warning
    if _pp_lane is not None:
        text += "\n" + _powerplay_status()
    return "BSGW Connect "+VERSION+"\n"+text+(_label("\nСкладская очередь ФК: ","\nCarrier queue: ")+str(_carrier_queue.snapshot()["queued"]) if _carrier_queue else "")


def _refresh_status():
    if _status_label is not None and _queue is not None:_status_label.configure(text=_status_text())


def prefs_changed(cmdr, is_beta):
    if _enabled_var is None or _english_var is None or _token_var is None:
        return
    new_token=_token_var.get().strip()
    if new_token and new_token!=(config.get_str(_TOKEN) or "") and not re.fullmatch(r"bsgwc_[A-Za-z0-9_-]{40,100}",new_token):
        return False
    if _overlay_vars:
        keys=[_overlay_vars[k].get().strip() for k in ("interact","collapse","prev","next")]
        bindings=[parse_hotkey(key) for key in keys if key.lower() not in ("","off","none","нет")]
        if None in bindings or len(set(bindings))!=len(bindings):return False
    if _sharing is not None and _sharing.power.get():
        if not new_token or bound_key(new_token) != _sharing.owner:
            return False
        if _pp_lane is None and not _powerplay_allowed(new_token):
            return False
    carrier_was_paused=_module_paused()
    carrier_was_enabled=bool(config.get_int(_CARRIERS))
    if _module_var is not None:
        config.set(_PAUSED, int(not bool(_module_var.get())))
    config.set(_ENABLED, int(bool(_enabled_var.get())))
    config.set(_ENGLISH, int(bool(_english_var.get())))
    carrier_token_changed=new_token!=(config.get_str(_TOKEN) or "")
    if carrier_token_changed:
        if _carrier_var is not None:_carrier_var.set(0)
        config.set(_PRESENCE,0)
        config.set(_SHARE,0)
        config.set(_CARRIERS,0)
        config.set(_PP_SHARE,0)
        config.set(_PP_OWNER,"")
        config.set(_NAVIGATION,0)
        if _overlay_data:_overlay_data.observe_navigation(None,None,None,False)
        _carrier_tracker.reset()
    if _planet and (carrier_token_changed or _module_paused() or is_beta):
        _bind_navigation_owner(None,"")
    config.set(_TOKEN,new_token)
    if _carrier_var is not None and new_token and not carrier_token_changed:
        config.set(_CARRIERS,int(bool(_carrier_var.get())))
    if carrier_was_paused!=_module_paused() or carrier_was_enabled!=bool(config.get_int(_CARRIERS)):
        _carrier_tracker.reset()
        if _carrier_backfill is not None:_carrier_backfill.reset()
    if _carrier_queue is not None:_carrier_queue.configure(bool(config.get_int(_CARRIERS)),new_token,paused=_module_paused())
    if _station_var is not None and _station_queue is not None:
        config.set(_STATIONS, int(bool(_station_var.get())))
        config.set(_MARKET_FILE, _market_file_var.get().strip())
        _station_tracker.context = None
        _station_queue.configure(bool(config.get_int(_STATIONS)), config.get_str(_TOKEN) or "", paused=_module_paused())
    if _overlay_vars:
        if any(_overlay_vars[k].get().strip() != _overlay_option(k) for k in ("system", "market")):
            config.set(_SOURCE, "manual")
        config.set(_OVERLAY, int(bool(_overlay_vars["enabled"].get())))
        for key in _OVERLAY_FIELDS:
            value = _overlay_vars[key].get().strip()
            config.set(_OVERLAY + key, value or ("off" if key in ("interact", "collapse", "prev", "next") else ""))
        _configure_overlay()
    if _sharing is not None:
        _sharing.saved_choice = _sharing.power.get()
    if _sharing is not None and (carrier_token_changed or bool(_sharing.power.get()) != _powerplay_allowed(new_token)):
        _set_powerplay(bool(_sharing.power.get()))
        if _pp_window is not None and _pp_window.winfo_exists():
            _pp_window.destroy()
    else:
        _configure_powerplay()
    if _queue is not None:
        _queue.configure(enabled=bool(config.get_int(_ENABLED)), token=config.get_str(_TOKEN) or "", paused=_module_paused())
        _refresh_status()


_carrier_backfill=None

def _mark(parent):
    from .modules import mark_dialog
    mark_dialog(parent,_pp_lane)


def dashboard_entry(cmdr,is_beta,entry):
    if _planet and _planet.owner:
        if is_beta or not _live_seen or cmdr!=_planet.cmdr or not isinstance(entry,dict):
            _bind_navigation_owner(None,"")
        else:
            _planet.status(entry)
    if _pp_lane and isinstance(entry,dict):
        with _pp_lane.control:
            if (not is_beta and _live_seen and cmdr and cmdr==getattr(_pp_lane,"cmdr",None)
                    and _pp_lane.enabled and not _pp_lane.paused and _pp_lane.consent_token):
                _pp_lane.tail.surface.status(entry)
                _pp_lane.tail.landing.status(entry)


def journal_entry(cmdr, is_beta, system, station, entry, state):
    global _live_seen
    if _module_paused():
        return None
    if _overlay_data is not None and not is_beta:
        _overlay_data.observe_docking(entry,system,station)
        _overlay_data.observe_cargo(cmdr, entry, state)
        if _overlay_option('pad') == 'auto':
            _overlay_data.update_auto_pad()
    try:
        from monitor import monitor
        _live_seen=not is_beta and bool(monitor.is_live_galaxy()) and isinstance(entry,dict) and entry.get("event") not in ("Shutdown","ShutDown","Died","JoinACrew")
    except Exception:
        _live_seen=False
    if _hud_data is not None and _hud_data.enabled:
        _hud_data.local_market.observe(cmdr,_live_seen,is_beta,system,station,entry,state,
                                       _market_file() if isinstance(entry,dict) and entry.get('event')=='Market' else None)
    if _planet:
        _bind_navigation_owner(cmdr if _live_seen else None,config.get_str(_TOKEN) or "")
        if _planet.owner:
            _planet.journal(entry,system,state)
    if _pp_lane is not None:
        try:
            try:
                from monitor import monitor
                _pp_lane.commander(cmdr,is_beta)
                _pp_lane.source_hint(monitor.logfile,not is_beta and monitor.is_live_galaxy(),
                                     state.get('GameVersion'),state.get('GameBuild'),state.get('SystemAddress'),state.get('MarketID'))
            except (ImportError,AttributeError,TypeError):pass
            _pp_lane.journal_entry(entry, _live_seen, is_beta)
        except (ValueError, TypeError, OSError):
            _pp_lane.error = "Наблюдение PowerPlay не принято"
    if _overlay_data is not None:
        _overlay_data.observe_navigation(cmdr,entry,state,enabled=_live_seen and bool(config.get_int(_NAVIGATION)))
    if _station_queue is not None and _station_queue.enabled:
        try:
            from monitor import monitor
            live = monitor.is_live_galaxy()
        except Exception:
            live = False
        visit = _station_tracker.journal(cmdr, live, is_beta, system, station, entry, state)
        if visit is not None:
            _station_queue.submit(visit)
        if live and not is_beta and isinstance(entry, dict) and entry.get("event") == "Market" and _station_tracker.context:
            context, market_event, path = _station_tracker.context, dict(entry), _market_file()
            _station_queue.submit(lambda: from_market_file(context, market_event, path))
    overlay_enabled = _overlay_data is not None and _overlay_data.enabled and os.name == "nt"
    if (_queue is None or not _queue.enabled) and not overlay_enabled and (_carrier_queue is None or not _carrier_queue.enabled):
        return None
    if _carrier_queue is not None and _carrier_queue.enabled:
        for item in _carrier_tracker.observe(cmdr,entry,state,system,_live_seen and not is_beta):
            if isinstance(item,tuple):
                _,dock,at=item
                _carrier_queue.submit(lambda dock=dock,at=at,cmdr=cmdr:market_packet(cmdr,dock,at,_market_file()))
            else:_carrier_queue.submit(item)
    if _carrier_backfill is not None and _carrier_queue is not None and _carrier_queue.enabled and _live_seen and not is_beta:
        if isinstance(entry,dict) and entry.get('event')=='LoadGame':_carrier_backfill.reset()
        try:
            from monitor import monitor
            directory=monitor.currentdir or config.get_str('journaldir') or config.default_journal_dir
        except Exception:directory=config.get_str('journaldir') or getattr(config,'default_journal_dir',None)
        _carrier_backfill.schedule(_carrier_queue,_carrier_tracker,directory,cmdr,state.get('FID') if isinstance(state,dict) else None)
    payload = journal_payload(cmdr, is_beta, system, station, entry, state)
    if overlay_enabled and payload is not None:
        _overlay_data.observe(payload)
    if _queue is None or not _queue.enabled:
        return None
    if payload is not None:
        _queue.enqueue(payload)
    else:
        _queue.note_skipped(entry)
    return None



def cmdr_data(data, is_beta):
    if _module_paused():
        return None
    if _station_queue is None or not _station_queue.enabled:
        return None
    try:
        from companion import SERVER_LIVE
        payload = from_capi(_station_tracker.context, data, SERVER_LIVE, is_beta)
        if payload is not None:
            _station_queue.submit(payload)
    except Exception:
        pass
    return None


def capi_fleetcarrier(data):
    """EDMC's existing callback owns Frontier authentication; nothing is forwarded raw."""
    if _module_paused() or _carrier_queue is None or not _carrier_queue.enabled:return None
    try:
        from companion import SERVER_LIVE
        if getattr(data,'source_host',None)!=SERVER_LIVE:return None
        received=int(time.time()*1000)
        def normalize():
            for payload in _carrier_tracker.capi(data,True,received):_carrier_queue.submit(payload)
            return None
        _carrier_queue.submit(normalize)
    except Exception:pass
    return None
