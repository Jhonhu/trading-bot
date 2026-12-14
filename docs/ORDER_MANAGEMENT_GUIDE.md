# Guía de Manejo de Órdenes

Esta guía explica cómo el bot coloca y protege cada operación. Es la más
importante del proyecto: aquí está el punto donde un error cuesta dinero real.

---

## 1. Qué es una orden bracket

Una orden **bracket** son tres órdenes que viajan juntas:

```
                    ┌─────────────────────────────┐
                    │  ORDEN PADRE (entrada)      │
                    │  COMPRAR 10 NVDA a $120.36  │
                    │  TIF = DAY                  │
                    └──────────────┬──────────────┘
                                   │
                 ┌─────────────────┴─────────────────┐
                 │                                   │
    ┌────────────▼────────────┐       ┌──────────────▼───────────┐
    │  HIJA 1: STOP-LOSS      │       │  HIJA 2: PROFIT TARGET   │
    │  VENDER 10 NVDA @ $114  │◄─OCA─►│  VENDER 10 NVDA @ $132   │
    │  TIF = GTC              │       │  TIF = GTC               │
    └─────────────────────────┘       └──────────────────────────┘
                    Si una se ejecuta, IB cancela la otra
```

**La entrada** compra las acciones. **El stop-loss** limita la pérdida si el
precio cae. **El profit target** recoge la ganancia si el precio sube.

Las tres se envían juntas, en el mismo momento. No hay ningún instante en el
que existan acciones compradas sin sus dos órdenes de protección.

---

## 2. El vínculo OCA — por qué es OBLIGATORIO

**OCA** significa *One-Cancels-All*: "si una se ejecuta, cancela las demás".

Las dos órdenes hijas comparten un identificador (`ocaGroup`) y un tipo
(`ocaType = 1`). Ese vínculo lo gestiona **el servidor de Interactive Brokers**,
no el bot. Funciona aunque el bot esté apagado, desconectado o reiniciándose.

### El riesgo concreto de omitirlo

Este no es un caso raro de manual. Es **el caso más común y deseable**: un trade
que sale bien.

1. Compras 10 acciones de NVDA a $120.
2. Se colocan dos órdenes: vender a $114 (stop) y vender a $132 (target).
3. **El precio sube y toca $132.** El profit target se ejecuta. Vendes tus 10
   acciones. Ganancia recogida. Ya no tienes posición.
4. **Sin vínculo OCA, la orden de stop-loss sigue viva en IB.**
5. Una semana después el precio baja y toca $114.
6. IB ejecuta esa orden: **vende 10 acciones que ya no tienes.**

El resultado es una **posición corta de 10 acciones de NVDA**, abierta sin que
lo decidieras, con capital real expuesto, y en la dirección **contraria** a tu
análisis original: apostaste a que NVDA subía y acabas apostando a que baja.

Y lo peor: sin límite de pérdida. Una posición corta pierde dinero si el precio
sube, y el precio puede subir sin techo.

> Este es el comportamiento **por defecto** de tres órdenes sueltas sin vínculo.
> No hay que hacer nada raro para provocarlo: basta con no poner el `ocaGroup`.

### Cómo lo garantiza el bot

- Toda entrada se construye con `ib.bracketOrder()` de ib-insync.
- Además, el bot asigna **explícitamente** el mismo `ocaGroup` y `ocaType = 1` a
  las dos hijas.
- `config.yaml` tiene `use_oca_bracket_orders: true`, y el bot **se rehúsa a
  arrancar** si está en `false`.
- Hay un test (`tests/test_order_executor.py::TestVinculoOCA`) que verifica que
  ambas órdenes comparten grupo.

### Un detalle técnico que importa

Cuando las protecciones se colocan **con orden padre** (el caso normal), IB las
retiene hasta que llega la última y las activa todas juntas.

Pero hay tres casos en los que se colocan **sin padre**:

