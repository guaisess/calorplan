# Calorplan — Diseño técnico

**Versión del documento:** 2026.12.7
**Estado:** implementado; las secciones 4, 12 y 13 recogen el planteamiento inicial
**Autor:** guaisess
**Dominio de la integración:** `calorplan`

## 1. Objetivo

Programador de calefacción por habitación para Home Assistant, distribuido como **integración personalizada vía HACS (repositorio público)**.

- Cada habitación tiene **tramos** horarios y cada tramo tiene sus **condiciones** (temperatura exterior, temperatura interior, días).
- Un único motor interno ejecuta los tramos; no hay automatizaciones por habitación.
- **Avisos configurables** por tramo: ninguno, solo encendido, solo apagado o ambos, con elección de canales.
- **Edición visual** (panel en la barra lateral + tarjeta Lovelace). Sin tocar YAML.
- Replica la lógica actual (ver sección 4) para poder migrar sin perder funciones.

Fuera de alcance de la primera versión: refrigeración, aprendizaje adaptativo (precalentamiento), multi-zona con prioridades.

## 2. Decisiones ya tomadas

| Tema | Decisión |
|---|---|
| Distribución | Repositorio HACS público (`hacs.json`, README, traducciones, tests, CI desde el inicio). |
| Edición | Panel visual + tarjeta, en una segunda fase. |
| Alcance | Replicar lo actual: bloqueo infantil, mínimo de varios sensores, reintentos de apagado, modo ausencia. |
| Convenciones | Código comentado en español, orientado a objetos, ficheros pequeños, sin valores fijos en el código (todo en configuración), versión `AAAA.MM.V`. |

## 3. Arquitectura

```
┌──────────────── Frontend (panel + tarjeta) ───────────────┐
│  Editor de tramos · línea de tiempo · simulador           │
└───────────────┬───────────────────────────────────────────┘
                │ WebSocket API (calorplan/*)
┌───────────────▼───────────────────────────────────────────┐
│ Integración Python                                         │
│  Almacén (Store)  ←→  Modelos  ←→  Motor                   │
│                                     ├─ Planificador (disparos)
│                                     ├─ Evaluador (condiciones)
│                                     ├─ Ejecutor (acciones + verificación)
│                                     └─ Notificador (canales)
│  Entidades: switch · sensor · binary_sensor                │
│  Servicios · Eventos del bus                               │
└────────────────────────────────────────────────────────────┘
```

Principios:

- **Una única fuente de verdad**: el almacén (`.storage/calorplan`). El frontend solo lo modifica por la API WebSocket.
- **El motor no conoce marcas**: habla con `climate.*`, `switch.*` y `fan.*` a través de la capa "actuador".
- **Todo es observable**: cada decisión (encendió, no encendió y por qué) queda como atributo y como evento.

## 4. Lógica actual que se replica

Extraída de `automations.yaml` y `scripts.yaml`:

| Función actual | Cómo se cubre |
|---|---|
| Mínimo de varios sensores por habitación (`float(99)` si falla) | Agregación `min` de la lista de sensores; **no disponibles se ignoran**. Si todos fallan, política configurable (por defecto: no encender, como ahora). |
| Exterior = mínimo entre exterior y porche | Lista de sensores exteriores global, misma agregación. |
| Encender solo si `Ext < X` y `T < Y` | Condiciones por tramo. |
| `climate.set_hvac_mode heat` + `set_temperature` + bloqueo infantil + aviso | Actuador `climate` con `child_lock_switch` opcional. |
| Apagado solo si el climate está en `heat` | Comportamiento `off_only_if_heating` (activo por defecto). |
| Reintento de apagado a +5 min | `retry_off_minutes` por tramo. |
| Apagado de toalleros: espera disponibilidad, hasta 5 intentos, aviso si falla | **Verificación de apagado** en el ejecutor (`verify_attempts`, `verify_timeout`) con aviso de fallo siempre activo. |
| Toalleros: encender y apagar tras 1 h 30 / 1 h 45 | Tramo con `duration_minutes` en lugar de hora de fin. |
| 5 automatizaciones «Anular encendido…» | Un único interruptor global **modo ausencia** (y uno por habitación). |
| Avisos de Telegram | Canales de aviso configurables (ver sección 7). |

## 5. Modelo de datos

