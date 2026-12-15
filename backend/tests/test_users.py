"""Creación de usuarios: copropietarios (admin y super admin) y administradores (solo super admin)."""
from uuid import uuid4

import pytest

from tests.helpers import ADMIN_PASSWORD


def resident(**extra):
    tag = uuid4().hex[:6]
    return {"firstname": "Luisa", "lastname": f"Nueva{tag}", "email": f"nueva.{tag}@example.com",
            "apartment_number": tag, "voting_weight": 1, "is_active": True,
            "frontend_url": "http://front.test", **extra}


@pytest.mark.parametrize("creator", ["admin", "super_admin"])
async def test_crea_copropietario_que_puede_ingresar(api, world, creator):
    owner = await world.add_owner(getattr(world, creator), f"5{creator[:2]}", 2)
    assert owner.token
    listed = (await api.get(f"/residential/units/{world.unit_id}/residents", world.admin)).json()["data"]
    assert any(row.get("username") == owner.username for row in listed)


async def test_admin_edita_y_elimina_copropietario(api, world):
    owner = await world.add_owner(world.admin, "601", 1)
    url = f"/residential/units/{world.unit_id}/residents/{owner.id}"
    await api.call("PUT", url, world.admin, 200, json={"firstname": "Cambiado"})
    await api.call("DELETE", url, world.admin, 200)


async def test_copropietario_con_datos_incompletos_se_rechaza(api, world):
    response = await api.post(f"/residential/units/{world.unit_id}/residents", world.admin,
                              expect=None, json={"firstname": "Solo"})
    assert response.status_code >= 400


async def test_copropietario_no_crea_usuarios(api, world):
    await api.post(f"/residential/units/{world.unit_id}/residents", world.owners[0], expect=403, json=resident())


async def test_super_admin_crea_administrador(api, world):
    tag = uuid4().hex[:6]
    other = await world.create(api, weights=(1,))
    await api.post(f"/super-admin/residential-units/{other.unit_id}/administrator/manual", world.super_admin, json={
        "str_firstname": "Nora", "str_lastname": f"Jefe{tag}", "str_email": f"nora.{tag}@example.com"})
    new_admin, _ = await api.login(f"nora.jefe{tag}", ADMIN_PASSWORD)
    units = (await api.get("/residential/units", new_admin)).json()["data"]
    assert [unit["id"] for unit in units] == [other.unit_id]
    # el administrador anterior queda sin acceso
    await api.get("/meetings", other.admin, expect=401)


@pytest.mark.parametrize("role", ["admin", "owner"])
async def test_solo_super_admin_crea_o_cambia_administradores(api, world, role):
    user = world.admin if role == "admin" else world.owners[0]
    base = f"/super-admin/residential-units/{world.unit_id}/administrator"
    await api.post(f"{base}/manual", user, expect=403, json={
        "str_firstname": "Intruso", "str_lastname": "Prueba", "str_email": f"x.{uuid4().hex[:6]}@example.com"})
    await api.call("PUT", f"{base}/{world.owners[1].id}", user, 403)


@pytest.mark.parametrize("role", ["admin", "owner"])
async def test_solo_super_admin_crea_unidades(api, world, role):
    user = world.admin if role == "admin" else world.owners[0]
    await api.post("/residential/create_unit", user, expect=403, json={
        "str_residential_code": "NO", "str_name": "No", "str_nit": "NO", "str_unit_type": "Residencial",
        "int_total_apartments": 1, "str_address": "x", "str_city": "x", "str_state": "x",
        "created_by": 1, "updated_by": 1})
