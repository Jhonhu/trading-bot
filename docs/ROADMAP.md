# Roadmap y registro narrativo

Qué está implementado hoy y qué se evaluará después. Las fases 2 a 5 son
**documentación de intención**, no compromisos: cada una depende de que la
anterior haya funcionado con datos reales.

---

> ## Qué es este archivo y qué NO es (decidido el 14/10/2026)
>
> **Este archivo es el registro NARRATIVO: cómo se encontró cada cosa, qué se
> creía antes, y qué errores se cometieron en el camino.** No es el registro de
> lo que gobierna.
>
> **Lo vigente vive en `CLAUDE.md`, secciones 5 y 6.** Ese archivo se carga solo
> en cada sesión; este no. Por eso lo que gobierna se escribe allí y la historia
> aquí.
>
> **Why se decidió así.** Hasta el 14/10/2026 este archivo se anunciaba como "el
> más importante" y llevaba **nueve días sin actualizarse** —nada posterior al
> 05/10— mientras todo lo medido se escribía en `CLAUDE.md`. No fue descuido:
> fue que un registro que nadie carga automáticamente no se lee, así que lo
> medido se escribe donde se va a leer.
>
> Mantener dos registros *vivos* garantiza que el no-cargado derive. Como
> registro narrativo, en cambio, **estar atrasado deja de ser un defecto**: es lo
> que es. El fallo se elimina en vez de trasladarse.
>
> **Hueco conocido y aceptado:** del 06 al 11/10/2026 no hay narrativa aquí. Lo
> medido en esos días (filtro de régimen, enfriamiento, barra de aceptación
> reconstruida, bandas de tolerancia, variante congelada) está completo en
> `CLAUDE.md` §6. No se rellenó a propósito: recuperar la narrativa de días
> cuyas conclusiones ya están escritas cuesta trabajo y no cambia ninguna
> decisión.
>
> **Cómo se cita desde `CLAUDE.md`:** con el título y la fecha de la entrada, no
> con "ver ROADMAP.md". Un puntero impreciso a un archivo de 2.500 líneas no es
> un puntero.

---

## Fase 1 — Estado actual (implementada)

### Núcleo

- [x] Conexión con IBGateway (Docker, puerto 4001) vía ib-insync
- [x] **Validación cruzada de cuenta** al arrancar Y en cada reconexión
- [x] Dos tipos de pausa diferenciados: `pausado_manual` y
      `pausado_por_discrepancia_cuenta`
- [x] Órdenes bracket con **vínculo OCA obligatorio**
- [x] **TIF diferenciado**: `DAY` para la entrada, `GTC` para las protecciones
- [x] Manejo de fills parciales con reprotección inmediata
- [x] Circuit breaker de entrada (3 fallos)
- [x] Manejo prioritario del fallo de protección: 5 reintentos agresivos,
      alertas críticas repetidas y **cierre automático** de la posición

### Riesgo

- [x] 2% de riesgo por operación, dimensionado sobre la distancia al stop
- [x] Límites de −5% diario, −15% mensual, −20% de drawdown
- [x] **Unificación de la pausa**: tocar un límite activa el mismo mecanismo
      que `/pausar`
- [x] **Prevención de apilamiento** de posiciones
- [x] PDT checker de doble capa (contador interno + valor reportado por IB)
- [x] Psychology checker: FOMO, límites de frecuencia, bloqueos post-ganancia y
      post-pérdida
- [x] Validación de los niveles propuestos por Claude contra límites duros

### Análisis

- [x] Cinco indicadores técnicos con confluencia mínima de 3
- [x] Noticias de Finnhub con clasificación local de severidad
- [x] Filtro local previo a cualquier llamada a Claude
- [x] Correlación entre símbolos con reducción de tamaño
- [x] Lógica híbrida Opus / Haiku con escalamiento
- [x] Freno de gasto con degradación progresiva (95% → solo Haiku, 100% → corte)
- [x] Prompt caching de la parte fija del system prompt

### Operación

- [x] Flujo de aprobación por Telegram con expiración de 2 horas
- [x] 15 comandos interactivos con validación de `chat_id`
- [x] Registro de intentos no autorizados
- [x] Servicio de health check independiente
- [x] Reporte semanal de desempeño con alerta de win rate
- [x] Reporte de cumplimiento con detección de posiciones desprotegidas
- [x] Bitácora append-only auditable
- [x] Dos servicios systemd con archivos de estado separados

### Símbolos

- NVDA — aprobación manual, luego ejecución automática vía IB
- TTWO — solo sugerencia; se opera a mano en el broker secundario

---

## Fase 2 — Mes 2-3

**Precondición**: varias semanas de paper trading con win rate cerca del
baseline y sin hallazgos críticos en `/reporte cumplimiento`.

- [ ] **Multi-símbolo**: añadir AAPL, MSFT, GOOGL
- [ ] **Correlation balancing activo**: hoy la correlación solo reduce el
      tamaño; con 5 símbolos hará falta un límite de exposición por sector
- [ ] **Dashboard web simple** — lectura, sin controles de ejecución
- [ ] **Backtesting walk-forward** con datos históricos reales, comisiones y
      deslizamiento. Lo que hoy hay en `tests/test_backtest.py` valida la
      aritmética del modelo, no el rendimiento histórico
- [ ] **Evaluar pasar TTWO de manual a automático** — requiere abrir posición en
      IB en vez del broker secundario, o integrar la API del broker secundario si existe
- [ ] **Evaluar pasar NVDA a 100% automático** — solo con los datos del
      criterio objetivo de
      [APPROVAL_FLOW_GUIDE.md](APPROVAL_FLOW_GUIDE.md), sección 10

---

## Fase 3 — Mes 4-6

- [ ] **Múltiples estrategias intercambiables**: `TrendFollowing`,
      `MeanReversion`, seleccionables por símbolo y régimen de mercado
- [ ] **Kelly Criterion sizing** — dimensionamiento óptimo según el win rate y
      el R:B **reales** medidos, no los asumidos. Necesita el historial de la
      Fase 2 para tener sentido
- [ ] **Sector rotation**
- [ ] **Segundo container Docker** para correr paper y live en paralelo y
      comparar
- [ ] **Evaluar lógica de "scaling in"**

### Sobre "scaling in"

Agregar deliberadamente a una posición ganadora es una estrategia legítima y
distinta de lo que hoy hace el bot. Hoy el apilamiento está **deliberadamente
prevenido**: `risk_per_trade` está calculado para una entrada aislada.

Implementarlo bien exige:

- un modelo de riesgo propio para la exposición acumulada,
- reglas explícitas de cuándo agregar (por ejemplo, solo si el stop ya se movió
  a break-even),
- recalcular el stop de la posición combinada,
- un límite duro de exposición total por símbolo.

**No se implementará de forma implícita ni como efecto secundario de otra
funcionalidad.** Requiere una decisión explícita en una versión posterior.

---

## Fase 4 — Mes 6-12

- [ ] **Modelo de ML propio** entrenado con el historial del bot

  Esta sería la primera forma de **aprendizaje real** del sistema. Hoy no
  existe: cada llamada a la API de Claude es independiente y sin memoria por
  diseño. El modelo no recuerda el análisis del viernes cuando se le pregunta
  el lunes. Todo el contexto se le construye y envía en cada llamada.

  Un modelo propio entrenado sobre `trade_journal.jsonl` sí acumularía
  aprendizaje entre operaciones.

- [ ] **Sentiment analysis** de redes sociales
- [ ] **Economic calendar integration** — evitar entradas justo antes de datos
      macro relevantes
- [ ] **Multi-broker de respaldo** — hoy una caída prolongada de IB deja al bot
      sin poder operar

---

## Fase 5 — Futuro

- [ ] Estrategia de índices (SPY, QQQ)
- [ ] Hedge automático con puts en caídas fuertes
- [ ] Portfolio de criptomonedas separado (solo hold, sin trading)
- [ ] App móvil propia — **evaluar solo si Telegram deja de ser suficiente**

Sobre lo último: Telegram funciona, es fiable, tiene notificaciones push, y no
hay que mantenerlo. Una app propia añadiría trabajo de mantenimiento y una
superficie de seguridad nueva. No se hará por gusto.

---

## ✅ CORREGIDO — orden de colocación del bracket

**Detectado el 2026-08-14 al ejecutar la verificación de campo. Corregido el
mismo día. Causa confirmada de 4 entradas fallidas en producción.**

### Confirmación con datos de producción

El bug explica **por completo** el síntoma observado, y hubo **4 intentos
fallidos, no 2**:

| Fecha (NY) | reqId rechazado | Cantidad | Resultado |
|---|---|---|---|
| 2026-08-08 03:15 | 13 | 1 609 | `PendingSubmit`, sin llenar |
| 2026-08-12 15:28 | 28 | 2 242 | `PendingSubmit`, sin llenar |
| 2026-08-13 10:18 | 43 | 1 850 | `PendingSubmit`, sin llenar |
| 2026-08-13 10:21 | 51 | 2 218 | `PendingSubmit`, sin llenar |

Correspondencia exacta en los tres registros independientes:

* **Bitácora**: 4 `recomendacion_aprobada`, **0** `entrada_ejecutada`,
  **0** `entrada_parcial`, **0** `entrada_fallida`, **0** `proteccion_colocada`.
* **Logs**: 4 `IB error 103: Duplicate order id` (reqId 13, 28, 43, 51).
* **Logs**: 4 `no se llenó dentro del tiempo de espera (estado en IB:
  PendingSubmit)`.

Secuencia real del último intento:

```
10:21:44  Ejecutando entrada de NVDA: 2218 acciones (intento 1/3)
10:21:44  Bracket enviado ... ocaGroup=OCA-NVDA-20260813142144787756
10:21:45  IB error 103 (reqId=51): Duplicate order id
10:22:46  La orden de entrada no se llenó (estado en IB: PendingSubmit)
```

**No hay ninguna otra causa.** El bot nunca llegó a comprar nada: cero
posiciones, cero capital expuesto. Fue una parálisis silenciosa, no una pérdida.

Por qué fue silenciosa: la rama `NO_LLENADA` no escribía nada en la bitácora
—solo un `WARNING` en el log— así que desde la bitácora el rastro era
"aprobada … y nada más".

`src/trading/order_executor.py::_intentar_entrada` coloca las tres órdenes del
bracket en este orden:

```python
placeOrder(parent)      # orderId = N
placeOrder(stopLoss)    # orderId = N+2
placeOrder(takeProfit)  # orderId = N+1   ← llega FUERA DE ORDEN
```

`ib_insync.bracketOrder` asigna los identificadores en el orden
`parent = N`, `takeProfit = N+1`, `stopLoss = N+2` (ver `ib.py:598-611`). IB
exige que los `orderId` lleguen de forma creciente, así que la tercera llamada
se rechaza:

```
Error 103, reqId 6: Duplicate order id
```

Y como `_aplicar_oca` pone `transmit=True` precisamente en el profit target —la
orden rechazada— **el grupo nunca se transmite**. La orden padre se queda en
`PendingSubmit` indefinidamente. Reproducido en paper:

```
[bracket_enviado] entrada=14.54 stop=12.0 target=16.24
[entrada] estado=PendingSubmit  ejecutado=0.0
```

Con el orden corregido (`parent`, `takeProfit`, `stopLoss`), el mismo bracket
se ejecutó sin incidencias: `[entrada] estado=Filled ejecutado=10.0`, ambas
hijas activas con el `ocaGroup` correcto.

**Impacto:** tal como está, el bot **no puede ejecutar ninguna entrada**.

**Atenuante:** falla de forma segura — no hay fill, no hay capital expuesto. Es
una parálisis, no una pérdida.

**Por qué no lo detectaron los 386 tests:** el doble `IBFalso` no modela el
requisito de `orderId` creciente de IB. Ninguna prueba simulada podía
encontrarlo; hizo falta un IBGateway real.

### Corrección aplicada

`_hijas_en_orden_de_envio()` ordena las hijas por `orderId` y se usa en dos
sitios: para elegir el orden de envío y para poner `transmit=True` en la última.
Se **deriva** del identificador en vez de fijarse a mano, así que sigue siendo
correcto aunque una versión futura de ib_insync cambie el orden en que los
asigna.

Auditoría de los otros sitios que colocan órdenes: **ninguno más afectado.**
`StopOrder` y `LimitOrder` tienen `orderId = 0` por defecto (`order.py:21,219`)
y `placeOrder` les asigna el suyo en el momento del envío, así que
`asegurar_proteccion` y `cerrar_posicion_a_mercado` producen identificadores
crecientes por construcción. Solo `bracketOrder` los preasigna, y por eso era el
único sitio donde el orden de envío podía romperse.

### Por qué 386 tests no lo detectaron, y qué se hizo al respecto

El doble `IBFalso` no modelaba dos cosas que IB sí impone:

1. **`orderId` estrictamente creciente.** Ahora una orden nueva con un
   identificador menor o igual al último enviado se rechaza con `Error 103`,
   igual que IB. Las modificaciones (mismo `orderId` ya conocido) se distinguen
   y siguen permitidas.
2. **Retención por `transmit`.** Una orden con `transmit=False` se queda en
   `PendingSubmit` hasta que llega la que transmite y libera el grupo. Es lo que
   convertía el rechazo en el síntoma real: la orden que debía transmitir era
   justo la rechazada, así que nadie liberaba nada.

Con el doble corregido, reintroducir el bug completo reproduce el síntoma exacto
de producción:

```
estado             = no_llenada
cantidad_ejecutada = 0
estado orden padre = PendingSubmit
```

Y 6 tests se ponen en rojo, entre ellos los tres dedicados de
`TestOrdenDeEnvioDelBracket`. Comprobado reintroduciendo el fallo a propósito y
revirtiéndolo.

---

## ✅ VERIFICADO EN CAMPO — la secuencia de cierre manual (`/cerrar`)

Los tests simulan; **la cancelación la hace el servidor de IB**. Es la misma
situación del vínculo OCA, que ninguna prueba simulada pudo cerrar y que solo
quedó verificada con una operación real.

| Prueba | 2026-09-11 15:57 UTC · cuenta paper `DU*******` · símbolo `F` · 10 acciones |
|---|---|
| Script | `scripts/verificar_cierre_manual.py` (clientId 78, distinto del bot) |
| (a) ¿Desaparecieron las dos patas de `openTrades()`? | ✅ **SÍ** — `supervivientes=ninguna` |
| (b) ¿Se llenó la venta a mercado? | ✅ **SÍ** — `Filled`, 10.0 |
| (c) ¿Queda la cuenta plana y sin órdenes? | ✅ **SÍ** — `posicion=0.0`, `ordenes_abiertas=[]` |

Bracket real colocado con dato **diferido** (`tipo=retrasados precio=13.99`),
entrada límite en 14.41 con el margen ampliado, stop 11.89 / target 16.09,
ambos en `ocaGroup VERIF-CIERRE-155703490641` con `ocaType=1`.

### El hallazgo que no estaba previsto

La cancelación **devolvió un error** y aun así el resultado fue correcto:

```
Error 10148, reqId 6: OrderId 6 that needs to be cancelled cannot be cancelled,
                      state: PendingCancel.
...
[relectura_post_cancelacion] vivas=[]
```

Al cancelar la primera pata, el vínculo OCA ya había puesto la segunda en
`PendingCancel`, así que el segundo `cancelOrder` llegó tarde y IB lo rechazó.
Un diseño que se creyera el retorno de sus propias llamadas habría leído ese
error como "la cancelación falló" y abortado la venta sin motivo.

La relectura de `openTrades()` vio la verdad: **no quedaba ninguna**. Es
exactamente la disciplina que `cancelar_ventas_vivas_de()` implementa —
comprobar en vez de suponer— ejercitada contra un caso real que nadie había
imaginado al diseñarla.

### Lo que esto NO verifica

- Un **fill parcial** de la venta de cierre.
- La ventana desprotegida bajo estrés real (aquí duró menos de un segundo).
- El comportamiento con **precio en vivo**: esta prueba corrió con dato
  diferido, igual que la operativa actual.

---

## ✅ CORREGIDO — el reinicio diario de IBGateway se reportaba como error crítico

### Síntoma

Una alerta CRÍTICA de Telegram al día, siempre a la misma hora:

```
19:45:00 NY | ERROR    | __main__  | Error no controlado en el bucle principal: Socket disconnect
19:45:00 NY | CRITICAL | telegram  | ALERTA TELEGRAM: ⚠️ Error no controlado en el bucle principal: Socket disconnect
```

Medido sobre el log de producción: **7 días seguidos, 1 evento por día, siempre
a las 19:45:00 hora de mercado**. Esa es la hora del reinicio programado de
IBGateway. Nunca requirió ninguna acción.

En el mismo canal había entre 4 y 8 líneas de ERROR diarias más por los avisos
de conectividad de IB (códigos 1100/1101/1102 y granjas de datos), del reinicio
nocturno de los servidores de Interactive Brokers. Incluido el **1102, que
significa literalmente "conectividad restaurada"** y se registraba como error.

