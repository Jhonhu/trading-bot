# Guía de la Lógica de Trading

Cómo decide el bot, paso a paso.

---

## 1. Cuándo analiza

Todas las horas son de **mercado** (Nueva York), nunca de la zona del usuario.

| Ciclo | Hora NY | Qué hace |
|---|---|---|
| Pre-análisis del viernes | 15:00 | Analiza con la sesión casi completa. Deja 1 h para aprobar y que la orden `DAY` se llene |
| Pre-market del lunes | 08:20 | Analiza antes de la apertura |
| Monitoreo | cada 30 min, mercado abierto | Solo posiciones abiertas |
| Limpieza de remanentes | 15:58 | Cancela entradas no llenadas |
| Noticias de fin de semana | sáb/dom cada 4 h | Registro pasivo, sin llamar a Claude |
| Reporte semanal | domingo 18:00 | Desempeño + cumplimiento |

### Sobre las dos zonas horarias

- **`market_timezone`** (America/New_York) decide **cuándo** se opera.
- **`user_timezone`** (Etc/GMT+6) decide **cómo se te muestran** las horas.

zona del usuario (UTC−6, sin horario de verano) no observa horario de verano (UTC−6 todo el año); Nueva York sí. La
diferencia entre ambas es de **2 horas en verano y 1 en invierno**. Un sistema
que asumiera un desfase fijo enviaría las órdenes con una hora de retraso
durante medio año.

Por eso el pre-análisis del viernes a las 15:00 NY es a las 13:00 para ti en
verano y a las 14:00 en invierno. Los mensajes de Telegram te muestran ambas.

---

## 2. Los cinco indicadores

Se exige **confluencia de al menos 3 de 5** antes de considerar una entrada.

| Indicador | Alcista cuando | Bajista cuando |
|---|---|---|
| **RSI (14)** | ≤ 30 (sobreventa) o subiendo por encima de 50 | ≥ 70 (sobrecompra) o bajando bajo 50 |
| **Medias (20/50)** | Cruce dorado, o precio > SMA20 > SMA50 | Cruce de la muerte, o precio bajo ambas |
| **MACD (12/26/9)** | Cruce al alza, o histograma positivo creciendo | Cruce a la baja, o histograma negativo |
| **Bollinger (20, 2σ)** | Precio en la banda inferior, o sobre la media | Precio en la banda superior |
| **Volumen (20)** | ≥ 1.5× el promedio **con el precio al alza** | ≥ 1.5× **con el precio a la baja** |

### Por qué el volumen se lee distinto

El volumen no tiene dirección propia: **confirma o desmiente** el movimiento del
precio. Una subida con volumen alto es convicción; una subida con volumen bajo
suele agotarse. Por eso se evalúa siempre en contexto del precio.

### Por qué 3 de 5

Un solo indicador a favor genera muchas señales falsas. Exigir los 5 genera casi
ninguna señal. Tres es el punto donde la señal tiene sustancia sin volverse
inalcanzable.

**El sistema aplica su propio umbral por encima del criterio de Claude.** Si
Claude recomienda COMPRAR pero solo hay 2 indicadores alcistas, la recomendación
se descarta.

---

## 3. El filtro local — antes de gastar en IA

El presupuesto de Claude API es de **$15 al mes**. Llamar al modelo cada 30
minutos para que responda "no ha pasado nada" lo agotaría en días.

`signal_filter.py` decide **localmente**, sin gastar un token, si algo cambió lo
bastante:

- el precio se movió más del **1.5%**,
- el RSI cruzó un umbral de sobrecompra/sobreventa o el nivel 50,
- el precio se acercó a menos del 2% del stop o del target,
- hay una noticia clasificada como `CRITICAL`.

Si nada de eso ocurrió, no se llama a Claude: solo se loguea.

Los **ciclos de entrada** (viernes y lunes) siempre llaman: son dos veces por
semana y es cuando se toma la decisión importante. Lo que el filtro decide ahí
es **qué tipo** de análisis pedir.

---

## 4. Stop-loss y profit target: quién los decide

