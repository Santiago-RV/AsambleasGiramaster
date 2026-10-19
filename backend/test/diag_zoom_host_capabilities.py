"""
Diagnostica, por cada cuenta Zoom configurada, si el Meeting SDK Web puede
mostrarle al anfitrión los controles nativos de grabación y encuestas.

Responde las tres preguntas que determinan si el botón de grabar existe:
  1. ¿La cuenta es licenciada? (type 2). En plan Basic el Web SDK nunca
     muestra el botón: solo soporta grabación en la NUBE, no local.
  2. ¿Tiene cloud_recording habilitado en los ajustes de la cuenta?
  3. ¿Se puede obtener el ZAK del anfitrión? Sin ZAK el SDK entra como
     participante aunque la firma diga role=1, y no hay ningún control de host.

Uso:
    python backend/test/diag_zoom_host_capabilities.py
    python backend/test/diag_zoom_host_capabilities.py <meeting_id>

Con <meeting_id> además indica qué cuenta Zoom tiene asignada esa reunión,
para cruzar la reunión concreta con el plan de SU cuenta (el sistema es
multi-cuenta: que una cuenta sea licenciada no dice nada de las otras).
"""
import asyncio
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.meeting_model import MeetingModel
from app.services.system_config_service import SystemConfigService
from app.services.zoom_api_service import ZoomAPIService

ACCOUNT_TYPES = {1: "Basic (gratis)", 2: "Licensed (de pago)", 3: "On-prem", 4: "No-meeting"}


def _si_no(value) -> str:
    if value is None:
        return "? (no informado)"
    return "SI" if value else "NO"


async def _diagnose_account(account: dict, credentials: dict) -> None:
    print(f"\n{'=' * 70}")
    print(f"CUENTA {account['id']}: {account.get('name')}")
    print(f"{'=' * 70}")

    if not credentials:
        print("  Sin credenciales OAuth completas (ACCOUNT_ID/CLIENT_ID/CLIENT_SECRET).")
        print("  -> El ZAK no se puede pedir: el anfitrión entrará como participante.")
        return

    zoom_api = ZoomAPIService(credentials=credentials)

    try:
        token = await zoom_api._get_access_token()
    except Exception as e:
        print(f"  No se pudo obtener el access token OAuth: {e}")
        return

    headers = {"Authorization": f"Bearer {token}"}

    # 1. Plan de la cuenta
    account_type = None
    resp = requests.get(f"{ZoomAPIService.BASE_URL}/users/me", headers=headers, timeout=30)
    if resp.status_code == 200:
        user = resp.json()
        account_type = user.get("type")
        print(f"  Dueño        : {user.get('email')}")
        print(f"  Tipo de plan : {account_type} = {ACCOUNT_TYPES.get(account_type, 'desconocido')}")
    else:
        # No corta el diagnóstico: el ZAK es la comprobación que de verdad importa
        print(f"  GET /users/me -> {resp.status_code}: {resp.text[:300]}")

    # 2. Ajustes de grabación y encuestas
    resp = requests.get(
        f"{ZoomAPIService.BASE_URL}/users/me/settings", headers=headers, timeout=30
    )
    if resp.status_code == 200:
        settings_data = resp.json()
        recording = settings_data.get("recording", {})
        in_meeting = settings_data.get("in_meeting", {})
        print(f"  Cloud recording : {_si_no(recording.get('cloud_recording'))}")
        print(f"  Local recording : {_si_no(recording.get('local_recording'))}  (el Web SDK NO lo usa)")
        print(f"  Encuestas       : {_si_no(in_meeting.get('polling'))}")
    else:
        recording = {}
        print(f"  GET /users/me/settings -> {resp.status_code}: {resp.text[:300]}")

    # 3. ZAK del anfitrión
    try:
        zak = await zoom_api.get_user_zak("me")
        print(f"  ZAK             : OK ({len(zak)} chars)")
        zak_ok = True
    except Exception as e:
        print(f"  ZAK             : FALLA -> {e}")
        print("     Un 400 con code 4711 indica scopes faltantes en la app")
        print("     Server-to-Server del Marketplace. El ZAK exige")
        print("     'user:read:token' (o 'user:read:token:admin').")
        zak_ok = False

    # Veredicto
    print("\n  VEREDICTO para el SDK Web:")
    if account_type is None:
        print("   - Plan no verificable: faltan scopes de lectura de usuario en la app S2S.")
        if not zak_ok:
            print("   - Grabación y encuestas: BLOQUEADAS por el ZAK (ver arriba).")
    elif account_type != 2:
        print("   - Grabación: IMPOSIBLE. El Web SDK solo hace cloud recording y esta")
        print("     cuenta no es licenciada. Ningún cambio de código lo soluciona.")
    elif not recording.get("cloud_recording"):
        print("   - Grabación: bloqueada. Habilitar cloud recording en los ajustes")
        print("     de la cuenta en el portal de Zoom.")
    elif not zak_ok:
        print("   - Grabación: bloqueada por el ZAK. El anfitrión entra como")
        print("     participante y no ve ningún control de host.")
    else:
        print("   - Grabación: el botón debería aparecer.")

    print("   - Encuestas nativas: el Web SDK no permite CREARLAS. Solo lanza las")
    print("     pre-existentes. La app usa su propio sistema de votación ponderada.")


async def _show_meeting_account(meeting_id: int) -> None:
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(MeetingModel).where(MeetingModel.id == meeting_id))
        meeting = result.scalar_one_or_none()

        if not meeting:
            print(f"Reunión {meeting_id} no encontrada.")
            return

        print(f"\nReunión {meeting_id}: {meeting.str_title}")
        print(f"  Modalidad        : {meeting.str_modality}")
        print(f"  Estado           : {meeting.str_status}")
        print(f"  Zoom meeting id  : {meeting.int_zoom_meeting_id}")
        print(f"  Cuenta Zoom      : {meeting.int_zoom_account_id}")
        if not meeting.int_zoom_account_id:
            print("  OJO: sin cuenta asignada, el ZAK se resuelve con la PRIMERA cuenta")
            print("  configurada, que puede no ser la que hostea esta reunión.")


async def main() -> None:
    if len(sys.argv) > 1:
        await _show_meeting_account(int(sys.argv[1]))

    async with AsyncSessionLocal() as db:
        config_service = SystemConfigService(db)
        accounts = await config_service.get_zoom_accounts()

        if not accounts:
            print("No hay cuentas Zoom configuradas.")
            return

        for account in accounts:
            credentials = await config_service.get_zoom_account_credentials(account["id"])
            await _diagnose_account(account, credentials)


if __name__ == "__main__":
    asyncio.run(main())