```jsonc
{
  "version": 1,
  "global": {
    "outdoor_sensors": ["sensor.temperatura_exterior", "sensor.temperatura_porche"],
    "away_mode": false,
    "unavailable_policy": "do_not_start",       // do_not_start | start_anyway
    "channels": [
      { "id": "telegram", "type": "notify", "service": "notify.telegram_ejemplo" },
      { "id": "movil",    "type": "notify", "service": "notify.mobile_app_ejemplo" }
    ],
    "default_notify": { "mode": "both", "channels": ["telegram"] }
  },
  "rooms": [
    {
      "id": "dormitorio",
      "name": "Dormitorio",
      "enabled": true,
      "actuator": {
        "type": "climate",                       // climate | switch | fan
        "entity_id": "climate.calefaccion_dormitorio",
        "child_lock_switch": "switch.calefaccion_dormitorio_bloqueo_infantil",
        "off_only_if_heating": true,
        "verify_attempts": 3
      },
      "sensors": [
        "sensor.dormitorio_temperatura",
        "sensor.dormitorio_temperatura_2"
      ],
      "notify": null,                            // null = hereda de global
      "slots": [
        {
          "id": "manana",
          "name": "Madrugada",
          "enabled": true,
          "days": [0, 1, 2, 3, 4],               // 0 = lunes
          "start": "06:00",
          "end": "07:00",                        // o "duration_minutes": 90
          "setpoint": 20,
          "retry_off_minutes": 5,
          "conditions": { "outdoor_below": 10, "indoor_below": 16 },
          "notify": { "mode": "both", "channels": ["telegram", "movil"] }
        }
      ]
    }
  ]
}
```

Reglas de validación (al guardar, en el servidor):

- Tramos de una misma habitación **no se solapan** (se admite cruzar medianoche).
- `end` o `duration_minutes`, nunca los dos.
- Las entidades deben existir; los sensores deben ser de temperatura.
- Cualquier cambio de esquema incrementa `version` y tiene migración.

## 6. Semántica del motor

1. **Planificación**: por cada tramo se calculan el inicio y el fin, y se programa el evento más próximo con `async_track_point_in_time`. Se recalcula al guardar cambios. Los instantes se comparan en UTC, para que los cambios de hora no pierdan ni repitan eventos.
2. **Inicio de tramo** (si la habitación y el tramo están habilitados y no hay modo ausencia):
   1. Evalúa las condiciones (`outdoor_below` y `indoor_below` con los valores en ese instante).
   2. Si se cumplen: ejecuta el actuador (`heat`, temperatura objetivo, bloqueo infantil) y envía el aviso de encendido.
   3. Si no: registra el motivo ("exterior 17 ≥ 15") y **no** avisa, salvo que el tramo tenga activado «avisar también si se omite».
3. **Fin de tramo**: apaga con `off_only_if_heating`, verifica el estado con reintentos y envía el aviso de apagado. Programa el reintento a `retry_off_minutes`.
4. **Arranque de Home Assistant dentro de un tramo**: política `catch_up` configurable (`none` por defecto; `evaluate` aplica el tramo activo si las condiciones se cumplen).
5. **Modo ausencia**: los inicios se omiten. Los finales y reintentos de apagado **siguen funcionando** (nunca deja algo encendido).
6. **Fallos**: actuador no disponible, apagado no verificado o sensor sin datos generan un aviso de error independiente de la configuración de avisos.
7. **Repaso periódico**: cada `REPASO_MINUTOS` se reintentan los apagados debidos y los encendidos fallidos de un tramo en curso, sin repetir el aviso de fallo. Un encendido, como mucho `REINTENTOS_ENCENDIDO_MAX` veces por tramo.
8. **Concurrencia**: los cambios del plan van de uno en uno (`_cerrojo_plan`) y las acciones sobre una habitación también (un cerrojo por habitación).

## 7. Avisos

- Modo por tramo: `none` · `on` · `off` · `both`. Se hereda: tramo → habitación → global.
- Canales: tipo `notify` (cualquier servicio `notify.*`: Telegram, móvil, etc.). Cada tramo elige qué canales usa.
- Plantilla de mensaje con variables: `{room}`, `{slot}`, `{action}`, `{setpoint}`, `{outdoor}`, `{indoor}`, `{reason}`, `{time}`. Una plantilla global editable y una opcional por canal.
- Evento del bus `calorplan_action` en cada acción (para automatizaciones externas).
- Servicio `calorplan.test_notification` para probar un canal desde el panel.

## 8. Entidades, servicios y eventos

Entidades:

| Plataforma | Entidad | Contenido |
|---|---|---|
| `switch` | `switch.calorplan_<hab>` | Habilita o deshabilita la habitación. |
| `switch` | `switch.calorplan_modo_ausencia` | Modo ausencia global. |
| `sensor` | `sensor.calorplan_<hab>_proximo` | Próximo evento (marca de tiempo); atributos: tramo, acción, condiciones. |
| `sensor` | `sensor.calorplan_<hab>_ultima_accion` | Última decisión y su motivo. |
| `binary_sensor` | `binary_sensor.calorplan_<hab>_tramo_activo` | `on` dentro de un tramo habilitado. |

