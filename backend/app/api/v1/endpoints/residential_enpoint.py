from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel, Field
from typing import Optional
import asyncio
import redis.asyncio as aioredis
from app.core.config import settings

from app.core.database import get_db
from app.core.exceptions import ServiceException
from app.schemas.responses_schema import SuccessResponse

from app.schemas.residential_unit_schema import ResidentialUnitCreate, ResidentialUnitUpdate, ResidentialUnitResponse
from app.services.residential_unit_service import ResidentialUnitService

from app.schemas.resident_update_schema import ResidentUpdate
from app.core.exceptions import ResourceNotFoundException
from app.auth.auth import get_current_user
from app.auth.permissions import (
    ADMIN, SUPER_ADMIN, admin_unit_ids, assert_unit_admin, authorize_stream, get_actor,
    require_resident_admin, require_unit_admin, require_super_admin, require_residential_unit_admin,
)
from app.services.user_service import UserService
from app.celery_app import celery_app

import logging
class ResendCredentialsRequest(BaseModel):
    frontend_url: Optional[str] = Field(None, description="URL base del frontend para construir auto-login URL")


router = APIRouter()
sse_router = APIRouter()

@router.get(
    "/units",
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Obtener unidades residenciales",
    description="Obtiene todas las unidades residenciales"
)
async def get_residential_units(
    db: AsyncSession = Depends(get_db),
    actor=Depends(get_actor),
):
    """Obtiene todas las unidades residenciales"""
    if actor.int_id_rol not in (SUPER_ADMIN, ADMIN):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No tienes permisos")
    try:
        residential_unit_service = ResidentialUnitService(db)
        residential_units = await residential_unit_service.get_residential_units()
        if actor.int_id_rol == ADMIN:
            own = await admin_unit_ids(db, actor.id)
            residential_units = [ru for ru in residential_units if ru.id in own]

        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message="Unidades residenciales obtenidas correctamente",
            data=[ResidentialUnitResponse.from_orm(ru).dict() for ru in residential_units]
        )
    except Exception as e:
        raise ServiceException(
            message=f"Error al obtener las unidades residenciales: {str(e)}",
            details={"original_error": str(e)}
        )

@router.get(
    "/units/{nit}",
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Obtener una unidad residencial por su NIT",
    description="Obtiene una unidad residencial por su NIT"
)
async def get_residential_unit_by_nit(
    nit: str,
    db: AsyncSession = Depends(get_db),
    actor=Depends(get_actor),
):
    """Obtiene una unidad residencial por su NIT"""
    try:
        residential_unit_service = ResidentialUnitService(db)
        residential_unit = await residential_unit_service.get_residential_unit_by_nit(nit)
        if residential_unit is not None:
            await assert_unit_admin(db, actor, residential_unit.id)
        elif actor.int_id_rol != SUPER_ADMIN:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No tienes permisos")

        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message="Unidad residencial obtenida correctamente",
            data=ResidentialUnitResponse.from_orm(residential_unit).dict()
        )
    except HTTPException:
        raise
    except Exception as e:
        raise ServiceException(
            message=f"Error al obtener la unidad residencial por NIT: {str(e)}",
            details={"original_error": str(e)}
        )

@router.post(
  "/create_unit",
  dependencies=[Depends(require_super_admin)],
  response_model=SuccessResponse,
  status_code=status.HTTP_201_CREATED,
  summary="Crear una unidad residencial",
  description="Crea una unidad residencial"
)
async def create_residential_unit(
    residential_unit_data: ResidentialUnitCreate,
    db: AsyncSession = Depends(get_db)
):
    """Crea una unidad residencial"""
    try:
        residential_unit_service = ResidentialUnitService(db)
        residential_unit = await residential_unit_service.create_residential_unit(residential_unit_data)

        return SuccessResponse(
            success=True,
            status_code=status.HTTP_201_CREATED,
            message="Unidad residencial creada correctamente",
            data=ResidentialUnitResponse.from_orm(residential_unit).dict()
        )
    except Exception as e:
        raise ServiceException(
            message=f"Error al crear la unidad residencial: {str(e)}",
            details={"original_error": str(e)}
        )

@router.put(
  "/units/{unit_id}",
  dependencies=[Depends(require_super_admin)],
  response_model=SuccessResponse,
  status_code=status.HTTP_200_OK,
  summary="Actualizar una unidad residencial",
  description="Actualiza los datos propios de una unidad residencial"
)
async def update_residential_unit(
    unit_id: int,
    residential_unit_data: ResidentialUnitUpdate,
    db: AsyncSession = Depends(get_db)
):
    """Actualiza una unidad residencial"""
    try:
        residential_unit_service = ResidentialUnitService(db)
        residential_unit = await residential_unit_service.update_residential_unit(unit_id, residential_unit_data)

        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message="Unidad residencial actualizada correctamente",
            data=ResidentialUnitResponse.from_orm(residential_unit).dict()
        )
    except (ResourceNotFoundException, HTTPException, ServiceException):
        raise
    except Exception as e:
        raise ServiceException(
            message=f"Error al actualizar la unidad residencial: {str(e)}",
            details={"original_error": str(e)}
        )

