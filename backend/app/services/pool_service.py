from decimal import Decimal
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_, text, or_
from sqlalchemy.orm import selectinload
from typing import List, Optional
from datetime import datetime, timedelta
from app.utils.timezone_utils import colombia_now
import secrets
import string
import json
import logging
import redis.asyncio as aioredis
from app.core.config import settings

logger = logging.getLogger(__name__)

from app.models.poll_model import PollModel
from app.models.poll_response_model import PollResponseModel
from app.models.poll_option_model import PollOptionModel
from app.schemas.poll_schema import PollCreate, PollUpdate
from app.schemas.pool_response_schema import PollResponseCreate
from app.core.exceptions import (
    UserNotFoundException,
    ValidationException,
    BusinessLogicException,
    UnauthorizedException
)

class PollService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _generate_poll_code(self) -> str:
        """Genera un código único para la encuesta"""
        return ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))

    async def _publish_poll_event(self, meeting_id: int, event_type: str, poll_id: int) -> None:
        try:
            r = await aioredis.from_url(settings.REDIS_URL, decode_responses=True)
            await r.publish(
                f"polls:meeting:{meeting_id}",
                json.dumps({"type": event_type, "poll_id": poll_id})
            )
            await r.aclose()
        except Exception as e:
            logger.warning(f"[SSE] No se pudo publicar en Redis: {e}")

    async def _verify_admin_permissions(self, meeting_id: int, user_id: int):
        """Verifica que el usuario sea administrador de la reunión y que la reunión esté en horario válido"""
        from app.models.meeting_model import MeetingModel
        from app.core.logging_config import get_logger

        logger = get_logger(__name__)

        result = await self.db.execute(
            select(MeetingModel)
            .where(MeetingModel.id == meeting_id)
        )
        meeting = result.scalar_one_or_none()

        if not meeting:
            raise UserNotFoundException(
                message="La reunión no existe",
                error_code="MEETING_NOT_FOUND"
            )

        # Verificar que el usuario sea el organizador o el líder de la reunión
        if meeting.int_organizer_id != user_id and meeting.int_meeting_leader_id != user_id:
            raise UnauthorizedException(
                message="No tienes permisos para administrar encuestas de esta reunión",
                error_code="INSUFFICIENT_PERMISSIONS"
            )

        # ============================================
        # VALIDACIONES TEMPORALES DESHABILITADAS PARA PRUEBAS
        # ============================================
        # Todas las validaciones de tiempo están comentadas para permitir
        # crear encuestas en cualquier momento para propósitos de testing

        logger.info(f"📅 Verificando acceso a reunión ID {meeting_id}")
        logger.info(f"   ⚠️ MODO PRUEBAS: Validaciones temporales deshabilitadas")
        logger.info(f"  Acceso permitido para crear encuestas (sin validaciones)")

        # COMENTADO: Verificación de reunión finalizada
        # now = colombia_now()
        # ONE_HOUR = timedelta(hours=1)
        # logger.info(f"   Hora actual: {now}")
        # logger.info(f"   Hora programada: {meeting.dat_schedule_date}")
        # logger.info(f"   Finalizó: {meeting.dat_actual_end_time}")

        # if meeting.dat_actual_end_time:
        #     raise BusinessLogicException(
        #         message="No se pueden crear encuestas para reuniones finalizadas",
        #         error_code="MEETING_ENDED"
        #     )

        # COMENTADO: Verificación de ventana de 1 hora antes
        # schedule_date_naive = meeting.dat_schedule_date
        # if hasattr(schedule_date_naive, 'tzinfo') and schedule_date_naive.tzinfo is not None:
        #     schedule_date_naive = schedule_date_naive.replace(tzinfo=None)

        # time_difference = schedule_date_naive - now
        # logger.info(f"   Diferencia de tiempo: {time_difference}")
        # logger.info(f"   Diferencia en horas: {time_difference.total_seconds() / 3600:.2f}")

        # if time_difference > ONE_HOUR:
        #     hours_until = time_difference.total_seconds() / 3600
        #     raise BusinessLogicException(
        #         message=f"Solo puedes crear encuestas desde 1 hora antes del inicio programado. Faltan {hours_until:.1f} horas.",
        #         error_code="MEETING_NOT_ACCESSIBLE_YET"
        #     )

    async def create_poll(self, poll_data: PollCreate, user_id: int) -> PollModel:
        """Crea una nueva encuesta con sus opciones"""
        # Verificar permisos de administrador
        await self._verify_admin_permissions(poll_data.int_meeting_id, user_id)

        # Generar código único
        poll_code = self._generate_poll_code()
        while await self._poll_code_exists(poll_code):
            poll_code = self._generate_poll_code()

        # Crear encuesta
        db_poll = PollModel(
            int_meeting_id=poll_data.int_meeting_id,
            str_poll_code=poll_code,
            str_title=poll_data.str_title,
            str_description=poll_data.str_description,
            str_poll_type=poll_data.str_poll_type,
            bln_is_anonymous=poll_data.bln_is_anonymous,
            bln_requires_quorum=poll_data.bln_requires_quorum,
            dec_minimum_quorum_percentage=poll_data.dec_minimum_quorum_percentage,
            bln_allows_abstention=poll_data.bln_allows_abstention,
            int_max_selections=poll_data.int_max_selections,
            int_duration_minutes=poll_data.int_duration_minutes,
            dat_started_at=None,
            dat_ended_at=None,
            str_status='draft',
            created_by=user_id,
            updated_by=user_id
        )
        
        self.db.add(db_poll)
        await self.db.flush()

        # Crear opciones
        for idx, option_data in enumerate(poll_data.options):
            db_option = PollOptionModel(
                int_poll_id=db_poll.id,
                str_option_text=option_data.str_option_text,
                int_option_order=option_data.int_option_order if hasattr(option_data, 'int_option_order') else idx,
                bln_is_active=True,
                int_votes_count=0,
                dec_weight_total=0.0,
                dec_percentage=0.0
            )
            self.db.add(db_option)

        await self.db.commit()
        await self.db.refresh(db_poll)
        
        # Cargar relaciones
        result = await self.db.execute(
            select(PollModel)
            .options(selectinload(PollModel.options))
            .where(PollModel.id == db_poll.id)
        )
        return result.scalar_one()

    async def _poll_code_exists(self, poll_code: str) -> bool:
        """Verifica si un código de encuesta ya existe"""
        result = await self.db.execute(
            select(PollModel).where(PollModel.str_poll_code == poll_code)
        )
        return result.scalar_one_or_none() is not None

    async def get_poll_by_id(self, poll_id: int) -> Optional[PollModel]:
        """Obtiene una encuesta por ID"""
        result = await self.db.execute(
            select(PollModel)
            .options(selectinload(PollModel.options), selectinload(PollModel.responses))
            .where(PollModel.id == poll_id)
        )
        return result.scalar_one_or_none()

    async def get_poll_by_code(self, poll_code: str) -> Optional[PollModel]:
        """Obtiene una encuesta por código"""
        result = await self.db.execute(
            select(PollModel)
            .options(selectinload(PollModel.options), selectinload(PollModel.responses))
            .where(PollModel.str_poll_code == poll_code)
        )
        return result.scalar_one_or_none()

    async def get_polls_by_meeting(self, meeting_id: int) -> List[PollModel]:
        """Obtiene todas las encuestas de una reunión"""
        result = await self.db.execute(
            select(PollModel)
            .options(selectinload(PollModel.options))
            .where(PollModel.int_meeting_id == meeting_id)
            .order_by(PollModel.created_at.desc())
        )
        return result.scalars().all()

    async def start_poll(self, poll_id: int, user_id: int, duration_minutes: Optional[int] = None) -> PollModel:
        """Inicia una encuesta"""
        poll = await self.get_poll_by_id(poll_id)
        if not poll:
            raise UserNotFoundException(
                message="La encuesta no existe",
                error_code="POLL_NOT_FOUND"
            )

        # Verificar permisos de administrador
        await self._verify_admin_permissions(poll.int_meeting_id, user_id)

        if poll.str_status != 'draft':
            raise BusinessLogicException(
                message=f"No se puede iniciar una encuesta en estado {poll.str_status}",
                error_code="INVALID_POLL_STATUS"
            )

        # Actualizar estado
        poll.str_status = 'active'
        poll.dat_started_at = colombia_now()
        
        # Calcular fecha de fin si hay duración
        duration = duration_minutes if duration_minutes else poll.int_duration_minutes
        if duration:
            poll.dat_ended_at = colombia_now() + timedelta(minutes=duration)
            poll.int_duration_minutes = duration

        poll.updated_by = user_id
        
        await self.db.commit()
        await self.db.refresh(poll)

        await self._publish_poll_event(poll.int_meeting_id, "poll_started", poll.id)

        return poll

    async def auto_close_poll(self, poll_id: int) -> PollModel:
        """Cierra automáticamente una encuesta expirada por tiempo (sin requerir permisos de admin)"""
        poll = await self.get_poll_by_id(poll_id)
        if not poll or poll.str_status != 'active':
            return poll  # Ya cerrada o no existe; idempotente

        poll.str_status = 'closed'
        # dat_ended_at ya tiene el timestamp configurado; no lo sobreescribimos
        await self._register_delegation_votes(poll_id, poll.int_meeting_id)
        await self._calculate_poll_statistics(poll_id)
        await self.db.commit()
        await self.db.refresh(poll)
        await self._publish_poll_event(poll.int_meeting_id, "poll_ended", poll.id)
        return poll

    async def end_poll(self, poll_id: int, user_id: int) -> PollModel:
        """Finaliza una encuesta"""
        poll = await self.get_poll_by_id(poll_id)
        if not poll:
            raise UserNotFoundException(
                message="La encuesta no existe",
                error_code="POLL_NOT_FOUND"
            )

        await self._verify_admin_permissions(poll.int_meeting_id, user_id)

        if poll.str_status != 'active':
            raise BusinessLogicException(
                message=f"No se puede finalizar una encuesta en estado {poll.str_status}",
                error_code="INVALID_POLL_STATUS"
            )

        poll.str_status = 'closed'
        poll.dat_ended_at = colombia_now()
        poll.updated_by = user_id

        # Registrar votos por delegación ANTES de calcular estadísticas
        await self._register_delegation_votes(poll_id, poll.int_meeting_id)

        await self._calculate_poll_statistics(poll_id)

        await self.db.commit()
        await self.db.refresh(poll)

        await self._publish_poll_event(poll.int_meeting_id, "poll_ended", poll.id)

        return poll

    async def submit_response(self, poll_id: int, user_id: Optional[int], response_data: PollResponseCreate,
                             ip_address: str, user_agent: str) -> PollResponseModel:
        """Registra una respuesta a la encuesta"""
        poll = await self.get_poll_by_id(poll_id)
        if not poll:
            raise UserNotFoundException(
                message="La encuesta no existe",
                error_code="POLL_NOT_FOUND"
            )

        if poll.str_status != 'active':
            raise BusinessLogicException(
                message="La encuesta no está activa",
                error_code="POLL_NOT_ACTIVE"
            )

        # Verificar si la encuesta ha expirado por tiempo límite
        if poll.dat_ended_at and colombia_now() > poll.dat_ended_at:
            raise BusinessLogicException(
                message="La encuesta ha expirado por tiempo límite",
                error_code="POLL_EXPIRED"
            )

        # Verificar que el usuario esté presente en la reunión (presencial o virtual)
        if user_id and poll.int_meeting_id:
            from app.models.meeting_invitation_model import MeetingInvitationModel
            # La invitación es la fuente de asistencia: la marcan todas las vías
            # de ingreso (usuario y contraseña, QR, enlace automático y delegación).
            invitation_result = await self.db.execute(
                select(MeetingInvitationModel).where(
                    and_(
                        MeetingInvitationModel.int_meeting_id == poll.int_meeting_id,
                        MeetingInvitationModel.int_user_id == user_id
                    )
                ).limit(1)
            )
            invitation = invitation_result.scalar_one_or_none()
            if not invitation or not invitation.bln_actually_attended:
                raise BusinessLogicException(
                    message="No puedes votar porque no estás registrado como presente en esta reunión.",
                    error_code="USER_NOT_PRESENT"
                )

            # Verificar que el usuario no esté marcado como ausente
            if invitation.bln_marked_absent:
                raise BusinessLogicException(
                    message="No puedes votar porque estás marcado como ausente en esta reunión.",
                    error_code="USER_MARKED_ABSENT"
                )

        # Verificar si ya votó (aplica para todos los tipos, incluidas anónimas)
        # En tipo multiple llegan todas las opciones juntas; el resto es un solo voto
        option_ids = [response_data.int_option_id]
        if poll.str_poll_type == 'multiple' and not response_data.bln_is_abstention and response_data.int_option_ids:
            option_ids = list(dict.fromkeys(response_data.int_option_ids))
            max_selections = poll.int_max_selections or 1
            if len(option_ids) > max_selections:
                raise ValidationException(
                    message=f"Solo puedes seleccionar hasta {max_selections} opciones",
                    error_code="TOO_MANY_OPTIONS"
                )
        answers = [response_data.model_copy(update={"int_option_id": option_id}) for option_id in option_ids]

        if user_id and await self._user_has_voted(poll_id, user_id):
            raise BusinessLogicException(
                message="Ya has votado en esta encuesta",
                error_code="ALREADY_VOTED"
            )

        # Validar todas las respuestas antes de guardar alguna
        for answer in answers:
            await self._validate_response(poll, answer)

        # Obtener peso de votación del usuario (si está autenticado, sino 1.0)
        if user_id:
            voting_weight = await self._get_user_voting_weight(user_id, poll.int_meeting_id)
            await self._assert_not_voted_by_delegate(poll, user_id)
            voting_weight -= await self._weight_of_delegators_who_voted(poll, user_id)
        else:
            # Para votos anónimos sin autenticación, peso por defecto
            voting_weight = 1.0

        responded_at = colombia_now()
        db_responses = [
            PollResponseModel(
                int_poll_id=poll_id,
                int_user_id=user_id,
                int_option_id=answer.int_option_id,
                str_response_text=answer.str_response_text,
                dec_response_number=answer.dec_response_number,
                dec_voting_weight=voting_weight,
                bln_is_abstention=answer.bln_is_abstention,
                dat_response_at=responded_at,
                str_ip_address=ip_address,
                str_user_agent=user_agent
            )
            for answer in answers
        ]

        self.db.add_all(db_responses)
        await self.db.commit()
        for db_response in db_responses:
            await self.db.refresh(db_response)

        # Actualizar estadísticas de cada opción
        for answer in answers:
            if answer.int_option_id and not answer.bln_is_abstention:
                await self._update_option_stats(answer.int_option_id, voting_weight)

        return db_responses[0]

    async def _assert_not_voted_by_delegate(self, poll: PollModel, user_id: int):
        """Tras revocar un poder, no se vota de nuevo en lo que el apoderado ya votó por el usuario."""
        from app.models.delegation_history_model import DelegationHistoryModel as History

        result = await self.db.execute(
            select(History.id)
            .join(PollResponseModel, and_(
                PollResponseModel.int_poll_id == poll.id,
                PollResponseModel.int_user_id == History.int_delegate_user_id,
                PollResponseModel.dat_response_at >= History.dat_delegated_at,
                PollResponseModel.dat_response_at <= History.dat_revoked_at,
            ))
            .where(and_(
                History.int_meeting_id == poll.int_meeting_id,
                History.int_delegator_user_id == user_id,
            ))
            .limit(1)
        )
        if result.scalar_one_or_none() is not None:
            raise BusinessLogicException(
                message="Tu apoderado ya votó por ti en esta encuesta",
                error_code="ALREADY_VOTED"
            )

    async def _weight_of_delegators_who_voted(self, poll: PollModel, user_id: int) -> float:
        """Peso de quienes cedieron su poder al usuario pero ya habían votado antes de cederlo."""
        from app.models.meeting_invitation_model import MeetingInvitationModel as Invitation

        voted = select(PollResponseModel.int_user_id).where(PollResponseModel.int_poll_id == poll.id)
        result = await self.db.execute(
            select(func.sum(Invitation.dec_quorum_base)).where(and_(
                Invitation.int_meeting_id == poll.int_meeting_id,
                Invitation.int_delegated_id == user_id,
                Invitation.int_user_id.in_(voted),
            ))
        )
        return float(result.scalar() or 0)

    async def _user_has_voted(self, poll_id: int, user_id: int) -> bool:
        """Verifica si el usuario ya votó en la encuesta (cualquier opción)"""
        result = await self.db.execute(
            select(PollResponseModel)
            .where(and_(
                PollResponseModel.int_poll_id == poll_id,
                PollResponseModel.int_user_id == user_id
            ))
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def _user_has_voted_option(self, poll_id: int, user_id: int, option_id: Optional[int]) -> bool:
        """Verifica si el usuario ya votó por una opción específica (para encuestas tipo multiple)"""
        result = await self.db.execute(
            select(PollResponseModel)
            .where(and_(
                PollResponseModel.int_poll_id == poll_id,
                PollResponseModel.int_user_id == user_id,
                PollResponseModel.int_option_id == option_id
            ))
        )
        return result.scalar_one_or_none() is not None
    
    async def user_has_voted(self, poll_id: int, user_id: int) -> bool:
        """
        Verifica si un usuario ya votó en una encuesta (método público)
        
        Args:
            poll_id: ID de la encuesta
            user_id: ID del usuario
            
        Returns:
            bool: True si ya votó, False si no
        """
        return await self._user_has_voted(poll_id, user_id)

    async def _validate_response(self, poll: PollModel, response_data: PollResponseCreate):
        """Valida la respuesta según el tipo de encuesta"""
        if response_data.bln_is_abstention:
            if not poll.bln_allows_abstention:
                raise ValidationException(
                    message="Esta encuesta no permite abstenciones",
                    error_code="ABSTENTION_NOT_ALLOWED"
                )
            return

        # Validar que al menos un campo de respuesta esté presente
        if not response_data.int_option_id and not response_data.str_response_text and response_data.dec_response_number is None:
            raise ValidationException(
                message="Debe proporcionar una respuesta (opción, texto o número)",
                error_code="RESPONSE_REQUIRED"
            )

        if poll.str_poll_type in ['single', 'multiple']:
            if not response_data.int_option_id:
                raise ValidationException(
                    message="Debe seleccionar una opción",
                    error_code="OPTION_REQUIRED"
                )
            # Verificar que la opción existe y está activa
            option = await self.db.get(PollOptionModel, response_data.int_option_id)
            if not option or option.int_poll_id != poll.id or not option.bln_is_active:
                raise ValidationException(
                    message="Opción inválida",
                    error_code="INVALID_OPTION"
                )

        elif poll.str_poll_type == 'text':
            if not response_data.str_response_text:
                raise ValidationException(
                    message="Debe proporcionar una respuesta de texto",
                    error_code="TEXT_REQUIRED"
                )

        elif poll.str_poll_type == 'numeric':
            if response_data.dec_response_number is None:
                raise ValidationException(
                    message="Debe proporcionar una respuesta numérica",
                    error_code="NUMBER_REQUIRED"
                )

    async def _get_user_voting_weight(self, user_id: int, meeting_id: int) -> float:
        from app.models.meeting_invitation_model import MeetingInvitationModel
        from app.models.meeting_model import MeetingModel
        from app.models.user_model import UserModel
        from app.models.residential_unit_model import ResidentialUnitModel
        from app.models.user_residential_unit_model import UserResidentialUnitModel
        from app.core.logging_config import get_logger

        logger = get_logger(__name__)

        meeting_result = await self.db.execute(
            select(MeetingModel.int_organizer_id, MeetingModel.int_id_residential_unit, MeetingModel.created_by)
            .where(MeetingModel.id == meeting_id)
        )
        meeting_info = meeting_result.one_or_none()
        if not meeting_info:
            raise ValidationException(message="La reunión no existe", error_code="MEETING_NOT_FOUND")

        organizer_id, residential_unit_id, meeting_creator_id = meeting_info
        logger.info(f"🗳️ Peso de votación para user_id={user_id} en meeting_id={meeting_id}")

        # Organizador o creador de la reunión → peso administrativo
        if organizer_id == user_id or meeting_creator_id == user_id:
            logger.info(f"   Usuario es organizador/creador, peso=1.0")
            return 1.0

        # Administrador que creó la unidad residencial → peso administrativo
        user_role_result = await self.db.execute(
            select(UserModel.int_id_rol).where(UserModel.id == user_id)
        )
        user_role_id = user_role_result.scalar_one_or_none()
        if user_role_id == 2:
            ru_creator_result = await self.db.execute(
                select(ResidentialUnitModel.created_by)
                .where(ResidentialUnitModel.id == residential_unit_id)
            )
            if ru_creator_result.scalar_one_or_none() == user_id:
                logger.info(f"   Usuario es administrador de la unidad, peso=1.0")
                return 1.0

        # PRIORIDAD 1: Invitación a la reunión
        invitation_result = await self.db.execute(
            select(
                MeetingInvitationModel.dec_voting_weight,
                MeetingInvitationModel.dec_quorum_base,
                MeetingInvitationModel.int_delegated_id
            )
            .where(and_(
                MeetingInvitationModel.int_meeting_id == meeting_id,
                MeetingInvitationModel.int_user_id == user_id
            ))
            .execution_options(populate_existing=True)
        )
        invitation_data = invitation_result.one_or_none()
        logger.info(f"   Invitación encontrada: {invitation_data}")

        if invitation_data is not None:
            invitation_weight, quorum_base, delegated_id = invitation_data

            # Si delegó su poder → bloquear voto
            if delegated_id is not None:
                logger.warning(f"   🚫 user_id={user_id} delegó a user_id={delegated_id}, voto bloqueado")
                raise BusinessLogicException(
                    message="Has delegado tu poder de votación. No puedes votar directamente.",
                    error_code="VOTE_DELEGATED"
                )

            current_weight = float(invitation_weight)
            base_weight = float(quorum_base)

            # 🔥 REGLA DEFINITIVA:
            # - Si tiene delegaciones recibidas: dec_voting_weight > dec_quorum_base → usar dec_voting_weight
            # - Si es peso normal sin delegaciones: dec_voting_weight == dec_quorum_base → cualquiera
            # - Si dec_voting_weight = 0 sin delegación activa: dato corrupto → usar dec_quorum_base
            if current_weight > 0:
                weight = current_weight
                logger.info(f"   ✅ Peso desde dec_voting_weight: {weight}")
            else:
                weight = base_weight
                logger.warning(
                    f"   ⚠️ dec_voting_weight=0 sin delegación activa. "
                    f"Usando dec_quorum_base={base_weight} para user_id={user_id}"
                )

            return weight

        # PRIORIDAD 2: Peso por defecto en unidad residencial
        user_unit_result = await self.db.execute(
            select(UserResidentialUnitModel.dec_default_voting_weight)
            .where(and_(
                UserResidentialUnitModel.int_user_id == user_id,
                UserResidentialUnitModel.int_residential_unit_id == residential_unit_id
            ))
        )
        default_weight = user_unit_result.scalar_one_or_none()
        if default_weight is not None:
            weight = float(default_weight)
            logger.info(f"   Peso desde unidad residencial: {weight}")
            return weight

        logger.error(f"   ❌ Sin peso válido para user_id={user_id} en meeting_id={meeting_id}")
        raise BusinessLogicException(
            message="No tienes una invitación válida para votar en esta reunión.",
            error_code="NO_VOTING_WEIGHT"
        )

    async def _update_option_stats(self, option_id: int, voting_weight: float):
        """Actualiza las estadísticas de una opción"""
        option = await self.db.get(PollOptionModel, option_id)
        if option:
            option.int_votes_count += 1
            option.dec_weight_total = float(option.dec_weight_total) + voting_weight
            await self.db.commit()

    async def _calculate_poll_statistics(self, poll_id: int):
        """Calcula las estadísticas finales de la encuesta"""
        poll = await self.get_poll_by_id(poll_id)
        if not poll:
            return

        # Calcular totales
        total_weight = sum(float(option.dec_weight_total) for option in poll.options)
        
        # Calcular porcentajes
        for option in poll.options:
            if total_weight > 0:
                option.dec_percentage = (float(option.dec_weight_total) / total_weight) * 100
            else:
                option.dec_percentage = 0.0

        await self.db.commit()
        
    async def _register_delegation_votes(self, poll_id: int, meeting_id: int):
        """
        Al cerrar una encuesta, registra automáticamente votos para los delegantes
        cuyo delegado haya votado y ellos no lo hayan hecho directamente.

        Reglas:
        - Si el delegante YA votó directamente → no hacer nada
        - Si el delegado votó → copiar su voto con el peso original del delegante (dec_quorum_base)
        - Si el delegado no votó o se abstuvo → no registrar nada para el delegante
        """
        from app.models.meeting_invitation_model import MeetingInvitationModel
        from app.models.delegation_history_model import DelegationHistoryModel
        from app.core.logging_config import get_logger

        logger = get_logger(__name__)
        logger.info(f"🗳️ Registrando votos por delegación para poll_id={poll_id}, meeting_id={meeting_id}")

        # 1. Obtener todos los delegantes de esta reunión
        delegantes_result = await self.db.execute(
            select(MeetingInvitationModel).where(
                and_(
                    MeetingInvitationModel.int_meeting_id == meeting_id,
                    MeetingInvitationModel.int_delegated_id.isnot(None),
                    MeetingInvitationModel.str_apartment_number != 'ADMIN'
                )
            )
        )
        delegantes = delegantes_result.scalars().all()

        if not delegantes:
            logger.info("   Sin delegantes en esta reunión, saltando.")
            return

        votos_registrados = 0

        for delegante_inv in delegantes:
            delegante_id = delegante_inv.int_user_id
            delegado_id = delegante_inv.int_delegated_id
            peso_delegante = float(delegante_inv.dec_quorum_base or 0)

            # 2. Verificar que el delegante NO haya votado ya directamente
            ya_voto = await self._user_has_voted(poll_id, delegante_id)
            if ya_voto:
                logger.info(f"   Delegante {delegante_id} ya votó directamente, saltando.")
                continue

            # 3. Buscar el/los voto(s) del delegado (puede ser múltiples en encuestas tipo multiple)
            votos_delegado_result = await self.db.execute(
                select(PollResponseModel).where(
                    and_(
                        PollResponseModel.int_poll_id == poll_id,
                        PollResponseModel.int_user_id == delegado_id
                    )
                )
            )
            votos_delegado = votos_delegado_result.scalars().all()

            if not votos_delegado:
                logger.info(f"   Delegado {delegado_id} no votó, no se registra voto para delegante {delegante_id}.")
                continue

            # Filtrar abstenciones; si solo hay abstención no copiar
            votos_reales = [v for v in votos_delegado if not v.bln_is_abstention]
            if not votos_reales and votos_delegado[0].bln_is_abstention:
                logger.info(f"   Delegado {delegado_id} se abstuvo, no se copia voto para delegante {delegante_id}.")
                continue

            # 3.5. Verificar que la delegación YA estaba activa cuando el delegado votó.
            # Si la delegación se registró DESPUÉS de que el delegado emitió su voto,
            # esta encuesta no debe contarle el voto al delegante (aunque la encuesta
            # se haya cerrado más tarde, ya con la delegación activa).
            primer_voto_delegado_at = min(v.dat_response_at for v in votos_reales)
            delegacion_result = await self.db.execute(
                select(DelegationHistoryModel).where(
                    and_(
                        DelegationHistoryModel.int_meeting_id == meeting_id,
                        DelegationHistoryModel.int_delegator_user_id == delegante_id,
                        DelegationHistoryModel.int_delegate_user_id == delegado_id,
                        DelegationHistoryModel.dat_delegated_at <= primer_voto_delegado_at,
                        or_(
                            DelegationHistoryModel.dat_revoked_at.is_(None),
                            DelegationHistoryModel.dat_revoked_at >= primer_voto_delegado_at,
                        ),
                    )
                )
            )
            if not delegacion_result.scalars().first():
                logger.info(
                    f"   Delegación de {delegante_id} a {delegado_id} fue POSTERIOR al voto del delegado, "
                    f"no se copia voto para poll {poll_id}."
                )
                continue

            # 4. Registrar voto(s) del delegante copiando las opciones del delegado.
            # El delegado votó con el peso de ambos: el del delegante se le resta aquí
            # para que quede en la fila del delegante y no se cuente dos veces.
            for voto_delegado in votos_reales:
                voto_delegado.dec_voting_weight = max(
                    voto_delegado.dec_voting_weight - delegante_inv.dec_quorum_base, Decimal("0")
                )
                voto_delegante = PollResponseModel(
                    int_poll_id=poll_id,
                    int_user_id=delegante_id,
                    int_option_id=voto_delegado.int_option_id,
                    str_response_text=voto_delegado.str_response_text,
                    dec_response_number=voto_delegado.dec_response_number,
                    dec_voting_weight=peso_delegante,
                    bln_is_abstention=False,
                    dat_response_at=colombia_now(),
                    str_ip_address="delegation",
                    str_user_agent="delegation"
                )
                self.db.add(voto_delegante)

            # Las estadísticas de cada opción no cambian: la suma de las filas es la misma

            votos_registrados += len(votos_reales)
            logger.info(
                f"   ✅ {len(votos_reales)} voto(s) registrado(s): delegante={delegante_id}, peso_total={peso_delegante}"
            )

        # Flush para persistir antes del commit del caller
        await self.db.flush()
        logger.info(f"   Total votos por delegación registrados: {votos_registrados}")

    async def get_poll_statistics(self, poll_id: int) -> dict:
        """Obtiene estadísticas detalladas de una encuesta"""
        poll = await self.get_poll_by_id(poll_id)
        if not poll:
            raise UserNotFoundException(
                message="La encuesta no existe",
                error_code="POLL_NOT_FOUND"
            )

        # Para encuestas tipo multiple, contar participantes únicos (no filas)
        is_multiple = poll.str_poll_type == 'multiple'

        # Contar respuestas
        if is_multiple:
            total_responses_result = await self.db.execute(
                select(func.count(PollResponseModel.int_user_id.distinct()))
                .where(PollResponseModel.int_poll_id == poll_id)
            )
        else:
            total_responses_result = await self.db.execute(
                select(func.count(PollResponseModel.id))
                .where(PollResponseModel.int_poll_id == poll_id)
            )
        total_responses = total_responses_result.scalar()

        # Contar votos (sin abstenciones)
        if is_multiple:
            total_votes_result = await self.db.execute(
                select(func.count(PollResponseModel.int_user_id.distinct()))
                .where(and_(
                    PollResponseModel.int_poll_id == poll_id,
                    PollResponseModel.bln_is_abstention == False
                ))
            )
        else:
            total_votes_result = await self.db.execute(
                select(func.count(PollResponseModel.id))
                .where(and_(
                    PollResponseModel.int_poll_id == poll_id,
                    PollResponseModel.bln_is_abstention == False
                ))
            )
        total_votes = total_votes_result.scalar()

        # Contar abstenciones
        total_abstentions = total_responses - total_votes

        # Calcular peso total votado (suma de dec_voting_weight de todas las respuestas)
        # Calcular peso total votado
        # Para encuestas múltiples contar el peso una sola vez por usuario
        if is_multiple:
            weight_rows_result = await self.db.execute(
                select(
                    PollResponseModel.int_user_id,
                    func.max(PollResponseModel.dec_voting_weight).label("weight")
                )
                .where(and_(
                    PollResponseModel.int_poll_id == poll_id,
                    PollResponseModel.bln_is_abstention == False
                ))
                .group_by(PollResponseModel.int_user_id)
            )

            total_weight_voted = sum(
                float(weight or 0)
                for _, weight in weight_rows_result.all()
            )

        else:
            total_weight_result = await self.db.execute(
                select(func.sum(PollResponseModel.dec_voting_weight))
                .where(and_(
                    PollResponseModel.int_poll_id == poll_id,
                    PollResponseModel.bln_is_abstention == False
                ))
            )

            total_weight_voted = float(total_weight_result.scalar() or 0)

        # Calcular participación real (total de invitados a la reunión)
        from app.models.meeting_invitation_model import MeetingInvitationModel

        # Contar total de participantes invitados (excluye ADMIN)
        total_participants_result = await self.db.execute(
            select(func.count(MeetingInvitationModel.id))
            .where(
                and_(
                    MeetingInvitationModel.int_meeting_id == poll.int_meeting_id,
                    MeetingInvitationModel.str_apartment_number != 'ADMIN'
                )
            )
        )
        total_participants = total_participants_result.scalar()

        # Calcular peso total de participantes invitados (excluye ADMIN)
        total_weight_invited_result = await self.db.execute(
            select(func.sum(MeetingInvitationModel.dec_quorum_base))
            .where(
                and_(
                    MeetingInvitationModel.int_meeting_id == poll.int_meeting_id,
                    MeetingInvitationModel.str_apartment_number != 'ADMIN'
                )
            )
        )
        total_weight_invited = float(total_weight_invited_result.scalar() or 0)

        total_weight_attended_result = await self.db.execute(
        select(func.sum(MeetingInvitationModel.dec_voting_weight))
        .where(
            and_(
                MeetingInvitationModel.int_meeting_id == poll.int_meeting_id,
                MeetingInvitationModel.bln_actually_attended == True,
                MeetingInvitationModel.str_apartment_number != 'ADMIN'
                )
            )
        )
    

        total_weight_attended = float(total_weight_attended_result.scalar() or 0)
        participation_by_attendance = {"voted": total_weight_voted,"not_voted": max(0, total_weight_attended - total_weight_voted)}
        participation_by_total = {"voted": total_weight_voted, "not_voted": max(0,total_weight_invited - total_weight_voted)}
        

        # Calcular porcentaje de participación por peso
        weight_participation_percentage = (total_weight_voted / total_weight_invited * 100) if total_weight_invited > 0 else 0

        # Calcular porcentaje de participación por personas
        participation_percentage = (total_responses / total_participants * 100) if total_participants > 0 else 0

        # Verificar quorum (basado en peso de votación)
        quorum_reached = weight_participation_percentage >= float(poll.dec_minimum_quorum_percentage)

        # Calcular estadísticas de opciones directamente desde poll_responses
        # (para corregir bug donde int_votes_count no se actualiza con votos por delegación)
        options_stats = await self._get_options_stats_from_responses(poll_id, poll.options, total_weight_voted)

        return {
            "poll": poll,
            "total_responses": total_responses,
            "total_votes": total_votes,
            "total_abstentions": total_abstentions,
            "total_weight_voted": total_weight_voted,
            "total_weight_invited": total_weight_invited,
            "total_weight_attended": total_weight_attended,
            "participation_by_attendance": participation_by_attendance,
            "participation_by_total": participation_by_total,
            "weight_participation_percentage": weight_participation_percentage,
            "quorum_reached": quorum_reached,
            "participation_percentage": participation_percentage,
            "text_responses": await self._get_text_responses(poll, poll_id),
            "options_stats": options_stats
        }

    async def _get_options_stats_from_responses(self, poll_id: int, options, total_weight: float) -> list:
        """Calcula estadísticas de opciones directamente desde poll_responses"""
        try:
            from app.models.poll_option_model import PollOptionModel
            
            options_result = []
            
            for option in options:
                # Contar votos para esta opción directamente desde poll_responses
                option_votes_result = await self.db.execute(
                    select(func.count(PollResponseModel.id))
                    .where(and_(
                        PollResponseModel.int_poll_id == poll_id,
                        PollResponseModel.int_option_id == option.id,
                        PollResponseModel.bln_is_abstention == False
                    ))
                )
                option_votes_count = option_votes_result.scalar() or 0
                
                # Calcular peso total para esta opción
                option_weight_result = await self.db.execute(
                    select(func.sum(PollResponseModel.dec_voting_weight))
                    .where(and_(
                        PollResponseModel.int_poll_id == poll_id,
                        PollResponseModel.int_option_id == option.id,
                        PollResponseModel.bln_is_abstention == False
                    ))
                )
                option_weight = float(option_weight_result.scalar() or 0)
                
                # Calcular porcentaje
                option_percentage = (option_weight / total_weight * 100) if total_weight > 0 else 0.0
                
                options_result.append({
                    "id": option.id,
                    "str_option_text": option.str_option_text,
                    "int_votes_count": option_votes_count,
                    "dec_weight_total": option_weight,
                    "dec_percentage": option_percentage
                })
            
            return options_result
        except Exception as e:
            # Si falla, retornar lista vacía para no romper el endpoint
            return []

    async def _get_text_responses(self, poll, poll_id: int) -> list:
        """Obtiene las respuestas de texto de una encuesta"""
        from app.models.user_model import UserModel
        from app.models.data_user_model import DataUserModel
        
        # Consultar respuestas con texto
        result = await self.db.execute(
            select(PollResponseModel, UserModel, DataUserModel)
            .outerjoin(UserModel, PollResponseModel.int_user_id == UserModel.id)
            .outerjoin(DataUserModel, UserModel.int_data_user_id == DataUserModel.id)
            .where(
                and_(
                    PollResponseModel.int_poll_id == poll_id,
                    PollResponseModel.str_response_text.isnot(None),
                    PollResponseModel.str_response_text != ''
                )
            )
            .order_by(PollResponseModel.dat_response_at.desc())
        )
        
        responses = []
        for row in result.all():
            poll_response = row[0]
            user = row[1] if len(row) > 1 else None
            data_user = row[2] if len(row) > 2 else None
            
            # Obtener nombre del usuario (si no es anónima)
            user_name = None
            if not poll.bln_is_anonymous and data_user:
                user_name = f"{data_user.str_firstname or ''} {data_user.str_lastname or ''}".strip() or None
            
            responses.append({
                "id": poll_response.id,
                "str_response_text": poll_response.str_response_text,
                "user_name": user_name,
                "dat_response_at": poll_response.dat_response_at.isoformat() if poll_response.dat_response_at else None
            })
        
        return responses