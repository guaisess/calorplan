# Registro de cambios

Formato de versión: `AAAA.MM.V` (la versión vuelve a `.1` al empezar cada mes).

## 2026.12.8

- Forzar un tramo mientras otro está en curso ya no hace olvidar el apagado del primero si Home Assistant se cae.
- Si la orden de encender llega tarde y lo apagas a mano, el repaso ya no lo vuelve a encender.

## 2026.12.7

- Tras un reinicio ya no se reintenta un encendido que falló otro día.
- Un encendido fallido se reintenta como mucho 3 veces por tramo, y nunca si lo apagas a mano.
- Un tramo forzado con `run_slot` en una habitación deshabilitada ya no se apaga a los 5 minutos: queda en control manual.
- El límite de lo encendido a mano cuenta el tiempo real también en las noches de cambio de hora.
- El repaso periódico ya no escribe en disco si nada ha cambiado.

## 2026.12.6

- **Cambio de hora:** la noche de marzo ya no se pierde ningún inicio ni fin entre las 02:00 y las 03:00.
- **Lo que falla se reintenta.** Cada 5 minutos se repasan los apagados sin confirmar y los encendidos fallidos de un
  tramo en curso, también tras un reinicio. Se avisa solo del primer fallo y de que por fin se consiguió.
- **Cambios simultáneos:** dos ediciones del plan a la vez (pausas, ausencia, habilitar…) ya no se pisan.
- Corregido el error `async_dispatcher_send` que aparecía en el registro a medianoche y al vigilar encendidos manuales.
- Lo que Calorplan debe apagar se guarda en disco en cada cambio, no solo al terminar cada evento.
- El fin de un tramo ya no espera a que acabe la secuencia de arranque.
- Una subida de 0,5 °C en la temperatura objetivo se envía al termostato (antes se daba por ya aplicada).
- Ejecutar un tramo fuera de su horario cuenta como encendido manual y respeta el límite de la habitación.
- La potencia mínima de un calefactor `fan` es del 1 %: con 0 % no llegaba a encender.
- Restaurar una versión con otros nombres o grupos actualiza las entidades.
- Traducción del servicio `set_group_enabled`, documentación al día y ejemplos sin datos reales.
- Pruebas, hassfest y HACS vuelven a ejecutarse en GitHub al subir a `master`, con permisos de solo lectura.
- Limpieza: motor, controlador y panel divididos en ficheros más pequeños.

## 2026.12.5

- Un tramo corto que empieza y termina mientras Calorplan espera tras un arranque ya no enciende después de su fin.
- El fin de un tramo deshabilitado ya no apaga lo que encendiste a mano. Sí apaga lo que ese tramo encendió
  antes de deshabilitarlo.
- El panel sale de la pantalla de error en todas las vistas cuando la carga vuelve a funcionar.
- Limpieza: una sola función de escapado HTML y primeras pruebas del controlador.

## 2026.12.4

- Las plantillas de aviso que fallarían al enviarse (`{indoor:.1f}`, `{room.x}`…) se rechazan al guardar. Si ya
  había una guardada, se descarta con una advertencia en el registro y se usa la de por defecto.
- Si falla el apagado por límite manual, se avisa una sola vez y se reintenta cada 15 min (antes, un aviso
  cada minuto y medio sin fin).

## 2026.12.3

- **El plan no se pierde en silencio.** Si el plan guardado no se puede leer, la integración no arranca (el error
  queda en el registro y el fichero intacto) en vez de empezar vacía.
- Una configuración sin la lista `rooms` (`{}`, `room` mal escrito…) se rechaza. Para vaciar el plan: `"rooms": []`.
- Los servicios `import_config` y `reload` requieren un usuario administrador; las automatizaciones siguen igual.

## 2026.12.2

- **Los apagados perdidos se recuperan.** Calorplan recuerda lo que encendió hasta que consta apagado. Si el fin
  de un tramo se pierde (Home Assistant caído, recarga de la integración) o el tramo en curso se borra, se acorta,
  o su habitación se borra o deshabilita al editarla, apaga el dispositivo con verificación y aviso. Un apagado
  no confirmado se reintenta en el siguiente arranque o cambio del plan.

## 2026.12.1

