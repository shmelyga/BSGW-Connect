"""BSGW Connect 0.1.1 alpha: voluntary colonisation telemetry for EDMC.

Install the entire BSGWConnect folder in EDMC's third-party plugin directory.
EDMC's built-in EDDN exporter remains the sole EDDN sender.
"""

from __future__ import annotations

from pathlib import Path
import os
import tkinter as tk
import queue
import threading
import webbrowser

import myNotebook as nb
from config import config

from .client import JournalQueue, journal_payload
from .overlay import OverlayData, OverlayWindow, target_key, fetch_connect_targets
from .station_client import StationQueue, StationTracker, from_capi, from_market_file
from .updater import ManualUpdateChecker, DOWNLOAD_PAGE


VERSION = "0.1.1-alpha.16"
_CONTROL = None
_SOURCE = "BSGWConnectOverlaySource"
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
_market_file_var = None
_STATIONS = "BSGWConnectStationMarketsEnabled"
_MARKET_FILE = "BSGWConnectMarketFile"


def _market_file():
    return config.get_str(_MARKET_FILE) or str(Path.home() / "Saved Games" / "Frontier Developments" / "Elite Dangerous" / "Market.json")
_overlay_data = None
_overlay_window = None
_overlay_vars = {}
_OVERLAY = 'BSGWConnectOverlay'
_OVERLAY_FIELDS = {'system': '', 'market': '', 'pad': 'L', 'opacity': '82',
                   'scale': '100', 'x': '24', 'y': '72', 'interact': 'F10', 'collapse': 'F9', 'prev': 'off', 'next': 'off', 'sort': 'near'}


def _overlay_option(key):
    return config.get_str(_OVERLAY + key) or _OVERLAY_FIELDS[key]


def _module_paused():
    # Missing key migrates existing installations without changing their opt-ins.
    return bool(config.get_int(_PAUSED))


def _configure_overlay():
    if _overlay_data is None:
        return
    target = target_key(_overlay_option('system'), _overlay_option('market'))
    _overlay_data.configure(not _module_paused() and bool(config.get_int(_OVERLAY)), target, _overlay_option('pad'))
    if _overlay_window is not None:
        values = []
        for key in ('opacity', 'scale', 'x', 'y'):
            try:
                values.append(int(_overlay_option(key)))
            except ValueError:
                values.append(int(_OVERLAY_FIELDS[key]))
        _overlay_window.configure(_english(), *values)
        _overlay_window.configure_hotkeys(*(_overlay_option(k) for k in ("interact", "collapse", "prev", "next")))
        _overlay_window.configure_sort(_overlay_option("sort"), _save_overlay_sort)
        _overlay_window.source = config.get_str(_SOURCE) or "manual"


def _save_overlay_sort(value):
    config.set(_OVERLAY + "sort", value)
    if "sort" in _overlay_vars:
        _overlay_vars["sort"].set(value)


def _plain_frame(parent):
    """Unlike nb.Frame, this frame does not pre-grid a spacer child."""
    from tkinter import ttk
    style = parent.cget("style") or "TFrame"
    return ttk.Frame(parent, style=style)


def plugin_app(parent):
    global _overlay_window
    if _overlay_data is not None:
        _overlay_window = OverlayWindow(parent.winfo_toplevel(), _overlay_data)
        _configure_overlay()
        _overlay_window.start()
    # EDMC themes the classic Tk widgets returned by plugin_app automatically.
    # myNotebook widgets are intended for the light preferences notebook.
    frame = tk.Frame(parent)
    tk.Button(frame, text="BSGW Connect", command=lambda: _open_control(parent.winfo_toplevel())).grid(row=0, column=0, sticky="w", padx=4, pady=2)
    tk.Label(frame, text="v" + VERSION).grid(row=0, column=1, sticky="w", padx=(2, 4), pady=2)
    return frame


