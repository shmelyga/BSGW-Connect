"""A separate opt-in Journal lane with a bounded staging queue."""
from datetime import datetime, timezone
import hashlib
from collections import deque
import json
import os
from math import isfinite
from pathlib import Path
import queue
import re
import threading
import time
from urllib.error import HTTPError, URLError
from uuid import uuid4

from .client import JournalQueue, VERSION, _default_send
from .powerplay_journal import JournalTail
from secrets import token_hex

BASE = "https://bsgw-75.ru/api/v1/powerplay"
PUBLIC = {"Location", "FSDJump", "CarrierJump"}
POLITICS = ("StarSystem", "StarPos", "Population", "ControllingPower", "Powers", "PowerplayState",
            "PowerplayStateControlProgress", "PowerplayStateReinforcement",
            "PowerplayStateUndermining", "PowerplayConflictProgress")
ALLOWED = {
    "PowerplayCollect": ("Power", "Type", "Count"),
    "PowerplayDeliver": ("Power", "Type", "Count"),
    "PowerplayRank": ("Power", "Rank"),
    "Powerplay": ("Power", "Rank", "Merits", "TimePledged"),
    "PowerplayMerits": ("Power", "MeritsGained", "TotalMerits"),
    "MarketBuy": ("Type", "Count", "BuyPrice", "TotalCost"),
    "MarketSell": ("Type", "Count", "SellPrice", "TotalSale", "AvgPricePaid",
                   "IllegalGoods", "StolenGoods", "BlackMarket"),
    "MiningRefined": ("Type",),
    "CargoTransfer": ("Transfers",),
    "Cargo": (), "EjectCargo": ("Type", "Count"),
}
from . import operation_journal as ops
KINDS = PUBLIC | set(ALLOWED) | ops.KINDS


def id64(value):
    if type(value) is int and 0 < value < 2**64:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value) and int(value) < 2**64:
        return value
    return None


def scalar(value):
    return (type(value) in (bool, int) or type(value) is float and isfinite(value)
            or isinstance(value, str) and 1 <= len(value) <= 120)


def projection(values, fields):
    return {field: values[field] for field in fields if field in values and scalar(values[field])}


# Privacy allowlist from api/rare_identifiers.json. Never send a complete manifest.
RARE_IDS = frozenset("""
advert1 aerialedenapple aganipperush alacarakmoskinart albinoquechuamammoth alieneggs altairianskin
alyabodilysoap anduligafireworks animaleffigies anynacoffee apavietii aroucaconventualsweets
azcancriformula42 bakedgreebles baltahsinevacuumkrill bankiamphibiousleather bastsnakegin
belalansrayleather bluemilk borasetanipathogenetics buckyballbeermats burnhambiledistillate
cd75catcoffee centaurimegagin ceremonialheiketea cetiaepyornisegg cetirabbits chameleoncloth
chateaudeaegaeon cherbonesbloodcrystals chieridanimarinepaste classifiedexperimentalequipment
coquimspongiformvictuals crystallinespheres damnacarapaces deltaphoenicispalms deuringastruffles
disomacorn duradrives eleuthermals eraninpearlwhisky eshuumbrellas esusekucaviar ethgrezeteabuds
fujintea galactictravelguide geawendancedust gerasiangueuzebeer giantirukamasnails giantverrix
gilyasignatureweapons gomanyauponcoffee haidneblackbrew harmasilversearum havasupaidreamcatcher
helvetitjpearls hip10175bushmeat hip118311swarm hip41181squid hiporganophosphates
holvaduellingblades honestypills hr7221wheat indibourbon jaquesquinentianstill jaradharrepuzzlebox
jarouarice jotunmookah kachiriginleaches kamitracigars kamorinhistoricweapons karetiicouture
karsukilocusts kinagoinstruments konggaale korrokungpellets lavianbrandy leestianeviljuice
lftvoidextractcoffee livehecateseaworms ltthypersweet lyraeweed masterchefs mechucoshightea
medbstarlube mokojingbeastfeast momusbogspaniel motronaexperiencejelly mukusubiichitinos
mulachigiantfungus nanomedicines neritusberries ngadandarifireopals ngunamodernantiques
njangarisaddles noneuclidianexotanks ochoengchillies onionhead onionheada onionheadb
ophiuchiexinoartefacts orrerianviciousbrew pantaaprayersticks pavoniseargrubs personalgifts
platinumaloy rajukrustoves rapabaosnakeskins rusanioldsmokey sanumameat saxonwine shanscharisorchid
soontillrelics sothiscrystallinegold tanmarktranquiltea tarachtorspice taurichimes
terramaterbloodbores thehuttonmug thrutiscream tiegfriessynthsilk tiolcewaste2pasteunits
toxandjivirocide transgeniconionhead uszaiantreegrub utgaroarmillenialeggs uzumokulowgwings
vanayequirhinofur vegaslimweed vherculisbodyrub vidavantianlace volkhabbeedrones watersofshintara
wheemetewheatcakes witchhaulkobebeef wolf1301fesh wulpahyperboresystems wuthielokufroth
xihecompanions yasokondileaf zeesszeantglue
""".split())


