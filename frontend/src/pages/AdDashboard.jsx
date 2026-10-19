import { useState, useEffect, useMemo } from "react";
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Users, Video, FileText, HandCoins, LogOut, Calendar, Loader2, AlertTriangle, X } from 'lucide-react';
import Swal from 'sweetalert2';
import toast from 'react-hot-toast';
import DashboardLayout from "../components/layout/DashboardLayout";
import UsersPage from "../components/AdDashboard/UsersPage";
import AssembliesPage from "../components/AdDashboard/AssembliesPage";
import LivePage from "../components/AdDashboard/LivePage";
import ReportsPage from "../components/AdDashboard/ReportsPage";
import { formatDateLong } from "../utils/dateUtils";
import PowersManagementPage from "../components/AdDashboard/PowersManagementPage";
import ReunionEnCursoTab from "../components/AdDashboard/ReunionEnCursoTab";
import PowerModal from "../components/AdDashboard/PowerModal";
import ResidentModal from "../components/saDashboard/components/modals/ResidentModal";
import ExcelUploadModal from "../components/saDashboard/components/modals/ExcelUploadModal";
import MeetingModal from "../components/saDashboard/components/modals/MeetingModal";
import MeetingTypeSelector from "../components/saDashboard/components/modals/MeetingTypeSelector";
import ZoomMeetingContainer from "../components/AdDashboard/ZoomMeetingContainer";
import { useAuth } from "../hooks/useAuth";
import { useAuthContext } from "../providers/AuthProvider";
import { UserService } from "../services/api/UserService";
import { ResidentialUnitService } from "../services/api/ResidentialUnitService";
import { ResidentService } from "../services/api/ResidentService";
import { MeetingService } from "../services/api/MeetingService";

import GuestModal from '../components/saDashboard/components/modals/GuestModal';
import { useGuestOperations } from '../components/saDashboard/hooks/useGuestOperations';
import { GuestService } from '../services/api/GuestService';
import { showMeetingInvitationProgressModal } from '../components/common/BulkDeleteConfirmModal';
import { useProgressNotification } from '../contexts/ProgressNotificationContext';

