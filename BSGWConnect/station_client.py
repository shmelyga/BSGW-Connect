"""Live-only EDMC docking and commodity adapters; separate consent and spool."""
from __future__ import annotations

import hashlib
import json
import math
import queue
import re
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

from .client import JournalQueue, _default_send

ENDPOINT = "https://bsgw-75.ru/api/v1/stations/journal"
EVENTS = {"StationVisit", "StationMarket"}
MAX_ROWS = 400


def stamp(value):
    try:
        if not isinstance(value, str) or not value.endswith("Z"):
            return 0
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0


def fresh(value, days=7):
    when = stamp(value)
    return bool(when and -300 <= datetime.now(timezone.utc).timestamp()-when <= days*86400)


def name(value, length):
    return value.strip() if isinstance(value, str) and 1 <= len(value.strip()) <= length and value.isprintable() else None


def number(value, lower, upper):
    return value if type(value) in (int,float) and math.isfinite(value) and lower <= value <= upper else None


def integer(value, upper=1_000_000_000):
    if isinstance(value,str) and value.isascii() and value.isdecimal() and len(value)<=16:
        value=int(value)
    return value if type(value) is int and 0<=value<=upper else None


def market_id(value):
    return integer(value,2**53-1) or None


def same(a,b):
    return isinstance(a,str) and isinstance(b,str) and a.strip().casefold()==b.strip().casefold()


def rows(raw, journal=False):
    if not isinstance(raw,list) or not 1<=len(raw)<=MAX_ROWS:
        return None
    result,seen=[],set()
    for entry in raw:
        if not isinstance(entry,Mapping):
            return None
        if not journal and (entry.get("categoryname")=="NonMarketable" or entry.get("legality")):
            continue
        key=entry.get("Name" if journal else "name")
        if not isinstance(key,str):
            return None
        match=re.fullmatch(r"\$([a-z0-9_]+)_name;?",key,re.I)
        key=(match[1] if match else key).lower()
        if not re.fullmatch(r"[a-z0-9_]{2,80}",key):
            return None
        key=key.replace("_","")
        if len(key)<2 or key in seen:
            return None
        seen.add(key)
        item={"name":key}
        for field in ("buyPrice","sellPrice","stock","demand","stockBracket","demandBracket"):
            source=field[0].upper()+field[1:] if journal else field
            value=integer(entry.get(source),3 if field.endswith("Bracket") else 1_000_000_000)
            if value is None:
                return None
            item[field]=value
        result.append(item)
    return result or None


def dock_context(cmdr,system,station,entry,state):
    if not isinstance(entry,Mapping) or not isinstance(state,Mapping):
        return None
    who=name(cmdr,64)
    sys=name(entry.get("StarSystem") or system,90)
    port=name(entry.get("StationName") or station,120)
    kind=name(entry.get("StationType") or state.get("StationType"),70)
    mid=market_id(entry.get("MarketID"))
    at=entry.get("timestamp")
    if not all((who,sys,port,kind,mid)) or not fresh(at):
        return None
    if state.get("IsDocked") is False:
        return None
    if state.get("MarketID") is not None and market_id(state["MarketID"])!=mid:
        return None
    for supplied,expected in ((system,sys),(station,port),(state.get("SystemName"),sys),
                              (state.get("StationName"),port)):
        if supplied and not same(supplied,expected):
            return None
    xyz=entry.get("StarPos") or state.get("StarPos")
    if not isinstance(xyz,(list,tuple)) or len(xyz)!=3 or any(number(v,-100000,100000) is None for v in xyz):
        xyz=None
    else:
        xyz=list(xyz)
    pads=entry.get("LandingPads")
    pad=None
    if isinstance(pads,Mapping):
        for size,label in ((3,"Large"),(2,"Medium"),(1,"Small")):
            if type(pads.get(label)) is int and pads[label]>0:
                pad=size
                break
    return {"version":1,"cmdr":who,"isBeta":False,"system":sys,"station":port,
        "event":{"event":"StationVisit","timestamp":at,"MarketID":mid,
                 "stationType":kind,"xyz":xyz,"pad":pad,
                 "arrivalLs":number(entry.get("DistFromStarLS"),0,10_000_000_000)}}


