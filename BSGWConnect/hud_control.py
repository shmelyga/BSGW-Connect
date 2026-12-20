"""One native Connect window. Existing target/participation handlers are composed in load.py."""
from .hud_data import display_site_name
import copy
import json
import time
from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk
import tkinter.font as tkfont
from .hud_view import BG,PANEL,FG,MUTED,GOLD,LINE,CYAN,font_family,load_fonts,px,fmt
from .hud_settings import FONT,PREFERENCES,font_preference,preferences
from .overlay import parse_hotkey

def shell(parent,owner,config,version):
    window=tk.Toplevel(parent);window.title('BSGW Connect · '+version);window.configure(bg=BG)
    if parent.state()!='withdrawn':window.transient(parent)
    window.geometry('460x760');window.minsize(360,360)
    choice=font_preference(config)
    if choice=='montserrat':
        try:load_fonts()
        except (OSError,AttributeError):
            if owner:owner.note_warning('font_load_unavailable')
    family=font_family(window,choice)
    try:
        font=tkfont.Font(root=window,family=family,size=-14);bold=tkfont.Font(root=window,family=family,size=-16,weight='bold')
    except tk.TclError:
        if choice!='montserrat':raise
        if owner:owner.note_warning('font_original_failed')
        family=font_family(window,'segoe-ui')
        font=tkfont.Font(root=window,family=family,size=-14);bold=tkfont.Font(root=window,family=family,size=-16,weight='bold')
    window._bsgw_fonts=(font,bold)
    def frame(master,**kw):
        padding=kw.pop('padding',0);kw.setdefault('bg',BG)
        return tk.Frame(master,padx=padding,pady=padding,**kw)
    def label(master,**kw):
        for key,value in dict(bg=BG,fg=FG,font=font,anchor='w',justify='left').items():kw.setdefault(key,value)
        return tk.Label(master,**kw)
    def button(master,**kw):
        for key,value in dict(bg=PANEL,fg=FG,font=font,activebackground=LINE,activeforeground=GOLD,relief='solid',bd=1,highlightthickness=0,padx=6,pady=3,takefocus=False).items():kw.setdefault(key,value)
        return tk.Button(master,**kw)
    def check(master,**kw):
        for key,value in dict(bg=BG,fg=FG,font=font,activebackground=BG,activeforeground=GOLD,selectcolor=PANEL,highlightthickness=0,anchor='w',justify='left',wraplength=390,takefocus=False).items():kw.setdefault(key,value)
        return tk.Checkbutton(master,**kw)
    def entry(master,**kw):
        for key,value in dict(bg=PANEL,fg=FG,font=font,insertbackground=FG,relief='solid',bd=1,highlightthickness=0).items():kw.setdefault(key,value)
        return tk.Entry(master,**kw)
    style=ttk.Style(window)
    # Scoped combobox elements, never switch EDMC's theme/default widget styles.
    try:
        for tail in ('field','downarrow','padding','textarea'):
            name='BSGWHUD22.Combo.'+tail
            if name not in style.element_names():style.element_create(name,'from','clam','Combobox.'+tail)
        style.layout('BSGWHUD22.TCombobox',[('BSGWHUD22.Combo.field',{'sticky':'nswe','children':[('BSGWHUD22.Combo.downarrow',{'side':'right','sticky':'ns'}),('BSGWHUD22.Combo.padding',{'expand':1,'sticky':'nswe','children':[('BSGWHUD22.Combo.textarea',{'sticky':'nswe'})]})]})])
        style.configure('BSGWHUD22.TCombobox',font=font,fieldbackground=PANEL,background=PANEL,foreground=FG,arrowcolor=CYAN,bordercolor=LINE,padding=3)
        style.map('BSGWHUD22.TCombobox',fieldbackground=[('readonly',PANEL)],foreground=[('readonly',FG)])
    except tk.TclError:pass
    def combo(master,**kw):
        kw['width']=min(30,int(kw.get('width',30)));kw.setdefault('font',font);kw.setdefault('style','BSGWHUD22.TCombobox')
        return ttk.Combobox(master,**kw)
    widgets=SimpleNamespace(Frame=frame,Label=label,Button=button,Checkbutton=check,Entry=entry,Combobox=combo,font=font)
    top=frame(window,padding=10);top.pack(fill='x');label(top,text='BSGW CONNECT',font=bold,fg=GOLD).pack(side='left');label(top,text=version,fg=MUTED).pack(side='right')
    bar=frame(window);bar.pack(fill='x');stack=frame(window);stack.pack(fill='both',expand=True)
    pages={};buttons={}
    def select(section):
        section=section if section in pages else 'supply'
        for key,page in pages.items():
            page.outer.pack_forget();buttons[key].configure(bg=PANEL if key==section else BG,fg=GOLD if key==section else FG)
        pages[section].outer.pack(fill='both',expand=True);window._bsgw_section=section
    def page():
        outer=frame(stack);canvas=tk.Canvas(outer,bg=BG,highlightthickness=0,bd=0);scroll=tk.Scrollbar(outer,command=canvas.yview);scroll.pack(side='right',fill='y');canvas.pack(side='left',fill='both',expand=True);canvas.configure(yscrollcommand=scroll.set)
        inner=frame(canvas,padding=10);item=canvas.create_window(0,0,window=inner,anchor='nw');inner.columnconfigure(0,weight=1)
        canvas.bind('<Configure>',lambda event:canvas.itemconfigure(item,width=max(1,int(event.width))))
        def region(event=None):
            box=canvas.bbox('all')
            if box:canvas.configure(scrollregion=tuple(int(x) for x in box))
        inner.bind('<Configure>',region)
        def wheel(event):
            if outer.winfo_ismapped() and not isinstance(event.widget,tk.Scale):canvas.yview_scroll(-int(event.delta/120) or (-1 if event.delta>0 else 1),'units');return 'break'
        window.bind('<MouseWheel>',wheel,add='+')
        return SimpleNamespace(outer=outer,inner=inner,canvas=canvas)
    for key,title in [('supply','Снабжение'),('hud','HUD'),('diagnostics','Диагностика')]:
        pages[key]=page();buttons[key]=button(bar,text=title,command=lambda k=key:select(k));buttons[key].pack(side='left',fill='x',expand=True)
    window._bsgw_select=select;window._bsgw_pages=pages;select('supply')
    footer=frame(pages['supply'].outer,padding=6)
    footer.pack(side='bottom',fill='x',before=pages['supply'].outer.pack_slaves()[0])
    return SimpleNamespace(window=window,widgets=widgets,supply_footer=footer,supply=pages['supply'].inner,hud=pages['hud'].inner,diagnostics=pages['diagnostics'].inner,select=select,font=font)

