"""Local great-circle guidance. No dependency on PowerPlay, Tk or network clients."""
import hashlib
import json
import math
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path

FIX_SECONDS = 5  # Freshness policy only, never an arrival threshold.


def valid(value, low, high):
    return type(value) in (float, int) and low <= value <= high and math.isfinite(value)


def coordinates(lat, lon):
    return valid(lat, -90, 90) and valid(lon, -180, 180)


def signed(angle):
    return (angle + 180) % 360 - 180


def solve(lat, lon, target_lat, target_lon, heading=None, radius=None):
    """Degrees clockwise from north, metres along the sphere, positive turn to the right."""
    if not coordinates(lat, lon) or not coordinates(target_lat, target_lon):
        raise ValueError("Invalid coordinates")
    delta = signed(target_lon - lon)
    a, b, d = map(math.radians, (lat, target_lat, delta))
    east = math.cos(b) * math.sin(d)
    north = math.cos(a)*math.sin(b) - math.sin(a)*math.cos(b)*math.cos(d)
    dot = math.sin(a)*math.sin(b) + math.cos(a)*math.cos(b)*math.cos(d)
    angle = math.atan2(math.hypot(north, east), dot)
    bearing = reason = None
    if lat == target_lat and (delta == 0 or abs(lat) == 90):
        angle, reason = 0, "Координаты совпадают"
    elif lat == -target_lat and (abs(delta) == 180 or abs(lat) == 90):
        angle, reason = math.pi, "Антипод · курс неоднозначен"
    elif abs(lat) == 90:
        reason = "На полюсе азимут не определён"
    elif abs(target_lat) == 90:
        bearing = 0 if target_lat > 0 else 180
    else:
        bearing = math.degrees(math.atan2(east, north)) % 360
    course = heading % 360 if valid(heading, 0, 360) else None
    turn = signed(bearing - course) if bearing is not None and course is not None else None
    metres = angle * radius if valid(radius, 0, 1e308) and radius > 0 else None
    return dict(bearing=bearing, heading=course, turn=turn, metres=metres, reason=reason)


def distance_label(metres):
    if metres is None or not math.isfinite(metres):
        return "—"
    if 0 < metres < 1:
        return "< 1 м"
    if metres < 1000:
        return f"{metres:.0f} м"
    return f"{metres/1000:.2f} км".replace(".", ",")


def direction(solution):
    if solution.get("reason"):
        return solution["reason"]
    turn = solution["turn"]
    if turn is None:
        return f'Азимут {round(solution["bearing"])%360:03d}° · курс неизвестен'
    if abs(turn) == 180:
        return "Разворот 180°"
    if not round(turn):
        return "Прямо"
    return ("Вправо" if turn > 0 else "Влево") + f" {abs(turn):.0f}°"


def identity(address, body):
    address = str(address)
    if (address.isascii() and address.isdecimal() and len(address) <= 20 and not address.startswith("0")
            and int(address) < 2**64 and type(body) is int and 0 <= body < 2**32):
        return address, body
    raise ValueError("SystemAddress / BodyID")


def target(address, body, lat, lon, name, source="manual"):
    key, body = identity(address, body)
    if (not coordinates(lat, lon) or not isinstance(name, str) or not name.strip()
            or len(name) > 96 or not name.isprintable() or not isinstance(source, str) or not source):
        raise ValueError("Target")
    return dict(systemAddress=key, bodyId=body, latitude=lat, longitude=lon, name=name.strip(), source=source)


def decode(raw):
    return target(*(raw[k] for k in ("systemAddress","bodyId","latitude","longitude","name","source")))


def timestamp(value):
    if isinstance(value, str) and value.endswith("Z"):
        try:
            return datetime.fromisoformat(value[:-1]+"+00:00").timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