def market_payload(context, at, source, commodities):
    if not context or not commodities or not fresh(at) or stamp(at)<stamp(context["event"]["timestamp"]):
        return None
    return {**context,"event":{**context["event"],"event":"StationMarket",
                                "timestamp":at,"source":source,"commodities":commodities}}


def from_capi(context,data,live_host,is_beta=False):
    if (not context or is_beta or not isinstance(data,Mapping)
            or getattr(data,"source_host",None)!=live_host
            or not same(getattr(data,"request_cmdr",None),context["cmdr"])):
        return None
    cmdr=data.get("commander")
    port=data.get("lastStarport")
    system=data.get("lastSystem")
    if not all(isinstance(v,Mapping) for v in (cmdr,port,system)):
        return None
    if (cmdr.get("docked") is not True or not same(cmdr.get("name"),context["cmdr"])
            or not same(system.get("name"),context["system"])
            or not same(port.get("name"),context["station"])
            or market_id(port.get("id"))!=context["event"]["MarketID"]):
        return None
    # The CAPI timestamp is the observation timestamp, not the callback time.
    at=data.get("timestamp")
    if not fresh(at,days=1/24/6):
        return None
    return market_payload(context,at,"CAPI",rows(port.get("commodities")))


def from_market_file(context, entry, path):
    if not context or not isinstance(entry,Mapping) or entry.get("event")!="Market":
        return None
    at=entry.get("timestamp")
    if (market_id(entry.get("MarketID"))!=context["event"]["MarketID"]
            or not same(entry.get("StarSystem"),context["system"])
            or not same(entry.get("StationName"),context["station"]) or not fresh(at)):
        return None
    data=entry
    if not isinstance(data.get("Items"),list):
        try:
            path=Path(path)
            if path.name.casefold()!="market.json" or not path.is_file() or path.stat().st_size>1024*1024:
                return None
            with path.open("rb") as stream:
                raw=stream.read(1024*1024+1)
            if len(raw)>1024*1024:
                return None
            data=json.loads(raw)
        except (OSError,ValueError,TypeError):
            return None
    if (not isinstance(data,Mapping) or data.get("event")!="Market"
            or data.get("timestamp")!=at
            or market_id(data.get("MarketID"))!=context["event"]["MarketID"]
            or not same(data.get("StarSystem"),context["system"])
            or not same(data.get("StationName"),context["station"])):
        return None
    return market_payload(context,at,"Market.json",rows(data.get("Items"),journal=True))


class StationTracker:
    def __init__(self):
        self.context=None

    def journal(self,cmdr,live,is_beta,system,station,entry,state):
        if not live or is_beta or not isinstance(entry,Mapping):
            self.context=None
            return None
        event=entry.get("event")
        if self.context and (not same(cmdr,self.context["cmdr"]) or event in
                ("Undocked","FSDJump","CarrierJump","SupercruiseEntry","LoadGame","Shutdown","ShutDown","Died")
                or (system and not same(system,self.context["system"]))):
            self.context=None
        if event=="Docked" or (event=="Location" and entry.get("Docked") is True):
            self.context=dock_context(cmdr,system,station,entry,state)
            return self.context if event=="Docked" else None
        return None


