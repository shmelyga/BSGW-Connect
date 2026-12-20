"""HUD view-model: authoritative C allocation + the exact local A planner."""
import copy
import json
import math
import re
import threading
import time
from .hud_engine import calculate,PlannerUnavailable
from .overlay import label,connect_request,target_key,normalize_site,shortages


def display_site_name(value):
    """Localise Frontier's raw first-port ship token for display only."""
    return re.sub(r'^Orbital Construction Site:\s*','Орбитальная стройка: ',re.sub(r'^\$EXT_PANEL_ColonisationShip;\s*','Колонизационный корабль: ',str(value or ''),flags=re.I),flags=re.I)

def number(v,limit=1000000000):return type(v) is int and 0<=v<=limit

def identity(raw):
    if not isinstance(raw,dict) or not isinstance(raw.get('accountId'),str) or raw.get('version')!=1 or not number(raw.get('revision')) or not number(raw.get('serverTime'),2**53-1):raise ValueError('hud_packet')
    site=raw.get('site');context=raw.get('context');carriers=raw.get('carriers')
    if not isinstance(context,dict) or context.get('mode') not in ('direct','load','unload') or not number(context.get('revision')) or not isinstance(carriers,list) or len(carriers)>10000:raise ValueError('hud_context')
    key=target_key(raw['target'].get('system'),raw['target'].get('marketId')) if isinstance(raw.get('target'),dict) else None
    if raw.get('target') is not None and key is None:raise ValueError('hud_target')
    if site is not None:
        if not isinstance(site,dict) or not isinstance(site.get('requirements'),list) or len(site['requirements'])>200:raise ValueError('hud_site')
        for g in site['requirements']:
            if not isinstance(g,dict) or not re.fullmatch(r"[a-z0-9_'-]{2,80}",g.get('id','')) or not all(number(g.get(k)) for k in ('required','provided')):raise ValueError('hud_good')
    allocation=raw.get('allocation')
    if allocation is not None:
        if not isinstance(allocation,dict) or allocation.get('accountId')!=raw['accountId'] or not isinstance(allocation.get('goods'),list) or len(allocation['goods'])>200 or not isinstance(allocation.get('sites'),list):raise ValueError('hud_allocation')
        for g in allocation['goods']:
            if not isinstance(g,dict) or not re.fullmatch(r"[a-z0-9_'-]{2,80}",g.get('id','')) or not all(number(g.get(k)) for k in ('remaining','inTransit','onCarriers','onSelectedCarrier','toBuy','loadable')):raise ValueError('hud_allocation_goods')
        if context['mode']=='direct':raise ValueError('hud_mode')
    suppliers=raw.get('suppliers')
    if not isinstance(suppliers,dict) or not number(suppliers.get('revision')) or not isinstance(suppliers.get('locks'),dict) or len(suppliers['locks'])>100:raise ValueError('hud_suppliers')
    return key


def fresh_pilots(cargo,server_now):
    pilots=[]
    if not isinstance(cargo,dict):return pilots
    for p in cargo.get('pilots',[]):
        if not isinstance(p,dict) or type(p.get('own')) is not bool or not number(p.get('expiresAt'),2**53-1) or p['expiresAt']<=server_now:continue
        goods=p.get('goods')
        if not isinstance(goods,dict) or len(goods)>200 or any(not isinstance(k,str) or not number(v,1000000) for k,v in goods.items()):continue
        pilots.append(p)
    return pilots


