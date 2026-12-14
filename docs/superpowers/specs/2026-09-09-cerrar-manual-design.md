# Diseño — `/cerrar`: cierre manual de una posición

**Fecha:** 2026-09-09
**Estado:** aprobado, pendiente de plan de implementación

---

## 1. El problema

El 09/09/2026, con NVDA a 0,8 % del stop-loss, el usuario quiso actuar y usó
`/pausar`. Es la única palanca que existía, y frente a ese problema **está
desconectada**: `/pausar` bloquea entradas nuevas, no toca la posición abierta,
no mueve el stop y no cierra nada.

Tampoco había nada que frenar. Ya existía posición en NVDA, el apilamiento está
prevenido por diseño y el siguiente ciclo de entrada era el viernes. El bot no
iba a comprar nada ese día, pausado o no.

El hueco es real: **no existe forma de cerrar una posición desde el bot.** La
única salida es entrar a IB a mano.

### Lo que el bot sí hace hoy

`OrderExecutor.cerrar_posicion_a_mercado()` (`src/trading/order_executor.py:1595`)
ya existe y funciona. Hoy solo la llama `asegurar_proteccion()` cuando se agotan
los cinco intentos de colocar el bracket, gobernada por
`auto_close_position_if_protection_fails: true`.

Es decir, el invariante *"el bot nunca cierra por decisión propia"* **ya tiene
una excepción**, y está bien elegida: cierra cuando el capital está
*desprotegido*, donde la alternativa es peor. Cerrar una posición protegida por
una opinión es una cosa distinta, y es la que este diseño **no** aborda.

---

## 2. Alcance

### Entra

- Comando `/cerrar <SÍMBOLO>` — construye una foto y arma una confirmación.
- Comando `/cerrar_confirmar <SÍMBOLO>` — ejecuta el cierre total.
- Cancelación verificada de las dos patas de protección antes de vender.
- Registro en bitácora, limpieza de estado y notificación.

### No entra

- **Automatizar el cierre.** Decidido expresamente fuera de alcance en esta
  ronda. Ver sección 9.
- **Cierre parcial.** Solo cierre total. Un parcial obliga a recolocar el
  bracket para el remanente, lo que a su vez lo expone a
  `auto_close_position_if_protection_fails` — pides reducir y acabas fuera del
  todo. Si se quiere más adelante, va con su propio diseño y sus propias
  pruebas.
- **Trailing stop.** Descartado con datos: el 24/08 la posición nunca estuvo por
  encima de la entrada (217,63 → 214,72 → 211,90), así que no había nada que
  arrastrar. No habría cambiado nada.

---

## 3. Decisiones tomadas y por qué

| Decisión | Elección | Razón |
|---|---|---|
| Alcance | Solo palanca manual | Sin muestra de validación y con precios diferidos, automatizar el cierre es decidir sobre datos de hace 15 minutos |
| Confirmación | Dos pasos con resumen, 60 s | `/cerrar NVDA` liquida ~$480.000. Cuesta ~5 segundos y hace imposible el dedazo |
| Fuera de RTH | Rechazar y explicar | Encolar para la apertura equivale a lo que ya hace el stop ante un hueco, y añade una posición desnuda toda la noche |
| Parcial | Solo total | Ver sección 2 |
| Dónde vive | `TradeController` | El controller orquesta y decide política, el executor habla con IB, `main.py` traduce comandos. Es el patrón vigente |

### Por qué no se automatiza (todavía)

El caso a favor tiene exactamente un dato:

```
24/08 08:20 NY | recomendacion_generada NVDA | accion: CERRAR | ejecutable: false | ref $214.72
24/08 09:42 NY | cierre_automatico_por_proteccion | causa: stop_loss | salida $211.8982
```

81 minutos entre señal y stop. Sobre 2284 acciones, **$6.445** de diferencia: la
pérdida habría sido ≈ −$6.650 en vez de −$13.096.

No es suficiente:

- **n = 1.** Una observación favorable no es evidencia. El caso simétrico
  —cerrar por señal y ver el precio recuperarse— no ha ocurrido porque no ha
  habido ocasión, no porque no pase.
