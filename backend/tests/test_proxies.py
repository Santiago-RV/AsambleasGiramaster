"""Poderes: cesión, voto con el peso acumulado, ingreso de quien cedió y revocación."""
import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def session(world, request):
    """Reunión en curso; el copropietario de peso 1 cede su poder al de peso 2."""
    meeting = await world.create_meeting(modality=getattr(request, "param", "presencial"))
    giver, receiver, third, _ = world.owners
    await world.join(meeting["id"], receiver, third)
    await world.delegate(meeting["id"], [giver], receiver)
    yield meeting["id"], giver, receiver, third
    await world.end_meeting(meeting["id"])


async def test_el_peso_pasa_al_apoderado(api, world, session):
    meeting, giver, receiver, _ = session
    invitations = await world.invitations(meeting)
    assert float(invitations[giver.id].dec_voting_weight) == 0
    assert float(invitations[receiver.id].dec_voting_weight) == 3
    assert invitations[giver.id].bln_actually_attended  # representado por su apoderado

    listed = (await api.get(f"/delegations/meetings/{meeting}/delegations", world.admin)).json()["data"]
    assert listed


async def test_quien_cedio_puede_ingresar_y_ve_a_su_apoderado(api, world, session):
    meeting, giver, receiver, _ = session
    again, _ = await api.login(giver.username, giver.password)
    assert again.token
    status = (await api.get(f"/delegations/meetings/{meeting}/user-delegation-status", again)).json()["data"]
    assert status["has_delegated"] and status["delegated_to"]["int_user_id"] == receiver.id


@pytest.mark.parametrize("session", ["presencial", "virtual"], indirect=True)
async def test_quien_cedio_no_vota_y_el_apoderado_vota_por_ambos(world, session):
    meeting, giver, receiver, third = session
    poll, (yes, no) = await world.open_poll(meeting)
    await world.vote(poll, giver, expect=(400, 403), int_option_id=no)
    await world.vote(poll, receiver, int_option_id=yes)
    await world.vote(poll, third, int_option_id=no)

    weights = {r.int_user_id: float(r.dec_voting_weight) for r in await world.responses(poll)}
    assert weights == {receiver.id: 3, third.id: 3}
    await world.close_poll(poll)


async def test_resultado_final_no_duplica_el_peso_cedido(world, session):
    meeting, _, receiver, third = session
    poll, (yes, no) = await world.open_poll(meeting)
    await world.vote(poll, receiver, int_option_id=yes)
    await world.vote(poll, third, int_option_id=no)
    await world.close_poll(poll)

    stats = await world.statistics(poll)
    assert stats["statistics"]["total_weight_voted"] == 6  # 1 + 2 + 3
    assert {o["id"]: o["dec_weight_total"] for o in stats["options"]} == {yes: 3, no: 3}
    weights = sorted(float(r.dec_voting_weight) for r in await world.responses(poll))
    assert weights == [1, 2, 3]  # cada apartamento con su propio peso


async def test_resultado_multiple_con_poder(world, session):
    meeting, _, receiver, third = session
    poll, (a, b, c) = await world.open_poll(meeting, "multiple", ("A", "B", "C"), int_max_selections=2)
    await world.vote(poll, receiver, int_option_id=a, int_option_ids=[a, b])
    await world.vote(poll, third, int_option_id=c, int_option_ids=[c])
    await world.close_poll(poll)

    stats = await world.statistics(poll)
    assert stats["statistics"]["total_weight_voted"] == 6
    assert {o["id"]: o["dec_weight_total"] for o in stats["options"]} == {a: 3, b: 3, c: 3}


async def test_quien_voto_antes_de_ceder_cuenta_una_sola_vez(world):
    meeting = await world.create_meeting()
    giver, receiver, _, _ = world.owners
    await world.join(meeting["id"], giver, receiver)
    poll, (yes, no) = await world.open_poll(meeting["id"])
    await world.vote(poll, giver, int_option_id=no)
    await world.delegate(meeting["id"], [giver], receiver)
    await world.vote(poll, receiver, int_option_id=yes)
    await world.close_poll(poll)

    stats = await world.statistics(poll)
    assert {o["id"]: o["dec_weight_total"] for o in stats["options"]} == {yes: 2, no: 1}
    await world.end_meeting(meeting["id"])


async def test_tras_revocar_no_se_vota_lo_que_ya_voto_el_apoderado(api, world, session):
    meeting, giver, receiver, _ = session
    poll, (yes, no) = await world.open_poll(meeting)
    await world.vote(poll, receiver, int_option_id=yes)
    await api.call("DELETE", f"/delegations/meetings/{meeting}/delegations/{giver.id}", world.admin, 200)
    await world.join(meeting, giver)
    await world.vote(poll, giver, expect=(400, 409), int_option_id=no)
    await world.close_poll(poll)

    assert (await world.statistics(poll))["statistics"]["total_weight_voted"] == 3


async def test_revocar_devuelve_el_voto(api, world, session):
    meeting, giver, receiver, _ = session
    await api.call("DELETE", f"/delegations/meetings/{meeting}/delegations/{giver.id}", world.admin, 200)
    invitations = await world.invitations(meeting)
    assert float(invitations[giver.id].dec_voting_weight) == 1
    assert float(invitations[receiver.id].dec_voting_weight) == 2

    await world.join(meeting, giver)
    poll, (yes, _) = await world.open_poll(meeting)
    await world.vote(poll, giver, int_option_id=yes)
    await world.close_poll(poll)


async def test_no_se_permiten_cadenas_ni_doble_cesion(world, session):
    meeting, giver, receiver, third = session
    await world.delegate(meeting, [third], giver, expect=(400, 409, 422))  # a quien ya cedió
    await world.delegate(meeting, [giver], third, expect=(400, 409, 422))  # ceder dos veces


@pytest.mark.xfail(strict=True, reason="Plan 14: quien recibió un poder puede cederlo y el voto recibido se pierde")
async def test_quien_recibio_un_poder_no_puede_cederlo(world, session):
    meeting, _, receiver, third = session
    await world.delegate(meeting, [receiver], third, expect=(400, 409, 422))


async def test_copropietario_no_gestiona_poderes(api, world, session):
    meeting, giver, receiver, third = session
    await world.delegate(meeting, [third], receiver, user=third, expect=403)
    await api.get(f"/delegations/meetings/{meeting}/delegations", third, expect=403)
    await api.call("DELETE", f"/delegations/meetings/{meeting}/delegations/{giver.id}", third, 403)
