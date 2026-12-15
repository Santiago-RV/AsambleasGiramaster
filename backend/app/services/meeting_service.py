from decimal import Decimal
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from typing import List, Optional
from datetime import datetime
from app.utils.timezone_utils import colombia_now
import secrets
import string
import time

from app.models.meeting_model import MeetingModel
from app.models.residential_unit_model import ResidentialUnitModel
from app.models.meeting_invitation_model import MeetingInvitationModel
from app.models.meeting_attendance_model import MeetingAttendanceModel
from app.models.user_residential_unit_model import UserResidentialUnitModel
from app.models.user_model import UserModel
from app.models.data_user_model import DataUserModel
from app.core.exceptions import ResourceNotFoundException, ServiceException
from app.services.zoom_api_service import ZoomAPIService
from app.core.logging_config import get_logger
from app.models.poll_model import PollModel
from app.celery_app import celery_app
from app.core.config import settings

logger = get_logger(__name__)

# Estados en los que una reunión ya no ocupa su cuenta Zoom.
# Se comparan en minúsculas para tolerar variantes de casing/acentos que pueden
# entrar por PUT /meetings/{id} (str_status es String(50) sin enum ni CHECK).
MEETING_FINAL_STATUSES = (
    "completada",
    "finalizada",
    "cerrada",
    "terminada",
    "cancelada",
)


