# Arquitectura

Cómo está organizado el sistema y por qué.

---

## 1. Dos procesos independientes

```
┌────────────────────────────┐     ┌────────────────────────────┐
│   trading-bot.service      │     │   health-check.service     │
│   (src/main.py)            │     │   (health_check.py)        │
│                            │     │                            │
│   · Analiza y recomienda   │     │   · docker ps              │
│   · Ejecuta órdenes        │     │   · socket TCP 4001        │
│   · Valida la cuenta       │     │   · Alerta si algo falla   │
│   · Gestiona el riesgo     │     │                            │
│                            │     │   NO sabe nada de cuentas  │
└──────────┬─────────────────┘     └──────────┬─────────────────┘
           │                                   │
           │ escribe                           │ escribe
           ▼                                   ▼
  state/trading_state.json          state/connection_status.json
           │                                   │
           └────────────┬──────────────────────┘
                        │ ambos los LEE el comando /health_check
                        ▼
                    Telegram
```

**Por qué separados:**

- Si el bot de trading crashea, la vigilancia de la conexión sigue avisando.
- Si el health check falla, el bot sigue operando y protegiendo posiciones.
- Cada uno escribe **su propio** archivo de estado. Dos procesos escribiendo el
  mismo archivo producirían condiciones de carrera difíciles de depurar, y el
  estado de pausa es justo lo que no puede corromperse.

**El límite de `health_check.py` es deliberado**: nunca consulta cuentas. Si lo
hiciera, tendría que abrir su propia sesión de IB con otro `clientId`,
competiría con el bot por la conexión, y un fallo suyo podría tumbar la sesión
del proceso que sí opera.

---

## 2. Modelo de concurrencia

```
HILO PRINCIPAL                          HILO SECUNDARIO
┌────────────────────────────┐         ┌──────────────────────┐
│ ib.sleep(1)  ← bucle de    │         │ getUpdates (HTTP)    │
│   eventos de ib_insync     │         │ long-polling 30 s    │
│                            │         │                      │
│ asegurar_conexion()        │         │ valida chat_id       │
│ procesar_pendientes() ◄────┼─ cola ──┤ encola comando       │
│ tareas programadas         │         │                      │
│                            │         │ NO toca ib_insync    │
│ TODA la lógica de trading  │         │ NO toca el estado    │
└────────────────────────────┘         └──────────────────────┘
```

`ib_insync` necesita ser dueño del bucle de eventos: es ahí donde recibe los
avisos de que una orden se ejecutó. Si otra librería le disputa ese bucle
(asyncio de `python-telegram-bot`, hilos de `APScheduler`), el síntoma no es un
crash limpio — es que el bot **deja de enterarse de un fill**.

Por eso:

- **No se usa `python-telegram-bot`**: se habla con la API HTTP vía `requests`.
- **No se usa `APScheduler`**: el planificador es un chequeo en línea dentro del
  bucle principal, calculado en zona horaria de mercado.
- El hilo de Telegram solo hace HTTP y encola. La ejecución ocurre en el hilo
  principal.

---

## 3. Flujo de una operación

```
  Ciclo (viernes 15:00 / lunes 08:20 NY)
              │
              ▼
  ┌───────────────────────────┐
  │ ¿Consultas permitidas?    │─── no ──► abortar
  │ (discrepancia de cuenta)  │           (datos no fiables)
  └───────────┬───────────────┘
              ▼
  ┌───────────────────────────┐
  │ ¿Hay posición abierta?    │─── sí ──► informe ESTADO ACTUAL
  └───────────┬───────────────┘           (no ejecutable)
              ▼ no
  ┌───────────────────────────┐
  │ technical.py              │  5 indicadores
  │ news.py                   │  Finnhub
  │ signal_filter.py          │  ¿vale la pena llamar a Claude?
  │ correlation.py            │  ¿duplica otra apuesta?
  └───────────┬───────────────┘
              ▼
  ┌───────────────────────────┐
  │ claude_analyzer.py        │  Opus propone acción + niveles
  └───────────┬───────────────┘
              ▼
  ┌───────────────────────────┐
  │ VALIDACIONES DEL SISTEMA  │  El sistema puede rechazar lo que
  │ · confluencia ≥ 3         │  Claude recomienda, nunca al revés
  │ · niveles dentro de       │
  │   límites duros           │
  │ · pdt_checker             │
  │ · psychology_checker      │
  │ · risk_manager (tamaño)   │
  └───────────┬───────────────┘
              ▼
  ┌───────────────────────────┐
  │ Recomendación → Telegram  │  válida 2 h
  └───────────┬───────────────┘
              ▼
        /execute NVDA
              │
              ▼
  ┌───────────────────────────┐
  │ REVALIDACIÓN con estado   │  límites, PDT y tamaño
  │ ACTUAL de la cuenta       │  se recalculan de cero
  └───────────┬───────────────┘
              ▼
  ┌───────────────────────────┐
  │ order_executor.py         │  bracket + OCA + TIF diferenciado
  └───────────────────────────┘
```

---

## 4. Módulos y responsabilidades

### `src/` (raíz)

| Archivo | Responsabilidad |
|---|---|
| `main.py` | Punto de entrada, cableado, planificador y bucle principal |
| `config.py` | Única puerta a `.env` y los YAML. Valida coherencia al arrancar |
| `logger_config.py` | Logging con doble zona horaria (mercado + usuario) |
| `timeutils.py` | Toda la aritmética de fechas y el calendario de mercado |

### `src/broker/`

| Archivo | Responsabilidad |
|---|---|
| `ib_integration.py` | Única puerta hacia IBGateway. Validación cruzada de cuenta |
| `connection_state.py` | Lectura/escritura de `connection_status.json` |

