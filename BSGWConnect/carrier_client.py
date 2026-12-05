"""Minimal carrier observations. Frontier responses/ship inventories stay local."""
from collections.abc import Mapping
from datetime import datetime,timezone
import json
import hashlib
from urllib.error import HTTPError
import re
import threading
import time
from .station_client import StationQueue
from .client import _default_send
from .overlay import CargoState

ENDPOINT='https://bsgw-75.ru/api/v1/auth/connect/carriers'
KNOWN={'MarketBuy','MarketSell','CargoTransfer','CollectCargo','EjectCargo','MiningRefined','CargoDepot','MissionCompleted','MissionAbandoned','SearchAndRescue','SellDrones','BuyDrones'}


def number(v,maximum=1000000):
    if isinstance(v,bool):return None
    if isinstance(v,int):n=v
    elif isinstance(v,str) and re.fullmatch(r'[0-9]{1,16}',v):n=int(v)
    elif isinstance(v,float) and v.is_integer():n=int(v)
    else:return None
    return n if 0<=n<=maximum else None


def identity(v):
    n=number(v,2**53-1)
    return str(n) if n else None


def commodity(v):
    if not isinstance(v,str):return None
    v=v.lower().strip();v=re.sub(r'^\$','',v);v=re.sub(r'_name;$','',v);v=v.replace(' ','')
    return v if re.fullmatch(r"[a-z0-9_'-]{2,80}",v) else None


def name(v,hex_name=False):
    if not isinstance(v,str):return None
    if hex_name:
        try:v=bytes.fromhex(v).decode('utf-8')
        except (ValueError,UnicodeError):return None
    v=' '.join(v.split())
    return v if 1<=len(v)<=80 and v.isprintable() else None


def stamp(v):
    try:
        d=datetime.fromisoformat(v.replace('Z','+00:00'))
        return int(d.timestamp()*1000) if d.tzinfo else None
    except (ValueError,TypeError,AttributeError):return None


def packet(cmdr,carrier,kind,at,data):
    return {'cmdr':cmdr,'carrierId':carrier,'event':{'event':'CarrierObservation','timestamp':datetime.fromtimestamp(at/1000,timezone.utc).isoformat().replace('+00:00','Z'),'MarketID':carrier,'kind':kind,'at':at,'data':data}}