Servicios: `import_config`, `run_slot` (ejecutar ahora), `set_away`, `set_room_enabled`, `set_group_enabled`, `set_pause`, `clear_pause`, `test_notification` y `reload`.
La creación y edición de tramos va por la API WebSocket del panel (con validación), no por servicios.

## 9. Frontend

- **Panel lateral** (`calorplan-panel`): lista de habitaciones, editor de tramos (hora, días, temperatura objetivo, condiciones, avisos), ajustes globales y canales.
- **Línea de tiempo** del día/semana con barras por habitación (el diagrama tipo Gantt que ya usamos en la vista actual).
- **Simulador** «¿qué haría ahora?»: evalúa los tramos con los valores actuales y muestra el resultado sin ejecutar nada.
- **Tarjeta Lovelace** (`calorplan-card`): resumen de una o varias habitaciones con próximo evento y atajos (ausencia, pausa, habilitar, ejecutar).
- Tecnología: componentes web y módulos JavaScript nativos, sin dependencias ni compilación. `tools/estampar_frontend.py` pone la versión en los imports para evitar la caché del navegador.

## 10. Estructura del repositorio

```
calorplan/
├─ custom_components/calorplan/
│  ├─ __init__.py · config_flow.py · panel.py · manifest.json
│  ├─ entity.py · switch.py · sensor.py · binary_sensor.py
│  ├─ services.py · services.yaml
│  ├─ websocket_api.py       # API del panel y de la tarjeta
│  ├─ core/                  # Python puro, sin Home Assistant
│  │  ├─ settings.py         # TODOS los valores por defecto y constantes
│  │  ├─ models/             # plan, habitación, tramo, actuador, avisos, pausas y validación
│  │  └─ engine/             # planner · evaluator · runner (con ordenes, apagados y gestion) · notifier · editor · history…
│  ├─ ha/                    # controller (con edicion y vigilancia) · store · adapters · autoimport
│  ├─ frontend/              # panel y tarjeta (módulos nativos, sin compilar)
│  └─ translations/          # es.json · en.json
├─ examples/                 # configuración de ejemplo
├─ tests/                    # pytest (núcleo y controlador) y node --test (frontend)
├─ tools/                    # estampar versión y publicar releases
├─ docs/                     # este diseño
├─ .github/workflows/        # hassfest · HACS validate · pruebas
├─ hacs.json · README.md · CHANGELOG.md · LICENSE (MIT)
```

## 11. Calidad y versionado

- Versión `AAAA.MM.V` en `manifest.json`, en cada fichero modificado y en `CHANGELOG.md`. Empieza en `AAAA.MM.1` cada mes.
- Tests unitarios del evaluador y el planificador con tiempo simulado; tests de integración con entidades falsas; validación `hassfest` y `HACS` en CI.
- Todas las cadenas visibles en `translations/` (español e inglés).

## 12. Fases y criterios de aceptación

| Fase | Contenido | Se da por terminada cuando |
|---|---|---|
| **1. Núcleo** | Modelos, almacén, motor, actuadores (`climate` y `switch`), avisos, entidades, servicios. Configuración inicial por JSON. | Los 5 climas y 2 toalleros pasan los tests con los horarios actuales. |
| **2. Modo sombra** | Corre en paralelo a la automatización actual **sin actuar**: solo registra lo que habría hecho. | Una semana sin diferencias frente a la automatización actual. |
| **3. Panel visual** | Editor de tramos, línea de tiempo, simulador, tarjeta. | Se puede crear, editar y borrar un tramo sin tocar ficheros. |
| **4. Corte** | Se desactiva la automatización antigua, se retiran las «Anular encendido…» y se activa el motor. | Una semana operando, con copias de seguridad de lo anterior. |
| **5. Publicación** | README, capturas, CI verde, versión inicial en HACS. | `hassfest` y `HACS validate` en verde. |

## 13. Riesgos y decisiones abiertas

- **Nombre**: `calorplan` es provisional. Hay que comprobar que no choca con otro proyecto antes de crear el repositorio.
- **Bloqueo infantil**: hoy se activa junto con el encendido. Se mantiene igual; falta confirmar si debe desbloquearse al apagar.
- **Marcas de dispositivo**: el motor solo asume `climate.set_hvac_mode`, `climate.set_temperature` y `switch.turn_on/off`. Si algún termostato necesita algo distinto, se resuelve con un tipo de actuador nuevo.
- **Mantenimiento a largo plazo**: al ser público, hay que asumir compatibilidad con versiones futuras de Home Assistant y soporte básico a otros usuarios.
