"""Atajos para escribir las pruebas como se usa la aplicación."""
from datetime import datetime, timedelta
from itertools import count
from uuid import uuid4

SUPER_ADMIN = ("admin", "Super@dmin.12345")  # el que siembra la aplicación
ADMIN_PASSWORD = "Admin123!"  # contraseña temporal que asigna el sistema

_days = count(1)


class User:
    def __init__(self, username, password, id=None, token=None, weight=None):
        self.username, self.password, self.id, self.token, self.weight = username, password, id, token, weight


class Api:
    def __init__(self, client):
        self.client = client

    async def call(self, method, url, user=None, expect=None, **kwargs):
        headers = dict(kwargs.pop("headers", {}))
        if user:
            headers["Authorization"] = f"Bearer {user.token}"
        response = await self.client.request(method, url, headers=headers, **kwargs)
        if expect is not None:
            expected = expect if isinstance(expect, (list, tuple)) else [expect]
            assert response.status_code in expected, (
                f"{method} {url} como {getattr(user, 'username', 'anónimo')}: "
                f"{response.status_code} {response.text[:400]}"
            )
        return response

    async def get(self, url, user=None, expect=200, **kw):
        return await self.call("GET", url, user, expect, **kw)

    async def post(self, url, user=None, expect=(200, 201, 202), **kw):
        return await self.call("POST", url, user, expect, **kw)

    async def login(self, username, password, expect=200):
        response = await self.post("/auth/login", expect=expect, data={"username": username, "password": password})
        data = response.json().get("data") or {}
        return User(username, password, token=data.get("access_token")), data


class World:
    """Una unidad residencial con su administrador y sus copropietarios."""

    def __init__(self, api):
        self.api = api
        self.super_admin = self.admin = None
        self.unit_id = None
        self.owners = []

    @classmethod
    async def create(cls, api, weights=(1, 2, 3, 4)):
        from app.core.database import AsyncSessionLocal
        from app.models.user_model import UserModel
        from sqlalchemy import select

        world = cls(api)
        tag = uuid4().hex[:8]
        world.super_admin, _ = await api.login(*SUPER_ADMIN)
        sa = world.super_admin

        unit = await api.post("/residential/create_unit", sa, json={
            "str_residential_code": f"U-{tag}", "str_name": f"Unidad {tag}", "str_nit": tag,
            "str_unit_type": "Residencial", "int_total_apartments": len(weights),
            "str_address": "Calle 1", "str_city": "Medellín", "str_state": "Antioquia",
            "created_by": 1, "updated_by": 1,
        })
        world.unit_id = unit.json()["data"]["id"]

        await api.post(f"/super-admin/residential-units/{world.unit_id}/administrator/manual", sa, json={
            "str_firstname": "Adela", "str_lastname": f"Admin{tag}", "str_email": f"admin.{tag}@example.com",
        })
        world.admin, _ = await api.login(f"adela.admin{tag}", ADMIN_PASSWORD)
        async with AsyncSessionLocal() as session:
            world.admin.id = (await session.execute(
                select(UserModel.id).where(UserModel.str_username == world.admin.username)
            )).scalar_one()

        for number, weight in enumerate(weights, start=1):
            world.owners.append(await world.add_owner(world.admin, f"{number}0{tag[:3]}", weight))
        return world

    async def add_owner(self, creator, apartment, weight):
        """Crea un copropietario y entra con las credenciales que recibiría por correo."""
        from app.celery_app import celery_app  # noqa: F401  (send_task está simulado)

        tag = uuid4().hex[:6]
        response = await self.api.post(f"/residential/units/{self.unit_id}/residents", creator, json={
            "firstname": "Carlos", "lastname": f"Copro{tag}", "email": f"copro.{tag}@example.com",
            "apartment_number": apartment, "voting_weight": weight, "is_active": True,
            "frontend_url": "http://front.test",
        })
        data = response.json()["data"]
        password = self.sent_password(data["username"])
        user, _ = await self.api.login(data["username"], password)
        user.id, user.weight = data["id"], weight
        return user

    def sent_password(self, username):
        from tests.conftest import OUTBOX

        for task in reversed(OUTBOX.tasks):
            args = task["args"] or []
            if username in args:
                return args[args.index(username) + 1]
        raise AssertionError(f"No se envió correo de bienvenida a {username}")

    # ----- reuniones -----

    async def create_meeting(self, creator=None, modality="presencial", start=True, **extra):
        payload = {
            "int_id_residential_unit": self.unit_id, "str_title": f"Asamblea {modality}",
            "str_meeting_type": "Ordinaria", "str_modality": modality,
            # un día distinto por reunión: la cuenta Zoom no admite dos el mismo día
            "dat_schedule_date": (datetime.now() + timedelta(days=next(_days))).isoformat(),
            "frontend_url": "http://front.test", **extra,
        }
        if modality == "virtual":
            payload.setdefault("int_zoom_account_id", 1)
        response = await self.api.post("/meetings", creator or self.admin, json=payload)
        meeting = response.json()["data"]
        if start:
            await self.api.post(f"/meetings/{meeting['id']}/start", creator or self.admin)
        return meeting

    async def end_meeting(self, meeting_id):
        await self.api.post(f"/meetings/{meeting_id}/end", self.admin)

    async def join(self, meeting_id, *users):
        for user in users:
            response = await self.api.post(f"/meetings/{meeting_id}/register-attendance", user)
            assert response.json()["success"], response.text

    async def invitations(self, meeting_id):
        from app.core.database import AsyncSessionLocal
        from app.models.meeting_invitation_model import MeetingInvitationModel as Inv
        from sqlalchemy import select

        async with AsyncSessionLocal() as session:
            rows = (await session.execute(select(Inv).where(Inv.int_meeting_id == meeting_id))).scalars().all()
        return {row.int_user_id: row for row in rows}

    # ----- encuestas -----

    async def open_poll(self, meeting_id, kind="single", options=("Sí", "No"), **extra):
        response = await self.api.post("/polls/", self.admin, json={
            "int_meeting_id": meeting_id, "str_title": f"Encuesta {kind}", "str_poll_type": kind,
            "options": [{"str_option_text": text, "int_option_order": i} for i, text in enumerate(options, 1)],
            **extra,
        })
        poll_id = response.json()["data"]["id"]
        await self.api.post(f"/polls/{poll_id}/start", self.admin, json={})
        poll = (await self.api.get(f"/polls/{poll_id}", self.admin)).json()["data"]
        ids = [option["id"] for option in sorted(poll.get("options", []), key=lambda o: o["int_option_order"])]
        return poll_id, ids

    async def vote(self, poll_id, user, expect=(200, 201), **answer):
        return await self.api.post(f"/polls/{poll_id}/vote", user, expect=expect, json=answer)

    async def close_poll(self, poll_id):
        await self.api.post(f"/polls/{poll_id}/end", self.admin)

    async def responses(self, poll_id):
        from app.core.database import AsyncSessionLocal
        from app.models.poll_response_model import PollResponseModel as R
        from sqlalchemy import select

        async with AsyncSessionLocal() as session:
            return (await session.execute(select(R).where(R.int_poll_id == poll_id))).scalars().all()

    async def statistics(self, poll_id):
        return (await self.api.get(f"/polls/{poll_id}/statistics", self.admin)).json()["data"]

    # ----- poderes -----

    async def delegate(self, meeting_id, delegators, delegate, user=None, expect=(200, 201)):
        return await self.api.post(
            f"/delegations/meetings/{meeting_id}/delegations", user or self.admin, expect=expect,
            json={"delegator_ids": [d.id for d in delegators], "delegate_id": delegate.id},
        )