class LocalMarket:
    """One local HUD observation. Reading the file is deferred to the HUD worker."""
    def __init__(self):
        self.lock=threading.Lock()
        self.revision=0
        self.clear()

    def clear(self):
        with self.lock:
            self.tracker=StationTracker()
            self.traded=set()
            self.pending=self.value=None
            self.revision+=1

    def observe(self,cmdr,live,beta,system,station,entry,state,path):
        with self.lock:
            previous=self.tracker.context
            self.tracker.journal(cmdr,live,beta,system,station,entry,state)
            context=self.tracker.context
            event=entry.get('event') if isinstance(entry,Mapping) else None
            if context and event in ('MarketBuy','MarketSell') and market_id(entry.get('MarketID'))==context['event']['MarketID']:
                raw=entry.get('Type')
                if isinstance(raw,str) and re.fullmatch(r'[a-zA-Z0-9_]{2,80}',raw):
                    self.traded.add(raw.lower().replace('_',''))
                    self.revision+=1
                    return
            if previous is not context or event in ('Market','MarketBuy','MarketSell','JoinACrew','Fileheader','Location'):
                self.traded.clear()
                self.pending=self.value=None
                self.revision+=1
                if event in ('JoinACrew','Fileheader') or event=='Location' and entry.get('Docked') is not True:
                    self.tracker.context=None
                if context and event=='Market':
                    self.pending=context,dict(entry),path

    def snapshot(self,dock):
        with self.lock:
            pending=self.pending
            revision=self.revision
        if pending:
            value=from_market_file(*pending)
            with self.lock:
                if revision!=self.revision:return None
                self.pending=None
                self.value=value
        with self.lock:
            value=self.value
            if not value or not dock:return None
            event=value['event']
            if (str(event['MarketID'])!=str(dock.get('marketId')) or not same(value['system'],dock.get('system'))
                    or not same(value['station'],dock.get('station')) or not fresh(event['timestamp'])):return None
            return {'system':value['system'],'station':value['station'],'marketId':str(event['MarketID']),
                    'kind':event['stationType'],'pad':event['pad'],'arrival_ls':event['arrivalLs'],
                    'observed':event['timestamp'],'revision':self.revision,
                    'traded':tuple(self.traded),
                    'quotes':{g['name']:(g['stock'],g['buyPrice']) for g in event['commodities'] if g['name'] not in self.traded}}


class StationQueue:
    """Disk writes and network on workers, separate token-bound station queue."""
    def __init__(self,path,send=None,events=EVENTS,snapshots=("StationMarket",)):
        self.journal=JournalQueue(path,send=send or (lambda p,t:_default_send(p,t,endpoint=ENDPOINT)),
                                  events=events,snapshots=snapshots,bind_token=True)
        self.incoming=queue.Queue(maxsize=64)
        self.stopping=threading.Event()
        self.thread=threading.Thread(target=self._stage,name="BSGW station staging",daemon=True)
        self.thread.start()

    @property
    def enabled(self):
        return self.journal.enabled and not self.journal.paused

    def configure(self,enabled,token,paused=False):
        self.journal.configure(enabled=enabled,token=token,paused=paused)

    def snapshot(self):
        result=self.journal.snapshot()
        result["queued"]+=self.incoming.qsize()
        return result

    def submit(self,job):
        with self.journal.lock:
            if not self.journal.enabled or self.journal.paused:
                return False
            owner=self.journal.owner_digest
        try:
            self.incoming.put_nowait((owner,job))
            return True
        except queue.Full:
            return False

    def _stage(self):
        while not self.stopping.is_set() or not self.incoming.empty():
            try:
                owner,job=self.incoming.get(timeout=.1)
            except queue.Empty:
                continue
            try:
                with self.journal.lock:
                    valid=self.journal.enabled and owner==self.journal.owner_digest
                if not valid:
                    continue
                payload=job() if callable(job) else job
                if payload is not None:
                    with self.journal.lock:
                        if self.journal.enabled and owner==self.journal.owner_digest:
                            self.journal.enqueue(payload, allow_paused=True)
            except Exception:
                # A malformed local file cannot crash the EDMC event callback.
                with self.journal.lock:
                    self.journal.status="skipped_context"
            finally:
                self.incoming.task_done()

    def stop(self):
        self.stopping.set()
        self.thread.join(timeout=2)
        self.journal.stop()
