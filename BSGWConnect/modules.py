"""The five Connect module entries. Existing colonization windows remain independent."""
import tkinter as tk
from tkinter import font as tkfont

from .hud_view import BG, PANEL, FG, GOLD, LINE, MUTED, font_family, load_fonts

TILES = (
    ("colonization", "Колонизация", "Colonization", 0, 0, 1),
    ("powerplay", "PowerPlay", "PowerPlay", 0, 1, 1),
    ("bgs", "BGS", "BGS", 1, 0, 1),
    ("exploration", "Исследования", "Exploration", 1, 1, 1),
    ("diagnostics", "Диагностика", "Diagnostics", 2, 0, 2),
)


def fonts(parent):
    # Register the same private Windows fonts used by the existing HUD.
    try:
        load_fonts()
        family = font_family(parent)
    except (OSError, AttributeError):
        family = font_family(parent, 'segoe-ui')
    try:
        normal = tkfont.Font(root=parent, family=family, size=-15)
        heading = tkfont.Font(root=parent, family=family, size=-20, weight="bold")
    except tk.TclError:
        if family != 'Montserrat':
            raise
        family = font_family(parent, 'segoe-ui')
        normal = tkfont.Font(root=parent, family=family, size=-15)
        heading = tkfont.Font(root=parent, family=family, size=-20, weight="bold")
    parent._bsgw_module_fonts = (normal, heading)
    parent._bsgw_module_font_family = normal.actual("family")
    return normal, heading


def apply_fonts(parent):
    """Change only this plugin's existing widgets' family, preserving size/style.

    Never mutate EDMC's shared named fonts or ttk styles.
    """
    from tkinter import ttk
    family = fonts(parent)[0].actual('family')
    cache = getattr(parent, '_bsgw_local_fonts', {})
    parent._bsgw_local_fonts = cache
    style = ttk.Style(master=parent)

    def visit(widget):
        keys = widget.keys()
        if 'font' in keys:
            original = widget.cget('font') or 'TkDefaultFont'
        elif 'style' in keys:
            original_style = widget.cget('style') or widget.winfo_class()
            original = style.lookup(original_style, 'font') or 'TkDefaultFont'
        else:
            original = None
        if original:
            try:
                attributes = tkfont.nametofont(str(original), root=parent).configure()
            except tk.TclError:
                attributes = tkfont.Font(root=parent, font=original).configure()
                # Tcl's `font actual` converts pixel sizes to points. Retain the
                # explicitly requested unit/sign in tuple font descriptors.
                parts = parent.tk.splitlist(original)
                if len(parts) > 1:
                    try:
                        attributes['size'] = int(parts[1])
                    except (TypeError, ValueError):
                        pass
            attributes['family'] = family
            key = tuple(sorted(attributes.items()))
            if key not in cache:
                cache[key] = tkfont.Font(root=parent, **attributes)
            if 'font' in keys:
                widget.configure(font=cache[key])
            else:
                local_style = 'BSGW' + str(id(widget)) + '.' + original_style
                style.configure(local_style, font=cache[key])
                widget.configure(style=local_style)
        for child in widget.winfo_children():
            visit(child)
    visit(parent)


def launcher(parent, callbacks, version, english=False):
    window = tk.Toplevel(parent)
    window.title(f"BSGW Connect · {version}")
    window.configure(bg=BG)
    window.minsize(360, 240)
    if parent.state() != "withdrawn":
        window.transient(parent)
    normal, heading = fonts(window)
    top=tk.Frame(window,bg=BG)
    top.pack(fill="x",padx=12,pady=(12,4))
    tk.Label(top,text="BSGW Connect",bg=BG,fg=GOLD,font=heading,anchor="w").pack(side="left")
    if callbacks.get("navigation"):
        tk.Button(top,text="Navigation" if english else "Навигация",font=normal,bg=PANEL,fg=FG,
                  command=callbacks["navigation"]).pack(side="right")
    body = tk.Frame(window, bg=BG)
    body.pack(fill="both", expand=True, padx=8, pady=8)
    for col in range(2):
        body.columnconfigure(col, weight=1, uniform="module")
    for row in range(3):
        body.rowconfigure(row, weight=1)
    window._bsgw_tiles = {}
    for key, russian, translated, row, column, span in TILES:
        callback = callbacks.get(key)
        tile = tk.Button(body, text=translated if english else russian, command=callback,
                         font=normal, bg=PANEL, fg=FG, disabledforeground=MUTED,
                         activebackground=LINE, activeforeground=GOLD,
                         state="normal" if callback else "disabled", padx=8, pady=12)
        tile.grid(row=row, column=column, columnspan=span, sticky="nsew", padx=4, pady=4)
        window._bsgw_tiles[key] = tile
    return window


