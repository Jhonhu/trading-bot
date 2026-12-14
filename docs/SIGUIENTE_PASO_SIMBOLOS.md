# Siguiente paso: ampliar el universo de símbolos

Preparado el 27/09/2026 para retomar el 28/09. Se cortó aquí por cuota semanal
de Claude al 93%, no por un problema técnico.

Este archivo existe para que el trabajo empiece decidiendo lo mínimo y no
reconstruyendo el razonamiento.

---

## Estado al cerrar

Todo desplegado y verificado en el droplet. **743 tests pasan** en local y en
producción. Bot reiniciado el 27/09 a las 17:44 NY, pid 1483319, cero errores.

Configuración vigente:

```
tope posiciones simultáneas: 8
riesgo por operación:        0.5%
riesgo agregado máximo:      4.0%   (freno diario: 5.0%)
ratio riesgo/beneficio mín:  4.0
tope de target:              35%
```

Desplegado hoy, en orden: el arreglo del ciclo de vida de las recomendaciones,
el ratio a 4.0 con el prompt leyendo la configuración, el registro de análisis
de entrada, y el tope de posiciones con la nueva postura de riesgo.

`master` está al día. No hay ramas abiertas.

---

## Lo que hay que decidir (y es todo lo que falta para empezar)

### 1. La lista de símbolos

Propuesta: **16 símbolos, máximo 2 por sector.** El límite por sector no es
estético — `high_correlation_threshold` está en 0.70, así que meter siete
tecnológicas haría que el reductor por correlación se disparara constantemente y
las 8 ranuras del tope no se llenarían nunca de verdad.

| sector | símbolos |
|---|---|
| Semiconductores | NVDA, AMD |
| Software / mega-cap | MSFT, GOOGL |
| Consumo | KO, NKE |
| Salud | JNJ, UNH |
| Financiero | JPM, BAC |
| Energía | XOM, CVX |
| Industrial | CAT, BA |
| Medios / videojuegos | TTWO, DIS |

TTWO deja de ser manual y pasa a ejecutarse por el bot como los demás (ver
decisión 2), así que los 16 son ejecutables vía IB.

Los 16 están en el estudio de 24 símbolos y 10 años, así que hay evidencia
medida para cada uno. La lista incluye rezagadas a propósito (NKE, BA) — un
universo hecho solo de ganadoras conocidas infla el resultado por construcción.

Los 8 que quedaron fuera del estudio y se pueden añadir después: AAPL, AMZN,
META, INTC, CSCO, SBUX, PG, PFE.

### 2. Modo de ejecución de cada símbolo

**DECIDIDO el 27/09: todos ejecutados por el bot vía IB, TTWO incluido.**

TTWO pasa de `manual_suggestion_only` a
`requires_manual_approval_then_automatic_via_ib`, el mismo modo que NVDA. Es una
línea en `config/symbols_config.yaml` (hoy línea 78) más los tests: hay un solo
punto de verdad, `Config.es_ejecutable_por_bot` en `config.py:322`, y de él
deriva el flag `ejecutable` de la recomendación.

El motivo del cambio: en modo manual el bot analiza y recomienda pero no puede
ejecutar. Las dos recomendaciones de TTWO de agosto (247,77 y 246,95) caducaron
sin que nadie pudiera actuar desde el bot.

#### DECIDIDO el 28/09: la posición del broker secundario no se registra

El usuario mantiene TTWO en el broker secundario y decide que el bot la ignore. Es lo correcto
mientras la cuenta sea de papel, y por un motivo que no es la comodidad:
declararla haría que la prevención de apilamiento **bloqueara entradas de
papel** por una posición que no existe en esa cuenta. El registro dejaría de
reflejar lo que la estrategia habría hecho, que es justo lo que se está midiendo
con los eventos `analisis_de_entrada`.

Segundo motivo: un registro manual se desincroniza. Comprar o vender en el broker secundario sin
actualizar dejaría al bot operando con un dato falso, que es peor que ninguno.

**⚠️ ESTO CAMBIA AL PASAR A LIVE.** Con dinero real, dos cuentas con Take-Two es
concentración real, y el bot dimensionaría 0,5% de riesgo en IB sin saber de la
otra. Un stop en IB no protege los títulos del broker secundario. Antes de live hay que decidir
conscientemente entre:

- Declararla con `/ttwo_abierta [títulos] [precio por título]` y aceptar que el
  bot no operará TTWO mientras exista, o
- Sacar TTWO del universo del bot y dejarlo solo en el broker secundario, o
- Aceptar la concentración a sabiendas.

Los comandos `/ttwo_abierta` y `/ttwo_cerrada` se quedan: son la única forma de
declararle al bot una posición que no ve.

#### Nota histórica: el modo de ejecución