class Navigator:
    """Owned by the EDMC UI thread. Only the target and operation cursor survive restart."""
    def __init__(self, folder, clock=time.time):
        self.folder, self.clock = Path(folder), clock
        self.owner = self.cmdr = self.goal = self.cursor = self.remote = None
        self.error = ""
        self.reset()

    def reset(self):
        self.context = self.fix = self.rhino_id = None
        self.rhino = False
        self.since = self.clock()
        self.last_status = None
        self.issue = "Нет данных о положении"

    def bind(self, cmdr, token):
        owner = hashlib.sha256(json.dumps([cmdr,token]).encode()).hexdigest() if cmdr else None
        if owner == self.owner:
            return
        self.reset()
        self.owner, self.cmdr = owner, cmdr
        self.goal = self.cursor = self.remote = None
        self.error = ""
        if owner:
            self.path = self.folder / ("planet-"+owner+".json")
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self.goal = decode(raw["target"]) if raw["target"] else None
                revision = raw["cursor"]
                if revision is not None and (type(revision) is not int or revision<0):
                    raise ValueError("Invalid cursor")
                self.cursor = revision
            except FileNotFoundError:
                pass
            except (OSError, KeyError, TypeError, ValueError):
                self.goal = None
                self.error = "Не удалось прочитать локальную цель"

    def select(self, goal, cursor=None):
        if not self.owner:
            raise ValueError("Нет активного пилота")
        item = decode(goal) if goal is not None else None
        revision = self.cursor if cursor is None else cursor
        temp = None
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=self.folder, delete=False, encoding="utf-8") as f:
                temp = f.name
                json.dump(dict(target=item,cursor=revision), f, allow_nan=False)
            os.replace(temp, self.path)
        except OSError:
            self.error = "Не удалось сохранить цель"
            if temp:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
            raise
        self.goal, self.cursor, self.error = item, revision, ""

    def operation(self, packet):
        """Consume the existing active-operation response. Missing extensions are not a cancellation."""
        if not self.owner or not isinstance(packet,dict) or "navigationTarget" not in packet:
            return
        revision = packet.get("revision")
        if type(revision) is not int or revision < 0 or (self.cursor is not None and revision < self.cursor):
            return
        try:
            raw = packet["navigationTarget"]
            self.remote = decode(raw) if raw is not None else None
            if revision == self.cursor:
                # The selected operation is unchanged, but supporting observations can
                # be superseded or disputed. Never reactivate a cancelled local goal.
                if (self.goal and self.goal["source"]=="settlement" and self.goal!=self.remote
                        and (self.remote is None or self.remote["source"]=="settlement")):
                    self.select(self.remote, revision)
                return
            # A local override stays in control until explicitly switched.
            if self.goal and self.goal["source"] == "manual":
                self.select(self.goal, revision)
            else:
                self.select(self.remote, revision)
        except (ValueError, KeyError, TypeError, OSError):
            self.remote = None

    def journal(self, entry, system=None, state=None):
        kind = entry.get("event")
        if kind in ("Fileheader","Commander","LoadGame","StartJump","FSDJump","CarrierJump","LeaveBody",
                    "Shutdown","ShutDown","Died","JoinACrew","Location","StartUp","ApproachBody"):
            self.reset()
        if kind in ("Location","StartUp","ApproachBody","SupercruiseExit","Touchdown","Liftoff","Embark","Disembark"):
            state = state if isinstance(state,dict) else {}
            name = entry.get("BodyName") or entry.get("Body")
            address = entry.get("SystemAddress",state.get("SystemAddress"))
            body = entry.get("BodyID",entry.get("BodyId"))
            if self.context and address is not None and str(address)!=self.context[0]:
                self.reset()
            if name and body is None and name==state.get("Body") and str(address)==str(state.get("SystemAddress")):
                body = state.get("BodyID")
            if self.context and name==self.context[2]:
                if address is None:
                    address=self.context[0]
                if body is None:
                    body=self.context[1]
            if entry.get("BodyType") in ("Station","Star","StellarRing","PlanetaryRing","AsteroidCluster"):
                self.reset()
                return
            if name or "BodyID" in entry or "BodyId" in entry:
                try:
                    ids = identity(address,body)
                    if not isinstance(name,str) or not name:
                        raise ValueError
                except ValueError:
                    self.reset()
                    return
                if not self.context or self.context[:3] != (*ids,name):
                    self.reset()
                self.context = (*ids,name,entry.get("StarSystem") or system or ids[0])
        if kind in ("LaunchSRV","DockSRV","SRVDestroyed","Embark","Disembark","VehicleSwitch"):
            if kind=="LaunchSRV" and entry.get("PlayerControlled") is False:
                return
            self.fix = None
            self.since = self.clock()
            self.issue = "Смена транспорта · ждём позицию"
            self.rhino = False
            vehicle = entry.get("ID",entry.get("SRVID"))
            if kind=="LaunchSRV":
                self.rhino = (entry.get("PlayerControlled") is True and entry.get("SRVType")=="mev_rhino"
                              and type(vehicle) is int and vehicle>=0)
                self.rhino_id = vehicle if self.rhino else None
            elif kind=="Embark":
                self.rhino = entry.get("SRV") is True and vehicle is not None and vehicle==self.rhino_id
            elif kind!="Disembark":
                self.rhino_id = None

    def status(self, entry):
        self.fix = None
        if not self.context:
            return
        at = timestamp(entry.get("timestamp"))
        now = self.clock()
        if at is None or at<self.since or not 0<=now-at<=FIX_SECONDS:
            self.issue = "Нет свежей позиции"
            return
        if self.last_status is not None and at < self.last_status:
            self.issue = "Запоздалый снимок позиции"
            return
        self.last_status = at
        if entry.get("BodyName") != self.context[2]:
            self.issue = "Тело не подтверждено"
            return
        flags, extra = entry.get("Flags"), entry.get("Flags2",0)
        if (type(flags) is not int or type(extra) is not int or flags<0 or extra<0 or extra&7
                or flags&(1<<25) or bool(flags&(1<<24))==bool(flags&(1<<26))):
            self.issue = "Транспорт не подтверждён"
            return
        lat,lon = entry.get("Latitude"),entry.get("Longitude")
        if not flags&(1<<21) or not coordinates(lat,lon):
            self.issue = "Координаты недоступны"
            return
        vehicle = ("Rhino" if self.rhino else "SRV") if flags&(1<<26) else "Корабль"
        self.fix = (at,lat,lon,entry.get("Heading"),entry.get("PlanetRadius"),vehicle)

    def view(self):
        if not self.goal:
            return None
        goal = self.goal
        result = dict(goal=goal, reason="Нет привязки к телу", location=f'{goal["systemAddress"]} · ID {goal["bodyId"]}')
        if not self.context:
            return result
        key,body,name,system = self.context
        if key!=goal["systemAddress"] or body!=goal["bodyId"]:
            result["reason"] = "Другая система" if key!=goal["systemAddress"] else "Другое тело"
            return result
        result.update(location=f"{system} · {name}",reason=self.issue)
        if not self.fix:
            return result
        at,lat,lon,heading,radius,vehicle = self.fix
        if not 0<=self.clock()-at<=FIX_SECONDS:
            result["reason"]="Позиция устарела"
            return result
        result.update(solve(lat,lon,goal["latitude"],goal["longitude"],heading,radius))
        result.update(latitude=lat,longitude=lon,vehicle=vehicle)
        return result
