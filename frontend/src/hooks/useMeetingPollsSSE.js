import { useEffect, useRef, useState } from 'react';

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8005/api/v1';

/**
 * Suscribe a eventos SSE de encuestas de una reunión.
 * Los eventos emitidos mientras no hay conexión se pierden, así que además avisa
 * con { type: "resync" } cada vez que conecta y, mientras siga caída, cada 20 s.
 *
 * @param {Object} options
 * @param {number|null} options.meetingId - ID de la reunión a escuchar
 * @param {boolean} options.enabled - Si false, no conecta (ej: usuarios invitados)
 * @param {Function} options.onEvent - Callback(data) cuando hay que actualizar las encuestas
 *   data tiene forma: { type: "poll_started" | "poll_ended" | "resync", poll_id?: number }
 * @returns {{ isConnected: boolean }}
 */
export function useMeetingPollsSSE({ meetingId, enabled = true, onEvent }) {
  const [isConnected, setIsConnected] = useState(false);
  const onEventRef = useRef(onEvent);
  useEffect(() => { onEventRef.current = onEvent; });

  useEffect(() => {
    if (!enabled || !meetingId) return;

    let es = null;
    const resync = () => onEventRef.current?.({ type: 'resync' });

    const connect = () => {
      es?.close();
      const token = localStorage.getItem('access_token');
      if (!token) return;

      es = new EventSource(`${API_BASE_URL}/polls/meeting/${meetingId}/events?token=${encodeURIComponent(token)}`);
      es.onopen = () => {
        setIsConnected(true);
        resync();
      };
      es.onmessage = (event) => {
        try {
          onEventRef.current?.(JSON.parse(event.data));
        } catch {
          // ignorar mensajes mal formados
        }
      };
      es.onerror = () => setIsConnected(false);
    };

    // Al volver a la pestaña o recuperar la red, la conexión puede estar muerta sin avisar
    const recover = () => {
      if (document.visibilityState !== 'visible') return;
      connect();
      resync();
    };

    // Respaldo: EventSource deja de reintentar si el servidor responde con error
    const fallback = setInterval(() => {
      if (es?.readyState === EventSource.OPEN) return;
      resync();
      if (!es || es.readyState === EventSource.CLOSED) connect();
    }, 20000);

    connect();
    document.addEventListener('visibilitychange', recover);
    window.addEventListener('online', recover);

    return () => {
      clearInterval(fallback);
      document.removeEventListener('visibilitychange', recover);
      window.removeEventListener('online', recover);
      es?.close();
      setIsConnected(false);
    };
  }, [meetingId, enabled]);

  return { isConnected };
}