export default function AppAdmin() {
  const [section, setSection] = useState("users");
  const [showUserForm, setShowUserForm] = useState(false);
  const [showAssemblyForm, setShowAssemblyForm] = useState(false);
  const [powerModalData, setPowerModalData] = useState(null);
  const [residentialUnitId, setResidentialUnitId] = useState(null);
  const [residentialUnitName, setResidentialUnitName] = useState("");
  const [selectedResident, setSelectedResident] = useState(null);
  const [residentModalMode, setResidentModalMode] = useState('create');
  const [showExcelModal, setShowExcelModal] = useState(false);
  const [showMeetingModal, setShowMeetingModal] = useState(false);
  const [meetingToEdit, setMeetingToEdit] = useState(null);
  const [isTypeSelectorOpen, setIsTypeSelectorOpen] = useState(false);
  const [meetingMode, setMeetingMode] = useState('virtual');
  const [showZoomMeeting, setShowZoomMeeting] = useState(null);
  const { logout } = useAuth();
  const { user: contextUser } = useAuthContext();

  // Fallback directo a localStorage si el contexto llega null
  const user = useMemo(() => {
    if (contextUser) return contextUser;
    try {
      const raw = localStorage.getItem('user');
      const token = localStorage.getItem('access_token');
      if (raw && token) return JSON.parse(raw);
      return null;
    } catch {
      return null;
    }
  }, [contextUser]);
  const queryClient = useQueryClient();
  const { startProgress, updateProgress, finishProgress } = useProgressNotification();
  const [showGuestModal, setShowGuestModal] = useState(false);

  // Verificar si es admin o superadmin
  const isAdmin = useMemo(() => {
    return user?.role === 'Super Administrador' || user?.role === 'Administrador';
  }, [user?.role]);

  // Hook para operaciones de invitados
  const { createGuestMutation } = useGuestOperations(residentialUnitId);

  // Query para obtener invitados
  const { data: guestsData, refetch: refetchGuests } = useQuery({
    queryKey: ['guests', residentialUnitId],
    queryFn: () => GuestService.getGuestsByUnit(residentialUnitId),
    enabled: !!residentialUnitId,
    retry: 1,
  });

  // Obtener la unidad residencial del administrador
  const {
    data: residentialUnitData,
    isLoading: isLoadingUnit,
    isError: isErrorUnit,
  } = useQuery({
    queryKey: ['admin-residential-unit'],
    queryFn: UserService.getMyResidentialUnit,
    retry: 1,
  });

  // Obtener detalles de la unidad residencial
  const {
    data: unitDetails,
    isLoading: isLoadingDetails,
  } = useQuery({
    queryKey: ['residential-unit-details', residentialUnitId],
    queryFn: () => ResidentialUnitService.getResidentialUnitById(residentialUnitId),
    enabled: !!residentialUnitId,
    retry: 1,
  });

  // Sincronizar datos de la unidad residencial
  useEffect(() => {
    if (residentialUnitData?.success && residentialUnitData?.data?.residential_unit_id) {
      setResidentialUnitId(residentialUnitData.data.residential_unit_id);
    }
  }, [residentialUnitData]);

  useEffect(() => {
    if (unitDetails?.success && unitDetails?.data?.str_name) {
      setResidentialUnitName(unitDetails.data.str_name);
    }
  }, [unitDetails]);

  // Configuración del menú del sidebar
  const menuItems = useMemo(() => [
    { id: 'users', label: 'Gestión de Copropietarios', icon: Users },
    { id: 'live', label: 'Encuestas', icon: Video },
    ...(isAdmin ? [{ id: 'meeting-progress', label: 'Reunión en Curso', icon: Calendar }] : []),
    { id: 'powers', label: 'Poderes', icon: HandCoins },
    { id: 'reports', label: 'Reportes', icon: FileText },
  ], [isAdmin]);

  // Títulos para cada sección
  const sectionTitles = useMemo(() => ({
    users: "Gestión de Co - propietarios",
    live: "Encuestas",
    ...(isAdmin ? { 'meeting-progress': 'Reunión en Curso' } : {}),
    powers: "Poderes",
    reports: "Reportes",
  }), [isAdmin]);

  const openPowerModal = (fromLabel, onConfirm) => {
    setPowerModalData({ fromLabel, onConfirm });
  };

  const closePowerModal = () => setPowerModalData(null);

  // Mutaciones para operaciones de residentes
  const createResidentMutation = useMutation({
    mutationFn: async (data) => {
      return await ResidentService.createResident(residentialUnitId, data);
    },
    onSuccess: (response) => {
      queryClient.invalidateQueries({ queryKey: ['residential-unit-residents', residentialUnitId] });
      Swal.fire({
        icon: 'success',
        title: '¡Éxito!',
        text: response.message || 'Copropietario creado exitosamente',
        toast: true,
        position: 'top-end',
        showConfirmButton: false,
        timer: 3000,
        backdrop: false,
      });
    },
    onError: (error) => {
      Swal.fire({
        icon: 'error',
        title: 'Error',
        text: error.response?.data?.message || error.message || 'Error al crear el copropietario',
      });
    },
  });

  const updateResidentMutation = useMutation({
    mutationFn: async ({ residentId, data }) => {
      return await ResidentService.updateResident(residentialUnitId, residentId, data);
    },
    onSuccess: (response) => {
      queryClient.invalidateQueries({ queryKey: ['residential-unit-residents', residentialUnitId] });
      Swal.fire({
        icon: 'success',
        title: '¡Éxito!',
        text: response.message || 'Copropietario actualizado exitosamente',
        toast: true,
        position: 'top-end',
        showConfirmButton: false,
        timer: 3000,
        backdrop: false,
      });
    },
    onError: (error) => {
      Swal.fire({
        icon: 'error',
        title: 'Error',
        text: error.response?.data?.message || error.message || 'Error al actualizar el copropietario',
      });
    },
  });

  // Handlers para el modal de residentes
  const handleOpenResidentModal = () => {
    setResidentModalMode('create');
    setSelectedResident(null);
    setShowUserForm(true);
  };

  const handleEditResident = (resident) => {
    setSelectedResident(resident);
    setResidentModalMode('edit');
    setShowUserForm(true);
  };

  const handleSubmitResident = (data, residentId, resetForm) => {
    if (residentModalMode === 'create') {
      createResidentMutation.mutate(data, {
        onSuccess: () => {
          resetForm();
          setShowUserForm(false);
        },
      });
    } else {
      // Validar que haya cambios
      if (Object.keys(data).length === 0) {
        Swal.fire({
          icon: 'info',
          title: 'Sin cambios',
          text: 'No se detectaron cambios para guardar',
          toast: true,
          position: 'top-end',
          showConfirmButton: false,
          timer: 3000,
          backdrop: false,
        });
        return;
      }

      updateResidentMutation.mutate(
        { residentId, data },
        {
          onSuccess: () => {
            resetForm();
            setShowUserForm(false);
            setSelectedResident(null);
          },
        }
      );
    }
  };

  // Handler para abrir modal de invitado
  const handleOpenGuestModal = () => {
    setShowGuestModal(true);
  };

  // Handler para cerrar modal de invitado
  const handleCloseGuestModal = () => {
    setShowGuestModal(false);
  };

  // Handler para crear invitado
  const handleCreateGuest = (guestData, resetForm) => {
    createGuestMutation.mutate(guestData, {
      onSuccess: () => {
        setShowGuestModal(false);
        if (resetForm) resetForm();
        refetchGuests(); // Recargar lista de invitados
        // También refrescar la lista de residentes para que aparezca el invitado
        queryClient.invalidateQueries({ queryKey: ['residential-unit-residents', residentialUnitId] });
        Swal.fire({
          icon: 'success',
          title: '¡Invitado Creado!',
          text: 'El invitado ha sido creado exitosamente y recibirá un correo con sus credenciales.',
          toast: true,
          position: 'top-end',
          showConfirmButton: false,
          timer: 3000,
          backdrop: false,
        });
      },
      onError: (error) => {
        console.error('Error al crear invitado:', error);
        Swal.fire({
          icon: 'error',
          title: 'Error',
          text: error.response?.data?.detail || 'No se pudo crear el invitado',
          confirmButtonColor: '#ef4444',
        });
      },
    });
  };

  // Mutación para crear reunión
  const createMeetingMutation = useMutation({
    mutationFn: async (data) => {
      // Mostrar loader mientras se verifica el servicio de correo
      Swal.fire({
        title: 'Verificando servicio de correo...',
        allowOutsideClick: false,
        showConfirmButton: false,
        didOpen: () => {
          Swal.showLoading();
        }
      });

      // Timeout de 3 segundos
      const timeoutPromise = new Promise((_, reject) =>
        setTimeout(() => reject(new Error('Timeout')), 3000)
      );

      try {
        const statusCheck = await Promise.race([
          ResidentService.checkCeleryStatus(),
          timeoutPromise
        ]);

        Swal.close();

        if (!statusCheck.data?.celery_available) {
          Swal.fire({
            icon: 'error',
            title: 'Servicio no disponible',
            html: `
              <div class="text-left">
                <p class="mb-2">${statusCheck.data?.message || 'El servicio de correos no está disponible en este momento.'}</p>
                <p class="text-sm text-gray-600 mb-2">Por favor, contacte a soporte técnico.</p>
                <p class="text-xs text-gray-500">Los mensajes permanecerán en espera y se enviarán una vez corregido el problema.</p>
              </div>
            `,
            confirmButtonText: 'Aceptar',
            confirmButtonColor: '#e74c3c'
          });
          throw new Error('Celery no disponible');
        }
      } catch {
        // Si falla por timeout o error, continuar con el envío
        Swal.close();
      }

      return await MeetingService.createMeeting(data);
    },
    onSuccess: async (response) => {
      queryClient.invalidateQueries({ queryKey: ['meetings', residentialUnitId] });
      
      const taskId = response.data?.invitation_task_id;
      const meetingTitle = response.data?.str_title || 'Reunión';
      
      if (taskId) {
        showMeetingInvitationProgressModal({
          meetingTitle: meetingTitle,
          total: response.data?.int_total_invitated || 0,
          pollProgressFn: () => ResidentService.getEmailTaskStatus(taskId),
          startProgress,
          updateProgress,
          finishProgress,
          timeoutMs: 120000,
          onTimeout: () => {
            Swal.fire({
              icon: 'warning',
              title: 'Tiempo de espera agotado',
              text: 'El servicio de correos tardó más de lo esperado. Por favor, contacte a soporte técnico.',
              confirmButtonText: 'Aceptar'
            });
          }
        });
      } else {
        Swal.fire({
          icon: 'success',
          title: '¡Reunión Creada!',
          text: response.message || 'La reunión de Zoom ha sido creada exitosamente',
          toast: true,
          position: 'top-end',
          showConfirmButton: false,
          timer: 3000,
          backdrop: false,
        });
      }
    },
    onError: (error) => {
      Swal.fire({
        icon: 'error',
        title: 'Error',
        text: error.response?.data?.message || error.message || 'Error al crear la reunión',
      });
    },
  });

  // Handler para crear reunión - abre selector de tipo (Virtual/Presencial)
  const handleCreateMeeting = () => {
    setIsTypeSelectorOpen(true);
  };

  // Handler para enviar el formulario de reunión
  const handleSubmitMeeting = (data, { isEditing, meetingId, onSuccess }) => {
    if (isEditing && meetingId) {
      const updateData = {
        str_title: data.str_title,
        str_description: data.str_description || '',
        str_meeting_type: data.str_meeting_type,
        bln_allow_delegates: data.bln_allow_delegates,
        bln_cloud_recording: meetingMode === 'virtual' && data.bln_cloud_recording,
        dat_schedule_date: data.dat_schedule_start,
      };
      MeetingService.updateMeeting(meetingId, updateData)
        .then(() => {
          queryClient.invalidateQueries({ queryKey: ['meetings', residentialUnitId] });
          Swal.fire({
            icon: 'success',
            title: '¡Reunión Actualizada!',
            text: 'Los cambios se han guardado correctamente',
            toast: true,
            position: 'top-end',
            showConfirmButton: false,
            timer: 3000,
            backdrop: false,
          });
          onSuccess?.();
          setShowMeetingModal(false);
          setMeetingToEdit(null);
        })
        .catch((error) => {
          Swal.fire({
            icon: 'error',
            title: 'Error al actualizar',
            text: error.response?.data?.message || error.message || 'No se pudo actualizar la reunión',
            confirmButtonColor: '#ef4444',
          });
        });
    } else {
      const createData = {
        int_id_residential_unit: parseInt(residentialUnitId),
        str_title: data.str_title,
        str_description: data.str_description || '',
        str_meeting_type: data.str_meeting_type,
        bln_allow_delegates: data.bln_allow_delegates,
        bln_cloud_recording: meetingMode === 'virtual' && data.bln_cloud_recording,
        int_estimated_duration: 0,
        dat_schedule_date: data.dat_schedule_start,
        str_modality: meetingMode,
        int_zoom_account_id: meetingMode === 'virtual' && data.int_zoom_account_id
          ? parseInt(data.int_zoom_account_id) : null,
        frontend_url: window.location.origin,
      };
      createMeetingMutation.mutate(createData, {
        onSuccess: () => {
          onSuccess?.();
          setShowMeetingModal(false);
        },
      });
    }
  };

  // Handler para editar una reunión
  const handleEditMeeting = (meeting) => {
    setMeetingToEdit(meeting);
    setMeetingMode(meeting.str_modality === 'virtual' ? 'virtual' : 'presencial');
    setShowMeetingModal(true);
  };

  // Handler para cerrar el modal de reunión
  const handleCloseMeetingModal = () => {
    setShowMeetingModal(false);
    setMeetingToEdit(null);
  };

  // Handler para unirse a una reunión usando Zoom Embebido
  const handleJoinMeeting = async (meeting) => {
    // Si es reunion presencial, solo cambiar estado y mostrar confirmacion
    if (meeting.str_modality === 'presencial') {
      try {
        await MeetingService.startMeeting(meeting.id);
        queryClient.invalidateQueries({ queryKey: ['meetings', residentialUnitId] });
        Swal.fire({
          icon: 'success',
          title: 'Reunion Presencial En Curso',
          html: `
            <div class="text-left">
              <div class="bg-emerald-50 p-3 rounded-lg mb-3">
                <p class="font-semibold text-emerald-800">${meeting.titulo}</p>
                <p class="text-sm text-emerald-700 mt-1">Estado: <strong>En Curso</strong></p>
              </div>
              <p class="text-sm text-gray-600">
                Utilice el escaner QR para registrar la asistencia de los copropietarios.
              </p>
            </div>
          `,
          confirmButtonColor: '#10b981',
          confirmButtonText: 'Entendido',
        });
      } catch (error) {
        Swal.fire({
          icon: 'error',
          title: 'Error',
          text: error.response?.data?.message || error.message || 'Error al iniciar la reunion presencial',
          confirmButtonColor: '#dc2626',
        });
      }
      return;
    }

    // Reunion virtual - flujo con Zoom
    // Validar que la reunión tenga datos de Zoom
    if (!meeting.zoom_meeting_id && !meeting.meeting_url) {
      Swal.fire({
        icon: 'error',
        title: 'URL no disponible',
        text: 'La URL de la reunión no está disponible aún. Por favor, verifica que la reunión haya sido creada correctamente en Zoom.',
        confirmButtonColor: '#3498db',
      });
      return;
    }

    // La pestaña se abre YA, dentro del gesto del clic: un window.open después de
    // los await (startMeeting + start_url de Zoom) pierde la activación del usuario
    // y Safari/iOS (y Chrome si Zoom tarda >5s) lo bloquean como popup sin aviso.
    const zoomWindow = window.open('', '_blank');
    if (zoomWindow) {
      zoomWindow.document.title = 'Abriendo Zoom...';
      zoomWindow.document.body.innerHTML =
        '<p style="font-family:sans-serif;padding:24px">Abriendo la reunión en Zoom...</p>';
    }

    try {
      await MeetingService.startMeeting(meeting.id);
      queryClient.invalidateQueries({ queryKey: ['meetings', residentialUnitId] });

      // Pedir un start_url FRESCO a Zoom para iniciar como anfitrión.
      // El start_url guardado al crear la reunión caduca (~2h) y deja al admin
      // en "esperando a que el anfitrión inicie la reunión".
      let url = meeting.zoom_start_url || meeting.meeting_url;
      try {
        const startUrlResponse = await MeetingService.getHostStartUrl(meeting.id);
        if (startUrlResponse?.data?.start_url) {
          url = startUrlResponse.data.start_url;
        }
      } catch (startUrlError) {
        console.warn('⚠️ No se pudo obtener start_url fresco, usando el almacenado:', startUrlError);
      }

      if (zoomWindow && !zoomWindow.closed) {
        zoomWindow.opener = null;
        zoomWindow.location.href = url;
      } else {
        // Popup bloqueado: ofrecer el link para abrirlo con un clic directo
        Swal.fire({
          icon: 'info',
          title: 'Abrir reunión en Zoom',
          html: `<a href="${url}" target="_blank" rel="noopener noreferrer" style="color:#2563eb;font-weight:600">Haz clic aquí para iniciar la reunión</a>`,
          showConfirmButton: false,
          showCloseButton: true,
        });
      }
    } catch (error) {
      zoomWindow?.close();
      Swal.fire({
        icon: 'error',
        title: 'Error al iniciar la reunion',
        text: error.response?.data?.message || error.message || 'No se pudo marcar la reunion como En Curso. Intenta de nuevo.',
        confirmButtonColor: '#dc2626',
      });
    }
  };

  // Handler para cerrar el Zoom
  const handleCloseZoom = () => {
    setShowZoomMeeting(null);
  };

  // Mutación para finalizar reunión
  const endMeetingMutation = useMutation({
    mutationFn: async (meetingId) => {
      return await MeetingService.endMeeting(meetingId);
    },
    onSuccess: async (response) => {
      await queryClient.refetchQueries({ queryKey: ['meetings', residentialUnitId] });
      Swal.fire({
        icon: 'success',
        title: 'Reunión Finalizada',
        text: response.message || 'La reunión ha sido finalizada exitosamente',
        toast: true,
        position: 'top-end',
        showConfirmButton: false,
        timer: 3000,
        backdrop: false,
      });
    },
    onError: (error) => {
      Swal.fire({
        icon: 'error',
        title: 'Error',
        text: error.response?.data?.message || error.message || 'Error al finalizar la reunión',
      });
    },
  });

  // Handler para finalizar una reunión
  const handleEndMeeting = async (meeting) => {
    const result = await Swal.fire({
      title: '¿Finalizar Reunión?',
      html: `
        <div class="text-left">
          <p class="mb-3">¿Estás seguro de que deseas finalizar esta reunión?</p>
          <div class="bg-blue-50 p-3 rounded-lg">
            <p class="font-semibold text-blue-800">${meeting.titulo}</p>
            <p class="text-sm text-blue-700 mt-1">
              <strong>Fecha:</strong> ${formatDateLong(meeting.fecha)}
            </p>
          </div>
          <p class="text-xs text-gray-600 mt-3">
            <AlertTriangle size={14} className="inline mr-1" /> Esta acción marcará la reunión como finalizada y no podrá deshacerse.
          </p>
        </div>
      `,
      icon: 'warning',
      showCancelButton: true,
      confirmButtonColor: '#ef4444',
      cancelButtonColor: '#6b7280',
      confirmButtonText: 'Sí, Finalizar',
      cancelButtonText: 'Cancelar',
      width: '500px',
    });

    if (result.isConfirmed) {
      endMeetingMutation.mutate(meeting.id);
    }
  };

  // Mostrar loading mientras carga la unidad residencial
  if (isLoadingUnit || isLoadingDetails) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-gray-50">
        <div className="text-center">
          <Loader2 className="animate-spin text-emerald-600 mx-auto mb-4" size={48} />
          <p className="text-gray-600 font-semibold">Cargando información...</p>
        </div>
      </div>
    );
  }

  // Mostrar error si no se pudo cargar la unidad residencial
  if (isErrorUnit || !residentialUnitId) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-gray-50">
        <div className="bg-white rounded-xl shadow-lg p-8 max-w-md text-center border border-red-200">
          <AlertTriangle size={48} className="text-red-500 mx-auto mb-4" />
          <h2 className="text-xl font-bold text-gray-800 mb-2">
            Error al Cargar Información
          </h2>
          <p className="text-gray-600 mb-4">
            {isErrorUnit
              ? 'No se pudo obtener tu información de unidad residencial'
              : 'No estás asociado a ninguna unidad residencial'}
          </p>
          <p className="text-sm text-gray-500">
            Por favor, contacta al superadministrador del sistema
          </p>
        </div>
      </div>
    );
  }

  // Header personalizado con usuario y cerrar sesión
  const headerContent = (
    <div className="px-4 md:px-8 py-4 flex justify-between items-center gap-4">
      <div className="flex items-center gap-4 min-w-0">
        <h1 className="text-lg md:text-2xl font-bold text-gray-800 truncate">
          {sectionTitles[section]}
        </h1>
      </div>

      <div className="flex items-center gap-2 md:gap-4 shrink-0">
        {/* Separador */}
        <div className="hidden sm:block w-px h-8 bg-gray-300"></div>

        {/* Perfil de usuario */}
        <div className="flex items-center gap-2 md:gap-3">

          {/* Avatar (siempre visible) */}
          <div className="w-8 h-8 md:w-10 md:h-10 rounded-full bg-linear-to-br from-[#059669] to-[#10b981] flex items-center justify-center text-white font-bold shadow-md text-sm md:text-base">
            {user?.name
              ? user.name.split(' ').map(n => n[0]).join('').toUpperCase().slice(0, 2)
              : user?.role?.charAt(0).toUpperCase() || 'A'
            }
          </div>

          {/* Nombre + correo (solo desktop) */}
          <div className="hidden lg:flex flex-col">
            <span className="text-sm font-semibold text-gray-800">
              {user?.name || user?.role || 'Administrador'}
            </span>
            <span className="text-xs text-gray-500">
              {user?.email || ''}
            </span>
          </div>

        </div>

        {/* Cerrar sesión */}
        <button
          onClick={logout}
          className="p-2 md:p-3 text-gray-600 hover:text-red-600 hover:bg-red-50 rounded-lg transition-colors"
          title="Cerrar sesión"
        >
          <LogOut size={18} />
        </button>
      </div>
    </div>
  );

  // Si está mostrando Zoom, renderizar en pantalla completa
  if (showZoomMeeting) {
    return (
      <div className="w-screen h-screen overflow-hidden bg-gray-900">
        {/* Zoom embebido usando SDK Embedded - Pantalla completa */}
        <ZoomMeetingContainer
          meetingData={showZoomMeeting}
          onClose={handleCloseZoom}
          startFullscreen={true}
        />
      </div>
    );
  }

  return (
    <DashboardLayout
      title={residentialUnitName || "Asambleas Digital"}
      subtitle={"Administrador"}
      menuItems={menuItems}
      activeTab={section}
      onTabChange={setSection}
      gradientFrom="#047857"
      gradientTo="#065f46"
      accentColor="#10b981"
      header={headerContent}
    >

      {section === "users" && (
        <UsersPage
          residentialUnitId={residentialUnitId}
          unitName={residentialUnitName}
          onCreateUser={handleOpenResidentModal}
          onEditUser={handleEditResident}
          onUploadExcel={() => setShowExcelModal(true)}
          onCreateMeeting={handleCreateMeeting}
          onJoinMeeting={handleJoinMeeting}
          onEndMeeting={handleEndMeeting}
          onEditMeeting={handleEditMeeting}
          onTransferPower={(fromLabel, onConfirm) =>
            openPowerModal(fromLabel, onConfirm)
          }
          onCreateGuest={handleOpenGuestModal}
        />
      )}
      {section === "assemblies" && (
        <AssembliesPage
          onCreateAssembly={() => setShowAssemblyForm(true)}
        />
      )}
      {section === "live" && <LivePage />}
      {section === "meeting-progress" && <ReunionEnCursoTab />}
      {section === "powers" && <PowersManagementPage />}
      {section === "reports" && <ReportsPage />}

      <ResidentModal
        isOpen={showUserForm}
        onClose={() => {
          setShowUserForm(false);
          setSelectedResident(null);
        }}
        onSubmit={handleSubmitResident}
        mode={residentModalMode}
        resident={selectedResident}
        isSubmitting={createResidentMutation.isPending || updateResidentMutation.isPending}
      />

      <ExcelUploadModal
        isOpen={showExcelModal}
        onClose={() => setShowExcelModal(false)}
        unitId={residentialUnitId}
        onSuccess={() => {
          queryClient.invalidateQueries({ queryKey: ['residential-unit-residents', residentialUnitId] });
        }}
      />

      <MeetingTypeSelector
        isOpen={isTypeSelectorOpen}
        onClose={() => setIsTypeSelectorOpen(false)}
        onSelect={(mode) => {
          setMeetingMode(mode);
          setIsTypeSelectorOpen(false);
          setShowMeetingModal(true);
        }}
      />

      <MeetingModal
        isOpen={showMeetingModal}
        onClose={handleCloseMeetingModal}
        onSubmit={handleSubmitMeeting}
        isSubmitting={createMeetingMutation.isPending}
        meetingMode={meetingMode}
        meetingToEdit={meetingToEdit}
      />

      {showAssemblyForm && (
        <div className="fixed inset-0 z-50 flex items-start justify-center pt-24">
          <div className="bg-white rounded-lg shadow-lg w-[min(900px,95%)] p-6">
            <button
              className="float-right text-sm text-gray-500 hover:text-gray-700"
              onClick={() => setShowAssemblyForm(false)}
            >
              <X size={20} />
            </button>
            <h3 className="text-lg font-semibold mb-4">Crear/Editar Asamblea</h3>
            <p className="text-sm text-gray-600">Formulario de asamblea</p>
            <div className="mt-4 flex gap-2">
              <button
                className="px-4 py-2 bg-green-600 text-white rounded"
                onClick={() => { toast.success('Asamblea guardada'); setShowAssemblyForm(false); }}
              >
                Guardar Asamblea
              </button>
              <button className="px-4 py-2 bg-gray-300 rounded" onClick={() => setShowAssemblyForm(false)}>
                Cancelar
              </button>
            </div>
          </div>
        </div>
      )}

      {powerModalData && (
        <PowerModal
          fromLabel={powerModalData.fromLabel}
          onClose={closePowerModal}
          onConfirm={(to, type) => {
            toast.success(`Poder cedido a ${to} (${type})`);
            if (powerModalData.onConfirm) powerModalData.onConfirm(to, type);
            closePowerModal();
          }}
        />
      )}

      {/* Modal para crear invitado */}
      <GuestModal
        isOpen={showGuestModal}
        onClose={handleCloseGuestModal}
        onSubmit={handleCreateGuest}
        isSubmitting={createGuestMutation.isPending}
      />
    </DashboardLayout>
  );
}