def select_payload(kind, entry):
    if kind == "EjectCargo" and str(entry.get("Type")).casefold() not in RARE_IDS:
        return None
    if kind == "Cargo":
        if entry.get("Vessel") != "Ship":
            return None
        inventory = entry.get("Inventory")
        if entry.get("Count") == 0 and not inventory:
            return {"Empty": True}
        if not isinstance(inventory, list):
            return None
        counts = {}
        for item in inventory:
            if not isinstance(item, dict):
                return None
            name, count = str(item.get("Name")).casefold(), item.get("Count")
            if name in RARE_IDS:
                if type(count) is not int or count < 1:
                    return None
                counts[name] = counts.get(name, 0) + count
        if not counts or len(counts) > 64:
            return None
        return {"Inventory": [{"Name": k, "Count": v} for k, v in counts.items()]}
    if kind == "CargoTransfer":
        rows = entry.get("Transfers")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
            return None
        transfers = []
        for row in rows:
            if not isinstance(row, dict):
                return None
            transfer = projection(row, ("Type", "Count", "Direction"))
            direction = transfer.get("Direction")
            if len(transfer) != 3 or not isinstance(direction, str):
                return None
            transfer["Direction"] = direction.casefold()
            transfers.append(transfer)
        return {"Transfers": transfers}
    if kind not in PUBLIC:
        return projection(entry, ALLOWED[kind])
    result = projection(entry, (field for field in POLITICS if field not in
                                ("StarPos", "Powers", "PowerplayConflictProgress")))
    coords, powers, conflicts = (entry.get(key) for key in ("StarPos", "Powers", "PowerplayConflictProgress"))
    if isinstance(coords, list) and len(coords) == 3 and all(
            type(x) in (int, float) and -100000 <= x <= 100000 for x in coords):
        result["StarPos"] = list(coords)
    if isinstance(powers, list) and len(powers) <= 32 and all(isinstance(x, str) and scalar(x) for x in powers):
        result["Powers"] = list(powers)
    if isinstance(conflicts, list) and len(conflicts) <= 32:
        projected = [projection(row, ("Power", "ConflictProgress")) for row in conflicts if isinstance(row, dict)]
        if len(projected) == len(conflicts) and all(len(row) == 2 for row in projected):
            result["PowerplayConflictProgress"] = projected
    return result


