from fastapi import APIRouter, Depends, status, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.auth.permissions import assert_meeting_admin
from app.models.meeting_model import MeetingModel
from app.schemas.responses_schema import SuccessResponse
from app.schemas.zoom_schema import (
    ZoomSignatureRequest,
    ZoomSignatureResponse,
    ZoomMeetingInfoRequest,
    ZoomMeetingInfoResponse
)
from app.services.zoom_service import ZoomService
from app.services.system_config_service import SystemConfigService
from app.auth.auth import get_current_user_obj
from app.models.user_model import UserModel
from app.core.config import settings
from app.core.database import get_db
from app.core.logging_config import get_logger

router = APIRouter()
logger = get_logger(__name__)


async def _get_sdk_key_from_db(db: AsyncSession, zoom_account_id: int = None) -> str | None:
    """
    Intenta obtener ZOOM_SDK_KEY desde la BD.
    Si zoom_account_id se especifica, usa las credenciales de esa cuenta.
    Si no, usa la primera cuenta disponible o legacy.
    Retorna None si no se encuentra.
    """
    try:
        config_service = SystemConfigService(db)
        
        # Si se especifica una cuenta, usar esa
        if zoom_account_id:
            creds = await config_service.get_zoom_account_credentials(zoom_account_id)
            if creds and creds.get("ZOOM_SDK_KEY"):
                return creds["ZOOM_SDK_KEY"]
        
        # Intentar multi-cuenta primero (ZOOM_1_SDK_KEY)
        accounts = await config_service.get_zoom_accounts()
        if accounts:
            creds = await config_service.get_zoom_account_credentials(accounts[0]["id"])
            if creds and creds.get("ZOOM_SDK_KEY"):
                return creds["ZOOM_SDK_KEY"]
        # Intentar keys legacy (ZOOM_SDK_KEY)
        credentials = await config_service.get_zoom_credentials()
        if credentials.get("ZOOM_SDK_KEY"):
            return credentials["ZOOM_SDK_KEY"]
    except Exception as e:
        logger.warning(f"No se pudo obtener SDK Key desde BD: {str(e)}")
    return None


async def _get_sdk_credentials_from_db(db: AsyncSession, zoom_account_id: int = None) -> dict | None:
    """
    Obtiene SDK_KEY y SDK_SECRET desde la BD para una cuenta especifica.
    Si zoom_account_id se especifica, usa esa cuenta.
    Si no, usa la primera disponible.
    """
    try:
        config_service = SystemConfigService(db)
        
        if zoom_account_id:
            creds = await config_service.get_zoom_account_credentials(zoom_account_id)
            if creds and creds.get("ZOOM_SDK_KEY") and creds.get("ZOOM_SDK_SECRET"):
                return {"ZOOM_SDK_KEY": creds["ZOOM_SDK_KEY"], "ZOOM_SDK_SECRET": creds["ZOOM_SDK_SECRET"]}
        
        # Fallback: primera cuenta disponible
        accounts = await config_service.get_zoom_accounts()
        if accounts:
            creds = await config_service.get_zoom_account_credentials(accounts[0]["id"])
            if creds and creds.get("ZOOM_SDK_KEY") and creds.get("ZOOM_SDK_SECRET"):
                return {"ZOOM_SDK_KEY": creds["ZOOM_SDK_KEY"], "ZOOM_SDK_SECRET": creds["ZOOM_SDK_SECRET"]}
        
        # Fallback: legacy
        credentials = await config_service.get_zoom_credentials()
        if credentials.get("ZOOM_SDK_KEY") and credentials.get("ZOOM_SDK_SECRET"):
            return {"ZOOM_SDK_KEY": credentials["ZOOM_SDK_KEY"], "ZOOM_SDK_SECRET": credentials["ZOOM_SDK_SECRET"]}
    except Exception as e:
        logger.warning(f"No se pudo obtener credenciales SDK desde BD: {str(e)}")
    return None