- **Precios diferidos 15 minutos** (`market_data_type: 3`). Para entrar, un
  precio viejo cuesta una oportunidad. Para salir, cuesta dinero.
- **Asimetría de errores.** Una entrada equivocada la corta el stop. Un cierre
  equivocado es pérdida realizada *y* estás fuera.
- **El reloj de 30 días no ha empezado.** Dos operaciones, ambas de validación
  mecánica.

---

## 4. Restricción de campo que gobierna todo el diseño

Se consideró convertir la pata de *profit target* en un límite marketable y
dejar que el vínculo OCA cancelara el stop solo — **sin ventana desprotegida**.

No se puede. Verificado contra IBGateway real el 14/08/2026
(`scripts/verificar_modificacion_oca.py`, registrado en `docs/ROADMAP.md`):

```
status='PreSubmitted' message='Modify'
status='Cancelled'    message='Error 10326: OCA group revision is not allowed.'
```

IB no solo rechaza la modificación: **cancela la orden**. En la prueba quedaron
10 acciones con cero protección.

**Consecuencia:** la única secuencia válida es cancelar ambas patas y después
vender, con una ventana desprotegida de 1-2 segundos. Es el mismo riesgo ya
aceptado y documentado para el redimensionamiento de bracket.

---

## 5. Arquitectura

```
main.py
  _cmd_cerrar(args)            ──┐
  _cmd_cerrar_confirmar(args)  ──┤
                                 ▼
TradeController
  cerrar_posicion_manual(simbolo)          ← construye la foto, arma confirmación
  confirmar_cierre_manual(simbolo)         ← orquesta la ejecución
  _confirmacion_cierre: Optional[ConfirmacionDeCierre]
                                 │
                                 ▼
OrderExecutor
  cancelar_protecciones_de(simbolo) -> ResultadoCancelacion   ← NUEVO
  cerrar_posicion_a_mercado(...)                              ← ya existe
  asegurar_proteccion(...)                                    ← ya existe
```

### Componentes nuevos

**`ConfirmacionDeCierre`** (dataclass, en `trade_controller.py`)

```python
@dataclass
class ConfirmacionDeCierre:
    simbolo: str
    cantidad: int
    precio_referencia: float
    precio_en_vivo: bool
    expira_utc: datetime
```

Vive **en memoria**, no en el state store — al contrario que
`recomendaciones_pendientes`, y a propósito. Una autorización para liquidar que
sobrevive a un reinicio es un peligro, no una prestación: los 60 s de validez
son más cortos que un `systemctl restart`, así que persistirla solo permitiría
ejecutar una confirmación que ya no significa lo que significaba.

Una sola a la vez, no un diccionario. Un `/cerrar TTWO` reemplaza una
confirmación pendiente de NVDA: no debe poder haber dos liquidaciones armadas.

**`OrderExecutor.cancelar_protecciones_de(simbolo)`**

Cancela toda orden SELL viva del símbolo y **verifica releyendo `openTrades()`**
de IB. Devuelve qué se canceló y qué sobrevivió. El
`_cancelar_ordenes_de_proteccion_huerfanas()` existente no sirve: opera sobre un
objeto bracket en memoria, no sobre lo que IB tiene abierto ahora.

---

## 6. Secuencia

### `/cerrar NVDA` — no toca nada

Guardas, de la más barata a la más cara:

| # | Guarda | Si falla |
|---|---|---|
| 1 | Símbolo presente y vigilado | Rechaza. `/cerrar` a secas no hace nada |
| 2 | Sesión con IB viva | Rechaza |
| 3 | `position_manager.consultas_permitidas()` | Rechaza solo en `pausado_por_discrepancia_cuenta` |
| 4 | Mercado en RTH | Rechaza; dice que el stop GTC sigue vivo y a qué hora abre |
| 5 | Posición en IB (`origen == "ib"`, cantidad > 0) | Rechaza |

