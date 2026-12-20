"""Bounded local Journal tailing with stable file/byte identities and durable checkpoints."""
from copy import copy
import hashlib
import json
from collections import deque
from datetime import datetime
from pathlib import Path
from time import monotonic, time
from .operation_journal import COMBAT_SIGNALS, FSS, Landing, text


def _following_arrival(file):
    """Peek through one FSS burst without advancing Journal or saving raw entries."""
    mark = file.tell()
    end = mark + 131072
    try:
        for _ in range(256):
            left = end - file.tell()
            if left <= 0:
                break
            line = file.readline(left)
            if not line.endswith(b'\n'):
                # Incomplete final line and no trailing data. A bounded retry is safe.
                return file.tell(), None if len(line) < left else {}
            row = json.loads(line.decode('utf-8-sig'))
            if not isinstance(row, dict):
                break
            if row.get('event') == FSS:
                continue
            if row.get('event') in ('Location','FSDJump','CarrierJump') and text(row.get('StarSystem')):
                return file.tell(), row
            break
    except (ValueError, RecursionError):
        pass
    finally:
        pos = file.tell()
        file.seek(mark)
    return pos, {}


class JournalTail:
    def __init__(self, installation, checkpoints):
        self.installation=installation
        self.checkpoints=checkpoints
        self.surface=Surface()
        self.landing=Landing()
        self.waiting_arrival=None
        self.path=None
        self.live=False
        self.version=self.build=None
        self.skip_existing=False
        self.system=self.market=None

    def hint(self, path, live, version, build, system=None, market=None):
        next_path=Path(path) if path else None
        same=next_path==self.path and version==self.version and build==self.build
        self.live=(self.live or bool(live)) if same else bool(live)
        self.path=next_path
        self.version,self.build=version,build
        self.system,self.market=system,market

    def pump(self, capture, cutoff, enqueue, save):
        if self.path is None or not self.live:return
        with self.path.open('rb') as file:
            first=file.readline(16384)
            if not first.endswith(b'\n'):raise ValueError('Journal header incomplete')
            header=json.loads(first.decode('utf-8-sig'))
            if not isinstance(header,dict):raise ValueError('Invalid Journal header')
            if (header.get('event')!='Fileheader' or header.get('gameversion')!=self.version
                    or header.get('build')!=self.build):raise ValueError('Journal version context mismatch')
            identity=json.dumps([self.installation,self.path.name,header],sort_keys=True,separators=(',',':'))
            source=hashlib.sha256(identity.encode()).hexdigest()[:32]
            if self.surface.source!=source or self.skip_existing:
                ready=self.surface.ready
                self.surface=Surface()
                self.surface.ready=ready
                self.surface.source=source
                self.landing=Landing()
            checkpoint=self.checkpoints.get(source)
            capture.observe(header,True,False,cutoff)
            if checkpoint:
                capture.system=checkpoint.get('system')
                capture.market=checkpoint.get('market')
                capture.wing=checkpoint.get('wing')
                offset=checkpoint['offset']
            else:
                offset=len(first)
            if self.skip_existing:
                file.seek(0,2);offset=file.tell()
                capture.system,capture.market=self.system,self.market
                self.checkpoints[source]={'offset':offset,'system':capture.system,'market':capture.market}
                save()
                self.skip_existing=False
            file.seek(0,2)
            if file.tell()<offset:
                self.surface=Surface()
                raise ValueError('Journal truncated')
            file.seek(offset)
            read=0
            signals=[]
            scanned_to, arrival = 0, {}
            def flush():
                if signals:
                    first,*rest=signals
                    if not enqueue(dict(first,_signals=rest)):
                        return False
                    signals.clear()
                return True
            def checkpoint_at(offset):
                self.checkpoints[source]={'offset':offset,'system':capture.system,'market':capture.market,'wing':capture.wing}
                while len(self.checkpoints)>8:self.checkpoints.pop(next(iter(self.checkpoints)))
                save()
            for _ in range(256):
                start=file.tell();line=file.readline(131072)
                if not line:break
                if not line.endswith(b'\n'):
                    if len(line)>=131072:raise ValueError('Journal line exceeds limit')
                    break
                read+=len(line)
                try:
                    entry=json.loads(line.decode('utf-8-sig'))
                    if not isinstance(entry,dict):
                        raise ValueError('Invalid Journal entry')
                    if signals and entry.get("event")!=FSS:
                        if not flush():return
                        checkpoint_at(start)
                    record=capture.observe(entry,True,False,cutoff)
                    # Some Live Journal bursts precede FSDJump/Location. Use only a
                    # confirmed destination in this burst, never the jump target alone.
                    if (record is None and capture.system is None and entry.get('event') == FSS
                            and entry.get('SignalName') in COMBAT_SIGNALS
                            and entry.get('USSType') != '$USS_Type_MissionTarget;'
                            and seconds(entry.get('timestamp')) >= cutoff):
                        if start >= scanned_to:
                            scanned_to, arrival = _following_arrival(file)
                        if arrival is None:
                            tag = (source, start)
                            if not self.waiting_arrival or self.waiting_arrival[0] != tag:
                                self.waiting_arrival = (tag, monotonic())
                            if monotonic() - self.waiting_arrival[1] < 5:
                                return False
                            arrival = {}
                        self.waiting_arrival = None
                        if (arrival and arrival.get('timestamp') == entry.get('timestamp')
                                and arrival.get('SystemAddress') == entry.get('SystemAddress')):
                            # Capture checks Live, cutoff, address and projection again.
                            # Only this FSS record sees the future location.
                            preview = copy(capture)
                            if preview.observe(arrival,True,False,cutoff):
                                record = preview.observe(entry,True,False,cutoff)
                    self.landing.observe(entry,record)
                except (ValueError,TypeError):
                    self.surface=Surface()
                    record=None
                else:
                    uid=hashlib.sha256(f'{source}:{start}'.encode()).hexdigest()[:32]
                    if self.surface.ready:
                        evidence=self.surface.observe(entry,capture,cutoff,uid)
                        if evidence and (record or evidence['kind']!='refined'):
                            evidence.update(id=uid,installationId=self.installation,gameVersion=capture.version)
                            if capture.build:evidence.update(gameBuild=capture.build)
                            if not record:record=dict(kind="SurfaceEvidence", observedAt=evidence["observedAt"])
                            record["_surface"]=evidence
                if record:
                    record.update(sessionId=source,seq=start,
                                  id=uid)
                    if record["kind"]==FSS:
                        if not any((r["observedAt"],r["payload"])==(record["observedAt"],record["payload"]) for r in signals):
                            signals.append(record)
                        if len(signals)>=4 and not flush():return
                    elif not enqueue(record):return
                offset=file.tell()
                if not signals:checkpoint_at(offset)
                if read>=131072:break
            if signals:
                if not flush():return
                checkpoint_at(offset)
            return offset>=self.path.stat().st_size