1. tras un **fill parcial**, al redimensionar la protección,
2. al **reconstruir** una protección que falló,
3. al proteger un fill parcial interrumpido por `/pausar`.

En esos casos no existe encadenamiento: cada orden debe transmitirse por sí
misma. Si se enviaran retenidas, se quedarían inactivas en IB. En el caso del
stop-loss, eso significaría una posición con profit target pero **sin stop**.

El bot distingue los dos casos. Hay un test específico
(`test_proteccion_sin_padre_se_transmite`) porque es un fallo silencioso: no da
error, simplemente la protección no existe.

---

## 3. TIF diferenciado — DAY para entrar, GTC para proteger

**TIF** (*Time In Force*) dice cuánto vive una orden.

| Orden | TIF | Qué significa |
|---|---|---|
| Entrada | `DAY` | Se cancela sola al cierre del mercado si no se llenó |
| Stop-loss | `GTC` | Vive hasta que se ejecuta o se cancela a mano |
| Profit target | `GTC` | Vive hasta que se ejecuta o se cancela a mano |

### Por qué la entrada es DAY

Si la orden de entrada no se llena hoy, el precio de mañana ya no es el que
justificaba el análisis. Dejarla viva sería comprar mañana a un precio que
nadie evaluó.

**No hay riesgo en que expire**: si la entrada no se llenó, no compraste nada.
No hay capital expuesto que proteger.

### Por qué las protecciones son GTC

Este bot hace **swing trading**: las posiciones duran días o semanas.

Imagina que las protecciones fueran `DAY`:

- Lunes 16:00 — el mercado cierra. Tus dos órdenes de protección expiran.
- Lunes 20:00 — NVDA publica resultados malos.
- Martes 09:30 — el mercado abre con un **gap-down** del 12%.
- Tu posición pasó toda la noche **sin stop-loss**.

Un *gap* es un salto de precio entre el cierre y la apertura siguiente. No hay
operaciones intermedias: el precio simplemente aparece más abajo. Un stop-loss
activo se ejecuta en la apertura y limita el daño. Un stop-loss expirado no
hace nada.

Con `GTC`, la protección sigue viva **todas las noches**, todos los fines de
semana, y durante cualquier desconexión del bot.

> **Para un bot de day trading esto sería irrelevante**: las posiciones se
> cierran el mismo día, no hay noches que cubrir. Para un bot de swing trading
> es la diferencia entre una pérdida controlada del 5% y una del 12%.

El bot valida esto al arrancar: si `order_time_in_force_exit` no es `GTC`, se
rehúsa a iniciar.

---

## 4. Fills parciales

Un **fill parcial** ocurre cuando pides 10 acciones y solo se ejecutan 8. Pasa
cuando no hay suficiente volumen al precio límite.

### Qué hace el bot

1. **Detecta** que se ejecutaron 8 de 10.
2. **Te avisa** por Telegram con las cifras exactas:
   `"Orden parcialmente llenada: 8/10 acciones NVDA a $121.30"`.
3. **Cancela** las órdenes de protección originales (estaban dimensionadas para
   10 acciones).
4. **Coloca protección nueva por 8 acciones**, `TIF=GTC`, con vínculo OCA.
5. **Cancela el remanente** de la orden de entrada (las 2 que faltaban).

**Regla absoluta**: a partir del fill, *todos* los cálculos usan **8**, no 10.
El stop, el target, el P&L y los reportes. Proteger 10 acciones cuando solo
tienes 8 dejaría al bot intentando vender acciones inexistentes — que es
exactamente el problema del stop huérfano, por otra vía.

Cancelar el remanente **nunca** afecta a la protección de las 8 que sí se
compraron.

---

## 5. El escenario de máximo riesgo del sistema

**La entrada se ejecuta, pero la colocación de la protección falla.**

Hay 10 acciones compradas, capital real expuesto, y **cero protección activa**.
Es el peor estado posible del sistema.

Puede pasar por un rechazo puntual de IB, un error transitorio de la API, o una
desconexión justo entre una orden y la siguiente.

