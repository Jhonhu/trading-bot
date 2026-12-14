# Guía del Flujo de Aprobación

Cómo el bot te pide permiso antes de operar, y qué hace sin pedírtelo.

---

## 1. Por qué NVDA requiere tu aprobación

Es una decisión deliberada tuya, no una limitación técnica. Se eligió el modo
de **máximo control**: el bot analiza y propone, tú decides.

El razonamiento: durante las primeras semanas no hay datos reales de desempeño.
Aprobar cada entrada te obliga a mirar cada recomendación y a formarte una
opinión sobre si el sistema razona bien. Ese aprendizaje se pierde si el bot
opera solo desde el día uno.

---

## 2. El flujo, paso a paso

```
  VIERNES 15:00 NY                        LUNES 08:20 NY
  (1 h antes del cierre)                  (pre-market)
         │                                       │
         └───────────────┬───────────────────────┘
                         ▼
          ┌──────────────────────────────┐
          │  1. El bot analiza           │
          │     · 5 indicadores técnicos │
          │     · noticias de Finnhub    │
          │     · ¿hay posición abierta? │
          └──────────────┬───────────────┘
                         ▼
          ┌──────────────────────────────┐
          │  2. Claude propone acción    │
          │     y niveles stop/target    │
          └──────────────┬───────────────┘
                         ▼
          ┌──────────────────────────────┐
          │  3. El SISTEMA valida        │
          │     · niveles dentro de      │
          │       límites duros          │
          │     · riesgo 2%              │
          │     · PDT                    │
          │     · psicología             │
          └──────────────┬───────────────┘
                         ▼
          ┌──────────────────────────────┐
          │  4. Telegram te avisa        │
          │     ⏱ válida 2 horas         │
          └──────────────┬───────────────┘
                         ▼
              ┌──────────┴──────────┐
              ▼                     ▼
    /execute NVDA            /skip NVDA
              │                     │
              ▼                     ▼
   ┌────────────────────┐   ┌──────────────┐
   │ 5. Revalida TODO   │   │  Descartada  │
   │    con el estado   │   └──────────────┘
   │    ACTUAL          │
   └─────────┬──────────┘
             ▼
   ┌────────────────────────────────┐
   │ 6. Bracket a IB automáticamente│
   │    entrada + stop + target     │
   └────────────────────────────────┘
```

**Tú nunca tecleas una orden.** Solo escribes `/execute NVDA`. El bot construye
y envía el bracket completo.

---

## 3. Qué es automático SIN tu aprobación

Esto es tan importante como lo anterior:

| Acción | ¿Requiere aprobación? |
|---|---|
| Abrir una posición nueva | ✅ **Sí** — `/execute` |
| Stop-loss | ❌ **No** — automático en IB |
| Profit target | ❌ **No** — automático en IB |
| Monitoreo de posiciones abiertas | ❌ No |
| Cancelar remanente de una orden no llenada | ❌ No |
| Reproteger un fill parcial | ❌ No |
| Cerrar posición si falla la protección | ❌ No |
| Pausar al tocar un límite de riesgo | ❌ No |

> **La protección del capital nunca depende de que estés disponible.** Si el
> stop-loss necesitara tu aprobación, una caída durante la noche te encontraría
> dormido. Por eso el stop y el target son órdenes mecánicas en IB.

---

## 4. Expiración de recomendaciones

Toda recomendación vive **2 horas** (`recommendation_validity_hours`).

### Por qué expiran

El tamaño de la posición se calculó con un precio concreto. Si NVDA estaba a
$120 cuando se generó y ahora está a $127, ese cálculo ya no vale: el stop
quedaría mal colocado y el riesgo real sería otro.

### Qué pasa si respondes tarde

```
Tú:  /execute NVDA

Bot: ❌ La recomendación de NVDA EXPIRÓ (se generó hace 3 h 20 min;
     la validez es de 2 horas).
     Precio de referencia original: $120.00. Precio ahora: $127.40 (+6.17%).
     El tamaño de la posición se calculó con el precio original, así que
     ejecutarla ahora usaría cifras desactualizadas.
     Si quieres una recomendación nueva, usa /reanalizar NVDA.
```

El bot **rechaza** la ejecución y te ofrece la alternativa. No la ejecuta "por
si acaso", ni recalcula en silencio.

### `/reanalizar` y su throttle

`/reanalizar NVDA` fuerza un análisis nuevo. Está limitado a **1 vez cada
5 minutos por símbolo**. Si insistes antes:

```
Bot: ⏳ Ya se reanalizó NVDA hace poco. Para no gastar presupuesto de Claude
     en reintentos seguidos, hay que esperar 5 minutos entre solicitudes.
     Faltan 3 minuto(s).
```

El límite existe por costo: el presupuesto mensual de Claude API es de $15, y
media docena de reanálisis impacientes se lo comen sin aportar información
nueva.

### Los dos ciclos no chocan

