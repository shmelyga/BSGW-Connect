"""Native Tk implementation of the approved HUD V2; no embedded browser."""
from pathlib import Path
import math
import os
import time
import tkinter as tk
import tkinter.font as tkfont
from .overlay import stamp

BG='#101e29';PANEL='#13232e';FG='#e5e9e9';MUTED='#8fa7b4';GOLD='#d8a657';LINE='#304b5a';CYAN='#8bb9cf';GREEN='#87bea4';PURPLE='#b9b8e4'
_FONT_LOADED=False

def load_fonts():
    global _FONT_LOADED
    if _FONT_LOADED:return
    if os.name=='nt':
        import ctypes
        add=ctypes.windll.gdi32.AddFontResourceExW;add.argtypes=[ctypes.c_wchar_p,ctypes.c_uint,ctypes.c_void_p];add.restype=ctypes.c_int
        for path in Path(__file__).with_name('assets').glob('Montserrat-*.ttf'):add(str(path),16,None)
    _FONT_LOADED=True

def px(value):
    """Integer device pixels at every Tk geometry boundary; locale independent."""
    if type(value) not in (int,float) or not math.isfinite(value):raise ValueError('hud_pixel_value')
    return int(round(value))

def font_family(parent,preference='montserrat'):
    # EDMC owns the Tcl interpreter. Never consult Tk's implicit default root,
    # nor eagerly resolve a named default font when a preferred family exists.
    available={name.casefold():name for name in tkfont.families(parent)}
    standard=('segoe ui','dejavu sans','arial','helvetica','fixed')
    names=('montserrat',)+standard if preference in ('montserrat','lt-gram') else standard
    return next((available[name] for name in names if name in available),'Arial')

def fmt(value):
    if value is None:return '—'
    if isinstance(value,float) and not math.isfinite(value):return '—'
    return f'{value:,.0f}'.replace(',',' ')

def distance(value,suffix):
    return '— '+suffix if type(value) not in (int,float) or not math.isfinite(value) else ('%.1f'%value).rstrip('0').rstrip('.').replace('.',',')+' '+suffix

