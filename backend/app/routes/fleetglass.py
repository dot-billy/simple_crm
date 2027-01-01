import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, require_role
from app.database import get_db
from app.fleetglass import Entry, Event, ET, append, project
from app.fleetglass_mail import health
from app.models import AccountType, User, UserRole

router = APIRouter(prefix="/api/fleetglass", tags=["Fleetglass"])
managers = require_role(UserRole.ADMIN, UserRole.MANAGER)
BOT_ACTIONS = {"discovered", "researched", "qualified", "drafted", "note", "follow_up"}


def authorize(request, user, scope):
    key = getattr(request.state, "api_key", None)
    if key is None:
        if user.account_type == AccountType.HUMAN and user.role in {UserRole.ADMIN, UserRole.MANAGER}:
            return False
    elif (user.account_type == AccountType.SERVICE and key.scopes and
          set(json.loads(key.scopes)) == {scope}):
        return True
    raise HTTPException(403, "Manager session or dedicated Fleetglass service key required")


@router.post("/events")
async def record(entry: Entry, request: Request, user: User = Depends(get_current_user),
                 db: AsyncSession = Depends(get_db)):
    bot = authorize(request, user, "fleetglass:log")
    if bot and entry.kind not in BOT_ACTIONS:
        raise HTTPException(403, "Only human reviewers can record this decision")
    return await append(db, entry, user.full_name, str(user.id))


async def overview(db):
    history = (await db.scalars(select(Event))).all()
    summary, rows = project(history, datetime.now(ET).date())
    summary["gmail"] = dict(health)
    return summary, rows


@router.get("/summary")
async def summary(request: Request, user: User = Depends(get_current_user),
                  db: AsyncSession = Depends(get_db)):
    authorize(request, user, "fleetglass:summary")
    totals, _ = await overview(db)
    return totals


@router.get("/pipeline")
async def pipeline(user: User = Depends(managers), db: AsyncSession = Depends(get_db)):
    totals, rows = await overview(db)
    return {"summary": totals, "prospects": rows}
