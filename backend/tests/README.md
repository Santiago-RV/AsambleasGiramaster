# Pruebas de integración

Desde `backend/`:

```bash
docker compose --env-file .env -f ../docker-compose.dev.yml up -d --wait mysql-test redis
.venv/bin/pip install -r requirements-dev.txt   # solo la primera vez
.venv/bin/python -m pytest
```

Los hooks de `.githooks/` ejecutan la suite antes de cada commit y push. Se activan una vez por clon:

```bash
git config core.hooksPath .githooks
```

Prueban el directorio de trabajo, incluidos los cambios sin agregar al commit.

Usan una base desechable (contenedor `mysql-test`, puerto 3307) y la base 15 de Redis. Zoom, Celery y el correo se simulan.

| Archivo | Cubre |
|---|---|
| `test_login.py` | Ingreso por rol, refresco, sesiones cerradas, usuarios deshabilitados, enlace automático |
| `test_users.py` | Creación de copropietarios, administradores y unidades |
| `test_meetings.py` | Reuniones virtuales y presenciales, inicio, ingreso, QR, ausentes |
| `test_polls.py` | Todos los tipos de encuesta y sus reglas de voto |
| `test_proxies.py` | Poderes, voto con poderes e ingreso de quien cedió |
| `test_permissions.py` | Lo prohibido para copropietarios y administradores de otra unidad |
| `test_full_flow.py` | Asamblea completa, presencial y virtual |

Las marcadas `xfail` son errores conocidos, anotados con su número en `docs/PLAN_CORRECCIONES.md`. Al corregir uno, su prueba "pasa inesperadamente" y la suite falla: quitar la marca.

No cubren las pantallas del frontend, el SDK de Zoom ni el envío real de correos.