- **Más margen para confirmar las órdenes:** la espera antes de comprobar y reintentar pasa de 5 a 15 s
  (`ORDEN_ESPERA_SEGUNDOS`). La nube de Tuya puede confirmar el estado más tarde y provocaba avisos falsos.

## 2026.11.27

- El límite de encendido manual no se aplica dentro de un tramo activo.

## 2026.11.26

- **Precisión decimal unificada.** Nuevo ajuste global `decimals` (0-3, por defecto **1**; campo «Decimales de
  las medidas» en Casa). Se aplica en todo: las temperaturas de los sensores se redondean a esa precisión antes
  de compararlas con los umbrales, y se muestran con ella en el panel, la tarjeta, el simulador «¿qué haría
  ahora?», los motivos y los avisos (p. ej. `18.0` en lugar de `18`). La potencia sigue siendo un entero.

## 2026.11.25

- **Regla del grupo corregida:** el interruptor de grupo (y el botón del panel) está activo si **al menos
  un** dispositivo del grupo está habilitado, y apagado solo si todos están deshabilitados (antes exigía que
  todos lo estuvieran). Encender o apagar el grupo sigue actuando sobre todos sus dispositivos.

## 2026.11.24

- **Habilitar o deshabilitar un grupo entero.** Nuevo servicio `calorplan.set_group_enabled`
  (`group`, `enabled`): aplica a todos los dispositivos del grupo lo mismo que `set_room_enabled` a una
  habitación (al deshabilitar se apaga lo encendido y pasa a control manual; al habilitar se procesa
  el tramo en curso).
- **Interruptor por grupo** (`switch.calorplan_grupo_<grupo>`): encendido solo si todos sus dispositivos
  están habilitados; encenderlo o apagarlo actúa sobre todos. Si cambia el grupo de una habitación se
  recrean las entidades.
- Panel: en la lista de habitaciones, una barra con un botón «Habilitar / Deshabilitar» por grupo.

## 2026.11.23

- **Calefactores con potencia (`fan`).** Nuevo tipo de actuador `fan` (solo calor): el tramo indica
  `power` (0-100 %, por defecto 100) y Calorplan enciende con `fan.turn_on` y ese porcentaje, y apaga con
  `fan.turn_off`. Antes de cada orden comprueba el estado: si ya está encendido a esa potencia no envía
  nada (tolerancia de ±17 % porque los fans con 3 niveles redondean a 33/66/100) y, si el dispositivo no
  informa del porcentaje, basta con que esté encendido.
- **Grupos de dispositivos.** Nuevo campo opcional `group` por habitación: varios dispositivos de la
  misma estancia (p. ej. toallero y calefactor del baño) siguen siendo habitaciones independientes, con
  programación, solapes, condiciones y límite manual propios, pero se muestran juntos. No hay cambios
  de comportamiento para quien no use `group`.
- Panel: tipo «Calefactor con potencia (fan)», campo de grupo, potencia en el formulario y en la tabla
  de tramos, y habitaciones ordenadas por grupo.
- Avisos: nueva variable `{power}` y plantilla de encendido propia (con potencia) para los fans que no
  tengan plantilla personalizada. El evento `calorplan_action` incluye `power`.

## 2026.11.22

- **Límite para lo encendido a mano.** Nuevo ajuste por habitación `manual_max_minutes` (campo «Apagar lo
  encendido a mano tras…» en el panel; vacío = sin límite). Si el dispositivo se enciende y no ha sido
  Calorplan, a los N minutos se apaga (con comprobación) y se avisa como un apagado; si no se logra
  apagar, se avisa siempre. Es independiente del movimiento en la habitación.
  - Un encendido de Calorplan nunca cuenta como manual (lo cierra el fin de su tramo).
  - El contador no se renueva si se vuelve a encender durante el tiempo, y sobrevive a reinicios; tras
    un reinicio, lo que esté encendido sin origen conocido cuenta desde ese momento.
  - Las habitaciones deshabilitadas están en control manual y no tienen límite.
  - En modo sombra no se actúa.

## 2026.11.21

- **Habilitar una habitación procesa el tramo en curso**: si en ese momento hay un tramo activo, se evalúa
  su inicio con las condiciones normales (sin forzar). Si el dispositivo ya está encendido no se toca, y si
  las condiciones no se cumplen queda pendiente de reevaluación como cualquier inicio omitido.