async def _get_oauth_credentials_from_db(db: AsyncSession, zoom_account_id: int = None) -> dict | None:
    """
    Obtiene credenciales OAuth Server-to-Server (ACCOUNT_ID, CLIENT_ID, CLIENT_SECRET)
    desde la BD para una cuenta específica. Estas credenciales son necesarias para
    obtener el ZAK del anfitrión vía la API REST de Zoom.
    Si no se especifica cuenta, usa la primera disponible o legacy.
    """
    def _is_complete(creds: dict | None) -> bool:
        return bool(
            creds
            and creds.get("ZOOM_ACCOUNT_ID")
            and creds.get("ZOOM_CLIENT_ID")
            and creds.get("ZOOM_CLIENT_SECRET")
        )

    try:
        config_service = SystemConfigService(db)

        if zoom_account_id:
            creds = await config_service.get_zoom_account_credentials(zoom_account_id)
            if _is_complete(creds):
                return creds

        # Fallback: primera cuenta disponible
        accounts = await config_service.get_zoom_accounts()
        if accounts:
            creds = await config_service.get_zoom_account_credentials(accounts[0]["id"])
            if _is_complete(creds):
                return creds

        # Fallback: legacy
        credentials = await config_service.get_zoom_credentials()
        if _is_complete(credentials):
            return credentials
    except Exception as e:
        logger.warning(f"No se pudo obtener credenciales OAuth desde BD: {str(e)}")
    return None


async def _get_host_zak(db: AsyncSession, zoom_account_id: int = None) -> str | None:
    """
    Obtiene el ZAK del anfitrión usando las credenciales OAuth de la cuenta Zoom.
    Retorna None si no se puede obtener (no debe bloquear la generación de la firma).
    """
    try:
        from app.services.zoom_api_service import ZoomAPIService

        oauth_credentials = await _get_oauth_credentials_from_db(db, zoom_account_id)
        if oauth_credentials:
            zoom_api = ZoomAPIService(credentials=oauth_credentials)
        else:
            zoom_api = ZoomAPIService(db)

        return await zoom_api.get_user_zak("me")
    except Exception as e:
        logger.error(f"No se pudo obtener el ZAK del anfitrión: {str(e)}")
        return None


@router.post(
    "/generate-signature",
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Generar signature de Zoom",
    description="Genera un JWT signature para autenticarse en una reunión de Zoom usando el Meeting SDK"
)
async def generate_zoom_signature(
    request: ZoomSignatureRequest,
    db: AsyncSession = Depends(get_db),
    current_user: UserModel = Depends(get_current_user_obj)
):
    """
    Genera un JWT signature para el Zoom Meeting SDK

    - **meeting_number**: Número de la reunión de Zoom (puede contener espacios o guiones)
    - **role**: Rol del usuario (0 = participante, 1 = anfitrión)

    Retorna el signature JWT necesario para unirse a la reunión desde el frontend
    """
    # Solo administradores pueden pedir firma de anfitrión: con role=1 se entrega
    # además el ZAK del dueño de la cuenta Zoom, que da control total de la reunión.
    if request.role == 1 and current_user.int_id_rol not in [1, 2]:  # 1=Super Admin, 2=Admin
        logger.warning(
            f"Usuario {current_user.str_username} (rol {current_user.int_id_rol}) "
            f"intentó obtener firma de anfitrión para la reunión {request.meeting_number}"
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo los administradores pueden unirse como anfitrión a una reunión."
        )

    # Y solo de reuniones de su propia unidad
    if request.role == 1:
        number = "".join(ch for ch in str(request.meeting_number) if ch.isdigit())
        result = await db.execute(
            select(MeetingModel.id).where(MeetingModel.int_zoom_meeting_id == int(number or 0))
        )
        meeting_id = result.scalars().first()
        if meeting_id is None:
            if current_user.int_id_rol != 1:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="La reunión no pertenece a tu unidad."
                )
        else:
            await assert_meeting_admin(db, current_user, meeting_id)

    try:
        # Si se especifica zoom_account_id, cargar credenciales de esa cuenta
        zoom_credentials = None
        if request.zoom_account_id:
            zoom_credentials = await _get_sdk_credentials_from_db(db, request.zoom_account_id)
        
        if zoom_credentials:
            zoom_service = ZoomService(credentials=zoom_credentials)
        else:
            zoom_service = ZoomService(db)
        
        # Validar y limpiar el numero de reunion
        clean_meeting_number = zoom_service.validate_meeting_number(request.meeting_number)
        
        # Generar el signature (carga credenciales internamente si no estaban cargadas)
        signature = await zoom_service.generate_signature(
            meeting_number=clean_meeting_number,
            role=request.role,
            expire_hours=2
        )

        # Usar el sdk_key del mismo servicio que generó el JWT para garantizar coherencia
        sdk_key = zoom_service.sdk_key or settings.ZOOM_SDK_KEY

        # Si el rol es anfitrión (1), obtener el ZAK del host para poder INICIAR la
        # reunión. Sin el ZAK, el SDK muestra "esperando a que el anfitrión inicie".
        zak = None
        if request.role == 1:
            if not request.zoom_account_id:
                logger.warning(
                    "Firma de anfitrión pedida sin zoom_account_id: el ZAK se resolverá "
                    "con la primera cuenta configurada y puede no ser la de esta reunión."
                )

            zak = await _get_host_zak(db, request.zoom_account_id)
            if not zak:
                # Sin ZAK el SDK entra como participante: sin grabación, sin encuestas
                # y en sala de espera. Es preferible fallar visible que degradar mudo.
                logger.error(
                    "No se obtuvo ZAK del anfitrión para la cuenta "
                    f"{request.zoom_account_id}; no se entrega firma de host."
                )
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=(
                        "No se pudo obtener el token de anfitrión (ZAK) de la cuenta Zoom. "
                        "Verifique las credenciales OAuth de la cuenta y que la app "
                        "Server-to-Server tenga el scope 'user:read:token' "
                        "(o 'user:read:token:admin')."
                    )
                )

        # Preparar la respuesta
        response_data = ZoomSignatureResponse(
            signature=signature,
            meeting_number=clean_meeting_number,
            role=request.role,
            expires_in=7200,  # 2 horas en segundos
            sdk_key=sdk_key,
            zak=zak
        )
        
        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message="Signature generado exitosamente",
            data=response_data.dict()
        )
        
    except HTTPException:
        raise
    except ValueError as e:
        logger.error(f"Error de validación al generar signature: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.error(f"Error inesperado al generar signature: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al generar el signature de Zoom"
        )


