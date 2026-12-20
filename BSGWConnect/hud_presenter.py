"""Pure display projection of A/C/D. Never selects suppliers or recalculates trips."""
import copy
import math
import time

def known(value):return type(value) in (int,float) and math.isfinite(value) and value>=0
def station_key(system,station):return str(system or '').strip().casefold()+'\x1f'+str(station or '').strip().casefold()

def progress(model):
    packet=model.get('packet') or {};aggregate=packet.get('journalProgress')
    if aggregate and known(aggregate.get('required')) and aggregate['required']>0 and known(aggregate.get('provided')):return min(100,int(aggregate['provided']*100/aggregate['required']))
    if model.get('mode') not in (None,'direct'):return None
    site=packet.get('site') or {};rows=site.get('requirements')
    if site.get('requirementSource')!='journal' or not isinstance(rows,list) or not rows:return None
    if any(not known(r.get('required')) or not known(r.get('provided')) for r in rows):return None
    required=sum(r['required'] for r in rows)
    return min(100,max(0,int(sum(min(r['required'],r['provided']) for r in rows)*100/required))) if required else None

def roster(model,good,now):
    packet=model.get('packet') or {};reports=packet.get('cargoBySite') or ([packet['cargo']] if packet.get('cargo') else [])
    rows={};available=False
    for report in reports:
        parts=report.get('participants')
        if parts is not None:available=True
        for i,p in enumerate(parts or []):
            key=p.get('ref') or ('own' if p.get('own') else (p.get('name'),i))
            rows.setdefault(key,{'key':key,'name':p.get('name') or 'Пилот','own':bool(p.get('own')),'tons':None,'status':'expired' if known(p.get('expiresAt')) and p['expiresAt']<=now else 'subscribed','subscribed':True})
        used=set()
        for i,p in enumerate(report.get('pilots',[])):
            key=p.get('ref') or next((k for k,q in rows.items() if k not in used and (q['name'],q['own'])==(p.get('name'),bool(p.get('own')))),('cargo',p.get('name'),i))
            used.add(key)
            row=rows.setdefault(key,{'key':key,'name':p.get('name') or 'Пилот','own':bool(p.get('own')),'tons':None,'status':'unknown','subscribed':False})
            fresh=known(p.get('expiresAt')) and now<p['expiresAt'] and known(p.get('observedAt')) and 0<=now-p['observedAt']<=180000
            if fresh:row.update(tons=p.get('goods',{}).get(good['id'],0),status='fresh')
            else:row.update(tons=None,status='expired')
    own=next((v for v in rows.values() if v['own']),None)
    if good.get('own') is not None:
        if own is None and good['own']>0:
            own={'key':'own-local','name':'Вы','own':True,'subscribed':False};rows['own-local']=own
        if own is not None:own.update(tons=good['own'],status='fresh')
    if model.get('stale'):
        for row in rows.values():row.update(tons=None,status='expired' if row['status']=='fresh' else row['status'])
    return list(rows.values()),available

def docked(group,dock):
    if not dock:return False
    if station_key(group.get('system'),group.get('station'))!=station_key(dock.get('system'),dock.get('station')):return False
    a=str(group.get('marketId') or '');b=str(dock.get('marketId') or '')
    return bool(a and b and a==b)

def _dock_sort_target(groups, dock):
    """A unique legacy port name is a sort hint only, never proof of a market."""
    if not dock or not dock.get('marketId') or not dock.get('system') or not dock.get('station'):
        return None
    key = station_key(dock['system'], dock['station'])
    matches = [g for g in groups if not g.get('ledger') and
               station_key(g.get('system'), g.get('station')) == key]
    for group in matches:
        if group.get('docked'):
            return group
    if len(matches) == 1 and not matches[0].get('marketId'):
        return matches[0]
    return None

def _unload_groups(model):
    source=model.get('source') or {};meta=source.get('meta') or {};goods={}
    for page in model.get('pages',[]):
        for row in page.get('goods',[]):
            old=goods.setdefault(row['id'],{**row,'tons':0,'destinations':[]})
            old['tons']=old['tons']+row['tons'] if old['tons'] is not None and row.get('tons') is not None else None
            old['destinations'].append({'name':page.get('destination'),'tons':row.get('tons')})
    return [{'key':'carrier:'+str(source.get('id','')),'system':meta.get('system') or model.get('targetSystem',''),'station':meta.get('name') or 'ФК','marketId':meta.get('marketId'),'kind':'Fleet Carrier','distance_ly':None,'arrival_ls':None,'observed':source.get('stockAt'),'pad':3,'goods':list(goods.values()),'carrier':True}] if goods else []

