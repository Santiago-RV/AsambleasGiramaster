"""Ingreso de super administrador, administrador y copropietario."""
import pytest

from tests.helpers import ADMIN_PASSWORD, SUPER_ADMIN, User


@pytest.mark.parametrize("role", ["super_admin", "admin", "owner"])
async def test_cada_rol_ingresa_y_usa_su_token(api, world, role):
    account = {"super_admin": world.super_admin, "admin": world.admin, "owner": world.owners[0]}[role]
    user, data = await api.login(account.username, account.password)
    assert user.token and data["refresh_token"]
    meetings = await api.get(f"/meetings/residential-unit/{world.unit_id}", user)
    assert meetings.json()["success"]


@pytest.mark.parametrize("username,password", [
    (SUPER_ADMIN[0], "incorrecta"),
    ("no.existe", ADMIN_PASSWORD),
])
async def test_credenciales_invalidas(api, database, username, password):
    response = await api.post("/auth/login", expect=None, data={"username": username, "password": password})
    assert response.status_code in (400, 401, 403, 404)
    assert "access_token" not in response.text


async def test_sin_token_no_hay_acceso(api, world):
    await api.get(f"/meetings/residential-unit/{world.unit_id}", expect=401)
    await api.get("/meetings", User("x", "x", token="no-es-un-jwt"), expect=401)


async def test_refresco_de_token(api, world):
    _, data = await api.login(world.owners[0].username, world.owners[0].password)
    response = await api.post("/auth/refresh", json={"refresh_token": data["refresh_token"]})
    new = User("x", "x", token=response.json()["data"]["access_token"])
    await api.get(f"/meetings/residential-unit/{world.unit_id}", new)


async def test_usuario_deshabilitado_pierde_el_acceso(api, world, db):
    from app.models.user_model import UserModel

    owner = await world.add_owner(world.admin, "901", 1)
    record = await db.get(UserModel, owner.id)
    record.bln_allow_entry = False
    await db.commit()

    await api.get("/meetings", owner, expect=401)
    response = await api.post("/auth/login", expect=None, data={"username": owner.username, "password": owner.password})
    assert response.status_code in (400, 401, 403)


async def test_cerrar_la_sesion_corta_el_acceso_y_el_refresco(api, world):
    meeting = await world.create_meeting()
    owner = world.owners[1]
    session, data = await api.login(owner.username, owner.password)
    await world.join(meeting["id"], session)

    await api.post(f"/administrator/meeting/{meeting['id']}/close-user-session/{owner.id}", world.admin)

    await api.get("/meetings", session, expect=401)
    await api.post("/auth/refresh", expect=401, json={"refresh_token": data["refresh_token"]})
    await world.end_meeting(meeting["id"])


async def test_ingreso_por_enlace_automatico_qr(api, world):
    owner = world.owners[2]
    response = await api.post("/residents/generate-qr-simple", world.admin,
                              json={"userId": owner.id, "frontend_url": "http://front.test"})
    body = response.json()
    url = (body.get("data") or body)["auto_login_url"]
    token = url.rsplit("/", 1)[1]

    response = await api.get(f"/auth/auto-login/{token}", headers={"User-Agent": "telefono-1"})
    session = User(owner.username, "", token=response.json()["data"]["access_token"])
    await api.get("/meetings", session)


async def test_enlace_automatico_con_dos_reuniones_en_curso(api, world):
    meetings = [await world.create_meeting(), await world.create_meeting()]
    try:
        owner = world.owners[3]
        response = await api.post("/residents/generate-qr-simple", world.admin,
                                  json={"userId": owner.id, "frontend_url": "http://front.test"})
        body = response.json()
        token = (body.get("data") or body)["auto_login_url"].rsplit("/", 1)[1]
        session = (await api.get(f"/auth/auto-login/{token}")).json()["data"]
        assert session["meeting_id"] == meetings[-1]["id"]  # la iniciada más recientemente
        assert (await world.invitations(meetings[-1]["id"]))[owner.id].bln_actually_attended
        await api.post("/meetings/scan-qr-attendance", world.admin, json={"qr_token": token})
    finally:
        for meeting in meetings:
            await world.end_meeting(meeting["id"])