**`pausado_manual` NO bloquea `/cerrar`.** La pausa frena entradas, no salidas.
`bloquea_consultas_de_posiciones` ya es `True` solo para
`PAUSADO_POR_DISCREPANCIA_CUENTA`, donde las posiciones que veríamos podrían ser
de otra cuenta.

Superadas las guardas: arma `ConfirmacionDeCierre` y responde

```
🔴 Confirmar cierre de NVDA

Cantidad  2147 acciones
Entrada   $231.11
Precio    $224.30   ⚠️ diferido ~15 min
P&L est.  -$14,620 (-2.95%)

Se cancelarán primero:
  STOP  SELL 2147 @ 222.50
  LMT   SELL 2147 @ 247.50

Luego: MARKET SELL 2147, TIF DAY.
El precio de ejecución puede diferir del mostrado.

/cerrar_confirmar NVDA        (válido 60 s)
```

La procedencia y antigüedad del precio salen de
`OrderExecutor._procedencia_del_precio()`, que ya se usa en la bitácora de
entrada. Con datos diferidos el P&L de la foto es orientativo y el mensaje lo
dice.

### `/cerrar_confirmar NVDA` — ejecuta

1. **Confirmación válida**: existe, no expirada, mismo símbolo.
2. **Re-valida las cinco guardas.** En 60 s puede caerse la conexión, cerrar el
   mercado o saltar el stop.
3. **Re-lee la cantidad real desde IB.** No usa la del resumen. **Si difiere,
   aborta**, descarta la confirmación y muestra la foto nueva. No arma una
   confirmación nueva automáticamente: aprobaste un cuadro concreto, y si el
   cuadro cambió vuelves a empezar con un `/cerrar` que veas.
4. **Consume la confirmación** (antes de mandar nada — ver F6).
5. **`cancelar_protecciones_de(simbolo)`** y verifica releyendo IB. Si sobrevive
   alguna pata → F3.
6. **`cerrar_posicion_a_mercado(simbolo, cantidad_real, contrato)`**.
7. Evalúa el resultado (sección 7), registra, limpia y notifica.

El paso 5 verifica en vez de asumir. Eso cierra, para este camino, la deuda
técnica *"verificar la cancelación en vez de asumirla"* del roadmap.

---

## 7. Manejo de fallos

Todo lo que sigue ocurre con las protecciones ya canceladas.

### F1 — La venta no se llena

Estado: protecciones canceladas, posición intacta, **desnuda**.

Acción: restaurar el bracket con `asegurar_proteccion()` usando
`niveles_proteccion`, y alertar CRÍTICO pase lo que pase con la restauración.

Interacción no obvia: `asegurar_proteccion()` trae su propia política — 5
reintentos y, agotados, `auto_close_position_if_protection_fails: true` cierra a
mercado. Aquí es coherente, porque cerrar es lo que se pidió. Pero si la venta
no se llenó por mercado *halted* o iliquidez, los reintentos de protección
tampoco se llenarán. **El suelo honesto es: posición desnuda con alerta
crítica.** El diseño no promete otra cosa.

### F2 — Fill parcial

Vendió 1200 de 2147; quedan 947 sin protección.

La intención era quedar plano: **un solo reintento** a mercado por la cantidad
restante. Si tampoco se llena, restaurar protección para las 947 y alertar. Un
reintento, no un bucle — perseguir un mercado en caída con órdenes de mercado
sucesivas empeora el precio en cada vuelta.

### F3 — La cancelación falla a medias

Se cancela el stop, falla el target: la posición queda protegida al alza y
desnuda a la baja, peor que como estaba.

Abortar sin vender no basta. **Restaurar el bracket completo**, luego abortar y
alertar.

### F4 — Se cae la conexión en mitad

`cerrar_posicion_a_mercado()` captura la excepción y devuelve `(False, 0.0)`,
así que cae en F1 — pero sin conexión la restauración también falla.

Regla: cuando no se puede determinar el estado, **decirlo**, no adivinarlo.

```
🚨 CIERRE MANUAL EN ESTADO INDETERMINADO — NVDA

Confirmado:    las dos protecciones se cancelaron
NO confirmado: si la venta se ejecutó
Sesión con IB: caída

Entra a IB AHORA y verifica posición y órdenes.
```

