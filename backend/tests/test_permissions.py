"""Qué puede hacer cada rol: un copropietario nada administrativo y un administrador solo en su unidad."""
import pytest
import pytest_asyncio


@pytest_asyncio.fixture(scope="module")
async def scene(api, world):
    other = await world.create(api, weights=(1,))
    meeting = await other.create_meeting(modality="virtual")
    poll, _ = await other.open_poll(meeting["id"])
    yield {"m": meeting["id"], "u": other.unit_id, "o": other.owners[0].id, "p": poll,
           "z": str(meeting["int_zoom_meeting_id"])}


# método, ruta y cuerpo de acciones reservadas al administrador de la unidad
ADMIN_ACTIONS = [
    ("POST", "/meetings/{m}/start", None),
    ("POST", "/meetings/{m}/end", None),
    ("PUT", "/meetings/{m}", {"str_title": "Intrusión"}),
    ("DELETE", "/meetings/{m}", None),
    ("POST", "/meetings/{m}/send-invitations", {}),
    ("GET", "/meetings/{m}/host-start-url", None),
    ("GET", "/administrator/meeting/{m}", None),
    ("POST", "/administrator/meeting/{m}/mark-absent/{o}", None),
    ("POST", "/administrator/meeting/{m}/unmark-absent/{o}", None),
    ("POST", "/administrator/meeting/{m}/close-user-session/{o}", None),
    ("POST", "/administrator/meeting/{m}/llamado/1", None),
    ("GET", "/administrator/meeting/{m}/llamados", None),
    ("GET", "/administrator/meetings/{m}/report/attendance", None),
    ("GET", "/administrator/meetings/{m}/report/quorum", None),
    ("GET", "/administrator/meetings/{m}/report/polls", None),
    ("GET", "/administrator/meetings/{m}/report/delegations", None),
    ("GET", "/delegations/meetings/{m}/delegations", None),
    ("GET", "/residential/units/{u}/residents", None),
    ("DELETE", "/residential/units/{u}/residents/{o}", None),
]


@pytest.mark.parametrize("role", ["owner", "foreign_admin"])
@pytest.mark.parametrize("method,path,body", ADMIN_ACTIONS, ids=[f"{m} {p}" for m, p, _ in ADMIN_ACTIONS])
async def test_accion_de_administrador_prohibida(api, world, scene, role, method, path, body):
    user = world.owners[0] if role == "owner" else world.admin
    kwargs = {"json": body} if body is not None else {}
    await api.call(method, path.format(**scene), user, 403, **kwargs)


@pytest.mark.parametrize("role", ["owner", "foreign_admin"])
async def test_no_crea_reuniones_en_unidad_ajena(api, world, scene, role):
    user = world.owners[0] if role == "owner" else world.admin
    await api.post("/meetings", user, expect=403, json={
        "int_id_residential_unit": scene["u"], "str_title": "Intrusión", "str_meeting_type": "Ordinaria",
        "str_modality": "presencial", "dat_schedule_date": "2030-01-01T10:00:00"})


@pytest.mark.parametrize("role", ["owner", "foreign_admin"])
async def test_no_administra_encuestas_ajenas(api, world, scene, role):
    user = world.owners[0] if role == "owner" else world.admin
    body = {"int_meeting_id": scene["m"], "str_title": "Intrusa", "str_poll_type": "single",
            "options": [{"str_option_text": "Sí", "int_option_order": 1}, {"str_option_text": "No", "int_option_order": 2}]}
    for url, payload in (("/polls/", body), (f"/polls/{scene['p']}/end", None)):
        response = await api.post(url, user, expect=None, **({"json": payload} if payload else {}))
        assert response.status_code >= 400, f"{url}: {response.status_code}"
    stored = (await api.get(f"/polls/{scene['p']}", world.super_admin)).json()["data"]
    assert stored["str_status"] == "active"


@pytest.mark.parametrize("path", ["/meetings/{m}/attendance/events", "/residential/units/{u}/residents/events",
                                  "/polls/meeting/{m}/events"])
async def test_canales_en_vivo_ajenos(api, world, scene, path):
    await api.get(f"{path.format(**scene)}?token={world.owners[0].token}", expect=403)


async def test_firma_de_anfitrion_ajena(api, world, scene):
    await api.post("/zoom/generate-signature", world.admin, expect=403,
                   json={"meeting_number": scene["z"], "role": 1})


async def test_admin_solo_ve_su_unidad(api, world, scene):
    units = (await api.get("/residential/units", world.admin)).json()["data"]
    assert [unit["id"] for unit in units] == [world.unit_id]
    await api.get("/residential/units", world.owners[0], expect=403)
    await api.get("/residential/available-users", world.admin, expect=403)