La recomendación del viernes ya está expirada (más de 2 horas) cuando se genera
la del lunes. Cada ciclo es independiente y la nueva reemplaza a la anterior.

---

## 5. Revalidación en el momento de ejecutar

Cuando escribes `/execute`, el bot **no** confía en lo que calculó hace dos
horas. Vuelve a comprobar, con el estado **actual** de la cuenta:

1. ¿Existe la recomendación?
2. ¿El bot está pausado? (cualquier tipo de pausa bloquea)
3. ¿Es de tipo `nueva_entrada` y ejecutable?
4. ¿Sigue vigente?
5. **¿Se tocó algún límite de riesgo mientras esperabas?**
6. ¿Sigue permitido según PDT?
7. ¿El tamaño sigue siendo correcto con el patrimonio de ahora?

El punto 5 es el que más veces salva: la recomendación llega a las 15:00, la
apruebas a las 16:30, y entre medias otro trade cerró en pérdida y agotó el
límite diario. El bot lo detecta y rechaza.

Si el patrimonio cambió, la cantidad se recalcula y te lo dice:

```
Bot: ✅ Entrada completa en NVDA: 158 acciones a $120.42.
     Nota: la cantidad se recalculó de 166 a 158 acciones porque el patrimonio
     de la cuenta cambió desde que se generó la recomendación.
```

---

## 6. Prevención de apilamiento de posiciones

**El bot nunca sugiere una segunda entrada sobre un símbolo con posición
abierta.**

### Por qué

`risk_per_trade` es del 2%. Ese 2% está calculado para una entrada **aislada**.

Dos entradas del 2% sobre NVDA no son dos operaciones independientes: son una
sola operación del 4% con el mismo factor de riesgo detrás. Una mala noticia de
NVDA mueve las dos posiciones en la misma dirección, a la vez. El límite del 2%
quedaría roto **en silencio**, sin que ningún mensaje de error lo dijera.

### Qué recibes en su lugar

En vez de una recomendación de entrada, recibes un **informe de estado actual**:

```
📊 NVDA — ESTADO DE POSICIÓN ABIERTA

Esto NO es una recomendación de entrada nueva. Ya tienes una posición abierta
en este símbolo, y el bot nunca sugiere una segunda entrada encima: apilar
exposición rompería el límite de riesgo por operación.

Sugerencia del análisis: MANTENER
Confianza: 74%

La confluencia técnica se mantiene y no hay noticias adversas.
Posición: 10 acciones a $118.00. P&L no realizado: $52.00 (+4.41%).
Distancia al stop: 8.2%. Distancia al target: 6.9%.
```

`/execute` sobre este informe se **rechaza siempre**.

### Aplica en los dos ciclos

La comprobación se hace tanto el viernes como el lunes. No es un caso raro: en
swing trading lo normal es que una posición abierta el viernes siga abierta el
lunes.

### TTWO: posiciones que el bot no puede ver

TTWO se opera a mano en el broker secundario, fuera de IB. El bot no puede consultar esa posición
por API. La registras tú:

```
/ttwo_abierta 20 152.30    ← cuando abres en el broker secundario
/ttwo_cerrada 158.10       ← cuando cierras en el broker secundario
```

Ese registro alimenta la prevención de apilamiento igual que una posición real
de IB. Ver [OPCION_A_GUIDE.md](OPCION_A_GUIDE.md).

### "Scaling in" queda fuera de alcance

Agregar deliberadamente a una posición ganadora es una estrategia legítima —
pero **distinta**, con su propio dimensionamiento de riesgo. No está
implementada y no se implementará de forma implícita. Ver
[ROADMAP.md](ROADMAP.md), Fase 3.

---

## 7. El kill switch: `/pausar`

`/pausar` activa el estado **`pausado_manual`**. Hace cuatro cosas:

1. **Deja de considerar entradas nuevas.**
2. **Bloquea `/execute`** — aunque la recomendación siga vigente y se haya
   generado antes de la pausa.
3. **Cancela toda orden de entrada aún viva**, y te dice cuál canceló.
4. **Protege cualquier fill parcial** que hubiera en esa orden cancelada.

El punto 4 es el más delicado. Si ya se habían ejecutado 5 de 10 acciones, esas
5 son una posición real. Reciben **de inmediato** su stop-loss y profit target,
`TIF=GTC`, vinculados por OCA. Una posición nunca queda desnuda por haber sido
interrumpida con el kill switch.

**Lo que `/pausar` NO hace**: cancelar las órdenes de protección de posiciones
ya abiertas. Eso sería lo contrario de lo que busca un kill switch. El
monitoreo y la protección siguen funcionando con normalidad.

Para volver a operar: `/reanudar`.

---

## 8. La pausa automática por límite de riesgo

Cuando se toca `max_daily_loss` (−5%), `max_monthly_loss` (−15%) o
`max_drawdown` (−20%), el bot se pausa **solo**.