class HudData:
    def __init__(self,legacy,request=connect_request,engine=calculate):
        self.legacy=legacy;self.request=request;self.engine=engine;self.lock=threading.RLock()
        self.enabled=False;self.server=False;self.token='';self.generation=0;self.packet=None;self.received=0.;self.markets={};self.model=None;self.busy=False;self.next_network=0.;self.next_build=0.;self.local_stamp=None;self.error='';self.command=None
        self.preferences={'radius':30,'ageHours':168,'carriers':'exclude','pad':'auto','planMode':'stops','cargoCapacity':None,'manualCapacity':False};self.signature=None;self.expected=None
        self.action_status=None;self.action_counter=0
        self.dock_stamp=None
        self.market_dock=None
        from .station_client import LocalMarket
        self.local_market=LocalMarket()
    def configure(self,enabled,server,token,pad,preferences=None,expected=None):
        with self.lock:
            incoming={**self.preferences,**(preferences or {}),'pad':pad}
            signature=(enabled,server,token,json.dumps(incoming,sort_keys=True),expected)
            if signature==self.signature:return
            if not enabled or token!=self.token:self.local_market.clear()
            self.expected=expected;self.signature=signature;self.generation+=1;self.enabled=enabled;self.server=server;self.token=token;self.preferences=incoming
            self.packet=None;self.model=None;self.received=0;self.next_network=self.next_build=0;self.markets={};self.local_stamp=None;self.error='';self.command=None
            self.action_status=None
    def stop(self):
        self.configure(False,False,'','auto')
    def snapshot(self):
        with self.lock:
            m=copy.deepcopy(self.model)
            if m and m.get('deadline',0)<=time.monotonic():
                m['stale']=True;m['notice']='Срез груза устарел; требуется обновление. Прогноз не подтверждён.'
                for field in ('forecast','planned','take','trips','missing','shipTons'):m[field]=None
                for good in m.get('goods',[]):
                    for field in ('own','other','stock','buy'):good[field]=None
                    good['estimated']=True
                m['pages']=[]
                m['stations']=[]
            if m:m['offline']=bool(self.error);m['error']=self.error
            if m and hasattr(self.legacy,'station_snapshot'):
                m['docked']=self.legacy.station_snapshot()
                if m.get('marketRevision')!=self.local_market.revision:m.pop('localMarket',None)
            return m
    def poll(self):
        cargo,stamp,capacity,pad=self.legacy.cooperative_ship_snapshot()
        with self.lock:
            now=time.monotonic()
            dock=self.legacy.station_snapshot() if hasattr(self.legacy,'station_snapshot') else None
            dock_stamp=(dock,self.local_market.revision) if dock else None
            changed=(stamp,capacity,pad)!=self.local_stamp or dock_stamp!=self.dock_stamp
            due=now>=self.next_network or changed or self.command is not None or self.model is None or self.model.get('deadline',float('inf'))<=now
            if not self.enabled or self.busy or now<self.next_build or not due:return
            self.busy=True;self.next_build=now+1;self.local_stamp=(stamp,capacity,pad);self.dock_stamp=dock_stamp
            generation=self.generation;network=now>=self.next_network;self.next_network=now+15 if network else self.next_network
            config=(self.server,self.token,copy.deepcopy(self.preferences));command=self.command;self.command=None
        threading.Thread(target=self._refresh,args=(generation,network,config,command),daemon=True,name='BSGW HUD projection').start()
    def action(self,body):
        with self.lock:
            if not self.server or not self.token:raise ValueError('Для действия требуется синхронизация цели Connect')
            if self.packet and self.packet.get('legacyApi'):raise ValueError('Для этого действия требуется API HUD V2')
            if self.command is not None or self.action_status and self.action_status['state']=='pending':raise ValueError('Дождитесь предыдущего действия')
            self.action_counter+=1;self.action_status={'id':self.action_counter,'state':'pending','action':body.get('action') if body.get('action') in ('supplier','transport') else 'other'}
            self.command=copy.deepcopy(body);self.next_network=self.next_build=0
            return self.action_counter

    def metadata_snapshot(self,with_stamp=False):
        with self.lock:
            data=(copy.deepcopy(self.packet),copy.deepcopy(self.action_status))
            return (*data,self.received) if with_stamp else data

    def _cache_metadata(self,generation,packet,received):
        key=identity(packet)
        with self.lock:
            if generation!=self.generation:return False
            if self.expected and (packet['accountId'],packet['revision'],key)!=self.expected:raise ValueError('hud_revision')
            def signature(p):return (p.get('accountId'),p.get('revision'),p.get('context',{}).get('revision'),p.get('suppliers',{}).get('revision'),p.get('targetStatus'))
            if self.model and signature(self.model.get('packet',{}))!=signature(packet):self.model=None
            self.packet=copy.deepcopy(packet);self.received=received
            return True

    def metadata_poll(self,force=False):
        # Explicit Connect window can read allowed context without enabling HUD,
        # cargo sharing or a local JS engine. Same worker/rate/generation boundary.
        if self.enabled and not force:self.poll();return
        with self.lock:
            if not self.server or not self.token or self.busy or not force and self.command is None and time.monotonic()<self.next_network:return
            self.busy=True;self.next_network=time.monotonic()+15;generation=self.generation;token=self.token
            command=self.command;self.command=None;config=(self.server,self.token,copy.deepcopy(self.preferences))
        if command is not None:
            threading.Thread(target=self._refresh,args=(generation,True,config,command,True),daemon=True,name='BSGW Connect action').start();return
        def worker():
            try:
                try:packet=self.request(token,'hud')
                except OSError as exc:
                    if str(exc)!='connect_404':raise
                    packet=self.legacy_api_packet(token)
                if self._cache_metadata(generation,packet,time.monotonic()):
                    with self.lock:
                        if generation==self.generation:self.error=''
            except Exception as exc:
                with self.lock:
                    if generation==self.generation:
                        if isinstance(exc,ValueError) or str(exc) in ('connect_401','connect_403'):self.packet=self.model=None
                        self.error='Контекст недоступен: нет подтверждённого ответа API'
            finally:
                with self.lock:self.busy=False
        threading.Thread(target=worker,daemon=True,name='BSGW Connect context').start()
    def _refresh(self,generation,network,config,command,metadata_only=False):
        server,token,prefs=config
        confirmed=False
        try:
            if command is not None:
                response=self.request(token,'hud',command)
                # Existing POST contracts return mutation acknowledgements,
                # not the full versioned GET projection. A successful write
                # stays confirmed even if the follow-up read fails.
                if not isinstance(response,dict):raise ValueError('hud_action_reply')
                with self.lock:
                    if generation!=self.generation:return
                    actor=(self.packet or {}).get('accountId') or (self.expected[0] if self.expected else None)
                    if actor and response.get('accountId')!=actor:raise ValueError('hud_action_actor')
                    self.model=None;self.packet=None;self.received=0
                if response.get('version')==1 and not self._cache_metadata(generation,response,time.monotonic()):return
                confirmed=True;network=True
                with self.lock:
                    if generation==self.generation and self.action_status:self.action_status['state']='confirmed'
            with self.lock:packet=copy.deepcopy(self.packet);received=self.received
            if server:
                if network or packet is None:
                    try:packet=self.request(token,'hud')
                    except OSError as exc:
                        if str(exc)!='connect_404':raise
                        packet=self.legacy_api_packet(token)
                    key=identity(packet);received=time.monotonic()
                    if self.expected and (packet['accountId'],packet['revision'],key)!=self.expected:raise ValueError('hud_revision')
                if packet is None:raise ValueError('hud_unavailable')
                if not self._cache_metadata(generation,packet,received):return
            else:
                key,oldsite,_=self.legacy.snapshot()
                if not key:return self._publish(generation,None,None,0)
                raw=self.legacy.fetch('/api/v1/colonization/sites',{'system':key[0]})
                site=next((s for s in raw.get('data',{}).get('sites',[]) if str(s.get('marketId'))==key[1] and s.get('system','').casefold()==key[0].casefold() and s.get('requirementSource')=='journal'),None)
                if site is None and oldsite:
                    site={'system':key[0],'marketId':key[1],'name':oldsite['name'],'status':oldsite['status'],'requirements':[{'id':k,'name':label(k),'required':v,'provided':0} for k,v in shortages(oldsite)]}
                packet={'accountId':'local','revision':0,'target':{'system':key[0],'marketId':key[1]},'site':site,'targetStatus':site['status'] if site else 'unknown','context':{'mode':'direct','revision':0},'suppliers':{'revision':0,'locks':{}},'cargo':None,'allocation':None,'serverTime':int(time.time()*1000),'carriers':[],'sites':[]};received=time.monotonic()
            if metadata_only:
                with self.lock:
                    if generation==self.generation:self.error=''
                return
            model=self.build(packet,received,prefs,network)
            self._publish(generation,model,packet,received)
        except Exception as exc:
            with self.lock:
                if generation==self.generation:
                    if command is not None and not confirmed and self.action_status:
                        code=str(exc);reason={'connect_409':'conflict','connect_401':'access','connect_403':'access','connect_429':'rate','connect_400':'invalid','connect_404':'unsupported'}.get(code)
                        self.action_status.update(state='failed' if reason else 'unknown',reason=reason or 'network')
                    if isinstance(exc,ValueError) or str(exc) in ('connect_401','connect_403'):self.model=None;self.packet=None
                    self.error='План недоступен: '+('локальный движок расчёта' if isinstance(exc,PlannerUnavailable) else 'нет подтверждённого ответа API');self.next_network=min(self.next_network,time.monotonic()+10)
        finally:
            with self.lock:self.busy=False
    def legacy_api_packet(self,token):
        # Previous servers support direct HUD work. Never infer an unavailable
        # carrier allocation from an old endpoint or a fabricated zero stock.
        try:context=self.request(token,'carriers')
        except OSError as exc:
            if str(exc)!='connect_404':raise
            context={'revision':0,'mode':'direct'}
        if context.get('mode')!='direct':raise ValueError('hud_carrier_contract_unavailable')
        target=self.request(token,'target');key=target_key((target.get('target') or {}).get('system'),(target.get('target') or {}).get('marketId'))
        raw=self.legacy.fetch('/api/v1/colonization/sites',{'system':key[0]}) if key else {}
        site=next((s for s in raw.get('data',{}).get('sites',[]) if str(s.get('marketId'))==key[1] and s.get('system','').casefold()==key[0].casefold() and s.get('requirementSource')=='journal'),None) if key else None
        cargo=self.request(token,'cargo') if site and site.get('status')=='active' else None
        if cargo and cargo.get('revision')!=target['revision']:raise ValueError('hud_cargo_revision')
        return {'version':1,'legacyApi':True,'accountId':target['accountId'],'serverTime':int(time.time()*1000),'revision':target['revision'],'target':target.get('target'),'targetStatus':target.get('targetStatus','unknown'),'context':context,'suppliers':target.get('suppliers',{'revision':0,'locks':{}}),'site':site,'cargo':cargo,'allocation':None,'cargoBySite':[],'sites':[],'carriers':[]}

    def _publish(self,generation,model,packet,received):
        with self.lock:
            if generation==self.generation:self.model=model;self.packet=packet;self.received=received;self.error=''
    def build(self,packet,received,prefs,network):
        elapsed=max(0,time.monotonic()-received);now=packet['serverTime']+elapsed*1000;site=packet.get('site');a=packet.get('allocation');mode=packet['context']['mode'] if a else 'direct'
        cargo,observed,capacity,pad=self.legacy.cooperative_ship_snapshot()
        local_fresh=cargo is not None and 0<=time.time()*1000-observed<=180000
        inventory=dict(cargo) if local_fresh else None
        key=(packet.get('target') or {}).get('marketId');destination=(site or {}).get('name') or 'Цель не подтверждена';system=(site or {}).get('system') or (packet.get('target') or {}).get('system') or ''
        m={'key':(packet['accountId'],packet['revision'],packet['context']['revision'],mode,key),'mode':mode,'siteName':destination,'siteSystem':system,'target':destination,'targetSystem':system,'shipTons':sum(cargo.values()) if local_fresh else None,'source':None,'goods':[],'pages':[],'forecast':None,'remaining':None,'capacity':prefs['cargoCapacity'] if prefs.get('manualCapacity') else capacity,'deadline':float('inf'),'stale':False,'notice':'','packet':packet,'font':'','trips':None}
        m['received']=received
        if packet.get('legacyApi'):m['notice']='Прежний API: прямая схема. Обратные замки и контекст ФК требуют API HUD V2.'
        if not site or site.get('status')!='active':
            m['notice']='Стройка завершена · Journal' if site and site.get('status')=='completed' else 'Нет подтверждённой активной стройки';return m
        pilots=fresh_pilots(packet.get('cargo'),now)
        deadlines=[received+max(0,(p['expiresAt']-packet['serverTime'])/1000) for p in pilots]
        if local_fresh:deadlines.append(time.monotonic()+max(0,(observed+180000-time.time()*1000)/1000))
        if deadlines:m['deadline']=min(deadlines)
        own_report=next((p for p in pilots if p['own']),None)
        others_unknown=packet.get('cargo') is None or packet['cargo'].get('otherParticipants',sum(not p.get('own',False) for p in packet['cargo'].get('participants',[])))>sum(not p['own'] for p in pilots)
        locks={k:{**v,'key':v['system'].lower()+'\x1f'+v['station'].lower()} for k,v in packet['suppliers']['locks'].items()}
        if mode=='direct':
            rows=[{'id':g['id'],'name':label(g['id']),'remaining':max(0,g['required']-g['provided']),'searchable':True} for g in site['requirements'] if g['required']>g['provided']]
            prepared=[{'own':False,'goods':p['goods']} for p in pilots if not p['own']]
            if inventory is not None:prepared.append({'own':True,'goods':{g['id']:inventory.get(g['id'],0) for g in rows}})
            elif own_report:prepared.append({'own':True,'goods':own_report['goods']})
            initial=self.engine({'stock':True,'rows':rows,'own':{},'pilots':prepared,'capacity':m['capacity']})
            stock=initial['stock'];need=stock['purchaseRows'];reference=system
            for g in stock['goods']:
                names=[(p['name'],p['goods'].get(g['id'],0)) for p in pilots if not p['own'] and p['goods'].get(g['id'],0)>0]
                m['goods'].append({'id':g['id'],'name':label(g['id']),'remaining':g['remaining'],'own':g['aboard'],'other':None if others_unknown else g['other'],'otherFresh':g['other'],'stock':None,'buy':g['toBuy'],'names':names,'estimated':g['aboard'] is None or others_unknown})
            m['forecast']=stock['shortTons']
        else:
            m['source']=a['carrier'];reference=a['carrier']['meta'].get('system') or '';m['target']=a['carrier']['meta'].get('name') if mode=='load' else destination
            if mode=='load':m['targetSystem']=reference
            # The server C allocation remains authoritative across tasks/sites.
            # Unshared local cargo changes only this private view. An ambiguous
            # overlap is held conservatively rather than counted on FC and ship.
            need=[];held={}
            for g in a['goods']:
                mine=own_report['goods'].get(g['id'],0) if own_report else 0;local=inventory.get(g['id'],0) if inventory is not None else mine if own_report else None
                extra=max(0,(local or 0)-mine);hold=min(extra,g['onSelectedCarrier']);stock=max(0,g['onCarriers']-hold);own=min(g['remaining'],(local or 0));other=max(0,g['inTransit']-mine);buy=max(0,g['remaining']-own-other-stock)
                held[g['id']]=hold;amount=min(buy,g['loadable'])
                unknown=a['carrier']['state']=='unknown' or a['carrier'].get('kind')=='squadron' and g['id'] not in (a['carrier'].get('stock') or {}) or g['id'] in a['carrier'].get('uncertain',[])
                names=[]
                for report in packet.get('cargoBySite',[]):
                    for pilot in fresh_pilots(report,now):
                        if not pilot['own'] and pilot['goods'].get(g['id'],0)>0:names.append((pilot['name'],pilot['goods'][g['id']]))
                m['goods'].append({'id':g['id'],'name':label(g['id']),'remaining':g['remaining'],'own':local,'other':None if others_unknown else other,'otherFresh':other,'stock':None if unknown else max(0,g['onSelectedCarrier']-hold),'allStock':stock,'buy':buy,'names':names,'estimated':local is None or hold>0 or unknown or others_unknown})
                if amount>0:need.append({'id':g['id'],'name':label(g['id']),'remaining':amount,'searchable':True})
            expiries=[p['expiresAt'] for c in packet.get('cargoBySite',[]) for p in c.get('pilots',[]) if p.get('expiresAt',0)>packet['serverTime']]
            if expiries:m['deadline']=min(m['deadline'],received+max(0,(min(expiries)-packet['serverTime'])/1000))
            m['forecast']=sum(g['remaining'] for g in need)
            if a['carrier']['state']=='market':m['notice']='Доступны рыночные ордера; полный личный склад скрыт.'
            elif a['carrier']['state']=='unknown':m['notice']='Склад неизвестен; доступный остаток не подтверждён.'
            elif a['carrier']['state']=='experimental':m['notice']='Эксперимент · расчёт банка, не подтверждённый склад.'
            if a.get('loadCapacity',{}).get('source')=='unverified-bank' and mode=='load':m['notice']='Эксперимент · вместимость товарного банка неизвестна; план без проверенного лимита.'
            if mode=='unload':
                for dest in a['sites']:
                    goods=[]
                    for g in dest['goods']:
                        if g['remaining']<=0:continue
                        tons=sum(v['tons'] for v in g['carriers'] if v['carrierId']==a['carrier']['id']);overlap=min(tons,held.get(g['id'],0));tons-=overlap;held[g['id']]=max(0,held.get(g['id'],0)-overlap)
                        unknown=next((v['stock'] is None for v in m['goods'] if v['id']==g['id']),True)
                        if tons<=0 and not unknown:continue
                        report=next((v for v in packet.get('cargoBySite',[]) if v.get('target',{}).get('marketId')==dest['marketId']),None)
                        own_pilot=next((v for v in fresh_pilots(report,now) if v['own']),None)
                        mine=(inventory.get(g['id'],0) if inventory is not None else own_pilot['goods'].get(g['id'],0) if own_pilot else None) if dest['marketId']==key else 0
                        counted=own_pilot['goods'].get(g['id'],0) if own_pilot else 0
                        goods.append({'id':g['id'],'name':label(g['id']),'tons':None if unknown else tons,'remaining':g['remaining'],'own':mine,'other':max(0,g['inTransit']-counted),'stock':None if unknown else tons})
                    for offset in range(0,len(goods),3):m['pages'].append({'key':dest['marketId']+':'+str(offset//3),'marketId':dest['marketId'],'system':reference,'station':a['carrier']['meta'].get('name') or 'ФК','destination':dest['name'],'kind':'Fleet Carrier','distance_ly':None,'arrival_ls':None,'pad':3,'observed':a['carrier'].get('stockAt'),'goods':goods[offset:offset+3]})
                m['forecast']=None;m['remaining']=sum(g['remaining'] for g in m['goods'])
                allocated=[]
                for dest in a['sites']:
                    goods=[g for page in m['pages'] if page['key'].startswith(dest['marketId']+':') for g in page['goods'] if g.get('tons') is not None and g['tons']>0]
                    if goods:allocated.append({'key':dest['marketId'],'system':dest['system'],'station':dest['name'],'goods':goods})
                assigned={'stations':allocated}
                trips=self.engine({'allocatedPlan':assigned,'capacity':m['capacity']})
                m['trips']=trips['trips']['deliveryTrips'] if trips.get('trips') else None
                m['take']=sum(g['tons'] for station in allocated for g in station['goods']) if a['carrier']['state']!='unknown' else None
                m['missing']=sum(g['buy'] for g in m['goods'])
                return m
        m['remaining']=sum(g['remaining'] for g in m['goods'])
        if not reference:m['notice']='Система ФК неизвестна; поиск не выполняется.';return m
        dock=self.legacy.station_snapshot() if hasattr(self.legacy,'station_snapshot') else None
        # The previous search may predate the station's latest market report.
        # Do one refresh on arrival, never on every cargo or Market event.
        refresh_dock=bool(dock and dock!=self.market_dock)
        if need or not dock:self.market_dock=dock
        results={};query_pad=prefs['pad'] if prefs['pad']!='auto' else {'S':'any','M':'M','L':'L'}.get(pad,'L')
        for g in need:
            query={'commodity':g['id'],'reference':reference,'radius':prefs['radius'],'mode':'buy','min_volume':1,'max_age':math.ceil(prefs['ageHours']/24),'carriers':prefs['carriers'],'pad':query_pad,'sort':'distance'};cache_key=json.dumps(query,sort_keys=True)
            cached=self.markets.get(cache_key)
            fresh_cache=cached is not None and time.monotonic()-cached[0]<=300
            if refresh_dock or not fresh_cache:
                try:
                    result=self.legacy.fetch('/api/v1/trade/search',query);result=result.get('data',result);self.markets[cache_key]=(time.monotonic(),result)
                except Exception:
                    if fresh_cache:
                        result={**cached[1],'complete':False,'exhaustive':False}
                        self.markets[cache_key]=(cached[0],result)
                    else:
                        result={'items':[],'error':'market_unavailable'}
            else:result=cached[1]
            result={**result,'items':[o for o in result.get('items',[]) if self._fresh_offer(o,prefs['ageHours'],query_pad)]};results[g['id']]=result
        # Re-read after the requests in case the pilot undocked.
        dock=self.legacy.station_snapshot() if hasattr(self.legacy,'station_snapshot') else None
        market=self.local_market.snapshot(dock)
        if market:
            self._apply_local_market(m,market,reference,results,prefs,query_pad)
        plan=self.engine({'need':need,'results':results,'reference':reference,'currentMarketId':(dock or {}).get('marketId'),'locks':locks,'mode':prefs['planMode'],'capacity':m['capacity']})
        m['planned']=plan['plan']['coveredTons'];m['missing']=sum(g['tons'] for g in plan['plan']['missing'])
        m['trips']=plan['trips']['deliveryTrips'] if plan.get('trips') else None
        m['stations']=[{'key':st['key'],'system':st['order']['system'],'station':st['order']['station'],'marketId':str(st['order'].get('market_id') or ''),'kind':st['order'].get('station_type',''),'distance_ly':st['order'].get('distance_ly'),'arrival_ls':st['order'].get('arrival_ls'),'pad':st['order'].get('pad'),'observed':st['order'].get('reported_at'),'goods':st['goods'],'tons':st['tons']} for st in plan.get('presentation',[])]
        for st in plan['plan']['stations']:
            order=next((o for result in results.values() for o in result.get('items',[]) if o['system'].lower()+'\x1f'+o['station'].lower()==st['key']),{})
            for offset in range(0,len(st['goods']),3):
                m['pages'].append({'key':st['key']+':'+str(offset//3),'system':st['system'],'station':st['station'],'kind':st.get('station_type',order.get('station_type','')),'distance_ly':st.get('distance_ly'),'arrival_ls':order.get('arrival_ls'),'pad':order.get('pad'),'observed':order.get('reported_at'),'goods':[{**g,'name':label(g['id']),'locked':g['id'] in locks} for g in st['goods'][offset:offset+3]]})
        for g in plan['plan']['missing']:
            m['pages'].append({'key':'missing:'+g['id'],'system':'','station':'Поставщик не найден','kind':'unknown','goods':[{**g,'name':label(g['id']),'locked':g['id'] in locks}], 'missing':True})
        if any(not result.get('complete',False) and not result.get('exhaustive',False) for result in results.values()):m['limited']=True
        return m
    def _apply_local_market(self,model,market,reference,results,prefs,pad):
        from .overlay import stamp
        mid=market['marketId']
        local=market['system'].casefold()==reference.casefold()
        carrier='carrier' in market['kind'].casefold()
        allowed=prefs['carriers']=='all' or (carrier and prefs['carriers']=='only') or (not carrier and prefs['carriers']=='exclude')
        # Location can omit LandingPads after restart. Borrow only a known
        # pad from fresh offers for this exact port. Never copy price or stock.
        size=market['pad']
        if size is None:
            pads={o.get('pad') for result in results.values() for o in result.get('items',[])
                  if str(o.get('market_id'))==mid
                  and str(o.get('system')).casefold()==market['system'].casefold()
                  and str(o.get('station')).casefold()==market['station'].casefold()
                  and type(o.get('pad')) is int and o['pad'] in (1,2,3)}
            if len(pads)==1:size=pads.pop()
        quotes={}
        for good in model['goods']:
            key=good['id']
            quote=market['quotes'].get(key.replace('_','').lower())
            items=results.get(key,{}).get('items',[])
            if quote is None:
                if key.replace('_','').lower() in market['traded']:
                    items[:]=[o for o in items if str(o.get('market_id'))!=mid]
                continue
            prior=[o for o in items if str(o.get('market_id'))==mid]
            if any((stamp(o.get('reported_at') or o.get('observed_at')) or 0)>stamp(market['observed']) for o in prior):continue
            quotes[key]=quote
            # A local zero supersedes a positive older quote, even if the new
            # observation fails a recommendation filter. Never update shared cache.
            items[:]=[o for o in items if str(o.get('market_id'))!=mid]
            distance=0 if local else next((o.get('distance_ly') for o in prior if str(o.get('system')).casefold()==market['system'].casefold()),None)
            volume,price=quote
            if not allowed or not volume or not price or not isinstance(distance,(float,int)) or not 0<=distance<=prefs['radius']:continue
            order={'market_id':int(mid),'system':market['system'],'station':market['station'],
                   'station_type':market['kind'],'pad':size,'arrival_ls':market['arrival_ls'],
                   'distance_ly':distance,'volume':volume,'price':price,'reported_at':market['observed']}
            if self._fresh_offer(order,prefs['ageHours'],pad):items.append(order)
        model['marketRevision']=market['revision']
        model['localMarket']={**market,'quotes':quotes}

    @staticmethod
    def _fresh_offer(o,hours,pad):
        from .overlay import stamp
        if not isinstance(o,dict):return False
        when=stamp(o.get('reported_at') or o.get('observed_at'))
        return bool(when and -300<=time.time()-when<=hours*3600 and (pad not in ('M','L') or type(o.get('pad')) is int and o['pad']>=(3 if pad=='L' else 2)))