### F5 — El precio se desploma en la ventana desnuda

Inevitable. 1-2 segundos sin protección es el precio que impone `Error 10326`
(sección 4). Riesgo aceptado, ya documentado para el redimensionamiento de
bracket.

### F6 — Doble ejecución

La confirmación **se consume antes** de mandar la orden. Si el proceso muere en
mitad, se pierde la confirmación y hay que repetir — el lado seguro del fallo.
Al revés, un reintento podría vender dos veces.

### F7 — La reconciliación registrando el cierre manual como un stop

`reconciliar_posiciones()` (`trade_controller.py:1018`) compara fotos de
posiciones y deduce la causa comparando el precio de salida con los niveles
conocidos. Un cierre manual desaparecería de la foto y quedaría registrado como
`cierre_automatico_por_proteccion` con causa inventada: entrada duplicada en la
bitácora y motivo falso en las métricas.

Solución: actualizar `posiciones_ib_vistas` y borrar `niveles_proteccion` **en
la misma operación** que el cierre, antes de que corra la siguiente
reconciliación. Así la foto previa y la actual coinciden y no hay cierre que
explicar.

---

## 8. Estado, bitácora y notificación

### Bitácora — tipo nuevo `cierre_manual`

Con la misma forma que `cierre_automatico_por_proteccion`, para que el reporte
consuma los dos sin ramificar:

```json
{"tipo": "cierre_manual", "simbolo": "NVDA", "detalle": {
  "origen": "comando_telegram",
  "cantidad": 2147, "precio_entrada": 231.105003, "precio_salida": 224.31,
  "pnl_usd": -14624.35, "pnl_pct": -2.94,
  "precio_referencia_mostrado": 224.30, "precio_en_vivo": false,
  "tipo_dato_ib": 3, "antiguedad_estimada_segundos": 900,
  "stop_loss_conocido": 222.5, "profit_target_conocido": 247.5,
  "fecha_apertura": "2026-09-04",
  "protecciones_canceladas": [128, 129], "order_id_cierre": 131,
  "excluir_de_metricas": true, "motivo_exclusion": "intervencion_manual"}}
```

### Exclusión de métricas

`cierre_manual` lleva **siempre** `excluir_de_metricas: true`, no solo cuando el
precio sea diferido. Un cierre manual es una decisión humana, no de la
estrategia; meterlo en el win rate mide el temple del operador, no si el sistema
funciona.

Se añade `motivo_exclusion`. Hoy el reporte solo sabe *que* algo está excluido;
con ese campo podrá decir *"3 excluidas por precio diferido, 1 por intervención
manual"*, que es lo que hará falta mirar al cerrar los 30 días. Cuesta un campo
en el JSON y una línea en `calcular_metricas`.

### Limpieza, en la misma operación

| Qué | Por qué |
|---|---|
| `niveles_proteccion[simbolo]` | `olvidar_niveles()` — ya no hay qué proteger |
| `posiciones_ib_vistas[simbolo]` | Guarda F7 |
| `recomendaciones_pendientes[simbolo]` | Recomendación sobre una posición que ya no existe |
| Confirmación pendiente | Consumida en el paso 4 |

El cierre alimenta el contador de PDT igual que los cierres por protección:
vender es vender, y si la posición se abrió el mismo día es un *day trade*.

### Notificación al terminar

```
✅ Posición cerrada a petición tuya — NVDA

Vendidas  2147 acciones a $224.31
Entrada   $231.11
P&L       -$14,624.35 (-2.94%)

Canceladas: STOP 222.50 · LMT 247.50
Excluida de métricas de estrategia (cierre manual).
```

`critica=False`: es el resultado que se pidió, no una emergencia. Lo crítico se
reserva para F1, F3 y F4.

---

## 9. Pruebas

Archivo nuevo `tests/test_cierre_manual.py`, ocho grupos, ~32 casos.