class Capture:
    def __init__(self):
        self.version = self.build = None
        self.session = uuid4().hex
        self.seq = 0
        self.reset_context()

    def reset_context(self):
        self.system = self.market = self.wing = None

    def observe(self, entry, live, beta, cutoff):
        if not isinstance(entry, dict):
            return None
        kind = entry.get("event")
        if kind == "Fileheader":
            self.reset_context()
            self.session = uuid4().hex
            self.seq = 0
            self.version = self.build = None
            version, build = entry.get("gameversion"), entry.get("build")
            if not beta and isinstance(version, str) and re.fullmatch(r"4\.[0-9]+(?:\.[0-9]+){0,3}", version):
                stamp = entry.get("timestamp")
                if isinstance(stamp, str) and 20 <= len(stamp) <= 35:
                    header = [stamp, entry.get("part"), version, build]
                    self.session = hashlib.sha256(json.dumps(header, default=str).encode()).hexdigest()[:32]
                self.version = version
                self.build = build if isinstance(build, str) and 1 <= len(build) <= 40 else None
            return None
        if not live or beta:
            self.reset_context()
            return None
        if kind in ("LoadGame", "Shutdown", "Died", "JoinACrew"):
            self.reset_context()
        if kind in PUBLIC:
            self.system = id64(entry.get("SystemAddress"))
            self.market = None
        if kind == "Docked" or (kind == "Location" and entry.get("Docked") is True):
            self.market = id64(entry.get("MarketID"))
            self.system = id64(entry.get("SystemAddress")) or self.system
        if kind in ("Undocked", "StartJump", "SupercruiseEntry"):
            self.market = None
        if kind=="StartJump" and entry.get("JumpType")!="Supercruise":
            self.system=None
        if kind in ("WingJoin","WingLeave"):
            self.wing = kind=="WingJoin"
        if kind not in KINDS or not self.version:
            return None
        self.seq += 1
        stamp = entry.get("timestamp")
        try:
            if not isinstance(stamp, str) or not stamp.endswith("Z"):
                return None
            if int(datetime.fromisoformat(stamp[:-1] + "+00:00").timestamp()) < cutoff:
                return None
        except (ValueError, OverflowError):
            return None
        if kind in PUBLIC and not self.system:
            return None
        if kind in ops.KINDS:
            reported = id64(entry.get("SystemAddress"))
            if "SystemAddress" in entry and (not reported or self.system and reported != self.system):
                return None
            if kind==ops.FSS and (not reported or reported!=self.system):
                return None
            system = reported or self.system
            market = id64(entry.get("MarketID"))
            if kind in ops.DOCK and (not market or not system):
                return None
            payload = ops.project(kind,entry,self.wing)
        else:
            system=self.system
            market=id64(entry.get("MarketID")) or self.market
            payload = select_payload(kind, entry)
        if payload is None:
            return None
        if kind in ("PowerplayCollect", "PowerplayDeliver"):
            market = self.market if self.system else None
        context = {}
        if system:
            context["systemAddress"] = system
        if kind not in PUBLIC and market:
            context["marketId"] = market
        identity = hashlib.sha256(f"{self.session}:{self.seq}".encode()).hexdigest()[:32]
        return {"id": identity, "sessionId": self.session, "seq": self.seq, "kind": kind, "observedAt": stamp,
                "galaxy": "live", "gameVersion": self.version, "gameBuild": self.build,
                "context": context, "payload": payload}