### Cómo lo maneja el bot

```
Entrada ejecutada ✓
      │
      ▼
Colocar protección ──── ✓ éxito ──► Todo en orden
      │
      ✗ falla
      │
      ▼
┌──────────────────────────────────────────────────┐
│  Intento 1 de 5  → alerta CRÍTICA por Telegram   │
│  esperar 5 s                                     │
│  Intento 2 de 5  → alerta CRÍTICA                │
│  esperar 5 s                                     │
│  ... hasta el intento 5                          │
└──────────────────────┬───────────────────────────┘
                       │ siguen fallando
                       ▼
        ┌──────────────────────────────────┐
        │  CIERRE AUTOMÁTICO DE POSICIÓN   │
        │  Orden de mercado, VENDER todo   │
        └──────────────────────────────────┘
```

Parámetros en `config/risk_config.yaml`:

```yaml
protection_orders:
  protection_order_retry_max_attempts: 5
  protection_order_retry_interval_seconds: 5
  auto_close_position_if_protection_fails: true
```

### Por qué los reintentos son más agresivos aquí

Compáralo con el **circuit breaker de entrada** (3 intentos, cada 15 s):

| | Fallo de ENTRADA | Fallo de PROTECCIÓN |
|---|---|---|
| ¿Hay capital expuesto? | **No** | **Sí** |
| Consecuencia de esperar | Ninguna | Pérdida sin límite |
| Reintentos | 3, cada 15 s | 5, cada 5 s |
| Al agotarse | Abrir el breaker, marcar para revisión | **Cerrar la posición** |
| Cómo se recupera | `/reanudar` | Automático, o a mano en IB |

Son dos mecanismos **separados a propósito**, sin código compartido. Confundir
uno con otro llevaría a aplicar la política conservadora al caso grave.

### Qué cuenta como fallo de entrada (y qué no)

IB comunica sus rechazos de negocio de forma **asíncrona**: `placeOrder` no
lanza ninguna excepción. La orden simplemente queda en estado `Cancelled` y el
motivo llega por separado. Eso obliga a distinguir tres situaciones que se
parecen mucho:

| Situación | Estado en IB | ¿Reintenta? | ¿Abre el breaker? |
|---|---|---|---|
| Rechazo de IB: margen insuficiente, halted, compliance | `Cancelled` / `Inactive`, 0 llenadas | ✅ 3 veces | ✅ Sí |
| Error de conexión o de contrato | excepción | ✅ 3 veces | ✅ Sí |
| Orden límite viva que el mercado no alcanzó | `Submitted`, 0 llenadas | ❌ No | ❌ No |
| Fallo **después** de un fill confirmado | ya hay posición | ❌ **Nunca** | ❌ No |

Las dos últimas filas son las importantes:

- **Una orden que no se llenó no es un error.** No hay nada que corregir:
  reintentar la misma orden límite en el mismo instante daría el mismo
  resultado. Se cancela el remanente al cierre (`TIF=DAY`) y no se cuenta.
- **Un fallo posterior a un fill nunca se trata como fallo de entrada.** Si se
  tratara así, el bot te diría "no hay capital expuesto" siendo falso, y
  reintentaría la compra sobre una posición que ya existe — apilando exposición
  justo cuando algo ya está yendo mal. En su lugar recibes una alerta crítica
  con los niveles exactos que debes verificar en IB.

### Instrumento halted: detección preventiva

Un **halt** es una suspensión temporal de la negociación que decide el mercado
(noticia pendiente, volatilidad extrema, desequilibrio de órdenes). Dura desde
minutos hasta horas.

El bot lo comprueba **antes** de dimensionar y **antes** de enviar cualquier
orden, en dos momentos:

1. **En el ciclo de análisis** — si está halted y no hay posición abierta, se
   aborta sin gastar una llamada a Claude.
2. **Al recibir `/execute`** — entre la recomendación y tu aprobación pueden
   pasar hasta 2 horas: un instrumento que se negociaba con normalidad al
   generarse la recomendación puede estar halted cuando la apruebas.

