"""Opt-in construction HUD for Windows/EDMC; no injection or game memory access."""
from __future__ import annotations

import json
import math
import os
import re
import threading
from collections.abc import Mapping
import time
from datetime import datetime
from pathlib import Path

NAMES = json.loads(Path(__file__).with_name("overlay_names.json").read_text(encoding="utf-8"))


def stamp(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.timestamp() if dt.tzinfo else 0
    except (AttributeError, ValueError, OverflowError, OSError):
        return 0


def commodity(raw):
    if not isinstance(raw, str):
        return ""
    match = re.fullmatch(r"\$([a-z0-9_]+)_name;?", raw, re.I)
    key = match[1] if match else raw
    return key.lower() if re.fullmatch(r"[a-z0-9_'-]{2,80}", key, re.I) else ""


def label(key, english=False):
    row = NAMES.get(re.sub(r"[^a-z0-9]", "", key.lower()), {})
    return row.get("en" if english else "ru") or row.get("en") or key


def target_key(system, market_id):
    if (not isinstance(system, str) or not 2 <= len(system.strip()) <= 90
            or not system.isprintable() or any(c in system for c in "/?#")):
        return None
    value = str(market_id)
    if not re.fullmatch(r"[1-9][0-9]{0,15}", value) or int(value) > 2**53 - 1:
        return None
    return system.strip(), value


def normalize_site(raw, target):
    if not target or not isinstance(raw, dict):
        return None
    key = target_key(raw.get("system"), raw.get("marketId"))
    if not key or key[0].casefold() != target[0].casefold() or key[1] != target[1]:
        return None
    name, observed, status = raw.get("name"), raw.get("requirementAt"), raw.get("status")
    if (not isinstance(name, str) or not 1 <= len(name) <= 120 or not name.isprintable()
            or not stamp(observed) or status not in ("active", "completed", "failed")):
        return None
    source_rows = raw.get("requirements")
    if not isinstance(source_rows, list) or not 1 <= len(source_rows) <= 100:
        return None
    rows = {}
    for item in source_rows:
        if not isinstance(item, dict):
            return None
        key = commodity(item.get("id"))
        required, provided = item.get("required"), item.get("provided")
        if (not key or key in rows or type(required) is not int or type(provided) is not int
                or not 0 <= provided <= required <= 1_000_000_000):
            return None
        rows[key] = (required, provided)
    return {"target": target, "name": name, "observed": observed,
            "status": status, "rows": rows}


def local_site(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("event"), dict):
        return None
    event = payload["event"]
    if event.get("event") != "ColonisationConstructionDepot":
        return None
    target = target_key(payload.get("system"), event.get("MarketID"))
    rows = event.get("ResourcesRequired")
    if not target or not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        return None
    status = ("failed" if event.get("ConstructionFailed") else
              "completed" if event.get("ConstructionComplete") else "active")
    return normalize_site({"system": target[0], "marketId": target[1],
        "name": payload.get("station"), "requirementAt": event.get("timestamp"),
        "status": status, "requirements": [
            {"id": row.get("Name"), "required": row.get("RequiredAmount"),
             "provided": row.get("ProvidedAmount")} for row in rows]}, target)


def shortages(site):
    if not site or site["status"] != "active":
        return []
    return sorted(((key, required - provided) for key, (required, provided)
                   in site["rows"].items() if required > provided),
                  key=lambda item: (-item[1], item[0]))


def select_offer(payload, target, pad="L", now=None, locked=None):
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return None
    now = time.time() if now is None else now
    candidates = []
    for row in payload["items"]:
        if not isinstance(row, dict):
            continue
        station, system = row.get("station"), row.get("system")
        volume, distance = row.get("volume"), row.get("distance_ly")
        observed = row.get("observed_at") or row.get("reported_at")
        when = stamp(observed)
        if (not all(isinstance(s, str) and 1 <= len(s) <= 120 and s.isprintable()
                    for s in (station, system))
                or type(volume) is not int or volume <= 0
                or type(distance) not in (int, float) or not math.isfinite(distance)
                or not 0 <= distance <= 150.2
                or not when or not -300 <= now - when <= 7 * 86400
                or str(row.get("market_id")) == target[1] or row.get("carrier") is True
                or (pad in ("M", "L") and
                    (type(row.get("pad")) is not int or row["pad"] < (3 if pad == "L" else 2)))):
            continue
        source = row.get("source") or payload.get("source") or ""
        source = source.lower() if isinstance(source, str) else ""
        arrival = row.get("arrival_ls")
        if type(arrival) not in (int, float) or not math.isfinite(arrival) or arrival < 0:
            arrival = None
        candidates.append({"arrival_ls": arrival, "station": station, "system": system, "market_id": str(row.get("market_id") or ""), "volume": volume,
                           "distance": distance, "observed": observed,
                           "source": "BSGW" if "bsgw" in source else
                           "EDDN" if "eddn" in source or "ardent" in source else "?"})
    if locked:
        candidates=[x for x in candidates if x["system"].casefold()==locked["system"].casefold()
                    and x["station"].casefold()==locked["station"].casefold()]
        for x in candidates:
            x["locked"]=True
    return min(candidates, key=lambda x: (x["distance"], -x["volume"])) if candidates else None


def distance_text(offer, english=False):
    if not offer:
        return ""
    def fmt(value, places):
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            return "—"
        return f"{value:,.{places}f}".replace(",", " ")
    return (fmt(offer.get("distance"), 1) + (" ly" if english else " св.л.") +
            " / " + fmt(offer.get("arrival_ls"), 0) + (" ls" if english else " св.с."))


# Journal symbols: EDMC edmc_data.py ship_name_map; pad classes: Inara ship catalogue.
# Unknown hulls fall back to L rather than an unsafe smaller pad.
SHIP_PADS = {
    **dict.fromkeys(("adder","cobramkiii","cobramkiv","cobramkv","diamondback","diamondbackxl",
                     "dolphin","eagle","empire_courier","empire_eagle","hauler","sidewinder",
                     "viper","viper_mkiv","vulture"),"S"),
    **dict.fromkeys(("asp","asp_scout","corsair","federation_dropship","federation_dropship_mkii",
                     "federation_gunship","ferdelance","independant_trader","krait_mkii","krait_light",
                     "lakonminer","mamba","mandalay","python","python_nx","type6","type8",
                     "typex","typex_2","typex_3","mediumtransport01"),"M"),
    **dict.fromkeys(("anaconda","belugaliner","cutter","empire_trader","federation_corvette",
                     "orca","panthermkii","type7","type9","type9_military","explorer_nx"),"L"),
}


def ship_pad(symbol):
    return SHIP_PADS.get(symbol.casefold()) if isinstance(symbol,str) else None


class NavigationState:
    """Minimal scalar observations, exported only under a separate explicit opt-in."""
    def __init__(self,lookup=None):
        self.identity=None;self.at=0;self.fields={};self.lookup=lookup or self._module

    @staticmethod
    def _module(item):
        try:
            import outfitting
            from config import config
            # Exact installed EDMC module statistics; no invented module ID or fallback curve.
            data=outfitting.moduledata or json.loads((config.app_dir_path/'modules.json').read_text())
            value=data.get(item.lower(),{})
            return value if isinstance(value,Mapping) else {}
        except Exception:return {}

    def reset(self):self.identity=None;self.at=0;self.fields={}

    def observe(self,cmdr,entry,state,cargo):
        if not isinstance(entry,Mapping) or not isinstance(state,Mapping):self.reset();return
        kind=entry.get('event');sid=state.get('ShipID');at=int(stamp(entry.get('timestamp'))*1000)
        if (not cmdr or type(sid) is not int or sid<=0 or state.get('Captain') or state.get('Taxi') or state.get('Dropship') or kind in ('Shutdown','ShutDown','Died','JoinACrew')):self.reset();return
        if at<=0:return
        if kind=='Loadout' and entry.get('ShipID',sid)!=sid:return
        identity=(cmdr,sid)
        changed=identity!=self.identity or kind=='LoadGame'
        if changed:self.reset();self.identity=identity
        relevant={'Loadout','FSDJump','LoadGame','FuelScoop','ReservoirReplenished','RefuelAll','RefuelPartial','Cargo','JetConeBoost','HeatDamage','HullDamage','UnderAttack','ModuleBuy','ModuleSell','ModuleStore','ModuleRetrieve','MassModuleStore','EngineerCraft'}
        if not changed and kind not in relevant:return
        if kind=='Cargo' and entry.get('Vessel','Ship')!='Ship':return
        if at<self.at:return
        self.at=at
        def put(key,value):
            if type(value) in (int,float) and math.isfinite(value) and value>=0:self.fields[key]={'value':value,'observedAt':at}
        if kind in ('ModuleBuy','ModuleSell','ModuleStore','ModuleRetrieve','MassModuleStore','EngineerCraft'):
            for k in ('tankCapacity','unladenMass','fsdOptimalMass','maxFuelPerJump','fuelMultiplier','fuelPower','guardianBoost','fuelScoop','fsdHealth'):self.fields.pop(k,None)
        if kind=='Loadout':
            self.fields={k:v for k,v in self.fields.items() if k in ('fuelMain','cargoMass','reservoirMass')}
            put('unladenMass',entry.get('UnladenMass'));put('maxJumpRange',entry.get('MaxJumpRange'))
            capacity=entry.get('FuelCapacity');put('tankCapacity',capacity.get('Main') if isinstance(capacity,Mapping) else None)
            modules=entry.get('Modules')
            if isinstance(modules,list) and all(isinstance(m,Mapping) for m in modules):
                scoops=[m for m in modules if 'fuelscoop' in str(m.get('Item','')).lower()]
                if not scoops or all(type(m.get('On')) is bool for m in scoops):self.fields['fuelScoop']={'value':any(m.get('On') for m in scoops),'observedAt':at}
                boost=0;boost_known=True
                for m in modules:
                    item=str(m.get('Item',''));needed=str(m.get('Slot','')).lower()=='frameshiftdrive' or 'guardianfsdbooster' in item.lower();stats=(self.lookup(item) or {}) if needed else {}
                    if 'guardianfsdbooster' in item.lower():
                        b=stats.get('jumpboost');boost_known=boost_known and type(b) in (int,float) and type(m.get('On')) is bool
                        if boost_known and m.get('On'):boost+=b
                    if str(m.get('Slot','')).lower()!='frameshiftdrive':continue
                    for field,key in [('optmass','fsdOptimalMass'),('maxfuel','maxFuelPerJump'),('fuelmul','fuelMultiplier'),('fuelpower','fuelPower')]:
                        if type(stats.get(field)) in (int,float) and stats[field]>0:put(key,stats[field])
                    engineering=m.get('Engineering');mods=engineering.get('Modifiers') if isinstance(engineering,Mapping) else []
                    if engineering is not None and not isinstance(mods,list):
                        self.fields.pop('fsdOptimalMass',None);self.fields.pop('maxFuelPerJump',None)
                    for mod in (mods if isinstance(mods,list) else []):
                        if not isinstance(mod,Mapping):continue
                        key={'FSDOptimalMass':'fsdOptimalMass','MaxFuelPerJump':'maxFuelPerJump'}.get(mod.get('Label'))
                        if key:put(key,mod.get('Value'))
                    health=m.get('Health')
                    if type(health) in (int,float) and 0<=health<=1:put('fsdHealth',health*100)
                if boost_known:put('guardianBoost',boost)
        if kind in ('FSDJump','LoadGame'):put('fuelMain',entry.get('FuelLevel'))
        if kind=='FuelScoop':put('fuelMain',entry.get('Total'))
        if kind=='ReservoirReplenished':put('fuelMain',entry.get('FuelMain'));put('reservoirMass',entry.get('FuelReservoir'))
        if kind=='RefuelAll' and self.fields.get('tankCapacity'):put('fuelMain',self.fields['tankCapacity']['value'])
        if kind=='RefuelPartial':self.fields.pop('fuelMain',None)
        if kind in ('JetConeBoost','HeatDamage','HullDamage','UnderAttack'):self.fields.pop('fsdHealth',None)
        if kind=='Cargo' and cargo.ship==identity and isinstance(cargo.inventory,Mapping):put('cargoMass',sum(cargo.inventory.values()))

    def snapshot(self):
        if not self.identity:return None
        now=int(time.time()*1000)
        if not now-180000<=self.at<=now+15000:return None
        fields={k:dict(v) for k,v in self.fields.items() if now-180000<=v['observedAt']<=now+15000}
        return {'sharing':True,'shipId':self.identity[1],'observedAt':self.at,'fields':fields}


class CargoState:
    """Only local, current-ship HUD state; never included in an upload."""
    def __init__(self):
        self.ship = None
        self.pad = None
        self.capacity = None
        self.inventory = None

    def observe(self, cmdr, entry, state):
        """Return True only for a valid inventory of the current ship."""
        if not isinstance(entry, Mapping) or not isinstance(state, Mapping):
            self.ship = self.pad = self.capacity = self.inventory = None
            return False
        kind = entry.get("event")
        if kind in ("Shutdown", "ShutDown", "Died", "JoinACrew") or state.get("Captain") or state.get("Taxi") or state.get("Dropship"):
            self.ship = self.pad = self.capacity = self.inventory = None
            return False
        if kind == "Cargo" and entry.get("Vessel", "Ship") != "Ship":
            return False
        ship_id = state.get("ShipID")
        if type(ship_id) is not int or ship_id <= 0 or not cmdr:
            self.ship = self.pad = self.capacity = self.inventory = None
            return False
        identity = (cmdr, ship_id)
        if identity != self.ship or kind == "LoadGame":
            self.ship, self.capacity, self.inventory, self.pad = identity, None, None, None
        self.pad = ship_pad(state.get("ShipType"))
        cap = state.get("CargoCapacity")
        if type(cap) is int and 0 <= cap <= 100000:
            self.capacity = cap
        raw = state.get("Cargo")
        if not isinstance(raw, Mapping):
            return False
        # EDMC can still expose the previous ship's inventory after a ship or
        # session change. Only a ship Cargo event establishes the new baseline.
        if self.inventory is None and kind != "Cargo":
            return False
        normalized = {}
        for name, count in raw.items():
            key = re.sub(r"[^a-z0-9]", "", commodity(name))
            if not key or type(count) is not int or not 0 <= count <= 100000:
                self.inventory = None
                return False
            normalized[key] = normalized.get(key, 0) + count
        self.inventory = normalized
        return True

    def snapshot(self):
        return self.capacity, None if self.inventory is None else dict(self.inventory)


def cargo_summary(rows, capacity, inventory):
    total = sum(need for _, need in rows)
    aboard = None if inventory is None else sum(inventory.values())
    held = None if inventory is None else sum(min(need, inventory.get(re.sub(r"[^a-z0-9]", "", key), 0)) for key, need in rows)
    trips = math.ceil(total / capacity) if capacity else None
    return aboard, held, trips


# Settings accept a single key or modifier+key; "off"/empty disables a binding.
KEY_CODES = {"PGUP": 0x21, "PGDN": 0x22, "HOME": 0x24, "END": 0x23,
             "INSERT": 0x2d, "DELETE": 0x2e, "UP": 0x26, "DOWN": 0x28,
             "LEFT": 0x25, "RIGHT": 0x27, "SPACE": 0x20}
KEY_CODES.update({f"F{i}": 0x6f+i for i in range(1, 25)})
KEY_CODES.update({key: ord(key) for key in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
MOD_CODES = {"CTRL": 0x11, "ALT": 0x12, "SHIFT": 0x10}


def parse_hotkey(value):
    parts = str(value or "").strip().upper().split("+")
    if len(parts) == 1 and parts[0] in ("", "OFF", "NONE", "НЕТ"):
        return None
    if not parts or parts[-1] not in KEY_CODES or any(p not in MOD_CODES for p in parts[:-1]) or len(set(parts[:-1])) != len(parts[:-1]):
        return None
    return KEY_CODES[parts[-1]], frozenset(MOD_CODES[p] for p in parts[:-1])


def key_pressed(binding, down):
    return bool(binding and down(binding[0]) and
                all(down(code) == (code in binding[1]) for code in MOD_CODES.values()))


def grouped_pages(rows, offers, capacity, now=None, sort="near"):
    """Stable supplier blocks; capacity counts station headers and commodity rows."""
    now = time.time() if now is None else now
    capacity = max(3, capacity)
    groups = {}
    for key, need in rows:
        offer = offers.get(key)
        if offer and not -300 <= now - stamp(offer["observed"]) <= 7 * 86400:
            offer = None
        group = (offer["system"], offer["station"], offer.get("market_id", "")) if offer else None
        groups.setdefault(group, []).append((key, need, offer))
    pages, current, used = [], [], 0
    def group_order(group):
        if group is None:
            return (1, 0, "", "", "")
        system, station, market = group
        distances = [offer.get("distance") for _, _, offer in groups[group] if offer]
        known = [d for d in distances if type(d) in (int, float) and math.isfinite(d) and d >= 0]
        distance = min(known) if known else None
        if sort == "name":
            return (0, 0, station.casefold(), system.casefold(), market)
        # Missing distances follow known ones even when descending.
        order = (distance if sort != "far" else -distance) if distance is not None else math.inf
        return (0, order, system.casefold(), station.casefold(), market)
    for group in sorted(groups, key=group_order):
        entries = groups[group]
        # Keep small station blocks together, repeat the header for longer blocks.
        if current and len(entries) + 1 <= capacity and used + len(entries) + 1 > capacity:
            pages.append(current)
            current, used = [], 0
        while entries:
            if capacity - used < 2:
                pages.append(current)
                current, used = [], 0
            count = min(len(entries), capacity - used - 1)
            current.append((group, entries[:count]))
            used += count + 1
            entries = entries[count:]
            if entries:
                pages.append(current)
                current, used = [], 0
    if current:
        pages.append(current)
    return pages or [[]]


class ManualPages:
    def __init__(self):
        self.target = None
        self.index = 0
        self.held = False

    def choose(self, target, count, previous=False, following=False):
        if target != self.target:
            self.target, self.index = target, 0
        count = max(1, count)
        self.index = min(self.index, count - 1)
        if not self.held and previous != following:
            self.index = (self.index + (1 if following else -1)) % count
        self.held = bool(previous or following)
        return self.index


def fetch_json(path, params):
    import requests
    if path not in ("/api/v1/colonization/sites", "/api/v1/trade/search"):
        raise ValueError("Invalid overlay route")
    with requests.get("https://bsgw-75.ru" + path, params=params,
                      timeout=(5, 15), verify=True, allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise OSError("Overlay API unavailable")
        body = bytearray()
        for chunk in response.iter_content(65536):
            body.extend(chunk)
            if len(body) > 5 * 1024 * 1024:
                raise ValueError("Overlay response too large")
        return json.loads(body)


def normalize_connect_targets(payload):
    raw = payload.get("targets") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        raise ValueError("invalid_targets")
    out = {}
    for scope in ("personal", "fleet"):
        rows = raw.get(scope)
        if not isinstance(rows, list) or len(rows) > 5000:
            raise ValueError("invalid_targets")
        seen, result = set(), []
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = target_key(row.get("system"), row.get("marketId"))
            name = row.get("name")
            if not key or not isinstance(name, str) or not 1 <= len(name) <= 120 or not name.isprintable():
                continue
            identity = (key[0].casefold(), key[1])
            if identity not in seen:
                seen.add(identity)
                result.append((key, name))
        out[scope] = result
    return out


def fetch_connect_targets(token):
    import requests
    if not isinstance(token, str) or not token or len(token) > 160:
        raise ValueError("missing_key")
    with requests.get("https://bsgw-75.ru/api/v1/auth/connect/targets",
                      headers={"Authorization": "Bearer " + token},
                      timeout=(5, 15), verify=True, allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise OSError("targets_unavailable")
        body = bytearray()
        for chunk in response.iter_content(16384):
            body.extend(chunk)
            if len(body) > 2 * 1024 * 1024:
                raise ValueError("targets_too_large")
        return normalize_connect_targets(json.loads(body))


def find_joinable_sites(system, fetch=fetch_json):
    """Public Journal-confirmed active depots; no account or key in lookup."""
    key = target_key(system, "1")
    if not key:
        raise ValueError("invalid_system")
    payload = fetch("/api/v1/colonization/sites", {"system": key[0]})
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or data.get("registryAvailable") is not True:
        raise OSError("registry_unavailable")
    rows = data.get("sites")
    if not isinstance(rows, list) or len(rows) > 5000:
        raise ValueError("invalid_sites")
    candidates = []
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != "active" or row.get("requirementSource") != "journal":
            continue
        target = target_key(row.get("system"), row.get("marketId"))
        if target and target[0].casefold() == key[0].casefold() and normalize_site(row, target):
            candidates.append(row)
    return normalize_connect_targets({"targets": {"personal": candidates, "fleet": []}})["personal"]


def change_participation(token, action, key, request=None):
    if action not in ("join", "leave") or not key or target_key(*key) != key:
        raise ValueError("invalid_participation")
    result = (request or connect_request)(token, "participation",
              {"action": action, "system": key[0], "marketId": key[1]})
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise ValueError("invalid_participation_response")
    return True


def connect_request(token, route, payload=None):
    """Fixed HTTPS endpoints; never redirect or put a personal key in a URL."""
    import requests
    if route not in ("target", "cargo", "presence", "participation", "carriers", "hud") or not isinstance(token,str) or not token or len(token)>160:
        raise ValueError("invalid_connect_request")
    kwargs = dict(headers={"Authorization":"Bearer "+token},timeout=(5,15),verify=True,
                  allow_redirects=False,stream=True)
    if payload is not None:
        kwargs["json"] = payload
    request = requests.get if payload is None else requests.post
    with request("https://bsgw-75.ru/api/v1/auth/connect/"+route, **kwargs) as response:
        if response.status_code != 200:
            raise OSError("connect_"+str(response.status_code))
        body=bytearray()
        for chunk in response.iter_content(16384):
            body.extend(chunk)
            if len(body)>2*1024*1024:
                raise ValueError("connect_response_too_large")
        return json.loads(body)


def normalize_active_target(raw):
    if (not isinstance(raw,dict) or not isinstance(raw.get("accountId"),str)
            or type(raw.get("revision")) is not int or raw["revision"]<0
            or raw.get("targetStatus") not in ("none","active","unknown","completed","failed")):
        raise ValueError("invalid_active_target")
    target=raw.get("target")
    key=target_key(target.get("system"),target.get("marketId")) if isinstance(target,dict) else None
    if (target is not None and not key) or (key is None)!=(raw["targetStatus"]=="none"):
        raise ValueError("invalid_active_target")
    suppliers=raw.get("suppliers")
    locks=None
    if isinstance(suppliers,dict) and isinstance(suppliers.get("locks"),dict):
        locks={}
        for k,v in suppliers["locks"].items():
            if commodity(k)==k and isinstance(v,dict) and all(isinstance(v.get(f),str) and 1<=len(v[f])<=120 and v[f].isprintable() for f in ("system","station")):
                locks[k]={"system":v["system"],"station":v["station"]}
    return {"accountId":raw["accountId"],"revision":raw["revision"],"key":key,
            "status":raw["targetStatus"],"locks":locks}


def target_cargo(site, inventory):
    """Canonical Journal IDs only; do not transmit the rest of the ship hold."""
    if not site or site["status"]!="active" or inventory is None:
        return None
    return {key:inventory[compact] for key,need in shortages(site)
            for compact in [re.sub(r"[^a-z0-9]","",key)]
            if need>0 and inventory.get(compact,0)>0}


def sync_cooperative(token, prior, command, sharing, cargo, observed_ms, last_sent,
                     request=connect_request, fetch=fetch_json, capacity=None, pad=None):
    """Single worker iteration; no Tk or disk calls. Commands use last seen revision."""
    state=normalize_active_target(request(token,"target"))
    if command is not None:
        action,key,revision=command
        if prior is None or prior["accountId"]!=state["accountId"] or revision!=state["revision"]:
            return state,last_sent,"conflict"
        state=normalize_active_target(request(token,"target",{"action":action,"revision":str(revision),
            "system":key[0] if key else "","marketId":key[1] if key else ""}))
    key=state["key"]
    marker=(state["accountId"],state["revision"],observed_ms,sharing)
    now=int(time.time()*1000)
    fresh=sharing and key and state["status"]=="active" and cargo is not None and now-180000<observed_ms<=now+15000
    same_revision=last_sent is not None and last_sent[0:2]==marker[0:2]
    if fresh and marker!=last_sent and (not same_revision or observed_ms>last_sent[2]):
        manifest=fetch("/api/v1/colonization/sites",{"system":key[0]})
        candidates=manifest.get("data",{}).get("sites",[])
        site=next((v for v in (normalize_site(row,key) for row in candidates) if v),None)
        goods=target_cargo(site,cargo)
        if goods is not None:
            payload={"revision":state["revision"],"observedAt":observed_ms,"sharing":True,"goods":goods}
            if type(capacity) is int and 1<=capacity<=100000:
                payload["capacity"]=capacity
            if pad in ("S","M","L"):
                payload["pad"]=pad
            request(token,"cargo",payload)
            last_sent=marker
    elif not fresh and same_revision and last_sent[3]:
        revoked_at=max(now,last_sent[2]+1)
        request(token,"cargo",{"revision":state["revision"],"observedAt":revoked_at,"sharing":False,"goods":{}})
        last_sent=(state["accountId"],state["revision"],revoked_at,False)
    return state,last_sent,"ready"


def fetch_cooperative_cargo(token,state,request=connect_request):
    """Read only the current server target. Expiry uses elapsed monotonic time."""
    if not state or state["status"]!="active" or not state["key"]:
        return None
    started=time.monotonic()
    raw=request(token,"cargo")
    if not isinstance(raw,dict) or raw.get("revision")!=state["revision"]:
        raise ValueError("cargo_revision")
    target=raw.get("target")
    key=target_key(target.get("system"),target.get("marketId")) if isinstance(target,dict) else None
    if key!=state["key"]:
        raise ValueError("cargo_target")
    now=raw.get("serverTime")
    goods,pilots=raw.get("goods"),raw.get("pilots")
    if (type(now) is not int or not isinstance(goods,list) or len(goods)>100
            or not isinstance(pilots,list) or len(pilots)>5000):
        raise ValueError("cargo_format")
    remaining={}
    for row in goods:
        k=commodity(row.get("id")) if isinstance(row,dict) else ""
        v=row.get("remaining") if isinstance(row,dict) else None
        if not k or k in remaining or type(v) is not int or not 0<=v<=1000000000:
            raise ValueError("cargo_goods")
        if v:
            remaining[k]=v
    participants=[]
    own_seen=False
    for p in pilots:
        if not isinstance(p,dict):
            raise ValueError("cargo_pilot")
        name,own,expiry,values=p.get("name"),p.get("own"),p.get("expiresAt"),p.get("goods")
        if (not isinstance(name,str) or not 1<=len(name)<=120 or not name.isprintable()
                or type(own) is not bool or type(expiry) is not int or not isinstance(values,dict)
                or len(values)>100 or own and own_seen):
            raise ValueError("cargo_pilot")
        own_seen=own_seen or own
        if any(commodity(k)!=k or type(v) is not int or not 0<=v<=1000000 for k,v in values.items()):
            raise ValueError("cargo_quantities")
        deadline=started+min(180,max(0,(expiry-now)/1000))
        participants.append((name,own,deadline,{k:v for k,v in values.items() if k in remaining and v>0}))
    roster=raw.get("participants")
    count=len(roster) if isinstance(roster,list) and len(roster)<=5000 else None
    return {"target":key,"revision":state["revision"],"remaining":remaining,
            "pilots":participants,"participantCount":count,"deadline":started+90}


def cooperative_hud_rows(site,inventory,report,now=None):
    """Keep actual Journal shortage, own cargo and other pilots separate."""
    now=time.monotonic() if now is None else now
    rows=shortages(site)
    valid=bool(report and site and report["target"]==site["target"]
               and report["deadline"]>now and report["remaining"]==dict(rows))
    pilots=[p for p in report["pilots"] if p[2]>now] if valid else []
    own_report=next((p for p in pilots if p[1]),None)
    result={}
    for key,need in rows:
        local=None if inventory is None else inventory.get(re.sub(r"[^a-z0-9]","",key),0)
        own=local if local is not None else own_report[3].get(key,0) if own_report else None
        carriers=[(p[0],p[3].get(key,0)) for p in pilots if not p[1] and p[3].get(key,0)>0]
        other=sum(n for _,n in carriers)
        result[key]={"remaining":need,"own":own,"other":other if carriers else None,
                     "buy":max(0,need-(own or 0)-other),"carriers":carriers}
    return result,valid


def hud_carrier_page(item, english=False, requested_page=None):
    """Two lines per page; full names remain accessible without unbounded HUD growth."""
    names=[]
    if item["own"] is not None and item["own"]>0:
        names.append(("Me" if english else "Я",item["own"]))
    names.extend(item["carriers"])
    pages=max(1,math.ceil(len(names)/2))
    page=0 if requested_page is None else min(max(0,requested_page),pages-1)
    lines=[name+" · "+str(tons)+(" t" if english else " т") for name,tons in names[page*2:page*2+2]]
    total=(item["own"] or 0)+(item["other"] or 0)
    return total,lines,page,pages,len(names)


class OverlayData:
    def __init__(self, fetch=fetch_json):
        self.fetch = fetch
        self.lock = threading.Lock()
        self.enabled = self.visible = self.busy = False
        self.pinned = self.target = self.site = None
        self.offers = {}
        self.pad = "L"
        self.next_poll = 0
        self.cancel = threading.Event()
        self.cargo = CargoState()
        self.navigation = NavigationState()
        self.cargo_observed_ms = 0
        self.server_mode = False
        self.cooperative_report = None
        self.supplier_locks = {}
        self.docked_station=None

    def observe_docking(self,entry,system=None,station=None):
        if not isinstance(entry,Mapping):return
        event=entry.get('event')
        with self.lock:
            if event in ('Undocked','FSDJump','SupercruiseEntry','Shutdown','ShutDown','LoadGame','Fileheader','JoinACrew'):
                self.docked_station=None
            if event in ('Docked','Location','CarrierJump'):
                docked=event=='Docked' or entry.get('Docked') is True
                name=entry.get('StationName') or station;star=entry.get('StarSystem') or system
                key=target_key(star,entry.get('MarketID'))
                self.docked_station={'system':key[0],'marketId':key[1],'station':str(name)} if docked and key and name else None

    def station_snapshot(self):
        with self.lock:return dict(self.docked_station) if self.docked_station else None

    def observe_cargo(self, cmdr, entry, state):
        with self.lock:
            valid=self.cargo.observe(cmdr, entry, state)
            # Never refresh the timestamp using an SRV event or an unverified ship.
            event_ms=int(stamp(entry.get("timestamp"))*1000) if isinstance(entry,Mapping) else 0
            if self.cargo.inventory is None:
                self.cargo_observed_ms=0
            elif valid and event_ms>0:
                self.cargo_observed_ms=max(self.cargo_observed_ms,event_ms)

    def cargo_snapshot(self):
        with self.lock:
            return self.cargo.snapshot()

    def observe_navigation(self,cmdr,entry,state,enabled=True):
        with self.lock:
            if enabled:self.navigation.observe(cmdr,entry,state,self.cargo)
            else:self.navigation.reset()

    def navigation_snapshot(self):
        with self.lock:return self.navigation.snapshot()

    def cooperative_snapshot(self):
        with self.lock:
            capacity,inventory=self.cargo.snapshot()
            return inventory,self.cargo_observed_ms,capacity

    def cooperative_ship_snapshot(self):
        with self.lock:
            capacity,inventory=self.cargo.snapshot()
            return inventory,self.cargo_observed_ms,capacity,self.cargo.pad

    def effective_pad(self, preference):
        with self.lock:
            if preference == "auto":
                return {"S":"any","M":"M","L":"L"}.get(self.cargo.pad,"L")
            return preference if preference in ("any","M","L") else "L"

    def update_auto_pad(self):
        with self.lock:
            pad={"S":"any","M":"M","L":"L"}.get(self.cargo.pad,"L")
            if pad!=self.pad:
                self.cancel.set()
                self.cancel=threading.Event()
                self.pad=pad
                self.offers={}
                self.next_poll=0

    def set_supplier_locks(self,locks):
        if locks is None:
            return
        with self.lock:
            if self.server_mode and locks!=self.supplier_locks:
                self.cancel.set()
                self.cancel=threading.Event()
                self.supplier_locks=dict(locks)
                self.offers={}
                self.next_poll=0

    def supplier_lock_snapshot(self):
        with self.lock:
            return dict(self.supplier_locks)

    def set_cooperative_report(self, report):
        with self.lock:
            self.cooperative_report=report if self.server_mode and report and report["target"]==self.target else None

    def cooperative_view(self,site,inventory):
        with self.lock:
            return cooperative_hud_rows(site,inventory,self.cooperative_report if self.server_mode else None)

    def cooperative_counts(self,site):
        with self.lock:
            report=self.cooperative_report if self.server_mode else None
            now=time.monotonic()
            if not report or not site or report["target"]!=site["target"] or report["deadline"]<=now:
                return None,None
            return report.get("participantCount"),sum(p[2]>now for p in report["pilots"])

    def configure_server(self, enabled, pinned, pad="L"):
        with self.lock:
            pad=pad if pad in ("any","M","L") else "L"
            if not self.server_mode or pinned!=self.pinned or pad!=self.pad or not enabled:
                self._reset(pinned)
            self.server_mode=True
            self.enabled,self.pinned,self.pad=enabled,pinned,pad

    def _reset(self, target):
        self.cancel.set()
        self.cancel = threading.Event()
        self.target, self.site, self.offers = target, None, {}
        self.cooperative_report = None
        self.supplier_locks = {}
        self.next_poll = 0

    def configure(self, enabled, pinned=None, pad="L"):
        with self.lock:
            pad = pad if pad in ("any", "M", "L") else "L"
            if self.server_mode or pinned != self.pinned or pad != self.pad:
                self._reset(pinned if self.server_mode else pinned or self.target)
            self.server_mode=False
            if not enabled:
                self._reset(pinned)
            self.enabled, self.pinned, self.pad = enabled, pinned, pad

    def observe(self, payload):
        site = local_site(payload)
        if not site:
            return
        with self.lock:
            if not self.enabled or (self.server_mode and not self.pinned) or (self.pinned and site["target"] != self.pinned):
                return
            if self.target != site["target"]:
                self._reset(site["target"])
            if not self.site or stamp(site["observed"]) >= stamp(self.site["observed"]):
                self.site = site

    def set_visible(self, visible):
        with self.lock:
            if self.visible and not visible:
                self.cancel.set()
                self.cancel = threading.Event()
                self.next_poll = 0
            self.visible = visible

    def snapshot(self):
        with self.lock:
            return self.target, self.site, {k: v[1] for k, v in self.offers.items()}

    def poll(self):
        with self.lock:
            if (not self.enabled or not self.visible or not self.target or self.busy
                    or time.monotonic() < self.next_poll):
                return
            self.busy = True
            self.next_poll = time.monotonic() + 60
            args = (self.target, self.pad, self.cancel)
        threading.Thread(target=self._refresh, args=args, daemon=True,
                         name="BSGW overlay reader").start()

    def _refresh(self, target, pad, cancel):
        try:
            if cancel.is_set():
                return
            try:
                reply = self.fetch("/api/v1/colonization/sites", {"system": target[0]})
                candidates = reply.get("data", {}).get("sites", [])
                sites = [normalize_site(r, target) for r in candidates]
                newest = max((s for s in sites if s), key=lambda s: stamp(s["observed"]),
                             default=None)
                with self.lock:
                    if cancel.is_set():
                        return
                    if newest and (not self.site or
                                   stamp(newest["observed"]) > stamp(self.site["observed"])):
                        self.site = newest
            except Exception:
                pass
            with self.lock:
                rows = shortages(self.site)
            for key, amount in rows:
                if cancel.is_set():
                    break
                with self.lock:
                    previous = self.offers.get(key)
                    locked = self.supplier_locks.get(key) if self.server_mode else None
                    if previous and time.monotonic() - previous[0] < 300:
                        continue
                try:
                    result = self.fetch("/api/v1/trade/search",
                        {"commodity": key, "reference": target[0], "radius": 150,
                         "mode": "buy", "min_volume": 1, "max_age": 7,
                         "carriers": "exclude", "pad": pad, "sort": "distance"})
                    offer = select_offer(result, target, pad, locked=locked)
                except Exception:
                    offer = previous[1] if previous else None
                with self.lock:
                    if not cancel.is_set():
                        self.offers[key] = (time.monotonic(), offer)
                if cancel.wait(1.5):
                    break
        finally:
            with self.lock:
                self.busy = False


def age_text(value, english):
    when = stamp(value)
    if not when:
        return "?"
    minutes = max(0, int((time.time() - when) / 60))
    if minutes < 60:
        return f"{minutes} " + ("min" if english else "мин")
    if minutes < 1440:
        return f"{minutes // 60} " + ("h" if english else "ч")
    return f"{minutes // 1440} " + ("d" if english else "дн")


def is_game_window(executable, title, window_class):
    # Known game binary, or the exact public game window class and title.
    # Never accept arbitrary launcher/browser window titles.
    exe = str(executable or "").replace("\\", "/").rsplit("/", 1)[-1].casefold()
    if exe in ("elitedangerous64.exe", "elitedangerous.exe", "elitedangerous32.exe"):
        return True
    title = str(title or "").strip().casefold()
    return (title == "elite - dangerous (client)" or title == "elite dangerous"
            or title == "elite: dangerous" or title == "elite - dangerous") and str(window_class or "").casefold() == "frontierdevelopmentsappwinclass"


class WindowsGame:
    """Only public window/process identification; no memory reads or hooks."""
    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w
        self.c, self.w = c, w
        self.u = c.WinDLL("user32", use_last_error=True)
        self.k = c.WinDLL("kernel32", use_last_error=True)
        self.reason = "waiting_game"
        self.last_game_probe = ""
        self.probes = 0
        self.last_hwnd = self.last_pid = None
        self.u.GetForegroundWindow.restype = w.HWND
        self.u.IsWindow.argtypes = [w.HWND]
        self.u.IsWindowVisible.argtypes = [w.HWND]
        self.u.IsIconic.argtypes = [w.HWND]
        self.u.GetCursorPos.argtypes = [c.POINTER(w.POINT)]
        self.u.WindowFromPoint.argtypes = [w.POINT]
        self.u.WindowFromPoint.restype = w.HWND
        self.u.GetAsyncKeyState.argtypes = [c.c_int]
        self.u.GetAsyncKeyState.restype = c.c_short
        self.u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
        self.u.GetWindowTextW.restype = c.c_int
        self.u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
        self.u.GetClassNameW.restype = c.c_int
        self.u.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
        self.u.GetWindowThreadProcessId.restype = w.DWORD
        self.u.GetAncestor.argtypes = [w.HWND, w.UINT]
        self.u.GetAncestor.restype = w.HWND
        self.u.GetClientRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
        self.u.ClientToScreen.argtypes = [w.HWND, c.POINTER(w.POINT)]
        self.u.GetWindowLongW.argtypes = [w.HWND, c.c_int]
        self.u.GetWindowLongW.restype = c.c_long
        self.u.SetWindowLongW.argtypes = [w.HWND, c.c_int, c.c_long]
        self.u.SetWindowLongW.restype = c.c_long
        self.u.SetWindowPos.argtypes = [w.HWND, w.HWND, c.c_int, c.c_int,
                                        c.c_int, c.c_int, w.UINT]
        self.k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        self.k.OpenProcess.restype = w.HANDLE
        self.k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR,
                                                     c.POINTER(w.DWORD)]
        self.k.CloseHandle.argtypes = [w.HANDLE]

    def foreground(self):
        c, w, u, k = self.c, self.w, self.u, self.k
        self.reason = "waiting_game"
        self.probes += 1
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return None
        title_buf, class_buf = c.create_unicode_buffer(512), c.create_unicode_buffer(128)
        u.GetWindowTextW(hwnd, title_buf, len(title_buf))
        u.GetClassNameW(hwnd, class_buf, len(class_buf))
        title, window_class = title_buf.value, class_buf.value
        pid = w.DWORD()
        u.GetWindowThreadProcessId(hwnd, c.byref(pid))
        process = k.OpenProcess(0x1000, False, pid.value)
        executable = ""
        if process:
            try:
                buffer = c.create_unicode_buffer(1024)
                size = w.DWORD(len(buffer))
                if k.QueryFullProcessImageNameW(process, 0, buffer, c.byref(size)):
                    executable = os.path.basename(buffer.value)
            finally:
                k.CloseHandle(process)
        game_hint = ("elite" in title.casefold() or "elite" in executable.casefold()
                     or window_class.casefold() == "frontierdevelopmentsappwinclass")
        if game_hint:
            # Store only classification flags, not window titles/paths of other apps.
            self.last_game_probe = ("exe=" + ("known" if is_game_window(executable, "", "") else "other" if executable else "unavailable")
                                    + ", title=" + ("elite" if "elite" in title.casefold() else "other")
                                    + ", class=" + ("frontier" if window_class.casefold() == "frontierdevelopmentsappwinclass" else "other"))
        if not is_game_window(executable, title, window_class):
            if game_hint:
                self.reason = "game_unrecognized"
            elif not process:
                self.reason = "process_access"
            elif not executable:
                self.reason = "process_name"
            return None
        self.last_hwnd, self.last_pid = hwnd, pid.value
        return self._bounds(hwnd)

    def _bounds(self, hwnd):
        c, w, u = self.c, self.w, self.u
        rect, point = w.RECT(), w.POINT(0, 0)
        if not u.GetClientRect(hwnd, c.byref(rect)) or not u.ClientToScreen(hwnd, c.byref(point)):
            self.reason = "game_rect"
            return None
        if rect.right < 640 or rect.bottom < 480:
            self.reason = "game_size"
            return None
        self.reason = "game_detected"
        return point.x, point.y, rect.right, rect.bottom

    def settings_bounds(self, windows):
        """Keep HUD only for explicitly registered EDMC settings/control windows."""
        c, w, u = self.c, self.w, self.u
        hwnd = u.GetForegroundWindow()
        if not hwnd or not self.last_hwnd:
            return None
        owned = []
        for widget in windows:
            try:
                if widget.winfo_exists() and widget.winfo_viewable():
                    owned.append(u.GetAncestor(widget.winfo_toplevel().winfo_id(), 2))
            except Exception:
                continue
        if hwnd not in owned or not u.IsWindow(self.last_hwnd) or not u.IsWindowVisible(self.last_hwnd) or u.IsIconic(self.last_hwnd):
            return None
        pid = w.DWORD()
        u.GetWindowThreadProcessId(self.last_hwnd, c.byref(pid))
        if pid.value != self.last_pid:
            return None
        return self._bounds(self.last_hwnd)

    def copy_pointer(self, window):
        c, w, u = self.c, self.w, self.u
        down = bool(u.GetAsyncKeyState(1) & 0x8000)
        point = w.POINT()
        if not down or not u.GetCursorPos(c.byref(point)):
            return down, None
        hit = u.WindowFromPoint(point)
        wrapper = u.GetAncestor(window.winfo_id(), 2)
        if not hit or not wrapper or u.GetAncestor(hit, 2) != wrapper:
            return down, None
        return down, (point.x, point.y)

    def controls(self, bindings):
        # Only sampled while the recognized game is foreground. No hook or injection.
        down = lambda code: bool(self.u.GetAsyncKeyState(code) & 0x8000)
        return tuple(key_pressed(binding, down) for binding in bindings)

    def apply(self, window, interactive=False):
        # Realize Tk's native wrapper before inspecting or changing its styles.
        window.update_idletasks()
        child = window.winfo_id()
        hwnd = self.u.GetAncestor(child, 2)
        if not hwnd:
            raise OSError(self.c.get_last_error(), "overlay_wrapper")
        style = self.u.GetWindowLongW(hwnd, -20)
        # NOACTIVATE + LAYERED + TOOLWINDOW always; TRANSPARENT only outside
        # explicit Ctrl+Alt interaction. Never make the HUD the foreground window.
        mandatory = 0x08080080
        wanted = (style | mandatory) & ~0x40000
        wanted = (wanted & ~0x20) if interactive else (wanted | 0x20)
        if wanted != style:
            self.c.set_last_error(0)
            previous = self.u.SetWindowLongW(hwnd, -20, wanted)
            code = self.c.get_last_error()
            if not previous and code:
                raise OSError(code, "overlay_style")
        actual = self.u.GetWindowLongW(hwnd, -20)
        if (actual & mandatory != mandatory or actual & 0x40000
                or bool(actual & 0x20) == bool(interactive)):
            raise OSError(0, "overlay_style")
        return hwnd

    def position(self, hwnd, x, y):
        if not self.u.SetWindowPos(hwnd, -1, x, y, 0, 0, 0x0051):
            raise OSError(self.c.get_last_error(), "overlay_position")


class OverlayWindow:
    def __init__(self, parent, data):
        self.parent, self.data = parent, data
        self.window = self.timer = self.game = self.drawn = None
        self.english = False
        self.opacity, self.scale, self.offset = 0.82, 100, (24, 72)
        self.closed = False
        self.status = "waiting_game"
        self.last_game_status = ""
        self.last_error = ""
        self.last_warning = ""
        self.phase = "init"
        self.ticks = 0
        self.pages = ManualPages()
        self.collapsed = False
        self.collapse_held = False
        self.interactive = False
        self.copied_until = 0.0
        self.copied_value = None
        self.supplier_sort = "near"
        self.sort_callback = None
        self.hotkey_names = ("F10", "F9", "off", "off")
        self.bindings = tuple(parse_hotkey(v) for v in self.hotkey_names)
        self.interaction_held = False
        self.page_count = 1
        self.settings_windows = []
        self.settings_mode = False
        self.settings_mouse_held = False
        self.copy_widgets = []
        self.hud = self.hud_view = None
        self.hud_settings = self.hud_persist = None
        self.font_preference='montserrat'
        self.view_settings={'columns':'auto','alternatives':False,'onlyBuy':False,'dockHighlight':True,'dockRaise':False,'dockExpand':False}
        self.geometry_preferences={'x':24,'y':72,'width':410,'height':650}
        self.actual_geometry=None;self.geometry_drag=None;self.game_bounds=None
        self.effective_columns=1;self.layout_note='';self.scroll_held=False;self._geometry_draw_at=0
        self.source = "manual"
        self.carrier_detail = None
        self.carrier_page = 0
        self.carrier_context = None
        # EDMC owns the root. Closing preferences must not own/destroy the HUD;
        # shutting down the actual app must cancel its callbacks before Tcl dies.
        if hasattr(parent,'tk'):parent.bind('<Destroy>',self._parent_destroyed,add='+')
        if os.name == "nt":
            try:
                self.game = WindowsGame()
            except Exception as exc:
                self.status = "window_init_failed"
                self._record_error(exc)
        else:
            self.status = "unsupported_platform"

    def _record_error(self, exc):
        # Fixed stage, exception class and numeric code only; never raw text.
        code = getattr(exc, "winerror", None)
        if not isinstance(code, int):
            code = getattr(exc, "errno", None)
        self.last_error = self.phase + ": " + type(exc).__name__
        if isinstance(code, int):
            self.last_error += " (" + str(code) + ")"
        if type(exc).__name__=='TclError':
            self.last_error+=' ['+self.tcl_reason(exc)+']'
            try:
                known={'TCL','TK','LOOKUP','COMMAND','WINDOW','FONT','IMAGE','OPTION','VALUE','MEMORY','PIXMAP','PHOTO','PNG','FORMAT','BAD','ALLOC','SYSTEM','POSIX','EINVAL','ENOENT'}
                tokens=self.parent.tk.splitlist(self.parent.tk.call('set','errorCode'))
                safe=[token for token in tokens[:4] if token in known]
                if safe:self.last_error+=' '+'.'.join(safe)
            except Exception:pass
            trace=exc.__traceback__
            while trace:
                filename=trace.tb_frame.f_code.co_filename.replace('\\','/').rsplit('/',1)[-1]
                if filename in ('overlay.py','hud_view.py','hud_settings.py'):location=filename+':'+str(trace.tb_lineno)
                trace=trace.tb_next
            if 'location' in locals():self.last_error+=' @'+location

    @staticmethod
    def tcl_reason(exc):
        # Classify known Tcl messages; never expose raw Tcl text (which may
        # contain user names, paths, server responses, a key or a URL).
        text=str(exc).lower()
        for fragment,reason in [('application has been destroyed','tk_application_destroyed'),('invalid command name','tk_widget_destroyed'),('named font','tk_named_font_missing'),('image type','tk_image_format_unavailable'),('couldn\'t recognize data','tk_image_decode_failed'),('could not recognize','tk_image_decode_failed'),('not enough free memory','tk_image_memory'),('unknown option','tk_unknown_option'),('bad attribute','tk_window_attribute'),('bad window path','tk_window_missing'),('bad screen distance','tk_geometry_invalid'),('unknown color name','tk_color_invalid'),('expected floating-point number','tk_number_invalid'),('can\'t invoke','tk_widget_invalid')]:
            if fragment in text:return reason
        if 'image' in text and 'doesn\'t exist' in text:return 'tk_image_missing'
        return 'tk_error_unclassified'

    def note_warning(self,reason,resource=''):
        allowed=('font_load_unavailable','font_original_unavailable','font_original_failed','image_file_missing','tk_image_format_unavailable','tk_image_decode_failed','tk_image_memory','tk_error_unclassified','tk_image_missing','tk_widget_destroyed')
        if reason not in allowed:reason='tk_error_unclassified'
        resources=('emblem-44.png','hud-lock.png','hud-unlock.png','hud-settings.png','construction-generic.png')
        stations=('coriolis','orbis','ocellus','outpost','carrier','megaship','asteroid','orbital-installation','ground-installation','dodec','surface','settlement')
        if resource not in resources+tuple('station-'+s+'.png' for s in stations):resource=''
        self.last_warning=reason+(' ['+resource+']' if resource else '')

    def _parent_destroyed(self,event):
        if event.widget is self.parent:self.stop()

    def _window_destroyed(self,event,window):
        if event.widget is window and self.window is window:
            self.window=self.hud_view=self.drawn=None;self.geometry_drag=None

    def toggle_collapsed(self):
        self.collapsed = not self.collapsed
        self.drawn = None
        if self.hud_persist:self.hud_persist('collapsed',self.collapsed)

    def _click_toggle(self, event=None):
        if self.interactive:
            self.toggle_collapsed()
        return "break"

    def register_settings(self, widget):
        self.settings_windows = [w for w in self.settings_windows if w is not widget]
        self.settings_windows.append(widget)

    def _settings_click(self):
        down, point = self.game.copy_pointer(self.window)
        if down and not self.settings_mouse_held and point:
            x, y = point
            for widget, value in self.copy_widgets:
                if (widget.winfo_rootx() <= x < widget.winfo_rootx() + widget.winfo_width()
                        and widget.winfo_rooty() <= y < widget.winfo_rooty() + widget.winfo_height()):
                    self._copy_system(value)
                    break
        self.settings_mouse_held = down

    def _copy_system(self, system, event=None):
        if self.settings_mode and event is not None:
            return "break"
        if (self.interactive or self.settings_mode) and isinstance(system, str) and system:
            try:
                self.window.clipboard_clear()
                self.window.clipboard_append(system)
                if self.last_error.startswith("clipboard:"):
                    self.last_error = ""
                self.copied_until = time.monotonic() + 2.0
                self.copied_value = system
                self.drawn = None
            except Exception as exc:
                self.phase = "clipboard"
                self._record_error(exc)
        return "break"

    def configure_sort(self, value, callback=None):
        value = value if value in ("near", "far", "name", "goods") else "near"
        if value != self.supplier_sort:
            self.supplier_sort = value
            self.pages.index = 0
            self.drawn = None
        self.sort_callback = callback

    def _click_sort(self, event=None):
        if self.interactive:
            order = ("near", "far", "name")
            value = order[(order.index(self.supplier_sort) + 1) % len(order)]
            self.supplier_sort = value
            self.pages.index = 0
            self.drawn = None
            if self.sort_callback:
                self.sort_callback(value)
        return "break"

    def _click_page(self, delta, event=None):
        if self.interactive and not self.collapsed:
            self.pages.index = (self.pages.index + delta) % self.page_count
            self.drawn = None
        return "break"

    def _click_carriers(self,key,page,event=None):
        if self.interactive and not self.collapsed:
            self.carrier_detail=key if page is not None else None
            self.carrier_page=page if page is not None else 0
            self.drawn=None
        return "break"

    def configure_hotkeys(self, interaction, collapse, previous, following):
        if self.hotkey_names==(interaction,collapse,previous,following):
            return
        self.hotkey_names = (interaction, collapse, previous, following)
        bindings = tuple(parse_hotkey(v) for v in self.hotkey_names)
        seen = set()
        self.bindings = tuple(None if b in seen else (seen.add(b) or b) for b in bindings)
        self.interactive = False
        self.interaction_held = False
        self.drawn = None

    def configure(self, english, opacity=82, scale=100, x=24, y=72):
        self.english = english
        self.opacity = min(95, max(40, opacity)) / 100
        self.scale = min(130, max(70, scale))
        self.offset = (min(1500, max(0, x)), min(1000, max(0, y)))
        self.geometry_preferences.update(x=self.offset[0],y=self.offset[1])
        self.drawn = None

    def configure_font(self,value):
        value=value if value in ('montserrat','segoe-ui') else 'montserrat'
        if value!=self.font_preference:self.font_preference=value;self.drawn=None

    def update_view(self,persist=True,**values):
        for key in ('alternatives','onlyBuy','dockHighlight','dockRaise','dockExpand'):
            if type(values.get(key)) is bool:self.view_settings[key]=values[key]
        if str(values.get('columns')) in ('auto','1','2','3'):self.view_settings['columns']=str(values['columns'])
        if values.get('sort') in ('near','goods','tons','arrival','name'):
            self.supplier_sort=values['sort']
            if persist and self.sort_callback:self.sort_callback(self.supplier_sort)
        elif self.supplier_sort not in ('near','goods','tons','arrival','name'):self.supplier_sort='near'
        geometry=values.get('geometry')
        if isinstance(geometry,dict):
            for key in ('x','y','width','height'):
                value=geometry.get(key)
                if type(value) is int and 0<=value<=16384 and (key in ('x','y') or value>=160):self.geometry_preferences[key]=value
        self.drawn=None
        if persist and self.hud_persist:self.hud_persist('view',{**self.view_settings,'geometry':dict(self.geometry_preferences)})

    def geometry_hit(self,event):
        """Device-pixel hit areas, independent of text scale; controls win."""
        if not self.interactive or self.settings_mode or not self.actual_geometry or not self.game_bounds:return ''
        widget=getattr(event,'widget',None)
        if widget is not None:
            if self.hud_view and widget is self.hud_view.scroll:return ''
            if widget.winfo_class() in ('Button','Checkbutton','Menubutton','Scrollbar','Scale','Entry','TButton','TCheckbutton','TMenubutton','TCombobox','TScrollbar'):return ''
        g=self.actual_geometry;bounds=self.game_bounds
        x=event.x_root-(bounds[0]+g['x']);y=event.y_root-(bounds[1]+g['y'])
        if not 0<=x<g['width'] or not 0<=y<g['height']:return ''
        vertical='n' if y<32 else 's' if y>=g['height']-32 else ''
        horizontal='w' if x<32 else 'e' if x>=g['width']-32 else ''
        if vertical and horizontal:mode=vertical+horizontal
        else:mode=('n' if y<10 else 's' if y>=g['height']-10 else '')+('w' if x<10 else 'e' if x>=g['width']-10 else '')
        if self.collapsed or getattr(self,'nav_active',False):mode='e' if 'e' in mode else 'w' if 'w' in mode else ''
        return mode

    def geometry_cursor(self,event=None):
        if not self.window:return
        mode=self.geometry_drag[0] if self.geometry_drag and self.interactive else self.geometry_hit(event) if event is not None else ''
        names={'nw':'top_left_corner','ne':'top_right_corner','sw':'bottom_left_corner','se':'bottom_right_corner','n':'sb_v_double_arrow','s':'sb_v_double_arrow','e':'sb_h_double_arrow','w':'sb_h_double_arrow','move':'fleur'}
        cursor=names.get(mode,'')
        if self.window.cget('cursor')!=cursor:
            import tkinter as tk
            try:self.window.configure(cursor=cursor)
            except tk.TclError:self.window.configure(cursor='')

    def begin_geometry(self,event,mode=None):
        if not self.interactive or self.settings_mode or not self.actual_geometry or self.geometry_drag or not self.game_bounds:return
        g=self.actual_geometry;bounds=self.game_bounds
        x=event.x_root-(bounds[0]+g['x']);y=event.y_root-(bounds[1]+g['y'])
        if not 0<=x<g['width'] or not 0<=y<g['height']:return
        if mode is None or mode=='move':mode=self.geometry_hit(event) or mode
        if (self.collapsed or getattr(self,"nav_active",False)) and mode and mode!='move':mode='e' if 'e' in mode else 'w' if 'w' in mode else ''
        if not mode:return
        self.geometry_drag=(mode,event.x_root,event.y_root,dict(g));self.geometry_cursor(event);return 'break'

    def motion_geometry(self,event):
        if not self.geometry_drag or not self.interactive:return
        mode,x,y,start=self.geometry_drag;dx=int(event.x_root-x);dy=int(event.y_root-y);g=dict(start)
        if mode=='move':g['x']+=dx;g['y']+=dy
        else:
            if 'e' in mode:g['width']+=dx
            if 's' in mode:g['height']+=dy
            if 'w' in mode:g['width']-=dx;g['x']+=dx
            if 'n' in mode:g['height']-=dy;g['y']+=dy
        minw=max(280,round(280*self.scale/100));minh=max(200,getattr(self.hud_view,'minimum_height',200))
        if g['width']<minw:
            if 'w' in mode:g['x']=start['x']+start['width']-minw
            g['width']=minw
        if g['height']<minh:
            if 'n' in mode:g['y']=start['y']+start['height']-minh
            g['height']=minh
        g['x']=max(0,g['x']);g['y']=max(0,g['y'])
        if self.collapsed or getattr(self,'nav_active',False):g['height']=self.geometry_preferences['height']
        self.geometry_preferences=g;self.drawn=None
        if time.monotonic()-self._geometry_draw_at>=1/30:
            self._geometry_draw_at=time.monotonic();self.render()
        return 'break'

    def end_geometry(self,event=None):
        if self.geometry_drag:
            self.geometry_drag=None;self.update_view(geometry=dict(self.geometry_preferences))
            return 'break'

    def start(self):
        if self.game and self.timer is None and not self.closed:
            self.timer = self.parent.after(45 if self.settings_mode else 200, self.tick)

    def hide(self):
        if self.window:
            self.window.withdraw()

    def stop(self):
        self.closed = True
        self.data.set_visible(False)
        if self.timer is not None:
            try:self.parent.after_cancel(self.timer)
            except Exception:pass
            self.timer = None
        if self.window:
            try:self.window.destroy()
            except Exception:pass
            self.window = None
        self.hud_view=self.drawn=None

    def tick(self):
        self.timer = None
        if self.closed:
            return
        self.ticks += 1
        try:
            self.render()
        except Exception as exc:
            self.status = "render_error"
            self.last_game_status = self.status
            self._record_error(exc)
            self.data.set_visible(False)
            try:
                self.hide()
            except Exception:
                pass
        finally:
            self.start()

    def _render_v2(self):
        import tkinter as tk
        from .hud_view import HudView,px
        self.phase='foreground';game=self.game.foreground() if self.data.enabled else None
        self.phase='tk_lifecycle'
        if not self.parent.winfo_exists():self.stop();return
        self.settings_windows=[w for w in self.settings_windows if w.winfo_exists()]
        self.phase='foreground';settings=self.game.settings_bounds(self.settings_windows) if self.data.enabled and not game and self.settings_windows else None
        self.settings_mode=bool(settings);bounds=game or settings;self.data.set_visible(bool(bounds));self.game_bounds=bounds
        if not bounds:
            self.end_geometry();self.interactive=False
            if self.hud_view:self.hud_view.release_menus()
            self.interaction_held=self.collapse_held=self.scroll_held=False
            self.hide();self.status='disabled' if not self.data.enabled else self.game.reason;return
        self.phase='hud_data';self.hud.poll();model=self.hud.snapshot();x,y,game_width,game_height=bounds
        interaction,collapse,previous,following=(False,)*4 if self.settings_mode else self.game.controls(self.bindings)
        if interaction and not self.interaction_held:self.interactive=not self.interactive;self.drawn=None
        self.interaction_held=interaction
        if not self.interactive:
            self.end_geometry();self.geometry_cursor()
            if self.hud_view:self.hud_view.release_menus()
        if collapse and not self.collapse_held:self.toggle_collapsed()
        self.collapse_held=collapse
        pref=self.geometry_preferences
        width=min(max(180,game_width-8),max(px(280*self.scale/100),pref['width']))
        height=min(max(120,game_height-8),max(200,pref['height']))
        self.phase='tk_lifecycle'
        if self.window is not None and not self.window.winfo_exists():self.window=self.hud_view=self.drawn=None
        if self.window is None:
            self.phase='tk_create';self.window=tk.Toplevel(self.parent);self.window.withdraw();self.window.overrideredirect(True);self.hud_view=None
            window=self.window;window.bind('<Destroy>',lambda event:self._window_destroyed(event,window),add='+')
            window.bind('<ButtonPress-1>',self.begin_geometry,add='+');window.bind('<B1-Motion>',self.motion_geometry,add='+');window.bind('<ButtonRelease-1>',self.end_geometry,add='+');window.bind('<Motion>',self.geometry_cursor,add='+')
        w=self.window;self.phase='tk_attributes';w.attributes('-alpha',self.opacity);w.attributes('-topmost',True);w.configure(bg='#101e29',padx=0,pady=0)
        if self.hud_view is not None and not self.hud_view.body.winfo_exists():self.hud_view=self.drawn=None
        if self.hud_view is None:
            for child in w.winfo_children():child.destroy()
            self.hud_view=HudView(w,self,{'copy':self._copy_system,'collapse':self.toggle_collapsed,'interact':self._hud_interact,'settings':lambda:self.hud_settings() if self.hud_settings else None,'lock':self._hud_lock})
        if not self.collapsed and not getattr(self,'nav_active',False) and (previous or following) and not self.scroll_held:self.hud_view.body.yview_scroll(-1 if previous else 1,'pages')
        self.scroll_held=previous or following
        navigator=getattr(self,'navigator',None)
        self.nav_view=navigator.view() if navigator else None
        if not self.nav_view:self.show_supply=False
        self.nav_active=bool(self.nav_view and not getattr(self,'show_supply',False))
        display=(self.nav_view if self.nav_active else model, self.nav_active, bool(self.nav_view),getattr(self,"rhino_ready",lambda:False)(),self.collapsed,self.interactive,self.settings_mode,self.scale,self.opacity,width,height,self.font_preference,dict(self.view_settings),self.supplier_sort,int(time.time()//60))
        if self.drawn!=display:
            self.phase='canvas_draw';natural=self.hud_view.render(model,self.scale,width,collapsed=self.collapsed,height=height)
            height=min(max(120,game_height-8),natural if self.collapsed or self.nav_active else max(height,self.hud_view.minimum_height))
            self.phase='tk_layout';w.geometry(str(px(width))+'x'+str(px(height)));self.drawn=display
        elif self.collapsed or self.nav_active:height=min(max(120,game_height-8),self.hud_view.minimum_height)
        left=min(pref['x'],max(0,game_width-width));top=min(pref['y'],max(0,game_height-height))
        self.actual_geometry={'x':px(left),'y':px(top),'width':px(width),'height':px(height)}
        self.phase='tk_layout';w.update_idletasks();self.phase='native_style';hwnd=self.game.apply(w,self.interactive or self.settings_mode)
        if w.state()=='withdrawn':
            self.phase='tk_show';w.deiconify();self.phase='native_style';hwnd=self.game.apply(w,self.interactive or self.settings_mode)
        self.phase='native_position';self.game.position(hwnd,px(x+left),px(y+top))
        self.status='visible' if model or self.nav_active else 'waiting_target';self.last_game_status=self.status
        if not self.last_error.startswith('clipboard:'):self.last_error=''
        self.phase='visible'
    def _hud_page(self,delta):
        self.pages.index=min(max(0,self.pages.index+delta),max(0,self.page_count-1));self.drawn=None
    def _hud_interact(self):
        self.interactive=not self.interactive;self.drawn=None
    def _hud_lock(self,row,current):
        model=self.hud.snapshot()
        if not model:return
        if not self.hud.server:
            self.hud.error='Для замочков требуется синхронизация цели Connect';self.drawn=None;return
        packet=model['packet']
        if packet.get('legacyApi'):
            self.hud.error='Для изменения замочка требуется API HUD V2';self.drawn=None;return
        try:self.hud.action({'action':'supplier','targetRevision':packet['revision'],'revision':packet['suppliers']['revision'],'operation':'clear' if row.get('locked') else 'set','commodity':row['id'],'system':'' if row.get('locked') else current['system'],'station':'' if row.get('locked') else current['station']})
        except ValueError as exc:self.hud.error=str(exc)
        self.drawn=None

    def render(self):
        if self.hud is not None:return self._render_v2()
        self.phase = "foreground"
        game = self.game.foreground() if self.data.enabled else None
        self.settings_windows = [w for w in self.settings_windows if w.winfo_exists()]
        settings = self.game.settings_bounds(self.settings_windows) if self.data.enabled and not game and self.settings_windows else None
        was_settings = self.settings_mode
        self.settings_mode = bool(settings)
        if self.settings_mode != was_settings:
            self.interactive = False
            self.interaction_held = False
            self.settings_mouse_held = True
            self.drawn = None
        game = game or settings
        target, site, offers = self.data.snapshot()
        self.data.set_visible(bool(game and target))
        if not game or not target:
            self.status = ("disabled" if not self.data.enabled else
                           "waiting_target" if game else self.game.reason)
            if game or self.status not in ("waiting_game", "disabled"):
                self.last_game_status = self.status
            self.pages.held = False
            self.collapse_held = False
            self.interaction_held = False
            self.interactive = False
            self.hide()
            return
        self.phase = "data"
        self.data.poll()
        x, y, width, height = game
        rows = shortages(site)
        supplier_locks=self.data.supplier_lock_snapshot()
        from .hud_view import load_fonts,font_family
        if self.font_preference=='montserrat':
            try:load_fonts()
            except (OSError,AttributeError):self.note_warning('font_load_unavailable')
        family=font_family(self.parent,self.font_preference)
        font_size = max(8, round(10 * self.scale / 100))
        cargo_capacity, inventory = self.data.cargo_snapshot()
        cooperative, shared_ready = self.data.cooperative_view(site,inventory)
        participant_count,fresh_count=self.data.cooperative_counts(site)
        # Bound pagination for the supplier row, market details, names and expansion controls.
        capacity = min(7, max(1, (height - 240) // max(1,font_size * 9)))
        pages = grouped_pages(rows, offers, capacity, sort=self.supplier_sort)
        page_count = len(pages)
        self.page_count = page_count
        interaction_key, collapse_key, previous, following = ((False, False, False, False)
            if self.settings_mode else self.game.controls(self.bindings))
        if interaction_key and not self.interaction_held:
            self.interactive = not self.interactive
        self.interaction_held = interaction_key
        if collapse_key and not self.collapse_held:
            self.toggle_collapsed()
        self.collapse_held = collapse_key
        page = self.pages.choose(target, page_count, previous and not self.collapsed,
                                 following and not self.collapsed)
        subset = pages[page]
        context=(target,page,self.supplier_sort)
        if context!=self.carrier_context:
            self.carrier_context=context
            self.carrier_detail=None
            self.carrier_page=0
        aboard, held, _ = cargo_summary(rows, cargo_capacity, inventory)
        trips = math.ceil(sum(v["buy"] for v in cooperative.values())/cargo_capacity) if cargo_capacity else None
        copied = time.monotonic() < self.copied_until
        display = (target, site, subset if not self.collapsed else None, page, page_count,
                   self.english, self.opacity, self.scale, width, self.collapsed,
                   self.copied_value if copied else None, self.interactive, cargo_capacity, inventory,
                   self.supplier_sort, self.settings_mode, self.source, cooperative, shared_ready, supplier_locks,
                   participant_count,fresh_count,self.carrier_detail,self.carrier_page,int(time.time() // 60))
        self.phase = "tk_create"
        import tkinter as tk
        if not self.window:
            self.window = tk.Toplevel(self.parent)
            self.window.withdraw()
            self.window.overrideredirect(True)
            self.drawn = None
        w = self.window
        self.phase = "tk_draw"
        if self.drawn != display:
            w.attributes("-alpha", self.opacity)
            w.attributes("-topmost", True)
            w.configure(bg="#101b25", padx=10, pady=8)
            self.copy_widgets = []
            for child in w.winfo_children():
                child.destroy()
            bg, fg, gold, green = "#101b25", "#dce8ee", "#e2bb86", "#81cdb0"
            en = self.english
            def cell(text, row, col, color=fg, span=1, bold=False, align="w", wrap=0, action=None):
                item = tk.Label(w, text=text, bg=bg, fg=color, justify="left",
                         font=(family, font_size, "bold" if bold else "normal"),
                         wraplength=wrap, anchor=align)
                item.grid(row=row, column=col, columnspan=span, sticky="ew", padx=5, pady=1)
                if action:
                    item.configure(cursor="hand2")
                    item.bind("<Button-1>", action)
                return item
            def copy_part(parent, text, value, bold=False):
                # Intrinsic-width label with its adjacent vector icon (3 px gap).
                group = tk.Frame(parent, bg=bg)
                group.pack(side="left", anchor="w")
                action = lambda event: self._copy_system(value, event)
                item = tk.Label(group, text=text, bg=bg, fg=green, anchor="w",
                                font=(family, font_size, "bold" if bold else "normal"),
                                cursor="hand2", padx=0, pady=0)
                item.pack(side="left")
                item.bind("<Button-1>", action)
                size = max(11, round(font_size * 1.35))
                icon = tk.Canvas(group, width=size, height=size, bg=bg,
                                 highlightthickness=0, bd=0, cursor="hand2")
                icon.pack(side="left", padx=(3, 0))
                if copied and self.copied_value == value:
                    icon.create_line(size*.15, size*.52, size*.40, size*.78,
                                     size*.88, size*.20, fill=green, width=2)
                else:
                    icon.create_rectangle(size*.12, size*.10, size*.68, size*.68,
                                          outline=green, width=1)
                    icon.create_rectangle(size*.34, size*.32, size*.90, size*.90,
                                          outline=green, fill=bg, width=1)
                icon.bind("<Button-1>", action)
                self.copy_widgets.extend(((item, value), (icon, value)))
            def copy_row(row):
                line = tk.Frame(w, bg=bg)
                line.grid(row=row, column=0, columnspan=5, sticky="w", padx=5, pady=1)
                return line
            def plain_part(parent, text, color=fg):
                tk.Label(parent, text=text, bg=bg, fg=color, padx=0, pady=0,
                         font=(family, font_size)).pack(side="left")
            source_label = {"personal": (" · PERSONAL" if en else " · ЛИЧНАЯ"), "fleet": (" · FLEET" if en else " · ШТАБ"), "server": (" · SERVER" if en else " · СЕРВЕР")}.get(self.source, "")
            cell("BSGW // COLONIZATION" + source_label, 0, 0, gold, 4, True)
            control = ("[+]" if self.collapsed else "[−]")
            cell(control, 0, 4, green, bold=True, align="e", action=self._click_toggle)
            cell((site["name"] if site else
                  ("Waiting for depot data" if en else "Ожидаем данные стройки")),
                 1, 0, gold, 5, True, wrap=min(620, width - 80))
            info = copy_row(2)
            copy_part(info, target[0], target[0])
            plain_part(info, "  ·  ")
            copy_part(info, "ID: " + target[1], target[1])
            if site:
                plain_part(info, "  ·  " + age_text(site["observed"], en))
            if site:
                required = sum(q[0] for q in site["rows"].values())
                provided = sum(q[1] for q in site["rows"].values())
                percent = int(provided * 100 / required) if required else 0
                total = sum(v for _, v in rows)
                summary = (f"{percent}% · Remaining {total:,} t" if en else
                           f"{percent}% · Осталось {total:,} т").replace(",", " ")
                if site["status"] == "completed":
                    summary = "Construction complete" if en else "Стройка завершена"
                elif site["status"] == "failed":
                    summary = "Construction failed" if en else "Стройка отменена"
                cell(summary, 3, 0, gold, 5, True)
            cargo = f"{aboard if aboard is not None else chr(8212)}/{cargo_capacity if cargo_capacity is not None else chr(8212)}"
            cargo_line = ("Hold " if en else "Трюм ") + cargo + (" t" if en else " т")
            if aboard is not None and cargo_capacity is not None and aboard <= cargo_capacity:
                cargo_line += (" · free " if en else " · свободно ") + str(cargo_capacity - aboard)
            if trips is not None and site and site["status"] == "active":
                cargo_line += (" · min. extra trips " if en else " · доп. рейсов ≥ ") + str(trips)
            cell(cargo_line, 4, 0, green, 5, True)
            if not self.collapsed and site and site["status"] == "active":
                missing=sum(v["buy"] for v in cooperative.values())
                text=("To buy ~ " if en else "Докупить ≈ ")+str(missing)+(" t" if en else " т")
                if self.source=="server":
                    text+=(" · live cargo" if en else " · свежие грузы") if shared_ready else (" · shared cargo unavailable" if en else " · общий груз недоступен")
                cell(text,5,0,fg,5)
            if self.source=="server":
                status=("Fresh reports: " if en else "Свежие отчёты: ")+str(fresh_count if fresh_count is not None else "—")
                if participant_count is not None:
                    status+="/"+str(participant_count)
                cell(status,6,0,green if fresh_count else fg,5)
            if subset and not self.collapsed:
                headings = ("Commodity", "Left t", "In transit", "Buy") if en else (
                            "Товар", "Осталось", "Везут", "Докупить")
                for col, heading,span in zip((0,1,2,4),headings,(1,1,2,1)):
                    cell(heading, 7, col, gold, span, bold=True)
                index = 8
                for group, entries in subset:
                    if group:
                        system, station, _ = group
                        line = copy_row(index)
                        plain_part(line, ("🔒 " if any(e[2] and e[2].get("locked") for e in entries) else "")+station + " · ", gold)
                        copy_part(line, system, system, True)
                        plain_part(line, "  ·  " + distance_text(entries[0][2], en))
                    else:
                        cell("No fresh offers" if en else "Нет свежих предложений", index, 0, gold, 5, True)
                    index += 1
                    for key, need, offer in entries:
                        cell(label(key, en), index, 0, wrap=min(210, width // 4))
                        cell(f"{need:,}".replace(",", " "), index, 1, gold, align="e")
                        item=cooperative[key]
                        expanded=self.carrier_detail==key
                        total,carrier_lines,carrier_page,carrier_pages,carrier_count=hud_carrier_page(item,en,self.carrier_page if expanded else None)
                        cell(str(total) if total else "—",index,2,green if total else fg,2,align="e")
                        cell(str(item["buy"]),index,4,gold,bold=True,align="e")
                        index += 1
                        if offer:
                            text=("Stock " if en else "Запас ")+f"{offer['volume']:,}".replace(","," ")+(" t" if en else " т")+" · "+offer["source"]+" "+age_text(offer["observed"],en)
                            cell(text,index,0,fg,5)
                            index+=1
                        elif key in supplier_locks:
                            lock=supplier_locks[key]
                            cell("🔒 "+lock["station"]+" · "+lock["system"]+(" · no fresh offer" if en else " · нет свежего предложения"),index,0,gold,5,wrap=min(500,width-80))
                            index+=1
                        for text in carrier_lines:
                            cell(text,index,0,green,5,wrap=max(100,min(380,width-80)))
                            index+=1
                        if carrier_pages>1:
                            if expanded:
                                cell(("Names " if en else "Имена ")+str(carrier_page+1)+"/"+str(carrier_pages)+" [▶]",
                                     index,0,green,3,action=lambda event,k=key,p=(carrier_page+1)%carrier_pages:self._click_carriers(k,p,event))
                                cell("[Close]" if en else "[Свернуть]",index,3,green,2,
                                     action=lambda event,k=key:self._click_carriers(k,None,event))
                            else:
                                cell(("[+"+str(carrier_count-2)+" more]" if en else "[ещё +"+str(carrier_count-2)+"]"),
                                     index,0,green,5,action=lambda event,k=key:self._click_carriers(k,1,event))
                            index+=1
                footer = f"Page {page + 1}/{page_count}" if en else f"Стр. {page + 1}/{page_count}"
                sort_text = ({"near":"Distance ↑","far":"Distance ↓","name":"Name A–Z"} if en else {"near":"Ближе ↑","far":"Дальше ↓","name":"По названию"})[self.supplier_sort]
                cell("["+sort_text+"]", index, 0, green, 5, True, action=self._click_sort)
                index += 1
                if page_count > 1:
                    cell("[◀]", index, 0, green, bold=True, action=lambda event: self._click_page(-1, event))
                    cell(footer, index, 1, fg, 3, align="center")
                    cell("[▶]", index, 4, green, bold=True, align="e", action=lambda event: self._click_page(1, event))
                else:
                    cell(footer, index, 0, fg, 5)
            hint = ("Copied" if en else "Скопировано") if copied else ((("HUD active · " if en else "HUD активен · ") if self.interactive else "") + self.hotkey_names[0] + (" mouse · " if en else " мышь · ") + self.hotkey_names[1] + (" collapse" if en else " свернуть"))
            if self.settings_mode and not copied:
                hint = "Copy system / MarketID" if en else "Копирование в настройки EDMC"
            cell(hint, index+1 if subset and not self.collapsed else 7, 0, green if copied or self.interactive or self.settings_mode else fg, 5)
            w.update_idletasks()
            self.drawn = display
        self.phase = "native_style"
        hwnd = self.game.apply(w, self.interactive or self.settings_mode)
        if w.state() == "withdrawn":
            self.phase = "tk_show"
            w.deiconify()
            self.phase = "native_style"
            hwnd = self.game.apply(w, self.interactive or self.settings_mode)
        left = x + min(self.offset[0], max(0, width - w.winfo_reqwidth()))
        top = y + min(self.offset[1], max(0, height - w.winfo_reqheight()))
        self.phase = "native_position"
        self.game.position(hwnd, left, top)
        if self.settings_mode:
            self._settings_click()
        self.status = "visible" if site else "waiting_data"
        self.last_game_status = self.status
        if not self.last_error.startswith("clipboard:"):
            self.last_error = ""
