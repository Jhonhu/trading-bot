# Guía de Optimización de Costos

Cómo el bot opera con un presupuesto de **$15 al mes** de Claude API.

---

## 1. El problema

Sin optimización, un bot que llama a Claude cada 30 minutos durante el horario
de mercado haría unas **270 llamadas al mes**. Con Opus, eso supera el
presupuesto varias veces.

Y la mayoría de esas llamadas serían inútiles: el modelo respondería "no ha
pasado nada relevante".

---

## 2. Las seis estrategias

### 2.1 Filtro local antes de cualquier llamada

`signal_filter.py` decide **sin gastar un token** si algo cambió lo bastante:

- el precio se movió ≥ **1.5%**,
- el RSI cruzó sobrecompra/sobreventa o el nivel 50,
- el precio está a menos del 2% del stop o del target,
- hay una noticia `CRITICAL`.

Si nada de eso pasó, no se llama. Solo se loguea.

**Es la optimización que más ahorra**: en un día tranquilo, el bot puede pasar
la sesión entera sin una sola llamada.

### 2.2 Modelo según la importancia de la decisión

| Situación | Modelo | Por qué |
|---|---|---|
| Pre-análisis viernes / pre-market lunes | **Opus** | Es la decisión que compromete capital |
| Monitoreo rutinario | **Haiku** | Chequeo mecánico: "¿algo relevante?" |
| Haiku detecta ambigüedad real | **Opus** | Escalamiento puntual |

Dos llamadas de Opus a la semana + monitoreo con Haiku cabe holgadamente en el
presupuesto.

### 2.3 Consolidación de símbolos

Con posición abierta en NVDA **y** TTWO, se manda **una sola llamada** con los
dos, no dos llamadas separadas. El system prompt se paga una vez en vez de dos.

### 2.4 Prompt caching

El system prompt (rol + instrucciones de formato) es idéntico en cada llamada.
Va marcado con `cache_control`, así que se paga completo una vez y las lecturas
posteriores cuestan una fracción.

Solo los datos variables (precios, indicadores, noticias) viajan sin cachear.

### 2.5 Solo se monitorean posiciones abiertas

`monitor_only_open_positions: true`. Sin posición abierta no hay nada que
vigilar: las entradas nuevas solo se evalúan en los ciclos del viernes y el
lunes.

### 2.6 Respuesta en JSON compacto

El prompt exige JSON sin markdown ni texto adicional, y el razonamiento limitado
a 400 caracteres. Menos tokens de salida — que son los más caros.

---

## 3. Fines de semana

Sábado y domingo **no se llama a Claude**.

Las noticias de Finnhub se consultan y se loguean pasivamente. Si aparece algo
`CRITICAL`, se marca para que el análisis del lunes por la mañana llegue con ese
contexto.

El razonamiento: el mercado está cerrado, no hay nada que ejecutar, y el
análisis del lunes a las 08:20 es el que importa.

---

## 4. El freno de gasto — degradación progresiva

No basta con avisar. El bot **cambia de comportamiento** conforme se agota el
presupuesto:

```
  $0 ────────────────── $12 ────── $14.25 ──── $15
   │                     │            │          │
   │      NORMAL         │  ALERTA    │DEGRADADO │  CORTADO
   │  Opus + Haiku       │ Opus+Haiku │Solo Haiku│ Sin IA
   │                     │  + aviso   │          │
   0%                   80%          95%       100%
```

| Umbral | Estado | Qué cambia |
|---|---|---|
| 80% | `ALERTA` | Te avisa. El comportamiento no cambia |
| 95% | `DEGRADADO` | **Solo Haiku.** Nunca escala a Opus, aunque el filtro detecte ambigüedad |
| 100% | `CORTADO` | **Cero llamadas.** Ni Opus ni Haiku |

### Qué pasa en modo `CORTADO`

El bot **sigue operando**:

- ✅ El stop-loss y el profit target son órdenes mecánicas en IB. Nunca han
  dependido de Claude.
