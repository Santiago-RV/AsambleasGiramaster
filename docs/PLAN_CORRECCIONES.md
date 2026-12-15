# Plan de correcciones pendientes

Análisis del 2026-12-14. **Confirmado**: verificado en el código. **Por confirmar**: reportado por la revisión, falta verificarlo.

## Ya corregido (sin desplegar)

- Pantalla en blanco al buscar en "Reunión en Curso" (traductor del navegador) y superposición de listas.
- Residentes presentes que no podían votar.
- Salir de Zoom finalizaba la reunión sin confirmar.
- Permisos: finalizar, editar y borrar reunión, enviar invitaciones, delegaciones, crear/editar/borrar copropietarios, reenviar credenciales, generar QR y crear invitación individual.
- Acceso de anfitrión a Zoom restringido al administrador de la unidad; las respuestas ya no incluyen el enlace de anfitrión.
- Botón "Finalizar reunión" en "Reunión en Curso" (no cierra la sala en Zoom).
- 8: solo el administrador de la unidad (o super admin) inicia la reunión.
- 9: controles de rol y unidad en unidades, residentes, reportes, llamados, ausentes, cierre de sesión, carga Excel e invitaciones.
- 10: canales en vivo con autorización y heartbeat.
- 12: usuarios deshabilitados y sesiones cerradas pierden el acceso. Los refresh tokens emitidos antes del despliegue no quedan ligados a su sesión (vencen en 7 días).
- 13: pantalla de recuperación ante errores de interfaz.
- 16: el voto múltiple se guarda completo o no se guarda.
- 17: el detalle de encuesta del admin se actualiza solo.
- 1: al iniciar la reunión se crean las invitaciones que falten.
- 2: el copropietario recupera las encuestas tras perder la conexión.
- 3: en votación presencial un error de red ya no cierra la sesión; reintenta.
- 5: el peso cedido se cuenta una sola vez. Las encuestas cerradas antes del despliegue conservan los totales duplicados.
- 22: con varias reuniones en curso, el ingreso por enlace automático y el escaneo QR ya no fallan.
- 23: las respuestas numéricas guardan decimales (aplicar `backend/migrations/add_decimals_to_poll_response_number.sql` antes de desplegar).

## Fase 1: antes de la próxima asamblea

| # | Problema | Dónde | Corrección propuesta | Estado |
|---|----------|-------|----------------------|--------|
| 4 | Votos duplicados y contadores descuadrados con votos simultáneos | `pool_service.py`, `poll_response_model.py` | Restricción única y actualización atómica en SQL | Por confirmar |
| 6 | El cifrado de contraseñas bloquea la API en ingresos masivos | `auth_endpoint.py`, `database.py` | Ejecutar Argon2 en un hilo, ajustar pool y workers | Por confirmar |

## Fase 2: seguridad

| # | Problema | Dónde | Corrección propuesta | Estado |
|---|----------|-------|----------------------|--------|
| 7 | El límite de intentos de login nunca bloquea (`is_allowed` devuelve una tupla) | `auth_endpoint.py` | Leer el primer valor. Antes, revisar el límite de 10 por hora por IP: en una asamblea muchos comparten IP | Confirmado |
| 11 | Clave secreta y contraseña de `admin` por defecto en el código | `config.py`, `database.py` | Exigir variables de entorno y cambiar la contraseña sembrada | Por confirmar en producción |

## Fase 3: estabilidad y experiencia

| # | Problema | Dónde | Corrección propuesta | Estado |
|---|----------|-------|----------------------|--------|
| 14 | Quórum incorrecto si el delegado sale o delega a su vez. Quien recibió un poder puede cederlo (confirmado por prueba) y el voto recibido se pierde | `meeting_service.py`, `voting_delegation_service.py` | Recalcular al salir e impedir cadenas | Por confirmar |
| 15 | "Mis Reuniones" no se actualiza al iniciar la asamblea | `MeetingsPage.jsx`, `CoDashboard.jsx` | `refetchInterval` y corregir la clave invalidada | Por confirmar |
| 18 | "Reunión en Curso" muestra un spinner completo tras cada acción | `ReunionEnCursoTab.jsx` | Sacar `refreshKey` de la clave y usar `refetch` | Por confirmar |
| 19 | En móvil la burbuja de datos tapa Zoom | `ZoomEmbed.jsx` | Diseño responsive y opción de cerrar | Por confirmar |
| 20 | El super admin no tiene botón para finalizar: solo la confirmación al salir de Zoom, que se pierde si la página redirige | `HomeSA.jsx` | Agregar "Finalizar reunión" en el panel | Confirmado |
| 21 | El administrador entra a Zoom por enlace externo (pestaña nueva, sin SDK): al terminar en Zoom la reunión sigue "En Curso" hasta que pulse "Finalizar" en la app | `AdDashboard.jsx`, `ReunionEnCursoTab.jsx` | Webhook `meeting.ended` de Zoom (el botón manual ya existe) | Confirmado |


## Encontrado al escribir las pruebas

| # | Problema | Dónde | Corrección propuesta | Estado |
|---|----------|-------|----------------------|--------|
| 24 | Crear una encuesta sin `int_option_order` responde 500 (la pantalla sí lo envía) | `pool_service.py` | Asignar el orden en el servidor | Confirmado |
