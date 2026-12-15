"""Encuestas de todos los tipos, en reuniones presenciales y virtuales."""
import pytest
import pytest_asyncio


@pytest_asyncio.fixture(scope="module", params=["presencial", "virtual"])
async def meeting(world, request):
    """Reunión en curso con todos los copropietarios presentes (pesos 1, 2, 3 y 4)."""
    meeting = await world.create_meeting(modality=request.param)
    await world.join(meeting["id"], *world.owners)
    yield meeting
    await world.end_meeting(meeting["id"])


async def test_opcion_unica_pondera_por_coeficiente(world, meeting):
    poll, (yes, no) = await world.open_poll(meeting["id"])
    a, b, c, d = world.owners
    for owner, option in ((a, yes), (b, yes), (c, no), (d, no)):
        await world.vote(poll, owner, int_option_id=option)
    await world.close_poll(poll)

    stats = await world.statistics(poll)
    assert stats["statistics"]["total_votes"] == 4
    assert stats["statistics"]["total_weight_voted"] == 10
    weights = {o["id"]: o["dec_weight_total"] for o in stats["options"]}
    assert weights == {yes: 3, no: 7}


async def test_seleccion_multiple(world, meeting):
    poll, (a, b, c) = await world.open_poll(meeting["id"], "multiple", ("A", "B", "C"), int_max_selections=2)
    owner = world.owners[0]
    await world.vote(poll, owner, expect=(400, 422), int_option_id=a, int_option_ids=[a, b, c])
    await world.vote(poll, owner, expect=(400, 422, 404), int_option_id=a, int_option_ids=[a, 999999])
    assert await world.responses(poll) == []  # un envío inválido no guarda nada
    await world.vote(poll, owner, int_option_id=a, int_option_ids=[a, b])
    assert sorted(r.int_option_id for r in await world.responses(poll)) == [a, b]
    await world.close_poll(poll)


@pytest.mark.parametrize("kind,answer,field,expected", [
    ("text", {"str_response_text": "De acuerdo"}, "str_response_text", "De acuerdo"),
    ("numeric", {"dec_response_number": 12}, "dec_response_number", 12),
])
async def test_texto_y_numerica(world, meeting, kind, answer, field, expected):
    poll, _ = await world.open_poll(meeting["id"], kind, ())
    await world.vote(poll, world.owners[0], **answer)
    (response,) = await world.responses(poll)
    value = getattr(response, field)
    assert (float(value) if kind == "numeric" else value) == expected
    await world.close_poll(poll)


async def test_respuesta_numerica_conserva_los_decimales(world, meeting):
    poll, _ = await world.open_poll(meeting["id"], "numeric", ())
    await world.vote(poll, world.owners[0], dec_response_number=12.5)
    (response,) = await world.responses(poll)
    await world.close_poll(poll)
    assert float(response.dec_response_number) == 12.5


async def test_abstencion(world, meeting):
    poll, _ = await world.open_poll(meeting["id"], bln_allows_abstention=True)
    await world.vote(poll, world.owners[0], bln_is_abstention=True)
    await world.close_poll(poll)
    stats = (await world.statistics(poll))["statistics"]
    assert stats["total_abstentions"] == 1 and stats["total_votes"] == 0


async def test_sin_abstencion_permitida(world, meeting):
    poll, _ = await world.open_poll(meeting["id"], bln_allows_abstention=False)
    await world.vote(poll, world.owners[0], expect=(400, 422), bln_is_abstention=True)
    await world.close_poll(poll)


async def test_anonima_no_revela_el_voto(api, world, meeting):
    poll, (yes, _) = await world.open_poll(meeting["id"], bln_is_anonymous=True)
    await world.vote(poll, world.owners[0], int_option_id=yes)
    listed = (await api.get(f"/polls/meeting/{meeting['id']}/polls", world.owners[0])).json()["data"]
    mine = next(p for p in listed if p["id"] == poll)
    assert mine["has_voted"] and not mine.get("user_votes")
    await world.close_poll(poll)


async def test_no_se_vota_dos_veces(world, meeting):
    poll, (yes, no) = await world.open_poll(meeting["id"])
    await world.vote(poll, world.owners[0], int_option_id=yes)
    await world.vote(poll, world.owners[0], expect=(400, 409), int_option_id=no)
    assert len(await world.responses(poll)) == 1
    await world.close_poll(poll)


async def test_no_se_vota_en_borrador_ni_cerrada(api, world, meeting):
    response = await api.post("/polls/", world.admin, json={
        "int_meeting_id": meeting["id"], "str_title": "Borrador", "str_poll_type": "single",
        "options": [{"str_option_text": "Sí", "int_option_order": 1}, {"str_option_text": "No", "int_option_order": 2}]})
    draft = response.json()["data"]["id"]
    await world.vote(draft, world.owners[0], expect=(400, 409), bln_is_abstention=True)

    poll, (yes, _) = await world.open_poll(meeting["id"])
    await world.close_poll(poll)
    await world.vote(poll, world.owners[0], expect=(400, 409), int_option_id=yes)


async def test_ausente_no_puede_votar(api, world, meeting):
    owner = world.owners[3]
    base = f"/administrator/meeting/{meeting['id']}"
    await api.post(f"{base}/mark-absent/{owner.id}", world.admin)
    poll, (yes, _) = await world.open_poll(meeting["id"])
    await world.vote(poll, owner, expect=(400, 403), int_option_id=yes)
    await api.post(f"{base}/unmark-absent/{owner.id}", world.admin)
    await world.vote(poll, owner, int_option_id=yes)
    await world.close_poll(poll)


async def test_quien_no_ingreso_no_vota(world):
    meeting = await world.create_meeting()
    poll, (yes, _) = await world.open_poll(meeting["id"])
    await world.vote(poll, world.owners[0], expect=(400, 403), int_option_id=yes)
    await world.close_poll(poll)
    await world.end_meeting(meeting["id"])