class CarrierTracker:
    def __init__(self):
        self.lock=threading.RLock();self.reset()
    def reset(self):
        self.cmdr=None;self.own=None;self.own_at=0;self.own_call=None;self.docked=None;self.context={};self.cargo=CargoState();self.before=None;self.bank_ship=None
    def set_context(self,data):
        with self.lock:self.context=data if isinstance(data,dict) else {}
    def observe(self,cmdr,entry,state,system,live):
        if not live or not isinstance(entry,Mapping) or not isinstance(state,Mapping):return []
        at=stamp(entry.get('timestamp'));cmdr=name(cmdr)
        if at is None or not cmdr:return []
        with self.lock:
            if self.cmdr!=cmdr:self.reset();self.cmdr=cmdr
            kind=entry.get('event');result=[]
            if kind in ('LoadGame','Shutdown','ShutDown','Died','JoinACrew','Undocked','FSDJump'):
                self.docked=None;self.before=None
                if kind in ('LoadGame','Shutdown','ShutDown'):self.context={}
            if kind=='Docked':
                self.before=None
                carrier=identity(entry.get('MarketID'));label=name(entry.get('StationName'));location=name(system)
                self.docked={'id':carrier,'name':label,'system':location} if carrier and label and location and 'carrier' in str(entry.get('StationType','')).lower() else None
            if kind=='CarrierStats':
                carrier=identity(entry.get('CarrierID'));call=entry.get('Callsign');label=name(entry.get('Name'))
                if carrier and label and isinstance(call,str) and re.fullmatch(r'[A-Z0-9]{3}-[A-Z0-9]{3}',call):
                    personal='squadron' not in str(entry.get('CarrierType','Personal')).lower()
                    fields={'name':label,'callsign':call,'carrierType':'personal' if personal else 'squadron'}
                    usage=entry.get('SpaceUsage',{})
                    if not isinstance(usage,Mapping):usage={}
                    for src,dst in [('TotalCapacity','capacity'),('FreeSpace','free'),('CargoSpaceReserved','reserved')]:
                        value=number(usage.get(src,entry.get(src)))
                        if value is not None:fields[dst]=value
                    fuel=number(entry.get('FuelLevel'))
                    if fuel is not None:fields['fuel']=fuel
                    access=str(entry.get('DockingAccess','')).lower();fields['docking']={'all':'all','squadron':'squadron','squadronfriends':'squadron','friends':'friends','none':'none'}.get(access,'unknown')
                    result.append(packet(cmdr,carrier,'stats',at,fields))
                    if personal:self.own=carrier;self.own_call=call;self.own_at=at
            if kind=='CarrierLocation':
                carrier=identity(entry.get('CarrierID'));location=name(entry.get('StarSystem',entry.get('SystemName')))
                if carrier and location and carrier==self.own:result.append(packet(cmdr,carrier,'location',at,{'system':location}))
            if kind=='Market' and self.docked:
                dock=dict(self.docked)
                if identity(entry.get('MarketID'))==dock['id']:result.append(('market',dock,at))
            if kind in KNOWN and self.docked:
                changes={};operation='other'
                if kind=='CargoTransfer':
                    operation='transfer'
                    for transfer in entry.get('Transfers',[]):
                        if not isinstance(transfer,Mapping):continue
                        key=commodity(transfer.get('Type'));count=number(transfer.get('Count'));direction=str(transfer.get('Direction','')).lower()
                        if key and count is not None and direction in ('toship','tocarrier'):
                            changes[key]=changes.get(key,0)+(count if direction=='tocarrier' else -count)
                elif kind in ('MarketBuy','MarketSell'):
                    operation='buy' if kind=='MarketBuy' else 'sell';key=commodity(entry.get('Type'));count=number(entry.get('Count'))
                    if identity(entry.get('MarketID'))==self.docked['id'] and key and count is not None:changes[key]=count*(-1 if operation=='buy' else 1)
                else:
                    key=commodity(entry.get('Type'));count=number(entry.get('Count',entry.get('Quantity')))
                    if key and count is not None:changes[key]=count
                if changes and (operation!='transfer' or self.own==self.docked['id']):
                    current=state.get('Cargo',{})
                    evidence={k:current.get(k) for k in changes} if isinstance(current,Mapping) else {}
                    fingerprint=hashlib.sha256(json.dumps(evidence,sort_keys=True).encode()).hexdigest()
                    result.append(packet(cmdr,self.docked['id'],'delta' if operation in ('buy','sell','transfer') else 'known',at,{'goods':changes,'operation':operation,'fingerprint':fingerprint}))
                else:result.append(packet(cmdr,self.docked['id'],'known',at,{'goods':{},'operation':'other'}))
            local=dict(state)
            if kind=='Cargo' and entry.get('Vessel','Ship')=='Ship':
                raw=state.get('CargoJSON',{})
                inventory=entry.get('Inventory')
                if isinstance(raw,Mapping) and stamp(raw.get('timestamp'))==at and raw.get('Vessel','Ship')=='Ship':inventory=raw.get('Inventory')
                if isinstance(inventory,list):
                    parsed={}
                    for v in inventory:
                        if not isinstance(v,Mapping):parsed=None;break
                        k=commodity(v.get('Name'));n=number(v.get('Count'))
                        if k is None or n is None:parsed=None;break
                        parsed[k]=parsed.get(k,0)+n
                    if parsed is not None:local['Cargo']=parsed
            valid=self.cargo.observe(cmdr,entry,local)
            if self.cargo.ship!=self.bank_ship:self.before=None;self.bank_ship=self.cargo.ship
            if kind=='Cargo' and valid and self.docked and (self.context.get('kind')=='squadron' and self.context.get('carrierId')==self.docked['id'] or self.docked['id'] in self.context.get('banks',[])) and self.cargo.inventory is not None:
                snapshot=dict(self.cargo.inventory)
                if self.before is not None:
                    changes={k:self.before.get(k,0)-snapshot.get(k,0) for k in set(self.before)|set(snapshot) if self.before.get(k,0)!=snapshot.get(k,0)}
                    if changes:
                        evidence={k:[self.before.get(k,0),snapshot.get(k,0)] for k in changes}
                        fingerprint=hashlib.sha256(json.dumps(evidence,sort_keys=True).encode()).hexdigest()
                        result.append(packet(cmdr,self.docked['id'],'bank',at,{'goods':changes,'ship':str(self.cargo.ship),'fingerprint':fingerprint}))
                self.before=snapshot
            return result
    def capi(self,data,live,received_ms=None):
        if not live or not isinstance(data,Mapping):return []
        with self.lock:
            carrier=self.own;cmdr=self.cmdr;started=self.own_at;call=self.own_call
        labels=data.get('name',{})
        if not carrier or not cmdr or not isinstance(labels,Mapping) or labels.get('callsign')!=call:return []
        supplied=identity(data.get('id',data.get('carrierId')))
        if supplied and supplied!=carrier:return []
        result=[];until=received_ms or int(time.time()*1000)
        decoded=name(labels.get('filteredVanityName',labels.get('vanityName')),True)
        if decoded:
            profile={'name':decoded,'callsign':call}
            fuel=number(data.get('fuel'))
            if fuel is not None:profile['fuel']=fuel
            result.append(packet(cmdr,carrier,'profile',started,profile))
        # Do not publish CAPI orders/capacity: their observed lag must never
        # supersede Market.json/CarrierStats. Location has its own source time.
        location=name(data.get('currentStarSystem'))
        if location:result.append(packet(cmdr,carrier,'location',started,{'system':location,'source':'CAPI'}))
        cargo=data.get('cargo')
        if not isinstance(cargo,list) or len(cargo)>50000:return result
        counts={};uncertain=set()
        for item in cargo:
            if not isinstance(item,Mapping):return result
            key=commodity(item.get('commodity',item.get('name')));count=number(item.get('qty'))
            if not key or count is None:return result
            counts[key]=counts.get(key,0)+count
            if item.get('mission') or item.get('stolen'):uncertain.add(key)
        if sum(counts.values())>1000000:return result
        result.append(packet(cmdr,carrier,'inventory',started,{'goods':counts,'until':until,'uncertain':sorted(uncertain)}))
        return result


def market_packet(cmdr,dock,at,path):
    try:
        with open(path,encoding='utf-8') as f:data=json.load(f)
        if identity(data.get('MarketID'))!=dock['id'] or stamp(data.get('timestamp')) is None or abs(stamp(data.get('timestamp'))-at)>30000:return None
        quotes={}
        for row in data.get('Items',[]):
            key=commodity(row.get('Name'));values=[number(row.get(k),1000000000) for k in ('Stock','Demand','BuyPrice','SellPrice')]
            if key and all(v is not None for v in values):quotes[key]=dict(zip(('stock','demand','buyPrice','sellPrice'),values))
        return packet(cmdr,dock['id'],'orders',stamp(data['timestamp']),{'name':dock['name'],'system':dock['system'],'goods':quotes})
    except (OSError,ValueError,TypeError,AttributeError):return None


def _send(payload,token):
    try:return _default_send(payload,token,endpoint=ENDPOINT)
    except HTTPError as exc:
        if exc.code==409:raise HTTPError(ENDPOINT,400,'Carrier observation requires reconciliation',exc.headers,None) from None
        raise


class CarrierQueue(StationQueue):
    def __init__(self,path):
        super().__init__(path,send=_send,events=('CarrierObservation',),snapshots=())