### `src/trading/`

| Archivo | Responsabilidad |
|---|---|
| `strategy.py` | De los datos a una recomendación. Decide su **tipo** |
| `order_executor.py` | Brackets, OCA, TIF, fills parciales, fallo de protección |
| `position_manager.py` | Consulta y monitoreo. Respeta la discrepancia de cuenta |
| `trade_controller.py` | Orquestador: pausas, aprobación, revalidación |
| `state_store.py` | Lectura/escritura de `trading_state.json` |

### `src/risk/`

| Archivo | Responsabilidad |
|---|---|
| `risk_manager.py` | Tamaño de posición, límites, freno de gasto de IA |
| `pdt_checker.py` | Regla PDT, doble capa |
| `psychology_checker.py` | FOMO, sobretrading, bloqueos emocionales |

### `src/analysis/`

| Archivo | Responsabilidad |
|---|---|
| `technical.py` | RSI, medias, MACD, Bollinger, volumen |
| `news.py` | Finnhub + clasificación local de severidad |
| `signal_filter.py` | ¿Vale la pena gastar una llamada a Claude? |
| `combiner.py` | Construye el contexto completo para el prompt |
| `correlation.py` | ¿Dos posiciones son la misma apuesta? |

### `src/ai/`, `src/compliance/`, `src/notifications/`, `src/data/`

| Archivo | Responsabilidad |
|---|---|
| `claude_analyzer.py` | Cliente de Claude, lógica híbrida, validación estricta |
| `trade_journal.py` | Bitácora append-only. Fuente de verdad para todo lo demás |
| `performance_reporter.py` | ¿Está ganando dinero? |
| `compliance_reporter.py` | ¿Se respetaron las reglas? |
| `telegram.py` | Envío, catálogo de mensajes y comandos interactivos |
| `cache.py` | Caché en disco de históricos. **Nunca** de precios en vivo |

---

## 5. Decisiones de diseño que conviene entender

### El estado de pausa no es un booleano

`trading_state.json` distingue **tres** estados, no dos:

```json
{"pausa": {"estado": "pausado_por_discrepancia_cuenta", "origen": "validacion_cuenta"}}
```

Un booleano `pausado: true/false` no podría expresar que en un caso el
monitoreo sigue y en el otro no. Ver
[APPROVAL_FLOW_GUIDE.md](APPROVAL_FLOW_GUIDE.md), sección 9.

### Una sola implementación de la pausa

`TradeController.activar_pausa_manual()` es la **única** función que activa
`pausado_manual`. La llaman tanto `/pausar` como `risk_manager` al tocar un
límite.

`risk_manager` **no sabe cómo pausar**: recibe la función por inyección
(`registrar_activador_de_pausa`). Si hubiera dos implementaciones, con el tiempo
divergirían — y la divergencia se descubriría justo después de una pérdida
grande.

### La bitácora es append-only

`trade_journal.jsonl` solo crece. Nunca se modifica ni se borra una línea.

Un archivo que solo crece es imposible de corromper con una escritura parcial:
a lo sumo se pierde la última línea, y las líneas ilegibles se saltan al leer.
En un sistema que audita decisiones sobre dinero, poder confiar en el historial
vale más que el ahorro de espacio.

### Escritura atómica del estado

Los dos archivos de estado se escriben con *write-to-temp + rename*. Si el
proceso muere a mitad de escritura, el archivo nunca queda truncado. Importa
porque de él depende saber si el bot estaba pausado.

### La caché nunca guarda precios

`cache.py` cachea históricos de velas (que no cambian dentro del día) pero
**nunca** precios en vivo ni posiciones. Un precio cacheado produciría un tamaño
de posición calculado sobre un número viejo.

### Claude no tiene memoria

Cada llamada a la API es independiente. Todo el contexto —precios, indicadores,
noticias, posiciones, cuenta— se construye y se envía **en cada llamada**.
Ningún módulo asume retención. La primera forma de aprendizaje real del sistema
sería un modelo propio (Fase 4).

---

## 6. Desviaciones de la estructura original

Dos archivos que no aparecían en la especificación inicial:

### `src/trading/state_store.py`

Cuatro módulos (`trade_controller`, `position_manager`, `risk_manager`,
`telegram`) necesitan leer y escribir el mismo estado. Ponerlo dentro de
cualquiera de ellos creaba importaciones circulares.

### `src/timeutils.py`

Seis módulos hacen aritmética de fechas con dos zonas horarias distintas.
Duplicar esa lógica es exactamente el tipo de cosa que produce una orden
enviada con una hora de retraso durante medio año.

Ninguna de las dos añade funcionalidad: solo evitan duplicación y ciclos.

---

## 7. Archivos de estado

| Archivo | Lo escribe | Lo leen | Contiene |
|---|---|---|---|
| `state/trading_state.json` | trading-bot | trading-bot, `/health_check` | Pausa, recomendaciones, posiciones manuales, throttles |
| `state/connection_status.json` | health-check | health-check, `/health_check` | Conexión, historial de desconexiones |
| `state/trade_journal.jsonl` | trading-bot | reporteadores, checkers | Todos los eventos, append-only |
| `state/claude_api_spend.json` | trading-bot | risk_manager | Gasto mensual de IA, pico de patrimonio |
| `state/cache/` | trading-bot | strategy | Históricos de velas |

---

Ver también: [ORDER_MANAGEMENT_GUIDE.md](ORDER_MANAGEMENT_GUIDE.md) ·
[TRADING_LOGIC_GUIDE.md](TRADING_LOGIC_GUIDE.md)