@router.get(
    "/units/{residential_unit_id}/residents",
    dependencies=[Depends(require_residential_unit_admin)],
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Obtener residentes de una unidad residencial",
    description="Obtiene todos los residentes de una unidad residencial específica"
)
async def get_residents_by_residential_unit(
    residential_unit_id: int,
    db: AsyncSession = Depends(get_db)
):
    """Obtiene todos los residentes de una unidad residencial"""
    try:
        residential_unit_service = ResidentialUnitService(db)
        residents = await residential_unit_service.get_residents_by_residential_unit(residential_unit_id)

        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message="Residentes obtenidos correctamente",
            data=residents
        )
    except Exception as e:
        raise ServiceException(
            message=f"Error al obtener los residentes de la unidad residencial: {str(e)}",
            details={"original_error": str(e)}
        )

@router.get(
    "/available-users",
    dependencies=[Depends(require_super_admin)],
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Obtener usuarios disponibles para asignar",
    description="Obtiene todos los usuarios que NO tienen una unidad residencial asociada. Útil para seleccionar personal administrativo."
)
async def get_available_users(
    db: AsyncSession = Depends(get_db)
):
    """
    Obtiene usuarios sin unidad residencial asociada.
    Estos usuarios están disponibles para ser asignados como personal administrativo
    de una nueva unidad residencial.
    """
    try:
        residential_unit_service = ResidentialUnitService(db)
        users = await residential_unit_service.get_users_without_residential_unit()

        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message=f"Se encontraron {len(users)} usuarios disponibles",
            data=users
        )
    except Exception as e:
        raise ServiceException(
            message=f"Error al obtener usuarios disponibles: {str(e)}",
            details={"original_error": str(e)}
        )
        
@router.put(
    "/units/{unit_id}/residents/{user_id}",
    dependencies=[Depends(require_resident_admin)],
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Actualizar copropietario",
    description="Actualiza los datos de un copropietario"
)
async def update_resident(
    unit_id: int,
    user_id: int,
    resident_data: ResidentUpdate,
    current_user: str = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Actualiza un copropietario"""
    try:
        # Verificar permisos
        user_service = UserService(db)
        current_user_data = await user_service.get_user_by_username(current_user)
        
        if current_user_data.int_id_rol not in [1, 2]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos"
            )
        
        residential_unit_service = ResidentialUnitService(db)
        update_dict = resident_data.model_dump(exclude_unset=True, exclude_none=True)
        
        if not update_dict:
            raise ServiceException(
                message="No hay datos para actualizar",
                details={}
            )
        
        updated_resident = await residential_unit_service.update_resident(
            user_id=user_id,
            unit_id=unit_id,
            update_data=update_dict
        )
        
        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message="Copropietario actualizado exitosamente",
            data=updated_resident
        )
        
    except (ResourceNotFoundException, HTTPException, ServiceException):
        raise
    except Exception as e:
        raise ServiceException(
            message=f"Error: {str(e)}",
            details={"original_error": str(e)}
        )

@router.delete(
    "/units/{unit_id}/residents/{user_id}",
    dependencies=[Depends(require_resident_admin)],
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Eliminar copropietario",
    description="Elimina un copropietario de una unidad residencial"
)
async def delete_resident(
    unit_id: int,
    user_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: str = Depends(get_current_user)  # Es un string (username)
):
    """Elimina un copropietario"""
    try:
        from sqlalchemy import select
        from app.models.user_model import UserModel
        
        residential_unit_service = ResidentialUnitService(db)
        
        # OBTENER EL ROL DEL USUARIO ACTUAL
        # Buscar el usuario por username para obtener su rol
        query = select(UserModel).where(UserModel.str_username == current_user)
        result = await db.execute(query)
        user = result.scalar_one_or_none()
        
        # Si no se encuentra el usuario o no está autenticado, usar rol 3 por defecto
        deleting_user_role = user.int_id_rol if user else 3
        
        # Llamar al servicio con el rol
        await residential_unit_service.delete_resident(
            user_id=user_id,
            unit_id=unit_id,
            deleting_user_role=deleting_user_role
        )
        
        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message="Usuario eliminado exitosamente",
            data=None
        )
    except ResourceNotFoundException as e:
        raise
    except ServiceException as e:
        raise
    except Exception as e:
        raise ServiceException(
            message=f"Error al eliminar el usuario: {str(e)}",
            details={"original_error": str(e)}
        )
        
@router.post(
    "/units/{unit_id}/residents",
    dependencies=[Depends(require_unit_admin)],
    response_model=SuccessResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Crear copropietario",
    description="Crea un nuevo copropietario para una unidad residencial"
)
async def create_resident(
    unit_id: int,
    resident_data: ResidentUpdate,
    current_user: str = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Crea un nuevo copropietario para una unidad residencial"""
    try:
        # Verificar permisos (Super Admin o Admin)
        user_service = UserService(db)
        current_user_data = await user_service.get_user_by_username(current_user)
        
        if current_user_data.int_id_rol not in [1, 2]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos para crear copropietarios"
            )
        
        residential_unit_service = ResidentialUnitService(db)
        
        # Validar que vengan los datos obligatorios
        if not resident_data.firstname or not resident_data.lastname or not resident_data.email or not resident_data.apartment_number:
            raise ServiceException(
                message="Datos incompletos: firstname, lastname, email y apartment_number son obligatorios",
                details={}
            )
        
        # Crear el copropietario
        new_resident = await residential_unit_service.create_resident(
            unit_id=unit_id,
            resident_data=resident_data.model_dump(exclude_unset=True, exclude_none=False),
            frontend_url=resident_data.frontend_url
        )
        
        return SuccessResponse(
            success=True,
            status_code=status.HTTP_201_CREATED,
            message="Copropietario creado exitosamente",
            data=new_resident
        )
        
    except (ResourceNotFoundException, HTTPException, ServiceException):
        raise
    except Exception as e:
        raise ServiceException(
            message=f"Error al crear copropietario: {str(e)}",
            details={"original_error": str(e)}
        )