#### De dónde sale el dato

Un halt **no** llega como código de error. Viaja por el canal de datos de
mercado, como **tickType 49 recibido**.

> ⚠️ **49 NO se puede solicitar.** Es un tick que IB *envía*, no uno de los
> genéricos que se piden en `reqMktData`. Verificado contra IBGateway: pedirlo
> devuelve `Error 321: Incorrect generic tick list of 49` e invalida la
> suscripción entera, dejando al bot **sin precio**. Y sin precio, el ciclo de
> análisis se aborta: pedirlo no solo no aportaba el dato de halt, impedía
> operar. Se usa la suscripción estándar (`genericTickList` vacío).

**Limitación conocida y sin resolver:** en las pruebas contra la cuenta paper,
`ticker.halted` llegó siempre como `nan` incluso con la suscripción estándar.
Como `nan` se interpreta como "desconocido" y **no bloquea**, la detección
preventiva de halt es hoy de *mejor esfuerzo*: cuando IB envía el dato, funciona
y bloquea; cuando no lo envía, el bot opera como si el instrumento estuviera
negociándose.

No se ha podido verificar el caso positivo porque haría falta un instrumento
realmente detenido. Ver [ROADMAP.md](ROADMAP.md).

| Valor del tick 49 | Interpretación | ¿Bloquea? |
|---|---|---|
| `0` | Negociándose con normalidad | ❌ No |
| `1` | Halted | ✅ Sí |
| `2` | Halted por volatilidad | ✅ Sí |
| `-1` | IB dice que el dato no está disponible | ❌ No |
| `nan` | El tick nunca llegó | ❌ No |

**Los dos últimos no bloquean, y es deliberado.** El tick 49 falta con
frecuencia en datos retrasados y en cuentas paper. Bloquear ante su ausencia
convertiría un problema de suscripción de datos en un kill switch permanente —
un riesgo mucho mayor que el que se pretende evitar.

#### Severidad: se avisa, pero no como crítica

Un halt se registra en la bitácora con el **mismo detalle** que un rechazo de IB
(símbolo, timestamp, cantidad, motivo, valor del tick), pero se notifica con
**menor severidad**. Tres razones:

1. **No requiere ninguna acción tuya.** Un margen insuficiente se arregla; un
   halt se espera. Marcarlo como crítico te entrenaría a ignorar las alertas
   críticas — justo lo que no conviene el día que llegue una de verdad.
2. **Se reintenta solo.** El próximo ciclo del planificador reevaluará el
   símbolo sin que nadie intervenga.
3. **No hay capital expuesto.** Se detecta antes de enviar nada.

Y **no se silencia**, porque si no llega recomendación y nadie te dice por qué,
pensarías que el bot está roto.

#### No consume reintentos ni abre el breaker

Un halt es exógeno y transitorio. Gastar los 3 reintentos de orden en él sería
absurdo, y abrir el circuit breaker bloquearía las entradas mucho después de que
el halt se hubiera levantado — y hasta que usaras `/reanudar`.

En la bitácora queda constancia explícita: `reintentos_consumidos: 0`,
`circuit_breaker_afectado: false`.

#### Si tienes posición abierta y el instrumento entra en halt

El ciclo **no** se aborta: recibes tu informe de estado con una advertencia
añadida. Tus órdenes de protección GTC siguen colocadas en IB, pero **no se
ejecutarán mientras el instrumento esté detenido** — no hay mercado donde
ejecutarlas. Es un riesgo real e inevitable de los halts, y el bot te lo dice en
lugar de callarlo.

### Recuperar el circuit breaker

El breaker se abre **sin activar ninguna pausa**, así que no lo verás en el
estado de pausa. Sí aparece en `/status`:

```
⛔ Circuit breaker de entrada ABIERTO — las entradas nuevas vía IB están
   bloqueadas aunque no haya pausa activa. Resuelve la causa del último fallo
   y usa /reanudar para reiniciarlo.
```