Si el usuario sigue teniendo acciones de TTWO en el broker secundario, el bot abriría una posición
en IB **encima** de esa, y no puede verla: la prevención de apilamiento mira las
posiciones de IB más las registradas a mano, y `posiciones_manuales` está vacío.

- **Sin posición en el broker secundario** → cambio limpio, nada más que hacer.
- **Con posición en el broker secundario** → hay que declararla con `/ttwo_abierta` para que el
  apilamiento y el tope de posiciones simultáneas la cuenten.

En los dos casos **`/ttwo_abierta` y `/ttwo_cerrada` se quedan.** Siguen siendo
la única forma de declararle al bot una posición que no ve. El nombre queda
engañoso —son genéricos, no específicos de TTWO— pero renombrarlos es cosmético y
no entra en este paso.

### 3. Parámetros de indicadores por símbolo

Propuesta: **reusar los de NVDA para todos.** Ajustarlos por símbolo sin
evidencia sería sobreajuste, y el estudio de 24 símbolos usó exactamente esos
parámetros para todos con resultados consistentes.

---

## Lo que ya está medido y no hay que volver a discutir

- **El umbral 3/5 se queda.** Le ganó a 4/5 en las 28 elecciones de pliegue de
  la validación walk-forward, en los tres escenarios de coste.
- **No construir selección automática de parámetros.** Optimizar por ventana
  salió peor que dejarlos fijos: +5.086.116 contra +5.964.700 fuera de muestra.
- **Con 16-20 símbolos el tope rechazará ~60% de las señales.** Es el precio de
  acotar el riesgo agregado al 4%, y es la razón de haber bajado el riesgo por
  operación a 0,5% antes de ampliar.
- **El costo de API no es un obstáculo.** 16 símbolos × 2 ciclos por semana son
  ~138 llamadas al mes, unos $2,1-2,9 de un presupuesto de $15. Hoy se gasta
  $0,51.

---

## Riesgos concretos a verificar durante la implementación

1. **Duración del ciclo.** El ciclo de entrada llama a Claude **una vez por
   símbolo**, secuencialmente, con `request_timeout_seconds: 60`. Con 16
   símbolos el peor caso son ~16 minutos. El ciclo del lunes arranca a las 08:20
   NY y el mercado abre a las 09:30, así que cabe — pero hay que medirlo en el
   primer ciclo real, no suponerlo. Si aprieta, la consolidación en una sola
   llamada ya existe (`consolidar_para_una_llamada`, la usa el monitoreo).

2. **Caché de histórico.** `_obtener_historico` cachea 4 horas por símbolo. Con
   16 símbolos son 16 peticiones a IB por ciclo frío. El límite de IB son 60
   cada 10 minutos, así que cabe, pero queda a un cuarto del cupo en vez de a un
   treintavo.

3. **Correlación con 16 símbolos.** La lógica existe y reduce tamaño, pero nunca
   ha corrido con más de dos símbolos. Hay que ver qué hace con una matriz de 16.

4. **PDT.** Más posiciones abiertas es más probabilidad de cerrar y reabrir el
   mismo día. El checker existe; con sostenimientos de mediana 23 días el riesgo
   es bajo, pero conviene mirarlo.

---

## La medición que ahora corre sola

Desde el reinicio de hoy, cada análisis de entrada escribe un evento
`analisis_de_entrada` en la bitácora con la confluencia mecánica y el veredicto
de Claude lado a lado. Con 2 símbolos junta ~1,4 análisis por semana; con 16,
unos 32. Ahí está la única forma honesta de contestar si Claude aporta sobre el
filtro mecánico — hacia adelante, porque un backtest de la capa de IA sobre datos
que la IA vio en su entrenamiento no mide nada.

Para consultarlo:

```bash
cd /home/trader/ib-bot/app && sudo -u trader /home/trader/ib-bot/venv/bin/python scripts/comparar_filtro_vs_ia.py state/trade_journal.jsonl
```

**Ampliar símbolos es lo que convierte esa medición de años a meses.** Es la
razón de orden, además de resolver las pocas recomendaciones.

---

## Pendientes anteriores, sin tocar

- `.env.example` sigue sin versionar. No lo puedo leer (regla de permisos), así
  que no lo comiteo sin que alguien verifique que no lleva un valor real.
- Datos de mercado en vivo: no comprados. Cuesta ~18% del presupuesto de riesgo
  por operación en deslizamiento, pero el cambio de ratio ya capturó el 95% del
  beneficio que daría la suscripción.
- Antes de dinero real: revertir `allow_execution_with_delayed_price` a `false`.
- El sistema lleva 2 operaciones reales y las dos perdieron ($13.085 y $26.258).
  Nada de lo medido hoy justifica salir de cuenta de papel.
