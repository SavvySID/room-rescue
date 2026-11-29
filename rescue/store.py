"""Authoritative, local campus records and the operator's durable stop switch."""
import json
import re
import sqlite3
import unicodedata
from contextlib import contextmanager, closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path


SCENARIOS = ("lift", "normal", "no_route", "release", "contended", "lost_ack", "delayed")
MAX_ATTENDANCE = 999
MAX_NOTICE = 2000
SOURCE_KEY_PATTERN = r"[A-Za-z0-9._:-]{1,128}"
ROOMS = (
    ("LND", "Linden Lecture Hall", 48, "North entrance via North Lift", "North Lift", 35),
    ("CDR", "Cedar Studio", 36, "Level entrance from East Walk", None, 70),
    ("MPL", "Maple Seminar Room", 64, "Step-free south courtyard ramp", None, 110),
)


class PolicyError(ValueError):
    """The portal rejected a booking or operator command."""


class SourceKeyConflict(PolicyError):
    """An existing delivery key was reused for different input."""


def _validate_notice(text):
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_NOTICE:
        raise PolicyError(f"Notice must contain 1 to {MAX_NOTICE} characters.")


def _asset_words(value):
    # Pad whole words so North Lift cannot match a different asset such as North Liftway.
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold())
    return " " + " ".join(words) + " "


_NORTH_LIFT = re.compile(
    r"\b(?:north (?:entrance )?(?:lift|elevator)|(?:lift|elevator) at (?:the )?north entrance)\b"
)
_ACCESS_REFERENCE = re.compile(
    r"\b(?:lifts?|elevators?|stairlifts?|ramps?|entrances?|routes?|paths?|walkways?|"
    r"passages?|corridors?|step free|(?:wheelchair|disabled|accessible) (?:access|entry|way in)|"
    r"access (?:is |remains )?(?:unavailable|blocked|restricted|uncertain|unknown)|east walk|south courtyard)\b"
)
_OTHER_LIFT = re.compile(
    r"\b(?:south|east|west) (?:and|or) (?:the )?@|@ (?:and|or) (?:the )?(?:south|east|west|other|another)\b"
)


def bulletin_route_restriction(notice, dependency=None):
    """A bulletin may restrict access; it can never certify a route."""
    words = _asset_words(notice)
    remaining, named = _NORTH_LIFT.subn("@", words)
    # Check unrecognized references even when the same bulletin also names a known asset.
    if _ACCESS_REFERENCE.search(remaining) or _OTHER_LIFT.search(remaining):
        return "The bulletin contains an unresolved access-route reference. A coordinator must verify the affected route."
    if dependency and ((named and dependency == "North Lift") or _asset_words(dependency) in words):
        return f"The bulletin names {dependency}. This route needs an independent all-clear for that asset."
    return None


def eligibility(event: dict, room: dict) -> str | None:
    if not event["closure_verified"]:
        return "No active facilities closure is verified for this occurrence."
    if room["id"] == event["original_room"] or not room["available"]:
        return "Room is unavailable for the event interval."
    if room["capacity"] < event["capacity_required"]:
        return f'Room seats {room["capacity"]}; attendance is {event["capacity_required"]}.'
    if not set(event["equipment"]).issubset(room["equipment"]):
        return "Required equipment is missing."
    if event["requires_step_free"]:
        if not room["step_free"] or not room["route_verified"]:
            return "No verified step-free route covers the event interval."
        dependency = room["route_dependency"]
        if dependency and dependency == event["failed_lift"]:
            return f"The only verified step-free route uses {dependency}, which is out of service."
        return bulletin_route_restriction(event.get("notice", ""), dependency)
    return None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS control(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), armed INTEGER NOT NULL, epoch INTEGER NOT NULL);
