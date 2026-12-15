"""Creación, inicio, ingreso y cierre de reuniones virtuales y presenciales."""
import pytest


@pytest.mark.parametrize("creator", ["admin", "super_admin"])
@pytest.mark.parametrize("modality", ["virtual", "presencial"])
async def test_crear_reunion_invita_a_la_unidad(api, world, outbox, creator, modality):
    zoom_before = len(outbox.zoom)
    meeting = await world.create_meeting(getattr(world, creator), modality, start=False)

    assert meeting["str_status"] == "Programada"
    assert "zak=" not in str(meeting)  # nunca se entrega el enlace de anfitrión
    created_in_zoom = len(outbox.zoom) - zoom_before
    assert created_in_zoom == (1 if modality == "virtual" else 0)
    assert bool(meeting["str_zoom_join_url"]) == (modality == "virtual")

    invitations = await world.invitations(meeting["id"])
    assert {owner.id for owner in world.owners} <= set(invitations)
    for owner in world.owners:
        assert float(invitations[owner.id].dec_quorum_base) == owner.weight
    assert outbox.tasks[-1]["name"] == "app.tasks.email_tasks.send_meeting_invitations"


async def test_iniciar_completa_las_invitaciones_que_falten(api, world):
    meeting = await world.create_meeting(start=False)
    late = await world.add_owner(world.admin, "701", 2)
    await api.post(f"/meetings/{meeting['id']}/start", world.admin)
    await api.post(f"/meetings/{meeting['id']}/start", world.admin)  # repetir no duplica

    invitations = await world.invitations(meeting["id"])
    assert late.id in invitations
    stored = (await api.get(f"/meetings/{meeting['id']}", world.admin)).json()["data"]
    assert stored["str_status"] == "En Curso"
    await world.end_meeting(meeting["id"])


@pytest.mark.parametrize("modality", ["virtual", "presencial"])
async def test_copropietario_se_une_y_sale(api, world, modality):
    meeting = await world.create_meeting(modality=modality)
    owner = world.owners[0]

    await world.join(meeting["id"], owner)
    invitation = (await world.invitations(meeting["id"]))[owner.id]
    assert invitation.bln_actually_attended and invitation.dat_joined_at

    await api.post(f"/meetings/{meeting['id']}/register-leave", owner)
    assert (await world.invitations(meeting["id"]))[owner.id].dat_left_at
    await world.end_meeting(meeting["id"])


async def test_asistencia_presencial_por_qr(api, world):
    meeting = await world.create_meeting()
    owner = world.owners[1]
    response = await api.post("/residents/generate-qr-simple", world.admin,
                              json={"userId": owner.id, "frontend_url": "http://front.test"})
    body = response.json()
    token = (body.get("data") or body)["auto_login_url"].rsplit("/", 1)[1]

    await api.post("/meetings/scan-qr-attendance", world.admin, json={"qr_token": token})
    assert (await world.invitations(meeting["id"]))[owner.id].bln_actually_attended
    await world.end_meeting(meeting["id"])


async def test_marcar_y_quitar_ausente(api, world):
    meeting = await world.create_meeting()
    owner = world.owners[2]
    await world.join(meeting["id"], owner)
    base = f"/administrator/meeting/{meeting['id']}"

    await api.post(f"{base}/mark-absent/{owner.id}", world.admin)
    assert (await world.invitations(meeting["id"]))[owner.id].bln_marked_absent
    await api.post(f"{base}/unmark-absent/{owner.id}", world.admin)
    assert not (await world.invitations(meeting["id"]))[owner.id].bln_marked_absent
    await world.end_meeting(meeting["id"])


async def test_editar_y_eliminar_reunion(api, world):
    meeting = await world.create_meeting(start=False)
    url = f"/meetings/{meeting['id']}"
    await api.call("PUT", url, world.admin, 200, json={"str_title": "Título corregido"})
    await api.call("DELETE", url, world.admin, 200)


async def test_admin_entra_como_anfitrion_y_copropietario_no(api, world):
    meeting = await world.create_meeting(modality="virtual")
    url = f"/meetings/{meeting['id']}/host-start-url"
    await api.get(url, world.owners[0], expect=403)
    await api.post("/zoom/generate-signature", world.owners[0], expect=403,
                   json={"meeting_number": str(meeting["int_zoom_meeting_id"]), "role": 1})
    await world.end_meeting(meeting["id"])