### Causa

`ib_insync` lanza `ConnectionError('Socket disconnect')`
(`ib_insync/wrapper.py:127`) cuando el socket muere. El bucle principal no lo
distinguía de una excepción imprevista: caía en el `except Exception` genérico,
que registra `logger.exception` y manda Telegram con `critica=True`.

### Corrección aplicada

1. **`src/broker/session_monitor.py` (nuevo)**: `MonitorDeSesion` separa *caída*
   de *caída que no se resuelve*. La caída se anota como WARNING y no notifica;
   solo se escala a alerta crítica si la sesión no vuelve en
   `interactive_brokers.disconnect_alert_minutes` (10 por defecto), **una sola
   vez** por episodio. La recuperación se avisa solo si se avisó de la caída.

2. **`src/main.py`**: `except ConnectionError` propio antes del genérico, y
   `_revisar_sesion()` en cada iteración. La escalada se evalúa en el bucle y no
   en el `except` porque **`ib_insync` lanza la excepción una sola vez por
   caída**: una sesión muerta y silenciosa nunca habría escalado de otro modo.

3. **`src/broker/ib_integration.py`**: `NIVEL_POR_CODIGO_DE_CONECTIVIDAD` asigna
   el nivel que corresponde a cada código de conectividad. Solo cambia el nivel:
   todos se siguen guardando en `ultimos_errores`, así que la trazabilidad para
   reconstruir un incidente no se pierde.

### Por qué es seguro esperar 10 minutos

- Las protecciones (stop-loss y profit target, TIF=GTC con vínculo OCA) viven en
  los **servidores de IB**, no en el bot. Una posición abierta sigue protegida
  con el bot desconectado.
- El servicio `health-check` vigila la conectividad en paralelo, con su propio
  estado y su propia escalada (ver [HEALTH_CHECK_GUIDE.md](HEALTH_CHECK_GUIDE.md)).
- Lo que se pierde mientras tanto es la capacidad de **abrir** posiciones. Eso es
  una oportunidad no tomada, no una emergencia.

La cobertura, de hecho, mejora: antes una sesión que se caía sin lanzar
excepción (socket muerto en silencio) no avisaba **nunca**. Ahora escala a los
10 minutos.

### Pruebas

`tests/test_session_monitor.py`, 21 casos. Incluye
`test_la_caida_no_produce_alerta_de_error_no_controlado`, que ejercita el bucle
principal real: **verificado que falla** al quitar el `except ConnectionError`,
reproduciendo el mensaje exacto de producción.

---

## ✅ CORREGIDO — health-check alertaba del mismo reinicio nocturno

La otra mitad del defecto anterior. Aquella corrección arregló el lado del bot y
dio por bueno el otro lado — hasta con una frase escrita en esta misma página:

> El servicio `health-check` vigila la conectividad en paralelo, con su propio
> estado y **su propia escalada**.

Tenía su propio estado. No tenía su propia escalada.

### Síntoma

```
2026-09-07 19:45:08 NY | WARNING  | connection_state | Desconexión detectada (docker+socket:
    El container existe pero su estado es 'Restarting (0) 1 second ago', no 'Up'.
    | El puerto 4001 rechazó la conexión.). Esperada: NO
2026-09-07 19:45:08 NY | CRITICAL | telegram         | ALERTA TELEGRAM: 🔴 *DESCONEXIÓN INESPERADA*
2026-09-07 19:46:09 NY | INFO     | connection_state | Conexión restaurada tras 1.0 minutos
```

Una alerta roja por algo que se resolvió solo en 61 segundos.

Medido sobre el log de producción: el reinicio de IBGateway ocurre a las
**19:45 NY, 7 de los últimos 9 días** (el `Error 10141` del disclaimer lo marca
en `errores.log`). La alerta crítica saltó **1 de esas veces**: el muestreo es
cada 60 s y la ventana de `Restarting` dura aproximadamente lo mismo, así que
es una carrera. Una alerta crítica falsa por semana, en un día impredecible —
que es la peor variante: no se puede aprender a ignorarla por su horario.

### Causa

Dos piezas, ambas en `health_check.py`:

1. `_es_desconexion_esperada()` solo conoce la ventana del **domingo**
   (15:00–17:00 NY). El reinicio nocturno de entre semana cae fuera, así que
   `esperada=False` y el mensaje sale con `critica=True`.

2. `_debe_alertar()` disparaba en el primer muestreo:

   ```python
   ultima = desde_iso_utc(estado.ultima_alerta_utc)
   if ultima is None:
       return True
   ```

   No existía ningún umbral de duración. El bot sí lo tenía
   (`disconnect_alert_minutes: 10`); este servicio no.

### Corrección aplicada

1. **`health_check.py` — `_debe_alertar()`**: una desconexión que aún no ha
   durado `health_check.alert_after_minutes` (10 por defecto) no se anuncia. Se
   mantiene intacto el resto: una sola alerta al superar el umbral, y recordatorio
   cada hora pasado el umbral crítico de 24 h.

2. **`health_check.py` — `ejecutar_una_vez()`**: la reconexión solo se anuncia si
   se llegó a avisar de la caída. Anunciar el final de algo que nunca se anunció
   deja al usuario buscando una alerta que no existe. El cierre del episodio en el
   historial (`registrar_reconexion()`) ocurre **siempre**, avisado o no: si no,
   el registro quedaría abierto para siempre en `/health_log`.

3. **`config.yaml`**: `health_check.alert_after_minutes: 10`.

Se prefirió el umbral de duración antes que añadir una ventana nocturna a
`_es_desconexion_esperada()`. La ventana solo cubriría las 19:45; el umbral cubre
cualquier parpadeo a cualquier hora — reinicios de container, mantenimiento de
fin de semana de IBKR, un hipo de red — sin tener que enumerarlos.

### Por qué es seguro esperar 10 minutos

El mismo razonamiento que ya se aceptó para el bot, y aquí es aún más directo:
este servicio **no opera**. Lo único que hace es avisar. El stop y el target son
órdenes GTC que viven en los servidores de IB; una posición abierta sigue
protegida con el bot y con health-check apagados.

Lo que se retrasa 10 minutos es la noticia de una caída real que exija login por
VNC. Nada de lo que se pueda hacer en esos 10 minutos cambia el resultado.

### Pruebas

`tests/test_health_check.py`, clase `TestDesconexionesBreves`, 6 casos.
Verificado en rojo antes de implementar: 3 fallaban
(`test_una_desconexion_breve_no_alerta`,
`test_la_reconexion_no_se_anuncia_si_no_hubo_alerta`,
`test_el_umbral_sale_de_la_configuracion`) y 3 pasaban ya, como guardas contra
la corrección perezosa de callarlo todo: que una desconexión que **sí** persiste
siga alertando, que la reconexión **sí** se anuncie cuando hubo alerta, y que el
historial se cierre igualmente.

### Pendiente relacionado, sin corregir

`ConnectionStateStore.actualizar_verificacion()` escribe `docker_ok` y
`socket_ok` pero nunca `conectado`. Solo `registrar_reconexion()` lo pone en
`True`, y solo se ejecuta si hubo una desconexión previa. En una instalación
nueva que nunca se desconecte, `conectado` se quedaría en su valor por defecto
(`False`) para siempre, y tanto `/health_check` como el reporte semanal dirían
"❌ Desconectado" con Docker y el puerto en ✅.

No se manifiesta en producción —`registrar_reconexion()` lo puso en `True` el
07/09— y por eso no se tocó en esta corrección. Vale la pena arreglarlo antes de
cualquier despliegue limpio.

---

## ✅ CORREGIDO — bucle de reinicios cuando IBKR está caído

### Síntoma

`systemctl status` decía `active (running)`, pero Telegram repetía:

```
🚨 El bot NO pudo arrancar: no hay conexión con IBGateway.
```

`NRestarts` subía sin parar (3 → 7 en pocos minutos): el proceso arrancaba,
fallaba, mandaba una alerta CRÍTICA, terminaba, y systemd lo levantaba otra vez
10 s después. Una alerta crítica cada ~50 segundos, indefinidamente.

### Causa

Se descubrió durante el reinicio de **fin de semana** de Interactive Brokers.
El diagnóstico que el propio bot daba era engañoso: culpaba al container y al
VNC, cuando lo real era:

- container `ib-docker-ib-gateway-1`: `Up 5 hours`
- socket TCP a `127.0.0.1:4001`: `ESTAB`
- pero IBGateway **había perdido el enlace con IBKR**: avisos `2110`, `2103`,
  `2157`, `1100`, y `positions request timed out` / `account updates … timed out`

El handshake de API caduca, `ib_insync` lanza `TimeoutError` **con mensaje
vacío** (de ahí el `Detalle:` en blanco del aviso), `conectar()` lo convierte en
`ConnectionError` y `arrancar()` terminaba el proceso. Con `Restart=always` y
`RestartSec=10` en la unidad, terminar el proceso **no** es "el bot no arranca":
es un bucle.

Es un fallo latente desde siempre, no una regresión. Solo se manifiesta si el
servicio se reinicia **durante** una ventana de corte de IBKR; un proceso que ya
estaba conectado antes del corte lo aguanta sin problema.

### Corrección aplicada

1. **`src/main.py`**, `_conectar_con_reintentos()`: ante un fallo de conexión el
   bot ya no termina — reintenta con espera creciente (30 s, 60 s, 120 s, 300 s y
   se estabiliza ahí), avisa **una sola vez** y avisa de nuevo al conseguirlo.
   La **discrepancia de cuenta sigue terminando el proceso**: eso no se arregla
   esperando y la regla dura no se toca.

2. **`src/main.py`**, `_parar_solicitado`: `detener()` marca la bandera *antes*
   de su early return por `_corriendo`. Sin esto, un `systemctl stop` durante los
   reintentos se quedaría colgado hasta el SIGKILL, porque en esa fase
   `_corriendo` todavía es `False`.

3. **`src/broker/ib_integration.py`**: el mensaje ahora distingue las dos causas
   y conserva el nombre del tipo de excepción cuando el mensaje viene vacío.

### Trampa encontrada al desplegar: `time` pisado por `datetime.time`

La primera versión del arreglo **empeoró el bucle**. `src/main.py` hace
`from datetime import date, datetime, time, timedelta`, y ese `time` pisa al
módulo estándar. `time.sleep(...)` dentro de `_esperar` resolvía a
`datetime.time.sleep`:

```
AttributeError: type object 'datetime.time' has no attribute 'sleep'
```

El proceso moría en el **primer** reintento — de ahí que el log repitiera
"Intento 1" y nunca "Intento 2" — y systemd volvía a levantarlo. Corregido con
`import time as modulo_tiempo`.

Las 9 pruebas iniciales no lo detectaron porque el helper de pruebas sustituía
`_esperar` por un doble para no tardar 30 segundos: **el cuerpo real nunca se
ejecutaba**. Si una función se sustituye en todas las pruebas, hace falta al
menos una que ejercite la de verdad.

### Pruebas

`tests/test_startup_retry.py`, 11 casos: reintento con backoff exacto, aviso
único, aviso de recuperación, arranque silencioso cuando todo va bien,
discrepancia de cuenta sin reintentos, señal de parada que corta la espera, el
mensaje de diagnóstico, y dos que ejecutan `_esperar` de verdad. **Verificado
que estos últimos fallan** al reintroducir el `import time`.

---

## ✅ CORREGIDO — dos defectos del apagado ordenado

Ambos observados en un `systemctl restart` real. Ninguno con riesgo de capital,
los dos con síntoma visible en el log.

### 1. El bot reconectaba mientras se apagaba

```
00:55:10  Deteniendo el bot (señal=15)
00:55:21  Cerrando conexión con IBGateway
00:55:21  IBGateway se desconectó → próxima conexión = RECONEXIÓN
00:55:21  Conectando a IBGateway...        ← reconecta EN PLENO APAGADO
00:55:41  Cuenta validada
00:55:41  Proceso terminado de forma ordenada
```

El manejador de SIGTERM corre en el hilo principal. Cierra la conexión y, al
volver a la iteración que interrumpió, `asegurar_conexion()` ve que no hay
sesión y la reabre. Coste: ~20 s extra de apagado y una validación de cuenta
completa para una sesión abandonada acto seguido.

**Corrección**: `if self._parar_solicitado: break` justo después de
`self.ib.dormir(1)`, antes de `asegurar_conexion()`. Es la posición que importa:
la señal llega mientras el hilo duerme, y al volver la siguiente sentencia
ejecutada es el corte.

### 2. `eventkit` emitía el evento contra un objeto medio destruido

```
ERROR eventkit.event | Value () caused exception for event
Event<disconnectedEvent, [[None, <weakref …; dead>, <function IBIntegration._al_desconectar …>]]>
TypeError: IBIntegration._al_desconectar() missing 1 required positional argument: 'self'
```

`eventkit` guarda una referencia **débil** a la instancia dueña del método. Al
destruirse el objeto, el weakref muere y llama a la función suelta, sin `self`.
Traceback en cada apagado.

**Corrección**: `_desregistrar_eventos()`, invocado desde `desconectar()` antes
de cerrar. Dos detalles que evitan cambiar el comportamiento en marcha:

- limpia `_eventos_registrados`, para que un `conectar()` posterior vuelva a
  suscribirlos — si no, el bot quedaría sordo tras la primera desconexión;
- `desconectar()` marca `_hubo_desconexion = True` a mano, porque el manejador
  que lo hacía ya no está. Sin eso, la siguiente conexión se trataría como
  ARRANQUE y se perdería la revalidación de cuenta de la RECONEXIÓN.

### Pruebas

`tests/test_apagado_ordenado.py`, 7 casos. **Verificado que 3 de ellos fallan**
al reintroducir los dos defectos. `EventoFalso` del `conftest` ganó `__isub__`
para modelar la baja de suscriptores.

---

## ✅ CORREGIDO — la cuenta no recibía ningún precio (Error 10089)

### Síntoma

El pre-market del lunes 17/08/2026 corrió entero **sin un solo precio**, para
los dos símbolos:

```
Error 10089, reqId 59: Requested market data requires additional subscription
             for API. ... Delayed market data is available. NVDA NASDAQ.NMS/TOP/ALL
No llegó precio válido para NVDA: No llegó ningún precio válido en 8.0s
Error 300, reqId 59: Can't find EId with tickerId:59
```

### Causa

La cuenta paper no tiene suscripción de datos en tiempo real. **No es un bug de
código**: es una entitlement de IB. Pero IB dice literalmente *"Delayed market
data is available"* — ofrece el dato diferido y **no lo entrega si no se pide**
con `reqMarketDataType`. El bot nunca lo pedía. El `Error 300` es la
consecuencia: al rechazarse la suscripción, cancelarla falla.

Esto además **corrige un diagnóstico anterior de este documento**: `ticker.halted`
salía siempre `nan` no porque IB no mande el tick 49, sino porque no había
ningún dato de mercado que lo transportara.

### El problema de seguridad que esto destapó

Una creencia falsa que se repitió varias veces: *"sin precio el ciclo de
análisis aborta"*. **No aborta.** Los indicadores técnicos se calculan con datos
**históricos**, que sí llegan. El ciclo terminó y produjo una recomendación
completa:

```
TTWO  COMPRAR  2030 acciones  ref 246.95  stop 239.50  target 262.50
      riesgo $15,123.50 (1.51% del patrimonio)   R:B 2.09   confianza 0.72
```

Coherente por dentro (SMA20 241.70, RSI 54, MACD positivo) y anclada al **cierre
del viernes**. Fue inocuo porque TTWO es `manual_suggestion_only` —lo coloca una
persona, con el precio delante— pero NVDA es ejecutable por API, y el ejecutor
solo consultaba el mercado **para preguntar por el halt**, no para comprobar que
hubiera un precio utilizable.

### Corrección aplicada

1. **`_solicitar_tipo_de_dato_de_mercado()`** en `ib_integration`, invocado en
   **cada** conexión: el ajuste vive en la sesión de API, no en la cuenta, así
   que una reconexión lo devuelve al valor por omisión. Configurable con
   `interactive_brokers.market_data_type` (3 = diferido).
2. **`EstadoMercado.tipo_dato`** + `dato_en_vivo` + `descripcion_tipo_dato`. Un
   tipo no informado **no** cuenta como en vivo: la pregunta es "¿consta que es
   en vivo?", no "¿consta que no lo es?", porque de eso depende mandar una orden
   con dinero.
3. **`_bloqueo_por_precio_no_fiable()`** en el ejecutor, antes de dimensionar y
   enviar. Bloquea sin consumir reintentos ni abrir el circuit breaker, registra
   `BLOQUEO_SIN_PRECIO_EN_VIVO` en la bitácora, y avisa **como crítica** — a
   diferencia del halt, esto no se resuelve esperando: requiere una decisión del
   usuario.
