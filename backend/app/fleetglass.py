"""Fleetglass-only prospect history. No writes to Catalyst deals or mail."""
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo
import uuid

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, model_validator
from sqlalchemy import Column, DateTime, ForeignKey, JSON, String, select
from sqlalchemy.exc import IntegrityError

from app.database import Base

ET = ZoneInfo("America/New_York")
STAGES = ("discovered", "researched", "qualified", "drafted", "contacted",
          "responded", "meeting_booked", "converted", "disqualified")
CLOSED = {"converted", "disqualified"}
PLAYBOOKS = {
    "standard": [(3, "Review first follow-up"), (7, "Review second follow-up"),
                 (14, "Decide whether to close or continue")],
    "light": [(7, "Review follow-up"), (21, "Reassess fit")],
}
TODAY_METRICS = ("discovered", "researched", "drafted", "contacted",
                 "responded", "meeting_booked", "converted", "disqualified")


class Prospect(Base):
    __tablename__ = "fleetglass_prospects"
    ref = Column(String(128), primary_key=True)
    email = Column(String(320), unique=True)


class Event(Base):
    __tablename__ = "fleetglass_events"
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    dedupe = Column(String(320), unique=True, nullable=False)
    ref = Column(String(128), ForeignKey("fleetglass_prospects.ref"), nullable=False, index=True)
    actor = Column(String(255), nullable=False)
    kind = Column(String(32), nullable=False)
    data = Column(JSON, nullable=False)
    at = Column(DateTime(timezone=True), nullable=False, index=True)
    recorded = Column(DateTime(timezone=True), nullable=False,
                      default=lambda: datetime.now(timezone.utc))


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    event_id: str = Field(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")
    prospect: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,127}$")
    kind: Literal["discovered", "researched", "qualified", "drafted", "note",
                  "approved", "rejected", "meeting_booked", "converted", "disqualified",
                  "follow_up", "completed"]
    company: str | None = Field(None, min_length=1, max_length=255)
    contact: str | None = Field(None, min_length=1, max_length=255)
    email: EmailStr | None = None
    note: str = Field(min_length=1, max_length=2000)
    sources: list[HttpUrl] = Field(default_factory=list, max_length=10)
    thread_id: str | None = Field(None, pattern=r"^[a-fA-F0-9]{6,64}$")
    draft_id: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{1,192}$")
    playbook: Literal["standard", "light"] | None = None
    next_step: str | None = Field(None, min_length=1, max_length=240)
    due: date | None = None

    @model_validator(mode="after")
    def validate_fields(self):
        if self.kind == "drafted" and not (self.draft_id and self.thread_id and self.email):
            raise ValueError("Drafts need a Gmail draft ID, thread ID and recipient")
        if self.kind in {"approved", "rejected"} and not self.draft_id:
            raise ValueError("Review the current Gmail draft")
        if ((self.kind != "drafted" and self.thread_id)
                or (self.kind not in {"drafted", "approved", "rejected"} and self.draft_id)):
            raise ValueError("Only draft events can enroll a Gmail thread")
        if bool(self.due) != bool(self.next_step) or (self.kind == "follow_up" and not self.due):
            raise ValueError("Specify a follow-up action and due date together")
        if self.kind == "researched" and not self.sources:
            raise ValueError("Include a research source")
        if self.email:
            self.email = self.email.lower()
        return self