Se reinicia con **`/reanudar`**, que funciona tanto si hay pausa activa como si
el breaker es lo único abierto. Reiniciarlo **no arregla la causa**: si el margen
sigue siendo insuficiente o el `primary_exchange` sigue mal, volverá a abrirse en
el siguiente intento.

### Alcance del breaker: global, y por qué de momento basta

El breaker es **global**: al abrirse bloquea las entradas de todos los símbolos
ejecutables vía IB, no solo del que falló.

Los errores que lo abren no son todos del mismo alcance:

- **Alcance de cuenta** — conexión caída, margen insuficiente, fallo del bucle
  de eventos. Otro símbolo fallaría igual en ese momento.
- **Alcance de símbolo** — instrumento halted, contrato no reconocido, símbolo
  mal declarado. No dicen nada sobre los demás.

Hoy el daño colateral es **nulo**, por dos razones concretas:

1. NVDA es el único símbolo que ejecuta vía IB, así que "breaker global" y
   "breaker de NVDA" son literalmente lo mismo.
2. TTWO es `manual_suggestion_only` y **nunca** llega a esta ruta: el breaker no
   lo afecta en absoluto. Tampoco se detiene el análisis de ningún símbolo — el
   breaker solo bloquea la ejecución, los ciclos del viernes y el lunes siguen
   corriendo y mandando recomendaciones.

Cuando haya varios símbolos ejecutables (Fase 2), un error de alcance de símbolo
bloquearía entradas sanas y hará falta un diseño híbrido. Ver
[ROADMAP.md](ROADMAP.md).

### El cierre automático: el trade-off que aceptaste

Con `auto_close_position_if_protection_fails: true`, el bot **vende la
posición** si no logra protegerla.

**Lo que esto puede costarte**: un error transitorio de la API de IB podría
cerrar una posición que iba a ser rentable. Pierdes esa ganancia.

**Lo que esto evita**: capital real expuesto, por tiempo indefinido, sin ningún
límite de pérdida, dependiendo de que estés mirando el teléfono.

Confirmaste explícitamente que prefieres el primer costo. Si algún día cambias
de opinión, pon la opción en `false` — pero entonces el bot te alertará cada
2 minutos hasta que coloques el stop a mano en IB.

---

## 6. Qué pasa si el bot se apaga

**Nada le pasa a tus posiciones.**

Las órdenes `GTC` con vínculo OCA viven en los servidores de Interactive
Brokers. No dependen de que el bot esté corriendo, conectado, ni vivo.

| Situación | ¿Protección activa? |
|---|---|
| Bot detenido con `systemctl stop` | ✅ Sí |
| Droplet reiniciado | ✅ Sí |
| IBGateway desconectado (domingo) | ✅ Sí |
| Bot en `pausado_manual` | ✅ Sí |
| Bot en `pausado_por_discrepancia_cuenta` | ✅ Sí |
| Presupuesto de Claude API agotado | ✅ Sí |

Esta es la razón de fondo para usar `GTC` y OCA: **la protección del capital
nunca debe depender del software que la colocó.**

---

## 7. Resumen para consultar rápido

- Entrada: `TIF=DAY`, orden límite con 0.3% de margen sobre el precio de referencia.
- Protecciones: `TIF=GTC`, siempre las dos, siempre con el mismo `ocaGroup` y
  `ocaType=1`.
- Fill parcial: se reprotege por la cantidad **real**, de inmediato.
- Fallo de protección: 5 reintentos cada 5 s + alertas críticas + cierre
  automático.
- Fallo de entrada: 3 reintentos, marca para revisión manual, **sin** capital
  expuesto.
- El bot apagado no desprotege nada.

---

Ver también: [APPROVAL_FLOW_GUIDE.md](APPROVAL_FLOW_GUIDE.md) ·
[SAFETY_CHECKLIST.md](SAFETY_CHECKLIST.md)