def seconds(stamp):
    try:
        if isinstance(stamp,str) and stamp.endswith("Z"):
            return datetime.fromisoformat(stamp[:-1]+"+00:00").timestamp()
    except (ValueError, OverflowError):
        pass
    return -1


class Surface:
    """Only keep recent Status fixes in memory. Journal order defines the vehicle interval."""
    def __init__(self):
        self.source = self.body = self.vehicle = self.started = None
        self.fixes = deque(maxlen=32)
        self.ready = False
        self.since = time()

    def status(self, entry):
        at = seconds(entry.get("timestamp"))
        if at < max(self.since,time()-5) or at > time():
            self.fixes.clear()
            return
        flags, extra = entry.get("Flags"),entry.get("Flags2",0)
        lat,lon = entry.get("Latitude"),entry.get("Longitude")
        fix = None
        if (type(flags) is int and type(extra) is int and flags & (1<<26) and flags & (1<<21)
                and not flags & (3<<24) and not extra & 7 and entry.get("BodyName")
                and type(lat) in (float,int) and type(lon) in (float,int)
                and -90 <= lat <= 90 and -180 <= lon <= 180):
            fix = (entry["BodyName"],dict(latitude=lat,longitude=lon,statusAt=entry["timestamp"],vehicle="mev_rhino"))
        self.fixes.append((at,fix))

    def fix(self, stamp):
        at = seconds(stamp)
        if not self.body or self.started is None or not 0 <= time()-at <= 6:
            return
        last = max((t for t,_ in self.fixes if self.started <= t <= at),default=-1)
        matches = [f for t,f in self.fixes if t == last]
        if (at-last <= 5 and matches and matches[0] and all(x==matches[0] for x in matches)
                and matches[0][0]==self.body[2]):
            return dict(systemAddress=self.body[0],bodyId=self.body[1],observedAt=stamp,**matches[0][1])

    def observe(self, e, capture, cutoff, event_id):
        kind = e.get("event")
        stamp = e.get("timestamp")
        key = str(e.get("SystemAddress",""))
        body = e.get("BodyID",e.get("BodyId"))
        valid = len(key)<=20 and key.isascii() and key.isdecimal() and 0<int(key)<2**64 and type(body) is int and 0<=body<2**32
        if kind in ("FSSBodySignals","SAASignalsFound"):
            if not valid or not isinstance(e.get("Signals"),list):
                return
            counts = {s["Count"] for s in e["Signals"] if isinstance(s,dict)
                      and s.get("Type")=="$PlanetaryMiningLocation_Name;" and type(s.get("Count")) is int
                      and 0<=s["Count"]<=1000000}
            if len(counts)==1 and capture.version and seconds(stamp)>=cutoff:
                return dict(kind=kind,systemAddress=key,bodyId=body,pml=counts.pop(),observedAt=stamp)
            return
        if kind in ("LoadGame","Shutdown","ShutDown","Died","JoinACrew","StartJump","FSDJump","CarrierJump",
                    "SupercruiseEntry","LeaveBody","Docked","Liftoff","Location"):
            self.body=self.vehicle=self.started=None
            self.fixes.clear()
        if kind in ("ApproachBody","Location","Touchdown","SupercruiseExit","Embark","Disembark","LaunchSRV"):
            if kind=="LaunchSRV" and e.get("PlayerControlled") is False:
                return
            name=e.get("BodyName") or e.get("Body")
            if valid and isinstance(name,str) and name:
                match=(key,body,name)
                if self.body!=match:
                    if self.body:
                        self.fixes.clear()
                    self.vehicle=self.started=None
                    self.body=match
                capture.system=key
            elif self.body and (key and key!=self.body[0] or body is not None and body!=self.body[1] or name and name!=self.body[2]):
                self.body=self.vehicle=self.started=None
        vehicle=e.get("ID",e.get("SRVID"))
        if kind in ("DockSRV","SRVDestroyed","VehicleSwitch"):
            self.fixes.clear()
            self.vehicle=self.started=None
        elif kind=="Disembark":
            self.fixes.clear()
            self.started=None
        elif kind=="LaunchSRV":
            if self.vehicle is not None:
                self.fixes.clear()
            self.vehicle=self.started=None
            if (self.body and e.get("SRVType")=="mev_rhino" and e.get("PlayerControlled") is True
                    and type(vehicle) is int and vehicle>=0 and seconds(stamp)>=cutoff):
                self.vehicle=vehicle
                self.started=seconds(stamp)
        elif kind=="Embark":
            self.fixes.clear()
            self.started=(seconds(stamp) if e.get("SRV") is True and self.vehicle is not None
                          and self.vehicle==vehicle and seconds(stamp)>=cutoff else None)
        elif kind=="MiningRefined":
            point=self.fix(stamp)
            if point and capture.system==point["systemAddress"]:
                return dict(kind="refined",parentId=event_id,**point)
