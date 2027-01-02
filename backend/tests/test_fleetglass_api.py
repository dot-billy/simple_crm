import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("SECRET_KEY", "test-only")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite://")

from fastapi import FastAPI, Depends
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import require_scope, hash_password, verify_password
from app.database import Base, get_db
from app.models import APIKey, AccountType, User
from app.routes import fleetglass


class AuthenticationRuntimeTests(unittest.TestCase):
    def test_actual_password_hash_and_verify(self):
        secret = "synthetic-rollout-password"
        encoded = hash_password(secret)
        self.assertTrue(verify_password(secret, encoded))
        self.assertFalse(verify_password("different", encoded))


class ConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite://")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session = async_sessionmaker(self.engine, expire_on_commit=False)

        async def local_db():
            async with session() as db:
                yield db

        app = FastAPI()
        app.dependency_overrides[get_db] = local_db
        app.include_router(fleetglass.router)

        @app.post("/api/email/send")
        async def never_send(user=Depends(require_scope("email:write"))):
            raise AssertionError("Connector reached a send handler")

        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="https://example.test")
        self.password = patch("app.auth.verify_password", side_effect=lambda a, b: a == b)
        self.password.start()
        self.keys = {}
        async with session() as db:
            for name, scopes in [("writer", ["fleetglass:log"]), ("digest", ["fleetglass:summary"]),
                                 ("mixed", ["fleetglass:log", "email:write"]), ("wildcard", ["*"])]:
                user = User(full_name=name, email=name + "@agent.local",
                            account_type=AccountType.SERVICE, hashed_password="unused")
                db.add(user)
                await db.flush()
                key = name + "-test-only"
                self.keys[name] = {"X-API-Key": key}
                db.add(APIKey(user_id=user.id, key_prefix=key[:8], key_hash=key,
                              scopes=json.dumps(scopes), name=name))
            await db.commit()
        self.entry = dict(event_id="lead-1", prospect="one", kind="discovered",
                          company="Private Company", note="No mail")

    async def asyncTearDown(self):
        self.password.stop()
        await self.client.aclose()
        await self.engine.dispose()

    async def test_bot_round_trip(self):
        for duplicate in [False, True]:
            result = await self.client.post("/api/fleetglass/events", json=self.entry,
                                            headers=self.keys["writer"])
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["duplicate"], duplicate)
        digest = await self.client.get("/api/fleetglass/summary", headers=self.keys["digest"])
        self.assertEqual(digest.status_code, 200)
        self.assertEqual(digest.json()["prospects"], 1)
        self.assertNotIn("Private Company", digest.text)
        self.assertNotIn("No mail", digest.text)

    async def test_scope_boundaries(self):
        self.assertEqual((await self.client.get("/api/fleetglass/summary")).status_code, 401)
        for role in ["writer", "digest", "mixed"]:
            for method, path in [("POST", "/api/email/send"), ("GET", "/api/fleetglass/pipeline")]:
                response = await self.client.request(method, path, headers=self.keys[role])
                self.assertEqual(response.status_code, 403)
        for role in ["digest", "mixed", "wildcard"]:
            response = await self.client.post("/api/fleetglass/events", json=self.entry,
                                              headers=self.keys[role])
            self.assertEqual(response.status_code, 403)
        self.assertEqual((await self.client.get("/api/fleetglass/summary",
                         headers=self.keys["writer"])).status_code, 403)

    async def test_no_bot_review_or_invented_send(self):
        for kind, code in [("approved", 403), ("contacted", 422), ("responded", 422),
                           ("disqualified", 403), ("converted", 403)]:
            payload = self.entry | {"kind": kind}
            if kind == "approved":
                payload["draft_id"] = "r-approved"
            result = await self.client.post("/api/fleetglass/events", json=payload,
                                            headers=self.keys["writer"])
            self.assertEqual(result.status_code, code, result.text)