INSERT OR IGNORE INTO control VALUES(1,1,1);
CREATE TABLE IF NOT EXISTS incident(
    id INTEGER PRIMARY KEY, scenario TEXT NOT NULL, notice TEXT NOT NULL,
    event_name TEXT NOT NULL DEFAULT 'Design Workshop',
    start TEXT NOT NULL, end TEXT NOT NULL, attendance INTEGER NOT NULL CHECK(attendance>0),
    original_room TEXT NOT NULL DEFAULT 'ORC', room TEXT NOT NULL DEFAULT 'ORC',
    closure_verified INTEGER NOT NULL, failed_lift TEXT,
    version INTEGER NOT NULL DEFAULT 1, claimed_version INTEGER, claim_epoch INTEGER,
    status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS source_requests(
    source_key TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
    incident_id INTEGER NOT NULL UNIQUE REFERENCES incident);
CREATE TABLE IF NOT EXISTS staged_event(incident_id INTEGER PRIMARY KEY REFERENCES incident);
CREATE TABLE IF NOT EXISTS candidate(
    incident_id INTEGER NOT NULL REFERENCES incident, id TEXT NOT NULL, name TEXT NOT NULL,
    capacity INTEGER NOT NULL, equipment TEXT NOT NULL, step_free INTEGER NOT NULL,
    route TEXT NOT NULL, route_dependency TEXT, valid_from TEXT, valid_until TEXT,
    distance INTEGER NOT NULL, PRIMARY KEY(incident_id,id));
CREATE TABLE IF NOT EXISTS occupancy(
    room_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, source TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS occupied_slot ON occupancy(room_id,start,end);
CREATE TABLE IF NOT EXISTS receipt(
    incident_id INTEGER PRIMARY KEY REFERENCES incident, id TEXT UNIQUE NOT NULL,
    room_id TEXT NOT NULL, room_name TEXT NOT NULL, route TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
    seq INTEGER PRIMARY KEY, at TEXT NOT NULL, incident_id INTEGER REFERENCES incident,
    step TEXT NOT NULL, detail TEXT NOT NULL);
"""


class Store:
    """One SQLite connection per short transaction. Call recover once on coordinator startup."""

    def __init__(self, path, *, timeout=5):
        self.path = Path(path)
        self.timeout = timeout
        self.stop_pending = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)
            with db:
                db.execute("BEGIN IMMEDIATE")
                if "event_name" not in {row[1] for row in db.execute("PRAGMA table_info(incident)")}:
                    db.execute("ALTER TABLE incident ADD COLUMN event_name TEXT NOT NULL DEFAULT 'Design Workshop'")

    @contextmanager
    def _db(self, *, write=False, timeout=None):
        with closing(sqlite3.connect(self.path, timeout=self.timeout if timeout is None else timeout)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    @staticmethod
    def _audit(db, incident_id, step, detail):
        db.execute("INSERT INTO audit(at,incident_id,step,detail) VALUES(?,?,?,?)",
                   (datetime.now(UTC).isoformat(timespec="milliseconds"), incident_id, step,
                    json.dumps(detail, ensure_ascii=False)))

    def log(self, incident_id, step, detail, *, timeout=None):
        with self._db(write=True, timeout=timeout) as db:
            self._audit(db, incident_id, step, detail)

    def log_rejected_notice(self, incident_id, detail):
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM staged_event WHERE incident_id=?", (incident_id,)).fetchone():
                self._audit(db, incident_id, "notice.rejected", detail)

    @staticmethod
    def _utc_time(value):
        # ISO text sorts chronologically in SQLite once every timestamp uses UTC.
        pattern = (r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
                   r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
        if isinstance(value, str) and len(value) <= 32 and re.fullmatch(pattern, value):
            try:
                return datetime.fromisoformat(value).astimezone(UTC).isoformat()
            except (OverflowError, ValueError):
                pass
        raise PolicyError("Provide start and end as ISO dates and times with Z or a numeric UTC offset.")

    def create_incident(self, notice=None, scenario="lift", attendance=30, source_key=None, staged=False,
                        *, event_name="Design Workshop", start=None, end=None):
        if scenario not in SCENARIOS:
            raise PolicyError("Unknown sandbox scenario.")
        if type(attendance) is not int or not 1 <= attendance <= MAX_ATTENDANCE:
            raise PolicyError(f"Attendance must be a whole number from 1 to {MAX_ATTENDANCE}.")
        if type(staged) is not bool or (staged and notice is not None):
            raise PolicyError("Stage the campus record before supplying a notice.")
        if not staged and (event_name != "Design Workshop" or start is not None or end is not None):
            raise PolicyError("Only staged events accept a custom name or interval.")
        if not isinstance(event_name, str) or not event_name.isprintable() or len(event_name) > 120 or not event_name.strip():
            raise PolicyError("Event name must contain 1 to 120 printable characters.")
        event_name = event_name.strip()
        if start is not None or end is not None:
            start, end = self._utc_time(start), self._utc_time(end)
            if start >= end:
                raise PolicyError("Event end must follow its start.")
        if notice is not None:
            _validate_notice(notice)
        if source_key is not None:
            if not isinstance(source_key, str) or not re.fullmatch(SOURCE_KEY_PATTERN, source_key):
                raise PolicyError("Invalid incident delivery key.")
            payload = [scenario, attendance, notice]
            if staged:
                payload.append("staged")
            if event_name != "Design Workshop" or start is not None:
                payload.extend([event_name, start, end])
            payload_hash = sha256(json.dumps(payload).encode()).hexdigest()
        with self._db(write=True) as db:
            if source_key is not None:
                previous = db.execute("SELECT incident_id,payload_hash FROM source_requests WHERE source_key=?",
                                      (source_key,)).fetchone()
                if previous is not None:
                    if previous["payload_hash"] != payload_hash:
                        raise SourceKeyConflict("This request conflicts with an earlier one. Check the original event before retrying.")
                    return previous["incident_id"]
            incident_id = db.execute("SELECT COALESCE(MAX(id),0)+1 FROM incident").fetchone()[0]
            event_id = f"EVT-{incident_id:04d}"
            if start is None:
                demo_start = datetime(2026, 12, 1, 9, tzinfo=UTC) + timedelta(hours=2*(incident_id-1))
                start, end = demo_start.isoformat(), (demo_start + timedelta(hours=1)).isoformat()
            failed_lift = "North Lift" if scenario in ("lift", "no_route") else None
            closed = scenario != "release"
            if staged:
                notice = ""
            elif notice is None:
                if closed:
                    outage = " North Lift is out of service throughout the workshop." if failed_lift else ""
                    notice = f"Facilities notice for {event_id}: Orchid Hall is closed for repairs.{outage} Please relocate the Design Workshop."
                else:
                    notice = f"{event_id}: The organizer voluntarily released Orchid Hall. The Design Workshop does not need a replacement room."
            armed = db.execute("SELECT armed FROM control").fetchone()[0]
            if staged and not armed:
                raise PolicyError("Operator stop is engaged.")
            status = "awaiting_notice" if staged else ("queued" if armed else "stopped")
            db.execute("""INSERT INTO incident(id,scenario,notice,start,end,attendance,closure_verified,
                          event_name,failed_lift,status,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                       (incident_id, scenario, notice, start, end, attendance, closed, event_name, failed_lift,
                        status, "" if armed else "Operator stop is engaged."))
            if source_key is not None:
                db.execute("INSERT INTO source_requests VALUES(?,?,?)", (source_key,payload_hash,incident_id))
            if staged:
                db.execute("INSERT INTO staged_event VALUES(?)", (incident_id,))
            for room_id, name, capacity, route, dependency, distance in ROOMS:
                valid_until = start if scenario == "no_route" and not dependency else end
                db.execute("INSERT INTO candidate VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           (incident_id, room_id, name, capacity, '["projector"]', True, route,
                            dependency, start, valid_until, distance))
            self._audit(db, incident_id, "campus.staged" if staged else "notice.received",
                        {"event": event_id, "status": status})
            return incident_id

    def deliver_notice(self, incident_id, text):
        _validate_notice(text)
        with self._db(write=True) as db:
            record = db.execute("""SELECT i.status, i.notice, s.incident_id FROM incident i
                                 LEFT JOIN staged_event s ON i.id=s.incident_id WHERE i.id=?""",
                                (incident_id,)).fetchone()
            if record is None:
                raise KeyError(incident_id)
            if record["incident_id"] is None:
                raise PolicyError("This event has no staged facilities inbox.")
            if record["notice"]:
                if record["notice"] == text:
                    return incident_id
                raise SourceKeyConflict("This staged event already received a different notice.")
            armed = db.execute("SELECT armed FROM control").fetchone()[0]
            if not armed or record["status"] != "awaiting_notice":
                raise PolicyError("Delivery is stopped for this event.")
            db.execute("UPDATE incident SET notice=?, status='queued' WHERE id=?", (text,incident_id))
            self._audit(db, incident_id, "notice.received", {"event": f"EVT-{incident_id:04d}", "status": "queued"})
            return incident_id

    @staticmethod
    def _summary(db, row):
        receipt = db.execute("SELECT * FROM receipt WHERE incident_id=?", (row["id"],)).fetchone()
        return {
            "id": row["id"], "event_id": f'EVT-{row["id"]:04d}', "event": row["event_name"],
            "start": row["start"], "end": row["end"], "scenario": row["scenario"],
            "status": row["status"], "reason": row["reason"], "notice": row["notice"],
            "original_room": row["original_room"], "original_room_name": "Orchid Hall", "room": row["room"],
            "capacity_required": row["attendance"], "equipment": ["projector"],
            "requires_step_free": True, "closure_verified": bool(row["closure_verified"]),
            "failed_lift": row["failed_lift"], "receipt": dict(receipt, event_name=row["event_name"]) if receipt else None,
        }

    @staticmethod
    def _logs(rows):
        return [dict(row) | {"detail": json.loads(row["detail"])} for row in rows]

    @classmethod
    def _detail(cls, db, incident_id, *, logs):
        incident = db.execute("SELECT * FROM incident WHERE id=?", (incident_id,)).fetchone()
        if incident is None:
            raise KeyError(incident_id)
        data = cls._summary(db, incident)
        rooms = db.execute("""SELECT c.*, NOT EXISTS(
                    SELECT 1 FROM occupancy o WHERE o.room_id=c.id AND o.start < ? AND ? < o.end
                ) AS available FROM candidate c WHERE c.incident_id=? ORDER BY distance,id""",
                (data["end"], data["start"], incident_id))
        data["rooms"] = []
        for row in rooms:
            room = dict(row)
            room["equipment"] = json.loads(room["equipment"])
            room["step_free"] = bool(room["step_free"])
            room["available"] = bool(room["available"])
            room["route_verified"] = bool(room["valid_from"] and room["valid_until"]
                and room["valid_from"] <= data["start"] and room["valid_until"] >= data["end"])
            data["rooms"].append(room)
        if logs:
            data["logs"] = cls._logs(db.execute("SELECT * FROM audit WHERE incident_id=? ORDER BY seq", (incident_id,)))
        return data

    def detail(self, incident_id):
        with self._db() as db:
            return self._detail(db, incident_id, logs=True)

    def snapshot(self):
        with self._db() as db:
            armed, epoch = db.execute("SELECT armed,epoch FROM control").fetchone()
            recent = db.execute("SELECT * FROM incident ORDER BY id DESC LIMIT 60")
            logs = db.execute("SELECT * FROM (SELECT * FROM audit ORDER BY seq DESC LIMIT 100) ORDER BY seq")
            return {"armed": bool(armed), "epoch": epoch,
                    "receipt_count": db.execute("SELECT COUNT(*) FROM receipt").fetchone()[0],
                    "incidents": [self._summary(db, row) for row in recent], "logs": self._logs(logs)}

    def epoch(self):
        with self._db() as db:
            return db.execute("SELECT epoch FROM control").fetchone()[0]

    def claim(self):
        if self.stop_pending:
            return None
        with self._db(write=True) as db:
            armed, epoch = db.execute("SELECT armed,epoch FROM control").fetchone()
            row = db.execute("SELECT id FROM incident WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
            if not armed or row is None:
                return None
            incident_id = row[0]
            db.execute("UPDATE incident SET status='running',reason='',claimed_version=version,claim_epoch=? WHERE id=?",
                       (epoch, incident_id))
            self._audit(db, incident_id, "worker.claim", {"epoch": epoch})
            return incident_id, epoch

    @staticmethod
    def _authorized(db, incident_id, epoch):
        return db.execute("""SELECT 1 FROM incident,control WHERE incident.id=? AND status='running'
                     AND armed=1 AND control.epoch=? AND claim_epoch=control.epoch""",
                     (incident_id, epoch)).fetchone() is not None

    def authorized(self, incident_id, epoch):
        if self.stop_pending:
            return False
        with self._db() as db:
            return self._authorized(db, incident_id, epoch)

    def commit(self, incident_id, room_id, epoch):
        if self.stop_pending:
            raise PolicyError("Operator stop is pending.")
        with self._db(write=True) as db:
            try:
                receipt = self._book(db, incident_id, room_id, epoch)
            except PolicyError as exc:
                reason = str(exc)
                self._audit(db, incident_id, "booking.rejected", reason)
            else:
                return receipt
        raise PolicyError(reason)

    def _book(self, db, incident_id, room_id, epoch):
        data = self._detail(db, incident_id, logs=False)
        existing = data["receipt"]
        if existing and existing["room_id"] == room_id:
            return existing
        if not self._authorized(db, incident_id, epoch):
            raise PolicyError("Run is stopped or authorization is stale.")
        if existing:
            raise PolicyError("This occurrence has already moved to a different room.")
        version, expected = db.execute("SELECT version,claimed_version FROM incident WHERE id=?",
                                       (incident_id,)).fetchone()
        if data["room"] != data["original_room"] or version != expected:
            raise PolicyError("Event changed after this run was claimed.")
        room = next((r for r in data["rooms"] if r["id"] == room_id), None)
        if room is None:
            raise PolicyError("Room is outside this occurrence's inventory.")
        reason = eligibility(data, room)
        if reason:
            raise PolicyError(reason)
        if data["scenario"] == "contended":
            source = f"coordinator:{incident_id}"
            if not db.execute("SELECT 1 FROM occupancy WHERE source=?", (source,)).fetchone():
                db.execute("INSERT INTO occupancy VALUES(?,?,?,?)", (room_id,data["start"],data["end"],source))
                self._audit(db, incident_id, "portal.conflict", f"A second coordinator reserved {room['name']}.")
                raise PolicyError("Room was taken by another coordinator. Refresh availability.")
        db.execute("INSERT INTO occupancy VALUES(?,?,?,?)",
                   (room_id,data["start"],data["end"],f"rescue:{incident_id}"))
        db.execute("UPDATE incident SET room=?, version=version+1 WHERE id=?", (room_id,incident_id))
        receipt = {"incident_id": incident_id, "id": f"RR-{incident_id:05d}", "room_id": room_id, "event_name": data["event"],
                   "room_name": room["name"], "route": room["route"], "start": data["start"], "end": data["end"]}
        db.execute("""INSERT INTO receipt VALUES(:incident_id,:id,:room_id,:room_name,:route,:start,:end)""", receipt)
        self._audit(db, incident_id, "booking.committed", receipt)
        return receipt

    def finish(self, incident_id, status, reason, epoch=None):
        if status not in ("confirmed", "needs_review", "stopped"):
            raise PolicyError("Unknown terminal state.")
        with self._db(write=True) as db:
            row = db.execute("SELECT status,claim_epoch FROM incident WHERE id=?", (incident_id,)).fetchone()
            if row is None:
                raise KeyError(incident_id)
            if row["status"] != "running" or (epoch is not None and row["claim_epoch"] != epoch):
                return
            if status == "confirmed" and not db.execute("SELECT id FROM receipt WHERE incident_id=?", (incident_id,)).fetchone():
                raise PolicyError("Confirmation requires a saved receipt.")
            db.execute("UPDATE incident SET status=?,reason=? WHERE id=?", (status,reason,incident_id))
            self._audit(db, incident_id, f"run.{status}", reason)

    def stop(self, *, timeout=5):
        with self._db(write=True, timeout=timeout) as db:
            db.execute("UPDATE control SET armed=0, epoch=epoch+1 WHERE armed=1")
            active = db.execute("SELECT id FROM incident WHERE status IN ('awaiting_notice','queued','running')").fetchall()
            for row in active:
                self._audit(db, row[0], "run.stopped", "Operator stopped the run.")
            db.execute("UPDATE incident SET status='stopped',reason='Operator stopped the run.' WHERE status IN ('awaiting_notice','queued','running')")
            epoch = db.execute("SELECT epoch FROM control").fetchone()[0]
            self._audit(db, None, "operator.stop", {"epoch": epoch, "affected": len(active)})
            return epoch

    def arm(self):
        with self._db(write=True) as db:
            db.execute("UPDATE control SET armed=1, epoch=epoch+1 WHERE armed=0")
            epoch = db.execute("SELECT epoch FROM control").fetchone()[0]
            self._audit(db, None, "operator.arm", {"epoch": epoch})
            return epoch

    def recover(self):
        with self._db(write=True) as db:
            db.execute("UPDATE control SET epoch=epoch+1")
            rows = db.execute("SELECT id FROM incident WHERE status='running'").fetchall()
            for row in rows:
                self._audit(db, row[0], "worker.recovered", "Requeued for receipt reconciliation.")
            db.execute("UPDATE incident SET status='queued',claim_epoch=NULL WHERE status='running'")