**Claude los propone. El sistema los valida.** *(Desde el 24/10/2026 los niveles
que se ejecutan son los MECÁNICOS, no los de Claude: CLAUDE.md §2, M-47. Esta
tabla sigue siendo la de límites duros del validador.)*

Claude devuelve los niveles en su respuesta JSON. Antes de aceptarlos, el bot
los comprueba contra límites duros:

| Regla | Valor | Por qué |
|---|---|---|
| Distancia mínima del stop | 1.5% | Un stop más pegado salta por ruido normal de mercado |
| Distancia máxima del stop | 8% | Más lejos obliga a un tamaño inviable o a un riesgo por acción excesivo |
| R:B mínimo | **4.0** (antes 1.5) | Con R:B 4.0 el sistema empata acertando el 20%; el estudio mide ~25-28% (M-03, M-42). El "win rate del 62%" de esta fila era de la época del 1.5 (M-66) |
| Distancia máxima del target | **35%** (`max_target_distance_pct`) | Por encima, el análisis está extrapolando |

**Si un nivel no cumple, la recomendación se rechaza COMPLETA.** Nunca se
"corrige" en silencio: un stop ajustado por el bot ya no correspondería al
análisis que lo justificaba.

---

## 5. Tamaño de la posición

```
riesgo permitido = patrimonio × 2%
riesgo por acción = precio de entrada − stop-loss
cantidad = riesgo permitido ÷ riesgo por acción
```

**Ejemplo** con patrimonio de $50,000, NVDA a $120 y stop a $114:

```
riesgo permitido  = 50,000 × 0.02 = $1,000
riesgo por acción = 120 − 114     = $6
cantidad          = 1,000 ÷ 6     = 166 acciones
capital invertido = 166 × 120     = $19,920
```

Fíjate: se **invierten** $19,920 pero solo se **arriesgan** $1,000. "Arriesgar
el 2%" significa que si el stop salta, la pérdida es del 2% — no que se invierta
el 2%.

### El techo de exposición

Existe un límite del **50% del patrimonio** por posición. Es un freno de
emergencia para el caso de un stop muy pegado que inflaría el tamaño.

Con un stop del 1.5% (el mínimo), el cálculo por riesgo daría 1,333 acciones —
$160,000 sobre un patrimonio de $50,000. El techo lo corta.

> El techo está calibrado en 50% a propósito. Un techo del 25% mandaría en
> **todos** los casos válidos (porque `2% ÷ 8% = 25%`), y entonces todas las
> posiciones saldrían del mismo tamaño sin importar dónde esté el stop — que es
> justo lo contrario de dimensionar por riesgo.

### Reducción por correlación

Si el símbolo tiene correlación > 0.70 con otro donde ya hay posición, el tamaño
se reduce al **50%**. Tener NVDA y TTWO muy correlacionados no diversifica:
duplica la misma apuesta con dos nombres.

---

## 6. Las protecciones, en orden

Una recomendación de entrada tiene que pasar **todas** estas puertas:

```
1. ¿Consultas de posiciones permitidas?     ← discrepancia de cuenta
2. ¿Hay posición abierta en el símbolo?     ← prevención de apilamiento
3. ¿Confluencia ≥ 3 de 5?                   ← technical.py
4. ¿Claude dice COMPRAR?                    ← claude_analyzer.py
5. ¿Los niveles están dentro de límites?    ← risk_manager.py
6. ¿PDT lo permite?                         ← pdt_checker.py (doble capa)
7. ¿Psicología lo permite?                  ← psychology_checker.py
8. ¿El tamaño resultante es viable?         ← risk_manager.py
```

Cualquier "no" corta el proceso. Y al ejecutar con `/execute`, las puertas 5, 6
y 8 se **vuelven a evaluar** con el estado actual de la cuenta.

---

## 7. Protecciones psicológicas

No analizan el mercado: analizan el comportamiento.

| Protección | Límite | Por qué |
|---|---|---|
| Máximo diario | 2 operaciones | Más deja de ser swing trading |
| Máximo semanal | 5 operaciones | Idem |
| Tras una pérdida | 2 h de espera | Evita el *revenge trading* |
| Tras una ganancia | 1 h de espera | Evita el exceso de confianza |
| FOMO | Bloqueo si subió ≥ 5% | Entrar ahí es perseguir el movimiento |
| Racha de pérdidas | Aviso a las 3 | Solo advierte, no bloquea |