| Grupo | Qué cubre |
|---|---|
| Guardas de `/cerrar` | Los cinco rechazos, más **`pausado_manual` NO bloquea** |
| La foto | Resumen completo; marca de precio diferido; confirmación armada con expiración |
| Confirmación | Expirada, símbolo distinto, sin confirmación previa, consumo antes de la orden |
| Secuencia | Cancela antes de vender; verifica releyendo IB; re-lee cantidad y aborta si cambió |
| Fallos | F1, F2, F3, F4 |
| Reconciliación | Tras el cierre, `reconciliar_posiciones()` no registra nada (F7) |
| Bitácora y métricas | `cierre_manual` con ambos campos; `calcular_metricas` lo excluye y lo cuenta |
| Limpieza | Niveles, snapshot y recomendación pendiente borrados |

### La trampa a evitar

Este proyecto ya ha visto seis veces un test verde por la razón equivocada: una
lista que no registraba, un reloj parcheado en un módulo pero no en otro, un
doble al que le faltaba el método.

La trampa concreta aquí: si `IBFalso.cancelOrder()` no retira de verdad la orden
de `openTrades()`, el test de *"verifica la cancelación"* pasa sin comprobar
nada.

La defensa no es escribir el test con cuidado: es escribir **primero el caso
F3**, donde la cancelación falla y la pata sobrevive. Ese test no se puede
escribir si el doble no modela la cancelación con honestidad. Escrito ese, el
camino feliz ya significa algo.

Cambio de producción que pone cada test crítico en rojo:

| Test | Se rompe si… |
|---|---|
| `pausado_manual` no bloquea | añades `PAUSADO_MANUAL` a `bloquea_consultas_de_posiciones` |
| Cancela antes de vender | inviertes las dos llamadas |
| No vende con una pata viva | quitas la relectura de `openTrades()` |
| Reconciliación no duplica | quitas la actualización de `posiciones_ib_vistas` |

Cada uno se verifica reintroduciendo el fallo y confirmando el rojo.

### Verificación de campo

Los tests simulan; **la cancelación real la hace el servidor de IB**. Es la misma
situación del vínculo OCA, que ninguna prueba simulada pudo cerrar y que solo
quedó verificada con una operación real.

`scripts/verificar_cierre_manual.py`, calcado de
`scripts/verificar_modificacion_oca.py` y con sus mismas salvaguardas:

- aborta si la cuenta conectada no es paper (`DU`/`DF`),
- usa `F`, que no está en `symbols_config.yaml`,
- `clientId` distinto del que usa el bot,
- 10 acciones,
- limpieza en `finally`, pase lo que pase.

Coloca un bracket real, ejecuta la secuencia completa de cierre y comprueba
contra IB: que las dos patas desaparecieron, que la venta se llenó, y que la
cuenta queda plana y sin órdenes sueltas.

Ese script es lo que convierte *"los tests pasan"* en *"lo vi funcionar"*.

---

## 10. Riesgos aceptados

| Riesgo | Mitigación | Residual |
|---|---|---|
| Ventana desprotegida de 1-2 s | Ninguna posible (`Error 10326`) | Aceptado |
| Venta a mercado con precio peor del mostrado | El mensaje avisa; una orden límite que no se llena tras cancelar protecciones es peor | Aceptado |
| Mercado *halted* durante el cierre | F1 restaura y alerta | Posición desnuda con alerta crítica |
| Cierre manual contaminando la validación de 30 días | `excluir_de_metricas` + `motivo_exclusion` | Ninguno |

---

## 11. Fuera de alcance, para más adelante

- **Cierre automático por señal `CERRAR`.** Requiere, como mínimo: precio en
  vivo resuelto (`allow_execution_with_delayed_price` de vuelta a `false`) y una
  muestra que permita evaluar la calidad de esas señales. Hoy hay n = 1.
- **Cierre parcial / reducir.** Diseño propio por su interacción con
  `auto_close_position_if_protection_fails`.
- **`/cerrar` fuera de RTH.** Solo tiene sentido junto con la decisión pendiente
  sobre `outsideRth`, ya documentada en el roadmap.