**Usa exactamente el mismo mecanismo que `/pausar`.** No es una implementación
paralela: `risk_manager` llama a la misma función que ejecuta el comando.

Eso garantiza que el comportamiento sea idéntico venga de donde venga la pausa:
mismas órdenes canceladas, mismo bloqueo de `/execute`, mismo monitoreo activo.

Si fueran dos implementaciones distintas, con el tiempo divergirían. Y la
divergencia se descubriría en el peor momento: justo después de una pérdida
grande, que es cuando la pausa automática se dispara.

El mensaje te dice cuál límite se tocó:

```
🛑 Límite de riesgo alcanzado: pérdida diaria máxima. Valor actual: 5.20%,
   límite configurado: 5.00%. Se activó el mismo mecanismo que el comando
   /pausar: no se considerarán entradas nuevas, se cancelan las órdenes de
   entrada en curso y /execute queda bloqueado. El monitoreo y la protección
   de las posiciones ya abiertas siguen funcionando con normalidad.
   Usa /reanudar cuando decidas volver a operar.
```

---

## 9. La pausa por discrepancia de cuenta — es DISTINTA

Cuando el bot detecta que IBGateway está conectado a una cuenta que **no** es
la esperada, entra en **`pausado_por_discrepancia_cuenta`**.

### Por qué se comporta diferente

| | `pausado_manual` | `pausado_por_discrepancia_cuenta` |
|---|---|---|
| Entradas nuevas | 🛑 Detenidas | 🛑 Detenidas |
| Consultar posiciones | ✅ Sigue | 🛑 **Suspendido** |
| Monitoreo | ✅ Sigue | 🛑 Suspendido |
| `/status` | ✅ Muestra datos | 🛑 Explica que no hay datos |
| Órdenes GTC ya colocadas | ✅ Activas en IB | ✅ **Activas en IB** |

En `pausado_manual` la conexión sigue siendo la cuenta correcta: solo decidiste
no abrir nada más. Parar el monitoreo dejaría posiciones reales sin vigilancia
sin ninguna razón.

En discrepancia de cuenta, `ib.positions()` devolvería posiciones de **otra
cuenta**. Actuar sobre esos datos —o mostrártelos— sería peor que no tenerlos.

### Tu capital NO está en peligro

Este es el punto que más tranquiliza y que conviene tener claro:

> Las órdenes de protección GTC con vínculo OCA ya colocadas viven en los
> servidores de IB. Siguen activas sin importar a qué cuenta esté conectado el
> bot. **El riesgo de una discrepancia es de integridad de datos, no de
> exposición financiera.**

### Cómo resolverla

1. Entra por VNC (puerto 5900) al droplet.
2. Verifica en IBGateway a qué cuenta estás realmente logueado.
3. Corrige: logueate en la cuenta que corresponde a tu `TRADING_MODE`.
4. Escribe `/reanudar`.

El bot **revalida** al reanudar. Si sigues en la cuenta equivocada, se vuelve a
pausar y te lo dice.

> ⚠️ `/pausar` **no** resuelve una discrepancia de cuenta. Son estados
> distintos: uno lo decidiste tú, el otro señala un problema real de
> configuración que hay que arreglar antes de operar.

---

## 10. Cuándo considerar pasar a 100% automático

**Criterio objetivo, no intuición.**

Revisa `performance_reporter.py` (o escribe `/reporte`) tras **varias semanas
de datos reales** y comprueba:

- [ ] El win rate real es compatible con el **acierto medido**
      (`dolor_esperado.win_rate_esperado` en `config/risk_config.yaml`, ~25-28%
      con R:B 4.0) y la racha de pérdidas no sale del **sobre de dolor**. Hasta
      el 27/10/2026 este punto pedía "cerca del 60-65%" y "ninguna alerta de win
      rate bajo el 45%": cifras de la época del R:B 1.5, que el sistema actual no
      puede cumplir nunca. La alerta se retiró (M-66).
- [ ] `/reporte cumplimiento` no muestra hallazgos críticos: ninguna posición
      quedó sin protección.
- [ ] Las recomendaciones que aprobaste y las que descartaste tuvieron
      resultados parecidos — es decir, tu criterio manual **no** estaba
      aportando valor por encima del sistema.
- [ ] Llevas al menos un ciclo completo de paper trading sin sorpresas.

Ese último punto es el más revelador. Si tus `/skip` sistemáticamente evitaban
pérdidas, tu criterio está aportando algo y automatizar sería perderlo. Si tus
`/skip` y tus `/execute` rindieron parecido, el paso manual solo está añadiendo
latencia.

Ver [ROADMAP.md](ROADMAP.md), Fase 2.

---

Ver también: [ORDER_MANAGEMENT_GUIDE.md](ORDER_MANAGEMENT_GUIDE.md) ·
[TRADING_LOGIC_GUIDE.md](TRADING_LOGIC_GUIDE.md)