class Lane:
    def __init__(self, path, installation, *, journal_send=None, consent_send=None, revoke_send=None, operation_get=None, source_required=False):
        self.installation = installation
        self.source_required=source_required
        self.pending_source=None
        self.retired_sources=deque()
        self.has_source_path=False
        self.field_path=Path(path).with_suffix('.field.json')
        try:
            self.field=json.loads(self.field_path.read_text())
            if not isinstance(self.field,dict):raise ValueError()
        except (OSError,ValueError):
            self.field={}
        self.field.setdefault('pending',[])
        self.field.setdefault('checkpoints',{})
        self.tail=JournalTail(installation,self.field['checkpoints'])
        self.operation=None
        self.surface_supported=False
        self.next_operation=0
        self.revoke_send=revoke_send or self._revoke_cap
        self.operation_get=operation_get or self._get_operation
        self.consent_path = Path(path).with_suffix(".revocations.json")
        self.revocations = self._read_revocations()
        self.token_for_revocation = {}
        self.next_revocation = 0.0
        self.capture = Capture()
        self.staged = queue.Queue(maxsize=64)
        self.control = threading.Lock()
        self.network = threading.Lock()
        self.stop_event = threading.Event()
        self.epoch = 0
        self.cutoff = 0
        self.consent_token = ""
        self.enabled = False
        self.paused = False
        self.error = ""
        self.next_consent = 0.0
        self.journal_send = journal_send or self._post_journal
        self.consent_send = consent_send or (lambda data, token: _default_send(data, token, endpoint=BASE + "/consent"))
        self.journal = JournalQueue(Path(path), send=self._send, events=KINDS | {"SurfaceEvidence"}, snapshots=(), bind_token=True)
        self.worker = threading.Thread(target=self._stage, daemon=True, name="BSGW PowerPlay staging")
        self.worker.start()

    def _field_save(self):
        temporary=self.field_path.with_suffix('.tmp')
        with open(temporary,'w',encoding='utf-8') as file:
            try:os.chmod(temporary,0o600)
            except OSError:pass
            json.dump(self.field,file,sort_keys=True)
            file.flush();os.fsync(file.fileno())
        temporary.replace(self.field_path)

    @staticmethod
    def _revoke_cap(data):
        return _default_send(data,'',endpoint=BASE+'/consent/revoke')

    @staticmethod
    def _get_operation(token):
        import requests
        try:
            response=requests.get(BASE+'/operations/active',timeout=8,verify=True,allow_redirects=False,
                headers={'Authorization':'Bearer '+token,'User-Agent':f'BSGW-Connect/{VERSION}'})
            if response.status_code!=200:raise OSError('Operation API unavailable')
            payload=response.json()
            if payload.get('schemaVersion')!=1 or not isinstance(payload.get('data'),dict):
                raise ValueError('Invalid operation response')
            return payload['data']
        except requests.exceptions.RequestException as error:
            raise OSError('Operation API unavailable') from error

    def _tag(self, record):
        if record["kind"]=="SurfaceEvidence":return record
        operation=self.operation
        if not operation or not operation.get('operationId') or not operation.get('definition'):return record
        definition=operation['definition'];payload=record['payload'];context=record['context'];kind=record['kind']
        if kind=="MiningRefined" and definition.get("toolId")=="mining":return record
        def symbol(value):return ''.join(c for c in str(value).casefold() if c.isalnum())
        if not payload.get('Type') or not definition.get('commodityId'):
            return record
        if not context.get('systemAddress' if kind == 'MiningRefined' else 'marketId'):
            return record
        match=(symbol(payload.get('Type'))==symbol(definition.get('commodityId')) and
               ((kind=='MarketBuy' and context.get('marketId')==definition.get('producerMarketId')) or
                (kind=='MarketSell' and context.get('marketId')==definition.get('marketId')) or
                (kind=='MiningRefined' and context.get('systemAddress')==definition.get('originSystemAddress'))))
        if match:record={**record,'context':{**context,'operationId':operation['operationId']}}
        return record

    def source_hint(self,path,live,version,build,system=None,market=None):
        previous=self.pending_source
        if previous and previous[0]!=path and previous[0] and previous[1]:
            if len(self.retired_sources)>=8:
                self.error='Очередь файлов Journal заполнена'
                return
            self.retired_sources.append(previous)
        same=previous and previous[0]==path and previous[2:4]==(version,build)
        live=bool(live) or bool(same and previous[1])
        self.has_source_path=bool(path)
        self.pending_source=(path,live,version,build,id64(system),id64(market))

    def _read_revocations(self):
        try:
            with self.consent_path.open(encoding="utf-8") as file:
                data = json.loads(file.read(16384))
            if isinstance(data, list):
                return {item for item in data if isinstance(item, str) and re.fullmatch(r"[a-f0-9]{64}", item)}
        except (OSError, ValueError):
            pass
        return set()

    def _save_revocations(self):
        temporary = self.consent_path.with_suffix(".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as file:
                json.dump(sorted(self.revocations), file)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(self.consent_path)
        except OSError:
            self.error = "Не удалось сохранить ожидающий отзыв PowerPlay"

    def _revocation(self):
        if self.field['pending']:self.next_revocation=time.monotonic()+30
        for pending in list(self.field['pending']):
            try:
                with self.network:self.revoke_send({'revocationToken':pending['token']})
            except (OSError,ValueError):
                self.error='Отзыв согласия PowerPlay ожидает подтверждения'
                return
            with self.control:
                if pending in self.field['pending']:self.field['pending'].remove(pending)
                if self.consent_token and bound_key(self.consent_token) == pending['owner']:
                    self.consent_token = ""
                self.revocations.discard(pending['owner'])
                self.token_for_revocation.pop(pending['owner'],None)
                self._field_save();self._save_revocations()
        with self.control:
            if time.monotonic() < self.next_revocation:
                return
            candidates = [(digest, self.token_for_revocation[digest]) for digest in sorted(self.revocations)
                          if digest in self.token_for_revocation]
            if not candidates:
                return
            self.next_revocation = time.monotonic() + 30
        for digest, token in candidates:
            with self.network:
                try:
                    self.consent_send({"installationId": self.installation, "enabled": False}, token)
                except (OSError, ValueError):
                    self.error = "Отзыв согласия PowerPlay ожидает подтверждения"
                    continue
                with self.control:
                    self.revocations.discard(digest)
                    self.token_for_revocation.pop(digest, None)
                    if self.consent_token == token:
                        self.consent_token = ""
                    self._save_revocations()
                    self.error = "" if not self.revocations else "Ожидает отзыва PowerPlay для другого ключа"

    @staticmethod
    def _post_journal(body, token):
        try:
            import requests
            response = requests.post(BASE + "/journal", json=body, timeout=8, verify=True, allow_redirects=False,
                                     headers={"Authorization": "Bearer " + token,
                                              "User-Agent": f"BSGW-Connect/{VERSION} (EDMC plugin)"})
        except ImportError as exc:
            raise URLError("EDMC requests dependency unavailable") from exc
        except requests.exceptions.RequestException as exc:
            raise URLError(exc) from exc
        if not response.ok or response.is_redirect:
            raise HTTPError(BASE + "/journal", response.status_code, "PowerPlay API rejected request", response.headers, None)
        data = response.json()
        expected = [r["id"] for r in body["events"]]
        acks = data.get("data", {}).get("acks", []) if isinstance(data, dict) else []
        if (not isinstance(acks,list) or len(acks)!=len(expected) or
                any(not isinstance(ack,dict) or ack.get("id")!=uid or ack.get("status") not in
                    ("accepted","duplicate","late","conflict","rejected") for uid,ack in zip(expected,acks))):
            raise ValueError("Invalid PowerPlay acknowledgment")
        return next((a["status"] for a in acks if a["status"] in ("conflict","rejected")),acks[0]["status"])

    def _send(self, packet, token):
        with self.network:
            with self.control:
                if not self.enabled or self.paused or token != self.journal.token or bound_key(token) in self.revocations:
                    return False
                needs_consent = self.consent_token != token
            if needs_consent:
                return False
            record = dict(packet["event"]["record"])
            evidence = record.pop("_surface",None)
            signals = record.pop("_signals",[]) if record["kind"]==ops.FSS else []
            if record["kind"]=="SurfaceEvidence":
                return _default_send(evidence,token,endpoint=BASE+"/rhino/evidence")
            status = self.journal_send({"schemaVersion": 1, "batchId": record["id"],
                                        "installationId": self.installation, "events": [record,*signals]}, token)
            if evidence and status in ("accepted","duplicate"):
                with self.control:
                    if token!=self.consent_token or self.paused or not self.enabled:return False
                return _default_send(evidence,token,endpoint=BASE+"/rhino/evidence")
            if status in ("conflict", "rejected"):
                self.error = "Сервер отклонил наблюдение"
            return True

    def configure(self, enabled, token, paused=False):
        with self.control:
            was_enabled, prior_token = self.enabled, self.journal.token
            prior_paused=self.paused
            if prior_token!=token or paused or not enabled:
                self.reset_surface()
            owner=bound_key(token)
            # A user may opt out while the lane is unavailable. On restart
            # retire the saved grant even if this process never enabled it.
            if (not enabled and self.field.get('grant')) or (was_enabled and token!=prior_token):
                grant=self.field.pop('grant',None)
                if grant and grant not in self.field['pending']:self.field['pending'].append(grant)
                self._field_save()
            if self.field.get('owner')!=owner:
                grant=self.field.pop('grant',None)
                if grant and grant not in self.field['pending']:self.field['pending'].append(grant)
                self.field.update(owner=owner,checkpoints={},cutoff=int(datetime.now(timezone.utc).timestamp()))
                self.tail.checkpoints=self.field['checkpoints'];self.tail.skip_existing=True
                self.retired_sources.clear();self.pending_source=None;self.has_source_path=False
                self.operation=None;self.next_operation=0;self.surface_supported=False
                self._field_save()
            self.enabled, self.paused = bool(enabled and token), bool(paused)
            if was_enabled != self.enabled or prior_token != token:
                # An acknowledgement belongs to one opt-in, not to the key forever.
                self.consent_token = ""
                self.epoch += 1
                self.cutoff = self.field.get("cutoff",int(datetime.now(timezone.utc).timestamp()))
                self.capture.reset_context()
                self.next_consent = 0
            if was_enabled and prior_token and (not self.enabled or token != prior_token):
                digest = bound_key(prior_token)
                self.revocations.add(digest)
                self.token_for_revocation[digest] = prior_token
                self.next_revocation = 0
                self._save_revocations()
            if token and bound_key(token) in self.revocations:
                self.token_for_revocation[bound_key(token)] = token
                self.error = "Отзыв согласия PowerPlay ожидает подтверждения"
            if not was_enabled and self.enabled and not self.field.get('grant'):
                self.field['cutoff']=int(datetime.now(timezone.utc).timestamp())
                self.cutoff=self.field['cutoff'];self.tail.skip_existing=True
                self._field_save()
            if prior_paused and not self.paused:
                self.tail.skip_existing=True;self.retired_sources.clear();self.pending_source=None;self.has_source_path=False
            if prior_token and prior_token!=token:self.journal.configure(enabled=False,token='')
            self.journal.configure(enabled=self.enabled, token=token, paused=self.paused)

    def journal_entry(self, entry, live, beta):
        if not self.control.acquire(blocking=False):
            self.error = "Обработчик PowerPlay занят"
            return
        try:
            if self.paused or self.has_source_path:
                return
            if self.source_required:
                self.error='Источник Journal недоступен; наблюдение не отправлено'
                return
            record = self.capture.observe(entry, live, beta, self.cutoff)
            if not self.enabled or record is None or self.consent_token != self.journal.token or not self.consent_token:
                return
            try:
                self.staged.put_nowait((self.epoch, record))
            except queue.Full:
                self.error = "Очередь PowerPlay заполнена"
        finally:
            self.control.release()

    def _stage(self):
        while not self.stop_event.is_set():
            if time.monotonic()>=self.next_revocation:
                self._revocation()
            with self.control:
                token = self.journal.token if self.enabled and not self.paused else ""
                if token and (bound_key(token) in self.revocations or self.field['pending']):
                    token = ""
                epoch = self.epoch
            if token and token != self.consent_token and time.monotonic() >= self.next_consent:
                with self.network:
                    try:
                        with self.control:
                            if (epoch != self.epoch or not self.enabled or self.paused
                                    or token != self.journal.token or self.field['pending']
                                    or bound_key(token) in self.revocations):
                                continue
                            self.next_consent = time.monotonic() + 60
                            grant = self.field.get('grant')
                            if not grant:
                                grant = {'owner': bound_key(token), 'token': token_hex(32)}
                                self.field['grant'] = grant
                                self._field_save()
                        self.consent_send({"installationId": self.installation, "enabled": True,
                                           "revocationToken": grant['token']}, token)
                    except (OSError, ValueError):
                        with self.control:
                            if epoch == self.epoch:
                                self.error = "Согласие PowerPlay на сервере не подтверждено"
                    else:
                        with self.control:
                            if epoch != self.epoch:
                                continue
                            self.consent_token = token
                            self.error = ""
                            self.journal.wake.set()
            if token and token==self.consent_token and time.monotonic()>=self.next_operation:
                self.next_operation=time.monotonic()+30
                try:
                    with self.network:operation=self.operation_get(token)
                    with self.control:
                        if token==self.journal.token and epoch==self.epoch:
                            self.operation=operation
                            self.surface_supported=(operation or {}).get("rhinoEvidence")==1
                            if not self.surface_supported:
                                self.reset_surface()
                            if self.error=='Активная операция PowerPlay временно недоступна':self.error=''
                except (OSError,ValueError):
                    self.operation=None
                    self.error='Активная операция PowerPlay временно недоступна'
            if token and token==self.consent_token:
                try:
                    with self.control:
                        if epoch == self.epoch and self.enabled and not self.paused and token==self.journal.token:
                            source=self.retired_sources[0] if self.retired_sources else self.pending_source
                            if source:self.tail.hint(*source)
                            self.tail.surface.ready=self.surface_supported
                            complete=self.tail.pump(self.capture,self.cutoff,lambda record:self.journal.enqueue(
                                {'event':{'event':record['kind'],'timestamp':record['observedAt'],'record':self._tag(record)}}),self._field_save) if source else False
                            if complete and self.retired_sources:self.retired_sources.popleft()
                except (OSError,ValueError):
                    self.error='Не удалось прочитать Journal PowerPlay'
                    if self.retired_sources:self.retired_sources.popleft()
            try:
                epoch, record = self.staged.get(timeout=0.25)
            except queue.Empty:
                continue
            with self.control:
                if epoch == self.epoch and self.enabled and not self.paused:
                    self.journal.enqueue({"event": {"event": record["kind"], "timestamp": record["observedAt"],
                                                    "record": self._tag(record)}})

    def reset_surface(self):
        from .powerplay_journal import Surface
        self.tail.surface=Surface()
        self.tail.landing=ops.Landing()

    def commander(self, name, beta):
        if name and not beta and name==getattr(self,"cmdr",None):
            return
        with self.control:
            if beta or name!=getattr(self,"cmdr",None):
                self.reset_surface()
            self.cmdr=None if beta else name

    def surface_available(self):
        return bool(self.enabled and not self.paused and self.consent_token and self.tail.surface.ready
                    and self.pending_source and self.pending_source[1] and self.capture.version and not self.tail.skip_existing
                    and self.tail.surface.started is not None and not self.retired_sources)

    def draft_mark(self):
        with self.control:
            if self.surface_available():
                point=self.tail.surface.fix(datetime.now(timezone.utc).isoformat().replace("+00:00","Z"))
                if point:
                    point.update(id=uuid4().hex,kind="mark",installationId=self.installation,gameVersion=self.capture.version)
                    if self.capture.build:point.update(gameBuild=self.capture.build)
                    return self.tail.surface,point,(self.operation or {}).get("surfaceMinerals",[])

    def publish_mark(self,draft,mineral,**properties):
        surface,point,options=draft
        with self.control:
            if (surface!=self.tail.surface or not self.surface_available() or mineral not in options
                    or not surface.body or surface.body[:2]!=(point["systemAddress"],point["bodyId"])):
                return False
            evidence=dict(point,mineral=mineral,confirmed=True,publish=True)
            if "condition" in properties:
                selected=(self.operation or {}).get("definition") or {}
                if (properties.get("depositId")!=selected.get("depositId") or selected.get("commodityId")!=mineral
                        or selected.get("bodyId")!=point["bodyId"] or selected.get("originSystemAddress")!=point["systemAddress"]):
                    return False
                evidence.pop("mineral")
                evidence.update(kind="check")
            evidence.update(properties)
            record=dict(kind="SurfaceEvidence",observedAt=point["observedAt"],id=point["id"],_surface=evidence)
            return self.journal.enqueue({"event":{"event":record["kind"],"timestamp":record["observedAt"],"record":record}})

    def diagnostics(self):
        with self.control:
            digest = bound_key(self.journal.token)
            if self.revocations or self.field['pending']:
                consent = "withdrawal_pending"
            elif self.enabled and self.consent_token == self.journal.token:
                consent = "confirmed"
            elif self.enabled:
                consent = "confirmation_pending"
            else:
                consent = "disabled"
            return {"consent": consent, "pendingRevocations": max(len(self.revocations),len(self.field['pending'])),
                    "withdrawalsNeedPreviousKey": sum(key not in self.token_for_revocation and not any(p['owner']==key for p in self.field['pending'])
                                                      for key in self.revocations),
                    "uploadBlocked": bool(digest in self.revocations or self.field['pending']), "error": self.error,
                    "operation":(self.operation or {}).get("definition")}

    def stop(self):
        self.stop_event.set()
        self.worker.join(timeout=1)
        self.journal.stop()


def bound_key(token):
    return hashlib.sha256(token.encode()).hexdigest() if token else ""
