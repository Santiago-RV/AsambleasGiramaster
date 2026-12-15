"""
Autorización por rol y unidad residencial.

Super Administrador (rol 1): acceso a todas las unidades.
Administrador (rol 2): solo las unidades donde está marcado como administrador.
"""
from typing import Iterable

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.auth import authenticate, get_current_user
from app.core.database import get_db, AsyncSessionLocal
from app.models.meeting_invitation_model import MeetingInvitationModel
from app.models.meeting_model import MeetingModel
from app.models.user_model import UserModel
from app.models.user_residential_unit_model import UserResidentialUnitModel

SUPER_ADMIN = 1
ADMIN = 2


def _forbidden(detail: str = "No tienes permisos para realizar esta acción") -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


async def get_actor(
    current_user: str = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserModel:
    """Usuario autenticado como objeto UserModel."""
    result = await db.execute(select(UserModel).where(UserModel.str_username == current_user))
    actor = result.scalar_one_or_none()
    if not actor:
        raise _forbidden()
    return actor


async def admin_unit_ids(db: AsyncSession, user_id: int) -> set[int]:
    result = await db.execute(
        select(UserResidentialUnitModel.int_residential_unit_id).where(
            UserResidentialUnitModel.int_user_id == user_id,
            UserResidentialUnitModel.bool_is_admin == True,
        )
    )
    return set(result.scalars().all())


async def assert_unit_admin(db: AsyncSession, actor: UserModel, unit_id: int) -> None:
    if actor.int_id_rol == SUPER_ADMIN:
        return
    if actor.int_id_rol != ADMIN or unit_id not in await admin_unit_ids(db, actor.id):
        raise _forbidden()


async def assert_meeting_admin(db: AsyncSession, actor: UserModel, meeting_id: int) -> None:
    result = await db.execute(
        select(MeetingModel.int_id_residential_unit).where(MeetingModel.id == meeting_id)
    )
    unit_id = result.scalar_one_or_none()
    if unit_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reunión no encontrada")
    await assert_unit_admin(db, actor, unit_id)


async def assert_manages_users(db: AsyncSession, actor: UserModel, user_ids: Iterable[int]) -> None:
    """Un administrador solo puede actuar sobre usuarios de sus unidades."""
    if actor.int_id_rol == SUPER_ADMIN:
        return
    if actor.int_id_rol != ADMIN:
        raise _forbidden()
    units = await admin_unit_ids(db, actor.id)
    result = await db.execute(
        select(UserModel.id, UserModel.int_id_rol, UserResidentialUnitModel.int_residential_unit_id)
        .outerjoin(UserResidentialUnitModel, UserResidentialUnitModel.int_user_id == UserModel.id)
        .where(UserModel.id.in_(list(user_ids)))
    )
    allowed, found = set(), set()
    for user_id, rol, unit_id in result.all():
        found.add(user_id)
        if rol != SUPER_ADMIN and unit_id in units:
            allowed.add(user_id)
    if found - allowed:
        raise _forbidden("No tienes permisos sobre usuarios de otra unidad")


async def assert_meeting_participant(db: AsyncSession, actor: UserModel, meeting_id: int) -> None:
    """Invitado a la reunión, miembro de su unidad o super administrador."""
    if actor.int_id_rol == SUPER_ADMIN:
        return
    invited = await db.execute(
        select(MeetingInvitationModel.id).where(
            MeetingInvitationModel.int_meeting_id == meeting_id,
            MeetingInvitationModel.int_user_id == actor.id,
        )
    )
    if invited.scalars().first() is not None:
        return
    member = await db.execute(
        select(UserResidentialUnitModel.id)
        .join(MeetingModel, MeetingModel.int_id_residential_unit == UserResidentialUnitModel.int_residential_unit_id)
        .where(MeetingModel.id == meeting_id, UserResidentialUnitModel.int_user_id == actor.id)
    )
    if member.scalars().first() is None:
        raise _forbidden()


async def authorize_stream(token: str, check, resource_id: int) -> str:
    """
    Autoriza un canal SSE (el token llega por query). La sesión de base de datos
    se libera antes de empezar a transmitir.
    """
    async with AsyncSessionLocal() as db:
        actor = await authenticate(token, db)
        await check(db, actor, resource_id)
        return actor.str_username


# ----- Dependencias para rutas (toman los ids del path) -----

async def require_super_admin(actor: UserModel = Depends(get_actor)) -> None:
    if actor.int_id_rol != SUPER_ADMIN:
        raise _forbidden()


async def require_residential_unit_admin(
    residential_unit_id: int,
    actor: UserModel = Depends(get_actor),
    db: AsyncSession = Depends(get_db),
) -> None:
    await assert_unit_admin(db, actor, residential_unit_id)

async def require_meeting_admin(
    meeting_id: int,
    actor: UserModel = Depends(get_actor),
    db: AsyncSession = Depends(get_db),
) -> None:
    await assert_meeting_admin(db, actor, meeting_id)


async def require_unit_admin(
    unit_id: int,
    actor: UserModel = Depends(get_actor),
    db: AsyncSession = Depends(get_db),
) -> None:
    await assert_unit_admin(db, actor, unit_id)


async def require_resident_admin(
    unit_id: int,
    user_id: int,
    actor: UserModel = Depends(get_actor),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Administra la unidad y el usuario pertenece a ella."""
    await assert_unit_admin(db, actor, unit_id)
    result = await db.execute(
        select(UserModel.int_id_rol)
        .join(UserResidentialUnitModel, UserResidentialUnitModel.int_user_id == UserModel.id)
        .where(UserModel.id == user_id, UserResidentialUnitModel.int_residential_unit_id == unit_id)
    )
    target_role = result.scalars().first()
    if target_role is None:
        raise _forbidden("El usuario no pertenece a esta unidad")
    if actor.int_id_rol != SUPER_ADMIN and target_role == SUPER_ADMIN:
        raise _forbidden()