- ✅ El monitoreo de posiciones sigue: precio, P&L, distancia a los niveles.
- ✅ Los límites de riesgo, PDT y psicología siguen activos.
- ❌ No se generan recomendaciones nuevas.

Y te lo dice con claridad:

> Presupuesto de Claude API agotado ($15.20 de $15.00, 101%). No se harán más
> llamadas hasta el próximo ciclo de facturación. El bot sigue operando: el
> stop-loss y el profit target son órdenes mecánicas en IB y nunca han dependido
> de Claude.

### Por qué degradación y no corte seco

Si el bot solo se cortara al 100%, un mes con mucha actividad dejaría los
últimos días sin análisis. El modo degradado estira el presupuesto: Haiku cuesta
una fracción de Opus y responde bien a los chequeos rutinarios.

---

## 5. Cómo se calcula el gasto

`config.yaml` guarda las tarifas por millón de tokens:

```yaml
pricing_usd_per_million_tokens:
  opus:
    input: 5.00
    output: 25.00
    cache_write: 6.25
    cache_read: 0.50
  haiku:
    input: 1.00
    output: 5.00
    cache_write: 1.25
    cache_read: 0.10
```

Tras cada llamada, el bot lee el `usage` de la respuesta y acumula el costo en
`state/claude_api_spend.json`. El acumulado se reinicia solo al cambiar de mes.

> ⚠️ **Verifica estas tarifas** contra <https://www.anthropic.com/pricing>. El
> freno de presupuesto depende de ellas: si están desactualizadas, se disparará
> antes o después de lo debido.

---

## 6. Ver el gasto actual

```
/status
```

Incluye una línea como:

```
Claude API (2026-07): $4.82 de $15.00 (32%, 47 llamadas) — modo `normal`
```

El reporte semanal del domingo también lo trae.

---

## 7. Estimación de un mes típico

Suponiendo dos ciclos de decisión por semana y monitoreo moderado:

| Concepto | Llamadas/mes | Modelo | Costo aprox. |
|---|---|---|---|
| Pre-análisis viernes | 4 | Opus | ~$0.50 |
| Pre-market lunes | 4 | Opus | ~$0.50 |
| Monitoreo (filtrado) | ~40 | Haiku | ~$0.60 |
| Escalamientos | ~4 | Opus | ~$0.50 |
| **Total** | **~52** | | **~$2.10** |

Muy por debajo del presupuesto. El margen está a propósito: cubre semanas
volátiles donde el filtro deja pasar muchas más llamadas.

> Las cifras son estimaciones con las tarifas de `config.yaml`. Compara contra
> tu `/status` real tras el primer mes.

---

## 8. Otras optimizaciones (no de IA)

### Caché de históricos

`cache.py` guarda las velas diarias durante 4 horas. Descargarlas de IB es lento
y, dentro de la misma sesión, el resultado casi no cambia.

**Nunca** se cachean precios en vivo ni posiciones: un precio cacheado
produciría un tamaño de posición calculado sobre un número viejo.

### Indicadores sin TA-Lib

Los cinco indicadores se implementan a mano sobre pandas. Evita compilar una
librería en C en el droplet y quita un punto de fallo en cada actualización.

### Finnhub en plan gratuito

El plan gratuito cubre de sobra dos símbolos con la frecuencia que usa el bot.

---

## 9. Si quieres gastar menos

| Ajuste | Dónde | Efecto |
|---|---|---|
| Subir `min_price_change_pct_to_trigger` a 2.5 | `config.yaml` | Menos llamadas de monitoreo |
| Subir `monitoring_interval_minutes` a 60 | `config.yaml` | La mitad de chequeos |
| Bajar `max_monthly_spend_usd` | `config.yaml` | El freno actúa antes |
| Poner `primary_model: haiku` | `config.yaml` | Ahorro fuerte, análisis más superficial |

El último no se recomienda: los ciclos del viernes y el lunes son las dos
decisiones de la semana que comprometen capital. Ahorrar $1 ahí es mal negocio.

---

Ver también: [TRADING_LOGIC_GUIDE.md](TRADING_LOGIC_GUIDE.md) ·
[ARCHITECTURE.md](ARCHITECTURE.md)