def powerplay_settings(parent, enabled, change_enabled, status, english=False, mark=None, *, available=True):
    window = tk.Toplevel(parent)
    window.title("BSGW Connect · PowerPlay")
    window.configure(bg=BG)
    normal, heading = fonts(window)
    tk.Label(window, text="PowerPlay", bg=BG, fg=GOLD, font=heading).pack(anchor="w", padx=12, pady=8)
    consent = tk.BooleanVar(window, value=enabled)
    label = ("Share PowerPlay observations including rank, merits, cargo, trade, combat and mining. Changes apply immediately. Server history is retained." if english
             else "Передавать наблюдения PowerPlay, включая ранг, мериты, партии, торговлю, бой и добычу. Изменение действует сразу. История на сервере сохраняется.")
    def change():
        change_enabled(consent.get())
        if not available:
            choice.configure(state="disabled")
    choice = tk.Checkbutton(window, text=label, variable=consent, command=change,
                            font=normal, bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG,
                            activeforeground=FG, anchor="w", wraplength=345, justify="left")
    choice.pack(fill="x", padx=12)
    if not available:
        if not enabled:
            choice.configure(state="disabled")
        tk.Label(window, text="Check key and module availability in Connect settings." if english else
                 "Проверьте ключ и доступность модуля в настройках Connect.",
                 bg=BG, fg=MUTED, font=normal, wraplength=345).pack(padx=12)
    if mark:
        tk.Label(window,text="Private Rhino extraction fixes. Only confirmed marks are public." if english else
                 "Координаты добычи Rhino передаются приватно. Публичны только подтверждённые отметки.",
                 bg=BG,fg=MUTED,font=normal,wraplength=345,justify="left").pack(padx=12)
        tk.Button(window,text="Mark deposit" if english else "Отметить залежь",font=normal,command=mark,bg=PANEL,fg=FG).pack()
    note = tk.Label(window, bg=BG, fg=MUTED, font=normal, anchor="w", justify="left", wraplength=345)
    note.pack(fill="x", padx=12, pady=8)
    timer = None

    def refresh():
        nonlocal timer
        note.configure(text=status())
        timer = window.after(750, refresh)

    def close(event):
        if event.widget is window and timer is not None:
            try:
                window.after_cancel(timer)
            except tk.TclError:
                pass

    window.bind("<Destroy>", close, add="+")
    refresh()
    return window


def mark_dialog(parent,lane):
    from tkinter import ttk,messagebox
    draft=lane.draft_mark() if lane else None
    if not draft or not draft[2]:
        messagebox.showwarning("Rhino","Нужны согласие PowerPlay, подключение, управление Rhino и свежие координаты на текущем теле.",parent=parent)
        return
    window=tk.Toplevel(parent)
    window.title("Rhino · Отметить залежь")
    window.configure(bg=BG)
    normal,_=fonts(window)
    _,point,options=draft
    tk.Label(window,bg=BG,fg=FG,font=normal,wraplength=390,justify="left",
             text=f"Система {point['systemAddress']} · тело {point['bodyId']}\n{point['latitude']}°, {point['longitude']}°\n"
             "Сверьте основной минерал в игре. После подтверждения место, минерал и дата будут общедоступны без имени пилота.").pack(padx=16,pady=12)
    box=ttk.Combobox(window,state="readonly",values=options,font=normal,width=32)
    box.pack()
    fields={}
    for key,label in (("remaining","Остаток, т"),("density","Плотность"),("rigs","Места под буровые")):
        row=tk.Frame(window,bg=BG)
        row.pack(fill="x",padx=12,pady=2)
        tk.Label(row,text=label+" (необязательно)",font=normal,bg=BG,fg=MUTED).pack(side="left")
        fields[key]=tk.Entry(row,font=normal,width=10)
        fields[key].pack(side="right")
    selected=(lane.operation or {}).get("definition") or {}
    def confirm(condition=None):
        import math
        props={}
        try:
            for key,field in fields.items():
                if field.get().strip() and (not condition or key=="remaining"):
                    value=(int if key=="rigs" else float)(field.get().replace(",","."))
                    if not math.isfinite(value) or not 0<=value<=(100000 if key=="rigs" else 10**12):
                        raise ValueError
                    props[key]=value
        except (ValueError,OverflowError):
            return messagebox.showwarning("Rhino","Проверьте измерения или оставьте поля пустыми.",parent=window)
        if condition:
            props.update(condition=condition,depositId=selected["depositId"])
        if not condition and box.get() not in options:
            return
        if lane.publish_mark(draft,selected["commodityId"] if condition else box.get(),**props):
            window.destroy()
            messagebox.showinfo("Rhino","Отметка поставлена в очередь PowerPlay.",parent=parent)
        else:
            messagebox.showwarning("Rhino","Отметка не отправлена. Проверьте согласие и положение.",parent=window)
    tk.Button(window,text="Подтвердить и опубликовать",command=confirm,bg=PANEL,fg=FG,font=normal).pack(pady=12)

    if (selected.get("depositId") and selected.get("commodityId") in options and selected.get("bodyId")==point["bodyId"]
            and selected.get("originSystemAddress")==point["systemAddress"]):
        tk.Label(window,bg=BG,fg=FG,font=normal,text="Сообщить о выбранной залежи "+selected["commodityId"]+
                 "\n"+selected["depositId"]).pack()
        for condition,label in (("depleted","Подтвердить истощение"),("mined","Подтвердить добычу")):
            tk.Button(window,text=label,command=lambda c=condition:confirm(c),font=normal,bg=PANEL,fg=FG).pack(pady=3)