@router.post(
    "/extract-meeting-info",
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Extraer información de una URL de Zoom",
    description="Extrae el número de reunión y contraseña de una URL de Zoom"
)
async def extract_meeting_info(request: ZoomMeetingInfoRequest):
    """
    Extrae información de una URL de Zoom
    
    - **zoom_url**: URL completa de la reunión de Zoom
    
    Retorna el número de reunión y contraseña extraídos de la URL
    """
    try:
        zoom_service = ZoomService()
        
        # Extraer información de la URL
        meeting_number = zoom_service.extract_meeting_number_from_url(request.zoom_url)
        password = zoom_service.extract_password_from_url(request.zoom_url)
        
        is_valid = meeting_number is not None
        
        response_data = ZoomMeetingInfoResponse(
            meeting_number=meeting_number,
            password=password,
            is_valid=is_valid
        )
        
        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message="Información extraída exitosamente" if is_valid else "No se pudo extraer información de la URL",
            data=response_data.dict()
        )
        
    except Exception as e:
        logger.error(f"Error al extraer información de la URL: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error al procesar la URL de Zoom"
        )


@router.get(
    "/config",
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Obtener configuración de Zoom SDK",
    description="Obtiene la configuración pública necesaria para inicializar el Zoom SDK en el frontend"
)
async def get_zoom_config(
    db: AsyncSession = Depends(get_db),
    zoom_account_id: int = None
):
    """
    Obtiene la configuracion publica de Zoom SDK
    
    Retorna unicamente el SDK Key (informacion publica) necesaria para el frontend.
    El SDK Secret NUNCA debe exponerse al frontend.
    Busca primero en base de datos, luego en variables de entorno como fallback.
    Si se especifica zoom_account_id, retorna las credenciales de esa cuenta.
    """
    # Intentar obtener desde BD (fuente principal)
    sdk_key = await _get_sdk_key_from_db(db, zoom_account_id)
    
    # Fallback a .env
    if not sdk_key:
        sdk_key = settings.ZOOM_SDK_KEY
    
    if not sdk_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Configuración de Zoom SDK no disponible. Configure las credenciales desde el panel de Super Admin."
        )
    
    return SuccessResponse(
        success=True,
        status_code=status.HTTP_200_OK,
        message="Configuración obtenida exitosamente",
        data={
            "sdk_key": sdk_key,
            "language": "es-ES"
        }
    )