def utc(dt):
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def append(db, entry, actor, owner):
    payload = entry.model_dump(mode="json", exclude_none=True)
    key = f"user:{owner}:{entry.event_id}"

    async def replay():
        prior = await db.scalar(select(Event).where(Event.dedupe == key))
        if prior and prior.data != payload:
            raise HTTPException(409, "Event ID already used with different data")
        return prior

    prior = await replay()
    if prior:
        return {"id": prior.id, "duplicate": True}
    try:
        prospect = await db.get(Prospect, entry.prospect, with_for_update=True)
        if not prospect:
            if not entry.company or entry.kind not in {"discovered", "researched", "qualified", "drafted"}:
                raise HTTPException(422, "Start with a company and a prospecting event")
            prospect = Prospect(ref=entry.prospect, email=entry.email)
            db.add(prospect)
            await db.flush()
        elif entry.email:
            if prospect.email and prospect.email != entry.email:
                raise HTTPException(409, "Prospect has a different recipient")
            prospect.email = entry.email
        closed = await db.scalar(select(Event.id).where(
            Event.ref == entry.prospect, Event.kind.in_(CLOSED)).limit(1))
        if closed:
            prior = await replay()
            if prior:
                return {"id": prior.id, "duplicate": True}
            raise HTTPException(409, "This prospect is closed")
        if entry.kind in {"approved", "rejected"}:
            latest = await db.scalar(select(Event).where(
                Event.ref == entry.prospect,
                Event.kind.in_(["drafted", "approved", "rejected", "contacted", "disqualified", "converted"])
            ).order_by(Event.at.desc()).limit(1))
            if not latest or latest.kind != "drafted" or latest.data["draft_id"] != entry.draft_id:
                raise HTTPException(409, "No draft awaiting review")
        event = Event(dedupe=key, ref=entry.prospect, actor=actor, kind=entry.kind,
                      data=payload, at=datetime.now(timezone.utc))
        db.add(event)
        await db.commit()
        return {"id": event.id, "duplicate": False}
    except IntegrityError:
        await db.rollback()
        prior = await replay()
        if prior:
            return {"id": prior.id, "duplicate": True}
        raise HTTPException(409, "Prospect or email conflict. Reuse the original reference.")


def project(events, today):
    rows = {}
    counts = dict.fromkeys(TODAY_METRICS, 0)
    for e in sorted(events, key=lambda x: (utc(x.at), utc(x.recorded), x.id)):
        day = utc(e.at).astimezone(ET).date()
        kind, data = e.kind, e.data
        if e.ref not in rows:
            rows[e.ref] = dict(ref=e.ref, stage="discovered", timeline=[], review=None,
                               playbook="standard", steps=[], due=None, next_step=None,
                               last_touch=None, since=day, last=day)
            if day == today:
                counts["discovered"] += 1
        row = rows[e.ref]
        if day == today and kind in counts and kind != "discovered":
            counts[kind] += 1
        row.update({k: data[k] for k in ("company", "contact", "email", "playbook") if k in data})
        row["timeline"].append(dict(id=e.id, at=utc(e.at), actor=e.actor, kind=kind, **{
            k: data[k] for k in ("note", "sources", "thread_id", "draft_id", "message_id", "due", "next_step") if k in data
        }))
        row["last"] = day
        if row["stage"] in CLOSED:
            continue
        if kind in STAGES and STAGES.index(kind) > STAGES.index(row["stage"]):
            row.update(stage=kind, since=day)
        if kind == "drafted":
            row.update(review="pending", draft=data["draft_id"], thread=data["thread_id"])
        if kind in {"approved", "rejected"}:
            row["review"] = kind
        if kind in {"contacted", "responded"}:
            row["last_touch"] = day
            if data.get("thread_id") == row.get("thread"):
                row["review"] = None
            row["steps"] = ([(day + timedelta(days=n), task) for n, task in PLAYBOOKS[row["playbook"]]]
                            if kind == "contacted" else [(day, "Review reply")])
        if kind == "meeting_booked" or kind in CLOSED:
            row.update(steps=[], review=None)
        if kind == "completed" and row["steps"]:
            row["steps"].pop(0)
        if data.get("due") and kind not in CLOSED:
            row["steps"] = [(date.fromisoformat(data["due"]), data["next_step"])]
    for row in rows.values():
        if row["steps"]:
            row["due"], row["next_step"] = row["steps"][0]
        row["overdue"] = bool(row["due"] and row["due"] < today)
        row["stale"] = (row["stage"] not in CLOSED and
                        (today - (row["last_touch"] or row["since"])).days >= 7)
        row["timeline"].reverse()
    items = list(rows.values())
    summary = dict(date=today, timezone="America/New_York", today=counts, prospects=len(items),
                   pending=sum(r["review"] == "pending" for r in items),
                   overdue=sum(r["overdue"] for r in items), stale=sum(r["stale"] for r in items),
                   stages={stage: sum(r["stage"] == stage for r in items) for stage in STAGES})
    items.sort(key=lambda r: (not r["overdue"], r["review"] != "pending", r["due"] or date.max, r["ref"]))
    return summary, items
