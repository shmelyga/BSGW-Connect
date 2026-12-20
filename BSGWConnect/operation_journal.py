"""Small private projections. Neither pilot names nor ship positions go on the wire."""
import re
from math import isfinite

DOCK = {"ApproachSettlement", "DockingRequested", "DockingGranted", "Docked"}
FSS = "FSSSignalDiscovered"
# Only these two names are also accepted without a final semicolon by CIC.
COMBAT_NAMES = ("$Warzone_Powerplay_Med", "$ShipName_StrongholdCarrier")
COMBAT_SIGNALS = COMBAT_NAMES + tuple(name+";" for name in COMBAT_NAMES)
COMBAT = {"Bounty", "FactionKillBond", "PVPKill", "RedeemVoucher", "ShipTargeted"}
KINDS = DOCK | COMBAT | {FSS, "CollectItems"}


def text(v):
    return isinstance(v, str) and 0 < len(v) <= 120 and v.isprintable() and v.strip()


def natural(v):
    return type(v) is int and 0 <= v < 2**53


def project(kind, entry, wing):
    if kind == FSS:
        if entry.get("USSType") == "$USS_Type_MissionTarget;":
            return
        name = entry.get("SignalName")
        # Never pass free-form carrier names or callsigns.
        known={"nav beacon","compromised nav beacon","resource extraction site",
               "powerplay conflict zone","powerplay patrol","stronghold carrier"}
        if not text(name) or (not re.fullmatch(r"\$[a-zA-Z0-9_]+;", name) and name.casefold() not in known
                              and name not in COMBAT_NAMES):
            return
        result = {k: entry[k] for k in ("SignalName","SignalType","SpawningPower","OpposingPower",
                  "SpawningFaction","USSType") if text(entry.get(k))}
        if natural(entry.get("ThreatLevel")):
            result["ThreatLevel"] = entry["ThreatLevel"]
        if type(entry.get("IsStation")) is bool:
            result["IsStation"] = entry["IsStation"]
        return result
    if kind in DOCK:
        if kind != "ApproachSettlement" and entry.get("StationType") != "OdysseySettlement":
            return
        result = {}
        if natural(entry.get("BodyID")):
            result["BodyID"] = entry["BodyID"]
        if kind == "ApproachSettlement":
            # Journal coordinates of the settlement, not a Status fix at the ship.
            lat, lon = entry.get("Latitude"), entry.get("Longitude")
            if all(type(v) in (float,int) and -m<=v<=m and isfinite(v) for v,m in ((lat,90),(lon,180))):
                result.update(Latitude=lat,Longitude=lon)
        pads = entry.get("LandingPads")
        if kind in ("DockingRequested","Docked") and isinstance(pads, dict):
            for size in ("Small","Medium","Large"):
                if natural(pads.get(size)):
                    result[size] = pads[size]
        if kind == "DockingGranted" and natural(entry.get("LandingPad")):
            result["LandingPad"] = entry["LandingPad"]
        if kind=="Docked" and text(entry.get("StationEconomy")):
            result["StationEconomy"] = entry["StationEconomy"]
        return result
    if kind == "CollectItems":
        name = entry.get("Name")
        if text(name) and name.lstrip("$").casefold().startswith("power") and natural(entry.get("Count")):
            return dict(Name=name,Count=entry["Count"])
        return
    if kind == "RedeemVoucher":
        if str(entry.get("Type")).lower() in ("bounty","combatbond") and natural(entry.get("Amount")):
            return dict(Type=entry["Type"],Amount=entry["Amount"])
        return
    result = {"InWing": wing} if wing is not None else {}
    if kind == "ShipTargeted":
        if entry.get("TargetLocked") is not True or not text(entry.get("Ship")):
            return
        # A scan is never proof of a kill. Do not retain free-form pilot names.
        if not str(entry.get("PilotName","")).casefold().startswith("$npc_name"):
            return
        return dict(result,Ship=entry["Ship"],TargetClass="npc")
    if kind == "PVPKill":
        return dict(result,TargetClass="player")
    if kind == "Bounty" and text(entry.get("Target")):
        result["Target"] = entry["Target"]
    for field in (("TotalReward","SharedWithOthers") if kind=="Bounty" else ("Reward",)):
        if natural(entry.get(field)):
            result[field] = entry[field]
    return result if "Reward" in result or "TotalReward" in result else None


class Landing:
    """Volatile settlement docking chain, cleared on every source/consent transition."""
    def __init__(self):
        self.site = self.request = self.grant = self.fix = None

    def status(self, s):
        from .planetary import coordinates, timestamp, valid
        from time import time
        self.fix = None
        flags,extra=s.get("Flags"),s.get("Flags2",0)
        at=timestamp(s.get("timestamp"))
        required=1 | (1<<21) | (1<<24)
        if (at is None or not 0<=time()-at<=5 or type(flags) is not int or flags<0
                or flags & required != required or flags & (3<<25)
                or type(extra) is not int or extra&7 or not text(s.get("BodyName"))
                or not coordinates(s.get("Latitude"),s.get("Longitude")) or not valid(s.get("Heading"),0,360)):
            return
        self.fix=(at,s["BodyName"],s["Latitude"],s["Longitude"],s["Heading"])

    def observe(self,entry,record):
        from .planetary import timestamp
        kind=entry.get("event")
        if kind in ("FSDJump","CarrierJump","Location","StartJump","Undocked","SupercruiseEntry",
                    "LeaveBody","Died","Shutdown","DockingDenied","DockingCancelled","DockingTimeout"):
            self.__init__()
        if kind not in DOCK:
            return
        if not record:
            self.__init__()
            return
        p=record["payload"]
        key=record["context"]
        if kind=="ApproachSettlement":
            self.__init__()
            if "BodyID" in p and "Latitude" in p:
                self.site=(key,p,entry.get("BodyName") or entry.get("Body"))
        elif not self.site or self.site[0]!=key:
            self.__init__()
        elif kind=="DockingRequested":
            self.request=p if all(k in p for k in ("Small","Medium","Large")) else None
            self.grant=None
        elif kind=="DockingGranted":
            self.grant=p.get("LandingPad")
        elif kind=="Docked":
            # Never transmit the ship fix. A complete chain only establishes
            # availability of landing geometry, not the layout of the site.
            site=self.site[1]
            at=timestamp(record["observedAt"])
            if (self.request and self.grant and self.fix and at and abs(at-self.fix[0])<=5
                    and self.fix[1]==(entry.get("Body") or self.site[2])
                    and entry.get("BodyID",site["BodyID"])==site["BodyID"]):
                p.update(BodyID=site["BodyID"],LandingPad=self.grant,GeometryAvailable=True)
            self.__init__()