## 2026.11.20

- **Deshabilitar una habitación = control manual.** Al deshabilitarla, si su dispositivo está encendido
  se apaga (con comprobación, sin aviso ni registro) y desde ese momento Calorplan no enciende ni apaga
  nada en ella: tampoco ejecuta el fin ni el reintento del tramo que estuviera activo. Para volver a la
  programación basta con habilitarla. En modo sombra no se envía ninguna orden.

## 2026.11.19

- Tarjeta Lovelace: corregido el botón de habilitar/deshabilitar, que mostraba el texto contrario
  al estado de la habitación (una habitación habilitada ofrecía «Habilitar»).

## 2026.11.18

- Nueva herramienta `tools/publicar_release.py`: comprueba versión, CHANGELOG, árbol limpio y commit
  subido, y publica la release de GitHub con las notas de su sección (`--dry-run` para solo comprobar).

## 2026.11.17

- **Importación automática**: en el primer arranque, si existe `calorplan.json` en la carpeta de
  configuración y no hay plan guardado, se importa solo (una vez, sin sobrescribir nada) y se avisa
  con una notificación persistente del resultado o del error.

## 2026.11.16

- Nueva **tarjeta Lovelace** `calorplan-card`: resumen por habitación, línea de tiempo de hoy, insignias
  (sombra, ausencia, pausa global, exterior) y atajos opcionales (ausencia, pausa hasta mañana,
  habilitar/deshabilitar habitación y ejecutar tramo con confirmación). Editor visual incluido.
- Comando WebSocket `calorplan/card_summary` de solo lectura para cualquier usuario (sin entidades ni canales).
- Nuevo servicio `calorplan.set_room_enabled`.
- El JS de la tarjeta se carga automáticamente (`add_extra_js_url`).

## 2026.11.15

- `manifest.json`: añadida la categoría de integración `climate.thermostats_heating` («Termostatos y
  calefacción»), que HACS y Home Assistant piden y elimina el último aviso de la validación.

## 2026.11.14

- CI: los flujos (tests, `hassfest` y validación de HACS) se ejecutan solo al subir a `main` y en
  *pull requests*, no con cada etiqueta de *release* (eran duplicados del mismo commit y generaban
  avisos de fallo por las versiones antiguas, que no tienen el icono).

## 2026.11.13

- **Icono de la integración** (`custom_components/calorplan/brand/icon.png` y `icon@2x.png`): sustituye
  al «icon not available» de Home Assistant y cumple el requisito de la validación de HACS.
- Releases de GitHub publicadas para cada versión (HACS muestra ahora la versión y no un hash).

## 2026.11.12

**Órdenes a los dispositivos más robustas y silenciosas** (cada orden hace pitar al termostato).

- **No se envía nada que ya esté aplicado:** antes de cada orden se comprueba el estado. Si el
  climate ya está en modo calor, si la temperatura objetivo ya es la deseada (con una tolerancia de
  0,5 °C por si el termostato redondea), si el bloqueo infantil ya está en su sitio o si el switch
  ya está encendido, no se manda ninguna orden. Relanzar un tramo ya encendido no hace pitar.
- **Modo y temperatura por separado:** un fallo al fijar la temperatura ya no repite el modo.
- **Reintentos con comprobación:** hasta 3 intentos por orden, con 5 s de espera, y **antes de
  cada reintento se vuelve a comprobar el estado** (a veces la nube de Tuya da un error pero la orden
  sí se aplicó). Si la temperatura no se puede leer, se envía una sola vez.
- **El apagado también comprueba antes de reintentar.** «Apagar igualmente» sigue enviando la
  primera orden.
- **Si aun así falla:** el tramo queda pendiente y la reevaluación (si está activa) completa solo lo
  que falte, sin repetir lo ya aplicado. El error se avisa **solo la primera vez**.
- Contexto: el 3/11 a las 20:00 la nube de Tuya rechazó la temperatura de Principal, que quedó
  en modo calor con el objetivo anterior hasta que se corrigió a mano.

## 2026.11.11