class MeetingService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _generate_meeting_code(self, residential_unit_id: int, title: str) -> str:
        """Genera un código único para la reunión"""
        # Generar un código único con formato: RU{id}_MTG_{random}
        random_part = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
        return f"RU{residential_unit_id}_MTG_{random_part}"

    async def get_meetings(self) -> List[MeetingModel]:
        """Obtiene todas las reuniones con sus unidades residenciales"""
        try:
            result = await self.db.execute(
                select(MeetingModel).options(
                    selectinload(MeetingModel.residential_unit)
                )
            )
            meetings = result.scalars().all()
            return list(meetings)
        except Exception as e:
            raise ServiceException(
                message=f"Error al obtener las reuniones: {str(e)}",
                details={"original_error": str(e)}
            )

    async def get_meeting_by_id(self, meeting_id: int) -> Optional[MeetingModel]:
        """Obtiene una reunión por su ID con su unidad residencial"""
        try:
            result = await self.db.execute(
                select(MeetingModel).options(
                    selectinload(MeetingModel.residential_unit)
                ).where(MeetingModel.id == meeting_id)
            )
            meeting = result.scalar_one_or_none()

            if not meeting:
                raise ResourceNotFoundException(
                    message=f"Reunión con ID {meeting_id} no encontrada",
                    details={"meeting_id": meeting_id}
                )

            return meeting
        except ResourceNotFoundException:
            raise
        except Exception as e:
            raise ServiceException(
                message=f"Error al obtener la reunión: {str(e)}",
                details={"original_error": str(e)}
            )

    async def get_meetings_by_residential_unit(self, residential_unit_id: int) -> List[MeetingModel]:
        """
        Obtiene todas las reuniones de una unidad residencial.
        Retorna reuniones en curso y programadas (para encuestas).
        """
        try:
            result = await self.db.execute(
                select(MeetingModel).options(
                    selectinload(MeetingModel.residential_unit)
                ).where(
                    MeetingModel.int_id_residential_unit == residential_unit_id
                ).order_by(MeetingModel.dat_schedule_date.desc())
            )
            meetings = result.scalars().all()
            return list(meetings)
        except Exception as e:
            raise ServiceException(
                message=f"Error al obtener las reuniones de la unidad residencial: {str(e)}",
                details={"original_error": str(e), "residential_unit_id": residential_unit_id}
            )

    async def get_zoom_account_conflicts(
        self,
        schedule_date: datetime,
        exclude_meeting_id: Optional[int] = None
    ) -> list[int]:
        """
        Retorna los IDs de cuentas Zoom que ya tienen una reunión virtual vigente
        en el mismo día (mismo año, mes y día) que schedule_date.

        Solo cuentan las reuniones en estado no terminal: una reunión ya cerrada
        (ver MEETING_FINAL_STATUSES) libera la cuenta para el resto del día.
        """
        try:
            conditions = [
                MeetingModel.int_zoom_account_id != None,
                MeetingModel.str_modality == 'virtual',
                func.lower(MeetingModel.str_status).notin_(MEETING_FINAL_STATUSES),
                func.date(MeetingModel.dat_schedule_date) == func.date(schedule_date),
            ]
            if exclude_meeting_id:
                conditions.append(MeetingModel.id != exclude_meeting_id)

            result = await self.db.execute(
                select(MeetingModel.int_zoom_account_id)
                .where(and_(*conditions))
                .distinct()
            )
            return [row[0] for row in result.all()]
        except Exception as e:
            raise ServiceException(
                message=f"Error al verificar conflictos de cuenta Zoom: {str(e)}",
                details={"original_error": str(e)}
            )

    async def create_meeting(
        self,
        residential_unit_id: int,
        title: str,
        description: str,
        meeting_type: str,
        schedule_date: datetime,
        estimated_duration: int,
        allow_delegates: bool,
        user_id: int,
        zoom_account_id: Optional[int] = None,
        modality: str = "virtual",
        frontend_url: str = None,
        cloud_recording: bool = True
    ) -> MeetingModel:
        """
        Crea una nueva reunión y genera la reunión en Zoom usando la API real.
        El líder de la reunión se asigna automáticamente al administrador de la unidad residencial.
        """
        try:
            # Obtener el administrador de la unidad residencial
            from app.models.user_residential_unit_model import UserResidentialUnitModel
            from app.models.user_model import UserModel
            from app.models.rol_model import RolModel

            admin_query = select(UserModel).join(
                UserResidentialUnitModel,
                UserModel.id == UserResidentialUnitModel.int_user_id
            ).join(
                RolModel,
                UserModel.int_id_rol == RolModel.id
            ).where(
                UserResidentialUnitModel.int_residential_unit_id == residential_unit_id,
                RolModel.str_name == 'Administrador',
                UserModel.bln_allow_entry == True
            )
            admin_result = await self.db.execute(admin_query)
            admin_user = admin_result.scalars().first()

            if not admin_user:
                raise ServiceException(
                    message=f"No se encontró un administrador activo para la unidad residencial {residential_unit_id}",
                    details={"residential_unit_id": residential_unit_id}
                )

            meeting_leader_id = admin_user.id
            logger.info(f"Líder de reunión asignado automáticamente: {admin_user.str_username} (ID: {meeting_leader_id})")

            # Generar código de reunión
            meeting_code = self._generate_meeting_code(residential_unit_id, title)

            # Inicializar variables de Zoom
            zoom_meeting_id = None
            zoom_join_url = None
            zoom_start_url = None
            resolved_zoom_account_id = zoom_account_id

            # Validar conflicto de cuenta Zoom antes de crear
            if modality == "virtual" and zoom_account_id:
                conflicting_ids = await self.get_zoom_account_conflicts(
                    schedule_date=schedule_date,
                    exclude_meeting_id=None
                )
                if zoom_account_id in conflicting_ids:
                    raise ServiceException(
                        message="La cuenta Zoom seleccionada ya tiene una reunión virtual activa o programada para ese día.",
                        details={"zoom_account_id": zoom_account_id}
                    )

            # Solo crear reunión en Zoom si la modalidad es virtual
            if modality == "virtual":
                logger.info(f"Creando reunión de Zoom: {title}")

                try:
                    from app.services.system_config_service import SystemConfigService
                    config_service = SystemConfigService(self.db)

                    # Si se especifica una cuenta Zoom, cargar sus credenciales
                    zoom_credentials = None
                    if zoom_account_id:
                        zoom_credentials = await config_service.get_zoom_account_credentials(zoom_account_id)
                        if not zoom_credentials:
                            raise ServiceException(
                                message=f"La cuenta Zoom {zoom_account_id} no tiene credenciales configuradas.",
                                details={"zoom_account_id": zoom_account_id}
                            )
                    else:
                        # Si no se especifica, usar la primera cuenta completamente configurada
                        accounts = await config_service.get_zoom_accounts()
                        configured = [a for a in accounts if a.get("is_configured")]
                        if not configured:
                            raise ServiceException(
                                message="No hay cuentas Zoom configuradas. Configure las credenciales en el sistema antes de crear reuniones virtuales.",
                                details={"zoom_configured": False}
                            )
                        first_account = configured[0]
                        resolved_zoom_account_id = first_account["id"]
                        zoom_credentials = await config_service.get_zoom_account_credentials(resolved_zoom_account_id)
                    
                    zoom_service = ZoomAPIService(self.db, credentials=zoom_credentials)

                    # Determinar duración: si es 0, usar 60 min por defecto para Zoom
                    # 0 = duración indefinida en la aplicación
                    zoom_duration = estimated_duration if estimated_duration > 0 else 60

                    zoom_meeting = await zoom_service.create_meeting(
                        topic=title,
                        start_time=schedule_date,
                        duration=zoom_duration,
                        agenda=description,
                        timezone="America/Bogota",
                        cloud_recording=cloud_recording
                    )

                    # Extraer información de la reunión creada
                    zoom_meeting_id = zoom_meeting.get('id')
                    zoom_join_url = zoom_meeting.get('join_url')
                    zoom_start_url = zoom_meeting.get('start_url')

                    if estimated_duration > 0:
                        logger.info(f"Reunion REAL de Zoom creada: ID {zoom_meeting_id} (duracion: {estimated_duration} min)")
                    else:
                        logger.info(f"Reunion REAL de Zoom creada: ID {zoom_meeting_id} (duracion indefinida, creada con {zoom_duration} min en Zoom)")

                except ServiceException:
                    raise
                except Exception as zoom_error:
                    logger.error(f"Error al crear reunion en Zoom: {str(zoom_error)}")
                    raise ServiceException(
                        message="Error al crear la reunion en Zoom. Verifica que las credenciales sean validas y que la cuenta Zoom este activa.",
                        details={"original_error": str(zoom_error)}
                    )
            else:
                # Reunión presencial - no se crea en Zoom
                logger.info(f"Reunion presencial creada: {title} - Sin integracion Zoom")
                resolved_zoom_account_id = None

            # Obtener copropietarios de la unidad residencial con sus datos
            copropietarios_query = select(
                UserModel,
                UserResidentialUnitModel
            ).join(
                UserResidentialUnitModel,
                UserModel.id == UserResidentialUnitModel.int_user_id
            ).where(
                UserResidentialUnitModel.int_residential_unit_id == residential_unit_id,
                UserModel.bln_allow_entry == True
            )
            copropietarios_result = await self.db.execute(copropietarios_query)
            copropietarios_data = copropietarios_result.all()
            total_copropietarios = len(copropietarios_data)

            logger.info(f"📊 Total de copropietarios en la unidad residencial: {total_copropietarios}")

            # Crear el modelo de reunión en la base de datos
            new_meeting = MeetingModel(
                int_id_residential_unit=residential_unit_id,
                str_meeting_code=meeting_code,
                str_title=title,
                str_description=description or "",
                str_meeting_type=meeting_type,
                dat_schedule_date=schedule_date,
                int_estimated_duration=estimated_duration,
                int_organizer_id=user_id,
                int_meeting_leader_id=meeting_leader_id,
                int_zoom_meeting_id=zoom_meeting_id,
                str_zoom_join_url=zoom_join_url,
                str_zoom_start_url=zoom_start_url,
                int_zoom_account_id=resolved_zoom_account_id,
                str_modality=modality,
                bln_allow_delegates=allow_delegates,
                bln_cloud_recording=bool(cloud_recording and modality == "virtual" and zoom_meeting_id),
                str_status="Programada",
                bln_quorum_reached=False,
                int_total_invitated=total_copropietarios,
                int_total_confirmed=0,
                created_by=user_id,
                updated_by=user_id
            )
            
            self.db.add(new_meeting)
            await self.db.commit()
            await self.db.refresh(new_meeting)

            # Crear invitaciones en tbl_meeting_invitations para cada copropietario
            logger.info(f"📨 Creando {total_copropietarios} invitaciones en base de datos...")
            invitations_created = 0
            for user, user_residential_unit in copropietarios_data:
                try:
                    # Admin sin apartamento: quorum 0, marcado como 'ADMIN' para ser excluido de cálculos
                    is_admin_no_apt = (
                        user_residential_unit.bool_is_admin
                        and not user_residential_unit.str_apartment_number
                    )
                    quorum_base = Decimal('0') if is_admin_no_apt else (
                        user_residential_unit.dec_default_voting_weight or Decimal('1.0')
                    )
                    apt_number = 'ADMIN' if is_admin_no_apt else (
                        user_residential_unit.str_apartment_number or "N/A"
                    )

                    invitation = MeetingInvitationModel(
                        int_meeting_id=new_meeting.id,
                        int_user_id=user.id,
                        dec_voting_weight=quorum_base,
                        dec_quorum_base=quorum_base,
                        str_apartment_number=apt_number,
                        str_invitation_status="pending",
                        str_response_status="no_response",
                        dat_sent_at=colombia_now(),
                        int_delivery_attemps=0,
                        bln_will_attend=False,
                        bln_actually_attended=False,
                        created_by=user_id,
                        updated_by=user_id
                    )
                    self.db.add(invitation)
                    invitations_created += 1
                except Exception as inv_error:
                    logger.warning(f"Error al crear invitación para usuario {user.id}: {inv_error}")

            await self.db.commit()
            logger.info(f"✅ {invitations_created} invitaciones creadas en base de datos")

            # Obtener los user_ids de las invitaciones creadas
            invited_user_ids = [user.id for user, user_residential_unit in copropietarios_data]
            
            logger.info(f"📧 User IDs a invitar: {invited_user_ids}")

            # Recargar con la relación residential_unit
            result = await self.db.execute(
                select(MeetingModel).options(
                    selectinload(MeetingModel.residential_unit)
                ).where(MeetingModel.id == new_meeting.id)
            )
            meeting_with_relations = result.scalar_one()

            # Enviar invitaciones por correo usando Celery (async)
            task_id = None
            try:
                import uuid
                
                task_id = str(uuid.uuid4())
                
                logger.info(f"📧 Creando tarea Celery para invitaciones de reunión ID {meeting_with_relations.id}")
                
                celery_app.send_task(
                    'app.tasks.email_tasks.send_meeting_invitations',
                    args=[meeting_with_relations.id, task_id, frontend_url, invited_user_ids],
                    task_id=task_id,
                    queue='email_tasks'
                )
                
                logger.info(f"✅ Tarea Celery creada con task_id={task_id} en cola email_tasks")
                
            except Exception as email_error:
                logger.error(f"Error al crear tarea de invitaciones: {str(email_error)}")

            # Refrescar el objeto
            await self.db.refresh(meeting_with_relations)

            # Recargar completamente con todas las relaciones necesarias
            result = await self.db.execute(
                select(MeetingModel).options(
                    selectinload(MeetingModel.residential_unit)
                ).where(MeetingModel.id == meeting_with_relations.id)
            )
            final_meeting = result.scalar_one()
            
            # Agregar task_id al meeting para retornarlo
            if task_id:
                final_meeting._task_id = task_id

            return final_meeting
            
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Error al crear la reunión: {str(e)}")
            raise ServiceException(
                message=f"Error al crear la reunión: {str(e)}",
                details={"original_error": str(e)}
            )

    async def update_meeting(
        self,
        meeting_id: int,
        title: Optional[str] = None,
        description: Optional[str] = None,
        meeting_type: Optional[str] = None,
        schedule_date: Optional[datetime] = None,
        estimated_duration: Optional[int] = None,
        allow_delegates: Optional[bool] = None,
        status: Optional[str] = None,
        user_id: int = None,
        cloud_recording: Optional[bool] = None
    ) -> MeetingModel:
        """Actualiza una reunión existente"""
        try:
            meeting = await self.get_meeting_by_id(meeting_id)

            date_changed = (
                schedule_date is not None and
                meeting.dat_schedule_date != schedule_date
            )

            # Si se mueve la fecha, la cuenta Zoom debe estar libre ese nuevo día
            # (excluyendo la propia reunión). Se valida antes de mutar campos.
            if date_changed and meeting.str_modality == "virtual" and meeting.int_zoom_account_id:
                conflicting_ids = await self.get_zoom_account_conflicts(
                    schedule_date=schedule_date,
                    exclude_meeting_id=meeting_id
                )
                if meeting.int_zoom_account_id in conflicting_ids:
                    raise ServiceException(
                        message="La cuenta Zoom de esta reunión ya tiene otra reunión virtual activa o programada para ese día.",
                        details={
                            "zoom_account_id": meeting.int_zoom_account_id,
                            "meeting_id": meeting_id
                        }
                    )

            if title is not None:
                meeting.str_title = title
            if description is not None:
                meeting.str_description = description
            if meeting_type is not None:
                meeting.str_meeting_type = meeting_type
            if schedule_date is not None:
                meeting.dat_schedule_date = schedule_date
            if estimated_duration is not None:
                meeting.int_estimated_duration = estimated_duration
            if allow_delegates is not None:
                meeting.bln_allow_delegates = allow_delegates

            # La grabación la dispara Zoom: el cambio se aplica allá antes de persistirlo
            if (
                cloud_recording is not None
                and cloud_recording != bool(meeting.bln_cloud_recording)
                and meeting.str_modality == "virtual"
                and meeting.int_zoom_meeting_id
            ):
                from app.api.v1.endpoints.zoom_endpoint import _get_oauth_credentials_from_db

                oauth_credentials = await _get_oauth_credentials_from_db(self.db, meeting.int_zoom_account_id)
                if oauth_credentials:
                    zoom_api = ZoomAPIService(credentials=oauth_credentials)
                else:
                    zoom_api = ZoomAPIService(self.db)
                try:
                    await zoom_api.set_auto_recording(str(meeting.int_zoom_meeting_id), cloud_recording)
                except Exception as zoom_error:
                    raise ServiceException(
                        message="No se pudo actualizar la grabación automática en Zoom.",
                        details={"meeting_id": meeting_id, "original_error": str(zoom_error)}
                    )
                meeting.bln_cloud_recording = cloud_recording

            # Si cambió la fecha, siempre volver a "Programada" independientemente del estado actual
            if date_changed:
                meeting.str_status = "Programada"
                logger.info(
                    f"Reunión {meeting_id}: fecha modificada, estado restablecido a 'Programada'"
                )
            elif status is not None:
                meeting.str_status = status

            meeting.updated_at = colombia_now()
            if user_id:
                meeting.updated_by = user_id

            await self.db.commit()
            await self.db.refresh(meeting)

            return meeting

        except ResourceNotFoundException:
            raise
        except ServiceException:
            await self.db.rollback()
            raise
        except Exception as e:
            await self.db.rollback()
            raise ServiceException(
                message=f"Error al actualizar la reunión: {str(e)}",
                details={"original_error": str(e)}
            )

    async def delete_meeting(self, meeting_id: int) -> None:
        """Elimina una reunión y todas sus invitaciones asociadas"""
        try:
            meeting = await self.get_meeting_by_id(meeting_id)
            
            # TODO: Cancelar reunión en Zoom
            
            # Forzar carga de relaciones para cascade
            await self.db.refresh(meeting, attribute_names=['invitations'])
            
            # Eliminar las invitaciones explícitamente antes de la reunión
            # Esto asegura que el cascade funcione correctamente
            for invitation in list(meeting.invitations):
                await self.db.delete(invitation)
            
            # Flush para asegurar que se ejecuten los deletes
            await self.db.flush()
            
            await self.db.delete(meeting)
            await self.db.commit()
            
        except ResourceNotFoundException:
            raise
        except Exception as e:
            await self.db.rollback()
            raise ServiceException(
                message=f"Error al eliminar la reunión: {str(e)}",
                details={"original_error": str(e)}
            )

    async def start_meeting(self, meeting_id: int, user_id: int) -> MeetingModel:
        """
        Inicia una reunión.
        Solo cambia el estado si la reunión está en estado 'Programada'.
        Si ya está 'En Curso', simplemente retorna la reunión sin modificar.
        """
        try:
            meeting = await self.get_meeting_by_id(meeting_id)

            # Solo iniciar si está en estado Programada
            if meeting.str_status == "Programada":
                meeting.str_status = "En Curso"
                meeting.dat_actual_start_time = colombia_now()
                meeting.updated_at = colombia_now()
                meeting.updated_by = user_id

                await self.db.commit()
                # Recargar con relaciones para evitar MissingGreenlet al serializar
                meeting = await self.get_meeting_by_id(meeting_id)
                logger.info(f"✅ Reunión {meeting_id} iniciada - Estado: En Curso")
            else:
                logger.info(f"ℹ️ Reunión {meeting_id} ya está en estado: {meeting.str_status}")

            return meeting

        except ResourceNotFoundException:
            raise
        except Exception as e:
            await self.db.rollback()
            raise ServiceException(
                message=f"Error al iniciar la reunión: {str(e)}",
                details={"original_error": str(e)}
            )

    async def end_meeting(self, meeting_id: int, user_id: int) -> MeetingModel:
        """
        Finaliza una reunión.
        - Si está 'En Curso' → cambia a 'Completada'
        - Si está 'Programada' o 'Pendiente' → cambia a 'Finalizada' sin iniciar
        Si ya está 'Completada' o 'Finalizada', simplemente retorna la reunión sin modificar.
        
        Para reuniones presenciales, actualiza dat_left_at y calcula la duración
        en todos los registros de MeetingAttendanceModel.
        """
        try:
            meeting = await self.get_meeting_by_id(meeting_id)

            # Si ya está completada o finalizada, no hacer nada
            if meeting.str_status in ["Completada", "Finalizada"]:
                logger.info(f"ℹReunión {meeting_id} ya está finalizada, estado actual: {meeting.str_status}")
                return meeting

            # Caso 1: Está en curso → Completada
            if meeting.str_status == "En Curso":
                meeting.str_status = "Completada"
                meeting.dat_actual_end_time = colombia_now()
                
                # Si es reunion presencial, actualizar asistencias
                if meeting.str_modality == "presencial":
                    await self._finalize_presential_attendances(meeting_id, meeting.dat_actual_end_time)
                
                # Finalizar encuestas activas o en borrador
                await self._finalize_pending_polls(meeting_id, user_id, meeting.dat_actual_end_time)
                
                logger.info(f"Reunión {meeting_id} finalizada - Estado: Completada")
            
            # Caso 2: Está programada/pendiente → Finalizada sin iniciar
            elif meeting.str_status == "Programada" or meeting.str_status == "Pendiente":
                meeting.str_status = "Finalizada"
                # No se guarda hora de inicio ni fin real para reuniones que no iniciaron
                logger.info(f"Reunión {meeting_id} finalizada sin iniciar - Estado: Finalizada")
            
            meeting.updated_at = colombia_now()
            meeting.updated_by = user_id

            await self.db.commit()
            await self.db.refresh(meeting)
            return meeting

        except ResourceNotFoundException:
            raise
        except Exception as e:
            await self.db.rollback()
            raise ServiceException(
                message=f"Error al finalizar la reunión: {str(e)}",
                details={"original_error": str(e)}
            )

    async def _finalize_pending_polls(self, meeting_id: int, user_id: int, end_time: datetime) -> int:
        result = await self.db.execute(
            select(PollModel).where(
                PollModel.int_meeting_id == meeting_id,
                PollModel.str_status.in_(['active', 'draft'])
            )
        )
        polls = result.scalars().all()

        count = 0
        for poll in polls:
            poll.str_status = 'closed'
            poll.dat_ended_at = end_time
            poll.updated_by = user_id

            # Registrar votos por delegación para encuestas activas
            # (las que estaban en 'draft' no tienen votos, pero no rompe llamarlas)
            from app.services.pool_service import PollService
            poll_service = PollService(self.db)
            await poll_service._register_delegation_votes(poll.id, meeting_id)

            count += 1

        if count > 0:
            logger.info(f"Reunión {meeting_id}: {count} encuesta(s) finalizada(s) automáticamente")

        return count

    async def _finalize_presential_attendances(self, meeting_id: int, end_time: datetime) -> int:
        """
        Actualiza dat_left_at y calcula la duración para todos los registros
        de asistencia de una reunión presencial que se está finalizando.
        
        Args:
            meeting_id: ID de la reunión
            end_time: Hora de finalización de la reunión
            
        Returns:
            int: Número de registros actualizados
        """
        try:
            # Buscar todos los registros de asistencia de la reunión
            attendances_query = select(MeetingAttendanceModel).where(
                MeetingAttendanceModel.int_meeting_id == meeting_id
            )
            result = await self.db.execute(attendances_query)
            attendances = result.scalars().all()
            
            updated_count = 0
            for attendance in attendances:
                # Actualizar hora de salida
                attendance.dat_left_at = end_time
                
                # Calcular duración en minutos
                if attendance.dat_joined_at:
                    duration = (end_time - attendance.dat_joined_at).total_seconds() / 60
                    attendance.int_total_duration_minutes = int(duration)
                else:
                    attendance.int_total_duration_minutes = 0
                
                updated_count += 1
            
            logger.info(
                f"✅ Finalizadas {updated_count} asistencias para reunión presencial {meeting_id}"
            )
            
            return updated_count
            
        except Exception as e:
            logger.error(f"Error al finalizar asistencias: {str(e)}")
            raise

    async def _mark_delegators_attended(self, meeting_id: int, delegate_user_id: int, joined_at) -> int:
        """Marca como asistentes a todos los usuarios que delegaron su voto al delegate en esta reunión."""
        result = await self.db.execute(
            select(MeetingInvitationModel).where(
                MeetingInvitationModel.int_meeting_id == meeting_id,
                MeetingInvitationModel.int_delegated_id == delegate_user_id,
                MeetingInvitationModel.dat_joined_at == None
            )
        )
        delegators = result.scalars().all()
        for inv in delegators:
            inv.dat_joined_at = joined_at
            inv.bln_actually_attended = True
            inv.str_response_status = "attended"
            inv.updated_at = colombia_now()
            inv.updated_by = delegate_user_id
            logger.info(
                f"Asistencia por delegación: usuario {inv.int_user_id} → delegado a {delegate_user_id} en reunión {meeting_id}"
            )
        return len(delegators)

    async def register_attendance(self, meeting_id: int, user_id: int) -> dict:
        """
        Registra la asistencia de un usuario a una reunión.
        Actualiza dat_joined_at y bln_actually_attended en tbl_meeting_invitations.
        Solo registra si el usuario no ha sido registrado previamente.
        """
        try:
            # Buscar la invitación del usuario para esta reunión
            query = select(MeetingInvitationModel).where(
                MeetingInvitationModel.int_meeting_id == meeting_id,
                MeetingInvitationModel.int_user_id == user_id
            )
            result = await self.db.execute(query)
            invitation = result.scalar_one_or_none()

            if not invitation:
                logger.warning(f"⚠️ No se encontró invitación para usuario {user_id} en reunión {meeting_id}")
                return {
                    "success": False,
                    "message": "No se encontró invitación para este usuario",
                    "already_registered": False
                }

            # Solo registrar si no se ha registrado antes
            if invitation.dat_joined_at is None:
                now = colombia_now()
                invitation.dat_joined_at = now
                invitation.bln_actually_attended = True
                invitation.str_response_status = "attended"
                invitation.updated_at = now
                invitation.updated_by = user_id

                delegators_count = await self._mark_delegators_attended(meeting_id, user_id, now)

                await self.db.commit()
                await self.db.refresh(invitation)

                logger.info(f"✅ Asistencia registrada: Usuario {user_id} en reunión {meeting_id} a las {invitation.dat_joined_at} ({delegators_count} delegadores)")

                return {
                    "success": True,
                    "message": "Asistencia registrada correctamente",
                    "already_registered": False,
                    "joined_at": invitation.dat_joined_at.isoformat()
                }
            else:
                logger.info(f"ℹ️ Usuario {user_id} ya registrado en reunión {meeting_id} desde {invitation.dat_joined_at}")
                needs_commit = False
                # Si el admin cerró la sesión y el usuario re-ingresa, limpiar dat_left_at
                if invitation.dat_left_at is not None:
                    invitation.dat_left_at = None
                    invitation.updated_at = colombia_now()
                    needs_commit = True
                    logger.info(f"✅ dat_left_at limpiado: usuario {user_id} re-ingresó a reunión {meeting_id}")
                # Registrar delegadores que aún no hayan sido marcados
                delegators_count = await self._mark_delegators_attended(meeting_id, user_id, invitation.dat_joined_at)
                if needs_commit or delegators_count > 0:
                    await self.db.commit()
                return {
                    "success": True,
                    "message": "Usuario ya registrado previamente",
                    "already_registered": True,
                    "joined_at": invitation.dat_joined_at.isoformat()
                }

        except Exception as e:
            await self.db.rollback()
            logger.error(f"❌ Error al registrar asistencia: {str(e)}")
            raise ServiceException(
                message=f"Error al registrar asistencia: {str(e)}",
                details={"original_error": str(e), "meeting_id": meeting_id, "user_id": user_id}
            )

    async def register_leave(self, meeting_id: int, user_id: int) -> dict:
        """
        Registra la hora de salida de un usuario de una reunión.
        Actualiza dat_left_at en tbl_meeting_invitations.
        """
        try:
            # Buscar la invitación del usuario para esta reunión
            query = select(MeetingInvitationModel).where(
                MeetingInvitationModel.int_meeting_id == meeting_id,
                MeetingInvitationModel.int_user_id == user_id
            )
            result = await self.db.execute(query)
            invitation = result.scalar_one_or_none()

            if not invitation:
                logger.warning(f"⚠️ No se encontró invitación para usuario {user_id} en reunión {meeting_id}")
                return {
                    "success": False,
                    "message": "No se encontró invitación para este usuario"
                }

            invitation.dat_left_at = colombia_now()
            invitation.updated_at = colombia_now()
            invitation.updated_by = user_id

            await self.db.commit()
            await self.db.refresh(invitation)

            logger.info(f"👋 Salida registrada: Usuario {user_id} de reunión {meeting_id} a las {invitation.dat_left_at}")

            return {
                "success": True,
                "message": "Hora de salida registrada correctamente",
                "left_at": invitation.dat_left_at.isoformat()
            }

        except Exception as e:
            await self.db.rollback()
            logger.error(f"❌ Error al registrar salida: {str(e)}")
            raise ServiceException(
                message=f"Error al registrar salida: {str(e)}",
                details={"original_error": str(e), "meeting_id": meeting_id, "user_id": user_id}
            )

    async def register_attendance_by_qr(self, qr_token: str, admin_user_id: int) -> dict:
        """
        Registra la asistencia de un copropietario escaneando su QR.
        
        Flujo:
        1. Decodifica el JWT del QR para obtener las credenciales del copropietario
        2. Valida que el usuario existe y las credenciales son correctas
        3. Obtiene la unidad residencial del admin que escanea
        4. Busca la reunión presencial "En Curso" para esa unidad
        5. Crea invitación si no existe y registra la asistencia
        
        Args:
            qr_token: JWT de auto-login extraído del QR del copropietario
            admin_user_id: ID del usuario admin que está escaneando
            
        Returns:
            dict con resultado del registro, info del usuario y de la reunión
        """
        try:
            from app.services.simple_auto_login_service import simple_auto_login_service

            # 1. Decodificar el JWT del QR
            credentials = simple_auto_login_service.decode_auto_login_token(qr_token)
            
            if not credentials:
                logger.warning("QR Attendance: Token QR invalido o expirado")
                return {
                    "success": False,
                    "already_registered": False,
                    "message": "El codigo QR es invalido o ha expirado. El copropietario debe solicitar un nuevo QR.",
                    "user_info": None,
                    "meeting_info": None
                }
            
            username = credentials["username"]
            token_id = credentials.get("token_id")

            # 2. Buscar al usuario por username
            user_query = select(UserModel).where(UserModel.str_username == username.lower().strip())
            user_result = await self.db.execute(user_query)
            target_user = user_result.scalar_one_or_none()

            if not target_user:
                logger.warning(f"QR Attendance: Usuario no encontrado: {username}")
                return {
                    "success": False,
                    "already_registered": False,
                    "message": "El usuario del codigo QR no fue encontrado en el sistema.",
                    "user_info": None,
                    "meeting_info": None
                }

            # 3. Verificar que el token_id fue emitido para este usuario y no ha expirado.
            # Aqui NO se aplica el atado por dispositivo: el request sale del celular
            # del administrador que escanea, no del dueno del QR.
            is_valid = bool(token_id) and await simple_auto_login_service.is_token_valid_for_user(
                self.db, token_id, target_user.id
            )
            if not is_valid:
                logger.warning(f"QR Attendance: Token invalido o expirado para usuario {username}")
                return {
                    "success": False,
                    "already_registered": False,
                    "message": "El codigo QR ha expirado o ya no es valido. El copropietario debe solicitar un nuevo QR.",
                    "user_info": None,
                    "meeting_info": None
                }
            
            # 4. Obtener datos personales del usuario
            data_user_query = select(DataUserModel).where(DataUserModel.id == target_user.int_data_user_id)
            data_user_result = await self.db.execute(data_user_query)
            data_user = data_user_result.scalar_one_or_none()
            
            full_name = "Sin nombre"
            if data_user:
                full_name = f"{data_user.str_firstname} {data_user.str_lastname}".strip()
            
            # 5. Obtener la unidad residencial del admin que escanea
            admin_unit_query = select(UserResidentialUnitModel).where(
                UserResidentialUnitModel.int_user_id == admin_user_id
            )
            admin_unit_result = await self.db.execute(admin_unit_query)
            admin_unit = admin_unit_result.scalar_one_or_none()
            
            if not admin_unit:
                logger.warning(f"QR Attendance: Admin {admin_user_id} no tiene unidad residencial asignada")
                return {
                    "success": False,
                    "already_registered": False,
                    "message": "El administrador no tiene una unidad residencial asignada.",
                    "user_info": None,
                    "meeting_info": None
                }
            
            residential_unit_id = admin_unit.int_residential_unit_id
            
            # 6. Buscar reunion presencial "En Curso" para esa unidad residencial
            meeting_query = select(MeetingModel).where(
                MeetingModel.int_id_residential_unit == residential_unit_id,
                MeetingModel.str_status == "En Curso",
                MeetingModel.str_modality == "presencial"
            ).order_by(MeetingModel.dat_actual_start_time.desc(), MeetingModel.id.desc())
            meeting_result = await self.db.execute(meeting_query)
            active_meeting = meeting_result.scalars().first()
            
            if not active_meeting:
                logger.info(f"QR Attendance: No hay reunion presencial activa para unidad {residential_unit_id}")
                return {
                    "success": False,
                    "already_registered": False,
                    "message": "No hay ninguna reunion presencial en curso para esta unidad residencial.",
                    "user_info": {"name": full_name, "user_id": target_user.id},
                    "meeting_info": None
                }
            
            # 7. Verificar que el copropietario pertenece a la misma unidad residencial
            coowner_unit_query = select(UserResidentialUnitModel).where(
                UserResidentialUnitModel.int_user_id == target_user.id,
                UserResidentialUnitModel.int_residential_unit_id == residential_unit_id
            )
            coowner_unit_result = await self.db.execute(coowner_unit_query)
            coowner_unit = coowner_unit_result.scalar_one_or_none()
            
            if not coowner_unit:
                logger.warning(f"QR Attendance: Usuario {target_user.id} no pertenece a unidad {residential_unit_id}")
                return {
                    "success": False,
                    "already_registered": False,
                    "message": "El copropietario no pertenece a esta unidad residencial.",
                    "user_info": {"name": full_name, "user_id": target_user.id},
                    "meeting_info": {"id": active_meeting.id, "title": active_meeting.str_title}
                }
            
            apartment_number = coowner_unit.str_apartment_number
            voting_weight = coowner_unit.dec_default_voting_weight or Decimal("1.000000")
            
            # 8. Verificar si ya tiene invitacion; si no, crearla
            invitation_query = select(MeetingInvitationModel).where(
                MeetingInvitationModel.int_meeting_id == active_meeting.id,
                MeetingInvitationModel.int_user_id == target_user.id
            )
            invitation_result = await self.db.execute(invitation_query)
            invitation = invitation_result.scalar_one_or_none()
            
            if not invitation:
                # Crear invitacion automaticamente
                invitation = MeetingInvitationModel(
                    int_meeting_id=active_meeting.id,
                    int_user_id=target_user.id,
                    dec_voting_weight=voting_weight,
                    dec_quorum_base=voting_weight,
                    str_apartment_number=apartment_number,
                    str_invitation_status="delivered",
                    str_response_status="no_response",
                    dat_sent_at=colombia_now(),
                    int_delivery_attemps=0,
                    bln_will_attend=True,
                    created_at=colombia_now(),
                    updated_at=colombia_now(),
                    created_by=admin_user_id,
                    updated_by=admin_user_id
                )
                self.db.add(invitation)
                await self.db.flush()
                logger.info(f"QR Attendance: Invitacion creada para usuario {target_user.id} en reunion {active_meeting.id}")
            
            # 9. Registrar la asistencia
            result = await self.register_attendance(active_meeting.id, target_user.id)
            
            # 10. Construir respuesta con informacion completa
            user_info = {
                "user_id": target_user.id,
                "name": full_name,
                "username": target_user.str_username,
                "apartment_number": apartment_number,
                "email": data_user.str_email if data_user else None
            }
            
            meeting_info = {
                "id": active_meeting.id,
                "title": active_meeting.str_title,
                "type": active_meeting.str_meeting_type,
                "modality": active_meeting.str_modality,
                "started_at": active_meeting.dat_actual_start_time.isoformat() if active_meeting.dat_actual_start_time else None
            }
            
            return {
                "success": result.get("success", False),
                "already_registered": result.get("already_registered", False),
                "message": result.get("message", ""),
                "user_id": target_user.id,
                "meeting_id": active_meeting.id,
                "user_info": user_info,
                "meeting_info": meeting_info,
                "joined_at": result.get("joined_at")
            }
            
        except ServiceException:
            raise
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Error al registrar asistencia por QR: {str(e)}")
            raise ServiceException(
                message=f"Error al registrar asistencia por QR: {str(e)}",
                details={"original_error": str(e)}
            )

    async def auto_register_attendance_on_login(
        self, user_id: int, preferred_meeting_id: Optional[int] = None
    ) -> Optional[dict]:
        """
        Registra automaticamente la asistencia de un usuario al hacer auto-login via QR,
        si existe una reunion presencial "En Curso" en su unidad residencial.
        
        Si el usuario no tiene invitacion, la crea automaticamente.
        Tambien crea un registro en tbl_meeting_attendances para consistencia.
        
        Este metodo es tolerante a fallos: si algo sale mal, retorna None
        en lugar de lanzar excepciones, para no interrumpir el flujo de auto-login.
        
        Args:
            user_id: ID del usuario que se esta auto-logeando
            
        Returns:
            dict con info de la reunion y asistencia si se registro, None si no aplica
        """
        try:
            # 1 y 2. Reunion "En Curso" en alguna unidad del usuario. Puede haber varias:
            # primero la del enlace y, si no, la iniciada mas recientemente
            meeting_query = (
                select(MeetingModel, UserResidentialUnitModel)
                .join(
                    UserResidentialUnitModel,
                    UserResidentialUnitModel.int_residential_unit_id == MeetingModel.int_id_residential_unit,
                )
                .where(
                    UserResidentialUnitModel.int_user_id == user_id,
                    MeetingModel.str_status == "En Curso",
                    MeetingModel.str_modality.in_(["presencial", "virtual"])
                )
                .order_by(
                    (MeetingModel.id == preferred_meeting_id).desc(),
                    MeetingModel.dat_actual_start_time.desc(),
                    MeetingModel.id.desc(),
                )
                .limit(1)
            )
            row = (await self.db.execute(meeting_query)).first()

            if not row:
                logger.debug(f"Auto-attendance: No hay reunion activa para el usuario {user_id}")
                return None

            active_meeting, user_unit = row
            
            # 3. Verificar si el usuario ya tiene invitacion para esta reunion
            invitation_query = select(MeetingInvitationModel).where(
                MeetingInvitationModel.int_meeting_id == active_meeting.id,
                MeetingInvitationModel.int_user_id == user_id
            )
            invitation_result = await self.db.execute(invitation_query)
            invitation = invitation_result.scalar_one_or_none()
            
            # 4. Si no tiene invitacion, crearla automaticamente
            if not invitation:
                voting_weight = user_unit.dec_default_voting_weight or Decimal("1.0")
                
                invitation = MeetingInvitationModel(
                    int_meeting_id=active_meeting.id,
                    int_user_id=user_id,
                    dec_voting_weight=voting_weight,
                    dec_quorum_base=voting_weight,
                    str_apartment_number=user_unit.str_apartment_number or "N/A",
                    str_invitation_status="pending",
                    str_response_status="no_response",
                    dat_sent_at=colombia_now(),
                    int_delivery_attemps=0,
                    bln_will_attend=True,
                    bln_actually_attended=False,
                    created_by=user_id,
                    updated_by=user_id
                )
                self.db.add(invitation)
                await self.db.flush()
                
                logger.info(
                    f"Auto-attendance: Invitacion creada automaticamente para usuario {user_id} "
                    f"en reunion {active_meeting.id}"
                )
            
            # 5. Registrar asistencia solo si no se ha registrado antes
            # Verificar en tbl_meeting_invitations
            if invitation.dat_joined_at is not None:
                logger.info(
                    f"Auto-attendance: Usuario {user_id} ya registrado en reunion "
                    f"{active_meeting.id} desde {invitation.dat_joined_at}"
                )
                # Si el admin cerró la sesión (dat_left_at set) y el usuario re-ingresa,
                # limpiar dat_left_at para que vuelva a aparecer como conectado
                needs_commit = False
                if invitation.dat_left_at is not None:
                    invitation.dat_left_at = None
                    invitation.updated_at = colombia_now()
                    needs_commit = True
                    logger.info(
                        f"Auto-attendance: dat_left_at limpiado para usuario {user_id} "
                        f"que re-ingresó a reunión {active_meeting.id}"
                    )
                delegators_count = await self._mark_delegators_attended(active_meeting.id, user_id, invitation.dat_joined_at)
                if needs_commit or delegators_count > 0:
                    await self.db.commit()
                return {
                    "registered": True,
                    "already_registered": True,
                    "meeting_id": active_meeting.id,
                    "meeting_title": active_meeting.str_title,
                    "meeting_type": active_meeting.str_meeting_type,
                    "joined_at": invitation.dat_joined_at.isoformat()
                }
            
            # 5.1 Verificar si ya existe registro en tbl_meeting_attendances
            # Usar FOR UPDATE para serializar requests concurrentes (evitar race condition)
            existing_attendance_query = select(MeetingAttendanceModel).where(
                MeetingAttendanceModel.int_meeting_id == active_meeting.id,
                MeetingAttendanceModel.int_user_id == user_id
            ).with_for_update()
            existing_attendance_result = await self.db.execute(existing_attendance_query)
            existing_attendance = existing_attendance_result.scalar_one_or_none()
            
            if existing_attendance:
                logger.info(
                    f"Auto-attendance: Usuario {user_id} ya tiene registro de asistencia "
                    f"en tbl_meeting_attendances para reunion {active_meeting.id}"
                )
                # Actualizar la invitacion tambien
                invitation.dat_joined_at = existing_attendance.dat_joined_at
                invitation.bln_actually_attended = True
                invitation.str_response_status = "attended"
                invitation.updated_at = colombia_now()
                await self._mark_delegators_attended(active_meeting.id, user_id, existing_attendance.dat_joined_at)
                await self.db.commit()
                return {
                    "registered": True,
                    "already_registered": True,
                    "meeting_id": active_meeting.id,
                    "meeting_title": active_meeting.str_title,
                    "meeting_type": active_meeting.str_meeting_type,
                    "str_modality": active_meeting.str_modality,
                    "joined_at": existing_attendance.dat_joined_at.isoformat()
                }
            
            # 6. Registrar la asistencia en la invitacion
            now = colombia_now()
            invitation.dat_joined_at = now
            invitation.bln_actually_attended = True
            invitation.str_response_status = "attended"
            invitation.str_invitation_status = "attended"
            invitation.updated_at = now
            invitation.updated_by = user_id
            
            # 7. Crear registro en tbl_meeting_attendances para consistencia
            # Envuelto en try/except IntegrityError como ultima capa de proteccion
            try:
                attendance = MeetingAttendanceModel(
                    int_meeting_id=active_meeting.id,
                    int_user_id=user_id,
                    str_attendance_type=active_meeting.str_modality,
                    dec_voting_weight=invitation.dec_voting_weight,
                    dat_joined_at=now,
                    int_total_duration_minutes=0,
                    bln_is_present=True,
                    bln_left_early=False,
                    int_rejoined_count=0
                )
                self.db.add(attendance)

                # 8. Registrar asistencia de usuarios que delegaron su poder a este usuario
                await self._mark_delegators_attended(active_meeting.id, user_id, now)

                await self.db.commit()
                await self.db.refresh(invitation)
                await self.db.refresh(attendance)
                
                logger.info(
                    f"Auto-attendance: Asistencia registrada automaticamente - "
                    f"Usuario {user_id} en reunion presencial {active_meeting.id} "
                    f"({active_meeting.str_title}) a las {invitation.dat_joined_at}. "
                    f"Attendance ID: {attendance.id}"
                )
                
                return {
                    "registered": True,
                    "already_registered": False,
                    "meeting_id": active_meeting.id,
                    "meeting_title": active_meeting.str_title,
                    "meeting_type": active_meeting.str_meeting_type,
                    "str_modality": active_meeting.str_modality,
                    "joined_at": invitation.dat_joined_at.isoformat(),
                    "attendance_id": attendance.id
                }
            except IntegrityError:
                # Race condition: otra request creo el registro entre el SELECT FOR UPDATE y el INSERT
                await self.db.rollback()
                logger.warning(
                    f"Auto-attendance: IntegrityError (duplicado) para usuario {user_id} "
                    f"en reunion {active_meeting.id} - registro ya existia"
                )
                return {
                    "registered": True,
                    "already_registered": True,
                    "meeting_id": active_meeting.id,
                    "meeting_title": active_meeting.str_title,
                    "meeting_type": active_meeting.str_meeting_type,
                    "joined_at": now.isoformat()
                }
            
        except Exception as e:
            # No propagamos la excepcion para no interrumpir el auto-login
            try:
                await self.db.rollback()
            except Exception:
                pass
            logger.error(
                f"Auto-attendance: Error al registrar asistencia automatica "
                f"para usuario {user_id}: {str(e)}"
            )
            return None
        
    async def get_meetings_by_residential_unit_with_quorum(
        self, residential_unit_id: int
    ) -> list:
        """
        Igual que get_meetings_by_residential_unit pero enriquece las reuniones
        'En Curso' con quorum_actual y quorum_total (excluyendo ADMIN).
        """
        from sqlalchemy import func, and_, or_
        from app.models.meeting_invitation_model import MeetingInvitationModel

        meetings = await self.get_meetings_by_residential_unit(residential_unit_id)

        result = []
        for meeting in meetings:
            meeting_dict = {
                "id": meeting.id,
                "str_title": meeting.str_title,
                "str_description": meeting.str_description,
                "str_meeting_type": meeting.str_meeting_type,
                "str_status": meeting.str_status,
                "str_modality": meeting.str_modality,
                "dat_schedule_date": meeting.dat_schedule_date.isoformat() if meeting.dat_schedule_date else None,
                "dat_actual_start_time": meeting.dat_actual_start_time.isoformat() if meeting.dat_actual_start_time else None,
                "dat_actual_end_time": meeting.dat_actual_end_time.isoformat() if meeting.dat_actual_end_time else None,
                "str_zoom_join_url": meeting.str_zoom_join_url,
                "int_zoom_meeting_id": meeting.int_zoom_meeting_id,
                "int_zoom_account_id": meeting.int_zoom_account_id,
                "bln_quorum_reached": meeting.bln_quorum_reached or False,
                "int_total_invitated": meeting.int_total_invitated or 0,
                "quorum_total": 0.0,
                "quorum_actual": 0.0,
                "connected_users_count": 0,
            }

            # Solo calcular quórum para reuniones En Curso
            if meeting.str_status == "En Curso":
                # Contar asistentes registrados (bln_actually_attended=True, sin exigir dat_left_at=None
                # porque los usuarios que cierran el navegador tienen dat_left_at seteado aunque
                # la reunión siga En Curso)
                connected_count_query = await self.db.execute(
                    select(func.count(MeetingInvitationModel.id)).where(
                        and_(
                            MeetingInvitationModel.int_meeting_id == meeting.id,
                            MeetingInvitationModel.str_apartment_number != 'ADMIN',
                            MeetingInvitationModel.bln_actually_attended == True,
                            MeetingInvitationModel.bln_marked_absent == False
                        )
                    )
                )
                meeting_dict["connected_users_count"] = connected_count_query.scalar() or 0

                # Quórum total (todos los invitados menos ADMIN) — usar dec_quorum_base para evitar doble conteo por delegaciones
                q_total = await self.db.execute(
                    select(func.coalesce(func.sum(MeetingInvitationModel.dec_quorum_base), 0)).where(
                        and_(
                            MeetingInvitationModel.int_meeting_id == meeting.id,
                            MeetingInvitationModel.str_apartment_number != 'ADMIN'
                        )
                    )
                )
                # Quórum actual (conectados: attended=True y no se han ido)
                q_actual = await self.db.execute(
                    select(func.coalesce(func.sum(MeetingInvitationModel.dec_voting_weight), 0)).where(
                        and_(
                            MeetingInvitationModel.int_meeting_id == meeting.id,
                            MeetingInvitationModel.str_apartment_number != 'ADMIN',
                            MeetingInvitationModel.bln_actually_attended == True,
                            MeetingInvitationModel.dat_left_at == None
                        )
                    )
                )
                meeting_dict["quorum_total"] = float(q_total.scalar() or 0)
                meeting_dict["quorum_actual"] = float(q_actual.scalar() or 0)

            result.append(meeting_dict)

        return result