@router.post(
    "/units/{unit_id}/residents/{user_id}/resend-credentials",
    dependencies=[Depends(require_resident_admin)],
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Reenviar credenciales por correo",
    description="Envía las credenciales de acceso al copropietario por correo electrónico"
)
async def resend_credentials(
    unit_id: int,
    user_id: int,
    request: ResendCredentialsRequest,
    current_user: str = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Reenvía las credenciales de acceso por correo via Celery"""
    try:
        user_service = UserService(db)
        current_user_data = await user_service.get_user_by_username(current_user)
        
        if current_user_data.int_id_rol not in [1, 2]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos para enviar credenciales"
            )
        
        celery_app.send_task(
            'app.tasks.email_tasks.send_single_credential_email',
            args=[user_id, unit_id],
            kwargs={'frontend_url': request.frontend_url},
            queue='email_tasks'
        )
        
        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message="Credenciales enviadas exitosamente",
            data={'sent_to_queue': True, 'user_id': user_id}
        )
        
    except (ResourceNotFoundException, HTTPException, ServiceException):
        raise
    except Exception as e:
        raise ServiceException(
            message=f"Error al enviar credenciales: {str(e)}",
            details={"original_error": str(e)}
        )


@router.delete(
    "/units/{unit_id}",
    response_model=SuccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Eliminar unidad residencial",
    description="Elimina una unidad residencial y todos sus datos asociados (reuniones, usuarios, encuestas, etc.)"
)
async def delete_residential_unit(
    unit_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: str = Depends(get_current_user)
):
    """Elimina una unidad residencial completamente"""
    try:
        from app.services.user_service import UserService
        from sqlalchemy import select
        from app.models.user_model import UserModel
        
        # Verificar permisos del usuario actual
        user_service = UserService(db)
        current_user_data = await user_service.get_user_by_username(current_user)
        
        # Solo Super Admin (rol 1) puede eliminar unidades residenciales
        if current_user_data.int_id_rol != 1:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="No tienes permisos para eliminar unidades residenciales"
            )
        
        # Obtener la unidad residencial
        residential_unit_service = ResidentialUnitService(db)
        unit = await residential_unit_service.get_residential_unit_by_id(unit_id)
        
        if not unit:
            raise ResourceNotFoundException(f"No se encontró la unidad residencial con ID {unit_id}")
        
        # Eliminar la unidad (las reuniones se eliminan en cascada automáticamente)
        await residential_unit_service.delete_residential_unit(unit_id)
        
        return SuccessResponse(
            success=True,
            status_code=status.HTTP_200_OK,
            message=f"Unidad residencial '{unit.str_name}' eliminada exitosamente",
            data={"unit_id": unit_id, "unit_name": unit.str_name}
        )
        
    except (ResourceNotFoundException, HTTPException, ServiceException):
        raise
    except Exception as e:
        raise ServiceException(
            message=f"Error al eliminar la unidad residencial: {str(e)}",
            details={"original_error": str(e)}
        )


@sse_router.get(
    "/units/{unit_id}/residents/events",
    summary="SSE: eventos de copropietarios de una unidad",
    description="Stream SSE. Token como query param porque EventSource no soporta headers custom.",
    tags=["Residentes SSE"],
)
async def residents_events(unit_id: int, token: str):
    username = await authorize_stream(token, assert_unit_admin, unit_id)

    async def event_generator():
        r = await aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        pubsub = r.pubsub()
        channel = f"residents:unit:{unit_id}"
        await pubsub.subscribe(channel)
        import logging as _log
        _log.getLogger(__name__).info(f"[SSE] '{username}' suscrito a {channel}")
        try:
            while True:
                # Espera hasta 15 s; sin mensajes, envía un heartbeat para que
                # los proxys no corten la conexión.
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=15.0)
                if msg is None:
                    yield ": heartbeat\n\n"
                    continue
                if msg["type"] == "message":
                    yield f"data: {msg['data']}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            await pubsub.unsubscribe(channel)
            await r.aclose()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )