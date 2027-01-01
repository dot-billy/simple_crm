import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("SECRET_KEY", "test-only")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite://")

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.fleetglass import Entry, Event, ET, append, project
from app.fleetglass_mail import evidence, reconcile

MAIL = "operator@example.com"
TARGET = "owner@example.org"
DRAFT = dict(prospect="acme-owner", event_id="draft-1", kind="drafted", company="Acme",
             email=TARGET, note="Review only", thread_id="abcdef", draft_id="r-123")


def message(i, at, labels, sender=MAIL, recipient=TARGET, auto="no"):
    return dict(id=str(i), internalDate=str(int(at.timestamp() * 1000)),
                threadId="abcdef", labelIds=labels, payload={"headers": [
                    {"name": "From", "value": sender}, {"name": "To", "value": recipient},
                    {"name": "Auto-Submitted", "value": auto}]})


class TestFleetglass(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite://")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.db = async_sessionmaker(self.engine, expire_on_commit=False)()

    async def asyncTearDown(self):
        await self.db.close()
        await self.engine.dispose()

    async def log(self, **changes):
        return await append(self.db, Entry(**(DRAFT | changes)), "SDR", "test-user")

    async def events(self):
        return (await self.db.scalars(select(Event))).all()

    async def test_retry_and_conflict(self):
        original = await self.log()
        self.assertEqual(await self.log(), dict(original, duplicate=True))
        with self.assertRaises(HTTPException) as caught:
            await self.log(note="different payload")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(len(await self.events()), 1)

    async def test_no_duplicate_contact(self):
        await self.log()
        with self.assertRaises(HTTPException):
            await self.log(event_id="other", prospect="duplicate", email=TARGET.upper())
        self.assertEqual(len(await self.events()), 1)

    async def test_draft_review_is_not_a_send(self):
        await self.log()
        today = datetime.now(ET).date()
        summary, rows = project(await self.events(), today)
        self.assertEqual((summary["pending"], summary["today"]["contacted"]), (1, 0))
        review = Entry(event_id="decision", prospect="acme-owner", kind="approved",
                       draft_id="r-other", note="Read it")
        with self.assertRaises(HTTPException):
            await append(self.db, review, "Reviewer", "manager")
        review.draft_id = "r-123"
        await append(self.db, review, "Reviewer", "manager")
        summary, rows = project(await self.events(), today)
        self.assertEqual((summary["pending"], rows[0]["stage"], rows[0]["last_touch"]),
                         (0, "drafted", None))

    async def test_no_forged_mail_or_missing_source(self):
        for fields in ({"kind": "contacted"}, {"kind": "responded"}, {"actor": "Gmail"},
                       {"thread_id": None}, {"email": None},
                       {"kind": "researched", "draft_id": None, "thread_id": None}):
            with self.assertRaises(ValidationError):
                Entry(**(DRAFT | fields))

    async def test_only_matching_mail_after_enrollment(self):
        now = datetime.now(timezone.utc)
        draft = SimpleNamespace(at=now, data=DRAFT, ref="acme-owner")
        later = now + timedelta(minutes=2)
        messages = [message(0, now - timedelta(days=2), ["SENT"]),
                    message(1, later, ["DRAFT"]), message(2, later, []),
                    message(3, later, ["SENT"], recipient="other@example.org"),
                    message(4, later, ["INBOX"], TARGET, MAIL),
                    message(5, later, ["SENT"]) | {"threadId": "aaaaaa"},
                    message(6, later, ["SENT"]),
                    message(7, later, ["INBOX"], TARGET, MAIL, "auto-replied"),
                    message(8, later, ["SPAM"], TARGET, MAIL),
                    message(9, later, ["INBOX"], TARGET, MAIL)]
        events = list(evidence(messages, draft, MAIL))
        self.assertEqual([(e.kind, e.data["message_id"]) for e in events],
                         [("contacted", "6"), ("responded", "9")])

    async def test_sync_replay_and_cadence(self):
        await self.log()
        later = datetime.now(timezone.utc) + timedelta(minutes=1)
        day = later.astimezone(ET).date()
        messages = [message(1, later, ["SENT"])]
        with patch.object(settings, "FLEETGLASS_MAILBOX", MAIL), patch(
                "app.fleetglass_mail.fetch", return_value=messages):
            for _ in range(2):
                self.assertEqual(await reconcile(self.db, None), 0)
            data = await self.events()
            self.assertEqual(len(data), 2)
            summary, rows = project(data, day)
            self.assertEqual(summary["today"]["contacted"], 1)
            self.assertEqual(summary["pending"], 0)
            self.assertEqual(rows[0]["due"], day + timedelta(days=3))
            future, _ = project(data, day + timedelta(days=8))
            self.assertEqual((future["stale"], future["overdue"]), (1, 1))
            messages.append(message(2, later + timedelta(seconds=1), ["INBOX"], TARGET, MAIL))
            self.assertEqual(await reconcile(self.db, None), 0)
            summary, rows = project(await self.events(), day)
            self.assertEqual(rows[0]["stage"], "responded")
            self.assertEqual(rows[0]["next_step"], "Review reply")
            self.assertNotIn(TARGET, str(summary))

    async def test_sync_failure_does_not_block_other_threads(self):
        await self.log()
        await self.log(event_id="draft-2", thread_id="deadbeef", draft_id="r-other")
        later = datetime.now(timezone.utc) + timedelta(minutes=1)
        sent = message(1, later, ["SENT"]) | {"threadId": "deadbeef"}
        with patch.object(settings, "FLEETGLASS_MAILBOX", MAIL), patch(
                "app.fleetglass_mail.fetch", side_effect=[ValueError(), [sent]]):
            self.assertEqual(await reconcile(self.db, None), 1)
        self.assertEqual(len(await self.events()), 3)