class Form:
    def __init__(self,parent,window,widgets):self.parent=parent;self.window=window;self.w=widgets;self.row=0;parent.columnconfigure(1,weight=1)
    def title(self,text):
        self.w.Label(self.parent,text=text,fg=GOLD,wraplength=390).grid(row=self.row,column=0,columnspan=2,sticky='w',pady=(10,5));self.row+=1
    def option(self,title,choices,value):
        self.w.Label(self.parent,text=title,wraplength=170).grid(row=self.row,column=0,sticky='w',pady=3)
        var=tk.StringVar(self.window,value=value);menu=tk.OptionMenu(self.parent,var,*(choices or ['—']))
        menu.configure(bg=PANEL,fg=FG,font=self.w.font,activebackground=LINE,highlightthickness=0,bd=1,relief='solid',anchor='w',width=18,takefocus=False)
        menu['menu'].configure(bg=PANEL,fg=FG,font=menu.cget('font'));menu.grid(row=self.row,column=1,sticky='ew',pady=3,padx=(8,0));self.row+=1
        return var,menu
    def entry(self,title,value=''):
        self.w.Label(self.parent,text=title,wraplength=170).grid(row=self.row,column=0,sticky='w',pady=3)
        var=tk.StringVar(self.window,value=str(value));self.w.Entry(self.parent,textvariable=var,width=18).grid(row=self.row,column=1,sticky='ew',pady=3,padx=(8,0));self.row+=1;return var
    def boolean(self,title,value):
        var=tk.IntVar(self.window,int(bool(value)));self.w.Checkbutton(self.parent,text=title,variable=var,wraplength=390).grid(row=self.row,column=0,columnspan=2,sticky='w',pady=3);self.row+=1;return var
    def text(self,text='',color=MUTED):
        widget=self.w.Label(self.parent,text=text,fg=color,wraplength=390);widget.grid(row=self.row,column=0,columnspan=2,sticky='w',pady=4);self.row+=1;return widget
    def button(self,title,command):
        widget=self.w.Button(self.parent,text=title,command=command);widget.grid(row=self.row,column=0,columnspan=2,sticky='ew',pady=6);self.row+=1;return widget