def _open_control(parent):
    from tkinter import ttk
    global _CONTROL
    if _CONTROL is not None and _CONTROL.winfo_exists():
        _CONTROL.deiconify()
        _CONTROL.lift()
        return
    window = tk.Toplevel(parent)
    _CONTROL = window
    window.title("BSGW Connect · " + VERSION)
    window.transient(parent)
    frame = ttk.Frame(window, padding=8)
    frame.pack(fill="both", expand=True)
    if _overlay_window:
        _overlay_window.register_settings(window)
    sources = {"manual": _label("Вручную / последнее депо", "Manual / latest depot"),
               "personal": _label("Мои стройки", "My depots"),
               "fleet": _label("Стройки эскадры", "Squadron depots")}
    source = tk.StringVar(value=sources.get(config.get_str(_SOURCE), sources["manual"]))
    system = tk.StringVar(value=_overlay_option("system"))
    market = tk.StringVar(value=_overlay_option("market"))
    enabled = tk.BooleanVar(value=bool(config.get_int(_OVERLAY)))
    selection = tk.StringVar()
    message = tk.StringVar(value="")
    results = queue.Queue()
    available = {}
    choices = []
    busy = False
    list_token = None
    timers = {}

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

    def scope():
        return next((k for k, v in sources.items() if v == source.get()), "manual")

    def populate(event=None):
        choices[:] = available.get(scope(), [])
        picker.configure(values=[key[0] + " · " + name + " · #" + key[1] for key, name in choices])
        selection.set("")
        if scope() != "manual":
            message.set(_label("Выберите стройку из списка", "Select a depot"))
        else:
            message.set(_label("Пустые поля — последнее депо", "Empty fields: latest depot"))

    def choose(event=None):
        idx = picker.current()
        if 0 <= idx < len(choices):
            key, _ = choices[idx]
            system.set(key[0])
            market.set(key[1])

    def refresh():
        nonlocal busy, list_token
        if busy:
            return
        if _module_paused():
            message.set(_label("Модуль приостановлен. Включите его в настройках EDMC.", "Module paused. Enable it in EDMC settings."))
            return
        token = config.get_str(_TOKEN) or ""
        if not token:
            message.set(_label("Укажите личный ключ в настройках EDMC", "Set the personal key in EDMC settings"))
            return
        busy = True
        list_token = None
        available.clear()
        populate()
        message.set(_label("Загрузка…", "Loading…"))
        def worker():
            try:
                results.put((token, fetch_connect_targets(token)))
            except Exception:
                results.put((token, None))
        threading.Thread(target=worker, daemon=True, name="BSGW target list").start()
        def receive():
            nonlocal busy, list_token
            if not window.winfo_exists():
                return
            try:
                used, data = results.get_nowait()
            except queue.Empty:
                later("receive", 100, receive)
                return
            busy = False
            available.clear()
            if _module_paused() or used != (config.get_str(_TOKEN) or "") or data is None:
                populate()
                message.set(_label("Список недоступен. Проверьте ключ и сервер.", "List unavailable. Check key and server."))
                return
            list_token = used
            available.update(data)
            populate()
        later("receive", 100, receive)

    def current():
        target = _overlay_data.snapshot()[0] if _overlay_data else None
        if target:
            source.set(sources["manual"])
            populate()
            system.set(target[0])
            market.set(target[1])

    def copy(value):
        if value:
            try:
                window.clipboard_clear()
                window.clipboard_append(value)
                message.set(_label("Скопировано", "Copied"))
            except tk.TclError:
                message.set(_label("Буфер обмена недоступен", "Clipboard unavailable"))

    def apply():
        kind = scope()
        key = target_key(system.get(), market.get())
        idx = picker.current()
        if kind != "manual" and (list_token != (config.get_str(_TOKEN) or "")
                or not key or not 0 <= idx < len(choices) or key != choices[idx][0]):
            message.set(_label("Сначала выберите активную стройку", "Select an active depot first"))
            return
        if not key and (system.get().strip() or market.get().strip()):
            message.set(_label("Укажите систему и MarketID", "Enter system and MarketID"))
            return
        config.set(_OVERLAY, int(enabled.get()))
        config.set(_OVERLAY + "system", key[0] if key else "")
        config.set(_OVERLAY + "market", key[1] if key else "")
        config.set(_SOURCE, kind)
        _configure_overlay()
        message.set(_label("Стройка сохранена. Модуль приостановлен.", "Target saved. Module paused.") if _module_paused() else _label("Стройка закреплена. HUD обновлён.", "Target saved. HUD updated."))

    ttk.Label(frame, text=_label("Источник задачи", "Task source")).grid(row=0, column=0, sticky="w")
    source_box = ttk.Combobox(frame, textvariable=source, values=list(sources.values()), state="readonly", width=27)
    source_box.grid(row=0, column=1, sticky="ew")
    source_box.bind("<<ComboboxSelected>>", populate)
    picker = ttk.Combobox(frame, textvariable=selection, state="readonly", width=48)
    picker.grid(row=1, column=0, columnspan=2, sticky="ew", pady=3)
    picker.bind("<<ComboboxSelected>>", choose)
    ttk.Button(frame, text=_label("Обновить список", "Refresh list"), command=refresh).grid(row=2, column=0, sticky="w")
    ttk.Button(frame, text=_label("Текущая стройка HUD", "Current HUD depot"), command=current).grid(row=2, column=1, sticky="e")
    for row, title, var in ((3, _label("Система", "System"), system), (4, "MarketID", market)):
        ttk.Label(frame, text=title).grid(row=row, column=0, sticky="w")
        line = ttk.Frame(frame)
        line.grid(row=row, column=1, sticky="ew")
        ttk.Entry(line, textvariable=var, width=30).pack(side="left", fill="x", expand=True)
        ttk.Button(line, text=_label("Копировать", "Copy"), command=lambda v=var: copy(v.get())).pack(side="left", padx=2)
    ttk.Checkbutton(frame, text=_label("Оверлей включён", "Overlay enabled"), variable=enabled).grid(row=5, column=0, sticky="w")
    ttk.Button(frame, text=_label("Применить", "Apply"), command=apply).grid(row=5, column=1, sticky="e")
    ttk.Label(frame, textvariable=message, wraplength=400).grid(row=6, column=0, columnspan=2, sticky="w")
    status = ttk.Label(frame, wraplength=400)
    status.grid(row=7, column=0, columnspan=2, sticky="w")
    def update_status():
        nonlocal list_token
        if not window.winfo_exists():
            return
        target = _overlay_data.snapshot()[0] if _overlay_data else None
        if list_token is not None and list_token != (config.get_str(_TOKEN) or ""):
            list_token = None
            available.clear()
            populate()
            message.set(_label("Ключ изменён. Обновите список.", "Key changed. Refresh list."))
        count = _queue.snapshot()["queued"] if _queue else 0
        status.configure(text=_label("Текущая цель: ", "Current target: ") + (" / ".join(target) if target else "—")
                         + _label(" · очередь Journal: ", " · Journal queue: ") + str(count))
        later("status", 1000, update_status)
    frame.columnconfigure(1, weight=1)
    populate()
    update_status()
    if scope() != "manual":
        refresh()