def age(value):
    seconds=value/1000 if type(value) is int else stamp(value)
    if not seconds:return 'Время неизвестно'
    minutes=max(0,int((time.time()-seconds)/60))
    return str(minutes)+' мин.' if minutes<60 else str(minutes//60)+' ч. '+str(minutes%60)+' мин.'

from .hud_icons import station_icon
from .hud_data import display_site_name

class HudScrollbar(tk.Canvas):
    """Local themed scrollbar, without changing EDMC's Tk/ttk theme."""
    def __init__(self,parent,owner,command):
        super().__init__(parent,bg=BG,width=12,highlightthickness=0,bd=0)
        self.owner=owner;self.command=command;self.first=0.;self.last=1.;self.drag=None
        self.bind('<Configure>',lambda event:self._draw())
        self.bind('<ButtonPress-1>',self._press);self.bind('<B1-Motion>',self._motion)
        self.bind('<ButtonRelease-1>',self._release)
        self.bind('<MouseWheel>',lambda event:self._wheel(event))
        self.bind('<Button-4>',lambda event:self._wheel(event,-1))
        self.bind('<Button-5>',lambda event:self._wheel(event,1))

    def _active(self):return self.owner.interactive or self.owner.settings_mode

    def set(self,first,last):
        self.first=max(0.,min(1.,float(str(first).replace(',','.'))))
        self.last=max(self.first,min(1.,float(str(last).replace(',','.'))))
        self._draw()

    def _thumb(self):
        height=max(1,self.winfo_height());span=self.last-self.first
        size=min(height,max(18,px(height*span)))
        top=px((height-size)*self.first/(1-span)) if span<1 else 0
        return top,size,height,span

    def _draw(self):
        self.delete('thumb')
        if self.last-self.first>=1:return
        top,size,_,_=self._thumb()
        self.create_rectangle(2,top,max(2,self.winfo_width()-2),top+size,fill='#536e7b',outline='',width=0,tags='thumb')

    def _press(self,event):
        if not self._active():return 'break'
        top,size,_,_=self._thumb()
        if top<=event.y<=top+size:self.drag=event.y-top
        else:self.command('scroll',-1 if event.y<top else 1,'pages')
        return 'break'

    def _motion(self,event):
        if self.drag is not None and self._active():
            _,size,height,span=self._thumb()
            fraction=max(0.,min(1.,(event.y-self.drag)/max(1,height-size)))*(1-span)
            self.command('moveto',str(fraction))
        return 'break'

    def _release(self,event):
        self.drag=None;return 'break'

    def _wheel(self,event,units=None):
        if self._active():
            units=units if units is not None else -int(event.delta/120) or (-1 if event.delta>0 else 1)
            self.command('scroll',units,'units')
        return 'break'

class HudView:
    def font(self,size=14,bold=False):
        key=(self.family,px(size*self.scale),bold)
        if key not in self.fonts:
            self.owner.phase='font_create'
            try:self.fonts[key]=tkfont.Font(root=self.parent,family=self.family,size=-max(9,key[1]),weight='bold' if bold else 'normal')
            except tk.TclError:
                if self.family!='Montserrat':raise
                self.original_failed=True;self.family=font_family(self.parent,'segoe-ui')
                self.owner.note_warning('font_original_failed')
                self.fonts[key]=tkfont.Font(root=self.parent,family=self.family,size=-max(9,key[1]),weight='bold' if bold else 'normal')
        return self.fonts[key]

    def select_font(self):
        preference=self.owner.font_preference
        if self.preference==preference and self.family:return
        self.fonts={};self.preference=preference;self.original_failed=False;self.owner.phase='font_load'
        if preference=='montserrat':
            try:load_fonts()
            except (OSError,AttributeError):self.original_failed=True;self.owner.note_warning('font_load_unavailable')
        self.owner.phase='font_select'
        self.family=font_family(self.parent,'segoe-ui' if self.original_failed else preference)
        if preference=='montserrat' and not self.original_failed and self.family!='Montserrat':self.owner.note_warning('font_original_unavailable')

    def text(self,x,y,text,size=14,color=FG,bold=False,width=None,anchor='nw',action=None):
        font=self.font(size,bold);self.owner.phase='canvas_text'
        item=self.canvas.create_text(px(self.origin+x*self.scale),px(y*self.scale),text=str(text),font=font,fill=color,anchor=anchor,width=px(width*self.scale) if width else 0)
        if action:self.bind(item,action)
        elif self.canvas is self.header:self._header_drag(item)
        box=self.canvas.bbox(item)
        return (box[3]-box[1])/self.scale if box else 0

    def rect(self,x,y,w,h,fill=PANEL,outline=''):
        self.owner.phase='canvas_draw'
        return self.canvas.create_rectangle(px(self.origin+x*self.scale),px(y*self.scale),px(self.origin+(x+w)*self.scale),px((y+h)*self.scale),fill=fill,outline=outline,width=max(1,px(self.scale)))

    def bind(self,item,action):
        def click(event=None):
            if self.owner.interactive or self.owner.settings_mode:action()
        command=self.canvas.tag_bind(item,'<Button-1>',click)
        if self.canvas is self.header:
            self.header_commands.append(command)

    def _header_drag(self,item):
        self.header_commands.append(self.header.tag_bind(item,'<ButtonPress-1>',lambda event:self.owner.begin_geometry(event,'move')))

    def button(self,x,y,w,label,action,color=FG):
        item=self.rect(x,y,w,26,PANEL,LINE);self.bind(item,action);self.text(x+w/2,y+13,label,12,color,anchor='center',action=action)

    def image(self,name,x,y,size=24):
        path=Path(__file__).with_name('assets')/name
        if not path.is_file():self.owner.note_warning('image_file_missing',name);return
        key=(name,px(size*self.scale))
        if key not in self.images:
            self.owner.phase='image_load'
            try:
                from PIL import Image,ImageTk
                with Image.open(path) as raw:
                    self.owner.phase='image_scale'
                    self.images[key]=ImageTk.PhotoImage(raw.convert('RGBA').resize((key[1],key[1]),Image.Resampling.LANCZOS),master=self.parent)
            except (OSError,tk.TclError) as exc:
                self.owner.note_warning(self.owner.tcl_reason(exc) if isinstance(exc,tk.TclError) else 'tk_image_decode_failed',name);return
        self.owner.phase='canvas_image'
        return self.canvas.create_image(px(self.origin+x*self.scale),px(y*self.scale),image=self.images[key],anchor='nw')
    def icon_button(self,x,y,name,action,locked=False,size=20,border=True):
        background=self.rect(x,y,size+6,size+6,PANEL,GOLD if locked else LINE if border else '');self.bind(background,action)
        image=self.image(name,x+3,y+3,size)
        if image:self.bind(image,action)

    def copy(self,x,y,value):
        def action():self.callbacks['copy'](value)
        for dx,dy in [(0,0),(4,4)]:self.bind(self.rect(x+dx,y+dy,9,9,BG,CYAN),action)

    def text_height(self,text,size,bold,width):
        f=self.font(size,bold);return max(f.metrics('linespace'),math.ceil(max(1,f.measure(text))/(width*self.scale))*f.metrics('linespace'))/self.scale


    def __init__(self,parent,owner,callbacks):
        self.parent=parent;self.owner=owner;self.callbacks=callbacks
        self.fonts={};self.images={};self.preference=None;self.original_failed=False;self.family=''
        self.model=None;self.scale=1.;self.width=410;self.origin=0
        self.open_details=set();self.open_explanations=set();self.folded=set();self.last_key=None;self.last_dock=None
        self.actions={};self.controls={};self.native=[];self.editing=False;self.positions={};self.projected={}
        self.frame=tk.Frame(parent,bg=BG);self.frame.pack(fill='both',expand=True)
        self.header_commands=[]
        self.header=tk.Canvas(self.frame,bg=BG,highlightthickness=0,bd=0,width=410,height=160);self.header.pack(side='top',fill='x')
        self.tools=tk.Frame(self.frame,bg=BG);self.tools.pack(side='top',fill='x')
        self.footer=tk.Canvas(self.frame,bg=BG,highlightthickness=0,bd=0,height=24);self.footer.pack(side='bottom',fill='x')
        self.list_frame=tk.Frame(self.frame,bg=BG);self.list_frame.pack(fill='both',expand=True,padx=(0,10))
        self.body=tk.Canvas(self.list_frame,bg=BG,highlightthickness=0,bd=0,width=410,height=400)
        self.scroll=HudScrollbar(self.list_frame,self.owner,self._scrollbar);self.scroll.pack(side='right',fill='y')
        self.body.pack(side='left',fill='both',expand=True);self.body.configure(yscrollcommand=self.scroll.set)
        self.canvas=self.body;self.select_font()
        self.filters=tk.Frame(self.tools,bg=BG);self.orders=tk.Frame(self.tools,bg=BG)
        self.alt_var=tk.IntVar(parent,0);self.buy_var=tk.IntVar(parent,0)
        self.alt=tk.Checkbutton(self.filters,text='Альтернативы',variable=self.alt_var,command=lambda:self._setting(alternatives=bool(self.alt_var.get())),bg=BG,fg=FG,activebackground=BG,activeforeground=FG,selectcolor=LINE,highlightthickness=0,bd=0)
        self.buy_only=tk.Checkbutton(self.filters,text='Только закупки',variable=self.buy_var,command=lambda:self._setting(onlyBuy=bool(self.buy_var.get())),bg=BG,fg=FG,activebackground=BG,activeforeground=FG,selectcolor=LINE,highlightthickness=0,bd=0)
        self.alt.pack(side='left');self.buy_only.pack(side='left')
        self.sort_names={'Ближайшие':'near','Больше позиций':'goods','Больше тоннаж':'tons','Ближе к звезде':'arrival','По названию':'name'}
        self.sort_var=tk.StringVar(parent,'Ближайшие');self.cols_var=tk.StringVar(parent,'Авто')
        self.sort_menu=tk.OptionMenu(self.orders,self.sort_var,*self.sort_names,command=lambda label:self._setting(sort=self.sort_names[label]))
        self.cols_menu=tk.OptionMenu(self.orders,self.cols_var,'Авто','1','2','3',command=lambda value:self._setting(columns='auto' if value=='Авто' else value))
        self.sort_menu.pack(side='left');self.cols_menu.pack(side='left',padx=2)
        self.fold_buttons=[]
        for label,value in [('▴',True),('▾',False)]:
            widget=tk.Button(self.orders,text=label,command=lambda v=value:self.fold_all(v),bg=PANEL,fg=CYAN,activebackground=LINE,activeforeground=FG,bd=0,highlightthickness=0,padx=3,pady=0)
            widget.pack(side='left');self.fold_buttons.append(widget)
        self.body.bind('<MouseWheel>',self._wheel)
        self.body.bind('<Button-4>',lambda event:self._wheel(event,-1));self.body.bind('<Button-5>',lambda event:self._wheel(event,1))

    def release_menus(self):
        for widget in (self.sort_menu,self.cols_menu):
            try:widget['menu'].unpost()
            except tk.TclError:pass
        try:
            grab=self.parent.grab_current()
            if grab and str(grab).startswith(str(self.parent)):grab.grab_release()
        except tk.TclError:pass

    def _setting(self,**values):
        self.owner.update_view(**values)

    def _wheel(self,event,units=None):
        if not (self.owner.interactive or self.owner.settings_mode):return
        delta=units if units is not None else -int(event.delta/120) or (-1 if event.delta>0 else 1)
        self.body.yview_scroll(delta,'units');return 'break'

    def _scrollbar(self,*args):
        if self.owner.interactive or self.owner.settings_mode:self.body.yview(*args)

    def fold_all(self,value):
        self.folded={g['key'] for g in self.projected.get('groups',[])} if value else set();self.owner.drawn=None

    def toggle_group(self,key):
        self.folded.symmetric_difference_update({key});self.owner.drawn=None

    def details(self,key):
        self.open_details.symmetric_difference_update({key});self.owner.drawn=None

    def explain(self,key):
        self.open_explanations.symmetric_difference_update({key});self.owner.drawn=None

    def _toolbar(self,physical_width,settings,unload):
        self.alt_var.set(int(settings.get('alternatives',False)));self.buy_var.set(int(settings.get('onlyBuy',False)))
        self.sort_var.set(next((n for n,v in self.sort_names.items() if v==settings.get('sort')),'Ближайшие'))
        self.cols_var.set('Авто' if settings.get('columns','auto')=='auto' else str(settings['columns']))
        font=self.font(12)
        for w in (self.alt,self.buy_only,self.sort_menu,self.cols_menu,*self.fold_buttons):w.configure(font=font)
        for w in (self.sort_menu,self.cols_menu):
            w.configure(bg=PANEL,fg=FG,activebackground=LINE,highlightthickness=0,bd=0,padx=2,pady=0);w['menu'].configure(bg=PANEL,fg=FG,font=font)
        if unload:self.alt.pack_forget()
        elif not self.alt.winfo_manager():self.alt.pack(side='left',before=self.buy_only)
        # Font metrics, not half-screen thresholds. No implicit font shrinking.
        filter_width=self.font(12).measure('Альтернативы Только закупки')+px(44*self.scale)
        order_width=self.font(12).measure('Больше тоннаж Авто ▴ ▾')+px(76*self.scale)
        wide=physical_width>=filter_width+order_width+px(14*self.scale)
        self.filters.grid(row=0,column=0,sticky='w',padx=max(10,px(6*self.scale)))
        self.orders.grid(row=0 if wide else 1,column=1 if wide else 0,sticky='e' if wide else 'w',padx=max(10,px(6*self.scale)))
        self.tools.grid_columnconfigure(0,weight=1);self.tools.grid_columnconfigure(1,weight=0)
        self.tools.grid_rowconfigure(0,minsize=px(24*self.scale));self.tools.grid_rowconfigure(1,minsize=0 if wide else px(24*self.scale))
        self.tools.configure(height=px((26 if wide else 50)*self.scale));self.tools.grid_propagate(False)
        return px((26 if wide else 50)*self.scale)

    def _columns(self,group,w):
        widths=[]
        for field,label in [('remaining','Ост.'),('transit','Везут'),('buy','Забрать' if (self.model or {}).get('mode')=='unload' else 'Купить')]:
            widths.append(max(48,self.font(11).measure(label)/self.scale+10,max((self.font(14).measure(fmt(row[field]))/self.scale+10 for row in group['goods']),default=0)))
        buy=w-35;transit=buy-widths[2];need=transit-widths[1];name=need-widths[0]-4
        return {'buy':buy,'transit':transit,'need':need,'name':max(60,name),'stacked':name<100}

    def _switch_navigation(self):
        self.owner.show_supply=self.owner.nav_active
        self.owner.drawn=None

    def _compass(self,y,w,nav):
        from .planetary import signed
        course, bearing = nav.get('heading'),nav.get('bearing')
        self.rect(10,y,w-20,48,PANEL,LINE)
        if course is None and bearing is None:
            self.text(w/2,y+24,'Нет направления',14,MUTED,anchor='center')
            return
        center=course if course is not None else 0
        # A heading-relative 180° tape. With no heading use absolute north-up, no turn marker.
        span=90 if course is not None else 180
        factor=(w/2-20)/span
        for deg in range(0,360,5 if span==90 else 10):
            delta=signed(deg-center)
            if abs(delta)>span:continue
            x=w/2+factor*delta
            major=deg%(45 if span==90 else 90)==0
            h=13 if major else 8 if deg%15==0 else 4
            self.rect(x,y+47-h,1,h,FG if major else MUTED)
            if major and 27<x<w-27:
                label={0:'N',90:'E',180:'S',270:'W'}.get(deg,str(deg))
                self.text(x,y+19,label,14,FG,True,anchor='center')
        self.rect(w/2-1,y+30,2,18,CYAN)
        if course is not None and bearing is not None:
            delta=nav['turn']
            x=w/2+max(-span,min(span,delta))*factor
            # Integer-only Tk coordinates, including scaled polygons.
            if abs(delta)>span and abs(delta)!=180:
                side=1 if delta>0 else -1
                points=[x+7*side,y+8,x-5*side,y+2,x-5*side,y+14]
            elif abs(delta)==180:
                return
            else:
                points=[x-7,y+1,x+7,y+1,x,y+11]
            self.canvas.create_polygon(*[px(p*self.scale) for p in points],fill=GOLD)

    def _nav_header(self,nav,collapsed):
        from .planetary import direction,distance_label
        w=self.width
        goal=nav['goal']
        y=36
        if not collapsed:
            title=goal['name']
            if goal['source']=='rhino' and title.startswith('Rhino · '):
                from .overlay import label as mineral_name
                title='Rhino · '+mineral_name(title[8:])
            y+=self.text(10,y,title,16,GOLD,True,w-20)+2
            y+=self.text(10,y,nav['location'],14,FG,False,w-20)+6
        heading=nav.get('heading')
        self.text(10,y,'Курс '+('—' if heading is None else f'{round(heading)%360:03d}°'),14,CYAN,True)
        self.text(w-12,y,distance_label(nav.get('metres')),16,FG,True,anchor='ne')
        y+=25
        self._compass(y,w,nav)
        y+=54
        y+=self.text(10,y,direction(nav),14,GOLD if nav.get('reason') else FG,True,w-20)+6
        if not collapsed:
            if 'latitude' in nav and nav.get('metres') is None:
                y+=self.text(10,y,'Радиус неизвестен',12,MUTED,False,w-20)+4
            for label,point in ((nav.get('vehicle','Позиция'),nav),('Цель',goal)):
                pair=(f"{point['latitude']:.6f}°, {point['longitude']:.6f}°" if 'latitude' in point else '—')
                y+=self.text(10,y,label+'   '+pair,12,CYAN if point is nav else FG,False,w-20)+4
            y+=4
            half=(w-24)/2
            self.button(10,y,half,'Сменить цель',self.owner.nav_edit)
            self.button(14+half,y,half,'Отменить',self.owner.nav_cancel)
            y+=30
            self.button(10,y,w-20,'Снабжение',self._switch_navigation,CYAN)
            y+=30
        return y

    def _header(self,m,p,collapsed):
        self.canvas=self.header;self.origin=0;self.width=self.physical_width/self.scale;w=self.width
        self.header.delete('all')
        # Canvas.delete does not release Python callbacks registered by tag_bind.
        for command in self.header_commands:
            self.header.deletecommand(command)
        self.header_commands.clear()
        self._header_drag(self.rect(0,0,w,2000,BG))
        action,fold=getattr(self.owner,'hotkey_names',('F10','F9'))[:2]
        def shortcut(value):
            return '' if str(value).strip().lower() in ('','off','none','нет') else str(value).strip()
        fold_label=('▾' if collapsed else '▴')+shortcut(fold)
        action_label=shortcut(action)+('◆' if self.owner.interactive else '◇')
        space=max(56,w-max(12,32/self.scale)-33-94)
        def button_width(label):
            return min(space/2,max(28,math.ceil(self.font(12).measure(label)/self.scale)+10))
        fw=button_width(fold_label);aw=button_width(action_label)
        brand_width=space+94-fw-aw-12-43
        self.image('emblem-44.png',10,7,22)
        if brand_width>self.font(12,True).measure('BSGW')/self.scale:
            self.text(38,11,'BSGW CONNECT' if brand_width>=self.font(12,True).measure('BSGW CONNECT')/self.scale else 'BSGW',12,GOLD,True)
        status='● API' if p['legacy'] else '● Связь' if m and not m.get('offline') and m.get('packet',{}).get('accountId')!='local' else '● Локально' if m and m.get('packet',{}).get('accountId')=='local' else '● API!'
        nav=getattr(self.owner,'nav_view',None)
        active=getattr(self.owner,'nav_active',False)
        if active:status='НАВ'
        # Keep the 32 device-pixel corner free of clickable controls.
        right=w-max(12,32/self.scale)
        # Keep the settings/F9/F10 controls even in a very narrow HUD.
        self.icon_button(right-27,5,'hud-settings.png',self.callbacks['settings']);right-=33
        for width,label,command,color in ((fw,fold_label,'collapse',FG),(aw,action_label,'interact',GOLD if self.owner.interactive else MUTED)):
            if self.font(12).measure(label)/self.scale>width-4:
                label=label[0] if command=='collapse' else label[-1]
            self.button(right-width,5,width,label,self.callbacks[command],color)
            right-=width+6
        if right>177:self.text(right-4,15,status if right>220 else '●',11,GOLD if m and m.get('offline') or p['legacy'] else CYAN,anchor='e')
        if active:
            return self._finish_header(self._nav_header(nav,collapsed),w,collapsed)
        y=34;self.image('construction-generic.png',10,y,22)
        title=display_site_name(m.get('siteName')) if m else 'Активная цель не выбрана'
        y+=max(22,self.text(40,y,title or 'Цель не подтверждена',16,FG,True,w-51))+1
        direction={'direct':'Станции → стройка','load':'Станции → ФК','unload':'ФК → стройка'}.get(m.get('mode') if m else 'direct','Станции → стройка')
        star=(m or {}).get('siteSystem') or ''
        progress=(str(p['progress'])+'%' if p['progress'] is not None else '—')+' · Пилотов: '+fmt(p['participants'])
        progress_color=GREEN if p['progress'] is not None else MUTED
        direction_w=self.font(14).measure(direction)/self.scale
        star_w=self.font(12).measure(star)/self.scale
        progress_w=self.font(12).measure(progress)/self.scale
        right=w-max(25,14/self.scale);star_space=star_w+22 if star else 0
        bar_start=14+direction_w;bar_end=right-star_space-progress_w-12
        inline=bar_end-bar_start>=45 and not (m or {}).get('source')
        if inline:
            dh=self.text(10,y,direction,14,GOLD)
            if star:self.text(right-8,y+1,star,12,CYAN,anchor='ne');self.copy(right-2,y+2,star)
            progress_right=right-star_space-5
            self.rect(bar_start,y+7,bar_end-bar_start,3,LINE)
            if p['progress'] is not None:self.rect(bar_start,y+7,(bar_end-bar_start)*p['progress']/100,3,GREEN)
            ph=self.text(progress_right,y+1,progress,12,progress_color,anchor='ne')
            y+=max(16,dh,ph+1)+2
        else:
            dh=self.text(10,y,direction,14,GOLD)
            if star and star_w+direction_w+55>w:y+=max(16,dh)+1;dh=0
            if star:
                sh=self.text(right-8,y,star,12,CYAN,anchor='ne',width=max(80,w-(direction_w if dh else 0)-55));self.copy(right-2,y+1,star)
            else:sh=0
            y+=max(16,dh,sh)+1
            if (m or {}).get('source') and (m or {}).get('mode') in ('load','unload'):
                meta=m['source'].get('meta',{});y+=self.text(10,y,meta.get('name') or 'ФК',12,CYAN,width=w-20)+1
            barw=max(20,w-progress_w-28);self.rect(10,y+6,barw,3,LINE)
            if p['progress'] is not None:self.rect(10,y+6,barw*p['progress']/100,3,GREEN)
            y+=max(14,self.text(w-10,y,progress,12,progress_color,anchor='ne'))+1
        if not collapsed:
            metrics=[('Осталось',p['remaining'],FG),('Везут',p['transit'],GREEN),('Забрать' if (m or {}).get('mode')=='unload' else 'Купить',p['buy'],GOLD),('Рейсов',p['trips'],FG)]
            values=[('≥ ' if i==1 and p['partial'] and value else '')+fmt(value)+(' т' if i in (0,1,2) and value is not None else '') for i,(_,value,_) in enumerate(metrics)]
            cell=(w-20)/4
            inline_metrics=all((self.font(12).measure(label)+self.font(18,True).measure(value))/self.scale+12<=cell for (label,_,_),value in zip(metrics,values))
            bottom=y
            for i,((label,_,color),value) in enumerate(zip(metrics,values)):
                x=10+i*cell
                if inline_metrics:
                    lh=self.text(x,y+3,label,12,MUTED)
                    vh=self.text(x+cell-7,y,value,18,color,True,anchor='ne')
                    bottom=max(bottom,y+max(lh+3,vh))
                else:
                    lh=self.text(x,y,label,12,MUTED,width=cell-6)
                    offset=max(13,lh)
                    bottom=max(bottom,y+offset+self.text(x,y+offset,value,18,color,True,cell-6))
            for i in range(1,4):self.rect(6+i*cell,y,1,bottom-y,LINE)
            y=bottom+3
        if nav and not collapsed:
            self.button(10,y,w-20,'К навигации',self._switch_navigation,CYAN)
            y+=30
        return self._finish_header(y,w,collapsed)

    def _finish_header(self,y,w,collapsed):
        if not collapsed and getattr(self.owner,"rhino_ready",lambda:False)():
            self.button(10,y,w-20,"Отметить залежь",self.owner.rhino_mark,GOLD)
            y+=28
        self.rect(0,y-1,w,1,LINE);self.header.configure(height=px(y*self.scale),width=px(self.physical_width));return px(y*self.scale)

    def _row_height(self,row,w,key,columns):
        name=self.text_height(row['name'],14,True,w-16 if columns['stacked'] else columns['name'])
        h=(name+26 if columns['stacked'] else max(22,name+4))+5
        if row.get('stock') is None and (self.model or {}).get('mode')!='direct':h+=14
        if row.get('quote'):h+=self.text_height(row['quote'],12,False,w-20)+6
        if row.get('blocked'):h+=22
        people=row['people']
        if people or not row['peopleKnown']:
            h+=23
            if key in self.open_details:
                for person in people:h+=self.text_height(person['name']+' · '+self._person_text(person),12,False,w-20)+5
        if key in self.open_explanations and row.get('explanation'):h+=self.text_height(row['explanation'],12,False,w-20)+6
        return h

    def _person_text(self,person):
        if person['status']=='fresh':return fmt(person['tons'])+' т'+(' · мой груз' if person['own'] else '')
        return 'данные устарели' if person['status']=='expired' else 'подписан · груз —'

    def _card_height(self,group,w):
        h=12+max(24,self.text_height(display_site_name(group['station']),16,True,w-93))+4
        h+=self.text_height(group.get('system') or 'Система —',14,False,w-95)+4
        meta=distance(group.get('distance_ly'),'св. л.')+' · '+distance(group.get('arrival_ls'),'св. с.')+' · '+('L' if group.get('pad')==3 else 'M' if group.get('pad')==2 else 'S' if group.get('pad')==1 else '—')+' · '+age(group.get('observed'))
        if group.get('docked'):meta+=' · Пристыкован'
        h+=self.text_height(meta,12,False,w-16)+9
        if group['key'] in self.folded:return h+24
        columns=self._columns(group,w)
        return h+20+sum(self._row_height(r,w,(group['key'],r['id']),columns) for r in group['goods'])+4

    def _card(self,group,y,w,h,settings):
        key=group['key'];docked=group.get('docked') and settings.get('dockHighlight',True)
        self.rect(0,y,w,h,PANEL,'#FF9800' if docked else LINE)
        icon='construction-generic.png' if group.get('ledger') else station_icon(group.get('kind'))
        if icon:self.image(icon,8,y+8,24)
        else:self.text(10,y+8,'?',20,MUTED,True)
        title_y=y+9;self.text(39,title_y,display_site_name(group['station']),16,CYAN,True,w-93)
        self.copy(w-49,title_y+2,group['station']) if not group.get('ledger') else None
        self.text(w-13,title_y,'▸' if key in self.folded else '▾',14,CYAN,anchor='ne',action=lambda:self.toggle_group(key))
        y=title_y+max(24,self.text_height(display_site_name(group['station']),16,True,w-93))+3
        self.text(8,y,group.get('system') or 'Система —',14,CYAN,width=w-95)
        if group.get('system'):self.copy(max(35,w-87),y+1,group['system'])
        self.text(w-8,y,fmt(group['tons'])+' т',14,GOLD,anchor='ne');y+=self.text_height(group.get('system') or 'Система —',14,False,w-95)+4
        meta=distance(group.get('distance_ly'),'св. л.')+' · '+distance(group.get('arrival_ls'),'св. с.')+' · '+('L' if group.get('pad')==3 else 'M' if group.get('pad')==2 else 'S' if group.get('pad')==1 else '—')+' · '+age(group.get('observed'))
        if group.get('docked'):meta+=' · Пристыкован'
        y+=self.text(8,y,meta,12,MUTED,width=w-16)+7
        if key in self.folded:
            self.text(8,y-2,str(group['positions'])+' поз. · '+fmt(group['tons'])+' т',12,MUTED);return
        right=w-9;lock_x=right-14;columns=self._columns(group,w);buy_x=columns['buy'];transit_x=columns['transit'];need_x=columns['need'];name_width=columns['name']
        self.text(8,y,'Товар',11,MUTED);self.text(need_x,y,'Ост.',11,MUTED,anchor='ne');self.text(transit_x,y,'Везут',11,MUTED,anchor='ne');self.text(buy_x,y,'Забрать' if (self.model or {}).get('mode')=='unload' else 'Купить',11,MUTED,anchor='ne');y+=20
        for row in group['goods']:
            rowkey=(key,row['id']);color=MUTED if row['alternative'] or row.get('color')=='covered' else GOLD
            name_h=self.text_height(row['name'],14,True,w-16 if columns['stacked'] else name_width)
            height=name_h+26 if columns['stacked'] else max(22,name_h+4)
            self.rect(8,y-3,w-16,1,LINE)
            self.text(8,y,row['name'],14,color,True,w-16 if columns['stacked'] else name_width)
            number_y=y+name_h+4 if columns['stacked'] else y
            self.text(need_x,number_y,fmt(row['remaining']),14,MUTED if row['alternative'] else FG,anchor='ne')
            self.text(transit_x,number_y,('≥' if row['partial'] and row['transit'] else '')+fmt(row['transit']),14,MUTED if row['alternative'] else GREEN,anchor='ne')
            self.text(buy_x,number_y,fmt(row['buy']),14,color,True,anchor='ne',action=(lambda k=rowkey:self.explain(k)) if row.get('explanation') else None)
            can_lock=(self.model or {}).get('mode')!='unload' and not group.get('ledger') and not row.get('infoOnly')
            if group.get('ledger') and row.get('lockTarget'):can_lock=True
            if can_lock:
                current=row.get('lockTarget') or group
                self.icon_button(lock_x-6,number_y-2,'hud-lock.png' if row.get('locked') else 'hud-unlock.png',lambda r=row,g=current:self.callbacks['lock'](r,g),locked=row.get('locked',False),size=14,border=False)
            bar_y=y+height-2;barw=w-16;self.rect(8,bar_y,barw,3,LINE)
            need=row['remaining'];transit=row['transit'] or 0;stock=row.get('stock') or 0
            if not row['alternative'] and need:
                transit=min(need,transit);stored=min(max(0,need-transit),stock)
                if transit:self.rect(8,bar_y,barw*transit/need,3,CYAN)
                if stored:self.rect(8+barw*transit/need,bar_y,barw*stored/need,3,GREEN)
            y+=height+5
            if row.get('quote'):y+=self.text(8,y,row['quote'],12,MUTED,width=w-20)+6
            if row.get('stock') is None and (self.model or {}).get('mode')!='direct':
                self.text(8,y-4,'ФК: —',11,MUTED);y+=14
            if row.get('blocked'):
                self.text(8,y,'Замок: поставщик недоступен',12,GOLD,action=lambda k=rowkey:self.explain(k));y+=22
            people=row['people']
            if people or not row['peopleKnown']:
                carrying=sum(p['status']=='fresh' and (p['tons'] or 0)>0 for p in people);subscribed=sum(p['subscribed'] and not (p['status']=='fresh' and (p['tons'] or 0)>0) for p in people)
                label=('▾' if rowkey in self.open_details else '▸')+' Везут: '+str(carrying)+' · Подписаны: '+str(subscribed) if row['peopleKnown'] else '▸ Состав: —'
                self.text(8,y,label,12,CYAN,action=lambda k=rowkey:self.details(k));y+=23
                if rowkey in self.open_details:
                    for person in people:y+=self.text(12,y,person['name']+' · '+self._person_text(person),12,CYAN if person['status']=='fresh' else MUTED,width=w-24)+5
            if rowkey in self.open_explanations and row.get('explanation'):y+=self.text(8,y,row['explanation'],12,MUTED,width=w-20)+6

    def render(self,model,scale=100,width=410,page=0,collapsed=False,height=650):
        from .hud_presenter import project
        self.model=model;self.scale=scale/100;self.physical_width=px(width);self.origin=0;self.canvas=self.body
        if getattr(self.owner,'nav_active',False):
            self.select_font()
            self.minimum_height=self._header(None,{'legacy':False},collapsed)
            self.tools.pack_forget();self.list_frame.pack_forget();self.footer.pack_forget()
            self.canvas=self.body
            return self.minimum_height
        settings=dict(getattr(self.owner,'view_settings',{}));settings['sort']=self.owner.supplier_sort
        packet=(model or {}).get('packet') or {};target=packet.get('target') or {}
        key=(packet.get('accountId'),target.get('system'),str(target.get('marketId')),(model or {}).get('mode'),((model or {}).get('source') or {}).get('id'))
        if key!=self.last_key:self.open_details.clear();self.open_explanations.clear();self.folded.clear();self.last_key=key;self.positions={};self.body.yview_moveto(0)
        old_top=self.body.canvasy(0);anchor=next(((k,old_top-top) for k,(top,bottom) in self.positions.items() if top<=old_top<bottom),None);fraction=self.body.yview()[0]
        self.body.delete('all');self.footer.delete('all');self.actions={};self.controls={}
        if len(self.fonts)>128:self.fonts={}
        self.select_font();self.projected=project(model,settings);p=self.projected
        dock=next((g['key'] for g in p['groups'] if g.get('docked')),None)
        if dock!=self.last_dock:
            if dock and settings.get('dockExpand'):
                self.folded.discard(dock)
            self.last_dock=dock
        header_h=self._header(model,p,collapsed)
        if collapsed:
            self.tools.pack_forget();self.list_frame.pack_forget();self.footer.pack_forget();self.canvas=self.body;self.minimum_height=header_h;return header_h
        if not self.tools.winfo_manager():self.tools.pack(side='top',fill='x',after=self.header)
        if not self.footer.winfo_manager():self.footer.pack(side='bottom',fill='x')
        if not self.list_frame.winfo_manager():self.list_frame.pack(fill='both',expand=True,padx=(0,10))
        tools_h=self._toolbar(width,settings,(model or {}).get('mode')=='unload');footer_h=max(32,px(24*self.scale))
        scroll_width=px(12*self.scale);self.scroll.configure(width=scroll_width,bd=0,highlightthickness=0)
        canvas_width=max(100,px(width-scroll_width-10));content_width=max(90,canvas_width-px(10*self.scale));minimum=px(320*self.scale);gap=px(6*self.scale)
        maximum=max(1,min(3,(content_width+gap)//(minimum+gap)));requested=settings.get('columns','auto')
        cols=maximum if requested=='auto' else min(maximum,max(1,int(requested)))
        self.owner.effective_columns=cols;self.owner.layout_note='' if requested=='auto' or cols==int(requested) else 'Недостаточно ширины: '+str(cols)+' из '+str(requested)+' колонок; предпочтение сохранено.'
        colwidth=(content_width-gap*(cols-1))/cols;logical=colwidth/self.scale
        self.canvas=self.body;self.body.configure(width=px(canvas_width),height=max(60,px(height-header_h-tools_h-footer_h)))
        ys=[px(5*self.scale)]*cols;positions={}
        for index,g in enumerate(p['groups']):
            col=index%cols;self.origin=px(5*self.scale+col*(colwidth+gap));self.width=logical
            top=ys[col];y=top/self.scale;h=self._card_height(g,logical)
            self._card(g,y,logical,h,settings);bottom=top+px(h*self.scale);positions[g['key']]=(top,bottom);ys[col]=bottom+gap
        if not p['groups']:
            self.origin=0;self.width=content_width/self.scale
            text=(model or {}).get('notice') or ('Стройка покрыта грузом · закупка не нужна' if p['buy']==0 else 'Цель или данные HUD не подтверждены')
            self.text(10,12,text,14,MUTED,width=self.width-20);ys[0]=px(90*self.scale)
        total=max(ys)+px(5*self.scale);self.body.configure(scrollregion=(0,0,px(canvas_width),px(total)))
        self.positions=positions
        if anchor and anchor[0] in positions:self.body.yview_moveto(max(0,positions[anchor[0]][0]+anchor[1])/max(1,total))
        else:self.body.yview_moveto(fraction)
        self.canvas=self.footer;self.origin=0;self.width=width/self.scale
        suppliers=len((model or {}).get('stations',[])) if (model or {}).get('mode')!='unload' else int(bool(p['groups']))
        self.text(8,5,str(suppliers)+' пост. · '+str(len((model or {}).get('goods',[])))+' тов. · '+str(cols)+' столб.',11,MUTED,width=self.width*.60)
        self.text(self.width-9,5,('Груз ? · ' if p['partial'] else '')+('Склад ?' if p['stockUnknown'] else 'Вне плана: '+fmt((model or {}).get('missing'))+' т'),11,GOLD if p['critical'] else MUTED,anchor='ne',width=self.width*.38)
        self.footer.configure(height=footer_h,width=px(width));self.canvas=self.body;self.origin=0;self.width=content_width/self.scale
        if self.owner.interactive and not self.owner.settings_mode:
            self.canvas=self.header;self.width=width/self.scale
            for x in (2,self.width-12):
                self.rect(x,2,10,2,CYAN);self.rect(x,2,2,8,CYAN)
            self.canvas=self.footer
            for x in (2,self.width-12):
                self.rect(x,footer_h/self.scale-3,10,2,CYAN);self.rect(x,footer_h/self.scale-11,2,8,CYAN)
            self.canvas=self.body;self.width=content_width/self.scale
        self.minimum_height=header_h+tools_h+footer_h+px(60*self.scale)
        return max(px(height),self.minimum_height)