class Panels:
    def __init__(self,shell,owner,hud,config,apply,allow_metadata=lambda:True):
        self.shell=shell;self.owner=owner;self.hud=hud;self.config=config;self.apply=apply;self.allow_metadata=allow_metadata
        self.base=None;self.fingerprint=None;self.hydrating=False;self.dirty=False;self.pending=None;self.names={};self.checks={}
        self.awaiting_refresh=None;self.refresh_read_pending=False
        self.ready=owner is not None and hud is not None
        if not self.ready:
            for parent in (shell.hud,shell.diagnostics):shell.widgets.Label(parent,text='Connect ещё не инициализирован. Перезапустите EDMC и проверьте диагностику загрузки.',wraplength=390).grid(row=0,column=0,sticky='w')
            return
        supply=shell.widgets.Frame(shell.supply);supply.grid(row=1,column=0,sticky='ew');self.form=Form(supply,shell.window,shell.widgets)
        self.form.title('Направление и фильтры')
        self.modes={'Станции → стройка':'direct','Станции → ФК':'load','ФК → стройка':'unload'}
        self.mode,self.mode_menu=self.form.option('Направление',list(self.modes),'Станции → стройка')
        self.carrier,self.carrier_menu=self.form.option('Флотоносец',['—'],'—');self.context_note=self.form.text('Загрузка контекста…')
        self.form.text('Стройки одной системы')
        self.site_frame=shell.widgets.Frame(supply);self.site_frame.grid(row=self.form.row,column=0,columnspan=2,sticky='ew');self.form.row+=1
        self.form.button('Выбрать все доступные',self.select_all)
        prefs=preferences(config);self.pad_names={'Авто (Connect)':'auto','Любая':'any','M и L':'M','L':'L'};self.carrier_names={'Исключить':'exclude','Все':'all','Только ФК':'only'}
        self.radius=self.form.entry('Радиус, св. л.',prefs['radius'])
        extra=shell.widgets.Frame(supply)
        def toggle_extra():
            if extra.grid_info():extra.grid_remove()
            else:extra.grid()
        self.form.button('Дополнительные настройки',toggle_extra)
        extra.grid(row=self.form.row,column=0,columnspan=2,sticky='ew')
        extra.grid_remove()
        self.form=Form(extra,shell.window,shell.widgets)
        self.age,_=self.form.option('Давность, ч.',[str(n) for n in (1,6,24,72,168,336,720)],str(prefs['ageHours']))
        self.pad,_=self.form.option('Площадка',list(self.pad_names),next(k for k,v in self.pad_names.items() if v==prefs['pad']))
        self.foreign,_=self.form.option('Сторонние ФК',list(self.carrier_names),next(k for k,v in self.carrier_names.items() if v==prefs['carriers']))
        self.plan,_=self.form.option('План',['Меньше остановок','Ближайшие'],'Меньше остановок' if prefs['planMode']=='stops' else 'Ближайшие')
        self.manual=self.form.boolean('Ручная вместимость, т',prefs['manualCapacity']);self.capacity=self.form.entry('Вместимость',prefs['cargoCapacity'] or '')
        self.form.text('Автовместимость берётся из данных текущего корабля. Давность фильтруется по часам на клиенте; API запрашивается с округлением до суток. Выдача может быть ограничена.')
        footer=shell.supply_footer
        self.supply_notice=shell.widgets.Label(footer,text='Сохранённые настройки',fg=GOLD,wraplength=340)
        self.supply_notice.pack(fill='x')
        shell.widgets.Button(footer,text='Применить снабжение',command=self.save_supply).pack(side='left',expand=True,fill='x')
        shell.widgets.Button(footer,text='Обновить API',command=self.read_context).pack(side='right')
        for field in (self.radius,self.age,self.pad,self.foreign,self.plan,self.manual,self.capacity):
            field.trace_add('write',lambda *args:self.supply_notice.configure(text='Есть изменения. Нажмите «Применить снабжение».'))
        self.mode.trace_add('write',lambda *args:self.mark_dirty());self.carrier.trace_add('write',lambda *args:self.mark_dirty())
        self._hud_form()
        self.diag=Form(shell.diagnostics,shell.window,shell.widgets);self.diag.row=1;self.diagnostic=self.diag.text('')

    def mark_dirty(self):
        if not self.hydrating:
            self.dirty=True
            self.supply_notice.configure(text='Направление изменено. Нажмите «Применить снабжение».')
        enabled=self.modes.get(self.mode.get())!='direct'
        for var,widget in self.checks.values():widget.configure(state='normal' if enabled and not (self.base or {}).get('legacyApi') else 'disabled')

    def select_all(self):
        if self.modes.get(self.mode.get())=='direct':return
        for var,widget in self.checks.values():
            if widget.cget('state')!='disabled':var.set(1)
        self.mark_dirty()

    def _menu(self,widget,var,values,value):
        menu=widget['menu'];menu.delete(0,'end')
        for label in values or ['—']:menu.add_command(label=label,command=tk._setit(var,label))
        var.set(value if value in values else '—')

    def read_context(self):
        self.dirty=False;self.base=None;self.fingerprint=None;self.awaiting_refresh=time.monotonic();self.refresh_read_pending=True
        self.context_note.configure(text='Обновление контекста API…')

    def refresh(self):
        if not self.ready:return
        if self.allow_metadata():
            if self.refresh_read_pending and not self.hud.busy:self.hud.metadata_poll(force=True);self.refresh_read_pending=False
            else:self.hud.metadata_poll()
        packet,status,received=self.hud.metadata_snapshot(with_stamp=True);model=self.hud.snapshot()
        if not self.hud.server:packet=None
        if self.awaiting_refresh:
            if received>=self.awaiting_refresh:self.awaiting_refresh=None;self.refresh_read_pending=False
            else:packet=None
        if packet is None:
            self.context_note.configure(text='Модуль выключен' if not self.allow_metadata() else 'Включите синхронизацию цели и укажите ключ в настройках EDMC' if not self.hud.server or not self.hud.token else self.hud.error or 'Загрузка данных API…')
            self.mode_menu.configure(state='disabled');self.carrier_menu.configure(state='disabled')
            self.hydrating=True;self._menu(self.carrier_menu,self.carrier,[],'—');self.hydrating=False
            for child in self.site_frame.winfo_children():child.destroy()
            self.checks={};self.base=None;self.fingerprint=None
        else:
            scope=(packet.get('accountId'),packet.get('revision'))
            oldscope=((self.base or {}).get('accountId'),(self.base or {}).get('revision'))
            if self.base and scope!=oldscope:self.dirty=False;self.supply_notice.configure(text='Цель изменилась: выбор контекста обновлён.')
            legacy=packet.get('legacyApi',False);self.mode_menu.configure(state='disabled' if legacy else 'normal')
            fingerprint=(scope,packet.get('context',{}).get('revision'),tuple((c['id'],c.get('name'),c.get('blocked')) for c in packet.get('carriers',[])),tuple((s['marketId'],s['status']) for s in packet.get('sites',[])))
            if not self.dirty and fingerprint!=self.fingerprint:
                self.hydrating=True;self.base=copy.deepcopy(packet);context=packet.get('context',{})
                self.mode.set(next((k for k,v in self.modes.items() if v==context.get('mode')),'Станции → стройка'))
                self.names={}
                for c in packet.get('carriers',[]):
                    if c.get('blocked'):continue
                    name=str(c.get('name') or 'ФК')+(' · '+str(c['callsign']) if c.get('callsign') else '')
                    if name in self.names:name+=' · #'+str(c['id'])[-6:]
                    self.names[name]=c['id']
                selected=next((k for k,v in self.names.items() if v==context.get('carrierId')),'—');self._menu(self.carrier_menu,self.carrier,list(self.names),selected)
                for child in self.site_frame.winfo_children():child.destroy()
                self.checks={};eligible=set(packet.get('taskSites') or []) if context.get('taskId') else None
                for site in packet.get('sites',[]):
                    if site['status']!='active' or eligible is not None and site['marketId'] not in eligible:continue
                    var=tk.IntVar(self.shell.window,int(site['marketId'] in context.get('sites',[]) or context.get('mode')=='direct' and site['marketId']==(packet.get('target') or {}).get('marketId')))
                    widget=self.shell.widgets.Checkbutton(self.site_frame,text=display_site_name(site['name']),variable=var,command=self.mark_dirty,wraplength=390);widget.pack(anchor='w',fill='x');self.checks[site['marketId']]=(var,widget)
                self.fingerprint=fingerprint;self.mark_dirty();self.hydrating=False;self.dirty=False
            self.carrier_menu.configure(state='normal' if self.names and not legacy else 'disabled')
            self.context_note.configure(text='Прежний API: работает прямое снабжение. Контекст ФК и обратные замки требуют API D.' if legacy else 'Нет доступных ФК' if not self.names else 'Нет активных строек: выберите цель или проверьте доступ' if not self.checks else 'Контекст прочитан с сервера. Для прямого снабжения используется активная цель.')
        if self.pending and status and status['id']==self.pending:
            state=status['state']
            if state=='confirmed':self.supply_notice.configure(text='Контекст подтверждён сервером.'+(' План пока недоступен.' if self.hud.error else ''));self.pending=None;self.dirty=False;self.fingerprint=None
            elif state in ('failed','unknown'):
                reason={'conflict':'Конфликт ревизий: обновите контекст перед повтором.','access':'Доступ отозван.','rate':'Лимит запросов: повторите позже.','unsupported':'Сервер не поддерживает изменение.','invalid':'Проверьте выбранные объекты/права.'}.get(status.get('reason'),'Ответ не подтверждён. Сначала обновите контекст и проверьте текущее состояние; автоматического повтора нет.')
                self.supply_notice.configure(text='Локальные фильтры сохранены. '+reason);self.pending=None
        actual=self.owner.hud_view.family if self.owner.hud_view else 'ещё не отрисован'
        text='API: '+('прежний' if packet and packet.get('legacyApi') else 'D' if packet else 'нет подтверждённого ответа')+'\nШрифт HUD: '+actual+'\nКолонки: '+str(self.owner.effective_columns)+'\n'+self.owner.layout_note
        if model:text+='\n'+str(model.get('notice') or '')+'\n'+('Ограниченная выдача рынка; уникальность относится к действующим фильтрам, не всей галактике.' if model.get('limited') else '')
        if self.hud.error:text+='\n'+self.hud.error
        if self.owner.last_error:text+='\n'+self.owner.last_error
        if self.owner.last_warning:text+='\n'+self.owner.last_warning
        self.diagnostic.configure(text=text)

    def save_supply(self):
        try:
            radius=int(self.radius.get());capacity=int(self.capacity.get()) if self.capacity.get().strip() else None
            if not 10<=radius<=500 or capacity is not None and not 1<=capacity<=100000 or self.manual.get() and capacity is None:raise ValueError('Укажите радиус 10–500 и допустимую вместимость.')
            values={'radius':radius,'ageHours':int(self.age.get()),'pad':self.pad_names[self.pad.get()],'carriers':self.carrier_names[self.foreign.get()],'planMode':'stops' if self.plan.get()=='Меньше остановок' else 'nearest','manualCapacity':bool(self.manual.get()),'cargoCapacity':capacity}
            packet,status=self.hud.metadata_snapshot();desired=self.modes[self.mode.get()];body=None
            if status and status['state']=='pending':raise ValueError('Дождитесь подтверждения предыдущего действия.')
            if self.dirty:
                if not packet or not self.base or (packet['accountId'],packet['revision'])!=(self.base['accountId'],self.base['revision']):raise ValueError('Цель изменилась: обновите контекст.')
                if self.base.get('legacyApi'):raise ValueError('Для изменения контекста требуется API D.')
                chosen=[key for key,(var,_) in self.checks.items() if var.get()]
                if desired!='direct' and (not chosen or self.carrier.get() not in self.names):raise ValueError('Выберите доступный ФК и активные стройки.')
                context=self.base['context'];body={'action':'transport','targetRevision':self.base['revision'],'revision':context['revision'],'mode':desired,'carrierId':self.names.get(self.carrier.get()) if desired!='direct' else None,'system':(self.base.get('target') or {}).get('system',''),'sites':chosen if desired!='direct' else [],'taskId':context.get('taskId') or ''}
            self.config.set(PREFERENCES,json.dumps(values));self.config.set('BSGWConnectOverlaypad',values['pad']);self.apply()
            if body is not None:self.pending=self.hud.action(body);self.supply_notice.configure(text='Фильтры сохранены; изменение контекста ожидает подтверждения сервера.')
            else:self.supply_notice.configure(text='Снабжение применено.')
        except (ValueError,KeyError) as error:self.supply_notice.configure(text=str(error))

    def _hud_form(self):
        form=Form(self.shell.hud,self.shell.window,self.shell.widgets);form.title('Оформление и геометрия HUD')
        names={'Montserrat':'montserrat','Segoe UI':'segoe-ui'};font,_=form.option('Шрифт',list(names),next(k for k,v in names.items() if v==font_preference(self.config)))
        sliders={}
        for key,title,low,high,value in [('scale','Масштаб, %',70,130,self.owner.scale),('opacity','Прозрачность, %',40,95,round(self.owner.opacity*100))]:
            form.text(title);var=tk.IntVar(self.shell.window,value=value);widget=tk.Scale(form.parent,variable=var,from_=low,to=high,resolution=1,orient='horizontal',length=180,bg=BG,fg=FG,troughcolor=LINE,highlightthickness=0,font=self.shell.font);widget.grid(row=form.row,column=0,columnspan=2,sticky='ew');form.row+=1;sliders[key]=var
        cols,_=form.option('Колонки',['Авто','1','2','3'],'Авто' if self.owner.view_settings['columns']=='auto' else self.owner.view_settings['columns'])
        geometry={key:form.entry(title,self.owner.geometry_preferences[key]) for key,title in [('x','Слева, px'),('y','Сверху, px'),('width','Ширина, px'),('height','Высота, px')]}
        dock={key:form.boolean(title,self.owner.view_settings[key]) for key,title in [('dockHighlight','Подсвечивать текущую станцию'),('dockRaise','Поднимать текущую станцию в начало'),('dockExpand','Разворачивать её товары')]}
        form.text('Перемещение и изменение размера мышью доступны в F10. Если ширины недостаточно, число колонок ограничивается без уменьшения шрифта; предпочтение сохраняется.')
        hotkeys={key:form.entry(title,self.config.get_str('BSGWConnectOverlay'+key) or default) for key,title,default in [('interact','Взаимодействие','F10'),('collapse','Сворачивание','F9'),('prev','Прокрутить вверх','off'),('next','Прокрутить вниз','off')]}
        notice=form.text('',GOLD)
        def save():
            try:
                g={key:int(value.get()) for key,value in geometry.items()}
                if any(value<0 or value>16384 for value in g.values()) or g['width']<160 or g['height']<160:raise ValueError('Проверьте геометрию: размеры от 160 px, значения до 16384.')
                for value in hotkeys.values():
                    if value.get().strip().lower()!='off' and parse_hotkey(value.get()) is None:raise ValueError('Проверьте сочетания клавиш.')
                active=[parse_hotkey(v.get()) for v in hotkeys.values() if parse_hotkey(v.get())]
                if len(active)!=len(set(active)):raise ValueError('Одно сочетание назначено нескольким действиям.')
                self.config.set(FONT,names[font.get()])
                for key,var in sliders.items():self.config.set('BSGWConnectOverlay'+key,str(var.get()))
                for key,var in hotkeys.items():self.config.set('BSGWConnectOverlay'+key,var.get())
                self.config.set('BSGWConnectOverlayx',str(g['x']));self.config.set('BSGWConnectOverlayy',str(g['y']))
                self.owner.update_view(columns='auto' if cols.get()=='Авто' else cols.get(),geometry=g,**{key:bool(var.get()) for key,var in dock.items()})
                self.apply();notice.configure(text='Настройки HUD сохранены.')
            except ValueError as error:notice.configure(text=str(error))
        form.button('Применить HUD',save)