def _english():
    return bool(config.get_int(_ENGLISH))


def _label(ru, en):
    return en if _english() else ru


def plugin_start3(plugin_dir):
    global _queue, _overlay_data, _station_queue, _updater
    _updater = ManualUpdateChecker(VERSION)
    _overlay_data = OverlayData()
    _configure_overlay()
    # Avoid undocumented EDMC config.app_dir_path. Windows LocalAppData is
    # stable across EDMC updates and separate from the replaceable plugin folder.
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    folder = (Path(local_appdata) / "EDMarketConnector" / "BSGWConnect"
              if local_appdata else Path(plugin_dir))
    _station_queue = StationQueue(folder / "pending-stations.json")
    _station_queue.configure(bool(config.get_int(_STATIONS)), config.get_str(_TOKEN) or "", paused=_module_paused())
    _queue = JournalQueue(folder / "pending-journal.json")
    _queue.configure(enabled=bool(config.get_int(_ENABLED)), token=config.get_str(_TOKEN) or "", paused=_module_paused())
    return "BSGW Connect"


def plugin_stop():
    global _queue, _overlay_window, _overlay_data, _station_queue, _CONTROL, _updater
    if _CONTROL is not None:
        try:
            _CONTROL.destroy()
        except tk.TclError:
            pass
        _CONTROL = None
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
    global _enabled_var, _english_var, _token_var, _status_label, _station_var, _market_file_var, _module_var
    frame = nb.Frame(parent)
    if _overlay_window is not None:
        _overlay_window.register_settings(frame)
    _enabled_var = tk.IntVar(value=int(bool(config.get_int(_ENABLED))))
    _english_var = tk.IntVar(value=int(_english()))
    _token_var = tk.StringVar(value=config.get_str(_TOKEN) or "")
    _module_var = tk.IntVar(value=int(not _module_paused()))

    nb.Label(frame, text="BSGW Connect · " + _label("Версия ", "Version ") + VERSION).grid(row=1, column=0, sticky="w", padx=8, pady=(6, 3))
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(2, weight=1)
    pages = {name: _plain_frame(frame) for name in ("home", "general", "colony", "hud", "keys", "bgs", "power", "explore")}
    def show(name):
        for page in pages.values():
            page.grid_remove()
        pages[name].grid(row=2, column=0, sticky="nw")
        if name == "general":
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
        ("power", "PowerPlay", _label("В разработке", "Coming later")),
        ("explore", _label("Исследования", "Exploration"), _label("В разработке", "Coming later")),
    )
    for index, (name, title, desc) in enumerate(modules):
        tile = _plain_frame(home)
        tile.grid(row=index // 2, column=index % 2, sticky="nsew", padx=4, pady=4)
        nb.Button(tile, text=title, width=24, command=lambda n=name: show(n)).pack(fill="x")
        nb.Label(tile, text=desc).pack(anchor="w", padx=4)
        if name == "colony":
            nb.Checkbutton(tile, text=_label("Модуль включён", "Module enabled"), variable=_module_var).pack(anchor="w")
        else:
            nb.Checkbutton(tile, text=_label("Выключен", "Disabled"), state="disabled").pack(anchor="w")
            back(pages[name], title)
            nb.Label(pages[name], text=_label("Модуль ещё не подключён.", "Module not implemented yet.")).grid(row=1, column=0, sticky="w", padx=8)
    nb.Button(home, text=_label("Общие настройки", "General settings"), command=lambda: show("general")).grid(row=2, column=0, columnspan=2, sticky="ew", padx=4, pady=5)
    nb.Label(home, text=_label("Изменения применяются при сохранении настроек EDMC.", "Changes apply when EDMC settings are saved."), wraplength=420).grid(row=3, column=0, columnspan=2, sticky="w", padx=8)
    home.columnconfigure(0, weight=1)
    home.columnconfigure(1, weight=1)
    back(general, _label("Общие настройки", "General settings"))
    back(colony, _label("Колонизация", "Colonisation"))
    back(hud, _label("Отображение HUD", "HUD display"), "colony")
    back(keys, _label("Управление HUD", "HUD controls"), "colony")
    nb.Checkbutton(colony, text=_label("Модуль включён", "Module enabled"), variable=_module_var).grid(row=1, column=0, columnspan=2, sticky="w", padx=8)
    nb.Label(colony, text=_label("Пауза сохраняет очередь и согласия на передачу.", "Pausing preserves queues and upload consents."), wraplength=420).grid(row=2, column=0, columnspan=2, sticky="w", padx=8)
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
    _status_label = nb.Label(general, text="", justify="left", wraplength=480)
    _status_label.grid(row=7, column=0, columnspan=2, sticky="w", padx=8, pady=(3, 3))
    nb.Button(general, text=_label("Обновить статус", "Refresh status"), command=_refresh_status)\
        .grid(row=8, column=0, sticky="w", padx=8, pady=(0, 8))
    links = _plain_frame(general)
    links.grid(row=9, column=0, columnspan=2, sticky="w", padx=8)
    nb.Button(links, text=_label("Сайт CIC", "CIC website"), command=lambda: webbrowser.open("https://bsgw-75.ru/")).pack(side="left", padx=(0, 4))
    nb.Button(links, text="GitHub", command=lambda: webbrowser.open("https://github.com/shmelyga/BSGW-Connect")).pack(side="left")
    _update_panel(home, row=4)
    nb.Checkbutton(colony, text=_label("Отправлять стройки и сдачи в BSGW CIC",
                                     "Upload depots and contributions to BSGW CIC"),
                   variable=_enabled_var).grid(row=3, column=0, columnspan=2, sticky="w", padx=8)
    _station_var = tk.IntVar(value=int(bool(config.get_int(_STATIONS))))
    _market_file_var = tk.StringVar(value=_market_file())
    nb.Checkbutton(colony, text=_label("Передавать посещения и рынки в BSGW CIC",
                                     "Upload station visits and markets to BSGW CIC"),
                   variable=_station_var).grid(row=4,column=0,columnspan=2,sticky="w",padx=8)
    nb.Label(colony,text=_label("Файл рынка (если папка Journal перенесена)", "Market file (if Journal folder relocated)"),
             wraplength=460).grid(row=5,column=0,columnspan=2,sticky="w",padx=8)
    nb.EntryMenu(colony,textvariable=_market_file_var,width=48).grid(row=6,column=0,columnspan=2,sticky="ew",padx=8)
    _overlay_vars["enabled"] = tk.IntVar(value=int(bool(config.get_int(_OVERLAY))))
    nb.Checkbutton(hud, text=_label("Игровой оверлей стройки (Windows, запросы CIC)",
                                     "Construction overlay (Windows, CIC lookups)"),
                   variable=_overlay_vars["enabled"]).grid(row=1, column=0, columnspan=2, sticky="w", padx=8)
    nb.Label(hud, text=_label("Пустые система и MarketID — последнее депо. Клавиша взаимодействия включает мышь HUD; повторное нажатие выключает.",
                                "Empty system and MarketID: last depot. Interaction key toggles HUD mouse mode."),
             wraplength=460).grid(row=2, column=0, columnspan=2, sticky="w", padx=8)
    for row, (key, title) in enumerate((
        ("system", _label("Система (закрепить)", "System (pin)")),
        ("market", "MarketID"), ("pad", _label("Площадка (any / M / L)", "Pad (any / M / L)")),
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
    for page in (general, colony, hud, keys):
        page.columnconfigure(0, weight=1)
    show("home")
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


def _refresh_status():
    """Called only by Tk's UI thread, never by the sender thread."""
    if _status_label is None or _queue is None:
        return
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
            text += _label("\nЦиклы HUD: ", "\nHUD ticks: ") + str(hud.ticks)
            if hud.game and hud.game.last_game_probe:
                text += " · " + hud.game.last_game_probe
        if hud and hud.last_error:
            text += "\n" + hud.last_error
    _status_label.configure(text=text)


def prefs_changed(cmdr, is_beta):
    if _enabled_var is None or _english_var is None or _token_var is None:
        return
    if _module_var is not None:
        config.set(_PAUSED, int(not bool(_module_var.get())))
    config.set(_ENABLED, int(bool(_enabled_var.get())))
    config.set(_ENGLISH, int(bool(_english_var.get())))
    config.set(_TOKEN, _token_var.get().strip())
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
    if _queue is not None:
        _queue.configure(enabled=bool(config.get_int(_ENABLED)), token=config.get_str(_TOKEN) or "", paused=_module_paused())
        _refresh_status()


def journal_entry(cmdr, is_beta, system, station, entry, state):
    if _module_paused():
        return None
    if _overlay_data is not None and not is_beta:
        _overlay_data.observe_cargo(cmdr, entry, state)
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
    if (_queue is None or not _queue.enabled) and not overlay_enabled:
        return None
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
