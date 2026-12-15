"""Asamblea completa: de la creación al cierre, como administrador y como copropietario."""
import pytest

from tests.helpers import World


@pytest.mark.parametrize("modality", ["presencial", "virtual"])
async def test_asamblea_de_principio_a_fin(api, database, modality):
    world = await World.create(api, weights=(10, 20, 30, 40))
    admin = world.admin
    giver, receiver, third, absent = world.owners

    # Administrador: crea e inicia
    meeting = await world.create_meeting(admin, modality, start=False)
    mid = meeting["id"]
    await api.post(f"/meetings/{mid}/start", admin)

    # Copropietarios: ingresan con usuario y contraseña y ven la reunión en curso
    sessions = []
    for owner in (receiver, third):
        session, _ = await api.login(owner.username, owner.password)
        session.id = owner.id
        mine = (await api.get(f"/meetings/residential-unit/{world.unit_id}", session)).json()["data"]
        assert any(m["id"] == mid and m["str_status"] == "En Curso" for m in mine)
        await world.join(mid, session)
        sessions.append(session)
    receiver_s, third_s = sessions

    # Administrador: registra un poder y toma el llamado a lista
    await world.delegate(mid, [giver], receiver)
    await api.post(f"/administrator/meeting/{mid}/llamado/1", admin)

    # Encuesta: el copropietario la ve, vota y deja de verla pendiente
    poll, (yes, no) = await world.open_poll(mid)
    visible = (await api.get(f"/polls/meeting/{mid}/polls", third_s)).json()["data"]
    assert any(p["id"] == poll and not p["has_voted"] for p in visible)
    await world.vote(poll, receiver_s, int_option_id=yes)
    await world.vote(poll, third_s, int_option_id=no)
    await world.vote(poll, absent, expect=(400, 403), int_option_id=yes)
    visible = (await api.get(f"/polls/meeting/{mid}/polls", third_s)).json()["data"]
    assert any(p["id"] == poll and p["has_voted"] for p in visible)
    await world.close_poll(poll)

    # Administrador: finaliza y consulta los reportes
    await world.end_meeting(mid)
    stored = (await api.get(f"/meetings/{mid}", admin)).json()["data"]
    assert stored["str_status"] == "Completada" and stored["dat_actual_end_time"]
    for report in ("attendance", "quorum", "polls", "delegations"):
        assert (await api.get(f"/administrator/meetings/{mid}/report/{report}", admin)).json()["success"]

    # Copropietario: ve la reunión terminada y el resultado
    results = await api.get(f"/polls/{poll}/results", third_s)
    assert results.json()["success"]