4. **`order_execution.allow_execution_with_delayed_price`** (por omisión
   `false`). El razonamiento es aritmético: el diferido llega con ~15 min de
   retraso y el margen del límite es 0,3 %; NVDA se mueve más que eso en 15
   minutos con frecuencia. Aflojarlo **no** es la salida correcta — la salida es
   contratar los datos en IB.

Nota: el permiso NO alcanza para el caso "ningún precio". Sin dato no hay nada
con lo que comprobar que el mercado se parece a lo que la recomendación supone.

### Pruebas

`tests/test_datos_de_mercado.py`, 15 casos. **Verificado que 10 fallan** al
quitar las dos correcciones. `IBFalso` gana `reqMarketDataType`, `precio_mercado`
(ponible a `None` para simular la cuenta sin suscripción) y `tipo_dato_servido`;
`TickerFalso` gana `marketDataType`, que nace en 1 igual que el `Ticker` real.

### Pendiente de verificar en vivo

Que con `market_data_type: 3` lleguen precios de verdad. Conviene comprobarlo
**antes** del viernes 15:00 NY, que es el siguiente ciclo de entrada.

---

## ⏳ EXCEPCIÓN TEMPORAL ACTIVA — ejecución con precio diferido

**Hay que revertir esto antes de operar con dinero real.** Se documenta aquí, y
no solo en el YAML, para que no se pierda.

### Qué se cambió y por qué

La cuenta no tiene suscripción de datos en tiempo real (`Error 10089`). Con el
bloqueo por precio no fiable activo, el bot no podía ejecutar ninguna entrada, y
eso dejaba sin verificar el **vínculo OCA**: la protección de la que depende
todo el diseño llevaba semanas sin poder probarse contra IB real, porque el bot
nunca había conseguido un solo fill.

Decisión del usuario (17/08/2026): permitir la ejecución con precio diferido en
PAPER, de forma acotada y medible.

### Las tres piezas

1. `allow_execution_with_delayed_price: true` en `config/risk_config.yaml`.
2. **Margen del límite condicional al tipo de dato**, no permanente:
   `entry_limit_slippage_pct: 0.003` con dato en vivo,
   `entry_limit_slippage_delayed_pct: 0.006` con dato diferido. Se elige en cada
   entrada, así que al recuperar el dato en vivo vuelve solo al margen estrecho.
3. **Marcado y separación en las métricas.** Cada entrada con precio no en vivo
   registra `precio_en_vivo: false` y `excluir_de_metricas: true`, y el informe
   de rendimiento aparta esos cierres del win rate y del P&L.

### De dónde sale el 0,6 %

Medido con `scripts/medir_deriva_15min.py` (520 barras de 15 min por símbolo,
20 días, solo horario regular). Movimiento **al alza** en 15 minutos:

| | p50 | p75 | p90 | p95 | p99 | máx |
|---|---|---|---|---|---|---|
| NVDA | 0,15 % | 0,30 % | 0,57 % | 0,80 % | 1,48 % | 2,84 % |
| TTWO | 0,17 % | 0,32 % | 0,60 % | 0,85 % | 1,45 % | 2,02 % |

El 0,3 % cubría solo el p75: una de cada cuatro entradas no se llenaría. El
0,6 % cubre el p90 de ambos.

**Por qué no más.** El límite es un techo, no el precio pactado: una orden
marketable se llena a precio de mercado, así que ampliarlo sube el llenado sin
encarecer el caso normal. Lo que crece es el peor caso, y ahí está el tope: la
posición se dimensionó suponiendo entrada al precio de referencia, así que
llenar un *m* % más caro infla el riesgo en *m/d*, con *d* la distancia al stop.
Con el stop más ceñido admitido (1,5 %), un 0,6 % lleva el 2 % de riesgo a
2,8 %. El p95 lo llevaría a 3,1 %, que ya no compensa.

### ⏱️ El reloj de la validación de 30 días NO ha empezado

Decisión del usuario, 24/08/2026, tomada con la consecuencia sobre la mesa.

Verificado con el informe real tras cerrar la primera operación:

```
trades_cerrados (cuentan): 0
win_rate: None
trades_excluidos: 2      metricas_contaminadas: True
```

La cadena: la **entrada** se hizo con precio diferido y salió marcada
`excluir_de_metricas: true`; el informe aparta un cierre cuando su entrada
estaba apartada. Mientras `allow_execution_with_delayed_price` siga en `true`,
**ninguna operación entra en el win rate**.

Se acumulan operaciones igualmente, con un objetivo distinto y explícito:
**validar la mecánica, no la estrategia**. Queda por ver en vivo, y nada de
esto necesita métricas limpias:

- [ ] Un **profit target** ejecutándose (hasta ahora solo se ha visto el stop)
- [ ] Un **fill parcial** real
- [ ] Un **halt** en el caso positivo
- [ ] Una **protección descuadrada** detectada en vivo
- [ ] Un **cierre parcial** detectado por la reconciliación

El día que se contraten los datos de mercado, el reloj de los 30 días empieza
de cero y estas operaciones no cuentan. Está bien así: son de otra naturaleza.

### Cómo se revierte

1. `allow_execution_with_delayed_price: false`.
2. Contratar la suscripción de datos de mercado en IB. Se contrata en la cuenta
   live y la paper la hereda.
3. Descartar de la validación de 30 días las operaciones marcadas con
   `excluir_de_metricas: true`.

### Lo que esto NO arregla

El indicador de *halted* (tick 49) **no llega ni con datos diferidos**,
verificado contra IB con el mercado abierto. Esa protección sigue sin funcionar,
y se desconoce si llegaría con datos en tiempo real.

---

## ✅ CORREGIDO — el bucle principal se bloqueó 11 horas con una posición abierta

El fallo silencioso más grave que ha tenido este bot.

### Síntoma

El 21/08/2026 la tarea de seguridad, que corre **cada minuto**, dejó de
ejecutarse a las 01:09:41 NY y no volvió hasta las 12:13:24. Once horas con una
posición abierta de 2284 acciones de NVDA sin monitoreo, sin tareas y sin
atender comandos de Telegram.

Y lo que lo hizo peligroso: **nada lo detectó**.

* `systemctl status` decía `active (running)` — el proceso existía.
* `NRestarts=0`, mismo PID todo el tiempo.
* El container de Docker estaba `Up`, el socket TCP a IBGateway respondía.
* `health-check.service` vigilaba exactamente esas dos cosas, así que no vio
  nada raro.

Un proceso colgado se veía idéntico a uno sano.

Volvió solo **dos segundos después** de que una conexión externa de solo
lectura hiciera que IBGateway emitiera tráfico. Eso confirmó que el bucle de
eventos estaba dormido esperando datos que no llegaban.

### Causa

Los métodos síncronos de `ib_insync` que esperan respuesta del servidor **no
tienen timeout**: corren el bucle de eventos hasta que el futuro se resuelve.

La pista definitiva estaba en los identificadores de petición del log, que
saltaron de **1360 a 1362**. El 1361 se consumió en una petición que nunca
obtuvo respuesta.

Inventario de las 14 llamadas a IB del bot: solo **dos** pueden bloquear.

| Llamada | Bloquea |
|---|---|
| `qualifyContracts` | **sí** — y es la que usa `crear_contrato`, dentro de `consultar_mercado` |
| `reqHistoricalData` | **sí** |
| `positions`, `accountValues`, `openTrades`, `managedAccounts` | no: leen la caché del wrapper |
| `reqMktData`, `cancelMktData`, `reqMarketDataType` | no: envían y vuelven |
| `connect` | ya tenía timeout |

`qualifyContracts` es el culpable casi seguro: consume un `reqId`, y el bloqueo
ocurrió justo tras un `consultar_mercado`.

### Corrección, en dos capas independientes

**1. Evitarlo — timeouts** (`src/broker/ib_integration.py`).
`_con_limite_de_tiempo()` usa la variante `…Async` envuelta en
`asyncio.wait_for`. 30 s para peticiones normales,
60 s para histórico (IB limita el ritmo de esas peticiones). Si la variante
asíncrona no existe —dobles de prueba— cae al método síncrono.

**2. Detectarlo — latido** (`src/heartbeat.py`, `src/watchdog_latido.py`).
El bucle escribe una marca cada 15 s; `health-check.service`, que es un
**proceso separado**, alerta si envejece más de 5 minutos. La separación de
procesos es el punto entero: un bot colgado no puede detectarse a sí mismo.

Las dos capas son deliberadamente redundantes: los timeouts cubren la causa
conocida, el latido cubre cualquier otra vía que no hayamos previsto.

### Detalle de diseño que no es obvio

El latido se escribe **al principio** de cada vuelta, antes de tocar IB. Si se
escribiera al final, una llamada que se cuelga a mitad de iteración dejaría la
marca fresca de la vuelta anterior y el vigilante no vería nada — exactamente
el agujero que se quiere cerrar. Hay una prueba que se pone roja si alguien la
mueve.

### Ruido colateral corregido

