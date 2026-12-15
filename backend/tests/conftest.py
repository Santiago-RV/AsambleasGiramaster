"""
Pruebas de integración: la aplicación real en memoria contra una base de datos
propia (db_giramaster_test) y el Redis local (base 15). Zoom, Celery y el correo
se simulan, así que no se crea ninguna reunión real ni sale ningún mensaje.

Requisito: docker compose --env-file backend/.env -f docker-compose.dev.yml up -d mysql-test redis
"""
import os
from itertools import count
from pathlib import Path

from cryptography.fernet import Fernet

BACKEND = Path(__file__).resolve().parent.parent

# Debe fijarse antes de importar la aplicación: la configuración se lee al importar.
# La base es el contenedor desechable "mysql-test", nunca la de desarrollo.
TEST_DB = "db_giramaster_test"
os.environ.update(
    ENVIRONMENT="test",
    NAME_DB=TEST_DB,
    HOST_DB="127.0.0.1",
    PORT_DB="3307",
    USER_DB="pruebas",
    PASSWORD_DB="pruebas",
    REDIS_HOST="127.0.0.1",  # el del docker-compose, aunque el .env apunte a un servidor
    REDIS_DB="15",
    ENCRYPTION_MASTER_KEY=Fernet.generate_key().decode(),
    LOG_LEVEL="CRITICAL",
)
# La suite borra tablas: solo se permite contra un servidor local

import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
import redis.asyncio as redis  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import AsyncSessionLocal, Base, engine, seed_db  # noqa: E402
from app.main import app  # noqa: E402
from tests.helpers import Api, World  # noqa: E402


@pytest_asyncio.fixture(scope="session")
async def database():
    assert settings.NAME_DB == TEST_DB
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    await seed_db()  # roles y el super administrador "admin"
    async with redis.from_url(settings.REDIS_URL) as cache:
        await cache.flushdb()  # base 15, reservada para las pruebas
    yield
    await engine.dispose()


class Outbox:
    """Lo que la aplicación habría enviado fuera."""

    def __init__(self):
        self.tasks = []
        self.zoom = []
        self.emails = []


OUTBOX = Outbox()


@pytest.fixture(scope="session")
def outbox():
    return OUTBOX


@pytest.fixture(scope="session", autouse=True)
def external_services(outbox):
    from app.celery_app import celery_app
    from app.services.system_config_service import SystemConfigService
    from app.services.zoom_api_service import ZoomAPIService
    from app.utils.email_sender import EmailSender

    meeting_ids = count(80000000001)

    async def create_meeting(self, topic, **kwargs):
        number = next(meeting_ids)
        outbox.zoom.append({"id": number, "topic": topic, **kwargs})
        return {"id": number, "join_url": f"https://zoom.test/j/{number}",
                "start_url": f"https://zoom.test/s/{number}?zak=secreto"}

    async def zoom_ok(self, *args, **kwargs):
        return True

    async def get_accounts(self):
        return [{"id": 1, "name": "Cuenta de prueba", "is_configured": True}]

    async def get_credentials(self, account_id):
        return {f"ZOOM_{k}": "prueba" for k in ("SDK_KEY", "SDK_SECRET", "ACCOUNT_ID", "CLIENT_ID", "CLIENT_SECRET")}

    def send_task(name, args=None, **kwargs):
        outbox.tasks.append({"name": name, "args": args})

    async def send_email(self, *args, **kwargs):
        outbox.emails.append(kwargs or args)
        return True

    async def send_bulk(self, emails_data):
        outbox.emails.extend(emails_data)
        return {"exitosos": len(emails_data), "fallidos": 0, "detalles": []}

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ZoomAPIService, "create_meeting", create_meeting)
        for name in ("set_auto_recording", "update_meeting", "delete_meeting", "end_meeting"):
            if hasattr(ZoomAPIService, name):
                patch.setattr(ZoomAPIService, name, zoom_ok)
        patch.setattr(SystemConfigService, "get_zoom_accounts", get_accounts)
        patch.setattr(SystemConfigService, "get_zoom_account_credentials", get_credentials)
        patch.setattr(celery_app, "send_task", send_task)
        patch.setattr(EmailSender, "send_email_async", send_email)
        patch.setattr(EmailSender, "send_bulk_emails_async", send_bulk)
        yield


@pytest_asyncio.fixture(scope="session")
async def client(database):
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as http:
        yield http


@pytest_asyncio.fixture(scope="session")
async def api(client):
    return Api(client)


@pytest_asyncio.fixture(scope="module")
async def world(api):
    """Una unidad con administrador y cuatro copropietarios, nueva en cada módulo."""
    return await World.create(api)


@pytest_asyncio.fixture
async def db(database):
    async with AsyncSessionLocal() as session:
        yield session