El bloqueo tras una ganancia sorprende a mucha gente, pero está bien
documentado: el exceso de confianza inmediato tras un acierto produce peores
decisiones que la media.

---

## 8. Regla PDT

La FINRA marca como *Pattern Day Trader* a quien hace 4+ day trades en 5 días
hábiles con una cuenta de margen por debajo de **$25,000**. Caer ahí congela la
operativa 90 días o hasta reponer capital.

Un *day trade* es abrir y cerrar la misma posición el **mismo día de mercado**.

**Este bot hace swing trading**, así que en operación normal nunca debería
acercarse. El checker existe por un caso realista: entras por la mañana y el
stop salta esa misma tarde. Eso es un day trade que no decidiste tú.

**Doble capa**: contador propio del bot (sobre la bitácora) + el valor
`DayTradesRemaining` que reporta IB. Si **cualquiera** dice que no, no se opera.
Nunca se usa una para corregir a la otra hacia arriba.

El bot bloquea al llegar a **2**, no a 3: margen de seguridad.

---

## 9. Noticias

Finnhub, clasificadas localmente en tres niveles por palabras clave:

- **`CRITICAL`** — cambia la tesis: resultados, investigación regulatoria,
  cambio de CEO, fusión, corte de guía.
- **`RELEVANTE`** — aporta contexto: revisiones de analistas, contratos.
- **`RUTINA`** — ruido.

Una noticia `CRITICAL` penaliza la puntuación de confluencia y dispara una
llamada a Claude aunque nada más haya cambiado.

**Fines de semana**: se consultan y loguean pasivamente, sin llamar a Claude. Si
hay algo `CRITICAL`, se marca para que el ciclo del lunes llegue con ese
contexto.

---

## 10. Un ciclo completo, con números

```
Viernes 15:00 NY — pre-análisis de NVDA

1. ¿Discrepancia de cuenta?        No
2. ¿Posición abierta en NVDA?      No → se evalúa entrada nueva
3. Indicadores:
     RSI 58, subiendo sobre 50     ALCISTA
     SMA20 $118 > SMA50 $114       ALCISTA
     MACD histograma +0.4 creciendo ALCISTA
     Precio sobre banda media       ALCISTA
     Volumen 1.1× promedio          NEUTRAL
   → 4 de 5 alcistas ✓ (mínimo 3)
4. Noticias: 3 revisadas, ninguna crítica
5. Correlación con TTWO: 0.42, sin posición abierta → factor 1.0
6. Claude (Opus): COMPRAR, confianza 0.85, stop $114, target $132
7. Validación de niveles:
     stop a 5.0%  ✓ (entre 1.5% y 8%)
     target a 10% ✓ (bajo 30%)
     R:B = 2.0    ✓ (mínimo 1.5)
8. PDT: patrimonio $50,000 ≥ $25,000 → no aplica ✓
9. Psicología: 0 trades hoy, 1 esta semana ✓
10. Tamaño: 1,000 ÷ 6 = 166 acciones, $19,920 invertidos
11. → Telegram, válida hasta las 17:00 NY

Tú:  /execute NVDA

12. Revalidación con el estado actual: límites ✓ PDT ✓ tamaño ✓
13. Bracket a IB:
      COMPRAR 166 NVDA @ LMT $120.36  TIF=DAY
      VENDER  166 NVDA @ STP $114.00  TIF=GTC  ocaGroup=OCA-NVDA-...
      VENDER  166 NVDA @ LMT $132.00  TIF=GTC  ocaGroup=OCA-NVDA-...
```

A partir de aquí, la posición está protegida y el bot ya no necesita tu
intervención para nada.

---

Ver también: [APPROVAL_FLOW_GUIDE.md](APPROVAL_FLOW_GUIDE.md) ·
[ORDER_MANAGEMENT_GUIDE.md](ORDER_MANAGEMENT_GUIDE.md) ·
[COST_OPTIMIZATION_GUIDE.md](COST_OPTIMIZATION_GUIDE.md)