- **Servicios `calorplan.set_pause` y `calorplan.clear_pause`** para crear y quitar pausas desde tus
  propias automatizaciones.
  - `set_pause`: `room_id` (opcional; sin él, toda la casa), `from` (por defecto hoy), `until`
    (opcional; omitido o `null` = sin fecha de fin; una fecha vacía se rechaza), `reason`, `enabled`.
  - **Idempotente:** crea o actualiza *la* pausa con ese motivo en ese ámbito (sin distinguir
    mayúsculas ni espacios), así que repetir la llamada no duplica pausas ni llena el historial.
  - `clear_pause`: quita por `reason` o `pause_id`; no falla si no existe ninguna.
  - Devuelven una respuesta (`pause_id` y `result`: `created`/`updated`/`unchanged`; `removed`),
    útil con `response_variable`.

## 2026.11.10

**Reinicio seguro**: tras reiniciar Home Assistant, Calorplan ya no toca lo que estaba como estaba.

- **Espera tras arrancar** (ajuste global `startup_delay_seconds`, por defecto 120 s; editable en
  Casa → Comportamiento): ni la puesta al día ni los inicios de tramo que caigan en esa ventana
  actúan hasta que pase, para que las entidades se estabilicen. Los apagados no esperan.
- **Se recuerda lo ya gestionado:** se guarda qué inicio de cada tramo se encendió u omitió, y
  sobrevive al reinicio. Lo ya gestionado **no se vuelve a evaluar**: lo que estaba encendido sigue
  encendido y lo apagado sigue apagado (incluso si lo apagaste tú). Solo se aplica un inicio perdido
  mientras Home Assistant estaba apagado.
- **Nunca se enciende con datos ausentes al arrancar**, aunque la política sea «Encender
  igualmente». Se omite sin dar error ni aviso y se reintenta cada minuto durante 10 minutos hasta
  que los sensores informan. Los inicios programados normales siguen respetando tu política.
- Primer arranque con esta versión: lo que esté activo se considera gestionado (no toca nada).
- **Caché del navegador:** los imports del panel llevan `?v=<versión>` (antes se veían módulos
  antiguos tras actualizar y había que forzar la recarga). Test que impide olvidarlo y
  `tools/estampar_frontend.py` para estamparlo.

## 2026.11.9

- **Reevaluación durante el tramo** (nuevo ajuste global, `reevaluate_minutes`; 0 = desactivado,
  como hasta ahora). Si al inicio de un tramo no se cumplían las condiciones de temperatura (o
  faltaban datos de un sensor), se vuelve a comprobar cada N minutos mientras el tramo siga activo y
  se enciende si pasan a cumplirse. No actúa si el dispositivo ya está encendido (p. ej. a mano), no
  vuelve a encender después de que lo apagues, se detiene al terminar el tramo y respeta ausencia,
  pausas y deshabilitados. Las omisiones repetidas no se registran ni avisan: solo el encendido.
  Editable en Casa → Comportamiento.
- **Motivos más claros:** «Interior 17 °C no es menor que 17 °C» (antes «Interior 17 ≥ 17»).
- El simulador del panel dice «Si empezara ahora, encendería» (antes «Encendería»), porque describe
  qué pasaría si el tramo empezara en este momento, no que vaya a encender.

## 2026.11.8

**Pausas**: periodos en los que no se programan encendidos (vacaciones, visitas, obras...).

- Pausas por **habitación** y de **toda la casa**, con fecha de inicio y de fin (ambos días incluidos)
  o **sin fecha de fin** hasta que se quiten. Se pueden habilitar, deshabilitar y borrar.
- Mientras una pausa está activa se omiten los encendidos; los **apagados y reintentos siguen
  funcionando**, como en el modo ausencia. «Ejecutar tramo» con `force` la ignora.
- Un fin de pausa vacío se rechaza: «sin fecha de fin» debe ser una decisión explícita.
- Nueva vista **Pausas** en el panel, insignias «En pausa» y «Pausa global», y el simulador
  indica «No: en pausa». Nuevo sensor binario `binary_sensor.calorplan_<hab>_en_pausa`.
- Las omisiones por ausencia, pausa o tramo/habitación deshabilitados **nunca avisan**, ni siquiera
  con «avisar también si se omite» (evita avisos diarios sin interés).
- Orden de las pestañas del panel: Resumen, Casa, Tramos y Pausas.
- Comandos WebSocket `validate_pause`, `save_pause` y `delete_pause`. Guardar los ajustes globales
  o editar una habitación conserva sus pausas.