def navigation_dialog(parent, nav, overlay):
    """The launcher and HUD share the same local editor, independent of telemetry."""
    from .planetary import target
    from tkinter import messagebox
    if not nav or not nav.owner:
        messagebox.showinfo("Навигация", "Дождитесь загрузки пилота в игре.", parent=parent)
        return
    owner = nav.owner
    window = tk.Toplevel(parent)
    window.title("BSGW Connect · Навигация")
    window.configure(bg=BG, padx=14, pady=12)
    normal, heading = fonts(window)
    window.columnconfigure(1, weight=1)
    def label(row, value, color=FG):
        widget=tk.Label(window,text=value,fg=color,bg=BG,font=heading if not row else normal,
                        anchor="w",justify="left",wraplength=430)
        widget.grid(row=row,column=0,columnspan=2,sticky="ew",pady=4)
        return widget
    label(0,"Планетарная навигация",GOLD)
    label(1,("Текущее тело · "+str(nav.context[2])) if nav.context else "Текущее тело не определено",MUTED)
    current=nav.goal or {}
    fields={}
    for i,(key,title) in enumerate((("name","Название"),("systemAddress","SystemAddress"),
                                    ("bodyId","BodyID"),("latitude","Широта, °"),("longitude","Долгота, °")),2):
        tk.Label(window,text=title,bg=BG,fg=FG,font=normal).grid(row=i,column=0,sticky="w")
        entry=tk.Entry(window,font=normal,bg=PANEL,fg=FG,insertbackground=FG,width=27)
        entry.grid(row=i,column=1,sticky="ew",padx=(10,0),pady=4)
        entry.insert(0,str(current.get(key,"")))
        fields[key]=entry
    def use_body():
        if nav.owner==owner and nav.context:
            for field,value in zip(("systemAddress","bodyId"),nav.context):
                fields[field].delete(0,"end")
                fields[field].insert(0,str(value))
    if not current:
        use_body()
    notice=label(7,nav.error or ("Включите оверлей в настройках Connect." if not overlay.data.enabled
                   else "Цель хранится локально. Автопилот не используется."),MUTED)
    def apply(kind):
        if nav.owner!=owner:
            window.destroy()
            return
        try:
            if kind=="edit":
                vals={k:v.get().strip() for k,v in fields.items()}
                goal=target(vals["systemAddress"],int(vals["bodyId"]),float(vals["latitude"].replace(",",".")),
                            float(vals["longitude"].replace(",",".")),vals["name"])
            elif kind=="remote":
                if not nav.remote or nav.remote!=remote:
                    notice.configure(text="Операция изменилась. Откройте настройки заново.")
                    return
                goal=remote
            else:
                goal=None
            nav.select(goal)
        except ValueError:
            notice.configure(text="Проверьте имя, ID, широту от −90 до 90° и долготу от −180 до 180°.",fg=GOLD)
            return
        except OSError:
            notice.configure(text=nav.error,fg=GOLD)
            return
        overlay.show_supply=False
        overlay.drawn=None
        window.destroy()
    def button(row,col,text,command):
        tk.Button(window,text=text,command=command,bg=PANEL,fg=GOLD,font=normal).grid(
            row=row,column=col,sticky="ew",pady=3,padx=2)
    if nav.context:
        button(8,0,"Текущее тело",use_body)
    remote=nav.remote
    if remote:
        button(8,1,"Из операции · "+remote["name"],lambda:apply("remote"))
    if current:
        button(9,0,"Отменить цель",lambda:apply("cancel"))
    button(9,1,"Назначить вручную",lambda:apply("edit"))
    window.lift()
    fields["name"].focus_set()
    return window
