"""Inspect metadata on enrolled threads only. This client has no send scope."""
import asyncio
import logging
from datetime import datetime, timezone
from email.utils import getaddresses
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.database import async_session
from app.fleetglass import Event, utc

logger = logging.getLogger(__name__)
health = {"state": "disabled", "last_success": None}
HEADERS = ["From", "To", "Cc", "Auto-Submitted", "Precedence"]


def client():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    credentials = service_account.Credentials.from_service_account_file(
        settings.FLEETGLASS_CREDENTIAL_FILE,
        scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        subject=settings.FLEETGLASS_MAILBOX,
    )
    return build("gmail", "v1", credentials=credentials, cache_discovery=False)


def fetch(service, thread):
    return service.users().threads().get(
        userId="me", id=thread, format="metadata", metadataHeaders=HEADERS
    ).execute().get("messages", [])


def evidence(messages, draft, mailbox):
    mailbox = mailbox.strip().lower()
    recipient = draft.data["email"].lower()
    if not mailbox or recipient == mailbox:
        return
    thread = draft.data["thread_id"]
    sent = False
    for msg in sorted(messages, key=lambda m: int(m["internalDate"])):
        labels = set(msg.get("labelIds", []))
        if msg.get("threadId") != thread or labels & {"DRAFT", "SPAM", "TRASH"}:
            continue
        at = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, tz=timezone.utc)
        if at < utc(draft.at):
            continue
        headers = {h["name"].lower(): h["value"] for h in msg["payload"]["headers"]}
        def addresses(*names):
            return {a.lower() for _, a in getaddresses([headers.get(k, "") for k in names])}
        if "SENT" in labels and mailbox in addresses("from") and recipient in addresses("to"):
            kind = "contacted"
            sent = True
        elif (sent and "SENT" not in labels and recipient in addresses("from")
              and mailbox in addresses("to", "cc")
              and headers.get("auto-submitted", "no").lower() == "no"
              and headers.get("precedence", "").lower() not in {"bulk", "list", "junk"}):
            kind = "responded"
        else:
            continue
        yield Event(ref=draft.ref, actor="Gmail", kind=kind, at=at,
                    dedupe=f"gmail:{msg['id']}:{draft.ref}",
                    data={"thread_id": thread, "message_id": msg["id"],
                          "note": "Verified sent message" if kind == "contacted" else "Reply in enrolled thread"})


async def reconcile(db, service):
    drafts = (await db.scalars(select(Event).where(Event.kind == "drafted").order_by(Event.at))).all()
    enrolled = {}
    for draft in drafts:
        enrolled.setdefault((draft.data["thread_id"], draft.ref),
                            SimpleNamespace(at=draft.at, data=draft.data, ref=draft.ref))
    await db.commit()
    failures = 0
    for (thread, _), draft in enrolled.items():
        try:
            messages = await asyncio.to_thread(fetch, service, thread)
            for event in evidence(messages, draft, settings.FLEETGLASS_MAILBOX):
                existing = select(Event.id).where(Event.dedupe == event.dedupe)
                if await db.scalar(existing):
                    continue
                try:
                    async with db.begin_nested():
                        db.add(event)
                        await db.flush()
                except IntegrityError:
                    if not await db.scalar(existing):
                        raise
            await db.commit()
        except Exception as exc:
            failures += 1
            logger.warning("Fleetglass thread sync failed (%s)", type(exc).__name__)
            await db.rollback()

    return failures


async def monitor_threads():
    if not settings.FLEETGLASS_MAILBOX or not settings.FLEETGLASS_CREDENTIAL_FILE:
        return
    health["state"] = "starting"
    while True:
        try:
            service = await asyncio.to_thread(client)
            async with async_session() as db:
                failures = await reconcile(db, service)
            health["state"] = "partial" if failures else "ok"
            if not failures:
                health["last_success"] = datetime.now(timezone.utc)
        except Exception as exc:
            health["state"] = "error"
            logger.error("Fleetglass Gmail unavailable (%s)", type(exc).__name__)
        await asyncio.sleep(max(60, settings.GMAIL_SYNC_INTERVAL_SECONDS))
