# Zoom Meeting SDK Web: límites y prerequisitos

Por qué el anfitrión no siempre ve los controles nativos de Zoom (grabación, encuestas)
dentro de la reunión embebida, y qué hace falta para que aparezcan.

## Dos formas distintas de entrar a una reunión

| Rol | Cómo entra | Controles nativos |
|---|---|---|
| **Super Administrador** | SDK Web embebido (`HomeSA.jsx` monta `ZoomMeetingContainer`) | Sujetos a los límites de abajo |
| **Administrador** | `window.open(start_url)` (`AdDashboard.jsx`), abre el cliente nativo de Zoom | Todos |
| **Copropietario / Invitado** | SDK Web embebido (`ZoomEmbed`), `role: 0` | Ninguno (es participante) |

Esa asimetría explica que el Administrador vea todo y el Super Administrador no: no es
un permiso de la app, son dos clientes de Zoom distintos.

## Requisito transversal: el ZAK

Para que el SDK Web trate al usuario como **anfitrión** no alcanza con firmar el JWT con
`role: 1`. Hace falta además el **ZAK** (Zoom Access Key) del host, que se pide con:

```
GET https://api.zoom.us/v2/users/me/token?type=zak
```

y se pasa en `ZoomMtg.join({ zak })`. **Sin ZAK el usuario entra como participante**: sala
de espera, sin grabación, sin encuestas y sin ningún control de host.

Ese endpoint exige el scope **`user:read:token`** (o `user:read:token:admin`) en la app
**Server-to-Server OAuth** del Marketplace de Zoom. Si falta, Zoom responde:

```
400 {"code":4711,"message":"Invalid access token, does not contain scopes:[user:read:token, user:read:token:admin]."}
```

Scopes relacionados que conviene tener en la misma app, porque el diagnóstico los usa:

- `user:read:user` / `user:read:user:admin` — leer el plan de la cuenta.
- `user:read:settings` / `user:read:settings:admin` — leer los ajustes de grabación.

Desde `POST /api/v1/zoom/generate-signature`, si el ZAK no se puede obtener y se pidió
`role: 1`, el backend responde **503** con el detalle en vez de entregar una firma que
dejaría al anfitrión mudo como participante.

## Grabación

El Meeting SDK Web **solo soporta grabación en la nube**. La grabación local no existe
ahí, sin importar los ajustes de la cuenta. El botón de grabar aparece únicamente si se
cumple todo esto:

1. La cuenta Zoom es **licenciada** (`type: 2`); en plan Basic no hay cloud recording.
2. **Cloud recording habilitado** en los ajustes de la cuenta en el portal de Zoom.
3. El usuario entró **efectivamente como anfitrión**, o sea `role: 1` **y** ZAK válido.

El sistema es **multi-cuenta**: cada reunión se crea con la cuenta Zoom indicada en
`int_zoom_account_id`, así que el plan hay que verificarlo en **esa** cuenta, no en
"la cuenta de Zoom" en general.

Al crear una reunión virtual, el formulario trae marcado **"Grabar automáticamente en la
nube"** (`bln_cloud_recording`). Con el check, la reunión se crea con
`auto_recording: "cloud"` (`backend/app/services/zoom_api_service.py`, `create_meeting`) y
Zoom empieza a grabar solo cuando el anfitrión inicia la reunión, sin que nadie apriete el
botón. Esto funciona igual para el Administrador (cliente nativo) y el Super Administrador
(SDK Web). Si se cambia al editar, se aplica en Zoom con `PATCH /meetings/{id}`
(`set_auto_recording`). Los puntos 1 y 2 siguen siendo obligatorios: en una cuenta Basic,
Zoom ignora el ajuste.

## Encuestas

El SDK Web **no permite crear encuestas**: solo lanzar las que ya existen en la reunión,
creadas antes desde el portal web o vía `POST /v2/meetings/{meetingId}/polls`.

La app **no usa las encuestas nativas de Zoom** y es deliberado: no soportan voto
ponderado por coeficiente ni cómputo de cuórum, que es justamente lo que exige una
asamblea de copropietarios. La votación vive en la app (`PollService`) y se opera desde
`MeetingPollsPanel`, que se monta por encima del cliente de Zoom con un portal
(`zIndex: 10002` contra el `9999` de `#zmmtg-root`).

## Diagnóstico

```bash
python backend/test/diag_zoom_host_capabilities.py            # todas las cuentas
python backend/test/diag_zoom_host_capabilities.py <meeting_id>  # + la cuenta de esa reunión
```

Informa, por cuenta: tipo de plan, si cloud recording y encuestas están habilitados, y si
el ZAK se obtiene — con el error crudo de Zoom cuando falla, que es lo que delata un
scope faltante.
