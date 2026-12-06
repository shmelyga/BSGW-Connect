"""Bounded initial Journal recovery, normalized by CarrierTracker on its queue worker."""
from pathlib import Path
import hashlib
import json
import os
import tempfile
import threading
import time
from .carrier_client import CarrierTracker,identity,stamp,name

MAX_FILES=64
MAX_FILE_BYTES=8*1024*1024
MAX_TOTAL_BYTES=32*1024*1024
MAX_CACHE_BYTES=512*1024

def active(queue):
    stopping=getattr(queue,'stopping',None)
    return queue.enabled and not (stopping and stopping.is_set())

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

class CarrierBackfill:
    def __init__(self,path):
        self.path=Path(path);self.started=set();self.pending=set();self.retry_after={};self.lock=threading.Lock()
        self.cache={'version':1,'pilots':{}}
        try:
            if self.path.stat().st_size<=MAX_CACHE_BYTES:
                value=json.loads(self.path.read_text('utf-8'))
                if value.get('version')==1 and isinstance(value.get('pilots'),dict):self.cache=value
        except (OSError,ValueError,TypeError):pass
    def reset(self):
        with self.lock:self.started.clear()
    def _save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        content=json.dumps(self.cache,ensure_ascii=False,separators=(',',':')).encode()
        if len(content)>MAX_CACHE_BYTES:return
        temporary=None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent,delete=False) as f:
                temporary=f.name;os.chmod(temporary,0o600);f.write(content);f.flush();os.fsync(f.fileno())
            os.replace(temporary,self.path);temporary=None
        finally:
            if temporary:
                try:os.unlink(temporary)
                except OSError:pass
    def scan(self,directory,cmdr,fid=None):
        """Never recover cargo/transfer/bank events; unknown or mixed sessions are skipped."""
        key=digest([str(Path(directory).resolve()),cmdr.casefold(),fid or ''])
        state=self.cache['pilots'].get(key,{'files':{},'stats':None,'locations':{},'sent':{}})
        fingerprints=state.get('files',{});latest=state.get('stats');locations=state.get('locations',{})
        files=sorted(Path(directory).glob('Journal.*.log'),reverse=True)[:MAX_FILES];used=0;read=0;limited=False;kept={}
        for path in files:
            try:
                stat=path.stat();signature=[stat.st_size,stat.st_mtime_ns]
                if fingerprints.get(path.name)==signature:kept[path.name]=signature;continue
                if stat.st_size>MAX_FILE_BYTES or used+stat.st_size>MAX_TOTAL_BYTES:limited=True;continue
                used+=stat.st_size;read+=1;live=False;owner=False;session_fid=None;valid=[]
                with path.open('r',encoding='utf-8-sig',errors='replace') as stream:
                    for raw in stream:
                        if len(raw)>65536:continue
                        try:e=json.loads(raw)
                        except ValueError:continue
                        if not isinstance(e,dict):continue
                        kind=e.get('event')
                        if kind=='Fileheader':
                            version=str(e.get('gameversion',''));major=version.split('.',1)[0]
                            live=major.isdigit() and int(major)>=4 and 'beta' not in version.casefold()
                        if kind in ('Commander','LoadGame'):
                            pilot=name(e.get('Name') if kind=='Commander' else e.get('Commander'))
                            session_fid=e.get('FID') or session_fid
                            owner=isinstance(pilot,str) and pilot.casefold()==cmdr.casefold() and (not fid or session_fid==fid)
                            if kind=='LoadGame' and e.get('GameMode') not in ('Open','Solo','Group'):owner=False
                        if not live or not owner or kind not in ('CarrierStats','CarrierLocation'):continue
                        at=stamp(e.get('timestamp'))
                        if at is None or at>int(time.time()*1000)+15000:continue
                        if kind=='CarrierStats' and 'squadron' not in str(e.get('CarrierType','Personal')).casefold():
                            tracker=CarrierTracker();items=tracker.observe(cmdr,e,{},None,True)
                            stats=next((v for v in items if isinstance(v,dict) and v['event']['kind']=='stats'),None)
                            if stats and (not latest or stats['event']['at']>latest['event']['at']):latest=stats
                        elif kind=='CarrierLocation':
                            cid=identity(e.get('CarrierID'));system=name(e.get('StarSystem',e.get('SystemName')))
                            if cid and system and (cid not in locations or at>locations[cid].get('at',0)):locations[cid]={'at':at,'entry':{'event':'CarrierLocation','timestamp':e['timestamp'],'CarrierID':cid,'StarSystem':system}}
                kept[path.name]=signature
            except OSError:continue
        observations=[]
        if isinstance(latest,dict) and latest.get('cmdr','').casefold()==cmdr.casefold():
            observations.append(latest);loc=locations.get(latest.get('carrierId'))
            if loc:
                tracker=CarrierTracker();tracker.cmdr=cmdr;tracker.own=latest['carrierId']
                observations+=tracker.observe(cmdr,loc['entry'],{},None,True)
        state.update(files=kept,stats=latest,locations=dict(sorted(locations.items(),key=lambda p:p[1]['at'],reverse=True)[:8]));self.cache['pilots'][key]=state
        self.cache['pilots']=dict(list(self.cache['pilots'].items())[-8:]);self._save()
        return {'key':key,'state':state,'observations':observations,'filesRead':read,'bytesRead':used,'limited':limited or len(files)==MAX_FILES}
    def schedule(self,queue,tracker,directory,cmdr,fid=None):
        cmdr=name(cmdr)
        if not directory or not cmdr or not isinstance(fid,str) or not fid:return False
        with queue.journal.lock:
            if not active(queue):return False
            owner=queue.journal.owner_digest
        context=digest([str(directory),cmdr,fid,owner])
        with self.lock:
            if context in self.started or context in self.pending or self.retry_after.get(context,0)>time.monotonic():return False
            self.pending.add(context)
        def recover():
            accepted=False
            try:
                with queue.journal.lock:
                    if not active(queue) or owner!=queue.journal.owner_digest:return
                result=self.scan(directory,cmdr,fid)
                with queue.journal.lock,tracker.lock:
                    if not active(queue) or owner!=queue.journal.owner_digest or tracker.cmdr!=cmdr:return
                    stats=next((v for v in result['observations'] if v['event']['kind']=='stats'),None)
                    if stats and tracker.own and tracker.own!=stats['carrierId'] and tracker.own_at>=stats['event']['at']:
                        result['observations']=[]
                    sent=result['state'].setdefault('sent',{}).setdefault(owner,[])
                    for item in result['observations']:
                        if item['event']['kind']=='stats' and item['event']['at']>tracker.own_at:
                            tracker.own=item['carrierId'];tracker.own_at=item['event']['at'];tracker.own_call=item['event']['data']['callsign']
                        event_id=digest(item)
                        if event_id not in sent and queue.journal.enqueue(item):sent.append(event_id)
                    result['state']['sent']={k:v[-16:] for k,v in list(result['state']['sent'].items())[-8:]};self._save();accepted=all(digest(item) in sent for item in result['observations'])
            finally:
                with self.lock:
                    self.pending.discard(context)
                    if accepted:self.started.add(context);self.retry_after.pop(context,None)
                    else:self.retry_after[context]=time.monotonic()+30
        if queue.submit(recover):return True
        with self.lock:self.pending.discard(context)
        return False