def project(model,settings=None):
    settings=settings or {};model=model or {};packet=model.get('packet') or {}
    now=packet.get('serverTime',time.time()*1000)+max(0,time.monotonic()-model.get('received',time.monotonic()))*1000
    goods={g['id']:g for g in model.get('goods',[]) if g.get('remaining',0)>0}
    groups=copy.deepcopy(_unload_groups(model) if model.get('mode')=='unload' else model.get('stations',[]))
    # Compatibility with an already-built alpha.21 view model during reload.
    if not groups and model.get('mode')!='unload':
        merged={}
        for p in model.get('pages',[]):
            if p.get('missing'):continue
            key=station_key(p.get('system'),p.get('station'));g=merged.setdefault(key,{**p,'key':key,'goods':[]});g['goods'].extend(p['goods'])
        groups=list(merged.values())
    allocated={};first={}
    for group in groups:
        group['key']=str(group.get('key') or station_key(group.get('system'),group.get('station')))
        group['docked']=docked(group,model.get('docked'))
        for item in group['goods']:
            if item.get('color')!='alternative' and (item.get('tons') is None or item.get('tons',0)>0):
                first.setdefault(item['id'],group['key'])
                if item.get('tons') is not None:allocated[item['id']]=allocated.get(item['id'],0)+item['tons']
    leftovers=[];covered=[]
    for identifier,g in goods.items():
        if identifier in first:
            residual=max(0,(g.get('buy') or 0)-allocated.get(identifier,0))
            if residual and model.get('mode')!='unload':leftovers.append({'id':identifier,'name':g.get('name',identifier),'tons':residual if model.get('mode')=='direct' else 0,'remaining':residual,'residual':True,'color':'covered'})
            continue
        lock=packet.get('suppliers',{}).get('locks',{}).get(identifier)
        amount=(None if g.get('stock') is None else 0) if model.get('mode')=='unload' else g.get('buy')
        if model.get('mode')!='unload' and amount==0 and not model.get('stale'):
            covered.append({'id':identifier,'name':g.get('name',identifier),'tons':0,'color':'covered'})
            first[identifier]='covered'
            continue
        leftovers.append({'id':identifier,'name':g.get('name',identifier),'tons':amount,'locked':bool(lock) and model.get('mode')!='unload','lockTarget':lock,'blocked':bool(lock),'explanation':('Закреплено: '+str(lock.get('system',''))+' / '+str(lock.get('station',''))+'. Поставщик недоступен в текущей выдаче или фильтрах; замочек сохранён.') if lock else '','color':'recommended' if (amount or 0)>0 else 'covered'})
    if covered:
        groups.append({'key':'covered','system':model.get('siteSystem',''),'station':'В пути или на складе ФК' if model.get('mode')=='load' else 'В пути до стройки','kind':'construction','ledger':True,'goods':covered})
    if leftovers:
        groups.append({'key':'ledger','system':model.get('siteSystem',''),'station':'Потребности без назначения','kind':'construction','ledger':True,'goods':leftovers,'distance_ly':None,'arrival_ls':None})
        for item in leftovers:first.setdefault(item['id'],'ledger')
    for group in groups:
        rows=[];main=[]
        for item in group['goods']:
            g=goods.get(item['id'])
            if not g:continue
            alternative=item.get('color')=='alternative'
            if alternative and (not settings.get('alternatives') or model.get('mode')=='unload' or not (g.get('buy') or 0)>0):continue
            lead=first.get(item['id'])==group['key'] and not alternative
            amount=item.get('tons')
            if model.get('stale'):amount=None
            people,available=roster(model,g,now) if lead else ([],True)
            own=g.get('own');other=g.get('otherFresh',g.get('other'))
            fresh_total=(own or 0)+(other or 0)
            uncertain=own is None or g.get('other') is None or model.get('stale',False)
            transit=min(g['remaining'],fresh_total) if lead and not model.get('stale') and (not uncertain or fresh_total>0) else None if lead and uncertain else 0
            stock=g.get('stock') if model.get('mode')!='direct' else 0
            if model.get('mode')=='unload':remaining=g['remaining'];take=amount
            elif alternative:remaining=g['remaining'];take=item.get('alternative')
            elif group.get('ledger'):remaining=item.get('remaining',g['remaining']);take=amount
            else:
                # Display allocation only: incoming cargo/warehouse are shown
                # once on the first canonical row, never reserved at this port.
                cover=min(g['remaining'],fresh_total+(g.get('allStock',stock) or 0)) if lead else 0
                remaining=(amount or 0)+cover;take=amount
            row={**item,'name':g.get('name',item.get('name',item['id'])),'remaining':remaining,'transit':transit,'partial':bool(lead and uncertain),'buy':take,'stock':stock if lead else 0,'own':own if lead else 0,'other':other if lead else 0,'people':people,'peopleKnown':available,'estimated':bool(g.get('estimated')),'alternative':alternative,'explanation':item.get('explanation',''),'lead':lead}
            if settings.get('onlyBuy') and not alternative and take is not None and take<=0:continue
            rows.append(row)
            if not alternative:main.append(row)
        group['goods']=rows;group['positions']=len(main)
        group['tons']=None if any(r['buy'] is None for r in main) else sum(r['buy'] for r in main)
    market=model.get('localMarket')
    if market and docked(market,model.get('docked')) and model.get('mode')!='unload' and not model.get('stale'):
        here=next((group for group in groups if group.get('docked')),None)
        if here is None:
            here={**market,'key':'dock:'+market['marketId'],'goods':[],'positions':0,'tons':0,'docked':True}
            groups.append(here)
        here['currentMarket']=True
        here['observed']=market['observed']
        for identifier,(volume,price) in market['quotes'].items():
            g=goods.get(identifier)
            if not g or not (g.get('buy') or 0)>0:continue
            row=next((r for r in here['goods'] if r['id']==identifier),None)
            if not row:
                # The local quote can be outside the pad, distance or lock filters.
                # It is informational only and never reserves cargo or adds trips.
                row={'id':identifier,'name':g['name'],'remaining':g['remaining'],'transit':None,
                     'buy':None,'partial':False,'alternative':True,'infoOnly':True,
                     'people':[],'peopleKnown':True,'stock':0}
                here['goods'].append(row)
            possible=min(volume,g['buy']) if price else 0
            row['quote']=f"Запас {volume} т · {price} кр./т · доступно {possible} т" if price else 'Нет предложения о продаже'
            if row.get('infoOnly'):row['quote']+=' · вне плана'
    groups=[g for g in groups if g['goods']]
    sort=settings.get('sort','near')
    raised=_dock_sort_target(groups,model.get('docked')) if settings.get('dockRaise') else None
    def order(g):
        value={'near':g.get('distance_ly'),'arrival':g.get('arrival_ls'),'goods':g['positions'],'tons':g['tons']}.get(sort)
        if sort in ('goods','tons') and value is not None:value=-value
        return (not g.get('currentMarket'),g is not raised,value is None,value if type(value) in (int,float) and math.isfinite(value) else 0,str(g.get('station','')).casefold() if sort=='name' else '',g['key'])
    groups.sort(key=order)
    known_transit=sum(min(g['remaining'],(g.get('own') or 0)+(g.get('otherFresh',g.get('other')) or 0)) for g in goods.values())
    incomplete=any(g.get('own') is None or g.get('other') is None for g in goods.values()) or bool(model.get('stale'))
    if model.get('stale'):known_transit=0
    if not goods and model.get('remaining') is None:incomplete=True
    transit=None if incomplete and not known_transit else known_transit
    count=packet.get('participantCount')
    if count is None and packet.get('cargo') is not None and 'participants' in packet['cargo'] and not packet.get('cargoBySite'):count=len(packet['cargo']['participants'])
    return {'groups':groups,'remaining':model.get('remaining'),'transit':transit,'partial':incomplete,'buy':model.get('take') if model.get('mode')=='unload' else model.get('forecast'),'trips':model.get('trips'),'progress':progress(model),'participants':count,'legacy':bool(packet.get('legacyApi')),'stockUnknown':bool(model.get('mode') in ('load','unload') and (model.get('stale') or any(g.get('stock') is None for g in goods.values()))),'critical':bool(model.get('stale') or any(g.get('stock') is None for g in goods.values()) and model.get('mode')!='direct')}