`Error 10167` ("Requested market data is not subscribed. Displaying delayed
market data") llegaba en cada `reqMktData`: **1829 líneas de ERROR en 26 horas**
con una posición abierta. No es un fallo, es la confirmación de que el respaldo
de dato diferido funcionó. Se descarta temprano, y no solo se le baja el nivel,
porque dejarlo entrar en `ultimos_errores` habría expulsado de ahí los errores
de verdad (solo guarda los 50 últimos).

### Pruebas

`tests/test_latido.py` (19) y `tests/test_timeouts_ib.py` (11). **Verificado que
se ponen rojas** al mover el latido al final de la vuelta y al quitar los
envoltorios de timeout.

Dos de ellas pasaban al principio por la razón equivocada: la del histórico ni
siquiera llegaba a pedir el histórico porque la calificación del contrato
fallaba antes. Hizo falta dar al doble el camino síncrono para que discriminara.

---

## ✅ CORREGIDO — los cierres hechos por IB eran invisibles

### El agujero

Cuando salta el stop-loss o el profit target, **quien cierra la posición es
IB**, no el bot. El tipo de evento `CIERRE_AUTOMATICO_POR_PROTECCION` existía y
lo consumían los informes, pero **nadie lo escribía**: el único productor de un
cierre en toda la bitácora era el comando manual `/ttwo_cerrada`.

Consecuencias, todas silenciosas:

* El win rate y el P&L del informe leen los cierres de la bitácora, así que la
  validación de 30 días se habría construido sobre un conjunto vacío.
* El contador de PDT se alimenta de los cierres: una entrada y salida el mismo
  día no habría contado como *day trade*, que es una protección regulatoria.
* Los niveles seguían en memoria para una posición inexistente.

### La corrección

`src/trading/reconciliacion.py` compara la foto de posiciones de un ciclo con
la del anterior. La foto **se persiste en disco**, no en memoria: el caso que
importa es que el bot se reinicie con la posición abierta y esta se cierre
antes del siguiente arranque.

Va como paso 0 de la tarea de seguridad, antes que todo lo demás: si el stop
acaba de cerrar la posición, las comprobaciones siguientes tienen que verla ya
cerrada, o avisarían de que una posición inexistente perdió su protección.

**No se inventan precios.** Si el bot se reinició después del cierre,
`fills()` ya no tiene las ejecuciones; el cierre se registra igualmente
—vale mucho más que el silencio— pero marcado `precio_desconocido` y
**excluido de las métricas**. Cero no significa "desconocido", significa
"cerró en tablas".

### 🔴 Falso positivo en producción el mismo día

A las 19:45:28 NY, durante el reinicio diario de IBGateway, el bot registró y
notificó el cierre de 2284 acciones de NVDA que seguían abiertas.

`obtener_posiciones_ib()` devuelve `{}` tanto cuando IB dice "no hay
posiciones" como cuando **no se pudo preguntar**.

Dos guardas:

1. **Sin conexión no se reconcilia.** "No pude preguntar" nunca es "no hay
   nada".
2. **Confirmación en dos ciclos.** Una reducción debe verse dos veces seguidas.
   Retrasa la detección un minuto —irrelevante en swing— y elimina cualquier
   parpadeo.

Al implementarlo aparecieron dos errores más, ambos cazados por las pruebas:
la foto se actualizaba sin condición y borraba la posición **antes** de
confirmar el cierre (así no se confirmaba nunca), y `None` acabó con dos
significados incompatibles ("no requiere confirmación" y "aún no he observado
nada"), lo que reproducía el falso positivo tras una reconexión.

---

## ✅ CORREGIDO — los niveles de stop/target vivían solo en memoria

Deuda conocida desde el principio que el 21/08/2026 se cobró **dos veces el
mismo día**, con una posición real de 2284 acciones abierta: un reinicio del
servicio, y el falso cierre de arriba, que llamó a `olvidar_niveles` sobre una
posición viva.

Sin niveles, el bot no puede reconstruir la protección si esta desapareciera de
IB. Las GTC ya colocadas seguían protegiendo el capital, pero la red de
respaldo del bot no existía.

**Dos piezas:**

1. **Persistencia.** Los niveles se guardan en `trading_state.json`. Hay una
   prueba que crea una instancia nueva de `PositionManager` —lo que ocurre en
   cada `systemctl restart`— y comprueba que siguen ahí.
2. **Autorreparación.** `recuperar_niveles_desde_ib()`: si hay posición abierta
   y el bot no recuerda los niveles, los lee de las órdenes vivas, donde el
   precio de disparo del stop y el límite del target **son** los niveles. Se
   llama sola cada minuto. Verificado en producción: recuperó stop 212.00 y
   target 235.50 en el primer ciclo tras reiniciar.

   Con una sola pata **no inventa la otra**: media protección es justo lo que
   las alertas deben denunciar, no completar.

### Y la fecha de apertura, que se guardaba mal

La primera vez que el bot ve una posición no es cuando se abrió. Tomar "hoy"
marcaba como *day trade* algo que no lo era. Ahora la fecha se toma de la
bitácora, y en el primer ciclo tras arrancar se **revisa** la ya guardada
contra ella:

```
Fecha de apertura de NVDA corregida: 2026-08-21 → 2026-08-20 (manda la bitácora)
```

Solo en el primer ciclo: hacerlo cada minuto obligaría a releer la bitácora
1440 veces al día. Y si no hay entrada registrada, se conserva lo guardado en
vez de sustituirlo por la fecha de hoy, que sería un dato peor.

---

## Deuda técnica conocida

Cosas que funcionan pero conviene revisar:

- **`outsideRth` nunca se fija: las protecciones NO trabajan fuera de sesión.**
  El bot no pone ese campo en ninguna orden, así que queda en el valor por
  omisión de IB (`false`). Consecuencia concreta, verificada leyendo las
  órdenes vivas el 23/08/2026:

  > Ni el stop-loss ni el profit target se ejecutan fuera del horario regular
  > (09:30–16:00 NY). IB los mantiene en `PreSubmitted` hasta la apertura.

  Si el instrumento reacciona a una noticia en pre-market o after-hours, el
  target no vende aunque el precio supere su límite, y el stop no protege
  aunque el precio caiga por debajo del suyo. Ambos esperan a las 09:30, y para
  entonces el precio puede haberse movido en cualquier dirección.

  **No está claro que la corrección sea activarlo.** Para swing trading el
  comportamiento por omisión es defendible: fuera de sesión hay poca liquidez y
  los diferenciales se ensanchan, así que ejecutar ahí puede dar peores precios
  que esperar a la apertura. Un stop a mercado disparado en after-hours es
  justo el escenario donde más se pierde por deslizamiento.

  Lo que sí es un problema es que esto se decidió **por omisión y no a
  conciencia**. Al revisarlo hay que separar los dos casos, porque el
  razonamiento no es simétrico:

  * **Stop-loss**: activarlo protege antes ante un desplome nocturno, pero
    ejecuta en el peor momento de liquidez. La pérdida por deslizamiento
    podría superar a la que se evita.
  * **Profit target**: un `LMT` **garantiza el precio** — se llena a su límite
    o mejor —, así que la baja liquidez no puede dar un precio malo. Aquí
    activarlo tiene mucho menos riesgo que en el stop.

  Nota aparte: activar `outsideRth` en una sola pata de un grupo OCA está sin
  verificar contra IB. Dado lo que ya costó descubrir que **no se puede
  modificar una orden de un grupo OCA** (`Error 10326`), conviene comprobarlo
  en paper antes de asumir nada.

  Contexto que lo hizo visible: posición de 2284 NVDA con earnings inminentes,
  stop en 212.00 y target en 235.50, ambos en `PreSubmitted` con el mercado
  cerrado.

- **`ib_insync` escribe el número de cuenta completo en el log.** Sus propios
  loggers (`ib_insync.ib`, `ib_insync.wrapper`) no pasan por el enmascarado del
  bot: en un timeout de arranque aparece la línea `account updates for
  DU… request timed out` con la cuenta sin enmascarar. El bot sí enmascara en
  sus mensajes. **Solución pendiente**: un `logging.Filter` sobre los loggers de
  `ib_insync` que sustituya el patrón de cuenta antes de escribir. Mismo sitio
  serviría para bajar de ERROR a WARNING los códigos de conectividad que
  `ib_insync.wrapper` registra por su cuenta, que hoy siguen ensuciando el canal
  de error aunque el bot ya los clasifique bien.

- **`ib-insync` está sin mantenimiento activo.** El fork mantenido es
  `ib_async`. La migración es en teoría directa (mismo API), pero cambia la capa
  que ejecuta las órdenes: hay que rehacer toda la suite de
  `test_order_executor.py` contra paper trading antes de aceptarla.

- **Los niveles de stop/target viven en memoria.** Si `trading-bot.service` se
  reinicia con una posición abierta, el bot pierde los niveles y no puede
  reconstruir la protección si esta se cayera. Las órdenes GTC ya colocadas
  siguen protegiendo (el capital está a salvo), pero el bot avisa de que
  necesita intervención manual. **Solución pendiente**: persistir los niveles en
  `trading_state.json`.

- **El circuit breaker de entrada es global, y de momento se queda así.** Los
  errores que lo abren no son todos del mismo alcance: la conexión caída y el
  margen insuficiente son de **alcance de cuenta** (otro símbolo fallaría igual
  ahora mismo), pero un contrato no reconocido o un símbolo mal declarado son de
  **alcance de símbolo**.

  El caso que más justificaba un breaker híbrido —un instrumento halted:
  transitorio, frecuente y estrictamente del instrumento— **ya no llega al
  breaker**: se detecta de forma preventiva antes de dimensionar y antes de
  enviar la orden, sin consumir reintentos. Ver
  [ORDER_MANAGEMENT_GUIDE.md](ORDER_MANAGEMENT_GUIDE.md).

  Los dos casos de alcance de símbolo que quedan (`contrato no reconocido`,
  `símbolo no declarado`) son **errores deterministas de configuración**: un
  `primary_exchange` mal escrito, un ticker deslistado. No se resuelven solos y
  necesitan que alguien edite un YAML. Para esos, parar todo es la conducta
  **deseable**: un breaker por símbolo dejaría el bot corriendo, aparentemente
  sano, incapaz de operar ese símbolo en silencio durante semanas.

  **Revisar en Fase 2**, cuando haya varios símbolos ejecutables. Con 4 símbolos,
  un `primary_exchange` mal escrito en uno bloquearía a los otros tres, y el
  cálculo cambia. La alternativa más simple que el híbrido completo: validar
  todos los contratos **al arrancar**, para que un error de configuración se
  detecte antes de operar en vez de a mitad de un ciclo.

- **La detección de halt es de mejor esfuerzo, no una garantía.** Verificado
  contra IBGateway el 2026-08-14:

  * El tick 49 (halt) **no se puede solicitar**. Pedirlo en el `genericTickList`
    devuelve `Error 321: Incorrect generic tick list of 49` e invalida la
    suscripción completa. IB lista los genéricos legales para acciones en el
    propio mensaje de error, y 49 no está entre ellos.
  * Ese intento causó una **regresión en producción**: durante ~11 horas el bot
    no obtuvo precio de NVDA ni de TTWO (`No llegó precio válido`, 7 veces), y
    sin precio el ciclo de análisis se aborta. Corregido: se usa la suscripción
    estándar.
  * Con la suscripción estándar, `ticker.halted` llegó **siempre `nan`** en las
    pruebas. Como `nan` se trata como "desconocido" y no bloquea, la detección
    hoy no dispara nunca en la práctica.

  **Pendiente**: averiguar bajo qué condiciones IB envía realmente el tick 49
  (¿solo durante un halt real? ¿requiere suscripción de datos de pago?). No se
  ha podido verificar el caso positivo porque haría falta un instrumento
  efectivamente detenido. Hasta entonces, **no confiar en esta protección**: el
  resto de salvaguardas (bracket OCA, límites de riesgo, aprobación manual) no
  dependen de ella.

- **Halts prolongados: el problema real es el silencio, no el ruido.**

  La detección preventiva de halt (ver
  [ORDER_MANAGEMENT_GUIDE.md](ORDER_MANAGEMENT_GUIDE.md)) resuelve bien el halt
  corto de LULD, que dura minutos. Un halt **prolongado** —una suspensión de la
  SEC dura 10 días hábiles; un halt por noticia material puede durar horas o
  días— expone dos huecos, y no son los que uno esperaría.

  **Cuántas notificaciones se generan realmente.** La comprobación de halt se
  alcanza desde exactamente dos sitios: el ciclo de análisis
  (`strategy.ejecutar_ciclo_de_entrada`) y la ejecución de una orden
  (`order_executor.ejecutar_entrada_con_bracket`). El ciclo de análisis corre
  **dos veces por semana**, no cada 30 minutos:

  | Día de mercado | Ciclos de entrada | Notificaciones de halt |
  |---|---|---|
  | Lunes | pre-market 08:20 NY | 1 |
  | Martes / miércoles / jueves | ninguno | **0** |
  | Viernes | pre-análisis 15:00 NY | 1 |

  En una suspensión de 10 días hábiles: **4 notificaciones en total**, máximo 1
  por día de mercado. La tarea de monitoreo (cada 30 min, ~13 veces por sesión)
  **no comprueba halt en absoluto**, así que no aporta ninguna.

  Conclusión: **no hay problema de ruido.** Una deduplicación por transición de
  estado sería correcta, pero optimizaría algo que hoy no molesta.

  **Hueco 1 — silencio con posición abierta (el importante).** Si el halt ocurre
  mientras hay una posición abierta, la tarea de monitoreo:

  1. lee el precio con `obtener_precio_actual`, que durante un halt devuelve el
     **último precio negociado antes del halt** — un dato obsoleto, sin ninguna
     marca de que lo sea;
  2. calcula P&L sobre ese precio obsoleto;
  3. se lo pasa a `signal_filter.evaluar_monitoreo`, que al ver el precio
     inmóvil concluye "nada relevante cambió" y **no llama a Claude**;
  4. `main._monitorear` sale sin notificar.

  Resultado: el usuario **no se entera de nada** durante toda la sesión, y si
  consulta `/status` ve un P&L calculado sobre un precio congelado. Puede estar
  leyendo "NVDA −2%, todo normal" mientras el instrumento está suspendido por
  una investigación de fraude.

  Esto importa porque un halt con posición abierta sí tiene consecuencia real:
  **las órdenes de protección GTC siguen colocadas pero no pueden ejecutarse**
  —no hay mercado donde hacerlo— y a la reapertura el precio suele saltar por
  encima del stop, ejecutándolo muy por debajo de su nivel.

  **Hueco 2 — un umbral por horas no se puede evaluar.** Escalar la severidad
  "si el halt dura más de 1 hora" es inimplementable con el muestreo actual: el
  estado solo se observa dos veces por semana. No se puede escalar sobre una
  señal que no se muestrea. El umbral tiene que expresarse en **sesiones o
  cierres de mercado**, o hay que cambiar la frecuencia de muestreo.

  **Estado de la propuesta:**

  1. ✅ **HECHO — Muestrear el halt en la tarea de monitoreo** (cada 30 min),
     para los símbolos con posición abierta. `evaluar_posicion` usa
     `consultar_mercado`, así que el halt viaja en la **misma** petición que ya
     se hacía para el precio: coste adicional cero. El aviso se envía **aunque
     el precio no se haya movido** — durante un halt el precio está congelado
     por definición, así que esperar a que se mueva era esperar para siempre.
  2. ✅ **HECHO — Marcar el precio como obsoleto.** `EstadoPosicion` expone
     `halted`, `halt_detectado_utc` y la propiedad `precio_obsoleto`. `/status`,
     el informe de monitoreo y el informe de estado actual dejan de mostrar el
     P&L y muestran en su lugar *"precio no actualizado desde [hora] —
     instrumento halted"*. La marca también viaja a Claude en `como_detalle()`,
     para que el modelo tampoco razone sobre un precio congelado creyéndolo
     actual.
  3. ✅ **HECHO — Deduplicar por transición de estado.**
     `PositionManager.procesar_transicion_halt()` reutiliza el almacén de
     alertas repetidas de `TradingStateStore`: se avisa en `trading → halted` y
     en `halted → trading`, y en medio se guarda silencio. Se aplica tanto al
     monitoreo con posición como al ciclo de entrada sin posición. Como el
     estado se persiste, un reinicio del servicio tampoco repite el aviso.

     Excepción deliberada: el `/execute` manual **no** se deduplica. El usuario
     acaba de escribir un comando y merece una respuesta, aunque ya se le
     hubiera avisado del halt.
  4. ⏳ **PENDIENTE — Escalado de severidad ligado a la posición, no al reloj:**

     | Situación | Severidad | Motivo |
     |---|---|---|
     | Halt, sin posición abierta | informativa (actual) | No hay nada que hacer ni nada en riesgo |
     | Halt, con posición abierta, primera detección | advertencia | Hay exposición que no se puede cerrar |
     | Halt con posición **sigue activo al cierre (16:00 NY)** | **crítica** | Se cruza la noche con una posición inmovilizable y protecciones que no pueden ejecutarse |
     | Halt con posición, cada apertura posterior | crítica, 1 vez al día | Recordatorio sin llegar a spam |

     El umbral recomendado es **el cierre de sesión**, no una cantidad de horas:
     es el momento en que el halt deja de ser un inconveniente y pasa a ser un
     riesgo asumido de un día para otro. Y sin posición abierta no se escala
     nunca, por larga que sea la suspensión — una suspensión de 10 días sin
     posición es simplemente "esta semana no se opera NVDA".

     **Sin implementar a propósito.** Con los puntos 1-3 hechos, el usuario ya
     se entera del halt en cuanto ocurre y ya no puede leer un P&L engañoso, que
     era el riesgo concreto. Lo que falta es solo un cambio de *tono* del aviso
     al cruzar el cierre. Conviene decidirlo con datos reales de paper trading:
     hoy no sabemos con qué frecuencia NVDA entra en halt en una sesión típica,
     y calibrar un escalado sin ese dato es adivinar.

     Requisito técnico previo: hace falta un tick de monitoreo que corra **al
     cierre** (16:00 NY). La tarea de monitoreo actual solo corre con el mercado
     abierto (`solo_mercado_abierto=True`), así que el último muestreo cae antes
     del cierre y nunca observaría el estado "halted al cerrar".

- **Redimensionamiento in situ de una pata OCA: DESCARTADO por verificación de
  campo.**

  Se planteó como alternativa a "avisar y no tocar" para el caso de protección
  descuadrada: modificar `totalQuantity` reenviando con el mismo `orderId`, sin
  cancelar. `ib_insync` lo permite (`placeOrder` documenta *"Place a new order
  or modify an existing order"*), así que sobre el papel parecía viable.

  **Verificado contra IBGateway real. No lo es.**

  | Prueba | 2026-08-14 11:28 NY · cuenta paper `DU*******` · símbolo `F` · 10 acciones |
  |---|---|
  | Script | `scripts/verificar_modificacion_oca.py` |
  | (a) ¿Se acepta la modificación? | ❌ **NO** — `Error 10326: OCA group revision is not allowed` |
  | (b) ¿Sobrevive el `ocaGroup`? | ❌ **N/A** — la orden deja de existir |
  | (c) ¿Sigue cancelando el OCA? | ⚠️ **Falso positivo** (ver abajo) |

  Lo grave no es que IB rechace la modificación: es que **cancela la orden**.
  Traza real del intento:

  ```
  status='PreSubmitted' message='Modify'
  status='Cancelled'    message='Error 10326: OCA group revision is not allowed.'
  ```

  Y al intentarlo sobre la segunda pata, IB canceló también esa. Estado
  inmediatamente antes de la limpieza:

  ```
  [estado_final] stop=None  target=None  posicion=10.0
  ```

  **Una posición de 10 acciones con CERO órdenes de protección.** El intento de
  arreglar el descuadre destruyó la protección entera. Solo la limpieza del
  script dejó la cuenta plana.

  El veredicto (c) salió "SÍ" pero es un artefacto: el stop desapareció porque
  IB lo canceló por el error 10326, no porque el OCA actuara. Un veredicto (c)
  solo tiene sentido si (a) pasó.

  **Conclusión:** el redimensionamiento in situ no es solo inviable, es
  **activamente destructivo** sobre una pata OCA. Queda descartado.

  El plan B —cancelar ambas patas y recrear el bracket con la cantidad
  correcta— pasa a ser la única opción activa. Su ventana desprotegida (~1-2 s)
  es **acotada**, frente a las horas de exposición continua que deja "avisar y
  no tocar". Pendiente de decidir si se implementa.

- **Ventana de carrera al cancelar una orden no llenada** (mitigada, no
  eliminada).

  Cuando la orden de entrada no se llena en `order_fill_timeout_seconds` (60 s),
  el bot cancela de inmediato la orden padre y sus dos hijas. Pero `cancelOrder`
  en IB es **asíncrono**: pide la cancelación, no la garantiza. En el instante
  entre la petición y su procesamiento la orden todavía puede llenarse, total o
  parcialmente — y las órdenes de protección ya se habrían cancelado.

  Es una limitación del protocolo de IB, no del bot: no existe forma de cancelar
  de manera atómica. Lo que sí se controla es la recuperación:

  - `tarea_periodica` corre **cada minuto** y detecta la posición inesperada
    consultando `ib.positions()` (datos reales, no el registro interno).
  - Los niveles de stop/target **se conservan** aunque la entrada se diera por no
    llenada, así que el bracket se reconstruye solo en menos de un minuto.
  - La cantidad protegida sale de la posición real, así que un fill parcial (4 de
    10) se protege por 4. No hay ninguna suposición de "0 o todo" en la cadena.
  - Antes de reconstruir, los niveles se validan contra la posición real: unos
    niveles viejos que dejaran el stop por encima del precio de entrada se
    rechazan en vez de colocarse.

  **Pendiente**: verificar la cancelación en lugar de asumirla — releer el estado
  de la orden tras el `cancelOrder` y confirmar que quedó `Cancelled`. Reduciría
  la ventana pero no la cerraría del todo. Prioridad baja: el camino de
  recuperación ya cubre el resultado.

- **El circuit breaker vive en memoria.** Se reinicia con `/reanudar`, pero
  también se limpia solo si `trading-bot.service` se reinicia — y el servicio
  tiene `Restart=always`. Un crash-restart borraría el breaker sin que nadie
  resolviera la causa, y el bot volvería a intentar la entrada.

  El riesgo es acotado (no hay capital expuesto en un fallo de entrada, y el
  usuario ya recibió la alerta crítica), pero **es una protección que se pierde
  en silencio**. Solución pendiente: persistirlo en `trading_state.json` junto
  con el motivo, igual que el estado de pausa.

- **Los festivos del mercado se mantienen a mano** en `src/timeutils.py`. Hay
  que extender la lista cada enero.

- **Las tarifas de Claude API están en `config.yaml`** y el freno de presupuesto
  depende de ellas. Si Anthropic cambia precios y no se actualizan, el freno se
  dispara antes o después de lo debido.

- **La verificación del vínculo OCA está simulada en los tests.** El
  comportamiento real lo ejecuta el servidor de IB. Hay que confirmarlo contra
  un IBGateway real en paper antes de pasar a live.

## Validación walk-forward del filtro de entrada (27/09/2026)

Se construyó `src/backtest/` para contestar una pregunta concreta del usuario:
¿es demasiado estricto exigir 3 de 5 indicadores alcistas? Tres años de velas
diarias reales de IB (NVDA y TTWO, 752 velas cada uno), con el
`TechnicalAnalyzer` de producción. La capa de Claude NO se simula.

**El umbral no es el problema.** Lo alcanzan ~30% de todas las velas (217 de 698
en NVDA, 195 de 698 en TTWO). En 5/5 nunca cayó ninguna vela en tres años. Y en
las 28 elecciones de pliegue de la validación walk-forward, 3/5 ganó a 4/5
**las 28 veces**. Queda cerrado: no hay que tocarlo.

**La configuración actual pierde dinero fuera de muestra.** 3/5 con
`min_risk_reward_ratio: 1.5`, medido en ventanas que el criterio de elección no
vio:

| símbolo | sin costes | + comisión | + 5 pb | + 60 pb |
|---|---|---|---|---|
| NVDA | −62.199 | −62.824 | −73.647 | −175.082 |
| TTWO | +16.793 | +16.313 | −6.848 | −18.896 |

Un barrido sobre los tres años completos había dado +57.782 para NVDA con esa
misma configuración. La validación walk-forward lo desmonta: **sin costes
tampoco gana**, así que la diferencia era efecto de ventana, no de comisiones.
Ese +57.782 se concentraba en 3 operaciones de 40; sin ellas, las otras 37
perdían 32.214.

**El dato con precio: los datos diferidos cuestan ~$3.600 por operación.** Es el
salto de la columna "+5 pb" a la "+60 pb", donde 60 pb es la deriva p90 ya
medida a 15 minutos. Sobre el tamaño que dimensiona el 2% de riesgo son el
**18% del presupuesto de riesgo por operación**, y por sí solo voltea TTWO de
+16.793 a −18.896. Resolver el market data en vivo dejó de ser un item de
checklist: es el mayor lever cuantificado del sistema.

**Lo que sí mejora, como hipótesis:** subir el ratio riesgo/beneficio le gana a
la configuración actual en los cuatro escenarios medidos (+42.468 a +123.847
fuera de muestra), y la dirección —dejar correr las ganadoras— es consistente
entre símbolos. Pero el resultado optimizado sigue siendo negativo en el
escenario NVDA + datos diferidos (−76.139), y todo esto se apoya en 12-16
operaciones fuera de muestra por celda, con pliegues que van de −100.790 a
+99.802 sobre 1-5 operaciones cada uno.

**Nada de esto justifica cambiar un parámetro.** La muestra es demasiado corta.
Lo que sí justifica es priorizar el market data en vivo y no bajar el umbral.

Pendiente para ampliar la validación: más símbolos, más historia, cortos,
capitalización del patrimonio, y la capa de Claude, que es donde estaría la
ventaja del sistema si existe.

## Ratio riesgo/beneficio a 4.0 (27/09/2026) — SIN DESPLEGAR

Cambio preparado y probado en local, **pendiente de decisión de despliegue**.

`min_risk_reward_ratio` pasa de 1.5 a 4.0, y `max_target_distance_pct` de 0.30 a
0.35 porque están acoplados: el target de una propuesta válida es
`ratio x distancia_stop`, así que con ratio 4.0 y el stop máximo del 8% hacen
falta 32%. Con el tope anterior los símbolos más volátiles se rechazaban
**siempre**, y el motivo del rechazo habría hablado del target, no del stop.

### La evidencia

Validación walk-forward sobre 24 símbolos y 10 años (entreno 504 velas / prueba
126, 15 pliegues, con comisión, deslizamiento separado de entrada y salida,
huecos de apertura y sin tope de plazo). Solo ventanas fuera de muestra:

| R:B | dato diferido | datos en vivo | oper | acierto |
|---|---|---|---|---|
| 1.5 | +496.584 | +6.126.419 | 2.148 | 41,0% |
| 2.5 | +2.046.592 | +6.235.035 | 1.649 | 31,4% |
| 4.0 | **+4.490.705** | **+7.701.497** | 1.298 | 24,6% |
| 6.0 | +7.864.571 | +10.185.235 | 1.126 | 20,0% |

Monótono en los 8 de 8 escalones y en los tres escenarios de coste. Se elige 4.0
y no 6.0 porque 6.0 exigiría subir `max_target_distance_pct` por encima del 48%,
y porque 4.0 captura el 78% de la mejora disponible.

El estudio también cerró dos preguntas: **3/5 le gana a 4/5** en todos los ratios
y escenarios (no tocar el umbral de confluencia), y **optimizar parámetros por
ventana salió PEOR que dejarlos fijos** (+5.086.116 contra +5.964.700), así que
no hay que construir selección automática.

### Dos trampas que el cambio destapó, ya arregladas

**El prompt repetía los límites a mano.** `min_risk_reward_ratio` estaba escrito
como "1.5" dentro del texto que se manda a Claude. Subirlo en el YAML sin editar
el prompt haría que Claude siguiera proponiendo 1.5, que `validar_niveles`
rechaza — y un nivel rechazado descarta la recomendación COMPLETA. El bot
dejaría de operar sin un solo error en el log. Ahora el prompt se rinde desde la
configuración y hay tests que lo verifican.

**Validar para proteger no es validar para entrar.** El camino que reconstruye
un bracket perdido usaba `validar_niveles`, que exige el ratio mínimo. Con el
ratio en 4.0 bastaba un fill a 120.36 en vez de los 120.00 de referencia para
que unos niveles propios cayeran a 3.72 y la tarea periódica **se negara a
recolocar el bracket**, dejando la posición desnuda por un criterio de calidad
de entrada que ya no aplica. Nuevo `validar_niveles_para_proteger`, que solo
comprueba que los niveles existan y estén del lado correcto del precio.

### La contrapartida, que no es pequeña

El sostenimiento se alarga. Mediana de 13 a 23 días, pero **p90 de 41 a 122 días
y máximo de 615**. Una de cada seis operaciones supera los tres meses, así que el
bot sostendrá a través de reportes de resultados de forma rutinaria — el mismo
riesgo de hueco que el propio análisis cita para NO entrar antes de earnings.

Y el límite del 2% deja de ser duro: **la peor operación medida perdió $94.312
con un presupuesto de riesgo de $20.000**, porque un hueco de apertura salta el
stop. Eso ya era cierto con el ratio en 1.5; sostener más tiempo lo hace más
probable.

### Límites del estudio

Las cifras NO son dinero alcanzable: cada símbolo es un experimento suelto
arriesgando 2% de un millón estático, y no se pueden correr 24 a la vez. Sirven
para ordenar configuraciones. De 2016 a 2026 el mercado subió mucho y esto es
solo compras, así que los absolutos están inflados por la época. Las 24 empresas
siguen existiendo hoy. Y la capa de Claude sigue sin medirse: es la apuesta del
sistema y nadie la ha comprobado.

## Antes de pasar a dinero real

Lista viva. Cada punto está medido o decidido en su sitio; aquí solo se juntan
para que ninguno se pierda entre commits.

- **Revertir `allow_execution_with_delayed_price` a `false`** y resolver el
  market data en vivo. Medido: con dato diferido, el 36,4% de las
  recomendaciones del ciclo del lunes no se llenarían aunque se aprobaran al
  instante, porque su precio de referencia es el cierre del viernes y el hueco
  de apertura ya rebasó el margen del límite.

- **Decidir qué hacer con TTWO en el broker secundario.** Hoy la posición del broker secundario NO se registra,
  y en papel es lo correcto: declararla bloquearía entradas de papel por una
  posición que no existe en esa cuenta y ensuciaría la medición. Con dinero real
  deja de serlo — serían dos cuentas con Take-Two y el bot dimensionando sin
  saber de una. Las opciones están en
  [SIGUIENTE_PASO_SIMBOLOS.md](SIGUIENTE_PASO_SIMBOLOS.md).

- **El límite del 2% por operación no es duro ante huecos.** La peor operación
  del backtest perdió $94.312 con un presupuesto de riesgo de $20.000, porque un
  hueco de apertura salta el stop. Con el riesgo ahora en 0,5% la magnitud baja,
  pero la propiedad sigue: un stop no garantiza precio.

- **La ventana del viernes ya sobrevive al cierre.** El ciclo corre a las 15:00
  NY, el mercado cierra a las 16:00 y la vigencia es de 2 horas, así que una
  aprobación tardía coloca una orden que se ejecuta contra la apertura del lunes
  (26,1% de no-llenado medido). No se corrigió porque acortarla reduciría aún
  más la ventana de aprobación; con dinero real hay que elegir a conciencia.

- **El sistema no tiene ventaja demostrada.** Dos operaciones reales, las dos
  perdedoras ($13.085 y $26.258). Y la capa de Claude —la apuesta del sistema—
  sigue sin medirse; los eventos `analisis_de_entrada` empezaron a acumular
  muestra el 27/09/2026.

---

## Panorama mecánico cada 30 minutos (28/09/2026)

Primer paso del plan de tres: **núcleo + panorama**. Los otros dos —llamar a
Claude solo en la transición a ≥3/5, y dejar que el camino mecánico genere
recomendaciones ejecutables— quedan pendientes y en ese orden.

### El hueco que tapa

La tarea de monitoreo corría cada 30 minutos desde hacía meses y casi nunca
decía nada. Con la cartera vacía salía por `"No hay posiciones abiertas."`; con
posiciones, por `"nada relevante cambió"`. **Solo hablaba cuando decidía gastar
en Claude.** Ahora calcula y envía una foto mecánica del universo entero sin
gastar un centavo: confluencia, precio, stop y target de ATR, tamaño en
acciones y en dólares, riesgo, y distancia porcentual a cada nivel.

### Por qué es gratis

Todo sale de piezas que ya existían y no cuestan: las velas diarias cacheadas 4
horas, el analizador técnico, el ATR, y el gestor de riesgo real con sus topes.
`tests/test_panorama_estrategia.py::test_no_llama_a_claude` lo fija: si algún
día el panorama gastara, la prueba se pone roja.

### Cuándo habla

Calcula siempre, envía solo si cambió algo **discreto**: calificar o dejar de
calificar, cambiar de tramo respecto al stop/target, entrar o salir de halt,
abrirse una posición, o que el riesgo empiece a bloquear. **El precio queda
fuera de esa comparación a propósito.** Incluirlo convertiría el aviso en 13
mensajes al día × 5 días = 65 por semana, y el modo en que esta función falla
no es quedarse corta de avisos: es que el usuario deje de leerlos.

Los tramos llevan histéresis (3% sobre un margen del 15%) y solo dificulta
**salir** del tramo en que se estaba, nunca entrar: un aviso tardío de "tu
posición está junto al stop" no sirve de nada.

### Dos limitaciones que el propio mensaje declara

- **La señal es diaria.** Entre apertura y cierre la confluencia apenas se
  mueve; lo que cambia cada media hora son las cifras dependientes del precio.
  Pasar a velas horarias para "refrescar la señal" **invalidaría el estudio
  walk-forward entero**, que se midió sobre velas diarias.
- **Los tamaños son un techo.** El panorama dimensiona con
  `factor_correlacion = 1.0`; el ciclo de entrada real calcula la correlación
  contra la cartera y puede recortar.

### Cambios de fondo que trajo

- `stop_and_target.atr_stop_multiple` y `atr_period` suben del simulador a
  `risk_config.yaml`. Vivían solo dentro de `ParametrosReplay`, así que
  producción no podía leer los números que la validación usó.
  `tests/test_panorama.py` compara las dos implementaciones sobre los mismos
  precios para que no se separen en silencio.
- `IBIntegration.consultar_mercado_varios`: `consultar_mercado` duerme el
  timeout **completo** siempre, no hasta que llegan los datos. En bucle, 16
  símbolos son 128 segundos de hilo bloqueado cada media hora, y el bucle de
  tareas es de un solo hilo — se habría comido dos pasadas de la tarea de
  seguridad, que corre cada minuto. La versión por lotes suscribe todo y duerme
  una vez.
- Un candidato **no tiene tramo**, y no es un olvido: sus niveles se calculan
  desde el precio de ahora, así que el avance vale siempre `1/(1+ratio)` —0,20
  con el ratio 4,0— para todos los símbolos y en todas las pasadas. Con un
  ratio de 6,0 daría 0,14 y el panorama etiquetaría "junto al stop" a cada
  compra posible.

### Lo que sigue pendiente

- **Libro sombra.** Las recomendaciones que caducan sin respuesta son datos que
  se pierden para siempre. Anotar qué habría hecho el camino mecánico y seguir
  el precio hasta stop o target daría la primera medición honesta hacia
  adelante, gratis, sin depender de que el usuario esté despierto.
- **Reparto de ranuras.** Con 16 símbolos y tope de 8, un camino mecánico sin
  regla de prioridad llenaría la cartera con lo primero que califique, no con
  lo mejor. Hoy eso lo resuelve Claude sin que nadie lo diseñara: rechaza el
  82%. El backtest corrió cada símbolo por separado y **sin tope**, así que el
  +4.490.705 no contempla el reparto.

---

## Consultas manuales a Claude por Telegram (29/09/2026)

Dos comandos nuevos, fuera de los ciclos de trading:

- **`/pregunta <texto>`** — duda general, sin símbolo y sin datos de mercado.
- **`/analiza SÍMBOLO`** — un símbolo que **no** está en el universo del bot.

### El riesgo que dominó el diseño no es el dinero

Una respuesta de Claude a una pregunta suelta **se parece** a una recomendación
del bot, pero se salta todas las puertas: sin confluencia, sin validación de
niveles, sin dimensionamiento, sin PDT, sin psicología, sin prevención de
apilamiento y sin bitácora de entrada. Y un símbolo fuera de
`symbols_config.yaml` el bot no puede operarlo ni con aprobación manual.

La protección es **estructural, no un aviso**: `consultar()` devuelve
`RespuestaConsulta`, que a diferencia de `RespuestaIA` no contiene ningún
`AnalisisIA`. Con texto no se puede armar una orden. Nada se escribe en el
estado, así que `/execute` no ve nada.

`/analiza` **rechaza los símbolos del universo** y manda a `/reanalizar`. Tener
dos caminos para lo mismo, uno con puertas y otro sin ellas, sería el peor
resultado posible del comando.

### El presupuesto: un solo contador, dos topes

El contador de gasto es uno y su estado **degrada el camino de trading** (95% =
solo Haiku, 100% = cero llamadas). El fallo concreto no era "se acaba el
dinero": era que una tarde de curiosidad empujara el contador y el ciclo del
lunes decidiera con Haiku **sin ningún error en el log**.

Por eso el gasto de una consulta se acumula en **los dos** contadores: el
global, porque el dinero es real, y un sub-contador propio que la corta antes de
que las entradas se queden sin cupo.

| límite | valor |
|---|---|
| sub-presupuesto mensual | $3,00 de los $15 |
| consultas por día | 10 |
| enfriamiento | 60 s |
| longitud de `/pregunta` | 500 caracteres |
| modelo | Haiku siempre, nunca Opus, sin escalamiento |
| `max_output_tokens` | 800 (contra 1500 del camino de trading) |
| reintentos | ninguno |

Con Haiku y 10 al día sale a ~$1 al mes. El modo `DEGRADADO` **no** bloquea las
consultas, y es deliberado: degradado significa "solo Haiku", que es lo que
usan siempre.

### Tres decisiones que no son cosméticas

1. **`/analiza` hace el trabajo gratis primero.** Descarga velas, corre los
   cinco indicadores, calcula ATR y niveles, busca noticias, y se lo pasa a
   Claude. Sin eso el modelo contestaría de memoria, y para un precio eso es
   **peor** que no contestar: su corte de entrenamiento hace que una cifra
   recordada suene igual de segura que un dato real. El prompt lo prohíbe
   explícitamente.
2. **Si Claude no contesta, los datos mecánicos se mandan igual.** Cupo agotado
   o API caída siguen dando precio, confluencia y niveles. Una respuesta
   degradada útil vale más que un "no hay presupuesto".
3. **El coste va en el propio mensaje** (`Costó $0.0038 · quedan $3.00 del cupo
   y 9 consulta(s) hoy`). Un presupuesto solo cambia comportamiento si se ve en
   el momento de gastarlo, no en un `/status` que nadie abre.

### Advertencia de parámetros prestados

Un símbolo fuera del universo no tiene configuración de indicadores propia, así
que usa los del símbolo declarado en
`manual_queries.reference_symbol_for_indicators` (NVDA). Para una acción con
otra volatilidad, un RSI y unas Bollinger calibradas para NVDA descolocan la
lectura, y el mensaje lo dice.

### Cambios de fondo

- `TipoEvento.CONSULTA_MANUAL`, con tipo **propio**. No reutiliza
  `ANALISIS_DE_ENTRADA` porque esa muestra existe para medir si Claude aporta
  sobre el filtro mecánico **en decisiones de entrada**; una pregunta sobre un
  símbolo que el bot no puede operar la contaminaría. Se registran también las
  consultas rechazadas: saber cuántas veces se topó con el límite es parte de
  saber si el límite está bien puesto.
- `crear_contrato`, `consultar_mercado` y `obtener_historico` aceptan
  `permitir_no_declarado`, con **`False` por defecto**. Todas las rutas que
  envían órdenes lo dejan como está y siguen exigiendo símbolo declarado; solo
  las consultas lo ponen en `True`, y esas no pueden producir ninguna orden. Un
  flag explícito hace imposible ensanchar el camino de ejecución por descuido.
- La puerta del presupuesto se comprueba **dentro** de `consultar()`, no en los
  comandos. Si cada comando tuviera que acordarse de pedirla, bastaría añadir
  uno nuevo y olvidarla para que el sub-presupuesto dejara de existir.

856 tests pasan. Verificado con mutación: quitar la acumulación en el
sub-contador, forzar Opus, aceptar símbolos del universo en `/analiza`, o
registrar como `analisis_de_entrada`, ponen rojas las pruebas que cubren cada
uno.

---

## ✅ CORREGIDO — el validador rechazaba niveles que cumplían la banda (30/09/2026)

Encontrado persiguiendo el ruido del panorama, y resultó ser bastante más grande
que el ruido.

### El síntoma

El panorama se envió en **10 de 13 pasadas** el 29/09/2026, su primer día
completo. El campo que oscilaba era `bloqueo`, y la puerta era
`NIVELES_INVALIDOS` — el panorama rechazaba **sus propios niveles**, de forma
intermitente, símbolo por símbolo.

### La causa: coma flotante en el borde de la banda

Los niveles mecánicos recortan el stop para que caiga **exactamente** en el
suelo del 1,5% o el techo del 8%. El validador reconstruye la distancia por otro
camino aritmético, `(precio - stop) / precio`, y en binario eso no devuelve el
mismo número:

```
(p * 0.015) / p  ->  0.014999999999999966   <  0.015   -> rechazado
(d * 4.0) / d    ->  3.999999999999988      <  4.0     -> rechazado
```

Medido sobre 200.000 precios: **49,5% fallaba el suelo del stop y 37,5% el
ratio**. Una moneda al aire por símbolo y por tick.

### No era solo del panorama

El prompt pide a Claude un ratio **mínimo de 4.0**, así que Claude apunta a 4.0
exacto. Con los niveles redondeados a centavos, el ratio reconstruido puede caer
bajo el umbral y la recomendación se rechazaba completa. El mensaje era absurdo y
nadie lo habría leído como un fallo:

> La relación riesgo/beneficio es 4.00, por debajo del mínimo exigido (4.00).

Cuántas entradas válidas se perdieron así desde que el ratio subió a 4.0 el
27/09 no se sabe; queda por mirar en la bitácora. **Mirado el 27/10/2026:
ninguna** (M-64).

### El arreglo

Tolerancia relativa de `1e-9` en las cuatro comparaciones de
`validar_niveles`, vía `por_debajo_del_minimo` y `por_encima_del_maximo`.

Va en el **validador** y no en el generador a propósito: cubre de un solo cambio
el panorama y el camino real de Claude, y mantiene intacta la equivalencia entre
`calcular_niveles_mecanicos` y el `calcular_niveles` del simulador, que es lo que
garantiza que el panorama enseñe la operación que midió el walk-forward.

**No afloja ningún límite:** 1e-9 relativo sobre un stop del 1,5% en una acción
de $200 son tres milmillonésimas de dólar. Lo que hace es dejar de rechazar
valores que **ya cumplen** el límite. Hay una prueba que se pone roja si alguien
sube la tolerancia a algo que sí rebaje la banda.

### Impacto medido

Sobre 200.000 combinaciones de precio y ATR realista:

| comparación | niveles aceptados |
|---|---|
| estricta (antes) | 48,3% |
| con tolerancia (ahora) | **100%** |

O sea: **el panorama estaba ocultando la mitad de sus candidatos**, no solo
haciendo ruido. Los registros del 29/09 muestran GOOGL, MSFT, XOM, DIS, CAT y
NVDA con `califica=si` y `bloqueo=niveles_invalidos` a la vez — eran compras
posibles que nunca se enseñaron como tales.

### La prueba que faltaba

`tests/test_niveles_en_la_frontera.py::test_ningun_nivel_generado_se_rechaza_a_si_mismo`
barre 8.000 combinaciones por generador y validador y exige **cero** rechazos.
Es la única prueba que habría cazado esto antes de producción: las que había
comprobaban que los niveles caían *dentro* de la banda, no que el validador los
aceptara después.

### Lo que sí funcionó

El suelo de cadencia frenó 7 envíos. Sin él, el día habría vuelto a ser de diez
mensajes mientras se diagnosticaba.

### Confirmado en producción el 01/10/2026

| medida | 29/09 (con el defecto) | 01/10 (corregido) |
|---|---|---|
| pasadas | 13 | 13 |
| cambios detectados | 10 | **5** |
| mensajes enviados | 10 | **3** |
| candidatos | `1` casi siempre | **2, 2, 2, 4, 5** |

El único `niveles_invalidos` que quedó en el log del 01/10 aparece **solo en el
lado izquierdo de las flechas**, en la primera pasada tras el reinicio: es el
estado guardado el 29/09 con el código viejo, limpiándose. Cero en estado nuevo.

Y los 5 cambios restantes eran **todos legítimos**: la limpieza del estado viejo
(una vez, por el despliegue), un cambio real de confluencia (CAT entra, GOOGL y
XOM salen) y la apertura de posiciones en MSFT y NVDA. Ni un artefacto.

En la bitácora **no hay ni un solo** `motivo_codigo == "niveles_invalidos"`, así
que el camino real de Claude nunca llegó a rechazar una recomendación por esto.
La preocupación de haber perdido entradas desde el 27/09 no se materializó —
matizando que con dos ciclos semanales y Claude rechazando el 82%, el validador
de niveles se ejecuta pocas veces.

Dato de rendimiento: la primera pasada del día tardó **30,6 s** con la caché
fría (16 peticiones históricas más la suscripción de datos). Bloquea el hilo
único de tareas ese tiempo, así que la tarea de seguridad de cada minuto se
retrasa. Aceptable, pero conviene vigilarlo si el universo crece.

## ✅ CORREGIDO — el suelo de cadencia retrasaba la apertura de posiciones (01/10/2026)

El suelo de 90 minutos se puso como red mientras se diagnosticaba el ruido. Con
la causa ya corregida, su único efecto medible fue **retrasar dos pasadas el
aviso de que se habían abierto posiciones en MSFT y NVDA** — el mensaje más
importante de la sesión.

La prueba está en el log: tres líneas `Panorama CAMBIÓ` idénticas con la misma
transición `posicion=no -> posicion=si`. Un envío actualiza el estado, así que si
la primera se hubiera enviado la segunda no habría detectado cambio alguno. Que
se repita demuestra que las dos primeras se frenaron.

La exención cubría las posiciones *junto al stop* y no contemplaba las que
*acaban de existir*.

Arreglo: el suelo baja a **45 minutos** y se añade una segunda exención para
cualquier cambio de cartera, abrir o cerrar.

45 y no 90 porque las pasadas van cada 30: un suelo de 45 frena exactamente el
segundo aviso de dos pasadas **consecutivas**, que es la firma del parpadeo, y
deja pasar cualquier cambio espaciado una hora o más.

Un símbolo sin clave previa no cuenta como cambio de cartera: en el primer
panorama todo sería "nuevo" y la exención perdería su significado.

## Libro sombra (01/10/2026)

Paso 3 del plan. Registra, sin ejecutar nada, qué habría hecho el camino
mecánico con cada señal: dónde habría puesto el límite, si se habría llenado, y
qué la habría cerrado. **Coste cero** — todo sale de velas que el panorama ya
descarga.

### Por qué existe

Las otras dos fuentes están sesgadas:

- **El backtest está contaminado.** El ratio 4.0 se eligió mirando los mismos
  datos con los que se midió.
- **La cuenta de papel solo registra lo que el usuario aprueba**, así que su
  resultado depende de si estaba despierto. La recomendación de NVDA del
  29/09/2026 caducó sin respuesta y nunca sabremos si habría funcionado.

El libro registra **todas** las señales, hacia adelante, sin que la
disponibilidad de nadie lo sesgue.

### La decisión de diseño que evita tener que elegir

Dos preguntas parecían exigir una elección previa, y las dos son asimétricas:

| pregunta | sin filtro | con filtro |
|---|---|---|
| ¿tope de 8 posiciones? | mide la ventaja de la regla | mide lo que el bot habría hecho |
| ¿llenado garantizado? | mide la señal | mide la entrada real |

Del registro **sin** filtrar se derivan las dos lecturas; del registro ya
filtrado no se recupera ninguna. Así que el libro guarda los **hechos crudos**
—señal, límite, si llenó, cuándo, a cuánto, qué la cerró— con P&L **bruto**, y
`scripts/reportar_libro_sombra.py` aplica costes y tope al leer.

### Los tres sesgos que había que evitar

1. **El llenado no se regala.** Medido: el 36,4% de las recomendaciones del lunes
   no se llenarían, porque la referencia es el cierre del viernes. El libro
   coloca el límite con el mismo margen del 0,6% que usa el ejecutor real —
   leyendo la **misma clave de la misma sección**, no una copia — y comprueba si
   el mínimo de la sesión lo alcanzó. Si no, queda `no_llenada` y **no se
   reintenta**: TIF=DAY, igual que el bot. Y la simetría: si la sesión abre bajo
   el límite, llena en la apertura, que es mejor precio.
2. **Las reglas de salida son las del estudio, reutilizadas.** `avanzar()` llama
   a `replay.resolver_salida` sin reimplementarlo. Si el libro resolviera por el
   precio que ve cada 30 minutos, sus números dejarían de ser comparables con el
   +4.490.705 y la medición perdería su referencia.
3. **Una operación sin resolver se queda abierta.** Contarla como cero sesgaría
   el total hacia la nada. Con R:B 4.0 el p90 es de 122 días, así que habrá
   muchas abiertas durante meses y eso es correcto.

### Decisiones de implementación

- **Una señal viva por símbolo.** Replica la prevención de apilamiento: sin ese
  límite, un símbolo que califica trece pasadas seguidas crearía trece
  operaciones idénticas y el libro mediría la cadencia del reloj en vez de la
  estrategia.
- **Se actualiza en cada pasada del panorama**, no solo cuando el panorama se
  envía. El envío depende de que algo cambie y de un suelo de cadencia, y atar
  la medición a eso dejaría huecos justo en las sesiones tranquilas.
- **Archivo propio**, `state/libro_sombra.json`, con escritura atómica. No es una
  clave dentro de `trading_state.json` porque ese es el estado del que depende el
  bot para proteger posiciones, y esto es medición: un libro corrupto no debe
  poder bloquear una orden. Un archivo ilegible devuelve lista vacía y lo
  registra; una fila ilegible se descarta sola sin tirar meses de muestra.
- **Un fallo del libro no deja al usuario sin panorama.** Se captura, se registra
  y se sigue.
- **Plazo de 250 sesiones** y no 60, porque el estudio midió un p90 de 122 días y
  un máximo de 615. Un plazo corto cerraría por tiempo justo las operaciones que
  el estudio dejó correr.

### El reporte avisa de su propia insuficiencia

Con menos de 30 operaciones cerradas, el script imprime que las cifras no
distinguen una ventaja real del azar y que no se tome ninguna decisión con ellas.
El estudio usó 1.298 operaciones. Con 16 símbolos y una señal viva por símbolo,
juntar muestra suficiente llevará meses — y ese es exactamente el motivo de
haberlo arrancado ya.

918 tests pasan. Verificado con mutación: quitar el límite de una señal por
símbolo, mover la actualización dentro de la rama que envía, desactivar el
llenado en la apertura, reintentar una orden no llenada, o asumir el nivel exacto
del stop en un hueco, ponen roja la prueba que cubre cada uno.

## ✅ CORREGIDO — el libro sombra heredaba el sesgo que existe para eliminar (02/10/2026)

Encontrado el **primer día** de medición, mirando por qué MSFT y NVDA no
generaban señales sombra.

### La causa

El libro leía de `Panorama.candidatos`, y `FilaPanorama.es_candidato` exige
`not hay_posicion`, que viene de la cuenta **real** de IB.

Esa posición existe porque el usuario la aprobó. Así que el libro heredaba
exactamente el sesgo que su propio docstring dice eliminar: *"registra todas las
señales, hacia adelante, sin que la disponibilidad de nadie lo sesgue"*.

### Por qué era grave

**Compone.** Cada entrada aprobada silenciaba otro símbolo, y con R:B 4.0 el p90
de sostenimiento es de 122 días. Con el tiempo el libro habría medido solo los
símbolos que el usuario **no** operó — un sesgo de selección invertido, peor que
no medir. Al encontrarlo eran 2 de 16 símbolos; en un mes podrían haber sido 6.

### El arreglo

`EvaluacionMecanica`, calculada para **todos** los símbolos antes de ramificar
por posición, y guardada en `FilaPanorama.mecanica`. El libro lee de ahí; el
mensaje de Telegram sigue enseñando lo de siempre.

El dimensionamiento de esa evaluación se pide con las posiciones **vacías**, así
que salta el apilamiento y el tope de 8 — coherente con que el libro registre el
superconjunto. El único estado que decide qué entra es el **del propio libro**:
una operación viva por símbolo.

`mecanica` **no** entra en la clave de cambio del panorama. Si entrara, el
panorama volvería a parpadear cuando una puerta de riesgo oscilara en un símbolo
que ni se está enseñando. Hay una prueba que lo fija.

### Acoplamiento que queda, a sabiendas

Los frenos por pérdida diaria, pérdida mensual y *drawdown* siguen mirando la
cuenta real: viven dentro de `calcular_tamano_posicion` y no se pasan por
parámetro. Si alguno se activa, el libro deja de registrar.

Se acepta porque son **globales y visibles** —paran todo el bot, no un símbolo—
al contrario que el apilamiento, que silenciaba símbolos sueltos durante meses
sin que nada lo dijera.

### Quinta aparición del mismo patrón

Documentación que se separa en silencio de lo que gobierna. Esta vez en código
escrito 24 horas antes, con el docstring prometiendo lo contrario de lo que hacía
el código. La lección se mantiene: **la prueba tiene que atar el documento al
código**, no describirlo.

921 tests pasan. Verificado con mutación: volver a leer de `panorama.candidatos`,
o meter la evaluación mecánica en la huella, ponen rojas las pruebas que cubren
cada uno.

## ✅ CORREGIDO — el llenado se decidía sobre la vela del día en curso (02/10/2026)

Encontrado **antes** de que mordiera, pensando en cómo resolverían el lunes las
tres señales nacidas el viernes.

### La causa

`reqHistoricalData` devuelve la vela del día en curso **incompleta**: apertura
puesta, máximo y mínimo todavía creciendo. `avanzar` buscaba la primera vela
posterior a la señal y decidía el llenado ahí, así que el lunes a las 09:30 las
tres señales del viernes se habrían juzgado contra **un minuto de sesión**.

Si la apertura quedaba sobre el límite y el mínimo aún no había bajado, se
marcaban `no_llenada` — y ese veredicto es **permanente**. Una operación que
habría llenado tres horas después quedaba descartada para siempre.

### El arreglo

`avanzar` recibe `fecha_mercado_actual` y solo decide el llenado sobre sesiones
**cerradas**.

**Asimetría deliberada:** la resolución de stop y target **sí** usa la vela de
hoy. Un nivel tocado ya está tocado, y uno que todavía no se toca lo recoge la
pasada siguiente. Lo que no se puede deshacer es declarar que una orden no
llenó.

### Por qué el guardia es correcto aunque IB no devolviera la vela parcial

El riesgo es asimétrico. Con el guardia y sin vela parcial, se pierde un día de
retraso en el veredicto, que no afecta a nada. Sin el guardia y con vela
parcial, los veredictos son falsos y permanentes. La decisión no depende de
confirmar el comportamiento de IB.

### El hueco de prueba que apareció al verificar

La primera mutación —quitar el filtro dentro de `avanzar`— se cazó. La segunda
—que la **estrategia** no pasara la fecha— dejó las 16 pruebas del enganche en
verde: `avanzar` sabía protegerse y nadie comprobaba que se le dijera qué día
era. Añadida `TestLaEstrategiaPasaLaFechaDeHoy`, que sí la caza.

Es el mismo patrón que ya apareció con el panorama: la lógica correcta y el
cableado sin probar.

926 tests pasan.

## Qué del libro sombra es comparable con el estudio (02/10/2026)

Corrección de una sobreafirmación mía en `scripts/reportar_libro_sombra.py`, que
decía: *"si el libro converge hacia esas proporciones, la regla se sostiene"*.
Falso para la mitad de las cifras, y habría llevado a una conclusión errónea en
dos meses.

Los dos **modelos de entrada** son distintos:

| | estudio (`replay.repetir_senales`) | libro sombra |
|---|---|---|
| entrada | **siempre**, a la apertura de la vela siguiente más deslizamiento | **orden límite** que puede no llenarse |
| convención | `indice_entrada = indice + 1` | igual: la sesión siguiente a la señal |
| salida | `resolver_salida` | **el mismo**, reutilizado literal |

La convención de entrar en la vela siguiente coincide, y es correcta: juzgar el
llenado contra la vela de la propia señal usaría un mínimo que pudo ocurrir
**antes** de que la señal existiera, que es sesgo de anticipación. Evitarlo pesa
más que capturar llenados del mismo día.

Pero el estudio **se regala la entrada** y el libro no, así que:

**NO comparable:** el P&L total ni el número de operaciones. El libro descarta
entradas que el estudio tomaba —el 36,4% medido— por buena que sea la regla.

**Sí comparable**, porque las reglas de salida son literalmente las mismas:

- el reparto de cierres entre stop, target y plazo;
- la tasa de acierto **entre las resueltas** (24,6% de referencia);
- la mediana y el p90 de sostenimiento (23 y 122 sesiones);
- el resultado por unidad de **riesgo asumido**, que normaliza el tamaño.

**Lo que el libro mide y el estudio no podía:** la tasa de llenado real, y con
`--tope`, cuántas señales se quedan sin sitio.

El reporte lo imprime en pantalla, no solo en el docstring: una advertencia que
solo vive en el código no protege a quien lee la salida.

## El sobre de dolor de la estrategia (03/10/2026)

Medido con `scripts/medir_dolor_esperado.py` sobre 24 símbolos y 10 años, con la
configuración de producción y el escenario de coste diferido, que es el de esta
cuenta.

**La medición se valida contra el estudio**: 25,2% de acierto y 1.342
operaciones, frente al 24,6% y 1.298 del walk-forward citado en
`min_risk_reward_ratio`.

| cifra | valor |
|---|---|
| tasa de acierto | 25,2% — 3 de cada 4 pierden |
| racha perdedora p50 | 2 |
| racha perdedora **p95** | **18** |
| racha perdedora máxima | **64** |
| caída máxima | 31,8% ($591.397 sobre $1M) |
| sequía sin máximo nuevo | **1.632 días (4,5 años)** |

### El hallazgo: toda la cola viene de la correlación

| racha | periodo | días | perdido |
|---|---|---|---|
| **64** | abr–oct **2022** | 169 | −$362.788 |
| **45** | feb–may **2018** | 92 | −$253.193 |
| **39** | feb–may **2020** (COVID) | 83 | −$247.014 |

Las tres son caídas de mercado amplias. Y el contraste que lo prueba: la racha
máxima **por símbolo** es 15, la de **cartera** es 64. Esa diferencia es toda
correlación — ocho posiciones largas en una caída general son UNA apuesta.

El reductor por correlación actual mira pares de símbolos con umbral 0,70. No
mira si el mercado entero cae.

**Esto reordena la lista de mejoras.** El filtro de régimen de mercado estaba en
el puesto cuarto y los datos lo ponen primero: el 100% de las rachas
catastróficas vienen de ahí. Con la matiz de que elegir un filtro de régimen
mirando estos mismos datos sería sobreajuste — el diagnóstico está medido, la
cura habría que validarla aparte.

### Por qué estas cifras y no el P&L

Con 25% de acierto las rachas largas son el comportamiento **normal** del
sistema. El riesgo real no es técnico: es apagar el bot después de siete
pérdidas que estaban dentro de lo esperado, justo antes de la que las paga. Un
sistema que sabe decir "estás dentro del sobre" cambia más la conducta bajo
estrés que cualquier indicador nuevo.

### La primera versión de la medición era falsa

Daba +$854.680 con otras cifras de dolor porque confiaba en los **defectos** de
`ParametrosReplay` en vez de leer lo que gobierna: `maximo_velas_en_posicion=60`
cuando el estudio midió sin tope de plazo —y con p90 de 122 días eso cierra por
tiempo justo a los ganadores— y `riesgo_por_operacion=0.02` cuando producción
está en 0,005. Más una caída calculada contra el pico del acumulado en vez de
contra la equidad, que daba un 121,3% imposible.

Ahora el script declara **cada** parámetro explícitamente, también los que
coinciden con el defecto, y el comentario dice por qué. Sexta aparición del
patrón recurrente del proyecto.

## Qué decidió Claude, con 24 análisis reales (03/10/2026)

| confluencia | COMPRAR | ESPERAR | MANTENER |
|---|---|---|---|
| 0–2 de 5 | **0** | 13 | 0 |
| 3 de 5 | 1 | 5 | 0 |
| 4 de 5 | **3** | 0 | 2 |

**La Opción 3 queda respaldada.** Sumando los 32 análisis medidos el 27/09, van
**45 observaciones por debajo de 3/5 con cero compras**. Filtrar antes de llamar
habría ahorrado el 54% de las llamadas de este lote sin perder ninguna compra.

**Y una hipótesis que el cruce tiene que resolver:** el veredicto de Claude
parece una **función de la confluencia**, no del juicio sobre noticias. Siempre
ESPERAR por debajo de 3, rechaza 5 de 6 en el 3, acepta 3 de 3 en el 4. Si se
sostiene, está aplicando el umbral 4/5 que el walk-forward rechazó en 28 de 28
elecciones de pliegue frente al 3/5 — pagando Opus por aplicar el peor de los
dos. Con n=24 y tres observaciones en el 4/5, es una hipótesis.

`scripts/cruzar_veredicto_vs_resultado.py` está escrito y probado para
contestarla. Necesita ~30 veredictos resueltos por grupo y las velas en el
droplet; ninguna de las dos se cumple todavía.

## Universo a 8 símbolos, uno por sector (05/10/2026)

Resuelve el reparto de ranuras, que era varianza no medida en el centro del
sistema. Con 16 símbolos y tope de 8, quién entraba lo decidía el **orden de
llegada**, y el backtest nunca se enfrentó a eso porque corrió cada símbolo por
separado y sin tope. Medido y documentado en `max_concurrent_positions`: el tope
rechazaba el **60%** de las señales.

| sector | símbolo | por qué este |
|---|---|---|
| Semiconductores | NVDA | posición real abierta |
| Software | MSFT | posición real abierta |
| Industrial | CAT | señal sombra viva |
| Energía | XOM | señal sombra viva |
| Salud | UNH | 2,5× más líquido que JNJ |
| Medios | DIS | 3,1× más líquido que TTWO |
| Consumo | KO | correlación **−0,04** contra el resto; NKE 0,17 |
| Financiero | JPM | empate con BAC en liquidez y correlación; gana por comisión, 6× menos a igual riesgo en dólares |

**Ninguno elegido por rendimiento pasado**, que habría sido el sobreajuste que
este mismo documento advierte en otras entradas. Los criterios son posición
existente, muestra ya acumulada, liquidez y correlación.

**Los 8 no tienen ni un par sobre el umbral de 0,70.** El reductor por
correlación no se dispara nunca. Con 2 por sector se disparaba constantemente,
que era la razón original de la regla de máximo 2.

Ataca de paso la correlación que el 03/10 medimos como causa del 100% de las
rachas catastróficas: racha máxima por símbolo 15, de cartera 64.

**Se deshabilitan, no se borran.** `symbol_config` tiene que seguir
resolviéndolos: el libro sombra lo llama para avanzar operaciones vivas, y un
símbolo borrado con una operación huérfana pararía la medición entera.

### Lo que esto costó

La muestra que el libro sombra acumula se reduce a la mitad. Aceptado a
sabiendas: el camino rápido a la pregunta de Claude no es el libro sino
`scripts/cruzar_veredicto_vs_resultado.py`, que calcula el contrafactual desde
las velas y no depende del tamaño del universo.

## ✅ CORREGIDO — cuatro defectos que destapó reducir el universo (05/10/2026)

Ninguno se buscaba. Los cuatro borraban información en silencio.

### 1. El libro sombra no podía resolver sus operaciones largas

`duracion: "6 M"` son ~126 velas diarias y `max_holding_sessions` son 250. Una
operación de más de 126 sesiones pierde su vela de entrada de la ventana y
**queda abierta para siempre**.

Con p90 de 122 sesiones eso dejaría sin resolver ~10% de las operaciones — y con
ratio 4:1 las largas son desproporcionadamente las **GANADORAS**, porque llegar
al target tarda más que saltar el stop. Un sesgo que subestima la estrategia
justo en lo que más importa, y que habría empezado a morder en cuatro meses.

Arreglo: `libro_sombra.history_duration: "2 Y"` (~504 velas), pedida solo por el
libro. Cuesta una petición histórica más por símbolo cada 4 horas.

### 2. Deshabilitar un símbolo pararía el libro entero

El libro avanza desde **su propia** lista, no desde el panorama, llamando a
`_obtener_historico` → `symbol_config`, que **lanza** si el símbolo no está
declarado. `main` captura la excepción, así que el bot sobrevive, pero el libro
deja de avanzar TODAS sus operaciones mientras exista una huérfana.

Arreglo: `permitir_no_declarado` en `_obtener_historico`, por omisión `False`.
Deshabilitar en vez de borrar evita que el caso se dispare, así que este arreglo
queda como red de seguridad.

### 3. Una posición manual en símbolo deshabilitado se volvía invisible

`obtener_posiciones_manuales` iteraba `simbolos_habilitados()`. El comando que
las declara existe **justo** para contarle al bot un riesgo que no puede ver, y
el comentario de `max_concurrent_positions` lo dice: contando las manuales,
porque TTWO en el broker secundario consume riesgo real aunque el bot no la ejecute.

Con TTWO deshabilitado y la posición invisible, el tope dejaría de contarla y el
bot podría abrir ocho creyendo que son ocho cuando son nueve. Arreglado con
`TradingStateStore.todas_las_posiciones_manuales()`.

### 4. Una posición real de IB en símbolo deshabilitado quedaba sin monitoreo

`evaluar_todas` también filtraba por habilitados: sin P&L, sin detección de halt
y sin reconstrucción de bracket perdido. El bracket GTC en IB sobrevive —para eso
es GTC— pero el bot dejaba de verla.

Ahora recorre la **unión** de los habilitados y los que tienen posición de
verdad. Son dos preguntas distintas: si el bot puede ABRIR ahí, y si tiene algo
ABIERTO ahí. Lo segundo no depende del universo de trading.

932 tests pasan. Los cuatro verificados con mutación.

## El sobre de dolor, en el reporte semanal (05/10/2026)

Punto 2 de la lista. Las cifras medidas el 03/10 ahora se comparan contra el
dolor **actual** de la cuenta, en el reporte semanal.

### Por qué compara y no solo informa

Imprimir números fijos no habría servido. Lo que cambia la conducta es saber si
*esto* que está pasando ahora es normal:

```
⚪ racha actual: 7 pérdidas seguidas — rutinario: pasa constantemente
   medido: mediana 2, p95 18, máximo 64
   acierto: 42% en 12 operaciones · medido 25%
   sin máximo nuevo: 8 días · la sequía más larga medida fue de 1632 días (4,5 años)
```

Con 25% de acierto, el modo en que este sistema falla no es técnico: es apagar
el bot después de siete pérdidas que estaban dentro de lo esperado, justo antes
de la operación que las paga.

### Cuatro veredictos, y solo uno alarma

| racha | veredicto | |
|---|---|---|
| ≤ 2 (p50) | normal | 🟢 |
| 3–18 (p95) | rutinario: pasa constantemente | ⚪ |
| 19–64 | infrecuente, pero medido en 10 años | 🟠 |
| **> 64** | **peor que nada medido. Esto sí pide mirar** | 🔴 |

Que solo el último alarme es deliberado: si todo alarma, nada alarma. Hay una
prueba que fija que siete pérdidas se etiquetan como rutinarias — si el mensaje
alarmara ahí, haría el daño que viene a evitar.

### Honestidad sobre lo que la referencia es

Las 1.342 operaciones de referencia corrieron sin tope de posiciones y con la
entrada regalada; esta cuenta opera 8 símbolos con tope y aprobación manual. Son
poblaciones distintas, así que el mensaje dice **"orden de magnitud de lo
normal, no pronóstico de esta cuenta"**. Es la misma sobreafirmación que hubo
que corregir en el reporte del libro sombra, evitada de antemano esta vez.

Y por debajo de 10 operaciones cerradas no hay veredicto. Con las 2 que tiene la
cuenta hoy, el bloque da el contexto sin pretender diagnosticar:

```
2 operación(es) cerrada(s); hacen falta 10 para comparar.
De referencia: el estudio midió 25% de acierto, rachas de hasta 64 pérdidas
seguidas y 4,5 años sin un máximo nuevo de equidad. Con ratio 4:1 eso es
NORMAL, no avería.
```

### Detalles de implementación

- **La racha se calcula sobre el historial completo**, no sobre la semana. Una
  racha perdedora no se reinicia los lunes, y medirla por semana la partiría
  justo cuando empieza a doler.
- **Aparta las mismas operaciones que el win rate** reutilizando el filtro de
  `calcular_metricas`. Si la racha contara operaciones que el win rate no
  cuenta, las dos cifras del mismo reporte hablarían de poblaciones distintas.
- **Las cifras viven en `risk_config.yaml`**, no en el código: al cambiar el
  ratio dejan de aplicar, porque la tasa de acierto es consecuencia aritmética
  suya y de la tasa salen las rachas. Hay una prueba que exige que cada clave
  exista.
- **Un fallo del sobre no tumba el reporte.** Es informativo; el usuario
  necesita el resto más que esta sección.

951 tests pasan.

## No preguntar por entradas que el sistema no tomaría (05/10/2026)

Punto 6 de la lista, la Opción 3 del plan original. El ciclo de entrada llamaba
a Claude **siempre**, también con 0 de 5 indicadores alcistas — el docstring del
filtro lo decía: *"un ciclo de entrada siempre justifica una llamada"*.

Pero el sistema aplica su propio umbral **por encima** del criterio del modelo:
un COMPRAR por debajo del umbral se descarta igual en
`_construir_nueva_entrada`. La llamada no podía cambiar el resultado, solo
costaba.

**Medido: 45 análisis por debajo del umbral, CERO compras.** 32 en los logs del
27/09/2026 y 13 más en la bitácora del 03/10. Ni una excepción.

### El dinero no es la razón, y conviene no engañarse

| | |
|---|---|
| llamadas ahorradas | 7,8 de 16 por semana (**49%**) |
| ahorro | **$1,76 al mes** |
| presupuesto | $15, de los que hoy se usan $0,64 |

Ahorrar $1,76 sobre $14 sin usar no cambia nada. Las razones reales son que **no
preguntar algo cuya respuesta se descarta es simplemente correcto**, y que el
ciclo termina antes. Como el ahorro no importa, no hay motivo para apretarlo a
costa de otra cosa.

### La exención que no se puede romper

**Con posición abierta se llama siempre**, incluso con confluencia cero. Ahí el
análisis es de tipo "mantener o ajustar", y una confluencia baja en algo que ya
tienes es justo cuando más vale el criterio de Claude: la pregunta no es si
entrar, es si seguir dentro. Cerrar la puerta ahí le quitaría al usuario el
análisis de la única posición con dinero dentro.

### La muestra de control, que es la parte importante

Las 45 observaciones que justifican este filtro **existen porque se llamaba**.
Al cerrar la puerta se corta la fuente de datos que prueba que la puerta es
segura: si cambiara el modelo, el prompt o el comportamiento del mercado, nunca
nos enteraríamos y el filtro se volvería **autojustificante**.

Así que **1 de cada 5** análisis por debajo del umbral se llama igual, y su
veredicto queda en la bitácora. Son ~1,7 llamadas por semana, $0,40 al mes, y
unos 90 veredictos al año.

5 y no 10 justamente porque el ahorro no importa: el doble de evidencia por
$0,20 más sobre un presupuesto con $14 libres. **Preservar la evidencia vale más
que el ahorro que la pagaría.**

El muestreo es **determinista** —hash de símbolo y fecha de mercado— no
aleatorio: reproducible, sin estado que guardar, fijable en un test, y dos
pasadas del mismo ciclo no pueden decidir distinto sin motivo.

### El ahorro deja rastro

El análisis saltado **sigue escribiéndose** en la bitácora con
`veredicto_ia: "sin_llamada"` y `hubo_llamada_ia: false`. Un ahorro que no deja
rastro es indistinguible de un bot que dejó de analizar. Y la distinción entre
*"no le pregunté"* y *"preguntó y dijo esperar"* es la que sostiene toda la
medición de la capa de Claude.

964 tests pasan. Verificado con mutación: no cerrar la puerta, ignorar la
posición abierta, o matar la muestra de control, ponen rojas las pruebas que
cubren cada uno.

## Calibración del deslizamiento contra el supuesto del estudio (05/10/2026)

Punto 5 de la lista. El deslizamiento **ya se medía** y se separaba por calidad
del dato — lo que faltaba era **compararlo**. Un dato en el informe que no se
compara con nada no significa nada.

El `+4.490.705` de la validación walk-forward depende de un supuesto de coste:
**0,6% de deslizamiento** en el escenario diferido, que es el que vive esta
cuenta. Si el real es mayor, ese número es optimista y la referencia que sostiene
todo lo demás se encoge.

Ahora el informe semanal lo dice:

```
⚠️ Deslizamiento: +1.200% en 12 entradas · el estudio asumió 0.600%,
   así que el real lo EXCEDE en un 100%. El +4.490.705 de la validación
   es optimista en esa medida.
```

### La trampa de unidades

La bitácora guarda `slippage_pct` en **porcentaje** —`order_executor` lo
multiplica por 100— y la configuración usa **fracciones**, como el resto de sus
porcentajes. Dos unidades para la misma cantidad es de lo que se equivoca en
silencio: sin la conversión, un deslizamiento real de 0,350% se compararía contra
0,006 y el informe diría que excede el supuesto 58 veces.

La conversión ocurre en **un único sitio** y hay dos tests que la fijan. Uno de
ellos verifica que el valor de configuración esté en fracción: con `0.6` en vez
de `0.006`, el supuesto serían 60% y el aviso nunca saltaría.

### Dos cosas que comparten el valor 0,6% y no son lo mismo

- `entry_limit_slippage_delayed_pct` es una **decisión**: dónde se coloca el
  límite de entrada.
- `deslizamiento_supuesto_pct` es un **resultado esperado**: lo que el estudio
  asumió que costaría ejecutar.

Coinciden porque el estudio modeló el margen del límite como proxy del
deslizamiento. Separarlos en la configuración evita que cambiar uno mueva el otro
sin que nadie lo decida.

### Y una corrección de redacción

La primera versión decía *"el estudio asumió 0.600%, un 100% menos"*. Ambiguo:
se lee como que el supuesto es el 100% del real, que es otra cifra. En una línea
cuyo trabajo entero es ser clara, la ambigüedad la inutiliza. Ahora dice **"el
real lo EXCEDE en un 100%"**.

### Con muestra corta no compara

Con 2 entradas la media es ruido: una sola ejecución mala la duplicaría. Por
debajo de 10 el informe da la cifra y dice que falta muestra, sin veredicto.

973 tests pasan. Verificado con mutación: olvidar la conversión de unidades pone
rojas 5 pruebas, y comparar con muestra insuficiente pone roja la suya.

## ⚠️ Los datos del estudio se perdieron (05/10/2026)

Las velas de 24 símbolos y 10 años, y la confluencia precalculada, vivían en
`%TEMP%\claude\historico2` y `.../confluencia`. **Windows limpió el temporal** y
ya no están.

**No se perdió** ninguna conclusión: el sobre de dolor, las rachas y el win rate
están en este documento y en `risk_config.yaml`.

**Sí se perdió** la capacidad de re-derivarlos o extenderlos. Queda bloqueado:

- El análisis de sensibilidad del deslizamiento (cuánto se mueve el P&L por
  punto básico), que era la mitad cuantitativa del punto 5.
- `scripts/cruzar_veredicto_vs_resultado.py`, que necesita velas para el
  contrafactual.

**Lección:** los insumos de una medición no pueden vivir en un directorio que el
sistema limpia. Al volver a descargarlos hay que ponerlos en una ruta durable y
fuera del repositorio (son ~24 MB de CSV). Se descargan con
`scripts/descargar_historico.py` — 24 peticiones históricas, dentro del límite
de IB de 60 cada 10 minutos.

## Sensibilidad al deslizamiento, y la corrección que obligó (05/10/2026)

Medido con `scripts/medir_sensibilidad_deslizamiento.py` sobre 24 símbolos y 10
años, configuración de producción.

| deslizamiento | oper | acierto | P&L | por riesgo |
|---|---|---|---|---|
| 5 pb | 1.223 | 28,6% | +2.371.271 | +0,39R |
| 30 pb | 1.288 | 26,9% | +1.733.880 | +0,27R |
| **60 pb — el tope** | 1.348 | 25,1% | **+846.558** | **+0,13R** |
| 90 pb | 1.415 | 23,0% | −284.825 | −0,04R |
| 120 pb | 1.486 | 21,5% | −1.343.000 | −0,18R |
| 250 pb | 2.147 | 12,6% | −11.082.394 | −1,03R |

**Punto de equilibrio: 80 puntos básicos.** Cada punto básico de más cuesta
$36.493, el 4,31% del resultado.

### El mecanismo

Al subir el deslizamiento las operaciones **aumentan** (1.223 → 2.147) y el
acierto **se hunde** (28,6% → 12,6%). No es casualidad: un deslizamiento mayor
eleva el precio de entrada, lo que aleja el target y acerca el stop. Los stops
saltan antes, las operaciones cierran más rápido y el símbolo queda libre para
otra señal. Más operaciones, peores todas.

### La lectura precipitada, y la correcta

**Lo que escribí primero:** que esto reabre la decisión de comprar datos en vivo
y que el deslizamiento "podría ser la ventaja entera". **Falso, y lo retiro.**

El bot entra con una orden **límite** en `precio_referencia × (1 + margen)`
(`order_executor.py:822`), y una límite se ejecuta a su precio **o mejor**. El
deslizamiento realizado está **acotado por construcción** a 60 puntos básicos,
y el equilibrio está en 80. El deslizamiento **por sí solo no puede** llevar la
estrategia a pérdidas.

Que `entry_limit_slippage_delayed_pct` y el supuesto del estudio valgan los dos
0,6% no era coincidencia: el margen del límite **es** el tope del deslizamiento.

### Dónde está entonces el coste del dato diferido

En las entradas que **no se llenan**. Si el precio corre más que el margen
durante los ~15 minutos de retraso, la orden TIF=DAY expira. Medido: le pasa al
**36,4%** de las recomendaciones del lunes.

Y eso es adverso por naturaleza: se llena cuando el precio se quedó quieto o
bajó durante el retraso, y se falla cuando corrió. Para una estrategia de
confluencia, fallar justo los arranques rápidos podría ser fallar los
ganadores — **hipótesis que el libro sombra ya está midiendo**, porque modela el
límite y registra `no_llenada` aparte.

### Lo que cambió en el informe

La calibración que se escribió horas antes preguntaba *"¿el deslizamiento real
supera el supuesto?"*, una pregunta cuya respuesta estaba garantizada. Ahora
hace otras tres:

1. **Avisa si supera el tope**, marcándolo como **defecto** y no como condición
   de mercado: con una límite es imposible, así que sería una orden a mercado
   colada, un fill parcial mal promediado o una referencia equivocada.
2. **Dice dónde dentro del rango se llena.** Pegado al tope significa que el
   precio corre durante el retraso del dato — síntoma visible del diferido sin
   necesidad de comprar datos en vivo para comprobarlo.
3. **Apunta al coste real**, que está en los no-llenados y lo mide el libro
   sombra. Sin esa línea, un deslizamiento holgado se leería como "la ejecución
   va bien" cuando el problema está en otro sitio.

El punto de equilibrio queda en `dolor_esperado.deslizamiento_equilibrio_pct`,
con un test que exige que esté **por encima** del tope del límite: si alguien
subiera el margen por encima del equilibrio, el deslizamiento pasaría de estar
acotado a decidir si se gana dinero.

978 tests pasan.


---

## El presupuesto de riesgo no se respetaba, y lo encontró una sola operación (09-12/10/2026)

**Lo vigente está en `CLAUDE.md` §6, "EL PRESUPUESTO DE RIESGO ES UN TECHO".**
Esto es cómo apareció.

### Lo que lo delató

Nueve días de simulaciones sobre diez años de datos no lo encontraron. Lo
encontró **la primera operación cerrada del libro sombra**, porque dos cifras no
cuadraban: el target no salía del precio pagado. Al tirar de ahí apareció que el
tamaño se calculaba con una distancia y la pérdida ocurría con otra.

### El mecanismo

El stop se fija cuando nace la recomendación, desde el precio de **referencia**
(`trade_controller.py` pasa `stop_loss=recomendacion.stop_loss`), y el tamaño se
calculaba con esa distancia. Pero la entrada es una orden límite que puede
llenarse **más arriba**. La pérdida ocurre entonces con una distancia mayor que
la que dimensionó la posición.

    exceso sobre el presupuesto = deslizamiento de entrada / distancia del stop

### El caso real

CAT, señal del 02/10 a 839,91, stop 794,71 (distancia 45,20), llenado a 843,17.

| | |
|---|---|
| presupuestado | 107 × 45,20 = **$4.836** |
| perdido | 107 × 48,46 = **$5.185** |
| exceso | **7,2%**, que es exactamente 3,26 / 45,20 |

**El peor caso importa más que el caso real:** margen del límite 0,6% del precio
contra distancia mínima del stop 1,5% da **40% por encima**. Un `risk_per_trade`
de 0,5% se convierte en 0,7% sin que nada lo avise.

### Las tres salidas, y por qué se eligió la que se eligió

1. **Recortar el tamaño** — elegida. Dimensionar desde el peor llenado posible.
2. **Recalcular el stop desde el llenado** — respeta el riesgo, pero cambia un
   nivel que el usuario ya aprobó y lo deja más cerca del precio, así que salta
   más fácil y el reparto de cierres cambia.
3. **Aceptarlo y documentarlo** — dejaba un presupuesto de riesgo que no se
   respeta.

### La verificación en producción (13/10/2026)

Dos operaciones reales nacidas con el techo puesto, con precios y distancias
distintas, convergiendo en el mismo presupuesto:

| | XOM | DIS |
|---|---|---|
| referencia | 173,60 | 109,74 |
| stop | 166,5609 | 105,5955 |
| cantidad | 606 | 1.020 |
| riesgo real | $4.896,91 | $4.898,99 |
| recorte contra la regla vieja | 12,9% | 13,7% |

Las dos cuentas implican el mismo presupuesto —entre $4.899 y $4.904— y un
patrimonio de ~$980.000 con `risk_per_trade` al 0,5%. Dos símbolos distintos
convergiendo en la misma cifra es la propiedad funcionando, no una coincidencia.

Y `precio_limite` coincidió con `referencia × 1,006` **hasta el último decimal**:
el margen que dimensiona y el que coloca la orden salen de la misma clave.

---

## El estudio medía otra regla de salida, y los dólares SUBIERON al arreglarlo (13/10/2026)

**Lo vigente está en `CLAUDE.md` §6, dentro de la misma entrada del techo.**
Esto es la sorpresa y su mecanismo.

`replay.py` calculaba los niveles sobre el precio **realmente pagado** y
dimensionaba con esa misma distancia, así que su riesgo por operación era
exactamente el presupuesto, siempre. Producción dejó de hacer eso el 12/10.

Se predijo que los dólares del estudio **bajarían un 10-28%**, porque el tamaño
baja eso. Lo medido, escenario diferido con R:B 4.0:

| | publicado | remedido |
|---|---|---|
| producción fija | +863.260 | **+948.560** |
| operaciones | ~1.127-1.298 | **874** |
| acierto | 24,6% | **31,4%** |

**Menos operaciones, más acierto, más dinero.** La predicción falló, y el
mecanismo explica por qué: **el stop ya no se mueve con el llenado.** Antes salía
del precio pagado, así que quedaba siempre a la misma distancia relativa de la
entrada. Ahora sale de la referencia y el llenado está por ENCIMA de ella, así
que el stop queda más lejos en porcentaje y **se toca menos**. De ahí el acierto
más alto; y como las posiciones viven más, cada símbolo pasa más tiempo ocupado
y nacen menos entradas.

**Conclusión que sobrevive a la sorpresa:** el estudio anterior **subestimaba el
acierto y sobrestimaba el número de operaciones**, no solo el tamaño. Las cifras
viejas no eran cotas superiores — eran medidas de otra regla de salida.

### El error que se cometió al implementarlo, porque enseña el método

La primera versión topaba el llenado con `min(pagado, peor_caso)`, razonando que
una orden límite no llena por encima de su precio. Dos daños:

1. **"El riesgo no supera el presupuesto" pasaba a cumplirse por construcción**,
   así que la prueba del techo pasaba **incluso con el dimensionado roto**. Se
   vio al **mutar**, no al escribirla.
2. Habría roto la bisección de `medir_sensibilidad_deslizamiento.py` en
   silencio: ese script busca el deslizamiento de equilibrio, que está por
   encima de 0,006, y con el tope ningún escenario por encima del margen tendría
   efecto.

De ahí la precondición que quedó declarada: el techo solo se sostiene mientras
`deslizamiento_pct <= margen_entrada_pct`, y por encima el estudio mide una
población de operaciones que producción no habría tenido, porque esa orden no
habría llenado.

---

## "No pude preguntar" se leía como "no hay nada" (13/10/2026)

**Lo vigente está en `CLAUDE.md` §6, "NO PUDE PREGUNTAR" DEJÓ DE SER "NO HAY
NADA".** Esto es cómo se encontró y qué costó.

### Cómo apareció

No lo encontró una auditoría ni una prueba. Salió de preguntar **por qué había
siete líneas iguales** en una salida pedida para otra cosa: siete
`Se pidieron posiciones sin conexión activa` en el mismo segundo, en el log de un
reinicio de la pasarela.

### El hueco que las guardas no podían ver

La ambigüedad ya había mordido: el **21/08/2026 a las 19:45:28 NY**, durante el
reinicio diario de IBGateway, el bot registró y notificó el cierre de **2.284
acciones de NVDA que seguían abiertas**. Entonces se taparon los dos caminos
críticos con guardas de `esta_conectado`.

Quedaba un camino que esas guardas **no pueden ver**: la rama de excepción se
toma **con la sesión viva**. `esta_conectado` es `True`, el llamador recibe `{}`,
y nada en el estado de conexión lo delata. Por ahí el vacío permisivo llegaba al
dimensionado, donde `verificar_apilamiento` no ve la posición que ya existe y
`verificar_posiciones_simultaneas` cuenta cero plazas ocupadas.

### Lo que casi se leyó mal

Al revisar los caminos de llamada pareció que el dimensionado estaba expuesto. No
lo estaba: `obtener_resumen_cuenta` devuelve `None` sin conexión —y `None` **no**
es ambiguo— así que la Puerta 5 de `trade_controller.py` cortaba antes. La
protección existía, pero por un mecanismo distinto del que se buscaba, y solo
para el caso "sin conexión". El caso "excepción con sesión viva" seguía abierto.

### Una prueba que fijaba una mentira

`test_discrepancia_devuelve_posiciones_vacias` afirmaba `== {}` **con una
posición de NVDA de la cuenta equivocada en el doble**. O sea que el `{}` no solo
era imposible de afirmar: era **falso**. Había una posición, solo que en otra
cuenta. La prueba pasaba por coincidencia.

### Verificación por mutación

Dos mutantes —guarda del riesgo anulada, y transporte devolviendo `{}` en la
excepción— pusieron **cinco pruebas en rojo**, incluida la de punta a punta que
une discrepancia de cuenta con el rechazo del dimensionado.

---

## La meseta 14-19 no existía, y los bordes duros tampoco (13/10/2026)

**Lo vigente está en `CLAUDE.md` §6, "EL RÉGIMEN Y EL ENFRIAMIENTO SOLO FUNCIONAN
JUNTOS" y "DECISIÓN CONGELADA".** Esto es cómo se desmontó.

### El veredicto que significaba dos cosas

Al releer la rejilla con el dimensionado alineado, `media 50 + enfr 17`
**mejoraba las cinco medidas** respecto a la base y salía `NO PASA`. Parecía un
defecto del comparador. No lo era: las cinco mejoras caían **dentro de la banda
del azar**, así que ninguna contaba, y `comparar()` devolvía `NO_PASA` tanto
cuando algo empeoraba como cuando no había nada que afirmar.

Leerlo como fracaso hacía parecer **isla** a lo que solo era ruido alrededor — y
de esa diferencia dependía si la regla congelada se sostenía. De ahí el cuarto
veredicto, `INDISTINGUIBLE`.

Es el mismo defecto que ya tuvo `soportabilidad.py` cuando imprimía cinco
columnas y juzgaba cuatro: **el reporte perdiendo una distinción que el cálculo
sí hacía.**

### Lo que se vio al separarlos

| plazo | enfriamiento SOLO | media 50 + enfriamiento |
|---|---|---|
| 13 | NO PASA | INDISTINGUIBLE |
| 14 | NO PASA | INDISTINGUIBLE |
| 15 | NO PASA | INDISTINGUIBLE |
| 16 | NO PASA | **PASA** |
| 17 | INTERCAMBIO | INDISTINGUIBLE |
| 18 | INDISTINGUIBLE | **PASA** |
| 19 | NO PASA | **PASA** |
| 20 | NO PASA | INDISTINGUIBLE |

**Los "bordes duros" de 13 y 20 eran `INDISTINGUIBLE`**, o sea el mismo ruido que
el resto. Se habían citado como prueba de que la meseta era una estructura real.
No eran bordes.

Y el dato viejo **ya no existe**: la corrida del 07/10 no distinguía "empeora" de
"indistinguible", así que no se puede saber si los bordes de entonces también
eran ruido. Es un recordatorio de que **el vocabulario de un reporte es parte de
la medición**.

### Por qué las bandas se ensancharon

`dias bajo el agua` base 1.557 con banda `[868, 1.785]` — un factor de dos. Se
ensanchan porque hay menos operaciones, y adelgazar una muestra más pequeña
produce más variación. **La meseta contigua publicada pudo no haber sido una
región más ancha, sino un detector más sensible.**

### La tentación que se rechazó

El plazo **18** tiene mejores números en las cinco medidas que el 16 (caída 20,3%
contra 21,7%, −212.111 contra −226.918, 109 días contra 118, sequía 1.473 contra
1.684, 3,60% contra 3,72%). Eso **no** es razón para cambiar la regla congelada:
es la celda bonita de la tabla nueva, igual que el 16 lo fue de la vieja.

---

Ver también: [ARCHITECTURE.md](ARCHITECTURE.md) ·
[APPROVAL_FLOW_GUIDE.md](APPROVAL_FLOW_GUIDE.md)