## 2026.11.7

- «Consigna» pasa a llamarse **«Temperatura objetivo»** en todo el panel (tabla de tramos,
  editor, descripciones) y en la documentación. Los nombres técnicos (`setpoint`) no cambian.

## 2026.11.6

Edición desde el panel: vistas **Tramos** y **Casa** sobre el backend de edición.

- Vista **Tramos**: tabla por habitación y editor (nombre, días, inicio, hora de fin o duración,
  consigna, condiciones de temperatura exterior e interior, reintento de apagado, avisos propios,
  habilitado). Duplicar, habilitar/deshabilitar y borrar. La validación en vivo indica con qué
  tramos se solapa y no deja guardar hasta resolverlo; cada cambio guarda una copia en el historial.
- Panel con tres vistas: **Resumen**, **Tramos** y **Casa**. En Casa se editan los sensores exteriores y su
  agregación, los canales de aviso (con botón de prueba), el aviso por defecto, los mensajes,
  la política de sensores sin datos, `catch_up` y el modo sombra (pide confirmación al desactivarlo);
  y se crean, editan y borran habitaciones (actuador `climate`/`switch`, bloqueo infantil,
  sensores y agregación). Validación en vivo contra el servidor, con avisos si algo no existe
  en Home Assistant, y diálogo de historial para restaurar versiones anteriores.
- Tests de Node de las vistas Casa y Tramos (49 en total) y prueba de integración manual del panel contra
  el backend real.
- **Agregación de sensores configurable:** `outdoor_aggregation` (global) e `indoor_aggregation`
  (por habitación) aceptan `min` (por defecto, como hasta ahora), `max` o `mean`.
- Validación de plantillas de aviso al guardar: variables desconocidas o formato roto.
- Editor de plan en el núcleo: tramos, habitaciones (actuador, sensores, agregación) y ajustes
  globales, siempre validando el plan completo y sin modificar el original.
- Historial de las últimas 10 versiones del plan (copia automática antes de cada cambio e
  importación) con restauración.
- Comandos WebSocket de escritura solo para administradores: `validate_slot`, `save_slot`,
  `delete_slot`, `validate_room`, `save_room`, `delete_room`, `get_global`, `validate_global`,
  `save_global`, `history`, `restore`. Las validaciones avisan (sin bloquear) si un sensor,
  actuador o canal no existe en Home Assistant.

## 2026.11.5

- Panel lateral **Calorplan** (solo administradores, solo lectura): línea de tiempo por día con
  barras por habitación y línea de «ahora», estado actual, próximo evento, última acción y
  simulador «¿qué haría ahora?» (evalúa las condiciones con los valores actuales sin ejecutar nada).
- API WebSocket `calorplan/overview` y cálculo de línea de tiempo y simulador en el núcleo (probado).
- Frontend sin dependencias ni compilación (módulos ES), con 14 tests de Node y test de contrato
  contra el formato real de la API.

## 2026.11.4

- Corrección: los avisos funcionan también con entidades `notify.*` (Telegram moderno), enviadas con `notify.send_message`. Antes solo se admitían servicios `notify.<nombre>`.

## 2026.11.3

- Corrección: `import_config` rechazaba rutas dentro de `/config` («Ruta no permitida»). Ahora se admite cualquier ruta dentro de la carpeta de configuración (además de las permitidas por Home Assistant).

## 2026.11.2

Primera versión con código (Fase 1: núcleo).

- Núcleo puro Python (`core/`): modelos con validación, evaluador de condiciones,
  planificador, notificador y ejecutor con verificación de apagado.
- Bloqueo infantil configurable al encender y al apagar (bloquear, desbloquear o nada).
- Modo ausencia, modo sombra (no actúa; solo registra), política de sensores sin datos
  y `catch_up` al arrancar.
- Capa de Home Assistant: almacén, adaptadores, controlador con un único temporizador,
  entidades `switch`, `sensor` y `binary_sensor`, servicios `import_config`, `run_slot`,
  `set_away`, `test_notification` y `reload`, traducciones es/en.
- Tests del núcleo (81) y CI (hassfest, validación HACS, pytest).

## 2026.11.1

- Diseño técnico y traspaso (`docs/`).
