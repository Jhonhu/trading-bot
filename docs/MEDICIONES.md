# Mediciones y decisiones — texto completo

El texto ÍNTEGRO de cada entrada que antes vivía en §5 y §6 de `CLAUDE.md`,
movido sin editar el 26/10/2026. `CLAUDE.md` lleva de cada una la regla, el
número y la trampa, con su identificador `M-NN`; aquí está el porqué completo.

**Reglas de mantenimiento** (decididas por el usuario el 26/10/2026):

* Los identificadores son estables: una entrada nueva toma el siguiente número
  y se añade al final de su sección. Nunca se renumera.
* Toda entrada de aquí tiene su línea en `CLAUDE.md`, y toda referencia `M-NN`
  de `CLAUDE.md` existe aquí: lo comprueba `tests/test_claude_md_indice.py`.
* Lo que cambia la REGLA se corrige en los dos sitios; lo que solo añade
  historia, solo aquí.

## Medido y cerrado (antes §5 de CLAUDE.md)

### M-01 · El umbral 3/5 se queda

- **El umbral 3/5 se queda.** Le ganó a 4/5 en las 28 elecciones de pliegue de la
  validación walk-forward, en los tres escenarios de coste.

### M-02 · No construir selección automática de parámetros

- **No construir selección automática de parámetros.** Optimizar por ventana
  salió peor que dejarlos fijos: +5.086.116 contra +5.964.700 fuera de muestra.

### M-03 · Ratio 4.0 fuera de muestra, con costes y huecos

- **Ratio 4.0 fuera de muestra, con costes y huecos:** +863.260 contra −442.515
  del 1.5 (recitado el 07/10/2026 con riesgo 0,005 y sin tope; las cifras
  anteriores, +4.490.705 contra +496.584, se retiraron por no reproducibles —
  ver `config/risk_config.yaml`). **Lo que sostiene la decisión es el ORDEN
  entre ratios, que sí se reproduce, no el dólar.** Contrapartida real: el p90 de sostenimiento pasa de 41 a 122 días, y
  la peor operación perdió **$94.312** con un presupuesto de riesgo de $20.000
  porque un hueco de apertura salta el stop.

### M-04 · `reqHistoricalData` es gratis

- **`reqHistoricalData` es gratis** sin suscripción de datos. Probado con 24
  símbolos y 10 años. Los límites de IB son 60 peticiones históricas cada 10
  minutos y nada de peticiones idénticas en 15 s (error 162 = violación).

### M-05 · Los datos en vivo no se compran

- **Los datos en vivo no se compran.** El cambio de ratio capturó el 95% del
  beneficio que daría la suscripción.

### M-06 · El coste de API no es obstáculo

- **El coste de API no es obstáculo.** ~$0,64 de $15 al mes con 16 símbolos.

### M-07 · LAS RECONEXIONES DIARIAS SON RUIDO ESPERADO, y esta es su línea base

- **LAS RECONEXIONES DIARIAS SON RUIDO ESPERADO, y esta es su línea base**
  (medida el 13/10/2026 sobre `logs/errores.log`, del 08/08 al 12/10).

  **Nota del 27/10/2026 (M-63):** "la hora 19 NY" es la hora 23 UTC en horario
  de verano. La pasarela cuenta en UTC, así que desde el 01/11/2026 el mismo
  pico cae en la hora **18** NY. Comparar por hora UTC, o hora NY de la misma
  temporada.

  320 líneas con `TimeoutError` o reintento de conexión, y **281 de las 312
  fechadas caen en la hora 19 NY**. Las otras 29 son del día de instalación
  (08/08) más 2 sueltas. El patrón es de **4-6 al día, todos los días, 65
  seguidos, fines de semana incluidos** — y algo que no distingue sesión de
  domingo no lo causa el mercado.

  **La causa:** las 19:45 NY son **23:45 UTC**, y el droplet corre en UTC. Es el
  autorreinicio diario de IBGateway en su propio reloj. El ciclo completo, del
  11/10: caída 19:45:01, dos intentos fallidos a los 21 segundos uno del otro,
  conexión establecida 19:45:45. El propio log lo cierra con *"Sesión con
  IBGateway restablecida tras 0.4 min"*.

  **Why importa que sean las 19:45:** es casi cuatro horas después del cierre,
  así que nunca han tocado una sesión de mercado — por eso el panorama no se ha
  quedado sin histórico y los libros sombra no tienen huecos. Pero es también la
  hora exacta del falso cierre de NVDA del 21/08/2026: la ventana es benigna
  *porque* las guardas están puestas, no porque sea inocua.

  **How to apply:** este histograma es la línea base contra la que comparar
  después de actualizar IBGateway (ver §1, fecha límite 15/12). Si tras la
  actualización el reparto por hora deja de concentrarse en la 19, o el conteo
  diario sube de 4-6, la actualización tocó el arranque automático.

  ```bash
  grep -iE 'timeouterror|reconect' /home/trader/ib-bot/app/logs/errores.log | grep -oE '^2026-..-.. ..' | cut -c12-13 | sort | uniq -c
  ```

  **Cuidado al medir esto:** `journalctl -u ib-bot` devuelve `-- No entries --`
  sin quejarse, porque la unidad se llama **`trading-bot`**. Un `grep -c` sobre
  ese flujo vacío da **0** y parece la buena noticia de que no hubo ninguna. El
  log propio del bot (`logs/errores.log`) no necesita `sudo` y es la fuente
  fiable.

  **Contar `Traceback` en ese log cuenta doble:** una excepción encadenada
  (`During handling of the above exception...`) imprime dos bloques. Los 41
  `Traceback` de la línea base son ~20 eventos.

### M-08 · LA RECONEXIÓN DE LAS 19:45 CASI COLOCA UN BRACKET DUPLICADO

- **LA RECONEXIÓN DE LAS 19:45 CASI COLOCA UN BRACKET DUPLICADO** (visto el
  23/10/2026, arreglado y desplegado el 24/10). Dos eventos, 21 y 23/10, ambos a
  las 19:45:00 NY con MSFT abierta: la tarea periódica leyó la posición y, en el
  mismo segundo, una lista de órdenes vacía porque la conexión ya caía.
  `obtener_ordenes_abiertas` devolvía `[]` sin conexión, así que "no pude
  preguntar" se leía como "MSFT perdió su protección" y se llamaba a
  `asegurar_proteccion`. Esta captura el "Not connected", manda el 🚨 CRÍTICO,
  mete el símbolo en `posiciones_desprotegidas` —que repite la alerta cada 2
  min— y, agotados los intentos, con `auto_close_position_if_protection_fails`
  intenta **cerrar** la posición. Lo salvó que la conexión ya estaba caída del
  todo; si la reconexión hubiera ganado la carrera, habría puesto un segundo
  juego de ventas encima del bracket vivo.

  Es el mismo defecto que se arregló el 13/10 en `obtener_posiciones`, vivo en
  la primitiva vecina. Peor: `cancelar_ventas_vivas_de` documentaba que la
  guarda vivía solo allí *"para un riesgo que solo corre este flujo"*. Era
  falso.

  **El arreglo, dos capas:** (1) `obtener_ordenes_abiertas` devuelve `None` sin
  conexión o si la consulta lanza; `EstadoPosicion.proteccion_desconocida`
  marca la posición, `posiciones_sin_proteccion` la excluye y `/status` dice
  "❓ sin confirmar" en vez de "🚨 NO DETECTADA". (2) `tarea_periodica` vuelve a
  mirar la conexión justo antes de enviar el bracket, porque puede caer entre
  la consulta y el envío; y una excepción de `asegurar_proteccion` sin conexión
  baja a aviso, con conexión se relanza. Los otros cuatro llamadores manejan
  `None` explícitamente. `tests/test_ordenes_desconocidas.py`, 16 pruebas, 10/10
  mutantes mueren. Una mutación —quitar la segunda capa— sobrevivió dos veces
  porque la prueba tumbaba la conexión antes de la lista y la atrapaba la
  primera capa: la prueba no llegaba al código que decía probar.

  **`asegurar_proteccion`, ARREGLADO el 26/10/2026** (tres defectos, mismo
  origen: enviar sin mirar qué hay en IB). (1) Si un intento fallaba DESPUÉS de
  enviar el stop —caída entre los dos envíos, o la bitácora—, el siguiente
  ponía un par nuevo encima: dos ventas por las mismas acciones, cuenta CORTA
  si se llenaban. (2) `crear_contrato` estaba fuera del `try`: sin conexión
  lanzaba antes de anotar la posición como desprotegida. (3) Una desconexión
  agotaba los 5 intentos en ~25 s (IB tarda ~45-50) y terminaba en cierre a
  mercado. Ahora cada intento mira primero: sin conexión o sin respuesta de IB
  → queda pendiente, se anota y alerta, **NO se cierra** (decisión del usuario
  ese día); protección completa ya en IB (un STP y un LMT del mismo OCA por la
  cantidad exacta, nada más) → se da por hecha; otras ventas vivas → se
  retiran con `cancelar_ventas_vivas_de` (verificado, `PendingCancel` cuenta
  viva) y si alguna sobrevive o se llenó → revisión manual, sin enviar ni
  cerrar. El cierre automático tras agotar intentos solo ocurre con conexión y
  tras la misma limpieza; un rechazo real de IB con conexión sigue cerrando.
  **Excepción declarada:** `_restaurar_proteccion` (tras un cierre manual
  abortado) pasa `encima_de_ventas_vivas=True` y conserva la decisión previa
  —pata duplicada antes que posición desnuda a la baja—. **Afecta solo a
  llenados parciales, `/pausar` con parcial, restauración y la tarea
  periódica**: un llenado completo lleva el bracket nativo de IB. El doble
  `IBFalso` tiene ahora `colocadas_en_sesion` (opcional): sin él, lo colocado
  no aparecía en `openTrades()`. `tests/test_asegurar_proteccion_sin_duplicar.py`,
  10/10 mutantes mueren —dos sobrevivieron hasta que el doble reprodujo el
  `Not connected` de `crear_contrato` y hasta probar el par completo MÁS un
  huérfano—; 1349 passed.

  **How to apply:** tras el despliegue, a las 19:45 NY ya no debe salir el
  `CRITICAL ... Reconstruyendo el bracket` ni el 🚨 por Telegram; sí puede salir
  el aviso `parecía sin protección pero IB acaba de desconectarse`. Si sale el
  CRÍTICO con conexión, es un fallo real.

  **`obtener_ordenes_de_la_sesion`, a `Optional` el 26/10/2026**, la última de
  la familia. Aquí la confusión no dañaba: sus dos llamadores —
  `_ventas_sin_confirmar`, que decide si se vende, y `_ventas_ejecutadas`, que
  solo explica un aborto— ya trataban "sin dato" hacia el lado seguro (toda
  venta viva, ninguna ejecutada). Funcionaba por coincidencia; ahora lo dice el
  tipo. Pruebas en `TestLasOrdenesDeLaSesion` de
  `tests/test_ordenes_desconocidas.py`, 4/4 mutantes mueren.

## Abierto, en medición o decidido sin barra (antes §6 de CLAUDE.md)

### M-09 · El sistema no tiene ventaja demostrada

- **El sistema no tiene ventaja demostrada.** Dos operaciones reales, las dos
  perdedoras ($13.085 y $26.258).

  **Actualizado el 12/11/2026 contra `trade_journal.jsonl` del droplet**
  (`pnl_realizado` de cada cierre). Ya son seis cerradas, y la línea de arriba
  se había quedado en las dos primeras. Las cifras salen ahora de la bitácora,
  con comisiones; las de arriba eran aproximadas.

  | cerrada | símbolo | apertura | cómo | P&L | niveles |
  |---|---|---|---|---|---|
  | 24/08 | NVDA | 20/08 | stop | −13.096 | de Claude |
  | 11/09 | NVDA | 04/09 | stop | −26.269 | de Claude |
  | 12/10 | NVDA | 01/10 | stop | −4.599 | de Claude |
  | 02/11 | MSFT | 01/10 | stop (505,61 contra 505,80) | −4.658 | de Claude |
  | 03/11 | UNH | 28/10 | manual, Telegram | −1.212 | mecánicos |
  | 04/11 | DIS | 03/11 | manual, Telegram | +7.609 | mecánicos |

  - **Por stop: 4 de 4 perdedoras, −48.622.** Las cuatro entraron con los
    niveles de Claude, antes del 24/10, así que **ninguna mide la regla
    validada**: probaban el stop de ~0,85 ATR que M-47 descartó.
  - **Manuales: 2, −1.212 y +7.609.** La bitácora las marca
    `excluir_de_metricas: true`: las cerró el usuario, no el sistema, y no
    cuentan ni a favor ni en contra.
  - **Total realizado: −42.226.** Con seis operaciones esto no dice nada de la
    ventaja (M-12); la conclusión de esta entrada no cambia.

### M-10 · LA CAPA DE CLAUDE: SE DECIDE SIN SU BARRA (decisión del usuario, 24/10/2026)

- **LA CAPA DE CLAUDE: SE DECIDE SIN SU BARRA (decisión del usuario,
  24/10/2026).** La barra de abajo sigue declarada y sigue valiendo como
  criterio, pero **deja de ser la puerta de ninguna decisión**, porque no llega a
  tiempo: 1 aprobación en 13 símbolo-día de ciclos de entrada da ~22 meses hasta
  las 30 aprobadas, finales de 2028.

  **CAMBIADO EL 26/10/2026 (decisión del usuario): la pregunta de marzo de 2027
  ya NO es "¿el libro demuestra ventaja?"** —no puede: potencia del 14% con 122
  sesiones, ver "LA BARRA DE VENTAJA NO TIENE POTENCIA"—, **sino "¿producción
  reproduce al gemelo operación por operación?"**

  * Si lo **reproduce**, la evidencia de ventaja es la del estudio —walk-forward
    fuera de muestra, 10 años— con sus límites declarados: el ratio se eligió
    mirando los mismos datos, y la confirmación hacia adelante no tendrá
    potencia hasta ~3 años. Con esa evidencia se evalúan el paso 5 —camino
    mecánico ejecutable, Claude como capa opcional encima— y el papel de Claude.
  * Si **no lo reproduce**, primero se arregla la diferencia: un estudio que no
    describe lo que hace producción no sirve para decidir nada.

  El libro sigue acumulando, y la confirmación estadística hacia adelante se lee
  con la tabla de potencia, no con la barra de 30. Lo que quedaba antes, por
  registro: *"si el camino mecánico demuestra ventaja se evalúa el paso 5; si no,
  la selección de Claude es irrelevante"* — pedía al libro algo que no puede dar.

  Mientras tanto **Claude se queda tal cual**: cuesta ~$2 al mes y su
  razonamiento es sustantivo, no de sello de goma.

  **Why, y es lo que no estaba sobre la mesa hasta hoy: Claude no es solo una
  capa sin medir, es un ESTRANGULADOR DE VOLUMEN sin medir.** Rechaza el 87,5% de
  las señales que califican. Si el libro sombra demuestra ventaja, el bot estaría
  capturando una de cada ocho operaciones de esa ventaja, sin saber si las siete
  rechazadas eran las malas o solo las que no vio claras. Esa es la apuesta real
  que la barra no puede contestar a tiempo.

  **Lo que se descartó, y por qué:** bajar la barra —por ejemplo a 15— es elegir
  el criterio con los datos delante, y con un rechazo del 87,5% la permutación
  tendría tan poca potencia que casi seguro saldría INDISTINGUIBLE. Hacer que el
  sistema apruebe más revierte la decisión medida del 05/10 (habilitar símbolos)
  o hace depender el ritmo de cuánto se pique el bot a mano (contar
  `/reanalizar`), que no es una propiedad medible.

  **How to apply:** no reabrir la pregunta "¿Claude elige bien?" con menos de 30
  y 30 resueltas. Si el disparador de la sequía del 18/11/2026 reactiva las
  aprobaciones, recalcular el calendario —la única fragilidad del ~22 meses es
  el tamaño de muestra—, pero la decisión sigue en marzo de 2027, con la
  pregunta nueva (arriba).

  **La barra, tal como se declaró el 20/10/2026, antes de tener los datos.** Es la apuesta central del sistema y era lo único sin criterio: el
  libro sombra tiene su 30, las no-llenadas tienen su 30, y esto no tenía nada.
  Sin barra, el criterio se elegiría **con los resultados delante**, que es el
  error del que trata media sección 6.

  **Dos preguntas distintas, y se estaban tratando como una:**

  **A. ¿Claude discrimina o es un sello de goma caro?** **Contestada, y el 82%
  ERA FALSO. Remedido el 22/10/2026** sobre 85 análisis del 28/09 al 22/10.

  **El 82% contaba `MANTENER` como aprobación.** Sale de
  `1 − genero_recomendacion/llamadas`, y `genero_recomendacion` es
  **COMPRAR + MANTENER**: 14 = 4 + 10, cuadra exacto. Pero `MANTENER` es consejo
  sobre una **posición ya abierta** —la cadena de decisión empieza por "¿hay
  posición abierta?"— y no gasta una plaza nueva. Meterlo en el denominador de
  "cuántas entradas rechaza" mezcla dos preguntas.

  | | análisis | COMPRAR | rechazo |
  |---|---|---|---|
  | el 82% citado (COMPRAR+MANTENER / llamadas) | 73 | 14 | 81% |
  | entradas nuevas, todos los niveles | 75 | 4 | **94,7%** |
  | **entradas nuevas que califican (≥3/5)** | **32** | **4** | **87,5%** |

  Lo que este archivo predecía **sí se cumple en dirección**: el subconjunto que
  califica rechaza menos que el global, porque bajo el umbral se rechaza por
  obviedad. Pero el titular era bajo por otra razón, y al corregirlo **el rechazo
  real es MÁS alto**. Y sí discrimina: el texto de un rechazo típico distingue
  *qué* indicadores faltan y les da peso distinto —*"los dos que faltan son los
  de confirmación: MACD plano"*—, que no es lo que hace un sello de goma.

  **LA BARRA DE LA CAPA DE CLAUDE NO ES ALCANZABLE AL RITMO MEDIDO, y eso es lo
  que este número existía para decir.**

  **3 de las 4 aprobaciones salieron de `/reanalizar` manuales**, no de ciclos de
  entrada. Los ciclos de entrada dan **1 aprobación en 13 análisis que
  califican**:

      análisis que califican en ciclos de entrada:  12 en 21 días = 4/semana
      tasa de aprobación medida:                    1 de 13       = 7,7%
      aprobaciones esperadas:                       0,31/semana
      30 aprobadas:                                 ~97 semanas   ≈ 22 meses

  O sea **finales de 2028**, contra el ~22/03/2027 de la barra de la ventaja. No
  es la pieza que llega después: es la que **no llega**.

  **Con la incertidumbre que el número merece:** 7,7% sale de **1 de 13**, cuyo
  intervalo al 95% va de ~0,2% a ~36%. La fecha real puede estar entre un año y
  varias décadas. **El dato NO puede fechar la barra**; lo que dice es que la
  estimación central queda fuera de cualquier horizonte útil. Y que el grupo
  aprobado se alimenta sobre todo de reanálisis manuales significa que su ritmo
  **depende de que el usuario pique el sistema**, no es una propiedad medible del
  bot.

  **SEQUÍA SIN CERRAR, CON DISPARADOR DECLARADO (22/10/2026).** Cero
  aprobaciones del 02/10 al 22/10.

  **LA UNIDAD ES SÍMBOLO-DÍA, no la fila**, y eso lo avisa el propio docstring de
  `comparar_filtro_vs_ia.py`: *"los análisis del mismo símbolo y el mismo día no
  son observaciones independientes"*. Las aprobaciones fueron **NVDA 28/09, NVDA
  01/10 y MSFT 01/10** — tres símbolo-día, no cuatro análisis.

  | granularidad | hasta 01/10 | tras 01/10 |
  |---|---|---|
  | filas | 4 de 7 | 0 de 25 |
  | **símbolo-día** | **3 de 4** | **0 de 23** |

  Deduplicar **reforzó** el contraste —quita más rechazos repetidos que
  aprobaciones—, al contrario de lo previsto.

  **Y AUN ASÍ NO SE PUEDE CERRAR, porque la frontera se eligió mirando.** El
  01/10 es la fecha de la última aprobación, así que `C(4,3)/C(27,3)` = **0,0014**
  es post-hoc y exagera la evidencia. La versión especificable sin mirar —"las 3
  caen en la primera mitad"— da `C(13,3)/C(27,3)` ≈ **0,10**. Con **3 eventos**,
  el rango honesto es 0,001–0,10 según cuánto crédito se dé a un corte elegido a
  posteriori. No alcanza.

  **DISPARADOR, declarado ahora y no cuando haya datos: 30 símbolo-día más que
  califiquen con cero aprobaciones ⇒ es un defecto y se investiga.**

  * Bajo la tasa agrupada de 3 de 27 ≈ 11%, ver cero en 30 tiene probabilidad
    **3%**. Discrimina de verdad.
  * Al ritmo medido —23 símbolo-día en 21 días— llegan hacia el **18/11/2026**.
  * **Una sola aprobación antes de eso cierra el asunto**: la sequía era azar y
    la tasa mide el criterio de Claude funcionando.

  **SOLO CUENTAN LOS CICLOS REGULARES (decisión del usuario, 28/10/2026).** El
  contador mezclaba `viernes_preanalisis` y `lunes_premarket` con los
  `reanalisis` de `/reanalizar`, y en estos **el símbolo lo elige el usuario**:
  el mismo sesgo de selección que el libro sombra tuvo que quitarse. El 28/10 el
  contador habría cerrado la sequía con UNH, aprobado por `/reanalizar` (y
  ejecutado: 197 a $408,00, niveles mecánicos). **Se decidió después de ver esa
  aprobación**, y por eso se anota: va en el sentido conservador, porque no
  cierra la pregunta con una observación sesgada en vez de rescatar una
  conclusión. Recontado ese día:

  | símbolo-día que califican | 28/09-01/10 | 02/10-22/10 | 23/10-28/10 |
  |---|---|---|---|
  | con `/reanalizar` | 3 de 4 | 0 de 23 | 1 de 7 |
  | **solo ciclos regulares** | **1 de 1** | **0 de 12** | **0 de 2** |

  Dos de las tres aprobaciones del primer tramo eran de `/reanalizar`: la
  frontera del 01/10 tiene menos sustento del que parecía. El 7,7% (1 de 13) ya
  era de ciclos regulares y no cambia. El umbral de 30 **no se toca**. Al ritmo
  regular (12 en 21 días, 2 en los 6 siguientes) los 28 que faltan llegan entre
  mediados de diciembre de 2026 y finales de enero de 2027, no el 18/11: la
  tarea de ese día queda como punto de control y propone la fecha nueva. Su
  script descarta `reanalisis` contándolo aparte, y un ciclo que no sea ninguno
  de los tres lo saca aparte sin veredicto. Controles corridos sobre el journal
  real: con `reanalisis` como regular aparece UNH y dice "azar"; sin
  `lunes_premarket` en la lista sale XOM del 26/10 como desconocido.

  **SEQUÍA CERRADA el 02/11/2026: era azar.** En el `lunes_premarket` de ese día
  Claude aprobó KO (confluencia 4/5, niveles mecánicos: referencia 94,08, stop
  90,82, target 107,12). Iban 5 de 30 símbolo-día regulares sin aprobaciones, y
  la regla declarada era que una sola aprobación lo cierra: se aplica tal cual,
  sin reinterpretarla. La tasa de aprobación mide el criterio de Claude
  funcionando. Recontada solo con ciclos regulares: **2 de 21 símbolo-día**
  (≈9,5%; NVDA 28/09 y KO 02/11), frente al 1 de 13 del 24/10. El calendario de
  la barra de selección sigue siendo de más de un año. La tarea programada del
  18/11 quedó desactivada. La entrada que siguió no llenó: con `/reanalizar` +
  `/execute`, límite 94,64, no se alcanzó en el minuto de espera y se canceló.

  **Descartadas tres causas:** no es la reducción del universo del 05/10 —NVDA y
  MSFT siguen operables—; **ni el ratio R:B 4.0**, que era la hipótesis atractiva
  porque este archivo documenta que un prompt con el ratio mal *"habría dejado de
  operar sin ningún error"* —la mató un campo: en los rechazos `ratio_propuesto`
  y `stop_loss` son `None`, o sea que **Claude nunca llega a proponer niveles** y
  no topa con ninguna exigencia de ratio—; **ni un tope en `noticias_criticas`**,
  que parecía explicar el reparto degenerado del tramo previo (`{0:1, 2:6}`) y
  resultó ser el mismo símbolo-día contado seis veces.

  **EL 7,7% ESTÁ EN LA UNIDAD CORRECTA — recontado el 24/10/2026.** Se sospechó
  que heredaba la no-independencia de las filas y se recontó por símbolo-día:
  **idéntico, 1 de 13** (ciclos de entrada, 28/09 a 19/10). La razón: los ciclos
  de entrada corren **una vez por símbolo y por ciclo**, así que en ellos cada
  fila ya es un símbolo-día. La repetición vivía en los `reanalisis` manuales, no
  aquí. El calendario de ~22 meses es frágil solo por el **tamaño de muestra** —una
  aprobación—, no por la unidad. Se predijo que el denominador bajaría y no bajó.

  **LECCIÓN DE MÉTODO, que costó cuatro intentos el mismo día.** Las cuatro
  lecturas de esta sequía fueron p 0,001, p 0,02, "10 esperadas contra 0", y
  p 0,0014, y las cuatro correcciones fueron por error de método, no por datos
  nuevos: **agrupar estratos** con tasas base distintas, **proyectar una tasa de
  n=3** como si fuera un parámetro, **tratar filas como independientes**, y
  **elegir la frontera mirando los datos**. Los cuatro infla(ba)n la
  significancia en la misma dirección. Con 27 símbolo-día el cuello de botella
  dejó de ser el método: **hace falta tiempo, no más cuentas.** De ahí el
  disparador en vez de un quinto cálculo.

  **B. ¿Discrimina BIEN?** La abierta, y la que importa.

  **El instrumento ya existe y no hace falta ejecutar nada.** El docstring de
  `comparar_filtro_vs_ia.py` dice que B no se puede medir *"porque la mayoría de
  las recomendaciones caducan sin ejecutarse"*. **Sí se puede:** el libro sombra
  registra lo que el camino mecánico habría hecho con **todas** las señales que
  califican, sin mirar lo que Claude decidió —es independiente de la cuenta por
  diseño desde el 01/10—. Cruzando libro sombra y bitácora por **símbolo y fecha
  de mercado** se tiene el contrafactual de los dos grupos:

  > ¿Las señales que Claude **rechazó** habrían salido peor que las que
  > **aprobó**?

  **EL NULO ES UNA PARTICIÓN AL AZAR**, y esto es lo que hay que declarar antes.
  La pregunta NO es "¿aprobó las ganadoras?" sino **"¿su partición bate a partir
  el mismo conjunto al azar?"**. Se toma la misma población de señales resueltas,
  se reparte al azar en dos grupos del tamaño de los de Claude, muchas veces, y
  se mira la banda 5-95. Si la diferencia de Claude cae dentro, **su criterio es
  indistinguible de partir al azar** y su 87,5% de rechazo entre las que
  califican (medido el 22/10/2026) es actividad, no selección. Es el hermano del nulo de `tolerancia.py`: allí se adelgaza al
  azar, aquí se **permuta**.

  **Veredictos: los cuatro de `soportabilidad.py`**, no un vocabulario nuevo.
  `PASA` si las aprobadas baten la banda; `INDISTINGUIBLE` si cae dentro —que no
  es un fracaso, es que no se puede afirmar nada—; `NO_PASA` si las rechazadas
  habrían ido mejor.

  **UMBRAL: 30 resueltas en el grupo APROBADO y 30 en el RECHAZADO.** El mismo 30
  del proyecto, no un número nuevo. El aprobado es el cuello de botella con un
  rechazo alto.

  **QUÉ MIDE Y QUÉ NO, y la distinción es fina:** mide la **SELECCIÓN** de
  Claude, no sus **NIVELES**. El libro sombra usa niveles mecánicos (ATR) para
  los dos grupos, así que la comparación aísla "qué símbolos elegir" y no "dónde
  poner el stop". Los niveles de Claude necesitan otra medición —comparar los que
  propuso contra los mecánicos de la misma señal, que la bitácora también
  guarda— y esa barra **no está declarada**.

  **SOLO ENTRAN LOS SÍMBOLOS OPERABLES.** Desde el 20/10/2026 el panorama vigila
  16 y el ciclo de entrada recorre 8 (ver §3), así que las operaciones del libro
  sombra de los 8 no-operables **no tienen veredicto de Claude** con el que
  cruzarse. Incluirlas como "rechazadas" sería falso: Claude nunca las vio.
  Corolario: **ensanchar el panorama NO acelera esta medición**; solo habilitar
  más símbolos lo haría, y eso tiene su propio coste.

  **ERA LO PRIMERO QUE HABÍA QUE MEDIR, y YA ESTÁ MEDIDO (22/10/2026): 87,5%
  entre las señales que califican**, contra 94,7% de todas las entradas nuevas. Y
  el número decidió el calendario, como se esperaba — solo que la respuesta fue
  que **la barra no es alcanzable al ritmo medido**: ~22 meses hasta las 30
  aprobadas, con la salvedad de que 1 de 13 no permite fechar nada. Detalle
  completo, la corrección del 82% y la sequía sin explicar, en el punto **A** de
  esta misma entrada.

  **Sesgo a vigilar, del propio script:** los análisis del mismo símbolo y el
  mismo día no son observaciones independientes.

  **El script que cruza las dos fuentes NO está construido**, a propósito: no
  puede concluir en meses, y lo que protege la medición es esta barra, no el
  código. `scripts/comparar_filtro_vs_ia.py` ya consulta los eventos y sirve
  para medir la tasa de rechazo entre las que califican.

### M-11 · EL BACKTEST ESTÁ CONTAMINADO

- **EL BACKTEST ESTÁ CONTAMINADO:** el ratio 4.0 se eligió mirando los mismos
  datos con que se midió.

### M-12 · LA BARRA DE VENTAJA NO TIENE POTENCIA (medido el 26/10/2026)

- **LA BARRA DE VENTAJA NO TIENE POTENCIA (medido el 26/10/2026).** El libro NO
  puede demostrar ventaja en marzo de 2027, ni descartarla salvo un desastre.
  `scripts/medir_potencia_libro_sombra.py` corre el **gemelo** del libro (sus
  reglas sacadas del código: 16 declarados, diario, vela cerrada, límite x1,006
  con modelo de llenado, R:B 4.0, plazo 250, bruto, R sobre el llenado) y revive
  marzo en ventanas mensuales de 10 años, contando solo lo que el libro vería
  (entró dentro Y cerró dentro). Sabiendo que el sistema SÍ tiene la ventaja del
  estudio (+0,36R, acierto 27,5%, desv 2,35R):

  | 16 símbolos | 122 sesiones | 250 | 500 |
  |---|---|---|---|
  | cerradas (mediana) | 31 (40% bajo 30) | 74 | 155 |
  | acierto visto (mediana) | 21% | 24% | 25% |
  | media R vista p5/p50/p95 | −0,90/+0,02/+1,43 | −0,55/+0,23/+0,90 | −0,22/+0,22/+0,68 |
  | **potencia** (t >= 1,645) | **14%** | 26% | 43% |
  | media > 0 | **51%** | 67% | 71% |

  Con 24 símbolos: 19% / 38% / 59%. Potencia 80% exige ~260 cerradas: **~3 años**
  con 16. Se predijo ~25% y salió 14%: subestimé el sesgo "lo rápido cierra
  primero", que deja la media vista en ~0 a 122 sesiones aunque el sistema gane.
  Datos locales validados (reproducen exacto 1.251 ops / $2.012.026 del droplet).

  **Lo que el libro SÍ puede hacer con potencia total:** reconciliarse operación
  por operación con el gemelo sobre las mismas fechas —mismas reglas, mismos
  datos, deben salir las mismas operaciones—; cualquier diferencia es un defecto
  de implementación (como la vela parcial). **DECIDIDO por el usuario el
  26/10/2026: la pregunta de marzo pasa a ser "¿producción reproduce al
  gemelo?"**, y Claude/paso 5 se deciden con el estudio, sabiendo sus límites
  (ver la entrada de la capa de Claude, arriba). La reconciliación está por
  construir (§9). La barra de ventaja de abajo queda como **lectura**, no como
  puerta: su fila se conserva por registro.

### M-13 · DOS BARRAS PARA DOS CLASES DE AFIRMACIÓN (declarado el 21/10/2026). El 30 de cerradas nunca midió el TIEMPO, y para la ventaja el tiempo es la barra

- **DOS BARRAS PARA DOS CLASES DE AFIRMACIÓN (declarado el 21/10/2026). El 30 de
  cerradas nunca midió el TIEMPO, y para la ventaja el tiempo es la barra.**

  Salió de preguntar si con 64 o 128 símbolos se esperaría menos. La respuesta
  obligó a separar lo que el libro sombra puede afirmar:

  | clase de afirmación | barra | cuándo |
  |---|---|---|
  | **mecánica** — tasa de llenado, llenado en el límite, nacidas fuera de banda | **30 observaciones**, sin exigencia de calendario | ya se leen |
  | **ventaja** — tasa de acierto, reparto de cierres, P&L | **30 cerradas Y 122 sesiones** desde la primera señal | **~22/03/2027** — *ya no es puerta desde el 26/10/2026: potencia 14%* |

  **Why las mecánicas no necesitan calendario:** son propiedades del tipo de
  orden y del proceso de precios a escala diaria, no del régimen de mercado. Una
  límite llena o no llena por la misma razón en un rebote y en una caída.

  **Why la ventaja necesita 122 sesiones, y el número NO está elegido:** es el
  **p90 de sostenimiento** del estudio. Con R:B 4.0 el stop está a distancia `d`
  y el target a `4d`, así que el precio necesita **cuatro veces** el movimiento
  para tocar el target y **los targets tardan mucho más que los stops**. Las
  primeras operaciones en cerrar son sistemáticamente stops, y la tasa de
  acierto sale sesgada **HACIA ABAJO** hasta que la ventana supere el tiempo que
  los ganadores necesitan para resolverse.

  **LA PREDICCIÓN YA SE ESTÁ CUMPLIENDO, y eso es lo que sostiene la barra:** al
  21/10/2026 el libro base tiene **4 cerradas, las 4 por STOP**, con
  sostenimientos de **6, 3, 2 y 1 sesiones** contra una mediana de 23 en el
  estudio. No es que la estrategia cierre rápido: es que **lo rápido cierra
  primero**.

  **Parte falsable:** la tasa de acierto debe **SUBIR** a medida que la ventana
  se alarga, acercándose al **28,3%** de la tercera remedición (era "31,4%"
  hasta el 21/10/2026; ver su entrada). Si con 30 cerradas y 122 sesiones
  sigue cerca de cero, el sesgo no era la explicación y hay un hallazgo.

  **MÁS SÍMBOLOS NO PUEDEN COMPRAR ESTO, y cierra la pregunta para siempre:** el
  conteo lo acelera el número de símbolos; el abanico temporal es **calendario**.

  | símbolos | 30 cerradas llegan | días de calendario |
  |---|---|---|
  | 8 | 03/02/2027 | 105 |
  | **16** (hoy) | **14/12/2026** | **54** |
  | 64 | 04/11/2026 | 14 |
  | 128 | 28/10/2026 | 7 |

  Treinta operaciones en catorce días son **una quincena de mercado muestreada
  treinta veces**: si es un rebote ganan todas y si es una caída pierden todas.
  Precisa y sin valor. Y las rachas adversas de esta estrategia duran **meses**
  —feb-2018 fueron 63 operaciones en cuatro meses—, así que ni 54 días garantizan
  cruzar un régimen.

  **Techos técnicos, por si alguien lo intenta:** a 64 símbolos la ola de
  refresco del panorama pide **65 peticiones** históricas contra un límite de 60
  cada 10 minutos **de la cuenta** —agotarlo puede hacer fallar una petición del
  propio bot—, y el panorama pasa de 24 s a 95 s con 64 y 190 s con 128,
  bloqueando el hilo que comparte con el monitoreo de posiciones. El techo
  práctico sin añadir control de ritmo está hacia los **40**.

  **CORRECCIÓN de lo dicho el 20/10:** ensanchar el panorama a 16 se presentó
  como gratis. No lo es: **cambia 105 días de acumulación por 54**. Sigue
  valiendo —acelera el conteo y las barras mecánicas, y 54 días abarcan algo—
  pero la frase *"de febrero a diciembre"* insinuaba que la respuesta sobre la
  **ventaja** llegaba en diciembre. No llega: en diciembre llega el **conteo**.

### M-14 · LA HIPÓTESIS DE LAS NO LLENADAS: MEDIDA Y CAÍDA (22/10/2026)

- **LA HIPÓTESIS DE LAS NO LLENADAS: MEDIDA Y CAÍDA (22/10/2026).** Era "la más
  valiosa abierta" del proyecto: *¿las entradas que NO se llenan eran las
  ganadoras?* El libro declara `no_llenada` cuando el **mínimo** de la sesión
  quedó por encima del límite, o sea cuando hubo un **hueco al alza** — y un
  hueco al alza parecía el principio del movimiento que la señal quería
  capturar.

  **NO SE SOSTIENE. El hueco ERA todo el movimiento.** Medido con
  `modelo_de_llenado` sobre 24 símbolos y diez años, comparando el **retorno a
  futuro desde el cierre de la vela de entrada** —el primer punto posterior a la
  selección— entre las que llenaron y las que no:

  | escenario | mediana llenadas | mediana no llenadas | z |
  |---|---|---|---|
  | limpio, R:B 1.5 | +1,19% | +0,68% | −1,68 |
  | limpio, R:B 4.0 | +1,40% | +1,12% | −0,73 |
  | diferido, R:B 1.5 | +1,15% | +0,08% | −0,77 |
  | diferido, R:B 4.0 | +1,36% | +2,18% | +0,25 |

  Horizonte de **20 sesiones**, declarado antes de correr porque la mediana de
  sostenimiento del estudio es 23. **Cuatro de cuatro INDISTINGUIBLE**, y tres de
  cuatro con la cohorte no llenada *ligeramente peor*. Desde el cierre de la
  sesión del hueco, las que no llenaron se comportan como cualquier otra señal.

  **CONSECUENCIA: el coste del dato diferido es de VOLUMEN, no de selección.** No
  llenar no te quita ganadores: te quita operaciones **promedio**. Esta entrada
  afirmaba que *"el coste del dato diferido no está en el deslizamiento: está en
  el 36,4% que no llena"* — la primera mitad sigue siendo cierta, la segunda se
  queda sin apoyo. Y refuerza la decisión ya tomada de **no comprar datos en
  vivo** en vez de cuestionarla.

  **TRES ARTEFACTOS EN TRES RONDAS, todos de la misma familia, y es la parte
  reutilizable.** Las tres primeras mediciones dieron un resultado fuerte y las
  tres eran falsas, siempre porque **la condición que define la cohorte se colaba
  en lo que se medía**:

  | ronda | qué se comparó | resultado | por qué era falso |
  |---|---|---|---|
  | 1 | P&L con modelo contra P&L sin modelo | **+2M a favor** | los dos modelos entran a precios distintos por razones ajenas al no-llenado: el viejo cobra 0,6% en cada entrada, el nuevo llena al límite **o mejor** |
  | 2 | reparto de cierres de las dos cohortes | **z +3,2 a +6,5 a favor** | stop y target salen de la referencia y no se mueven; la no llenada entra ~1,75% más arriba, o sea con **+25% más sitio antes del stop** contra un target fijo |
  | 3 | retorno desde el cierre de la **señal** | **z +3,6 a +4,2 a favor** | la cohorte se define porque el precio subió esa sesión, y el retorno **incluía** esa sesión. El hueco mediano explicaba del 54% al 68% de la diferencia |

  **La firma del artefacto 3, por si vuelve a aparecer:** la z caía de +8,4 a
  +1,85 al alargar el horizonte de 5 a 60 sesiones. Un efecto predictivo no se
  diluye así; un desplazamiento fijo de una sola vez sí, porque pesa menos sobre
  un retorno mayor.

  **Why el ancla correcta es el cierre de la vela de ENTRADA:** es el primer
  momento en que la selección está **completamente** determinada —el hueco de
  apertura y el mínimo que se quedó arriba ya son pasado—. La apertura no sirve,
  aunque sea tentadora: el mínimo de esa misma vela entra en el criterio, así que
  su recorrido intradía está parcialmente seleccionado. Lo fija
  `test_el_ancla_es_la_VELA_DE_ENTRADA_y_no_la_de_senal`, que lee el `ast` y
  prohíbe restar al índice — un `- 1` ahí no produce un error, produce un
  hallazgo.

  **El sesgo que se declaró antes de correr solo amenazaba un positivo.** La
  cohorte no llenada está más agrupada por construcción —un no-llenado deja el
  símbolo libre y la señal vuelve cada vela, mientras una operación abierta lo
  bloquea—, lo que **infla** `|z|`. Para el nulo no es un problema: agrupar no
  fabrica indistinguibles. Por eso el veredicto se puede firmar sin recontar por
  símbolo y racha, que era la condición que se había puesto.

  **ABIERTO, y marcado como secundario a propósito:** a **5 sesiones**, dos de
  las cuatro celdas dan la cohorte no llenada *peor* con z ≈ **−2,5**, lo que
  apuntaría a **reversión a corto plazo tras un hueco al alza**. No decide —no es
  el horizonte declarado, es 2 de 4, y el agrupamiento infla justo ese signo—
  pero es la única pista nueva que dejó el ejercicio.

  **LÍMITE DEL MÉTODO, que acota todo lo anterior:** el modelo de llenado con
  velas **diarias** da a la orden la sesión entera para bajar al límite, y mide
  un no-llenado del **6-9%** en el diferido. Producción mide **36,4%**, pero con
  velas **horarias** y la vigencia real de 2-4 h. O sea que el backtest
  **subestima el no-llenado unas 4-6 veces** y no hay parámetro que lo arregle:
  con velas diarias no se puede expresar una orden que vive dos horas. El
  veredicto sobre la hipótesis no depende de la tasa —compara cohortes, no
  cuenta— pero cualquier cifra de *cuánto* cuesta el no-llenado sí.

  **CONSTRUIDO el 14/10/2026, sin medir:** `scripts/medir_no_llenadas.py`
  simula la operación que no ocurrió —entrada **a mercado en la apertura**, con
  el stop y el target ya registrados, resuelta con el mismo `resolver_salida`
  del libro— y compara el reparto de cierres contra la cohorte que sí llenó.

  Dos decisiones de diseño, las dos para no favorecer al contrafactual:

  1. **La entrada va en la APERTURA, no en el límite.** El límite nunca se tocó;
     suponerlo inventaría un precio que no existió. La alternativa real a una
     límite es una orden a mercado.
  2. **Se lee el REPARTO DE CIERRES, no los dólares.** Con una entrada más alta
     la distancia al stop es mayor y producción habría dimensionado distinto.

  **UMBRAL DECLARADO ANTES DE MIRAR: 30 no-llenadas resueltas**, y el script
  **se niega a emitir veredicto** por debajo. Son ~82 señales al 36,4%, o tres o
  cuatro meses. Al escribirlo había **cuatro**: inventar un umbral menor con los
  datos en la mano era la presión que la disciplina existe para resistir. Es el
  mismo 30 que el libro sombra ya exige, no un número nuevo.

  **How to apply:** por debajo del umbral imprime lo descriptivo —el **hueco**
  de cada no-llenada, que es la evidencia del mecanismo— y nada más. Una
  operación sin resolver **no se cuenta**, y el reporte distingue *SIN VELAS*
  (falta el dato, se arregla refrescando la descarga) de *TODAVÍA ABIERTA* (el
  dato está, se arregla esperando): son acciones opuestas.

  **EL HUECO SE MIDE CONTRA LOS DOS DENOMINADORES, y no es cosmético.** El
  límite ya está 0,6% sobre la referencia, así que contra el límite solo se lee
  **al revés**. Medido el 14/10/2026 con las cuatro primeras:

  | | vs límite | vs referencia | contrafactual |
  |---|---|---|---|
  | NVDA 05/10 | +0,84% | **+1,44%** | stop, −18,39/acción |
  | MSFT 05/10 | +0,89% | **+1,50%** | abierta |
  | XOM 09/10 | +1,23% | **+1,84%** | abierta |
  | DIS 09/10 | +0,03% | **+0,63%** | abierta |

  Contra el límite, huecos de 0,03% a 1,23% parecen *"falló por milésimas"*.
  Contra la referencia, **tres de las cuatro pasaron la sesión entera por encima
  del 1,4%**: el precio se fue y no volvió. La misma medición con dos
  denominadores da conclusiones **opuestas**, y la equivocada estaba a una frase
  de entrar aquí como hallazgo.

  **Esto NO concluye nada sobre la hipótesis:** una sola resuelta, y fue a stop
  —la dirección contraria—. Lo que sí está medido es que el mecanismo tiene
  pinta de ser real. Faltan 29 resueltas.

  Las velas van en un directorio aparte (`datos-velas-recientes`, 1 año) **a
  propósito**: refrescar `datos-estudio` correría los índices y desalinearía
  `datos-estudio-confluencia`, que guarda la confluencia por índice de vela.
  Para esta medición solo hacen falta velas, no confluencia.

### M-15 · EL ESTUDIO MIDE 24 SÍMBOLOS Y PRODUCCIÓN OPERA 8

- **EL ESTUDIO MIDE 24 SÍMBOLOS Y PRODUCCIÓN OPERA 8.** Visto el 13/10/2026 al
  leer la cabecera de una corrida: `simbolos: 24 | AAPL, AMD, AMZN, BA, BAC, ...`.
  El universo se bajó a 8 el 05/10/2026 y **el `+863.260` sale de un universo
  tres veces mayor que el que el bot toca.**

  Es una brecha de fidelidad mayor que la del dimensionado, y estaba peor
  documentada: hasta hoy este archivo solo decía que el backtest corrió sin tope
  de posiciones.

  **How to apply:** `scripts/walkforward_multi.py` y
  `scripts/walkforward_enfriamiento.py` aceptan **`--solo-produccion`**, que lee
  los `enabled: true` de `config/symbols_config.yaml` —no una lista escrita a
  mano— vía `estudio.simbolos_de_produccion()`, atada por
  `tests/test_universo_del_estudio.py`. **No es el defecto, a propósito:** las
  cifras publicadas se midieron sobre los 24, y filtrar por omisión haría que una
  tabla nueva pareciera comparable con una vieja cuando no lo es. Las dos
  corridas imprimen un aviso cuando el filtro está puesto.

  **Salvedad al leer un resultado filtrado:** los 8 se eligieron por **sector y
  correlación, no por rendimiento**, así que medirlos no es medir la selección.
  Si se hubieran elegido por resultado, el filtro serviría para engañarse. Y con
  8 símbolos hay muchas menos operaciones: el resultado es **más ruidoso por
  construcción**, y una diferencia pequeña contra los 24 no significa nada.

  De paso se borró `cargar()` de `walkforward_multi.py`, idéntica a
  `estudio.cargar_datos`: dos cargadores habrían dejado el filtro en uno solo.

  **MEDIDO sobre los 8, la noche del 13/10/2026** (`--solo-produccion`, 24 → 8):

  | | limpio | diferido |
  |---|---|---|
  | optimizado por pliegue | +749.484 | **+521.661** |
  | producción fija | **+849.854** | +472.456 |

  1. **El orden entre ratios AGUANTA, 8 de 8**, en los dos escenarios y los dos
     umbrales. Y 3/5 le gana a 4/5 en los ocho cruces. Sobrevive a un universo
     tres veces menor, y eso es evidencia fuerte de que el orden no era un
     artefacto del universo grande.
  2. **"Producción fija le gana a optimizar por pliegue" SE DA VUELTA en el
     diferido:** la optimizada gana por 49.205 sobre ~500.000, un 10%, con 422
     operaciones.

  **Cómo leer el punto 2, y cómo NO leerlo.** No tumba la decisión de no
  optimizar por pliegue: esa se sostiene en los 24 símbolos con 360 pliegues y
  en el argumento de fondo. Lo que dice es algo distinto y nuevo: **el universo
  de producción, por sí solo, no alcanza para sostener esa conclusión.** Un
  tercio de la muestra y la comparación cambia de signo. Es información sobre la
  EVIDENCIA, no sobre la estrategia.

### M-16 · PREGUNTA ABIERTA, anotada el 13/10/2026: por qué R:B 4.0 y no 6.0

- **PREGUNTA ABIERTA, anotada el 13/10/2026: por qué R:B 4.0 y no 6.0.**
  El 6.0 le gana al 4.0 **en todas las corridas de hoy**, sin excepción: en los
  24 símbolos y en los 8, en limpio y en diferido, con umbral 3/5 y con 4/5.
  Ejemplo de los 8 en limpio: 4.0 da +849.854 con 422 operaciones y 6.0 da
  +1.191.488 con 360.

  Y **en ningún sitio está escrito por qué se paró en 4.0.** Este archivo
  documenta la contrapartida del 4.0 —el p90 de sostenimiento sube de 41 a 122
  días, y la peor operación perdió $94.312 con un presupuesto de $20.000 porque
  un hueco salta el stop— pero no registra la comparación contra el 6.0 ni la
  razón de no subir.

  **Why se anota como pregunta y NO como propuesta:** mirar esta tabla y subir
  el ratio sería exactamente el error del que trata media sección 6 — elegir el
  parámetro que gana en los datos que se acaban de mirar. El 6.0 sostiene las
  posiciones aún más tiempo que el 4.0, y esa contrapartida no está medida.

  Es el defecto recurrente del proyecto en una forma nueva: no una afirmación
  que se separó de lo que gobierna, sino **una decisión que gobierna dinero y
  nunca tuvo afirmación escrita.**

  **How to apply:** antes de tocar el ratio hace falta medir la contrapartida
  del 6.0 con la barra de soportabilidad —las cinco medidas, con bandas— igual
  que se hizo con el enfriamiento. Si nadie se acuerda de por qué fue 4.0,
  decidirlo de nuevo con una barra es más honesto que heredarlo sin razón; pero
  decidirlo mirando el P&L no.

  **CERRADA el 28/10/2026 (M-71):** medida con la barra y con bandas, NO PASA en
  3 de 4 cruces. El 4.0 se queda, con la razón escrita allí.

### M-17 · El reparto de ranuras: casi resuelto, y por una razón que conviene saber

- **El reparto de ranuras: casi resuelto, y por una razón que conviene saber.**
  Con 16 símbolos y tope de 8, quién entraba lo decidía el orden de llegada.
  Con **8 habilitados y tope de 8 el tope no puede morder por el lado de IB** —
  no hay novena posición posible—, así que el problema desapareció al reducir el
  universo, no al diseñar una regla.

  **Pero sí puede morder por una posición MANUAL:** `verificar_posiciones_simultaneas`
  cuenta `set(posiciones_ib) | set(posiciones_manuales)`, y TTWO en el broker secundario cuenta
  para el tope aunque esté `enabled: false`. Ocho de IB más TTWO son **nueve
  contra un tope de ocho**, y entonces el rechazo lo decide otra vez el orden de
  llegada. Es un caso, no una teoría: TTWO está declarada a mano hoy.

  El backtest corrió cada símbolo por separado y **sin tope**, así que el
  +863.260 no contempla nada de esto. Y hoy, en producción, el reparto lo
  resuelve Claude sin que nadie lo diseñara: rechaza el **87,5%** de las
  señales que califican (remedido el 22/10/2026; el "82%" que decía antes
  contaba `MANTENER` como aprobación).

### M-18 · El filtro de régimen está MEDIDO y NO adoptado

- **El filtro de régimen está MEDIDO y NO adoptado.** `src/analysis/regimen.py`
  (SPY sobre su media de N, elegido a priori) y el portón
  `ParametrosReplay.fechas_permitidas`. **`strategy.py` no lo consulta**: el bot
  real sigue sin filtro de mercado. Medido el 06/10/2026 con
  `scripts/walkforward_regimen.py`: corta 2022 (64 → 25) y el COVID (39 → 23),
  y **no toca febrero de 2018** (63 → 63). Coste de $231k a $539k.

### M-19 · Un portón por fecha DESPLAZA entradas, no las quita

- **Un portón por fecha DESPLAZA entradas, no las quita.** Es la medición más
  útil del 06/10 y vale para cualquier filtro de entrada futuro: en feb-2018 SPY
  estuvo por debajo de su media de 50 el **63%** del tramo —el filtro estuvo
  apagado la mayor parte del tiempo— y la racha se quedó en **63 operaciones**,
  solo estirada cinco días. Como el simulador no apila, bloquear una señal no
  gasta la capacidad del símbolo: el sistema entra el primer día que el portón se
  abre, y con el régimen parpadeando se abre constantemente. 2.528 señales
  bloqueadas produjeron 108 operaciones menos. **Por eso 2022 y el COVID sí
  mejoraron: fueron caídas sostenidas y el portón se quedó cerrado semanas, sin
  adónde desplazarse.**

### M-20 · Enfriamiento tras stop: construido, en medición

- **Enfriamiento tras stop: construido, en medición.**
  `ParametrosReplay.enfriamiento_tras_stop` bloquea un símbolo N sesiones después
  de salir por stop, contado desde la vela de **salida**. Solo tras STOP, nunca
  tras target. Lo mide `scripts/walkforward_enfriamiento.py` con plazos 5, 10, 21
  y 42. **Es una prueba del diagnóstico, no solo de la regla:** la anatomía mostró
  58 de 63 operaciones abiertas dentro de la ventana y 49 reentradas en esos
  cuatro meses, así que el mecanismo predice que feb-2018 debe bajar. Si no baja,
  el diagnóstico del desplazamiento era falso.

### M-21 · La barra de aceptación cambió el 07/10/2026, porque la anterior estaba mal medida

- **La barra de aceptación cambió el 07/10/2026, porque la anterior estaba mal
  medida.** Era "¿baja la racha perdedora máxima?", contada en operaciones, y se
  usó cuatro veces antes de que apareciera el defecto: **un filtro de entrada
  reduce el número de operaciones**, así que una racha de longitud fija es una
  fracción mayor de una actividad menor. `media 50 + enfriamiento 42` bajó la
  racha de 64 a 58 y parecía la mejor fila —P&L por encima del caso base, caída
  del 31,8% al 24,8%— y era la **peor de diez** en racha por operación: 7,02%
  contra 4,75%, porque lo hizo con 826 operaciones en vez de 1.348. Además
  estiraba la peor racha de 169 días a 311.

  Ahora manda `src/backtest/soportabilidad.py`: **cinco medidas, ninguna decide
  sola** — caída en % de equidad, dólares de la peor racha, días de la peor
  racha, días bajo el agua y racha por operación. Una candidata **PASA** solo si
  ninguna empeora; si mejora unas y empeora otras el veredicto es
  **INTERCAMBIO**, que es decisión del usuario y no del script. Las cinco se
  juzgan, no solo se imprimen: tener una columna en pantalla que el veredicto
  ignoraba fue el primer defecto del módulo.

### M-22 · PASA sobre el histórico completo no basta para adoptar

- **PASA sobre el histórico completo no basta para adoptar.** Se han mirado **17
  celdas** de la rejilla del enfriamiento en los mismos diez años. Aunque la
  región sea real, el punto que se eligiera de ella estaría elegido mirando el
  resultado. Falta validar hacia adelante.

### M-23 · La tolerancia de la barra se MIDE, no se declara

- **La tolerancia de la barra se MIDE, no se declara** (`src/backtest/tolerancia.py`,
  07/10/2026). La barra estricta convertía un continuo ruidoso en un binario que
  parpadeaba: en la rejilla el plazo 16 falló **solo** por 177 días de peor racha
  contra 169, el 12 solo por racha/operación 4,81% contra 4,75%, y el 13 por una
  sequía de 1.637 contra 1.632.

  El nulo es **"operar menos, al azar"**: se le quita a la referencia el mismo
  *número* de operaciones que descartó la candidata, pero elegidas al azar, 500
  veces, y la banda es el intervalo 5-95. Una diferencia dentro de la banda
  cuenta como igual. **Why:** toda candidata opera menos, y ese es justo el
  confuso que hizo falsa la barra anterior; si una candidata no bate a operar
  menos al azar, su mejora era el recuento y no la regla.

  Se **adelgaza** (descartar sin reemplazo, conservando orden y fechas) y no se
  remuestrea: un remuestreo con reemplazo reordenaría el tiempo y dejaría sin
  sentido `peor_racha_dias` y `dias_bajo_el_agua`. Parámetros declarados en el
  módulo antes de mirar resultados; semilla fija para que la banda se pueda citar.

### M-24 · EL RÉGIMEN Y EL ENFRIAMIENTO SOLO FUNCIONAN JUNTOS, y esto ya no es una hipótesis

- **EL RÉGIMEN Y EL ENFRIAMIENTO SOLO FUNCIONAN JUNTOS, y esto ya no es una
  hipótesis.** Relectura del 13/10/2026, con el dimensionado alineado y los
  cuatro veredictos, sobre los plazos 13-20:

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

  **Seis de ocho DAÑAN en solitario. Cero de ocho dañan combinado.**

  **Why es mejor evidencia que la meseta:** es un contraste entre dos
  poblaciones a lo largo de **todo el rango barrido**, no una celda elegida
  mirando el resultado. El enfriamiento por sí mismo es una regla que empeora la
  soportabilidad; con el portón del régimen delante deja de empeorarla en las
  ocho celdas. El mecanismo propuesto el 07/10 —el portón cierra en las caídas
  sostenidas, el enfriamiento impide la reentrada que el portón al parpadear
  permite— predice exactamente eso.

  Sigue sin ser prueba de que GANE dinero: cinco de las ocho combinadas son
  indistinguibles del azar. Lo que está medido es que **deja de dañar**.

  Historia completa en `docs/ROADMAP.md`: *"La meseta 14-19 no existía, y los
  bordes duros tampoco (13/10/2026)"*.

### M-25 · LOS LIBROS SOMBRA CAMBIAN DE UNIVERSO EL 20/10/2026

- **LOS LIBROS SOMBRA CAMBIAN DE UNIVERSO EL 20/10/2026.** El panorama pasó de
  vigilar 8 símbolos a 16 (ver §3), así que desde esa fecha los libros registran
  señales de los 8 deshabilitados también. **El ritmo se duplica** y con él la
  fecha en que llegan a sus 30 cerradas: de febrero de 2027 a diciembre de 2026.

  **Qué NO se rompe, y conviene saber por qué:** el libro dice medir *"la ventaja
  de la regla, no la del bot"* y corre sin tope de posiciones. La selección de
  uno-por-sector se hizo para la **cartera real** —el reductor de correlación y
  el reparto de plazas—, y el libro no modela ninguna de las dos. Para lo que el
  libro mide, 16 símbolos es **más** apropiado, no menos.

  Y acerca el libro al estudio en vez de alejarlo: **el walk-forward midió 24
  símbolos** (ver la entrada del universo 24-contra-8 más abajo). El libro estaba
  en 8; ahora está en 16. La brecha se estrecha.

  **Lo que sí hay que tener presente:** las operaciones nacidas antes del 20/10
  salen de 8 símbolos y las posteriores de 16. Para cualquier cifra por símbolo,
  son dos poblaciones; para las tasas agregadas —llenado, acierto, reparto de
  cierres— el símbolo no entra en el cálculo.

### M-26 · LOS LIBROS SOMBRA CAMBIAN DE TAMAÑO EL 12/10/2026

- **LOS LIBROS SOMBRA CAMBIAN DE TAMAÑO EL 12/10/2026.** Dimensionan a través
  del gestor de riesgo, así que las operaciones nacidas desde esa fecha llevan
  cantidades menores —entre un 7% y un 40%— que las anteriores.

  **Qué NO se ve afectado, y es casi todo lo que importa:** la tasa de llenado,
  la tasa de acierto, el reparto de cierres y el sostenimiento son
  independientes del tamaño.

  **Qué sí:** cualquier cifra en **dólares** del libro cruza dos reglas de
  dimensionado. Sumar el P&L de operaciones de antes y después mezcla dos
  poblaciones; para comparar en dinero hay que normalizar por el riesgo asumido
  de cada operación, que el libro ya guarda.

### M-27 · NO COMPARAR LOS CONTEOS DE LOS DOS LIBROS DURANTE LAS PRIMERAS SEMANAS

- **NO COMPARAR LOS CONTEOS DE LOS DOS LIBROS DURANTE LAS PRIMERAS SEMANAS.**
  Medido el 09/10/2026, primera sesión de la variante: registró **4 señales**
  (XOM, DIS, MSFT, KO) y el libro base solo **1** (KO). Parece al revés —la
  variante tiene dos portones extra— y la causa no es el filtro: **el base lleva
  vivas** AMD, CAT, XOM, GOOGL, NVDA, MSFT y DIS desde antes, y no apila; la
  variante nació vacía el 08/10, así que para ella esos símbolos están libres.

  **Why:** la diferencia de conteos en este periodo mide *cuándo empezó cada
  libro*, no la regla. Leerla como "el filtro deja pasar más" sería un error de
  interpretación con los números correctos delante.

  **How to apply:** `scripts/reportar_libro_sombra.py` acepta `--desde
  YYYY-MM-DD` desde el 12/10/2026, y acota el libro a las señales nacidas en o
  después de esa fecha. Leer los dos con la MISMA ventana:

  ```bash
  python3 scripts/reportar_libro_sombra.py state/libro_sombra.json --desde 2026-10-09
  python3 scripts/reportar_libro_sombra.py state/libro_sombra_variante.json --desde 2026-10-09
  ```

  **La ventana es necesaria pero NO suficiente.** Quita del base sus operaciones
  anteriores a la variante, pero NO quita de la variante sus entradas de arranque
  en frío: el 09/10 nació en **XOM, DIS y MSFT**, que el base tenía bloqueados
  por apilamiento, y esas tres caen DENTRO de la ventana y siguen sin contraparte.
  El conteo del 09/10 no se arregla con `--desde`.

  La comparación limpia es sobre señales nacidas **desde que el base cierre su
  cohorte anterior a la variante** —AMD, XOM, GOOGL, MSFT y DIS, vivas desde el
  02–08/10— o bien por símbolo. Hasta entonces: leer los dos libros por separado
  y no restar uno del otro.

  Un detalle del orden: `--desde` filtra ANTES de `--tope`, así que un tope
  simulado sobre la ventana subestima la presión por plazas —las operaciones
  excluidas ocupaban sitio de verdad—. El reporte se lee sin tope por defecto,
  así que solo importa si se combinan los dos flags.

### M-28 · La variante del libro sombra está CONSTRUIDA (08/10/2026) y corriendo en paralelo al libro base

- **La variante del libro sombra está CONSTRUIDA (08/10/2026) y corriendo en
  paralelo al libro base.** Su diseño se decidió el 07/10 antes de escribir
  código. Cuatro puntos, los cuatro cerrados:

  1. **Regla:** `media 50 + enfriamiento 16 sesiones`. Una sola, congelada.
  2. **Régimen con SOLO SESIONES CERRADAS:** cierre de SPY de ayer contra su
     media de 50 terminada ayer. **Why:** es estructuralmente idéntico al
     estudio —los dos valores salen de velas completas— con un día de retraso
     que queda documentado. Usar el precio actual mezclaría una observación
     parcial con un promedio cerrado y **el régimen podría voltearse entre
     pasadas del mismo día**: dos señales del mismo día bajo regímenes
     distintos, y no reproducible al re-correrlo.
  3. **Si SPY no se puede obtener, NO nace señal y se cuenta** en un contador
     propio. **Why:** un régimen asumido fabrica datos en silencio; un hueco
     contado se audita.
  4. **Archivo aparte,** `state/libro_sombra_variante.json`. **Why:** el libro
     base está acumulando una muestra que no hay que perturbar, y mezclar dos
     poblaciones invita a promediarlas.

  **RIESGO ABIERTO, sin verificar contra IB.** `crear_contrato` arma los
  símbolos no declarados con `primaryExchange="NASDAQ"`, y SPY es un ETF de
  **ARCA**. Si SMART no lo resuelve, la variante registraría "régimen
  desconocido" en cada pasada **para siempre, sin excepción ni alerta** — solo
  un contador subiendo, y la medición quedaría vacía sin que nada pareciera
  roto. Lo comprueba `scripts/verificar_indice.py`, que prueba **el camino del
  bot**; `descargar_indice.py` no sirve de prueba porque declara ARCA a mano.
  **Correrlo antes de confiar en lo que la variante registre.**

  **Lo que NO hizo falta construir:** SPY entra por `_obtener_historico` con
  `permitir_no_declarado=True`, que ya existe para símbolos fuera del universo.
  Caché de 4 horas, así que son 2-3 peticiones históricas por día contra un
  límite de 60 cada 10 minutos. La ventana de 6 meses del panorama ya cubre la
  media de 50. El enfriamiento sale de las propias operaciones de la variante
  (fecha de cierre + motivo STOP): no necesita estado nuevo.

### M-29 · DECISIÓN CONGELADA el 07/10/2026, antes de escribir el código

- **DECISIÓN CONGELADA el 07/10/2026, antes de escribir el código:** la variante
  del libro sombra medirá **`media 50 + enfriamiento 16 sesiones`**. **SE QUEDA**
  tras la relectura del 13/10/2026, y la razón escrita cambió.

  **LA MESETA 14-19 NO EXISTE, Y LOS BORDES DUROS NUNCA EXISTIERON.** Se dijo
  que 14-19 era un plateau contiguo con bordes duros en 13 y 20, y que los
  bordes probaban que la región era una estructura real y no ruido. Al releer
  con los cuatro veredictos, **13 y 20 salen `INDISTINGUIBLE`**: eran el mismo
  ruido que el resto. No eran bordes.

  El dato viejo ya no existe —aquella corrida no distinguía "empeora" de
  "indistinguible"— así que no se puede saber si los bordes de entonces también
  eran ruido. Lo que sí se sabe es que **la frase citaba como evidencia algo que
  no la daba.**

  Lo que hay de verdad en el rango 13-20 combinado: **tres celdas salen del
  ruido (16, 18, 19), cinco no, y ninguna daña.** No son contiguas: hay un hueco
  en el 17.

  **Why se queda el 16 de todas formas:** sigue dando `PASA`, así que nada
  obliga a cambiarlo — y elegir otro **con esta tabla delante** sería exactamente
  el error que la congelación existe para impedir. El 18 tiene mejores números
  en las cinco medidas (caída 20,3% contra 21,7%, −212.111 contra −226.918, 109
  días contra 118, sequía 1.473 contra 1.684, 3,60% contra 3,72%). Eso **no es
  razón para cambiar**: es la celda bonita de la tabla nueva, igual que el 16 lo
  fue de la vieja.

  **Lo que sostiene al 16 ahora, dicho con precisión:** es una de las tres
  celdas que salen del ruido en un rango donde ninguna configuración daña. Es
  más débil que "el centro de una meseta" y es lo que hay.

  Un detalle incómodo que conviene saber: el `PASA` del 16 convive con la
  **sequía más larga de las ocho** (1.684 sesiones, peor que la base de 1.557).
  Pasa porque la banda del azar de esa medida es `[868, 1.785]` y la absorbe. El
  veredicto es correcto; la holgura de esa banda es enorme.

  Historia completa en `docs/ROADMAP.md`: *"La meseta 14-19 no existía, y los
  bordes duros tampoco (13/10/2026)"* — incluye la tabla de los ocho plazos, por
  qué se ensancharon las bandas, y la tentación del plazo 18 que se rechazó.

  **Why congelarla antes:** elegir el plazo mañana, con la tabla delante, sería
  volver a elegir la celda bonita después de haber mirado más de veinte. La
  regla queda fija y lo que se mide es si acierta hacia adelante.

  **How to apply:** si al implementarla aparece la tentación de "probar también
  el 15 o el 17", esa es la señal de que se está repitiendo el error. Una sola
  variante, congelada.

### M-30 · El +4.490.705 se retiró el 07/10/2026 por no reproducible

- **El +4.490.705 se retiró el 07/10/2026 por no reproducible.** La tabla nueva
  está en `config/risk_config.yaml`, bajo `min_risk_reward_ratio`.

  Qué se arregló: `rejilla()` y `_fijo()` de `walkforward_multi.py` no fijaban
  `riesgo_por_operacion` ni `maximo_velas_en_posicion` y heredaban los defectos
  de `ParametrosReplay` —riesgo 0,02 y tope de 60 velas— mientras el comentario
  del YAML decía "sin tope de plazo". Ahora salen de `src/backtest/estudio.py` y
  solo barren umbral y ratio.

  Qué quedó sin explicar, y **no hay que inventarle una causa**: con el tope
  quitado, los conteos y aciertos reproducen la tabla citada al 1% (2.129 /
  1.647 / 1.292 / 1.127 contra 2.148 / 1.649 / 1.298 / 1.126), pero **los
  dólares no**: R:B 4.0 sale 5,2 veces menor y R:B 1.5 **cambia de signo**. Las
  mismas operaciones con distinto dinero, lo que descarta datos, pliegues y
  universo. `replay.py` no ha cambiado desde que se midió (518d4df es el último
  commit que lo toca) y sus defectos son idénticos, así que la causa no está en
  el repositorio.

  **Lo que sostiene la decisión del ratio es el ORDEN, que sí se reproduce**:
  monótono en los 8 de 8 escalones y en los dos escenarios de coste.

  `docs/ROADMAP.md` conserva el número viejo en su narración histórica, y así
  debe quedarse: es un registro de lo que se creyó entonces.

  Lo delató un conteo, no una sospecha: el YAML cita 2.148 operaciones con R:B
  1.5 y 1.298 con R:B 4.0; con el tope puesto, R:B 1.5 daba 2.144 —idéntico,
  porque con el target cerca la operación cierra antes de 60 velas— y R:B 4.0
  daba 1.445. **Solo divergía el 4.0, y esa asimetría es la firma del tope.**

### M-31 · Optimizar parámetros por pliegue PIERDE en el escenario realista

- **Optimizar parámetros por pliegue PIERDE en el escenario realista**
  (07/10/2026, 360 pliegues, 24 símbolos, 10 años):

  | diferido (60 pb) | |
  |---|---|
  | optimizado por pliegue | +465.594 |
  | producción fija | **+863.260** |
  | diferencia | **−397.667** |

  En el escenario limpio (5 pb) la selección gana +2.525.591, pero esta cuenta
  vive con 60. **Why:** es la evidencia más directa contra elegir parámetros
  mirando los datos, y encaja con todo lo medido el 06-07/10. Además, los
  +863.260 de producción fuera de muestra coinciden dentro del 2% con los
  +846.558 del sobre de dolor sobre el histórico completo — dos scripts
  independientes, caminos distintos, misma cifra.

### M-32 · `walkforward_multi.py`: etiqueta arreglada el 07/10/2026

- **`walkforward_multi.py`: etiqueta arreglada el 07/10/2026.** Imprimía `TOTAL
  producción 3/5 R:B 1.5` cuando `min_risk_reward_ratio` lleva semanas en
  **4.0**. Ahora su `produccion()` sale de `src/backtest/estudio.py` —atado al
  YAML por `tests/test_estudio.py`— y **la etiqueta se deriva de los parámetros
  en vez de escribirse a mano**, que es lo que impide que vuelva a mentir. Su
  fila de referencia cambia de valor: antes comparaba contra una configuración
  que ya no existía.

### M-33 · EL PRESUPUESTO DE RIESGO ES UN TECHO desde el 12/10/2026

- **EL PRESUPUESTO DE RIESGO ES UN TECHO desde el 12/10/2026.** El tamaño se
  calcula desde el **peor llenado posible** (`referencia × (1 + margen amplio)`)
  y no desde la referencia, así que la pérdida nunca supera el presupuesto.

      exceso sobre el presupuesto = deslizamiento de entrada / distancia del stop

  `RiskManager.margen_entrada()` devuelve siempre el margen **amplio** (0,6%).
  Sin `config_broker` cae a 0,6% por omisión: **olvidarse de cablearlo deja el
  sistema más conservador, nunca más expuesto.**

  **Los niveles NO se tocan.** Lo que se recorta es el tamaño, y muerde donde el
  riesgo era peor: 7% con un stop del 5%, hasta **40%** con el stop en su mínimo
  del 1,5%. **El riesgo informado también cambió** a propósito: antes decía 222
  dólares donde se arriesgaban 248.

  **`replay.py` dimensiona igual desde el 13/10/2026.** `estudio.py` expone
  `MARGEN_ENTRADA`, atado por `tests/test_replay_techo_de_riesgo.py` a
  `config.yaml → interactive_brokers.entry_limit_slippage_delayed_pct` — la
  misma clave que lee el ejecutor real. **Precondición:** el techo solo se
  sostiene mientras `deslizamiento_pct <= margen_entrada_pct`; por encima, esa
  orden no habría llenado en producción.

  **AL CITAR CUALQUIER CIFRA ANTERIOR AL 13/10/2026:** mide **otra regla de
  salida**, no solo otro tamaño. El estudio viejo **subestimaba el acierto y
  sobrestimaba el número de operaciones**, porque su stop se movía con el
  llenado. Se remidió el 13/10 dando **+948.560 con 874 operaciones y 31,4%**,
  y **esa cifra se retiró el 21/10/2026 por no reproducible** — ver la entrada
  de la tercera remedición más abajo. Lo que sigue en pie de aquel hallazgo es
  la DIRECCIÓN: el estudio viejo sobrestimaba el número de operaciones y
  subestimaba el acierto.

  **Las dos verificaciones que sostienen decisiones, PASADAS:** el orden entre
  ratios aguanta **8 de 8** (y 3/5 le gana a 4/5 en los cuatro), y producción
  fija le gana a optimizar por pliegue **en los dos escenarios** —antes solo en
  el diferido—. La tercera, la meseta, no sobrevivió: ver su entrada arriba.

  **CONFIRMADO EN PRODUCCIÓN el 15/10/2026, con un par antes/después.** Dos
  operaciones reales llenaron **exactamente en su precio límite** —el peor caso
  posible— una con cada regla:

  | | regla | límite = llenado | riesgo real | contra presupuesto ~$4.900 |
  |---|---|---|---|---|
  | UNH 12/10 | vieja | 383,0949 | **$5.468,26** | **+11,6% POR ENCIMA** |
  | XOM 13/10 | nueva | 174,6416 | **$4.896,90** | dentro, pegado al techo |

  Y el mismo día, DIS 13/10 llenó a 108,49 con límite 110,3984 —un 1,73% mejor—
  y arriesgó **$2.952**, un 40% POR DEBAJO del techo. Las dos mitades de la
  propiedad en un día: el peor llenado toca el techo sin pasarlo, y un llenado
  mejor queda por debajo.

  Si XOM hubiera nacido con la regla vieja habría dimensionado **696** acciones
  en vez de 606, y al llenar en su límite habría arriesgado **$5.624** —un 14,8%
  por encima—. **UNH es el defecto ocurriendo y XOM es el arreglo
  impidiéndolo**, con el mismo comportamiento de llenado y en la misma semana.

  **EL PEOR CASO NO ES UNA COLA, y eso cambia cómo valorar el arreglo.**
  `resolver_llenado` solo devuelve el precio límite exacto cuando la sesión
  **abrió por encima** y bajó a tocarlo; si abre por debajo, llena en la
  apertura, que es mejor. O sea que *llenado = límite* **es** el peor caso.

  **Frecuencia medida el 21/10/2026 sobre los 11 llenados del libro base: 4 en
  el límite exacto, un 36%** (XOM, GOOGL, MSFT y UNH; los otros siete llenaron
  mejor). Es frecuente y no una cola, y tiene sentido estructural: el límite
  está 0,6% sobre la referencia y un símbolo que califica con 3/5 indicadores
  alcistas tiende a abrir arriba.

  **CORRECCIÓN del 21/10/2026:** esta entrada decía **"3 de los 5 llenados de la
  variante"**, o sea un 60%, y de ahí insinuaba que el peor llenado era *la
  mayoría*. Eran los 5 de la variante —un subconjunto que comparte operaciones
  con el base y no es una muestra independiente— tratados como si fueran la tasa.
  Con los 11 del base es **36%**, y la ventana del 09/10 da 25%. La conclusión
  aguanta; el número no era el que se citó.

  **Why importa la frecuencia:** este archivo documentaba la MAGNITUD del recorte
  (7% con stop ancho, 40% con el mínimo) y no cuántas veces hace falta. Con un
  36% el defecto viejo no mordía en un caso raro: mordía en más de una de cada
  tres operaciones llenadas.

  Es un número que **no necesita 30 operaciones cerradas** para firmarse —es
  mecánica de llenado, no una ventaja de P&L— así que se puede leer mucho antes
  que el resto del libro sombra.

  Historia completa en `docs/ROADMAP.md`: *"El presupuesto de riesgo no se
  respetaba, y lo encontró una sola operación (09-12/10/2026)"* y *"El estudio
  medía otra regla de salida, y los dólares SUBIERON al arreglarlo
  (13/10/2026)"* — incluye el caso CAT, las tres salidas posibles y el error del
  tope del llenado.

### M-34 · CUARTO VEREDICTO: `INDISTINGUIBLE` (13/10/2026)

- **CUARTO VEREDICTO: `INDISTINGUIBLE` (13/10/2026).** `NO PASA` significaba
  dos cosas y la tabla no las distinguía: *alguna medida empeoró* y *ninguna
  cambió de forma demostrable*. La segunda ocurre cuando las cinco diferencias
  caen DENTRO de la banda del azar.

  Los cuatro veredictos de `comparar()`:

  | veredicto | significa |
  |---|---|
  | `PASA` | alguna mejora, ninguna empeora |
  | `NO_PASA` | alguna empeora, ninguna mejora |
  | `INTERCAMBIO` | mejora unas y empeora otras; **lo decide el usuario** |
  | `INDISTINGUIBLE` | ni mejoras ni empeoramientos; **no es un fracaso** |

  **Why:** "empeora" dice que la regla daña; "indistinguible" dice que no se
  puede afirmar nada. Con bandas anchas —y se ensanchan cuando hay menos
  operaciones— el segundo es el resultado más común y el más fácil de confundir
  con un fracaso.

  **CUIDADO al leer cualquier `NO PASA` anterior al 13/10/2026:** pudo haber
  sido `INDISTINGUIBLE`. Eso afectó a la evidencia de la meseta — ver su
  entrada arriba. Fijado por
  `test_cinco_mejoras_dentro_de_la_banda_son_indistinguibles`.

  Historia completa en `docs/ROADMAP.md`: *"La meseta 14-19 no existía, y los
  bordes duros tampoco (13/10/2026)"*.

### M-35 · "NO PUDE PREGUNTAR" DEJÓ DE SER "NO HAY NADA" (13/10/2026)

- **"NO PUDE PREGUNTAR" DEJÓ DE SER "NO HAY NADA" (13/10/2026).**
  `IBIntegration.obtener_posiciones` y `PositionManager.obtener_posiciones_ib`
  devuelven **`Optional[Dict]`**: `None` cuando no se pudo consultar, y un
  diccionario vacío **solo** cuando IB contestó "no hay ninguna".

  **Why:** un `{}` afirma "observé cero posiciones", y las dos comprobaciones
  que se apoyan en él fallan PERMISIVAS — `verificar_apilamiento` no ve la
  posición que ya existe y `verificar_posiciones_simultaneas` cuenta cero
  plazas. Un `risk_per_trade` respetado al dólar no sirve si el sistema abre la
  novena posición creyendo que es la primera.

  Tres caminos dan `None`: sin sesión, excepción de `ib.positions()`, y
  **discrepancia de cuenta** —el más grave, porque ahí los datos podrían ser de
  otra cuenta—.

  **La guarda que protege** es `RiskManager.calcular_tamano_posicion`, que
  rechaza `None` con `MotivoBloqueoRiesgo.SIN_DATOS_POSICIONES` antes de tocar
  el apilamiento, simétrica a la de `resumen_cuenta`. `hay_posicion_abierta`
  devuelve **`True`** ante lo desconocido; la dirección se verificó en sus tres
  llamadores (`strategy.py` 411 y 514, `trade_controller.py` 541).

  **How to apply:** lo que fijan las pruebas de
  `tests/test_posiciones_desconocidas.py` es la **DISCRIMINACIÓN**, no el
  bloqueo: que `{}` y `None` lleven a resultados distintos. Una prueba de solo
  "con `None` bloquea" seguiría verde si alguien hiciera que todo bloqueara
  siempre, y entonces el bot no abriría su primera posición nunca.

  **RUIDO ESPERADO:** durante el autorreinicio diario de la pasarela estos
  avisos salen **36 veces** (4 de `Lista de monitoreo sin datos` + 4 pasadas × 8
  símbolos de `sin datos: IB no devolvió`), y **cero en horario de mercado**.
  36 líneas a las 19:45 NY es lo normal; las mismas en sesión no lo son.

  **El riesgo que introdujo el cambio:** `evaluar_todas` construye su lista con
  `set(self.obtener_posiciones_ib())`, así que un `None` sin tratar haría
  `set(None)` y tumbaría el monitoreo con `TypeError`. Lo cubre
  `test_sin_sesion_evaluar_todas_no_revienta`. Coste aceptado: sin datos de IB
  la lista de monitoreo queda menor que la real.

  Historia completa en `docs/ROADMAP.md`: *""No pude preguntar" se leía como "no
  hay nada" (13/10/2026)"* — incluye el falso cierre de NVDA del 21/08, cómo lo
  delataron siete líneas iguales, y la prueba que fijaba una afirmación falsa.

### M-36 · LOS CLIENTIDS SE REPARTEN SIN CHOCAR, y ahora hay prueba (14/10/2026)

- **LOS CLIENTIDS SE REPARTEN SIN CHOCAR, y ahora hay prueba (14/10/2026).**
  IBGateway identifica cada cliente de API por su `clientId`, y **dos clientes
  con el mismo id se desalojan**: el segundo echa al primero. Si le pasa al bot
  en sesión, pierde la conexión y puede costarle un ciclo de entrada.

  Reparto actual —el inventario vivo lo imprime
  `tests/test_client_ids.py::test_el_inventario_queda_a_la_vista` con `-s`—:

  | id | quién |
  |---|---|
  | 1 | **el bot** (`config.yaml`) |
  | 77 | `verificar_modificacion_oca.py` |
  | 78 | `verificar_cierre_manual.py` |
  | 79 | `verificar_datos_de_mercado.py` |
  | 80 | `descargar_historico.py` |
  | 81 | `descargar_indice.py` |
  | 82 | `verificar_indice.py` (`CLIENT_ID_DIAGNOSTICO`) |
  | 83 | `medir_deriva_15min.py` |

  **Why hacía falta la prueba:** esto se cuidaba con comentarios y no funcionó.
  `descargar_indice.py` y `medir_deriva_15min.py` **compartían el 81**, y tres
  scripts decían *"distinto del 1 del bot y del 77 del script de OCA"* cuando ya
  había siete repartidos. Un comentario no verifica nada.

  **How to apply:** al añadir un script que se conecte a IB, declara
  `CLIENT_ID = <libre>` y corre `pytest tests/test_client_ids.py`. La prueba fija
  la **propiedad** —únicos, y ninguno el del bot— no el censo, a propósito:
  fijar la lista exacta haría que añadir un script honesto la rompiera y se
  actualizaría sin pensar.

  Un detalle del propio arreglo: la primera versión del patrón buscaba
  `^CLIENT_ID\s*=` y **se perdía** `CLIENT_ID_DIAGNOSTICO = 82`. Siete
  declaraciones de ocho, con un id capaz de colisionar sin que la prueba lo
  viera. **Una verificación con un hueco es peor que ninguna, porque da por
  cubierto lo que no mira.**

### M-37 · `src/backtest/` NO es todo código de estudio, y la excepción muerde

- **`src/backtest/` NO es todo código de estudio, y la excepción muerde.**
  `libro_sombra.py` hace `from src.backtest.replay import resolver_salida`, y
  `main.py` y `strategy.py` importan `libro_sombra`. O sea: **el bot carga
  `replay.py` al arrancar**, y `resolver_salida` resuelve stop y target del libro
  sombra EN PRODUCCIÓN.

  **Why importa:** invita a una generalización falsa. El 13/10/2026 se dijo
  cuatro veces "`replay.py` es solo del estudio, no hace falta reiniciar", y la
  conclusión era correcta por otra razón —el cambio no tocó `resolver_salida`—,
  no porque el módulo fuera ajeno al bot.

  **How to apply:** antes de dar por inocuo un cambio en `src/backtest/`,
  comprobar qué importa el runtime:

  ```bash
  grep -rn "from src.backtest" src/main.py src/trading/ src/broker/ src/risk/
  ```

  Hoy devuelve dos líneas, las dos de `libro_sombra`. Un cambio en
  `resolver_salida`, en `OperacionSombra` o en `avanzar` **sí** cambia
  producción; uno en `repetir_senales`, `ParametrosReplay` o `calcular_niveles`
  es inerte para el bot aunque el archivo se cargue.

### M-38 · EL CALENDARIO DE EARNINGS: INVESTIGADO el 14/10/2026, y el portón de entrada NO es viable. Decisión del usuario pendiente

- **EL CALENDARIO DE EARNINGS: INVESTIGADO el 14/10/2026, y el portón de
  entrada NO es viable. Decisión del usuario pendiente.**

  Motivación legítima: la peor operación del estudio perdió **$94.312 con un
  presupuesto de $20.000** porque un hueco de apertura salta el stop, y los
  earnings son el generador de huecos más predecible que hay. Es el único sitio
  donde el presupuesto de riesgo no es un techo.

  **Por qué un portón de ENTRADA no puede funcionar aquí, en una cuenta:** los
  anuncios van cuatro veces al año, unas **63 sesiones** entre uno y otro. El
  sostenimiento con R:B 4.0 es **mediana 23 sesiones y p90 de 122**. Una
  operación en el p90 **cruza unos dos anuncios**, y la mediana tiene ~36% de
  cruzar uno (23 de 63). No hay fecha de entrada que lo evite.

  Bloquear entradas no quita la exposición: la **DESPLAZA**. Es exactamente lo
  medido en feb-2018 con el filtro de régimen —2.528 señales bloqueadas y la
  racha intacta en 63— y vale igual para cualquier portón por fecha.

  Lo que sí la quitaría es una regla de **SALIDA** (cerrar antes del anuncio), y
  eso rompe la tesis del R:B 4.0, que depende de sostener mucho tiempo. Es un
  cambio de estrategia, no un filtro.

  **La fuente de datos, por si se retoma: EDGAR sirve y es gratis.** Sin clave,
  un JSON por símbolo en `data.sec.gov/submissions/CIK##########.json`, historia
  hasta 1994 para registrantes estables. La fecha del anuncio es el **8-K que
  precede por uno a tres días a cada 10-Q o 10-K** — se deriva del JSON sin
  parsear documentos. Los 24 símbolos del estudio mapean a CIK en
  `sec.gov/files/company_tickers.json`.

  **LA TRAMPA, medida y no supuesta:** el mapa de tickers da el registrante
  **ACTUAL**, no el histórico. `XOM` resuelve a *ExxonMobil Holdings Corp* (CIK
  2115436), creado en 2026: **34 presentaciones y un solo 10-Q**. `DIS` resuelve
  a un CIK que empieza en 2018, dos años corto para el estudio. Un descargador
  ingenuo habría dejado el calendario de XOM casi vacío y **la regla nunca se
  habría aplicado a uno de los ocho símbolos, sin error ni aviso**. Quien lo
  construya tiene que resolver CIK predecesores y **negarse** ante un símbolo
  cuya historia no cubra la ventana, en vez de devolver un calendario corto.

### M-39 · UN HUECO A LA BAJA DEJA EL STOP A DISTANCIA DE RUIDO (medido el 20/10/2026). Defecto real, sin arreglar, y es el ESPEJO del techo de riesgo

- **UN HUECO A LA BAJA DEJA EL STOP A DISTANCIA DE RUIDO (medido el
  20/10/2026). Defecto real, sin arreglar, y es el ESPEJO del techo de riesgo.**

  El caso, del libro sombra:

  ```
  NVDA 2026-10-14   referencia 226,0300   límite 227,3862
                    llenado    215,3000   (−5,32% vs el límite)
                    stop       214,8462   margen real 0,21%
                    cerrada por stop en 1 sesión, −176,53
  ```

  **El validador aprobó un stop al 4,95% de la referencia**, dentro de su banda
  de 1,5%–8%. El llenado llegó un 5,32% por debajo del límite —hueco a la baja en
  la apertura— y la distancia real al stop quedó en **0,21%: siete veces por
  debajo del suelo**. Y ese suelo existe por lo que dice su propio comentario:
  *"por debajo del suelo se ejecutaría por ruido"*. Murió en una sesión.

  **El mecanismo es contraintuitivo, y por eso no se vio antes.** Un llenado más
  bajo parece mejor precio. Pero el stop está ABAJO y **no se mueve** —se aprobó
  desde la referencia— así que **llenar más abajo ACERCA al stop**. La posición
  nace sin sitio.

  | | llenado | consecuencia |
  |---|---|---|
  | techo de riesgo (12/10) | **por encima** de la referencia | el riesgo supera el presupuesto |
  | esto (20/10) | muy **por debajo** | el stop queda a distancia de ruido |

  **Frecuencia: 1 de 10** llenados del libro base. Los otros márgenes van de
  2,67% a 7,09%, todos en banda.

  **EL DAÑO NO ES LA PÉRDIDA, son $176 contra un presupuesto de $4.878.** El
  daño es que **contamina la medición que el libro sombra está acumulando**:
  aporta una derrota a la tasa de acierto y un `stop` al reparto de cierres,
  cuando es una entrada que no debió existir. Y gasta una de las ocho plazas más
  la capacidad de no-apilamiento del símbolo.

  **La regla se DERIVA, no se elige** — y eso la separa del enfriamiento o del
  calendario de earnings, que exigían un parámetro:

      el llenado no puede quedar por debajo de  stop / 0,985

  Sale del suelo del 1,5% que ya está declarado y medido en
  `config/risk_config.yaml`. Para NVDA el mínimo aceptable era **218,12** y
  llenó a **215,30**. No hay nada que barrer.

  **Why NO está implementado:** cambia qué opera el bot, y este proyecto no
  adopta reglas sin medirlas en el backtest. Lo que hay que medir no es si mejora
  el P&L sino **cuántas entradas descarta y si las descartadas eran
  perdedoras**, porque el argumento es de mecanismo: una posición fuera de la
  banda del validador no debería existir.

  **Y EL PLAN QUE ESTABA ESCRITO AQUÍ ERA IMPOSIBLE (corregido el 22/10/2026).**
  Decía que `replay.py` puede medirlo "añadiendo el piso al modelo de llenado".
  **No puede: el simulador no tiene un modelo de llenado capaz de producir un
  hueco a la baja.** El llenado y el stop salen de la MISMA referencia —la
  apertura de la vela de entrada— y `calcular_niveles` recorta la distancia a la
  banda, así que el margen es algebraico y no depende de los datos:

      margen = (llenado − stop) / llenado = (s + d) / (1 + s)

  con `s` el deslizamiento y `d ≥ 1,5%`. La **cota inferior**, en el escenario
  limpio, es **1,5492%** — por encima del suelo. **El piso no puede morder
  nunca.**

  **CONFIRMADO EMPÍRICAMENTE el 22/10/2026** sobre los 24 símbolos, diez años y
  **1.215 operaciones**: margen mínimo **1,5683%** (KO 2017-07-24), contra un
  suelo de 1,5%. Ninguna entrada fuera de banda.

  **Y el mínimo medido NO es la cota, que es el matiz útil.** 1,5683% implica
  `d ≈ 1,519%`: o sea que **el recorte del stop nunca llega a morder por abajo
  en estos datos** —lo que pide el ATR ya supera el suelo, por poco, incluso en
  el caso más apretado—. La invariante se sostiene con un colchón que no viene
  del `max(minima, ...)` sino de la propia volatilidad del universo. Si entrara
  un símbolo mucho más tranquilo, el recorte sí mordería y la cota de 1,5492%
  pasaría a ser el número real. Al citar esto: 1,5492% es cota, 1,5683% es lo
  medido hoy, y **se enunció mal la primera vez** —como si la cota fuera el valor
  alcanzado—.

  **Why importa, y es el defecto de la prueba tautológica dentro de un plan:**
  implementarlo tal como estaba descrito habría descartado **cero** entradas en
  todas las corridas, y "cero descartadas" se lee como *"la regla es inocua, se
  puede adoptar"* cuando significa *"el simulador no puede expresar la
  condición"*. Es el mismo error que hizo falsa la primera versión del techo de
  riesgo, que se cumplía por construcción.

  **Lo fija `tests/test_hueco_a_la_baja_no_es_medible_en_replay.py`**, y su
  propósito es inusual: **ponerse roja es la buena noticia**. Marca el día en que
  alguien dé a `replay.py` un modelo de llenado y la medición se desbloquee.

  Un detalle de esa prueba que conviene saber si se toca: **sus velas son
  estrechas a propósito** (rango ~0,4%), para que `2 × ATR` quede por debajo del
  suelo y el recorte muerda por abajo. La primera versión usaba caídas de 103 a
  60; el ATR se disparaba, el stop se pegaba a su TECHO del 8%, y los dos
  mutantes que importan **sobrevivieron**. La prueba era tautológica y se vio al
  mutar, no al escribirla.

  **DESBLOQUEADO EL 22/10/2026: `replay.py` tiene modelo de llenado** detrás de
  `modelo_de_llenado`, así que la condición ya se puede producir. La prueba de
  arriba sigue verde porque el flag **no es el defecto**; con él puesto, el
  llenado viene de la vela y puede caer dentro del suelo.

  **PRIMEROS NÚMEROS, sobre 24 símbolos y diez años:**

  | escenario | nacidas fuera de banda | de ellas perdedoras |
  |---|---|---|
  | limpio, R:B 1.5 / 4.0 | 1,7% (43) / 1,3% (16) | 74% / 69% |
  | diferido, R:B 1.5 / 4.0 | 1,6% (41) / 1,0% (13) | 76% / 69% |

  §6 pedía exactamente esto: *"cuántas entradas descarta y si las descartadas
  eran perdedoras"*. La respuesta es **pocas —del 1,0% al 1,7%— y casi todas
  perdedoras, entre el 69% y el 76%**, consistente en los cuatro cruces.

  **MEDIDA CON SOPORTABILIDAD EL 22-23/10/2026, Y NO SE ADOPTA NINGUNA
  VARIANTE.** Se midieron los tres tratamientos del mismo caso, con el nulo de
  `tolerancia.bandas_por_azar` —"operar menos, al azar"— siempre que la candidata
  opere menos:

  | tratamiento | R:B 1.5 | R:B 4.0 |
  |---|---|---|
  | `descartar` (no tomar la entrada) | INDISTINGUIBLE | INDISTINGUIBLE |
  | `recalcular` (niveles desde el precio pagado, solo aquí) | **NO PASA** | INTERCAMBIO |

  **`descartar` no se ve, y la razón es el VOLUMEN, no la calidad.** Toca 13 a 42
  operaciones de 1.251 a 2.620. El 69-76% de perdedoras sonaba a favor y es **la
  tasa base**: con R:B 4.0 el reparto ya es 344 target contra 907 stop, o sea
  ~72% perdedoras. Un 69% está **por debajo** de la base.

  **`recalcular` es peor o un intercambio.** En R:B 1.5 empeora la caída de
  equidad de forma demostrable; en 4.0 mejora la racha por operación y empeora la
  caída y los días bajo el agua.

  **EL DATO MÁS LIMPIO DE TODOS: los dólares y los días de la peor racha salen
  IDÉNTICOS en los seis cruces** (−94.560 / 20 y −169.822 / 155). Ninguna de las
  operaciones que estas reglas tocan estaba en la peor racha. **Lo que descartan
  no es el dolor.**

  **How to apply: la barra de soportabilidad es el instrumento EQUIVOCADO para
  una regla que toca el 1% de las operaciones**, y eso no se arregla con más
  datos: las cinco medidas son agregadas y 13 operaciones no mueven un agregado
  de 1.251. Los veredictos se mueven en la tercera cifra significativa y la
  etiqueta cambia con decisiones de método. Para una regla así hace falta un
  argumento de mecanismo, no un agregado.

  **DOS OBSTÁCULOS CONCRETOS DE `recalcular`, encontrados al medirla:**

  1. **Deja el margen EXACTAMENTE en el suelo**, así que la comparación cae en el
     borde de la banda y la coma flotante decide: salió
     `0.014999999999999994` contra `0.015`. Es el mismo filo que §7 documenta —*"el
     validador rechazaba el 49,5% de los niveles que el propio generador
     producía, por coma flotante en el borde de la banda"*— y una implementación
     real tendría que tolerarlo igual.
  2. **Desplaza la población.** Mover el stop cambia cuándo sale la operación,
     eso cambia cuándo se libera el símbolo, y eso cambia qué señales posteriores
     caben: 2.618 contra 2.620 en un ratio y **1.253 contra 1.251** en el otro,
     en direcciones opuestas. No es una sustitución limpia de niveles.

  Y rompe un principio declarado: *"un stop fuera de los límites duros invalida
  la recomendación completa; **nunca se ajusta en silencio**"*. Esto lo ajusta.

  **RECOMENDACIÓN: quedarse en `permitir`, que es lo que el bot hace hoy.**
  `descartar` no compra nada medible y tiene el problema de que en produccion el
  precio de llenado se conoce **después** de llenar —habría que cerrar al
  instante, con comisiones de ida y vuelta que esta simulación **no cobra**—.
  `recalcular` es peor en un ratio y un intercambio en el otro, además de los dos
  obstáculos de arriba.

  **El coste de `permitir` sigue siendo real pero NO es de rendimiento:**
  contamina la muestra que el libro sombra acumula, aportando una derrota a la
  tasa de acierto y un `stop` al reparto de cierres. Y eso **ya está tratado** sin
  cambiar lo que el bot opera: el reporte avisa de cada nacimiento fuera de banda
  y `--sin-fuera-de-banda` permite leer las estadísticas sin ellas.

  **DOS ERRORES DE MÉTODO MÍOS EN ESTA MEDICIÓN, por si el patrón sirve:** se
  introdujo un umbral —solo aplicar bandas si la reducción pasaba del 1%— y
  **empeoró** el resultado: `descartar` en R:B 4.0 cayó al 0,56% (descarta 13
  entradas pero el conteo solo baja 7, por desplazamiento) y sin bandas su
  veredicto pasó de INDISTINGUIBLE a INTERCAMBIO. **Las bandas son más
  conservadoras**, no menos. Y se diagnosticó el `NO PASA` de `recalcular` como
  artefacto de una banda degenerada: no lo era, sin bandas sale el mismo
  veredicto. Las dos correcciones van en el código del script.

  **Y un sesgo a tener delante al leerlo:** estas cifras salen del modelo de
  llenado con velas **diarias**, que subestima el no-llenado 4-6 veces (ver la
  entrada de la hipótesis de las no llenadas). Las nacidas fuera de banda son el
  espejo —huecos a la **baja**— y no hay razón para suponer que ese sesgo las
  afecte igual. Nadie lo ha medido.

  Mientras ninguna esté, la regla está **derivada pero sin medir**, que no es lo
  mismo que "pendiente de implementar".

  **How to apply: el reporte lo delata solo desde el 20/10/2026.**
  `reportar_libro_sombra.py` avisa de cada operación nacida fuera de banda, con
  su margen y cuánto llenó bajo su límite. El suelo sale de
  `min_stop_distance_pct`, **copiado** en el script y atado por
  `test_el_suelo_del_stop_sale_del_yaml_que_gobierna` — copiado porque el
  reporte no importa `yaml` ni `pandas` y por eso corre con `python3` a secas en
  el droplet; leerlo obligaría al venv y rompería el comando de diario.

  **Solo se comprueba el SUELO, nunca el techo.** Un llenado en el límite con el
  stop en su distancia máxima da `(0,006 + 0,08) / 1,006 = 8,55%`, sobre el 8% y
  **legítimo**: es el margen del límite sumándose a la distancia. Avisar de eso
  convertiría el peor llenado normal —que ocurre en la mitad de los casos— en
  una alarma.

  **Y hay `--sin-fuera-de-banda`** para leer las estadísticas sin ellas. Es la
  tercera lente del mismo registro crudo, junto al tope y la ventana: sin el
  flag se mide **lo que el bot hizo**; con él, **la estrategia sin las entradas
  que no debieron existir**. Las dos son legítimas y el script no elige — la
  misma resolución que el tope de posiciones ya tenía.

  Dos detalles del flag que no son cosméticos:

  * **Excluye DESPUÉS del tope**, al revés que `--desde`. Estas operaciones
    ocuparon plaza de verdad, así que el tope las cuenta —que es cierto— y las
    estadísticas no —que es lo que se quiere—. `--desde` filtra antes y por eso
    subestima la presión por plazas; aquí no hace falta ese compromiso.
  * **El filtro SE ANUNCIA** (`SIN LAS QUE NACIERON FUERA DE BANDA: n`). Un
    filtro que no dice cuántas quitó deja la cifra limpia indistinguible de no
    haber tenido el defecto nunca. Lo fija
    `test_el_filtro_SE_ANUNCIA`, y el mutante que excluye en silencio lo rompe.

  La columna del margen no existía en ninguna parte hasta hoy: **el validador
  comprueba la banda contra la referencia y nadie comprobaba si seguía
  cumpliéndose contra el precio pagado.** El dato estaba en el JSON desde el
  14/10 y se podía calcular a mano — el defecto vivió seis días porque ningún
  reporte lo restaba.

  **Corrección del orden, 28/10/2026.** `medir_piso_del_llenado.py` entregaba
  la cartera ordenada por fecha de ENTRADA, y `soportabilidad.medir` la exige por
  SALIDA (no reordena). Re-medido por salida, con la referencia de R:B 4.0
  cuadrando exacto con la de M-71 (18,0%, −293.096 / 183 días, 844 bajo el agua):

  | tratamiento | R:B 1.5 | R:B 4.0 |
  |---|---|---|
  | `descartar` | INDISTINGUIBLE | INDISTINGUIBLE |
  | `recalcular` | **INDISTINGUIBLE** (era NO PASA) | INTERCAMBIO |

  Cambia uno de los cuatro: `recalcular` en 1.5 ya no empeora la caída de forma
  demostrable. **La recomendación no cambia: `permitir`.** `recalcular` pasa de
  "peor o intercambio" a "indistinguible o intercambio", y sus dos obstáculos y
  el principio que rompe siguen ahí. **El dato más limpio aguanta con las cifras
  nuevas:** la peor racha sale idéntica en los seis cruces, −134.864 / 50 días en
  1.5 y −293.096 / 183 en 4.0. Eran −94.560 / 20 y −169.822 / 155: el orden por
  entrada subestimaba los dólares de la peor racha 1,4-1,7 veces.

### M-40 · LA CONFIGURACIÓN LLAMADA "PRODUCCIÓN" NO DECLARABA DOS DE SUS DIECISÉIS CAMPOS (21/10/2026)

- **LA CONFIGURACIÓN LLAMADA "PRODUCCIÓN" NO DECLARABA DOS DE SUS DIECISÉIS
  CAMPOS (21/10/2026).** `estudio.parametros_de_produccion` promete en su
  docstring que *"cada valor se declara explícitamente, también los que coinciden
  con el defecto"*, con la razón al lado: confiar en el defecto fue el error que
  hizo falsa la primera versión del sobre de dolor. **La promesa era falsa en
  `deslizamiento_salida_pct` y `dias_de_evaluacion`**, y lo delató contarlos a
  mano, no una prueba.

  Es el defecto recurrente del proyecto en su forma más pura: una promesa en
  prosa, **dentro del módulo que existe precisamente para que no haya copias
  divergentes de lo que gobierna**, sin nada que la verificara.

  **1. `deslizamiento_salida_pct`: ARREGLADO, y cambia los dólares.** Quedaba en
  `None`, que `replay.py` resuelve usando el deslizamiento de **entrada**. O sea
  que el estudio cobraba la deriva del dato diferido —0,6%— también en las
  salidas por **stop y por plazo**, un factor **6** sobre el 0,001 que el reporte
  del libro sombra aplica. Y contra un argumento que el proyecto **ya tenía
  escrito** en `tests/test_backtest_replay.py:516`: *"la deriva del dato diferido
  encarece la ENTRADA, no el stop ya puesto"*. El parámetro existía con su razón
  redactada y la configuración hacía lo contrario.

  Ahora `estudio.DESLIZAMIENTO_SALIDA = 0.001`, atado al reporte por
  `test_el_deslizamiento_de_salida_coincide_con_el_reporte`.

  **Y se declara como SUPUESTO, no como medición** — la distinción es la mitad
  del arreglo. El 0,001 entró en el reporte con el argumento de que *"un stop se
  convierte en orden a mercado al tocarse y no garantiza precio"*: cierto, y
  **ningún número lo respalda**. Es el mismo compromiso de copia que
  `SUELO_DISTANCIA_STOP`, con una diferencia que conviene no perder: aquel suelo
  está medido y vive en el YAML; este no.

  **CONSECUENCIA: las cifras en dólares anteriores al 21/10/2026 cobran el
  deslizamiento de entrada en stop y plazo.** Hace falta una **tercera
  remedición** para citarlas con esta configuración.

  **DÓNDE VIVEN LOS DATOS DEL ESTUDIO, que no estaba escrito en ninguna parte:
  en `~/ib-bot/` del droplet, NO en el repositorio ni en `~/ib-bot/app/`.**

  ```
  /home/trader/ib-bot/datos-estudio              velas diarias, 10 años
  /home/trader/ib-bot/datos-estudio-confluencia  confluencia POR ÍNDICE de vela
  /home/trader/ib-bot/datos-estudio-indice       SPY, para el filtro de régimen
  /home/trader/ib-bot/datos-velas-recientes      1 año, para medir no-llenadas
  ```

  Es la misma distinción que §4 ya hace para el despliegue —`~/ib-bot` es la casa
  de IBC y del venv, `~/ib-bot/app` es el código que corre— y vale igual para
  los datos. **CORRECCIÓN del 21/10/2026:** esta entrada dijo primero que había
  que *redescargar* las velas. Falso, y el error fue de inferencia: no estaban en
  el checkout local y de ahí se saltó a que no existían. Buscar en el droplet
  antes de proponer 24 peticiones a IB habría bastado.

  **How to apply:** la remedición se corre EN el droplet, apuntando a esos
  directorios, y sin `--solo-produccion` —así se midieron las cifras publicadas
  y así son comparables (ver la entrada del universo 24-contra-8)—:

  ```bash
  cd /home/trader/ib-bot/app
  nohup ~/ib-bot/venv/bin/python scripts/walkforward_multi.py \
      ~/ib-bot/datos-estudio ~/ib-bot/datos-estudio-confluencia \
      > ~/remedicion.log 2>&1 &
  ```

  `nohup` porque es una corrida larga —360 pliegues, 24 símbolos, 10 años— y un
  corte de SSH la mataría a media faena. Conviene con el mercado cerrado: el
  bucle del bot es de un hilo y comparte CPU.

  Dirección predecible —un
  coste de salida 6 veces menor hace las pérdidas más pequeñas, así que los
  dólares deberían **subir**— y la magnitud no. El orden entre ratios no debería
  moverse, porque el cambio es un coste común a todas las filas; eso **también
  hay que verificarlo, no suponerlo**.

  **2. `dias_de_evaluacion`: NO se arregla poniendo el valor, y la tentación
  obvia es falsa.** Quedaba en `None`, que su propia documentación llama *"el
  escenario contrafactual"*. Producción tiene dos ciclos (`src/main.py`):
  pre-análisis el viernes 15:00 (`dias_semana=[4]`) y pre-market el lunes 08:20
  (`dias_semana=[0]`). Parece que basta `frozenset({0, 4})`. **Es falso por dos
  lados**, porque el portón filtra el día de la vela de **señal** y
  `repetir_senales` entra siempre en la vela **siguiente**:

  | señal | entrada | corresponde a |
  |---|---|---|
  | viernes (4) | lunes | el ciclo del **LUNES** (ref = cierre del viernes). **Fiel.** |
  | lunes (0) | martes | **un ciclo que no existe.** |

  Y el ciclo del viernes entra el **mismo viernes** —el YAML lo dice al medir su
  vigencia: *"ref = precio de las 15:00, cierre a las 16:00"*, la ventana de 2h
  vence al cierre— así que con entrada en la vela siguiente **no hay día de la
  semana que lo exprese**. Poner `{0, 4}` añadiría entradas de martes inventadas
  y seguiría sin modelar el viernes: cambiaría la población sin ganar fidelidad.

  **Queda como brecha de fidelidad DECLARADA:** con `None` el simulador evalúa
  los cinco días hábiles y trata cada uno como un ciclo de lunes, **~2,5 veces la
  cadencia real**. El valor se pasa **explícito** aunque valga `None`, y eso no
  es cosmético: su valor correcto coincide con el defecto **por razones
  distintas**, así que mirar el objeto construido nunca habría visto el hueco.

  **RESUELTO el 21/10/2026, y la resolución ya estaba escrita en este archivo.**
  Es el MISMO dilema del universo 24-contra-8 —medir sobre más datos o sobre lo
  que el bot toca— y se resuelve igual: **un flag opcional que NO es el
  defecto**, con aviso impreso al usarse.

  * `estudio.CADENCIA_REAL = frozenset({4})`, con el mecanismo escrito al lado.
  * `walkforward_multi.py --cadencia-real`, hermano de `--solo-produccion`.
  * El defecto sigue en `None`: filtrar por omisión haría que una tabla nueva
    pareciera comparable con una vieja cuando no lo es.

  **Why `{4}` y no `{0, 4}`** —la respuesta intuitiva, y es falsa—: el portón
  filtra el día de la vela de SEÑAL y la entrada va en la SIGUIENTE, así que una
  señal de lunes entraría el **martes**, que no es ningún ciclo. Lo fija
  `test_la_cadencia_real_es_solo_el_viernes`, y el mecanismo lo fija
  `test_una_senal_del_viernes_entra_el_lunes` — que se pone roja si alguien hace
  que `repetir_senales` entre en la misma vela, porque entonces el argumento
  caduca.

  **CÓMO LEER UNA CORRIDA CON `--cadencia-real`, declarado antes de tener los
  números:** con **1/5 de los días de evaluación** es más ruidosa por
  construcción —el mismo aviso que ya lleva el filtro de 8 símbolos, aquí peor—.
  Una diferencia pequeña contra el defecto **no significa nada**, y que la
  cadencia fiel salga mejor **NO es razón para adoptarla**. Lo que mide es si la
  regla aguanta a la cadencia del bot, no cuál de las dos gana.

  Los tres constructores del script la propagan —rejilla, producción y fija— y lo
  fija `test_los_tres_constructores_del_estudio_la_propagan`: uno que no la
  propagara mediría otra cosa en silencio dentro de la misma tabla, que es el
  defecto que este script ya tuvo con `riesgo 0,02` y el tope de 60 velas.

  **EL FLAG SE ANUNCIÓ SIN FILTRAR NADA, Y LA PRUEBA NUEVA NO LO VIO
  (21/10/2026). Arreglado el mismo día, al correrlo.** La primera versión añadía
  el parámetro a las tres funciones, parseaba el flag e imprimía el aviso — y
  **las cuatro llamadas de `main` pasaban solo el deslizamiento**, así que
  `cadencia` se quedaba en su defecto `None`.

  **El daño no fue dejar de filtrar: fue que el aviso salió igual.** La corrida
  imprimió *"CADENCIA REAL: señales solo en [4]"* y dio **+1.969.816 limpio con
  42 de 360 pliegues inelegibles — idéntico, cifra por cifra, a la corrida sin
  flag**. Leída sin comparar, esa tabla dice *"la cadencia real no cambia
  nada"*: una conclusión falsa con los números correctos delante. **Una
  etiqueta que miente es peor que no tenerla.**

  **Lo delataron dos predicciones declaradas antes de lanzar** —las operaciones
  debían caer a ~1/5 y los pliegues inelegibles subir mucho—. Las dos falsaron
  de golpe, y por eso se vio en la primera tabla en vez de en una conclusión.
  Declarar qué debe pasar **antes** de correr es lo que convirtió un número
  plausible en un defecto visible.

  **Y la prueba que lo cubría tenía el hueco clásico:**
  `test_los_tres_constructores_del_estudio_la_propagan` llama a las tres
  funciones **directamente** con el argumento, así que prueba que PUEDEN
  propagarlo — no que `main` lo ENTREGUE. Los cinco mutantes de entonces
  murieron todos y ninguno vio esto: atacaban las funciones, nunca las llamadas.

  **El arreglo tiene dos capas, y la segunda es la que importa:**

  1. Las cuatro llamadas pasan `cadencia`, atado por
     `test_main_ENTREGA_la_cadencia_a_cada_constructor` (recorre el `ast` de
     `main` y exige el argumento en cada llamada a los constructores).
  2. **El aviso se DERIVA de unos `ParametrosReplay` ya construidos**, no del
     flag: `produccion(DESLIZAMIENTO_DIFERIDO, cadencia).dias_de_evaluacion`.
     Así, si una llamada futura deja de propagar, **el aviso desaparece en vez
     de mentir** — que es el modo de fallo correcto. Es la misma resolución que
     `etiqueta_de`, cuya versión a mano decía "producción 3/5 R:B 1.5" con el
     ratio llevando semanas en 4,0. Lo fija
     `test_el_aviso_de_cadencia_SE_DERIVA_de_los_parametros`, y ese mutante
     **sobrevivió a la primera ronda**: se añadió la prueba al verlo vivo.

  **How to apply: lo que lo impide ahora no es haber puesto los dos campos, sino
  `test_produccion_declara_todos_los_campos`.** Recorre
  `dataclasses.fields(ParametrosReplay)` y exige que estén **todos**, leyendo la
  llamada con `ast` y no la instancia devuelta —un campo omitido que coincide con
  su defecto es indistinguible de uno declarado si solo se mira el objeto—. Fijar
  los dos campos arreglados habría dejado el mismo hueco abierto para el campo
  diecisiete. Ya había pasado antes: `riesgo_por_operacion` heredando el 0,02
  anterior al 27/09/2026 e inflando los dólares cuatro veces.

  Los cinco mutantes mueren, incluido el que vuelve a omitir cada campo y el que
  impide que la constante llegue al precio de salida.

### M-41 · EL ESTADO QUE DESARMABA LA ALARMA ERA EL ALARMANTE (21/10/2026). ARREGLADO

- **EL ESTADO QUE DESARMABA LA ALARMA ERA EL ALARMANTE (21/10/2026).
  ARREGLADO.** Una posición abierta cuyo precio no se podía leer producía un
  panorama **más callado** que una sana, y era justo el caso en que más conviene
  oír algo.

  **La cadena, medida con una sonda y no deducida** —dos intentos de deducirla
  fallaron, uno en cada dirección, antes de medirla—:

      consultar_mercado falla
        -> precio_actual = 0.0        (position_manager: `estado_mercado.precio or 0.0`)
        -> float(0.0) or None = None  (el panorama toma el precio de la POSICION)
        -> retorno temprano sin zona
        -> la fila sale de `posiciones_en_peligro`
        -> la exencion del suelo de cadencia NO puede dispararse

  Mismo símbolo, mismos niveles, con y sin precio:

  | | con precio | sin precio |
  |---|---|---|
  | `zona` | `JUNTO_AL_STOP` | **`None`** |
  | `posiciones_en_peligro` | `[NVDA]` | **`[]`** |
  | `stop` / `target` | 110,0 / 150,0 | **`None` / `None`** |

  La tercera fila fue el hallazgo que no se buscaba: el retorno temprano ocurre
  **antes** de la rama de posición, así que la fila tiraba unos niveles que ya
  tenía en mano. El aviso decía *"Sin precio"* sin poder decir qué estaba en
  riesgo ni dónde estaba la protección.

  **SEVERIDAD ACOTADA, y no conviene exagerarla:** el stop es una orden GTC con
  vínculo OCA que ya vive en IB y se ejecuta sola, mire o no el panorama. Lo que
  se perdía era el **aviso anticipado**, no la protección. Y la huella sí se
  movía en la primera pasada (`'junto_al_stop'` -> `None`), así que el aviso de
  "Sin precio" salía **una vez**; lo que faltaba era que siguiera pasando
  mientras durase el hueco.

  **Cómo se encontró, que es la parte reutilizable:** tirando de siete
  `No se pudo calificar el contrato de MSFT` en el log del 21/10/2026, cada uno
  agotando 30 s. **Por qué MSFT y no los otros quince: efecto de selección.** Su
  YAML es estándar (`SMART`/`NASDAQ`/`USD`) y los fallos fueron **timeout, no
  rechazo**. MSFT era la única posición abierta, así que la tarea periódica de
  seguridad lo consultaba cada ~30 s mientras los demás se tocaban una vez por
  pasada del panorama — dos órdenes de magnitud más consultas, y el único
  símbolo con exposición suficiente para que un fallo intermitente apareciera.

  **El arreglo, tres partes, las tres conservadoras** —solo pueden producir más
  avisos, nunca menos—:

  1. `FilaPanorama` **conserva `stop` y `target`** cuando hay posición, aunque
     falte el precio. Y solo entonces: sin posición no hay stop colocado en IB, y
     rellenarlo con los mecánicos enseñaría una protección que no existe.
  2. **`Panorama.posiciones_sin_precio`**, propiedad aparte de
     `posiciones_en_peligro`. **Why aparte:** son dos afirmaciones distintas.
     *"Está junto al stop"* es una medición; *"no se sabe dónde está"* es la
     ausencia de una. Mezclarlas diría que una posición toca el stop cuando lo
     que pasa es que nadie lo sabe — el mismo error que `{}` contra `None` en
     las posiciones de IB.
  3. **Exime del suelo de cadencia**, con su propia línea de log que nombra los
     símbolos ciegos.

  **How to apply: lo que fijan las pruebas es la DISCRIMINACIÓN, no el aviso.**
  Una prueba de solo "sin precio exime" seguiría verde si alguien hiciera que
  cualquier hueco eximiera, y entonces el suelo no frenaría nada — que es el
  defecto que el suelo existe para evitar, y ya ocurrió el 29/09/2026 con la
  huella cambiando en 10 de 13 pasadas. Con 16 vigilados y 8 operables, la
  mayoría de las filas no tienen posición: un hueco en ellas no protege nada.
  Lo cubren `tests/test_posicion_sin_precio.py` y dos pruebas nuevas en
  `tests/test_panorama_envio.py`. Los cinco mutantes mueren, incluidos los dos
  que ensanchan la exención de más.

  **Lo que NO se tocó, y es una decisión pendiente:** las exenciones siguen
  viviendo **después** de la puerta de la huella sin cambios, así que ninguna
  "pasa siempre" en el sentido literal. Ver la corrección al final de este
  archivo.

### M-42 · TERCERA REMEDICIÓN, 21/10/2026: EL ORDEN AGUANTA Y EL `874` NO REPRODUCE

- **TERCERA REMEDICIÓN, 21/10/2026: EL ORDEN AGUANTA Y EL `874` NO
  REPRODUCE.** Se corrió para citar los dólares con el
  `deslizamiento_salida_pct` arreglado. Salió eso y además un hallazgo que no se
  buscaba.

  Provenencia completa, porque es lo que faltó a las cifras retiradas:

  ```
  código   src/backtest/estudio.py con DESLIZAMIENTO_SALIDA = 0.001
           src/backtest/replay.py con la regla del 13/10 (entrada_peor_caso)
  datos    ~/ib-bot/datos-estudio  24 símbolos, 2016-10-10 a 2026-10-05
           ~/ib-bot/datos-estudio-confluencia
  comando  walkforward_multi.py <velas> <confluencia>   (sin flags)
  pliegues 360 | sin nada elegible: 42 limpio, 66 diferido
  ```

  | | 1.5 | 2.5 | **4.0** | 6.0 | oper | acierto |
  |---|---|---|---|---|---|---|
  | 3/5 limpio | 1.315.415 | 1.406.505 | **1.969.816** | 2.606.658 | | |
  | 3/5 diferido | 195.591 | 585.935 | **1.342.303** | 2.073.672 | | |
  | 4/5 limpio | 383.107 | 677.849 | 861.013 | 1.447.994 | | |
  | 4/5 diferido | −161.685 | 231.697 | 472.758 | 1.090.692 | | |

  Operaciones y acierto por ratio, **idénticos en los dos escenarios** —el
  deslizamiento no cambia qué operaciones ocurren—: 3/5 da 2.092/46,5%,
  1.564/35,3%, **1.211/28,3%**, 1.046/22,8%.

  **LAS TRES VERIFICACIONES QUE SOSTIENEN DECISIONES, PASADAS:**

  1. **Orden entre ratios monótono, 8 de 8** —cuatro escalones en los dos
     escenarios, y en los dos umbrales—.
  2. **3/5 le gana a 4/5 en los ocho cruces.**
  3. **Producción fija le gana a optimizar por pliegue** en el diferido:
     +1.342.303 contra +1.057.372, diferencia de 284.931.

  **EL `874` NO REPRODUCE, con el código correcto y los datos completos.** Se
  verificó que el droplet tiene la regla del 13/10 antes de concluir esto
  —`entrada_peor_caso`, `referencia` desde la apertura, `margen_entrada_pct`—,
  así que no es una versión vieja midiendo otra regla:

  | | publicado 13/10 | hoy |
  |---|---|---|
  | operaciones | 874 | **1.211** |
  | acierto | 31,4% | **28,3%** |

  Y los cuatro conteos por ratio quedan **sistemáticamente un 3-7% por debajo**
  de los que esta sección citaba como reproducción: 2.092/1.564/1.211/1.046
  contra 2.129/1.647/1.292/1.127. Mismo signo en los cuatro, así que no es
  ruido. **El `874` no sale de ninguna configuración conocida:** no es los 24
  símbolos (1.211), no es el umbral 4/5 (725) ni los 8 de producción (422).

  **Why se retira en vez de explicarse:** es el mismo caso que el **+4.490.705
  retirado el 07/10/2026**, y la resolución es la que ya está escrita para
  aquel — retirar la cifra, conservar el ORDEN, que sí reproduce, y **no
  inventarle una causa**. Lo que aguanta de la remedición del 13/10 es su
  DIRECCIÓN (el estudio viejo sobrestimaba operaciones y subestimaba acierto),
  no sus números.

  **LA PREDICCIÓN DEL ARREGLO QUEDA SIN PROBAR, NO CONFIRMADA.** Antes de
  correr se declaró que los dólares debían **subir**, porque el arreglo abarata
  el coste de salida de 0,006 a 0,001 en el diferido. Subieron —de +948.560 a
  +1.342.303—. **Y eso no prueba nada**, porque la población cambió de 874 a
  1.211 operaciones y el arreglo toca **solo el precio de salida**, después de
  que la salida ya está resuelta: no puede crear operaciones. Leer la subida
  como confirmación sería tomar una coincidencia por evidencia. La línea base
  contra la que se probaría no reproduce, así que la predicción **no es
  testeable con esta corrida**.

  **Matiz que se corrigió al leer el limpio, y que invalidaba media
  predicción:** el arreglo solo abarata el escenario **diferido**. En el limpio
  el deslizamiento es 0,0005 y `DESLIZAMIENTO_SALIDA` es 0,001, así que ahí
  **encarece** la salida al doble y los dólares deben bajar. La predicción
  original decía "subir" sin distinguir escenario.

  **How to apply:** estas cifras son reproducibles —código, datos y comando
  están arriba— así que son las primeras del proyecto que se pueden volver a
  sacar. Al citarlas, citar la fila **y** el escenario: el mismo ratio da
  +1.969.816 limpio y +1.342.303 diferido, y esta cuenta vive con el diferido.

### M-43 · LA CADENCIA REAL, MEDIDA (22/10/2026). EL ORDEN AGUANTA 8 DE 8, Y EL DESPLAZAMIENTO SE CONFIRMA POR SEGUNDA VEZ

- **LA CADENCIA REAL, MEDIDA (22/10/2026). EL ORDEN AGUANTA 8 DE 8, Y EL
  DESPLAZAMIENTO SE CONFIRMA POR SEGUNDA VEZ.** Corrida con `--cadencia-real`
  sobre los mismos 24 símbolos, 360 pliegues y los dos escenarios.

  | | 1.5 | 2.5 | **4.0** | 6.0 | oper |
  |---|---|---|---|---|---|
  | 3/5 limpio | 673.472 | 732.444 | **1.206.990** | 1.783.806 | 1351/1099/925/835 |
  | 3/5 diferido | −69.090 | 136.197 | **709.456** | 1.339.237 | idem |
  | 4/5 limpio | 129.056 | 263.868 | 537.262 | 856.650 | 473/432/415/404 |
  | 4/5 diferido | −141.577 | 17.674 | 301.083 | 627.307 | idem |

  Pliegues sin nada elegible: **71 limpio, 92 diferido** (contra 42 y 66 sin el
  flag). Acierto 1-1,5 pp por debajo en cada celda.

  **LO QUE ESTO COMPRA, y es el apoyo más directo que el ratio 4.0 ha tenido:**

  1. **Orden entre ratios monótono en las CUATRO series** —dos umbrales × dos
     escenarios—, sin una sola excepción.
  2. **3/5 le gana a 4/5 en los ocho cruces.**

  Las dos conclusiones que gobiernan `config/risk_config.yaml` sobreviven a
  medir **solo el ciclo que el bot corre de verdad**. Ya habían sobrevivido a un
  universo tres veces menor (13/10); ahora también a la cadencia.

  **EL DESPLAZAMIENTO, CONFIRMADO CON UN PORTÓN DISTINTO.** Se predijo antes de
  correr que las operaciones caerían a ~1/5, porque los días de evaluación pasan
  de 5 a 1. **Falso:** cayeron al 65-80%.

  La razón estaba escrita en esta misma sección desde el 06/10 —*"un portón por
  fecha DESPLAZA entradas, no las quita"*— y la cadencia **es** un portón por
  fecha. Con una mediana de sostenimiento de 23 sesiones el símbolo está ocupado
  la mayor parte del tiempo, así que el cuello de botella es la **ocupación**, no
  la frecuencia de evaluación: bloquear lunes a jueves solo retrasa la entrada al
  viernes siguiente.

  **Y el GRADIENTE es evidencia nueva del mecanismo, no solo una repetición:**

  | | 1.5 | 2.5 | 4.0 | 6.0 |
  |---|---|---|---|---|
  | 3/5, oper conservadas | 65% | 70% | **76%** | **80%** |
  | 4/5, oper conservadas | 48% | 52% | 57% | 60% |

  **A mayor ratio, MENOS muerde el portón.** Un ratio alto sostiene más tiempo,
  ocupa más el símbolo, y deja menos huecos que el portón pueda vaciar. Y el
  umbral 4/5 pierde más que el 3/5 porque genera menos señales: sin cola de
  señales esperando, no hay nada que desplazar al hueco. Las dos pendientes van
  en la dirección que el mecanismo predice, y eso es más fuerte que la primera
  medición —que fue sobre un filtro de régimen en una racha concreta, no sobre
  toda la rejilla y diez años—.

  **FRAGILIDAD NUEVA, y es información sobre la EVIDENCIA, no sobre la
  estrategia:** la ventaja de producción fija sobre optimizar por pliegue se
  encoge de **+284.931 a +43.798** en el diferido. Sumado a que esa misma
  conclusión **se da vuelta** con los 8 símbolos de producción (13/10), son
  **dos de tres** formas de acercar la medición a producción que reducen o
  invierten ese margen. La decisión de no optimizar por pliegue se sostiene en
  los 360 pliegues de los 24 símbolos y en el argumento de fondo; lo que esto
  dice es que **el margen es frágil a cómo se mide**.

  **NO SE ADOPTA, y el criterio se declaró antes de tener los números:** con 1/5
  de los días de evaluación la corrida es más ruidosa por construcción, una
  diferencia pequeña no dice nada, y que la cadencia fiel saliera mejor no sería
  razón para adoptarla. No hizo falta resistir la tentación: los dólares son
  menores en todas las celdas, como corresponde a menos operaciones. **Lo que
  mide es si la regla aguanta, y aguanta.**

  **El 6.0 le vuelve a ganar al 4.0 en los ocho cruces, tercera corrida
  consecutiva.** La pregunta sigue abierta y sigue sin propuesta: mirar esta
  tabla y subir el ratio es exactamente el error del que trata media sección 6.

### M-44 · LOS FRENOS DE PÉRDIDA NO SALTAN EN LA TRAYECTORIA NORMAL (medido el 24/10/2026)

- **LOS FRENOS DE PÉRDIDA NO SALTAN EN LA TRAYECTORIA NORMAL (medido el
  24/10/2026).** Era la duda de la auditoría de fidelidad: el estudio supone que
  se sigue operando a través de cualquier caída, y si un freno saltara en una
  caída normal el bot se pausaría justo en el fondo y se perdería la
  recuperación que el estudio cuenta.

  `scripts/medir_frenos_de_perdida.py` reconstruye la equidad **diaria a precio
  de mercado y con interés compuesto** sobre los **8 símbolos de produccion**, y
  aplica los tres frenos con la semántica exacta de `RiskManager.evaluar_limites`.
  La cadencia se acota por los dos lados porque ninguna opción es exacta:

  | | cota alta (sin filtro) | cota baja (`CADENCIA_REAL`) | freno |
  |---|---|---|---|
  | caída a precio de mercado | **15,23%** (sep 2022) | 12,04% | 20% |
  | peor mes realizado | −4,83% | −2,98% | 15% |
  | peor "diario" | −1,60% | −1,67% | 5% |

  **Ninguno salta en ninguna cota.** Son guardas de cola, como deben ser. El YAML
  no se toca.

  **EL HALLAZGO QUE SÍ IMPORTA: la caída que reporta el estudio SUBESTIMA la real
  entre un 22% y un 60%.** `soportabilidad.caida_maxima_pct` mide P&L realizado
  sobre patrimonio fijo; el freno, `NetLiquidation` —pérdidas abiertas
  incluidas— sobre la cuenta que compone:

  | | cota alta | cota baja |
  |---|---|---|
  | estudio (realizado, fijo) | 9,49% | 9,86% |
  | real (mercado, compuesta) | 15,23% | 12,04% |

  **How to apply:** las comparaciones de soportabilidad entre candidatas siguen
  valiendo —las dos se miden igual y el sesgo se cancela en buena parte—, pero
  **cualquier comparación ABSOLUTA de una caída contra un freno, o contra lo que
  el usuario aguantaría ver en la cuenta, tiene que usar la curva a precio de
  mercado**, no la caída del estudio. Y el 17,5% que se citó como "a 2,5 puntos
  del freno" era de **24 símbolos**: no comparaba nada.

  **Dos predicciones falladas, declaradas antes de correr:** se predijo un
  drawdown del 8-12% (salió hasta 15,2%: precio de mercado y composición pesan
  más de lo estimado) y se señaló el freno **diario** como el único candidato a
  saltar — es el más lejano de los tres. El razonamiento suponía las 8 posiciones
  en sus stops a la vez; en el peor momento había 3 abiertas. Las caídas de esta
  estrategia son rachas largas de pérdidas pequeñas, no golpes de un día.

  **Salvedad:** es un camino histórico, con 2018-T4, el COVID y 2022 dentro. Un
  margen de ~5 puntos hasta el 20% es razonable, no holgado.

  **Corrección del orden, 28/10/2026.** `medir_frenos_de_perdida.py` ordenaba
  por ENTRADA, y `caida_maxima_pct` suma el P&L en el orden que recibe. La curva
  a precio de mercado no depende del orden (`curva_diaria` acepta cualquiera) y
  sale idéntica, igual que los tres frenos: **ninguno salta**. Cambia la caída
  del estudio:

  | | cota alta | cota baja |
  |---|---|---|
  | estudio (realizado, fijo) | **11,24%** (era 9,49%) | **9,14%** (era 9,86%) |
  | real (mercado, compuesta) | 15,23% | 12,04% |

  **La caída real es un 32-35% mayor que la del estudio**, no un 22-60%. La
  conclusión y el *How to apply* no cambian; el rango se estrecha. La cota alta
  cuadra exacto con la caída de M-71 para los 8 (11,2%).

### M-45 · LA VENTANA DE CONFLUENCIA NO ES UNA BRECHA (medido el 24/10/2026)

- **LA VENTANA DE CONFLUENCIA NO ES UNA BRECHA (medido el 24/10/2026).** El bot
  en vivo calcula los indicadores sobre `duracion: "6 M"` —la heredan los 16
  símbolos— y el estudio sobre el prefijo completo. Medido con
  `scripts/medir_ventana_de_confluencia.py`, cortando la ventana **por
  calendario** como IB interpreta "6 M" (121 a 130 velas, mediana 126):

  | | 24 símbolos | operables |
  |---|---|---|
  | confluencia distinta | 0,05% (28 de 57.242) | 0,06% |
  | **cambian de veredicto en 3/5** | **0,08%** (12 de 15.970) | **0,09%** (5 de 5.474) |

  Doce veces por debajo del 1% declarado como umbral. Todas las diferencias son
  de ±1 indicador. **El bot y el estudio ven el mismo conjunto de señales.**

  **Y desmiente una explicación que estaba escrita:** el docstring de
  `precalcular_confluencia.py` atribuye el 0,09-0,18% de diferencias de las
  ventanas de 250 y 500 al *"suavizado recursivo que arrastra toda la
  historia"*. Con 126 velas salen **menos**, no más — y el propio docstring ya
  notaba que 500 no mejoraba a 250. Si fuera convergencia, la ventana más corta
  sería la peor. **La causa real no está medida y no se le inventa una**; a
  0,08% no altera ninguna decisión. Se predijo lo contrario —más diferencias que
  con 250— y falló.

  **Lo que queda sin medir de esta familia: la VELA PARCIAL del día en curso.**
  `IBIntegration.obtener_historico` pide `endDateTime=""` —"hasta ahora"— y
  **nada en el código descarta la última vela**: ni ahí, ni en el analizador, ni
  en la estrategia. Que IB devuelva en sesión la vela de hoy todavía abierta es
  su comportamiento habitual con esa petición, **pero no está verificado en este
  sistema**.

  | quién | ¿vela parcial? | |
  |---|---|---|
  | ciclo del lunes 08:20 | **no** | pre-market con `useRTH=True`: la última es la del viernes, cerrada. Coincide con el estudio |
  | ciclo del viernes 15:00 | **sí** | es el mecanismo de por qué `replay.py` no puede expresar ese ciclo |
  | panorama en sesión | **sí** | **y de ahí sale el libro sombra** |

  **La consecuencia que importa es la última fila:** si a las 11:00 una vela
  parcial da 3/5 y al cierre queda en 2/5, el libro sombra **ya registró** una
  señal que el estudio, con velas cerradas, nunca habría contado. Y en marzo de
  2027 se va a comparar el libro contra el estudio para decidir todo lo demás.

  **How to apply:** se mide recalculando, para cada operación del libro sombra,
  la confluencia con la vela CERRADA de su fecha y contando cuántas dejan de
  calificar. Unas decenas de señales, y la caché del bot ya tiene las velas
  cerradas. Hay que hacerlo **antes** de leer la barra de ventaja del libro.

  **VERIFICADO Y MEDIDO el 26/10/2026. Es GRANDE.**

  1. **La vela parcial existe en este sistema**, no solo en la documentación de
     IB: la caché refrescada en sesión trae la vela del día con 32-88% del
     volumen mediano, y la MISMA vela de KO pasó de 5,84 M a 6,93 M entre el
     refresco de las 16:31Z y el de las 17:31Z. La caché de antes de la
     apertura (12:20Z/13:30Z) termina en la vela anterior, cerrada: **el ciclo
     del lunes 08:20 queda confirmado fiel.**
  2. **Recalculadas con la vela CERRADA, 7 de las 17 señales del libro dejan de
     calificar** (y 1 sube). Validado contra una fuente que no comparte método
     —el último `califica` que el panorama registró ese día—: **12 de 13
     comparables coinciden**; la única discrepancia es TTWO del 22/10. Se
     predijo 5-15% y **fue 35-41%: la predicción falló por mucho.**
  3. **El mecanismo: 15 de las 17 nacieron a las 09:30-09:31 NY.** Con un
     minuto de sesión, la "vela de hoy" es el precio de apertura, así que un
     hueco al alza basta para voltear indicadores. El libro está registrando
     sobre todo **aperturas con hueco al alza** —el patrón que el 06/10 se midió
     como *"el hueco ERA todo el movimiento"*—.

  **ARREGLADO el 26/10/2026 (opción A, decidida por el usuario).** Los dos
  libros —base y variante— ya no leen `fila.califica` / `fila.precio` /
  `fila.mecanica`: `SwingTradingStrategy._senal_de_vela_cerrada` evalúa la
  última vela con fecha ANTERIOR a hoy, y la señal nace con ESA fecha y con su
  cierre como referencia del límite —señal en d, entrada en d+1, como el
  estudio—. Stop, target y tamaño salen de `_evaluacion_mecanica` con esos
  valores; para dimensionar, `Panorama` lleva `resumen_cuenta`. Guarda nueva:
  no renace una señal ya registrada para el mismo `(símbolo, fecha_senal)`.
  De la fila solo se usan el símbolo y el halt. El panorama de Telegram y las
  entradas reales NO cambian. Pruebas: `TestLaVelaDeHoyNoEntraEnLaSenal` y
  `TestLaVarianteUsaLaVelaCerrada`, 10/10 mutantes mueren (los tres de la
  variante sobrevivieron hasta escribir su propia clase), 1291 passed.

  **FECHA DE CORTE PARA MARZO DE 2027:** las operaciones con `senal_utc`
  anterior al despliegue del 26/10/2026 son del método viejo y **no pueden
  reconciliarse con el gemelo** (señalaban con la vela parcial): la
  reconciliación empieza en las nacidas desde el 26/10/2026. Para leerlas como
  dato: excluir las que no califican con vela cerrada (el script
  de recálculo) y declarar como limitación el desplazamiento de octubre —una
  señal falsa ocupó su símbolo y pudo bloquear verdaderas—, que filtrar
  después no deshace.

  **Consecuencia (antes del arreglo):** comparar el libro contra el estudio en
  marzo de 2027 no era válido tal como se registraba. Scripts de solo lectura
  (por stdin, no dejan nada en el droplet):
  `docs/auditoria_vela_parcial_2026-10-26/` (`recalcular_libro_cerradas.py`,
  `validar_con_panorama.py`), con
  `ssh usuario@... "cd /home/trader/ib-bot/app && ~/ib-bot/venv/bin/python -" < script`; el método
  es: ventana de 6 M terminada en la vela CERRADA de `fecha_senal`, con
  `TechnicalAnalyzer(symbols_config[sym])`.

### M-46 · LAS PUERTAS DE PSICOLOGÍA, CONTRA EL CAMINO MECÁNICO (medido el 24/10/2026)

- **LAS PUERTAS DE PSICOLOGÍA, CONTRA EL CAMINO MECÁNICO (medido el
  24/10/2026).** Hoy casi no muerden —actúan detrás de Claude, que aprobó 4
  entradas en un mes—, pero el paso 5 de la hoja de ruta pasaría **todas** las
  señales que califican por ellas, y **el libro sombra no aplica ninguna**. Son
  cinco, no cuatro: diaria (2), semanal (5), tras pérdida (120 min), tras
  ganancia (60 min) y **FOMO** (+5% sobre `tecnico.cierre_previo`, o sea el
  retorno de la vela de señal).

  `scripts/medir_puertas_de_psicologia.py`, 8 símbolos de produccion, modelo de
  llenado, cadencia acotada por los dos lados:

  | puerta | cota alta (sin filtro) | **cota baja (cadencia real)** |
  |---|---|---|
  | diaria | 0,2% | **7,5%** |
  | semanal | **0** | **0** |
  | FOMO | **10,2%** | 3,7% |
  | soportabilidad con puertas | **NO PASA** (días bajo el agua 839 → 1.221) | INDISTINGUIBLE |

  Cota superior de lo que se quita: una bloqueada libera el símbolo y en
  produccion entraría otra señal suya más adelante.

  **La semanal es una puerta MUERTA para los ciclos automáticos**, deducido antes
  de medir y confirmado: con dos ciclos por semana y 2 por día el máximo es 4.
  Solo la alcanzarían entradas de `/reanalizar`. Lo fija
  `test_la_semanal_NO_puede_morder_con_dos_ciclos_por_semana`, que se pondrá roja
  si algún día se añade un tercer ciclo.

  **El FOMO depende de la cadencia:** un día de +5% tiende a voltear indicadores,
  así que evaluando a diario los días grandes son desproporcionadamente señales.

  **TRAMPA al leerlo:** con la cadencia real, lo que bloquea el tope diario
  acierta mucho menos que el resto —12,5% de target contra 29%—, y parece que la
  puerta filtra perdedoras. **No.** El tope reparte los cupos por **orden de
  declaración**, NVDA y MSFT primero, así que lo bloqueado es por construcción de
  los otros seis — y NVDA es el ganador más famoso de la década. Esa diferencia
  mide el orden del YAML con el sesgo de saber hoy que NVDA subió. Es el mismo
  defecto del tope de posiciones (*"quién entraba lo decidía el orden de
  llegada"*), a escala diaria.

  **How to apply:** el YAML no se toca —hoy no dañan—. Pero **si en marzo de 2027
  se evalúa el camino mecánico, decidir explícitamente qué puertas lo acompañan**
  en vez de heredarlas: no mejoran su soportabilidad en ninguna cota y en una la
  empeoran, la semanal no hace nada, y el tope diario asigna por un orden
  arbitrario. Y al comparar el libro sombra contra un camino mecánico con
  puertas, recordar que el libro cuenta ~11% más entradas.

  **Predicciones:** FOMO 2-5% e indistinguible —acertada con la cadencia real,
  fallada en la cota alta—; tope diario 10-20% —salió 7,5%—; semanal en cero
  —acertada—. Los bloqueos de 60/120 min **no se pueden medir con velas diarias**:
  en produccion solo podrían tocar al ciclo del viernes a las 15:00.

  **Corrección del orden, 28/10/2026 — CAMBIAN LOS DOS VEREDICTOS.**
  `medir_puertas_de_psicologia.py` aplicaba las puertas en orden de llegada
  (correcto) pero medía las dos carteras ordenadas por ENTRADA, y
  `soportabilidad.medir` las exige por SALIDA. Los conteos de las puertas no
  dependen del orden y salen idénticos. La referencia sin filtro cuadra exacto
  con la de M-71 para los 8 (11,2%, −96.680 / 181 días, 1.015 bajo el agua):

  | | cota alta (sin filtro) | **cota baja (cadencia real)** |
  |---|---|---|
  | soportabilidad con puertas | **INDISTINGUIBLE** (era NO PASA; bajo el agua 1.015 → 1.040, dentro de la banda) | **PASA** (era INDISTINGUIBLE): caída 9,1% → 6,9%, peor racha −118.507 → −91.789 |

  **Lo que cae:** "no mejoran su soportabilidad en ninguna cota y en una la
  empeoran". Ya no empeoran en ninguna, y con la cadencia real mejoran la caída y
  los dólares de la peor racha más que quitar las mismas entradas al azar.
  **Lo que NO autoriza: heredarlas sin más.** Es una cota SUPERIOR de lo que
  quitan (una bloqueada libera el símbolo y en produccion entraría otra señal
  suya, M-19), es el histórico completo (M-22: pasar ahí no basta), y el tope
  diario reparte por un orden arbitrario. **El *How to apply* se sostiene: en
  marzo de 2027 se decide explícitamente qué puertas acompañan al camino
  mecánico**; lo que cambia es que llega con un dato a favor de las puertas, no
  en contra.

  **Predicción fallada:** se esperaba que el NO PASA de la cota alta aguantara
  —839 contra 1.221 días parecía mucho hueco— y que cambiara como mucho un
  veredicto por script. Con la referencia bien ordenada, ese hueco era 1.015
  contra 1.040.

### M-47 · LOS NIVELES DE CLAUDE: EL BOT EJECUTA UNA ESTRATEGIA QUE NADIE HA MEDIDO (24/10/2026)

- **LOS NIVELES DE CLAUDE: EL BOT EJECUTA UNA ESTRATEGIA QUE NADIE HA MEDIDO
  (24/10/2026).** Es la brecha de fidelidad más grande encontrada, y estaba en
  cuatro filas de la bitácora.

  Claude propuso niveles **4 veces** (solo lo hace cuando dice COMPRAR) y ninguna
  coincide con una señal del libro sombra, así que la comparación directa no
  existe. Pero calculando el stop mecánico para la **misma referencia**:

  | | ATR | stop de Claude | stop mecánico (2×ATR) | acciones de más |
  |---|---|---|---|---|
  | NVDA 28/09 | 2,68% | 2,03% | 5,36% | ×2,64 |
  | NVDA 01/10 | 2,55% | 2,36% | 5,10% | ×2,16 |
  | NVDA 01/10 | 2,52% | 2,06% | 5,04% | ×2,44 |
  | MSFT 01/10 | 2,27% | 2,00% | 4,55% | ×2,28 |

  **Cuatro de cuatro con el stop a ~2%, o ~0,85 ATR, y el R:B pegado al mínimo de
  4,0.** Con 4 casos no se distingue si Claude pone "≈2% del precio" o "≈0,85
  ATR"; el orden de magnitud no admite duda.

  **Why es grave:** el estudio, el walk-forward, el libro sombra y todas las
  medidas de soportabilidad usan stops a **2×ATR**. Cuando Claude aprueba, el bot
  coloca stops a **menos de la mitad** de esa distancia —**dentro del rango diario
  normal**, o sea a distancia de ruido aunque pasen el suelo del 1,5%— y, con el
  presupuesto fijo, **más del doble de acciones**. La pérdida por un hueco que
  salte el stop escala con las acciones, no con la distancia: la peor operación
  del estudio perdió $94.312 con un presupuesto de $20.000 por eso. **El ratio
  4.0, el orden entre ratios, las caídas y los frenos se validaron para otra
  estrategia.**

  **How to apply: se mide HOY sin esperar a Claude.** `ParametrosReplay` ya tiene
  `multiplo_atr_stop`; correr el estudio con **0,85** en vez de 2,0, acotado entre
  **0,75 y 1,0** porque 4 casos no fijan el valor, mide la estrategia que el bot
  ejecuta de verdad. Hasta hacerlo, no citar ninguna cifra del estudio como si
  describiera las operaciones reales que Claude aprueba.

  **BARRA DE LOS NIVELES, declarada ahora y antes de tener datos:** para cada
  propuesta de Claude se resuelven **los dos juegos de niveles** —los suyos y los
  mecánicos de la misma referencia— **desde la misma entrada y sobre las mismas
  velas**, y se compara el resultado en múltiplos de R. Es un diseño **pareado**:
  cada señal es su propio control, así que tiene más potencia que comparar dos
  poblaciones. **30 pares**, el 30 del proyecto. Veredictos de `soportabilidad.py`.
  Cuello de botella: las propuestas solo llegan con las aprobaciones, ~1 cada tres
  semanas en ciclos de entrada, o sea **~22 meses** — hereda la decisión de marzo
  de 2027 igual que la selección. **Por eso la medición de sensibilidad de arriba
  no puede esperar a esta barra.**

  **MEDIDO EL 24/10/2026, y los stops de Claude le quitan dos tercios de la
  ventaja a cada operación.** `scripts/medir_stop_de_claude.py`, 8 operables,
  R:B 4.0, modelo de llenado:

  | stop | acierto | **esperanza** | huecos (>1,5 R) | peor | exposición | caída a mercado |
  |---|---|---|---|---|---|---|
  | 2,0 ATR (validado) | 27,6% | **+0,318 R** | 7 | −2,15 R | 9,2% | 15,2% |
  | 1,0 ATR | 24,7% | +0,147 R | 31 | −4,47 R | 18,0% | 22,5% |
  | **0,85 ATR (Claude)** | 24,6% | **+0,117 R** | **38** | **−4,52 R** | 20,3% | **21,1%** |
  | 0,75 ATR | 25,5% | +0,151 R | 43 | −4,20 R | 22,0% | 21,6% |

  **El nulo se calibró ANTES de correr** sobre un paseo aleatorio sin deriva con
  el mismo script: ~17% de acierto y ~−0,08 R a todas las escalas —el 20%
  teórico baja por la resolución conservadora del simulador—.

  **Lo que se cumplió y lo que no:** se predijo acierto hacia el 17% y esperanza
  hacia −0,08 R. **La dirección, sí; la magnitud, no**: a escala corta todavía hay
  deriva capturable. Los stops de Claude no convierten la estrategia en un paseo
  aleatorio; le quitan ~63% de la ventaja por operación. Los huecos ×5 y la
  exposición ×2,2, como se predijo.

  **TRAMPA: el P&L total sale parecido o mayor** (+691k contra +669k) **y no
  tranquiliza.** Sale de 2,8× más operaciones: los stops cortos se resuelven
  antes y el estudio reentra. En produccion la frecuencia la ponen las
  aprobaciones de Claude, no la longitud del stop, así que lo que produccion
  recibe es la esperanza POR operación: **un tercio de lo validado**. El
  `INTERCAMBIO` de soportabilidad lleva el mismo sesgo —las medidas que "mejoran"
  son las que tienen el número de operaciones en el denominador—; las que
  empeoran, caída de equidad y dólares de la peor racha, son las que cuestan.

  **Y TUMBA LA TRANQUILIDAD DE LOS FRENOS:** con stops a 2 ATR la caída a precio
  de mercado es 15,2% y el freno del 20% no salta (ver su entrada). **Con los de
  Claude es 21,1%: salta.** El bot se pausaría en el fondo de una caída normal.

  **Salvedades:** cota alta de cadencia; y se simula "stop a 0,85 ATR", no los
  niveles que Claude elige —podría ponerlos en soportes donde el ruido muerde
  menos, y con 4 propuestas no se puede saber—. Las tres escalas que lo acotan dan
  el mismo patrón, así que no depende del valor exacto.

  **Corrección del orden, 28/10/2026.** `medir_stop_de_claude.py` ordenaba por
  ENTRADA para la barra de soportabilidad. La tabla de arriba no depende del
  orden (acierto, esperanza, huecos, peor, exposición, caída a mercado) y sale
  idéntica. **Los tres veredictos siguen en INTERCAMBIO**, con otra mezcla: ahora
  también mejoran los días bajo el agua en 1,0 y 0,85 ATR (1.015 → 976 y 944), y
  **la peor racha en dólares empeora más**: −96.680 con 2 ATR contra −148.119 con
  0,85 (antes −95.531 contra −132.700). Siguen empeorando las dos que cuestan, la
  caída de equidad y los dólares de la peor racha. La frase de arriba sobre las
  medidas que mejoran ya no las cubre todas —días bajo el agua no lleva el número
  de operaciones en el denominador—; no se le busca causa aquí, porque no cambia
  la lectura. **La conclusión no cambia**: lo que produccion recibe es la
  esperanza por operación, un tercio de lo validado.

### M-48 · El 2% por operación no es duro ante huecos

- **El 2% por operación no es duro ante huecos.** Un stop no garantiza precio.

### M-49 · Antes de dinero real

- **Antes de dinero real:** revertir `allow_execution_with_delayed_price` a
  `false`, y decidir la concentración de TTWO entre broker secundario e IB.

## Registradas fuera de §5-§6 (§1 y §9 de CLAUDE.md, octubre de 2026)

### M-50 · Mantenimiento del SO del droplet, hecho el 25/10/2026

- **MANTENIMIENTO DEL SO HECHO el domingo 25/10/2026, 15:00-15:20 zona del usuario (UTC−6, sin horario de verano).**
  `apt upgrade` sin incidencias (0 pendientes, `sshd_config` conservado, ningún
  contenedor reiniciado), reinicio del HOST a las 15:10, kernel **6.8.0-147**.
  **Primer reinicio del host comprobado: el bot volvió SOLO** —`trading-bot`
  `active` a los 21 s del arranque, `NRestarts=0`, IBGateway `Up` con el mismo
  digest `d39c3052…`—. El primer intento de sesión falla mientras IBGateway
  inicia sesión y sale por Telegram *"🔌 El bot no puede establecer la sesión"*;
  a los 32 s llega *"✅ Sesión establecida"*: ruido esperado de un reinicio, no
  avería. Línea base igual antes y después: **1280 passed, 43 Tracebacks**.
  `PermitRootLogin no` en `/etc/ssh/sshd_config:42` (respaldo
  `sshd_config.bak`), comprobado que `trader` sigue entrando y con `sudo`. El
  valor EFECTIVO quedaba por confirmar porque `50-cloud-init.conf` se incluye
  antes y no se pudo leer sin `sudo`. **Confirmado el 28/10/2026:** el usuario
  corrió `sudo sshd -T | grep -i permitrootlogin` y salió `permitrootlogin no`.

  Lo de abajo es el registro de cómo se planeó.

  **ERA: el droplet NUNCA se había reiniciado** (encendido
  desde el 08/08/2026, día de la instalación). Revisado el 23/10/2026 a raíz de
  los incidentes del 21/10 —LiteLLM en PyPI, PHP2Shell, Node2Shell, kernels—, a
  ninguno de los cuales estamos expuestos: sin PHP, sin Node, sin `brotli` y sin
  `litellm` ni sus indicadores (`cook.*`, `sitecustomize`) en ningún intérprete,
  local ni del droplet.

  Lo que sí salió: corre el kernel **6.8.0-137** con el **6.8.0-147** ya instalado
  —cinco actualizaciones esperando un reinicio, más `libc6`—, 67 paquetes
  pendientes (dos de seguridad, `zlib`) y `PermitRootLogin yes`. Solo SSH escucha
  hacia internet; 4001 y 5900 están en `127.0.0.1`.

  **Plan: domingo 25/10/2026 por la mañana, SEPARADO del 7/11 a propósito**, para
  que si algo se rompe se sepa si fue el sistema o IBGateway. **Fuera de las 13:00
  a 15:00 de la zona del usuario** (15:00-17:00 NY, mantenimiento dominical de IB) y lejos de
  las 17:45 (autorreinicio de IBGateway, 19:45 NY). Margen para arreglar: hasta el
  ciclo pre-market del lunes, **06:20 de la zona del usuario**. Ojo: hasta el 01/11 Nueva
  York está en horario de verano y va **dos** horas por delante de la zona del usuario. Actualizar, **sin `docker compose
  pull`** —el contenedor vuelve con la imagen local, del digest anotado en
  `docs/ACTUALIZACION_IBGATEWAY_15DIC.md`—, reiniciar y verificar kernel, digest,
  servicio y suite. Comprobado que vuelve solo: contenedor `unless-stopped`,
  `docker` y `trading-bot` `enabled`. **Pero nunca se ha ejercitado**: será la
  primera vez.

  **`PermitRootLogin no` es una mejora MODESTA, no una frontera:** `trader` está en
  el grupo `docker`, que equivale a root. Lo que protege de verdad es que la clave
  de `trader` no salga de la laptop.

  **Reinicios por actualizaciones automáticas (encontrado el 17/11/2026).** El
  14/11 a las 06:52:23 UTC (01:52 NY) el bot recibió `SIGTERM` y volvió en 40 s
  sin que nadie lo pidiera. `/var/log/apt/history.log`: `unattended-upgrade`
  de 06:52:08 a 06:52:21 subió `libc6` (2.39-0ubuntu8.9 → 8.12); dos segundos
  después, `needrestart` reinició los servicios que tenían la libc vieja en
  memoria. La pasarela no se reinició (el contenedor lleva su propia libc):
  **también se reinició `containerd`** y el contenedor siguió vivo ("Up 7
  hours" antes y después; el `containerd-shim` sobrevive al reinicio).
  **Es esperado y benigno:** `apt-daily-upgrade` corre entre las 06:00 y las
  07:00 UTC (01:00-02:00 NY), siempre fuera de sesión; el bot sale ordenado y
  las protecciones GTC viven en IB. **No se desactiva:** son parches de
  seguridad, y sin el reinicio no entran en efecto. **Confirmado con el
  journal del sistema** (el usuario, con sudo, el 17/11): `apt-daily-upgrade`
  pide a systemd reejecutarse a las 06:52:11 y a las 06:52:23 detiene y vuelve
  a arrancar en bloque ssh, cron, journald, containerd, health-check y
  trading-bot (`Stopping trading-bot.service` → `Started` a las 06:52:55: un
  reinicio de systemd, no un `kill`). El bot tardó 28 s en salir, lo que tarda
  en soltar la espera larga de Telegram. Para distinguirlo de otro reinicio:
  un `Deteniendo el bot (señal=15)` en esa franja, con `history.log` en el
  mismo minuto; y en `sudo journalctl`, `apt-daily-upgrade.service` alrededor.

  **Exposición a internet, revisada el 17/11/2026.** Solo escucha hacia fuera
  el 22 (SSH); la pasarela (4001) y el VNC (5900) en `127.0.0.1`. SSH:
  `PasswordAuthentication no`, `KbdInteractiveAuthentication no`,
  `PermitRootLogin no`; UFW activo; parches automáticos. Los intentos de
  contraseña que se ven en el journal no pueden entrar. **Lo que importaba eran
  las llaves**, porque `trader` en el grupo `docker` equivale a root: había dos,
  la de la PC y la de un teléfono sin uso. Por
  decisión del usuario la del teléfono quedó **comentada**, no borrada
  (`~/.ssh/authorized_keys`, copia en `authorized_keys.antes-20261117`);
  probada después una conexión nueva con la de la PC. **fail2ban no se
  instala:** con solo llaves solo quitaría ruido, y ocupa 30-50 MiB con ~210
  libres desde la pasarela 10.50.1f. Restringir el 22 por IP en el Cloud
  Firewall de DigitalOcean queda como opción, con el riesgo de quedarse fuera si
  cambia la IP de casa.

### M-51 · Reconciliación parte A: la resolución del libro coincide con velas cerradas (26/10/2026)

**PARTE A HECHA el 26/10/2026: la resolución de las operaciones ya
registradas reconcilia SIN UNA DIFERENCIA** —17 del libro y 11 de la variante:
mismo llenado o no llenado, mismos precios a 4 decimales, mismos cierres y
motivos, recalculados con `avanzar` pero solo sobre velas CERRADAS—.
`src/backtest/reconciliacion_libro.py` + `scripts/reconciliar_libro_sombra.py
<copia-de-state>` (sobre un respaldo descomprimido, nunca el droplet en vivo;
usa la caché del bot y descarta la vela del día si se guardó en sesión; sale
con 1 si hay algo SIN EXPLICAR). **El cero está verificado:** alterando cada
una de las 17 operaciones reales de una copia —motivo, llenado +0,01,
no_llenada→abierta, límite— se detectaron las 17; y 6/6 mutantes del módulo
mueren (dos sobrevivieron hasta probar la frontera exacta de las 16:00 y una
diferencia de 0,001 en vez de 0,01, que por coma flotante también veía una
tolerancia de un centavo). Criterios acordados con el usuario: fechas, estado y
motivo exactos; precios a 4 decimales; stop/target y confluencia con las dos
ventanas (eso es parte B).

### M-52 · Política ante reportes trimestrales: en papel se sigue al sistema (25/10/2026)

**POLÍTICA ANTE REPORTES, DECIDIDA el 25/10/2026: en papel se SIGUE AL SISTEMA**
—se sostiene a través de los reportes, sin intervenir—. Por qué: ~1 de cada 3
operaciones atraviesa un reporte (mediana 23 sesiones contra ~63 entre
reportes), así que cualquier regla cambia un tercio del sistema; lo medido ya
incluye sostener; y revisar cada reporte a mano mezcla las decisiones del
usuario con las del sistema y deja el historial en vivo sin atribución.
Consecuencias: el aviso por Telegram del punto 3 NO se construye; se mide
(histórico de Finnhub si da 2025, si no los 8-K Item 2.02 de la SEC, gratis y
con años de historia; y en vivo, guardar en la bitácora si cada operación
atravesó un reporte); y **antes de dinero real** se decide la regla con esa
medición —es condición del paso, como `allow_execution_with_delayed_price`—,
porque el hueco es asimétrico en contra: a la baja salta el stop y pasa de 1R
(−$94.312 con $20.000), al alza choca con el target límite y se topa en ~4R.

### M-53 · Fuente del histórico de reportes: SEC EDGAR, 8-K Item 2.02 (25-26/10/2026)

**FUENTE DEL HISTÓRICO, COMPROBADA el 25/10/2026:** Finnhub gratis NO da
pasado (2023 y 2025 devolvieron 0). **SEC EDGAR sí**:
`https://data.sec.gov/submissions/CIK0000789019.json` (MSFT), con cabecera
`User-Agent`, devuelve 200; los 8-K con `2.02` en `items` son los reportes —24
trimestres desde 2020-10-27 en `recent`, y más viejos en `filings.files`—. El
campo `acceptanceDateTime` da la hora: `20:04Z` en verano / `21:04Z` en invierno
= 16:04 NY, o sea **después del cierre**, lo que decide si el hueco cae en la
apertura del día siguiente. Ojo: `reportDate` puede ir un día antes que
`filingDate` (2025-10-28 contra 2025-10-29): usar `acceptanceDateTime`.

**COMPROBADA EN LOS 25 SÍMBOLOS DEL ESTUDIO el 26/10/2026: la fuente sirve.**
21 salen completos (~44 reportes desde 2016, ~4 al año); se predijo que
fallarían los bancos y salieron perfectos. Cuatro necesitan arreglo, y la regla
de los 10 días se aplica a TODOS (NKE la necesita siempre; JNJ, PFE y BA tienen
3-4 casos sin revisar uno a uno):

| | causa | arreglo |
|---|---|---|
| EA | comprada y deslistada en 08/2026: fuera de `company_tickers.json` | CIK directo 712515 (44 reportes) |
| DIS | entidad nueva tras comprar Fox (2019) | unir CIK viejo 1001039 (2016-02 a 2019-02) con el nuevo |
| XOM | el ticker apunta a una entidad de 2026 | unir CIK viejo 34088, que publica `2.02,7.01` cada trimestre |
| TTWO | el reporte de 02/2023 salió como 8-K con SOLO `9.01` | añadir a mano 2023-02-06, tras el cierre |
| NKE (y algún otro) | un segundo 2.02 a los 2-7 días de cada reporte | dos 2.02 a menos de 10 días son UN reporte; vale el primero |

Hora de publicación (NY): la tecnología publica **tras el cierre** (hueco en la
apertura siguiente); KO, PG, JNJ, PFE, UNH, JPM, BAC, XOM, CVX y CAT **antes de
la apertura** (hueco ese mismo día); en sesión casi nunca; DIS mezcla. Scripts
y datos crudos en `docs/auditoria_reportes_sec_2026-10-26/`.

**DESCARGADOR HECHO el 26/10/2026.** Lógica pura en `src/backtest/reportes.py`
(tramo con horario de verano, fusión a <10 días contra el último CONSERVADO,
`sesion_de_reaccion` = primera apertura que ya incorpora el reporte); red y
arreglos en `scripts/descargar_reportes_sec.py`, que sale con código 1 si un
símbolo queda por debajo de 38. Pruebas: `test_reportes.py` y
`test_descargar_reportes_sec.py`, 10/10 mutantes mueren, 1314 passed. Corrido
en local: **25 de 25 con 43-47 reportes**, código 0.

### M-54 · Salir antes del reporte: INTERCAMBIO, un seguro con precio (26/10/2026)

**MEDIDO el 26/10/2026: INTERCAMBIO, como se predijo.** Criterio aprobado por
el usuario antes de correr (en `scripts/medir_salida_antes_de_reporte.py`,
fijado por pruebas, 14/14 mutantes): adoptar solo si la cota conservadora
iguala o supera el P&L en los 4 cruces sin empeorar el dolor; rechazar si
incluso la optimista pierde P&L sin proteger; si no, intercambio y **si el
usuario no decide, se sostiene**. Resultado (R:B 4.0, modelo de llenado; las
dos cotas casi iguales, así que es robusto):

| | P&L vs sostener | peor operación | pérdidas <= -1,5R |
|---|---|---|---|
| 24, limpio | −12% | −4,55R → −2,22R | 32 → 13 |
| 24, diferido | −12% | −4,01R → −2,04R | 23 → 6 |
| 8, limpio | −15/−16% | −2,48R → −2,05R | 12 → 6 |
| 8, diferido | −16/−18% | −2,15R → −1,67R | 7 → 3 |

Vender antes corta a la mitad la peor pérdida y quita la mitad a tres cuartos
de la cola, a cambio de 12-18% de P&L. **Efecto no previsto: +48% de
operaciones** (1.265 → 1.876): vender libera el símbolo y reentra tras el
reporte; la esperanza por operación cae ~40%. Esta medición NO separa cuánto
del costo es la salida y cuánto las reentradas: si el usuario quiere el
seguro, medir antes la variante "no reentrar hasta después del reporte". Sin
bandas por azar (la candidata opera MÁS, y adelgazar no fabrica operaciones).
**Decisión pendiente del usuario, solo antes de dinero real; hoy se sostiene.**

**ANTES DE MEDIR, DECLARAR qué hacer con ~20 eventos NO programados (~2%)**:
2.02 legítimos que no son el reporte trimestral —AAPL 2019-01-02 (aviso de
ventas, -10% al día siguiente), NVDA 2019-01-28, AMD 2022-10-06 y BA
2024-10-11 (preliminares), guías de PFE y JNJ entre reportes—. Mueven el
precio, pero ninguna regla de "salir antes" podría haberlos esquivado. Se
dejan en el archivo; la medición declara si cuentan como riesgo sin disparar
salidas, o se corre con y sin ellos. (Resuelto: cota optimista y
conservadora, ver arriba.) El JSON vive en el droplet en
`/home/trader/ib-bot/datos-estudio-reportes/reportes_8k.json`.

**Corrección del orden, 28/10/2026.** Hasta ese día `medir_salida_antes_de_reporte.py`
ordenaba las operaciones por fecha de ENTRADA, y `soportabilidad.medir` exige
el orden por SALIDA (no reordena: una pérdida se sufre cuando se materializa).
Ordenadas por salida, **todo lo que no depende del orden queda idéntico**
—operaciones, P&L, peor operación, cola, la descomposición de M-70— y también el
veredicto global (INTERCAMBIO, que lo deciden el P&L y la cola). Cambia **un**
veredicto de dolor: 24 diferido, B optimista, de PASA a **INTERCAMBIO**: mejora
la caída (18,0% → 16,7%), los dólares y los días de la peor racha (183 → 66
días) y la racha por operación, pero **empeoran los días bajo el agua, de 844 a
916**. Vender antes del reporte acorta las rachas y alarga la sequía.

### M-55 · Noticias de fin de semana y ventana del lunes (24-25/10/2026)

**REEVALUADO la misma noche (24/10/2026), PENDIENTE de la decisión del usuario.**
Las noticias no son puerta de entrada (`signal_filter.py:154` solo añade un
motivo de texto); solo llegan al prompt de Claude, cuyo valor no está medido, y
el estudio que da el +863.260 NO usa noticias. Recomendación dada: hacer el 1
(solo el texto), DESCARTAR el 2 (sin ventaja medida, añade ruido), y NO
construir el aviso del 3 hasta que el usuario decida su política ante reportes
(seguir al sistema siempre, o revisar cada uno): el resultado medido YA incluye
sostener a través de reportes, y salir antes es una desviación no medida que
puede cortar justo la cola derecha de la que vive el ratio 4.0. Para MSFT
(reporta 28/10 amc) basta la tarea programada `recordatorio-msft-earnings-28oct`
(martes 27/10 09:00).

Acordado el 24/10/2026, para después del reinicio del plan (lunes 26/10):

1. **HECHO el 25/10/2026** (Telegram, log, dos docstrings; ventana leída de
   `lookback_hours`; `tests/test_noticias_fin_de_semana.py`, 3/3 mutantes
   mueren, 1284 passed). **El aviso de noticias de fin de semana mentía.** `_noticias_fin_de_semana`
   (`src/main.py`) dice *"el contexto se incluirá en el análisis del lunes"*,
   pero descarta la decisión y no guarda nada. Corregir el texto para que diga
   lo que pasa.
2. **La ventana de noticias del lunes, desde el cierre del viernes.** Hoy son
   `lookback_hours: 48` fijas, con granularidad de fecha: el lunes 08:20
   llega al sábado y deja fuera el viernes 16:00-24:00. Lo que entra del fin de
   semana entra por coincidencia de ventana, y el tope de 15 artículos por
   símbolo puede echar las del sábado.
3. **Calendario de resultados (earnings).** El bot no lo tiene, y el ratio 4.0
   sostiene a través de reportes de forma rutinaria (peor operación: −$94.312
   por hueco). Las noticias nocturnas entre semana NO se pierden —el monitoreo
   las pide frescas en la primera pasada tras la apertura— pero saberlas de
   noche tampoco sirve: el precio ya llega con el hueco. Lo accionable es lo
   que tiene fecha conocida. Orden: (a) ~~comprobar que Finnhub da
   `earnings_calendar` en el plan gratuito~~ **comprobado el 24/10/2026:
   el FUTURO sí** (MSFT: 2026-10-28, `hour: amc`, con estimados), **el
   HISTÓRICO no** (2023 completo devolvió 0). La medición (c) necesita otra
   fuente de fechas. De paso: `company_news` de MSFT devolvió **119** artículos
   en dos días contra el tope de 15 — refuerza el punto 2; (b) aviso por
   Telegram N días antes del reporte de un símbolo con posición, sin decidir
   nada; (c) medir en el estudio sostener vs salir antes del reporte, y solo
   entonces decidir una regla. El aviso no espera a la medición: avisar no
   cambia ninguna operación.

### M-56 · La fecha límite de IBGateway (15/12/2026) y por qué el 7/11

- **FECHA LÍMITE: IBGateway deja de funcionar el 15/12/2026.** El droplet corre
  la **1045.1** y el mínimo soportado pasa a ser **1050.1**. Lo avisa IB en cada
  conexión con `error 2172 (reqId=-1)`, visible el 08/10/2026 al correr
  `scripts/verificar_indice.py`. Cuando llegue la fecha el bot **deja de
  conectar**, y con él se paran el libro sombra y su variante — justo las dos
  cosas que necesitan acumular muestra sin huecos.

  **INVESTIGADO el 13/10/2026 y es más pequeño de lo que se temía. Plan completo
  en `docs/ACTUALIZACION_IBGATEWAY_15DIC.md`.** En resumen: IBGateway corre en
  Docker con `image: ghcr.io/gnzsnz/ib-gateway:stable`, el canal `stable` **ya
  está en 10.50.1f** —cumple el mínimo—, IBC viene dentro de la imagen (3.24.2)
  y **no hay `volumes:`**, así que no hay ajustes que migrar. Es
  `docker compose pull && up -d`, sin editar nada.

  **El riesgo NO es la versión, es la vuelta atrás.** Una etiqueta flotante se
  resuelve al hacer `pull`, así que el container viejo corre 10.45.1 aunque el
  compose diga `stable` — y una vez pulleado **no se puede despullear**. Hay que
  anotar el digest ANTES, porque ese dato desaparece con el pull. Y el
  autorreinicio diario de las 23:45 UTC sale de un defecto no declarado que
  puede cambiar entre versiones; su línea base está en §5.

  **AGENDADO: sábado 7 de noviembre de 2026**, acordado el 21/10. El más
  temprano a propósito — deja **cuatro sábados de reserva** (14, 21, 28) si el
  pull rompe el inicio de sesión, en vez de una sola oportunidad. Y cae 34 días
  antes del 11/12, que es cuando el libro sombra llega a sus 30 cerradas: una
  interrupción no tocaría la meta.

  No un viernes (el ciclo de 15:00 NY resuelve el llenado contra el lunes), no
  domingo de 15:00 a 17:00 NY (mantenimiento de IB, los síntomas se mezclarían),
  y no el 28/11 (sábado tras Thanksgiving, media sesión el 27 y solo 17 días de
  margen).

  **REPROGRAMADO el 05/11/2026 al domingo 15/11, 17:00 NY** (16:00 zona del usuario (UTC−6, sin horario de verano)),
  decisión del usuario: la cuota semanal de Claude al 91% no dejaba margen si
  la actualización falla a medias. A las 17:00 NY y no antes, por el
  mantenimiento. Se pierde el domingo de colchón (solo la noche antes del
  pre-market del 16/11); quedan 21 y 28 de reserva.

  **HECHO el 15/11/2026** (pull 22:16 UTC, bot arriba 22:26 UTC): 10.50.1f por
  digest, login de IBC completo, sin `error 2172`, cuenta de papel validada.
  **Lo que el plan no preveía:** el contenedor nuevo arrancó con la API en
  **solo lectura** (`error 321`, y las consultas de órdenes abiertas y
  completadas por tiempo agotado). El ajuste de la versión vieja estaba guardado
  dentro del contenedor, no en el compose ni en el `.env`, y se perdió al
  recrearlo. Arreglo, aprobado por el usuario: `READ_ONLY_API=no` en el
  `environment` del compose; después, 0 errores 321. Lección: **todo ajuste de
  la pasarela del que dependa el bot se declara en el compose**, no en la GUI.
  Otros cambios: memoria del contenedor 217 → ~350-430 MiB; `TimeZone`
  `Africa/Abidjan` → `Etc/UTC` (ambos UTC, el autorreinicio debe seguir a las
  23:45 UTC: se confirma en el paso 8). Respaldo de `state/` lanzado a mano a
  las 16:11 zona del usuario (UTC−6, sin horario de verano) (la tarea de las 15:00 no corrió otra vez).

### M-57 · Correr un estudio largo en el droplet, y el despliegue (texto de §4 hasta el 26/10/2026)

### Despliegue: el droplet NO es un repositorio git

Se despliega con tar + scp. `git merge` allá falla con *"not a git repository"*.

El código que corre vive en **`/home/trader/ib-bot/app`** (es el `WorkingDirectory`
de la unidad de systemd). `~/ib-bot` es la casa de IBC y del venv: extraer ahí no
despliega nada. Hubo un `subir-proyecto.ps1` que hacía `scp` a la raíz; estaba
obsoleto y se borró el 06/10/2026.

Los bloques **locales** son bash, no PowerShell: la terminal por omisión del
usuario es PowerShell 5.1, que **no tiene `&&`** (*"El token '&&' no es un
separador de instrucciones válido"*). O se corren en Git Bash, o se parten en
líneas sueltas.

```bash
# Local: armar y verificar el paquete
tar --exclude=__pycache__ --exclude=.pytest_cache -czf /c/tmp/deploy.tgz \
    src tests docs config config.yaml health_check.py requirements.txt pytest.ini scripts
tar -tzf /c/tmp/deploy.tgz | grep -cE "^state/|\.env|logs/"   # DEBE dar 0
scp C:/tmp/deploy.tgz usuario@<IP_SERVIDOR>:/tmp/
```

```bash
# Droplet: extraer y probar
cd /home/trader/ib-bot/app && tar -xzf /tmp/deploy.tgz -C /home/trader/ib-bot/app \
  && find . -name "__pycache__" -type d -prune -exec rm -rf {} + \
  ; ~/ib-bot/venv/bin/python -m pytest tests/ -q
```

No hace falta parar el servicio: Python ya tiene su código en memoria y el cambio
entra en el siguiente reinicio, **que ejecuta el usuario**.

### Correr un estudio largo en el droplet: tres trampas, las tres pisadas

Las tres costaron una corrida el 21/10/2026.

- **`961 MiB de RAM`, y el bot ya usa ~675.** Quedan ~286 MiB libres más 3 GiB
  de swap. Un walk-forward de 24 símbolos × 2.511 velas × 360 pliegues cabe
  **justo**, y la primera corrida murió sin dejar rastro —lo más probable, por
  memoria; no se confirmó porque `dmesg` pide sudo—. Vigilar con
  `ps -o pid,etime,time,%mem,rss,cmd -p <pid>`: si el RSS del estudio pasa de
  ~400 MB, pararlo antes de que el kernel elija a quién mata. **Normalmente
  elige el de mayor RSS, pero no está garantizado: puede tocarle a `src.main`.**
- **`python` sin `-u` no escribe nada durante horas.** Con el stdout redirigido
  a un archivo, Python usa búfer de bloque (~8 KB), y los encabezados del script
  son unos cientos de bytes. Un log vacío **no** significa que esté colgado.
  Lanzar siempre con `-u`.
- **`cd X && nohup cmd &` da el PID equivocado.** El `&` manda a segundo plano
  la lista **entera** en una subshell, así que `$!` es el PID de la subshell y
  no el del proceso. Usar `;` en vez de `&&`:

```bash
cd /home/trader/ib-bot/app ; nohup ~/ib-bot/venv/bin/python -u scripts/walkforward_multi.py \
    ~/ib-bot/datos-estudio ~/ib-bot/datos-estudio-confluencia > ~/remedicion.log 2>&1 & echo "PID: $!"
```

El log vive en `/home/trader/ib-bot/app/logs/trading_bot.log`, no en
`ib-bot/logs/`. Su columna de hora es **NY**, con la hora local del usuario al
lado.

Detalle completo en `RESUMEN_SESION.md`, incluida la tabla de qué md5 de `state/`
cambian con el servicio corriendo (**`trading_state.json` cambia siempre**: lo
reescribe la tarea periódica cada minuto; no es que la extracción lo haya
pisado).

### M-58 · Dónde se escribe qué (14/10/2026) y el defecto recurrente (texto de §7-§8 hasta el 26/10/2026)

### El defecto recurrente de este proyecto

**Documentación o verificación que se separa en silencio de lo que de verdad
gobierna.** Ha aparecido cuatro veces:

- El prompt anunciaba un ratio de 1.5 hardcodeado mientras la configuración
  decía 4.0. Sin el arreglo, el bot habría dejado de operar sin ningún error.
- Un test leía rutas de configuración falsas y pasaba por coincidencia, porque
  `.get(clave, defecto)` devolvía el defecto que casualmente coincidía.
- El validador de niveles rechazaba el 49,5% de los niveles que el propio
  generador producía, por coma flotante en el borde de la banda. Las pruebas
  comprobaban que los niveles cayeran *dentro* de la banda, nunca que el
  validador los aceptara después.
- El panorama registraba en el log las pasadas que se callaban y no las que
  hablaban, así que un día entero de producción quedó ilegible.
- El libro sombra leía de `Panorama.candidatos`, que excluye los símbolos con
  posición en la cuenta real — o sea, heredaba el sesgo de las aprobaciones del
  usuario, que es justo lo que su docstring prometía eliminar.

Cuando algo se mide o se documenta, **la prueba tiene que atar el documento al
código**, no describirlo.

### Zonas horarias: muerde

Tres zonas en juego y se han confundido dos veces en una semana.

| zona | offset | para qué |
|---|---|---|
| UTC | — | todo lo persistido |
| Mercado (Nueva York) | UTC−4 en verano | **todas** las horas de tareas y la apertura/cierre |
| Usuario (zona del usuario) | UTC−6, **sin horario de verano** | solo para mostrar |

Después de las ~18:00 en la zona del usuario, la fecha del droplet ya es la del día
siguiente. Al filtrar el log, **anclar siempre la fecha**: un rango por hora sin
fecha engancha líneas de días anteriores y ya produjo un diagnóstico falso.

## 8. Dónde está lo demás

| documento | qué contiene |
|---|---|
| `docs/ROADMAP.md` | **registro NARRATIVO**: cómo se encontró cada cosa, qué se creía antes, qué errores se cometieron. No lleva lo vigente — eso está en §5 y §6 de aquí. |
| `docs/ARCHITECTURE.md` | módulos y por qué están separados así |
| `docs/TRADING_LOGIC_GUIDE.md` | la lógica de decisión en detalle |
| `docs/APPROVAL_FLOW_GUIDE.md` | el flujo de `/execute` y sus cuatro puertas |
| `docs/ORDER_MANAGEMENT_GUIDE.md` | brackets GTC con vínculo OCA, cierres, remanentes |
| `docs/SAFETY_CHECKLIST.md` | qué verificar antes de cada cambio con riesgo |
| `docs/DEPLOYMENT_GUIDE.md` | despliegue y systemd |
| `docs/ACTUALIZACION_IBGATEWAY_15DIC.md` | el plan del corte del 15/12, con vuelta atrás. **Fecha fija.** |
| `docs/SIGUIENTE_PASO_SIMBOLOS.md` | decisiones del universo de 16 y el caso TTWO/broker secundario |
| `RESUMEN_SESION.md` | zonas horarias, despliegue verificado, decisiones de origen |

> **DÓNDE SE ESCRIBE QUÉ, decidido el 14/10/2026.**
>
> **Lo que gobierna va en §5 y §6 de ESTE archivo.** La regla, el número, la
> trampa, el cómo aplicarlo. Es el único registro vivo.
>
> **La historia va en `docs/ROADMAP.md`:** cómo se encontró, qué se creía antes,
> qué errores se cometieron. Se cita **con el título y la fecha de la entrada**,
> nunca con un "ver ROADMAP.md" — un puntero impreciso a 2.700 líneas no es un
> puntero.
>
> **Why dos archivos y no uno.** `ROADMAP.md` se anunciaba como "el más
> importante" y llevaba nueve días sin tocarse, porque **no se carga
> automáticamente y un registro que nadie carga no se lee**. Mantener dos
> registros *vivos* garantiza que el no-cargado derive. Pero §5-§6 era el 69% de
> un archivo que se carga siempre y crece sin límite, y la mayor parte de ese
> bulto eran relatos, no reglas.
>
> La solución no es archivar el histórico: es **separar el trabajo**. Como
> registro narrativo, estar atrasado deja de ser un defecto. El fallo se elimina
> en vez de trasladarse.
>
> **Coste aceptado:** quien quiera el *por qué* completo de algo abre dos
> archivos. Se acepta porque la regla se consulta constantemente y la historia
> casi nunca — pero obliga a que el puntero sea exacto.
>
> **Hueco conocido:** del 06 al 11/10/2026 no hay narrativa. Lo medido de esos
> días está completo aquí en §6; no se rellenó a propósito.

### M-59 · Avisos del panorama y el latido de urgencia (texto completo hasta el 26/10/2026)

## Avisos sobre el panorama que conviene no olvidar

- **La señal se calcula sobre velas DIARIAS**, cacheadas 4 horas. Entre la
  apertura y el cierre la confluencia apenas se mueve; lo que cambia cada media
  hora son las cifras dependientes del precio. **Pasar a velas horarias para
  "refrescar la señal" invalidaría el estudio walk-forward completo.**
- **Los tamaños del panorama son un techo**, no una promesa: dimensiona con
  `factor_correlacion = 1.0` y el ciclo real puede recortar.
- **Un candidato no tiene tramo (`zona`)**, y no es un olvido: sus niveles salen
  del precio de ahora, así que el avance vale siempre `1/(1+ratio)` para todos
  los símbolos y en todas las pasadas.
- El panorama manda mensaje **solo si cambia algo discreto**, con suelo de 90
  minutos entre envíos. Hay dos excepciones al **suelo**: una posición en el stop
  o junto a él, y —desde el 21/10/2026— una posición **sin precio**. El suelo
  protege de la molestia, nunca de la pérdida.

  **AHORA SÍ ATRAVIESA "NADA CAMBIÓ", pero sigue respetando el suelo
  (22/10/2026).** La urgencia —posición en el stop **o sin precio**— pasa la
  puerta de la huella y se convierte en un **latido** paceado por el suelo de 90
  minutos. El salto del suelo sigue reservado a que algo haya cambiado de verdad.

  | huella | urgencia | suelo | ¿envía? |
  |---|---|---|---|
  | cambió | — | pasa | sí |
  | cambió | sí | no pasa | sí — exención original |
  | cambió | no | no pasa | no |
  | **igual** | **sí** | **pasa** | **sí — latido** |
  | igual | sí | no pasa | no, el suelo frena |
  | igual | no | — | no |

  **Why NO se salta además el suelo, que era la petición literal:** sin el
  suelo, una posición parada junto a su stop mandaría un mensaje **cada 30
  minutos — 48 al día**, que es exactamente la molestia para la que el suelo
  existe. Con el latido son ~4 al día de sesión.

  **El defecto que arregla, encontrado el 21/10:** esto decía *"pasa siempre"* y
  no era siempre. Las exenciones viven en `_cadencia_permite_enviar`, que se
  llamaba **después** del `return` por huella sin cambios, así que una posición
  tres pasadas seguidas en `JUNTO_AL_STOP` se quedaba callada — y la exención
  que debía protegerla nunca se consultaba.

  **How to apply: lo que fijan las pruebas es la DISCRIMINACIÓN.** Una de solo
  "la urgencia late" seguiría verde si alguien hiciera que cualquier panorama
  atravesara la puerta, y entonces el bot hablaría en cada pasada tuviera algo
  que decir o no — el defecto del 29/09/2026, con 10 envíos en 13 pasadas. Lo
  cubre `TestElLatidoDeUrgencia` en `tests/test_panorama_envio.py`, con las dos
  mitades: que late, y que **respeta el suelo**. Los cinco mutantes mueren,
  incluidos los dos que convierten el latido en spam.

### M-60 · Texto de §3 (vigilar 16, operar 8), §7 (hábitos) y §9 (hoja de ruta) hasta el 26/10/2026

**VIGILAR Y OPERAR SON DOS LISTAS DISTINTAS desde el 20/10/2026.**

| | lista | cuántos | quién la usa |
|---|---|---|---|
| **operar** | `simbolos_habilitados()` | **8** | el ciclo de entrada, Claude, las órdenes |
| **vigilar** | `simbolos_declarados()` | **16** | el panorama, y por tanto los libros sombra |

Universo **habilitado desde el 05/10/2026: 8 símbolos, uno por sector** — NVDA
MSFT KO UNH JPM XOM CAT DIS. Los otros ocho siguen `enabled: false` y **el bot
no los opera**, pero el panorama **sí los vigila**.

**Why vigilar 16:** el libro sombra registra desde `panorama.filas` y su ritmo lo
limita el número de símbolos vigilados —una operación viva por símbolo—. Con 8
son 1,7 cierres por semana y sus 30 operaciones llegaban en **febrero de 2027**;
con 16 son 3,5 y llegan en **diciembre de 2026**. El panorama es mecánico y
gratis: la aceleración no cuesta ni una llamada a Claude, porque el ciclo de
entrada recorre `simbolos_habilitados()` por su cuenta.

**Why NO habilitar 16**, que es la tentación obvia y no acelera nada: el libro
sombra no mira si el símbolo es operable —por diseño, desde el 01/10—, así que
habilitarlos no añade una sola operación al libro. Lo que sí haría es revertir la
decisión medida del 05/10: **con 16 símbolos y tope de 8 el tope rechazaba el 60%
de las señales por orden de llegada**, y aparecen pares sobre el umbral de
correlación de 0,70. Operar 16 es una decisión aparte y con su propio coste.

**`FilaPanorama.operable`** es lo que mantiene honesto el mensaje: `es_candidato`
lo exige, y Telegram filtra por él los bloqueos y los huecos de datos. Sin eso,
los 8 deshabilitados aparecerían como *"comprables ahora"* — compras que el bot
nunca hará. El defecto por omisión es `True` (para no reescribir las pruebas que
construyen filas a mano) y lo que lo hace seguro es
`test_el_panorama_marca_operable_en_cada_fila`, que exige que el camino de
producción lo fije siempre.

**Costes aceptados:** el panorama manda más mensajes —16 símbolos generan más
cambios discretos, con el suelo de 90 minutos como tope— y pide ~17 peticiones
históricas al día contra un límite de 60 cada 10 minutos.

Uno por sector resuelve el reparto de ranuras —con 16 símbolos y tope de 8,
quién entraba lo decidía el orden de llegada, y el tope rechazaba el 60% de las
señales— y los 8 elegidos no tienen ni un par sobre el umbral de correlación de
0,70, así que el reductor no se dispara nunca.

Dos hábitos que han pagado solos en este proyecto:

**Verificar contra la fuente, no inferir — y después verificar la verificación.**
Repetidamente una conclusión sólida se derrumbó al medirla bien: un backtest de
+57.782 pasó a −62.199 bajo walk-forward; conclusiones sacadas de 2 símbolos se
invirtieron con 24.

**Prueba de mutación como estándar.** Antes de dar un arreglo por bueno, romper
a propósito lo que arregla y confirmar que las pruebas se ponen rojas. Esto ha
cazado huecos reales: una puerta de riesgo que existía pero no estaba conectada a
la ruta de dimensionamiento, y una vigencia por ciclo que `Config` leía y
`strategy` ignoraba.

## 9. Hoja de ruta acordada

El usuario eligió este orden y la razón de cada paso:

1. **Núcleo + panorama mecánico** — hecho. Foto gratuita de los 16 símbolos cada
   30 minutos: confluencia, precio, niveles de ATR, tamaño en USD y porcentajes.
   Cero coste de IA, y hay una prueba que lo fija.
2. **Consultas manuales** (`/pregunta`, `/analiza`) — hecho. Sub-cupo propio para
   que no toquen el presupuesto de las entradas.
3. **Libro sombra** — hecho el 01/10/2026. Registra qué habría hecho el camino
   mecánico en cada señal y sigue el precio hasta stop o target, sin ejecutar.
   Guarda hechos crudos y con P&L bruto; `scripts/reportar_libro_sombra.py`
   aplica costes y el tope de posiciones al leer, porque del registro sin filtrar
   se derivan las dos lecturas y del filtrado ninguna. **Acumulando muestra: no
   tomar decisiones con menos de 30 operaciones cerradas.**
4. **Claude solo en la transición a ≥3/5** — pendiente. Hoy se le pregunta
   incluso con 0/5 confluencia: el 29/09 se gastó una llamada sobre TTWO con cero
   indicadores alcistas. 32 análisis por debajo del umbral no han producido ni
   una compra.
5. **Camino mecánico ejecutable** — último, y solo cuando el libro sombra diga
   que vale y esté resuelto el reparto de ranuras. **Desde el 24/10/2026 es
   también la salida de la capa de Claude**: su barra no llega a tiempo, así que
   la decisión sobre Claude se toma aquí, con la ventaja del libro sombra
   (~marzo 2027) y no con la calidad de su selección. Ver la entrada de la capa
   de Claude en §6.

### M-61 · Los supuestos del doble de IB, confirmados contra IB real (26/10/2026)

- **Los cuatro supuestos de `IBFalso` se confirman contra la cuenta paper**
  (`scripts/verificar_supuestos_del_doble.py`, clientId 84, compra límite de 1
  acción de F a $1 con el cierre en 11,58, cancelada al instante; sin residuo):

  | | supuesto | IB real |
  |---|---|---|
  | S1 | lo colocado aparece en `openTrades()` | sí (orden 5, `PreSubmitted`) |
  | S2 | `cancelOrder` deja `PendingCancel` de forma síncrona | sí |
  | S3 | tras ceder el control llega a `Cancelled`, sale de `openTrades()` y sigue en `trades()` | sí |
  | S4 | sin conexión, `qualifyContracts` y `placeOrder` lanzan | sí, `ConnectionError: Not connected` |

  **Consecuencia: el doble se porta como IB POR OMISIÓN desde ese día.**
  `colocadas_en_sesion = True` y `qualifyContracts` lanza sin conexión. Antes de
  cambiarlo se midió qué dependía de la diferencia: con el doble fiel **solo
  cambió una prueba de 1383**, `test_F1_la_venta_atascada_se_cancela_antes_de_proteger`,
  que exigía `openTrades() == []` cuando lo vivo era la protección nueva —un
  supuesto de la prueba, no un defecto del bot—. Se reescribió para afirmar lo
  que importaba: la venta atascada ya no está viva y lo único vivo es el par
  STP + LMT nuevo. 1383 passed.

  **Why importa:** ese mismo día el doble se había separado dos veces de IB y en
  las dos un mutante sobrevivió porque la prueba no reproducía el caso real
  (M-08). Las pruebas de protección y cancelación descansan ahora sobre un
  comportamiento verificado, no recordado.

  **How to apply:** si se toca el doble en algo que IB decide —estados de
  órdenes, qué lista qué, qué falla sin conexión—, añadir el supuesto al script
  y correrlo contra la cuenta paper antes de fiarse.

### M-62 · Reconciliación parte B: las señales contra el gemelo (27/10/2026)

**PARTE B HECHA el 27/10/2026.** `src/backtest/reconciliacion_senales.py`, dentro
del mismo `scripts/reconciliar_libro_sombra.py` que corre cada domingo con el
respaldo (la última línea sigue siendo `SIN EXPLICAR: N`, ahora con A + B).
Para cada señal del método de vela cerrada compara vela, referencia (= cierre),
límite, confluencia, ATR, stop y target contra el gemelo, y en el libro base
busca las **señales perdidas**: el gemelo dice "nace" con el símbolo libre en el
libro y el libro no la registró. Las **sobrantes** también: el libro la tiene y
el gemelo no, por confluencia o por símbolo ocupado.

**Criterios acordados con el usuario (26/10/2026):** fechas exactas; precios a 4
decimales; confluencia exacta contra la ventana del bot y, si difiere, mostrada
con las dos ventanas; stop/target a ±0,001 recalculados como producción con la
ventana de 6 M, y aparte su desviación contra el estudio (historia completa),
marcada si pasa del 0,5%; el tamaño no se reconcilia.

**Tres mediciones del 27/10/2026 que fijaron el diseño:**

1. **La ventana de 6 M no se puede reconstruir desde el respaldo.** El ATR es
   una media exponencial: empezar la ventana UNA sesión más tarde mueve el stop
   hasta 0,0049 (CAT), y en 5 de 16 símbolos pasa de la milésima. La caché del
   bot guarda solo el ÚLTIMO marco de cada clave (se renueva cada 4 h) y IB
   corre el inicio un día cada día (JNJ: 30/04 el 26/10, 01/05 el 27/10). La
   confluencia no lo nota: 0 de 112 cambios corriendo la ventana hasta 7
   sesiones.
2. **Las fuentes de velas coinciden en OHLC y no en volumen.** CSV del estudio
   contra caché del bot: 8.570 fechas solapadas, **OHLC idéntico**. El volumen
   difiere en 125, todas en la última semana del CSV: IB revisa el volumen de
   los días recientes (mediana 0%, p95 +0,02%, peor −4,74%). En 84 velas
   revisadas la confluencia no cambió ninguna vez. Al unir, gana la fuente más
   nueva.
3. **La caché solo se guarda en sesión** (el panorama corre de 09:30 a 16:00
   NY), así que la vela del día nunca aparece cerrada. La fecha de guardado del
   marco de 6 M prueba qué día corrió el bot y acota qué velas ya evaluó
   (`evaluadas_hasta`); sin ella, la cota prudente se queda un día corta.

**Dos cambios de producción, decididos por el usuario el 27/10/2026:**

* **Cada señal registra `inicio_ventana` y `atr`** (campos opcionales de
  `OperacionSombra`; `_atr_mecanico` es el mismo cálculo que da el stop). Con
  ellos el ATR se rehace exacto desde las velas unidas. Las señales nacidas
  antes del despliegue que los trae no tienen veredicto exacto en los niveles
  (`NO_VERIFICABLE`, no cuenta como defecto).
* **El libro libera el símbolo como el gemelo**: una señal solo nace en una vela
  POSTERIOR a la última salida (`ultima_salida_por_simbolo`, en el base y en la
  variante). El gemelo hace `indice_libre_desde = indice_salida + 1`; el libro
  liberaba en cuanto la operación cerraba, también a media sesión, y podía
  registrar una entrada pegada a la salida —en la vela de salida, o en la
  anterior si cerró hoy— que el estudio no tiene nunca. Se encontró leyendo el
  código, antes de que ocurriera: las dos pruebas nuevas se pusieron rojas
  contra el código anterior. Una NO llenada no ocupa, igual que en el gemelo.

**Corte:** `DESDE_UTC = 2026-10-27T04:57:45Z`, el arranque que cargó el método de
vela cerrada (paquete subido 04:49:06, md5 igual a `master`). Las señales
anteriores no se reconcilian; solo cuentan para saber si el símbolo estaba
ocupado (`METODO_ANTERIOR` si el gemelo tenía señal en una vela que el libro
registró con el método viejo).

**El cero está verificado sobre el respaldo real del 27/10/2026 20:00:**

* Primera corrida: 0 señales comparadas (no nació ninguna desde el corte), 16
  símbolo-vela revisados (la vela del 26/10), 0 diferencias. **No es un cero
  vacío:** el gemelo calificaba en 3 (JNJ, MSFT, XOM) y los tres estaban
  ocupados por operaciones vivas del libro; los otros 13 no calificaban.
  Liberados a la fuerza en una copia, salen las 3 como SIN EXPLICAR.
* Una señal FIEL de JNJ construida con el código de producción sobre el marco
  real da 0 diferencias —la unión CSV + caché rehace el mismo ATR y la misma
  confluencia que el marco de 6 M—; stop +0,002, target −0,002, referencia
  +0,01 y la ventana corrida una sesión saltan cada una.
* La confluencia del gemelo contra la precalculada del estudio: 48 de 48.
* 18 de 18 mutantes mueren (las dos reglas de producción, el corte, la regla de
  ocupación, la tolerancia, la unión de velas, el enganche del script).
  Predicción declarada antes de correr: 0 comparadas, ~16 revisadas, 0
  perdidas. Se cumplió.

**Límites declarados:**

* ~~La variante no se revisa por señales perdidas~~ — **resuelto el 27/10/2026
  (M-65)**: su gemelo añade el régimen y el enfriamiento.
* Una señal perdida SIN EXPLICAR puede deberse a algo que el respaldo no ve: el
  gestor de riesgo la bloqueó (frenos de pérdida) o el panorama no corrió esa
  sesión. Se mira en el log.
* La historia completa une el CSV del estudio (hasta el 05/10/2026) con la
  caché; si una fuente deja de solapar con la anterior, sale un aviso de
  "hueco". Los marcos de 6 M dejan de solapar con el CSV hacia abril de 2027
  (en marzo todavía empiezan en septiembre de 2026); los de 2 Y aguantan más,
  pero solo existen para símbolos con operación viva. Pasado marzo, hay que
  extender el CSV del estudio.

**How to apply:** si `respaldos.log` dice `RECONCILIACION CON DIFERENCIAS`, el
detalle está en `reconciliacion-*.txt` junto al zip, con la causa de cada
línea. Una diferencia de confluencia es rara (0 de 112 y 0 de 84) y merece mirar
qué indicador cambió.

### M-63 · El cambio de hora del 01/11/2026: planificador y autorreinicio (27/10/2026)

**Revisión hecha el 27/10/2026, cuatro días antes de que Nueva York pase a
UTC−5.** Lo primero que corre después es el pre-market del lunes 02/11 a las
08:20 NY.

**Lo que estaba bien, y queda atado por prueba:** ningún desfase fijo en código,
YAML ni scripts (todo pasa por `ZoneInfo`). Las tareas a hora fija se mueven
en UTC con el cambio, como deben: el pre-market del 02/11 corre a las 13:20
UTC, no a las 12:20; el pre-análisis del viernes 30/10 sigue en horario de
verano; el monitoreo usa la apertura de Nueva York. La ventana de domingo del
health-check pasa por `ahora_mercado`. Los vigilantes (latido, sesión,
reintentos) miden en UTC. Festivos y medios días de noviembre y diciembre, y
el Viernes Santo de 2027, están en `timeutils.py`.

**Defecto encontrado y arreglado: el intervalo del planificador.**
`Tarea.debe_ejecutarse` restaba dos instantes en hora de mercado. Python resta
dos `datetime` con la MISMA `ZoneInfo` como horas de reloj, sin mirar el
desfase, y `ZoneInfo("America/New_York")` es siempre el mismo objeto (se
cachea). Comprobado: de 01:59 EDT a 01:00 EST, un minuto real, la resta da
**−59 minutos**. Efecto: la **tarea periódica de seguridad** —reconciliación de
posiciones, protecciones, discrepancia de cuenta— se habría parado una hora el
domingo 01/11 de 01:00 a 02:00 NY, con el mercado cerrado. Ninguna falsa
alarma: el latido lo escribe el bucle y el vigilante mide en UTC. En primavera
(14/03/2027), al revés: las tareas largas (noticias de fin de semana, cada 240
min) se adelantaban una hora. Ahora el intervalo se mide en UTC. Tres pruebas
de `tests/test_planificador_cambio_de_hora.py` estaban rojas con el código
anterior; las tres de horas fijas ya pasaban.

**El autorreinicio de IBGateway es 23:45 UTC fijo: desde el 01/11 cae a las
18:45 NY.** La pasarela corre con `TimeZone=Africa/Abidjan` (UTC, sin horario
de verano) en `jts.ini`, y IBC tiene vacías `AutoRestartTime`,
`AutoLogoffTime`, `ColdRestartTime` y `ClosedownAt`: es el horario por omisión
de IBGateway contado en UTC. Consecuencias:

* **Funcional, ninguna.** Las siete menciones de "19:45" en el código son
  comentarios; la lógica decide por duración (10 minutos de caída), no por la
  hora. 18:45 NY sigue fuera de sesión. Los comentarios genéricos dicen ahora
  "23:45 UTC"; los que fechan un caso concreto (21 y 23/10) se quedan.
* **La línea base de M-07 cambia de hora**: el pico pasa de la hora 19 a la 18
  NY. El plan del 07/11 comparaba contra "hora 19" y habría hecho parecer que
  la actualización movió el reinicio. Corregido en
  `docs/ACTUALIZACION_IBGATEWAY_15DIC.md`: capturar la línea base el 06/11 y
  anotar `TimeZone=` antes del pull.
* **No se cambió la zona de la pasarela** para conservar las 19:45: sería tocar
  IBGateway una semana antes de actualizarlo, y dos cambios juntos no se
  distinguen después.

**Predicción declarada:** a partir del 01/11 las reconexiones diarias del log
aparecen a las 18:45 NY (23:45 UTC), en la misma cantidad (4-6 al día).

### M-64 · El arreglo de la coma flotante, confirmado en producción (27/10/2026)

**El arreglo del validador del 30/09/2026** (tolerancia relativa de 1e-9;
rechazaba el 49,5% de los niveles mecánicos, que caen justo en el borde de la
banda) **quedó sin confirmar en producción casi un mes.** Medido el 27/10 sobre
`trading_bot.log*` del droplet, que cubre del 08/08 al 27/10. Es una medición
retrospectiva: no se declaró predicción antes; el criterio fue el mecanismo
del arreglo, no una cifra.

**Cronología, de los commits y los reinicios del log:** el suelo de cadencia de
90 minutos y el registro de envíos entraron con el reinicio del 29/09 23:22 NY;
el arreglo, con el del **30/09 22:40 NY** (commit cuatro minutos antes). El 30/09
es así el único día con el formato de log nuevo y SIN el arreglo: sirve de
"antes".

| | 30/09 (sin arreglo) | 01/10 → 27/10 (19 sesiones, ~250 pasadas) |
|---|---|---|
| pasadas con `niveles_invalidos` | 11 de 13, hasta 11 símbolos a la vez, entrando y saliendo | **0** |
| candidatos por pasada | media 1,1 (máx. 2) | 01/10: media 4,2 (máx. 5); después, 0,4-3,5 |
| panoramas enviados | 4 de 13 | mediana 2 (1-3) |

1. **El mecanismo, confirmado:** la única aparición posterior al arreglo, el
   01/10 a las 09:30:31, es el lado ANTES de ocho símbolos (AMD CAT DIS GOOGL
   MSFT TTWO UNH XOM) que **salieron** de `niveles_invalidos` en la primera
   pasada con el arreglo. Después, ninguna en 19 sesiones. El conteo ve la
   puerta cuando existe —el 30/09 la vio en 11 pasadas—, así que el cero no es
   ceguera.
2. **Los candidatos subieron, en la transición:** de 1,1 a 4,2 de un día al
   otro, con los ocho símbolos liberados a la vista. El nivel después no se
   compara con el de antes: lo mueven el mercado, el universo de 8 operables
   (05/10) y `FilaPanorama.operable` (20/10).
3. **Los envíos bajaron sobre todo por el SUELO, no por el arreglo.** El
   29/09 se enviaron 10 de 13 (ROADMAP); el 30/09, ya con el suelo y todavía con
   el defecto, 4 de 13: cerca del máximo que el suelo permite con pasadas cada
   30 minutos (~5). Con el arreglo, mediana de 2: el suelo deja de ser lo que
   frena, porque desapareció el vaivén de `bloqueo` que cambiaba la huella.

**La pregunta que dejó abierta el ROADMAP** —cuántas entradas del camino de
Claude se perdieron por el "4.00 por debajo del mínimo exigido (4.00)" entre
el 27/09, cuando el ratio subió a 4.0, y el arreglo—: **ninguna.** En la bitácora
de esa ventana hay 4 análisis de entrada, los cuatro con `bloqueos: []`, una
recomendación generada (NVDA, 28/09) y ningún evento con el texto del rechazo.
En el log, tampoco.

### M-65 · El gemelo de la variante, y su enfriamiento corrido una sesión (27/10/2026)

**La parte B revisa ahora también las señales perdidas de la variante.** Su
gemelo es el del base más las dos reglas congeladas el 07/10 (M-28, M-29),
leídas de `repetir_senales`, que es lo que el estudio midió:

* **Régimen:** el cierre del índice (SPY) contra su media de 50 sesiones, **en la
  vela de señal**. Una fecha sin media no autoriza —el estudio la deja fuera de
  `fechas_permitidas`—, y se informa como "desconocido", no como "bajista".
* **Enfriamiento:** tras una salida por STOP en la vela X, la señal puede ser la
  **X+17** como pronto (`indice_salida + 1 + 16`). Salir por target no enfría.

El régimen sale de las velas de SPY de la caché (2 Y; no hay CSV del estudio para
SPY, y la media de 50 no lo necesita). `bloqueo_del_gemelo` reúne ocupación,
régimen y enfriamiento, y lo usan igual las perdidas y las sobrantes.

**Defecto encontrado leyendo el código, antes de que ocurriera: la variante
reentraba una sesión antes que su regla.** Producción exigía
`sesiones < 16`, con `sesiones` contando desde la salida hasta la vela de señal
incluida: dejaba nacer la señal en la X+16. **Decisión del usuario (27/10/2026):
igualar al gemelo** —`sesiones <= 16`—, como la regla de liberación de M-62. La
prueba del borde (16 sesiones todavía enfría) estaba roja contra el código
anterior; la otra mitad (17 vuelve a nacer) ya pasaba. Hasta hoy no había
mordido: la variante tiene un solo stop, NVDA el 16/10, y su vela X+16 aún no
llegó.

**Sobre el respaldo real del 27/10/2026:** la variante revisa 16 símbolo-vela
(la vela del 26/10), 0 comparadas, 0 diferencias, como se predijo. **No es un
cero vacío:** JNJ, MSFT y XOM calificaban y estaban ocupados en la variante, y
además el régimen era BAJISTA (SPY 765,37 contra una media de 767,59). Liberados
y con el régimen forzado a alcista, salen los tres como SIN EXPLICAR; liberados
con el régimen real, ninguno.

**Mutación:** 8 de 8 mueren. Uno sobrevivió a la primera tanda —quitar el caso
"régimen desconocido" seguía bloqueando, solo que lo llamaba "bajista"— y lo
mató una prueba que exige el motivo correcto: "no sé" y "no" se arreglan
distinto (M-35).

### M-66 · Limpieza: la alerta de win rate, el 62% y la configuración que no gobernaba (27/10/2026)

**Origen:** una revisión externa del 27/10, contrastada línea por línea contra el
código antes de tocar nada. Todo es reporte, configuración o texto: no cambia
ninguna entrada ni salida, así que no toca la pregunta de M-10.

**1. Se retiró la alerta de win rate, y el 62% de los cinco sitios donde vivía.**
`config.yaml` declaraba un "baseline" del 62% y una alerta —enviada a Telegram
como CRÍTICA— si el win rate pasaba 3 semanas bajo el 45%. Eran cifras de la
época del R:B 1.5. Con R:B 4.0, `dolor_esperado.win_rate_esperado` mide 25,2%:
con una operación cerrada por semana, tres seguidas bajo el 45% pasan el 42% de
las veces (0,75³), y con dos, cada semana cae bajo el 45% el 56%. La alerta
empujaba a apagar el bot justo en las rachas que el sobre de dolor declara
normales: dos fuentes de verdad con cifras opuestas en el mismo reporte. El 62%
estaba además en el docstring y el mensaje del reporte, en
`TRADING_LOGIC_GUIDE.md` (todavía con R:B 1.5) y en **el criterio para pasar a
dinero real** de `APPROVAL_FLOW_GUIDE.md` §10, que pedía "cerca del 60-65%":
inalcanzable por construcción. Ahora el reporte muestra el acierto de
`dolor_esperado` y el equilibrio teórico `1 / (1 + R:B)` del ratio del YAML, las
dos atadas por pruebas; el criterio de §10 remite al acierto medido y al sobre
de dolor. Se retiró en vez de recalibrarla: el sobre de dolor ya vigila eso.

**2. `config.yaml` ya no declara `risk_management` ni `symbols`.** Eran
obligatorias y se cargaban en `Config`, pero ningún módulo leía esos atributos.
Las 12 claves de `risk_management` están en `risk_config.yaml`, con el mismo
valor salvo una: `risk_per_trade` decía **0.02** contra el 0.005 que gobierna.
`symbols` listaba solo NVDA y TTWO, los dos como habilitados.

**3. `risk_per_trade` ya no tiene valor por omisión.** `risk_manager` caía a
0.02 si faltaba la clave, cuatro veces lo validado. Ahora `config.py` no arranca
si falta o no es un número positivo. **Queda por revisar** el mismo patrón
(`.get(clave, valor)`) en los demás límites de riesgo.

**4. Los mensajes decían "0%".** Dos f-strings con `:.0%` mostraban el 0,5% como
"0%" ("rompería el límite de 0% por operación"); ahora `.1%`.

**5. Comentarios desfasados.** El de `entry_limit_slippage_delayed_pct` hablaba
de "2% → 2,8%", pero su razonamiento entero había caducado con M-33: desde el
12/10 el tamaño se calcula desde el peor llenado, así que el margen no infla el
riesgo, lo que hace es achicar la posición (~29% con el stop al 1,5%). El de
`correlation` hablaba solo de NVDA y TTWO. En la tabla del validador de
`TRADING_LOGIC_GUIDE.md` el tope del target decía 30%; el YAML dice 35%.

**Verificación:** 11 pruebas nuevas, las 10 que importan rojas antes del cambio,
y cada una por la razón correcta. La de `main.py` arma el reporte semanal con
tres semanas perdedoras: antes mandaba 3 mensajes, uno crítico; ahora 2. 9 de 9
mutantes mueren (el esperado o el equilibrio escritos a mano, el 60-65 de
vuelta, la alerta de vuelta en `main.py`, la validación quitada o aceptando cero,
los dos `.0%`, `risk_management` de vuelta en el YAML). 1455 tests.

**No se tocó** (de la misma revisión): las puertas de psicología (M-46, se
deciden en marzo) y el chequeo PDT (antes de dinero real; antes, confirmar con
IBKR la fecha de la regla nueva).

### M-67 · El sobre de dolor, re-medido: sus cifras eran de un simulador que ya no existía (28/10/2026)

**Por qué se re-midió:** el propio YAML lo pide cuando cambia la configuración,
y desde el 03/10 había cambiado el simulador. Predicción declarada antes de
correr: la réplica con los parámetros del script reproduciría el 25,2% y las
1.342 operaciones. **No los reprodujo**: 1.215 operaciones y 29,0%.

**Causa, confirmada contra la fuente y no supuesta:** el 13/10 `replay.py` dejó
de fijar stop y target sobre el precio PAGADO y pasó a fijarlos sobre la
referencia, como el bot (M-33). Con la entrada un 0,6% por encima, el target
queda más cerca del llenado y el acierto sube. El código del 05/10 (commit
`55c03c3`), sobre los mismos datos locales, reproduce las cifras del YAML:
1.348 operaciones, 25,1%, racha máxima 64 y **la sequía de 1.632 días exacta**.
El p95 de 18 no lo reproduce ni ese código (da 15): queda sin causa, como las
cifras retiradas de M-30.

**El script se separó de producción en silencio** porque declaraba sus
parámetros a mano: ni el cambio del 13/10 ni el deslizamiento de salida del 21/10
(M-40) le llegaron. Desde hoy los pide a `parametros_de_produccion`, con modelo de
llenado, y las pruebas comprueban que se los ENTREGA a la simulación; el
encabezado del informe sale de los parámetros (M-32).

**Cinco poblaciones con la configuración de hoy** (24 símbolos, 10 años salvo
donde se dice):

| | ops | acierto | racha p50/p95/máx | sequía | caída |
|---|---|---|---|---|---|
| A, parámetros del script del 03/10 | 1.215 | 29,0% | 2/13/50 | 1.557 d | 25,3% |
| B, producción, sin llenado | 1.215 | 29,0% | 2/13/50 | 1.342 d | 21,0% |
| **C, producción, con llenado** | **1.251** | **27,6%** | **3/14/65** | **844 d** | **18,0%** |
| D, los 8 operables, cadencia real, con llenado | 322 | 27,6% | 2/10/28 | 717 d | 9,1% |
| E, los 8 operables, diario, con llenado | 421 | 27,6% | 2/14/21 | 1.015 d | 11,2% |

**C reproduce exacto la referencia del estudio** —1.251 operaciones,
+$2.012.026, la cifra con que se validó la copia local de datos—, así que mide la
misma población que todo lo demás. **El usuario eligió C** frente a D: D es la
más parecida a la cuenta, pero tiene un cuarto de los datos, los 8 se eligieron
mirando estos mismos años, y su sobre es más ESTRECHO (una racha de 11 ya
saldría "fuera"). El sobre existe para que no se apague el bot en una racha
normal, y su error caro es avisar demasiado pronto.

**Lo que falló de la predicción**, para que conste: A no reprodujo (por lo
dicho); C dio más operaciones de las esperadas (1.251 contra 1.000-1.200: una no
llenada libera el símbolo antes); y para los 8 esperaba una sequía mucho más
larga y salió más corta (717 días).

**Nuevas cifras del YAML (escenario diferido):** acierto 0,276, rachas p50 3,
p95 14, máxima 65, sequía 844 días (11/11/2021 → 04/03/2024). El limpio da
1.265 operaciones, 26,6%, p95 14, máxima 64, sequía 817 días.

**Sin valores por omisión.** `sobre_de_dolor` caía a las cifras del 03/10 si
faltaba una clave; ahora `config.py` no arranca sin las seis. La referencia que
imprime `reportar_libro_sombra.py` (decía "24,6%") y la prueba de rentabilidad
de `test_backtest.py` (escribía 0,246) leen o están atadas al YAML.
**Verificación:** 12 pruebas nuevas, 11 rojas antes del cambio; 7 de 7 mutantes
mueren. 1467 tests.

**Lo que se escapó, corregido el mismo 28/10 antes de desplegar: la
procedencia.** El mensaje del sobre en el reporte semanal seguía diciendo
*"Referencia de 1.342 operaciones sobre 24 símbolos, sin tope y con la entrada
regalada"*: escrito a mano en `sobre_de_dolor.py`, y una prueba exigía el
`"1.342"`. Desplegado así, Telegram habría mostrado las cifras de C con la
procedencia de otra población, que es el defecto recurrente del proyecto. Ahora
la procedencia viaja con las cifras: dos claves más en `dolor_esperado`
(`operaciones_de_referencia: 1251` y `poblacion_de_referencia`), obligatorias
como las otras, y el script imprime el **bloque entero** listo para copiar,
población derivada de los parámetros (`con modelo de llenado` o `llenado
regalado`). Tres ataduras: las claves que emite el script son las que exige
`config.py` (`CLAVES_DOLOR_ESPERADO`); la población del YAML es la que el script
describe para el diferido; el mensaje cita la del YAML. **Predicción:** la
corrida real imprime el mismo bloque del YAML. **Resultado:** idéntico (0,276 /
3 / 14 / 65 / 844 / 1.251 y la población). **Verificación:** 10 pruebas nuevas,
rojas antes del cambio; 9 de 9 mutantes mueren. 1477 tests. Queda escrito a mano
el "Con ratio 4:1" del mensaje sin muestra: el ratio se cambia solo re-midiendo
el sobre (M-16), y entonces se revisa.

**Queda por re-medir, por la misma causa:** `deslizamiento_equilibrio_pct` (los
"20 pb de margen", medidos el 05/10 con el simulador anterior al 13/10). Hecho
el mismo día: M-68.

### M-68 · El equilibrio de deslizamiento, re-medido: 186 pb, no 80 (28/10/2026)

**Por qué.** `deslizamiento_equilibrio_pct` (0,0080) se midió el 05/10 con
`scripts/medir_sensibilidad_deslizamiento.py`, que escribía sus parámetros a
mano, igual que el sobre de dolor antes de M-67. Medía tres cosas que ya no son
producción:

1. **Niveles sobre el precio pagado** (simulador anterior al 13/10, M-33): hoy
   salen de la referencia.
2. **El deslizamiento de entrada cobrado también en cada stop**:
   `deslizamiento_salida_pct` sin declarar cae al de entrada, así que a 250 pb
   cada stop pagaba 250 pb. Producción declara un supuesto de salida propio,
   0,1% (M-40).
3. **Margen fijo en 0,6%** con deslizamientos de hasta 250 pb. Eso rompe la
   precondición del techo de `repetir_senales` (deslizamiento ≤ margen):
   dimensiona desde un límite que el llenado supera, y en producción esa orden
   no habría llenado.

**Definición, declarada antes de correr:** en cada nivel d, margen = d y sin
modelo de llenado, es decir, **cada entrada llena justo en su límite**. Es el
peor caso si alguien subiera el margen a d, que es lo que guarda la prueba
`equilibrio > tope`. Con el modelo de llenado el deslizamiento no significa
nada, porque el llenado sale de la vela. Lo demás, de `parametros_de_produccion`.
24 símbolos, 10 años (copia local, CLAUDE.md §4).

**Predicción:** equilibrio por encima de los 80 pb, entre ~100 y 150. **Control
declarado:** la fila de 60 pb debía reproducir M-42 (1.211 ops, 28,3%,
+1.342.303).

| deslizamiento | oper | acierto | P&L | por riesgo |
|---|---|---|---|---|
| 5 pb | 1.215 | 29,0% | +2.316.941 | +0,38R |
| 30 pb | 1.215 | 29,0% | +1.883.121 | +0,31R |
| **60 pb, el tope** | 1.215 | 29,0% | **+1.425.898** | **+0,23R** |
| 90 pb | 1.215 | 29,0% | +1.024.465 | +0,17R |
| 120 pb | 1.215 | 29,0% | +668.254 | +0,11R |
| 180 pb | 1.215 | 29,0% | +60.944 | +0,01R |
| 250 pb | 1.215 | 29,0% | −513.760 | −0,08R |

**Punto de equilibrio: 186 pb**, por bisección. **Margen sobre el tope: 126
pb** (antes 20). Entre 60 y 120 pb, cada punto básico cuesta $12.627, el 0,89%
del resultado (antes $36.493).

**Lo que falló, para que conste:**

- **El control estaba mal elegido, no la medición.** M-42 es la suma fuera de
  muestra de 360 pliegues de `walkforward_multi.py`, no el histórico completo.
  El ancla correcta es la población B de M-67 (producción sin llenado,
  histórico completo): **1.215 ops, 29,0%, reproducida exacta** por un script
  distinto (`medir_dolor_esperado.py`).
- **La predicción se quedó corta:** 186, no 100-150. Contaba con que a 60 pb se
  gana más que el 05/10 (+1,43 M contra +0,85 M) y con que los stops ya no
  pagan el deslizamiento de entrada. No contaba con lo tercero.

**Lo tercero, y lo más interesante: el deslizamiento ya no cambia qué
operaciones ocurren.** El 05/10 las operaciones subían (1.223 → 2.147) y el
acierto se hundía (28,6% → 12,6%), y se escribió como mecanismo: entrar más caro
acerca el stop, las operaciones cierran antes y el símbolo queda libre. **Era un
artefacto de fijar los niveles sobre el precio pagado.** Con los niveles sobre
la referencia, como los pone el bot, la salida no depende del precio de entrada:
las mismas 1.215 operaciones, el mismo 29,0%, y solo se mueve el P&L. Es lo que
ya decía M-42 de sus dos escenarios ("el deslizamiento no cambia qué
operaciones ocurren").

**Qué cambia:** `deslizamiento_equilibrio_pct` pasa a 0,0186, y se corrige su
comentario, que decía que lo usaba el informe: **ningún código lo lee**, solo
`test_el_equilibrio_esta_por_encima_del_tope`. Producción no cambia. El script
pide sus parámetros a `parametros_de_produccion` (deriva el ancla de
`DESLIZAMIENTO_DIFERIDO` y el encabezado de los parámetros, M-32) e imprime la
línea del YAML lista para copiar.

**Verificación:** 18 pruebas nuevas, en rojo contra el script anterior; 5 de 5
mutantes mueren, entre ellos los tres defectos del 05/10 (margen fijo, salida
igual a la entrada, parámetros a mano en `correr`).


### M-69 · Los límites de riesgo, sin valores por omisión en el código (28/10/2026)

**Por qué.** M-66 quitó el valor por omisión de `risk_per_trade` (caía a 0,02).
Quedaba pendiente el resto de los límites. El inventario dio 345 `.get(clave,
valor)` en `src/`, 123 sobre claves de `risk_config.yaml`. La mayoría coincide
con el YAML; **cuatro no**:

| clave | código | YAML | ¿la validaba `config.py`? |
|---|---|---|---|
| `min_risk_reward_ratio` (`risk_manager`, prompt de Claude) | 1.5 | 4.0 | sí: sin ella no arrancaba, así que el 1.5 no se usaba nunca, pero el código lo afirmaba |
| `max_concurrent_positions` | 2 | 8 | no |
| `max_position_size_pct_of_equity` | 0,25 | 0,5 | no |
| `max_target_distance_pct` (`risk_manager`, prompt) | 0,30 | 0,35 | no |

Los tres sin validar fallaban hacia lo más estricto: borrar la clave no subía el
riesgo, pero el bot operaba **otra regla sin decirlo**. Los frenos de pérdida
(5% / 15% / 20%) tampoco se validaban, aunque su valor por omisión coincidía. Y
la regla de los niveles (ATR, banda, ratio) estaba copiada en `strategy.py` (dos
veces) y en `reconciliacion_senales.py`: coincidía, pero eran tres copias más
de un número que gobierna.

**Decisión del usuario (28/10/2026): validar al arrancar y quitar del código.**
Las alternativas eran validar sin tocar el código (el 1.5 seguiría escrito como
si valiera) o igualar los cuatro sin validar (dos copias de cada número).

**Qué cambió.** `CLAVES_DE_RIESGO` en `config.py`: 13 claves de `capital`,
`limits` y `stop_and_target`, cada una con su tipo (fracción entre 0 y 1,
entero positivo o número positivo). Sin una, o fuera de rango, el bot no
arranca. Las tres reglas entre límites (mínimo < máximo del stop, R:B ≥ 1, ATR ≥
2) se evalúan solo con las claves ya válidas. El código las lee sin valor por
omisión en `risk_manager`, `claude_analyzer`, `strategy`, `performance_reporter`
y `reconciliacion_senales`. Psicología, PDT, panorama y ejecución quedan fuera:
o coinciden con el YAML o fallan hacia lo seguro.

**Tres ataduras:** la tabla contra una lista escrita aparte en la prueba (si se
quita una clave de la tabla, desaparecería a la vez de la validación y de las
pruebas que salen de ella); un barrido de `src/` que falla si vuelve un
`.get("<límite>", valor)`; y las tres reglas entre límites, que no tenían
prueba.

**Verificación:** 28 pruebas nuevas; 9 de 9 mutantes mueren, entre ellos el
regreso del 2 de posiciones, del R:B 1.5 del prompt y del 4.0 de la parte B.
1523 tests. **Producción:** con el YAML completo el comportamiento es idéntico.
Se despliega **después del 07/11 y por separado** de M-66 a M-68, para saber
cuál rompió algo si algo se rompe.

### M-70 · El seguro sin reentrada: vender antes del reporte cuesta, por sí solo, la mitad del P&L (28/10/2026)

**Por qué.** M-54 midió "vender al cierre de la víspera del reporte" (B) contra
sostener (A): INTERCAMBIO, −12% a −18% de P&L a cambio de cortar a la mitad la
peor pérdida, con **+48% de operaciones** porque vender libera el símbolo y se
reentra tras el reporte. No separaba cuánto del coste era la salida y cuánto las
reentradas, y dejaba escrito: si se quiere el seguro, medir antes la variante
sin reentrada.

**Definición, declarada antes de correr:** C vende igual que B, pero el símbolo
sigue **ocupado hasta donde habría salido sosteniendo** (si sosteniendo seguiría
abierta al final, ocupado hasta el final). Así C tiene las mismas entradas que
A, salvo las que B tampoco abre por caer en la víspera: **A → C es el coste de
la salida sola y C → B, el efecto de las reentradas.** Se mide en las dos cotas
de M-54 (optimista y conservadora) y en sus cuatro cruces. C no entra en el
criterio de M-54, que es el de B y está aprobado: solo descompone.
`ParametrosReplay.reentrada_tras_reporte` (defecto `True`, declarado en
`parametros_de_produccion`); producción no lo ejecuta (el bot solo importa
`resolver_llenado` y `resolver_salida`, M-37).

**Predicción:** C gana MENOS que B en los cuatro cruces, porque las reentradas
son señales normales con esperanza positiva; la cola, casi igual que B.
**Control:** A y B tienen que reproducir M-54. Lo reproducen exacto (1.265 →
1.876 operaciones en 24 limpio; −12,4% / −11,8%).

| cruce | B (con reentrada) | **C: salida sola** | reentradas | peor operación A → B y C | cola ≤ −1,5R A / B / C |
|---|---|---|---|---|---|
| 24, limpio | −12,4% / −11,8% | **−46,2% / −47,3%** | +33,8 / +35,4 | −4,55R → −2,22R | 32 / 13 / 9 |
| 24, diferido | −12,3% / −12,0% | **−44,7% / −45,4%** | +32,4 / +33,4 | −4,01R → −2,04R | 23 / 6 / 4 |
| 8, limpio | −15,0% / −16,5% | **−44,7% / −47,1%** | +29,7 / +30,6 | −2,48R → −2,05R | 12 / 6 / 5 |
| 8, diferido | −16,3% / −17,7% | **−53,3% / −55,7%** | +37,0 / +38,0 | −2,15R → −1,67R | 7 / 3 / 2 |

(Cada par: cota optimista / conservadora. Las partes suman el total, como
fracción del P&L de A.)

**La predicción se cumple en la dirección y se queda corta en la magnitud.**
Vender antes del reporte cuesta, por sí solo, **casi la mitad del P&L**; las
reentradas devuelven 30-38 puntos. C protege igual que B (la misma peor
operación) y su cola es algo menor, porque no añade las colas de las
reentradas.

**Lectura.** Con R:B 4.0 el sistema vive de pocas ganadoras grandes, y una
parte de ellas cruza un reporte: cortarlas en la víspera es lo que cuesta. Las
operaciones de más de B no son el precio del seguro sino lo que lo abarata: en
24 diferido rinden ≈ $1.040 cada una (B − C entre 627 operaciones), contra
$1.608 de A y $895 de C. La "esperanza por operación −40%" de M-54 no era un
síntoma de reentradas malas. **Si algún día se adopta el seguro, va con
reentrada**, nunca "vender y quedarse fuera". La decisión sigue siendo del
usuario (M-54), solo antes de dinero real, y si no decide se sostiene.

**De paso, una corrección a M-52:** el "~1 de cada 3 operaciones atraviesa un
reporte" era una estimación por la mediana del plazo (23 sesiones contra ~63
entre reportes). Medido aquí, salen por reporte el **42-46%** de las
operaciones de C, que son casi las de A. La media del plazo supera a la
mediana: las ganadoras grandes son las que duran.

**Verificación:** 7 pruebas nuevas, en rojo antes del cambio; 7 de 7 mutantes
mueren. El primero que sobrevivió (una operación que seguiría abierta liberaba
el símbolo) no se veía porque `repetir_senales` tampoco cuenta la operación
siguiente si no tiene salida; lo ve el conteo de señales omitidas por posición
abierta. 1530 tests (sobre la rama de M-69).

**Corrección del orden (28/10/2026):** las cifras de esta tabla no dependen del
orden de las operaciones y siguen iguales tras ordenarlas por salida; el detalle
del único veredicto de dolor que cambió está en M-54. **El mismo orden por
entrada** está en `medir_piso_del_llenado.py` (M-39),
`medir_puertas_de_psicologia.py` (M-46) y `medir_stop_de_claude.py` (M-47),
que pasan esas listas a `soportabilidad.medir`: sus veredictos de dolor están
por re-medir.

### M-71 · R:B 6.0 contra 4.0: NO PASA, el 4.0 se queda y M-16 se cierra (28/10/2026)

**Por qué.** M-16 dejó la pregunta abierta: el 6.0 ganaba al 4.0 en P&L en todas
las corridas, y en ningún sitio estaba escrito por qué se paró en 4.0. Subirlo
mirando el P&L sería elegir con los mismos datos que se acaban de mirar (M-11).
Faltaba la contrapartida: cuánto más duele.

**Método.** `scripts/medir_contrapartida_ratio.py`: la barra de soportabilidad
—las cinco medidas, con bandas de adelgazar el 4.0 al azar hasta las operaciones
del 6.0 (M-23)— en cuatro cruces (24 / 8 x limpio / diferido), umbral 3/5,
modelo de llenado, histórico completo. Solo el 6.0 (M-29). La referencia sale de
`parametros_de_produccion`. Operaciones ordenadas por fecha de SALIDA, como
exige `soportabilidad.medir`.

**Criterio, aprobado por el usuario antes de correr:** NO PASA en algún cruce
⇒ se cierra M-16 y el 4.0 se queda; PASA o INDISTINGUIBLE en los cuatro ⇒ el
6.0, candidato para marzo de 2027 con validación hacia adelante (M-22);
cualquier otro caso ⇒ decide el usuario, y si no decide se queda el 4.0.

**Predicción:** el 6.0 gana más P&L y duele más; se espera INTERCAMBIO o NO PASA.

| cruce | ops 4.0 → 6.0 | acierto | P&L 6.0 vs 4.0 | plazo p90 (días) | veredicto | empeora |
|---|---|---|---|---|---|---|
| 24, limpio | 1.265 → 975 | 26,6% → 20,4% | **−0,8%** | 122 → 182 | **NO PASA** | dólares de la peor racha, racha/operación |
| 24, diferido | 1.251 → 974 | 27,6% → 20,6% | **−7,0%** | 123 → 186 | **NO PASA** | dólares y días de la peor racha, racha/operación |
| 8, limpio | 429 → 324 | 26,1% → 21,9% | +26,7% | 125 → 182 | PASA (mejora la caída) | — |
| 8, diferido | 421 → 321 | 27,6% → 22,1% | +8,9% | 125 → 193 | **NO PASA** | dólares de la peor racha, racha/operación |

Racha por operación: 5,06% → 6,77%, 5,20% → 7,39%, 5,59% → 5,86%, 4,99% →
8,41%. Peor racha en días: 183 → 210 / 183 → 239 / 184 → 209 / 181 → 258.
Atraviesan un reporte: 43-47% con 4.0, 45-49% con 6.0. La peor operación en R
apenas cambia.

**Veredicto del criterio: NO PASA. M-16 queda cerrada y el 4.0 se queda**, con
la razón que faltaba escrita: con la configuración de hoy el 6.0 duele más
—rachas más largas en proporción a lo que opera, la peor racha cuesta más
dólares y dura más, el plazo p90 sube ~50%— y **en los 24 ni siquiera gana más**.

**Lo que falló de la predicción:** el P&L. Con modelo de llenado y en el
histórico completo, el 6.0 no gana en los 24 (−0,8% y −7,0%); solo gana en los
8. La premisa de M-16 ("gana en todas las corridas") era del simulador del
13/10, sin modelo de llenado, y el walk-forward de M-42 (sin él también) sigue
dando 6.0 > 4.0 fuera de muestra. **No se le busca causa aquí**: son métodos
distintos, y para esta decisión basta con que, medido como mide hoy el proyecto,
el 6.0 no compra P&L con el dolor que añade.

**Límites:** histórico completo, es decir, en muestra (M-11, M-22). Un NO PASA
en muestra es un argumento más fuerte para quedarse que un PASA para cambiar,
pero no es una validación del 4.0: el 4.0 sigue sin ventaja demostrada (M-09).

**Verificación:** 14 pruebas nuevas, con el criterio fijado; 8 de 8 mutantes
mueren (entre ellos el orden por entrada, el criterio que promedia y la
referencia escrita a mano). 1544 tests.

### M-72 · Lista de seguimiento: símbolos fuera del universo, solo informativos, con precio de Finnhub (25/11/2026)

**Por qué.** El usuario quiere mirar símbolos que no son del universo —SOXL,
comprado en el broker secundario México en Trading MXN, por el SIC— cada 30 minutos, sin tocar
IB. `/sigue` no sirve: solo vale para filas del panorama y vive en memoria. Y
meterlos al panorama cambiaría la población del libro sombra, de la que depende
la pregunta de marzo de 2027 (M-10).

**Qué hace.** `/seguir SIMBOLO [referencia] [MXN] [-baja +sube]`, `/dejar
SIMBOLO`, `/seguimiento`. Se guarda en `trading_state.json`
(`lista_seguimiento`): sobrevive a un reinicio. Tarea propia cada 5 min en
sesión: revisa umbrales y avisa en el momento de cada cruce, **una sola vez por
cruce** (la zona se persiste, y solo si la alerta salió; volver a "dentro"
rearma). Mensaje con todos cada 30 min y cierre a las 16:05 NY en día hábil.
Tope de 10 símbolos y 5 s por petición: el bucle es de un hilo.

**Fuente: Finnhub `quote`, nunca IB.** Comprobado el 25/11/2026 con la clave del
bot: `quote` de SOXL responde; un símbolo desconocido devuelve **ceros, no
error** (se leen como "sin dato"); **USD/MXN no está en el plan gratis**:
`quote("OANDA:USD_MXN")` y `forex/rates` dan 403. Con referencia en MXN el
mensaje muestra el precio en USD y dice que falta el tipo de cambio; el % contra
la referencia sale "no calculable" y no hay alertas. Nunca cae en silencio a
USD. Si algún día hay tipo de cambio, el mensaje aclara que el % lo incluye.
Control de ritmo: 50 por minuto (gratis: 60), sin dormir; sin cupo, "sin dato".

**Garantías, con su prueba en `tests/test_seguimiento.py`:** ningún símbolo
seguido entra en `simbolos_declarados()` ni `simbolos_habilitados()`; solo
`main.py`, `state_store.py` y el propio módulo conocen la lista (barrido de
`src/` y `scripts/`), y el módulo no importa nada de `src`; los métodos del
panorama y de los ciclos de entrada no la usan; la pasada no toca IB, Claude ni
la estrategia (son trampas en el doble); no mueve la huella ni el suelo del
panorama (M-59); sin dato dice "sin dato", nunca el precio anterior; una
cotización de más de 20 min se marca como vieja.

**Predicción:** 29 pruebas nuevas, 1591 en total. **Resultado:** 1591. 6 de 6
mutantes mueren: el libro sombra que importa el módulo, la estrategia que lee
la clave, la zona que no se persiste, la zona guardada aunque Telegram falle,
los ceros de Finnhub tomados como precio y el MXN sin tipo de cambio que cae a
USD.

**Ampliación del 13/12/2026, parte 1 (plan aprobado el 02/12).**

- **El alta se comprueba.** `/seguir` pide `quote` antes de guardar un símbolo
  nuevo. Ceros ⇒ "Finnhub no conoce X", no se guarda (al 02/12 la lista tenía
  `ANT` y `MUU`, casi seguro errores de dedo). Si no se pudo preguntar (403,
  red, límite) el mensaje es OTRO ("no pude comprobar"), y tampoco se guarda:
  "no pude preguntar" no es "no existe".
- **USD/MXN del BCE, vía Frankfurter** (`api.frankfurter.app`, sin clave;
  respondió el 02/12 y el 13/12: 19,9094 del 11/12). Se pide una vez por día de
  mercado; si falla, se reintenta como mucho cada 30 min. El mensaje dice "BCE
  del DD/MM": el BCE publica una tasa por día hábil, así que en sesión la tasa
  es del día anterior o de hoy, y se ve. Sin tasa, o con una de más de 4 días,
  se dice que falta, como antes: sin % ni alertas en pesos. Con tasa, las
  alertas en MXN ya funcionan (incluyen el movimiento del tipo de cambio).
  Finnhub ya no se consulta para USD/MXN.
- **Control de ruido por símbolo:** `solo-alertas` quita el mensaje periódico
  (quedan las alertas y el cierre; exige umbrales, si no nunca avisaría) y
  `cada N` (5 a 390 min) fija su cadencia. Los que tocan a la vez van en un
  mensaje. La última hora de envío vive en memoria: tras un reinicio sale uno.
- Un estado escrito por la versión anterior se lee igual (campos nuevos con su
  valor por omisión; los desconocidos se ignoran).

**Predicción:** 14 pruebas nuevas, 1605. **Resultado:** 1605. 8 de 8 mutantes
mueren: alta sin comprobar, "no conoce" confundido con "no pude preguntar",
tipo de cambio pedido en cada pasada, tasa vieja usada, reintento sin espera,
`solo-alertas` ignorado, cadencia fija en 30 y el mensaje sin la fecha del BCE.

**Ampliación del 13/12/2026, parte 2: ETF apalancados.** SOXL es 3× DIARIO
sobre el índice ICE de semiconductores, el mismo que replica SOXX. El usuario
tiene 2 títulos en el broker secundario (Trading MXN); esto solo informa.

- **Gemelo sin apalancar.** Tabla corta en el módulo (SOXL→SOXX, TQQQ→QQQ,
  TECL→XLK, UPRO/SPXL→SPY, TNA→IWM, LABU→XBI, todos 3×); otro par se declara
  con `gemelo=X factor=N`. En cada mensaje: "sector (SOXX) −2,00% ⇒ 3× −6,00%
  · real −6,30% (−0,30 pts ✓)". **Desfase > 1,5 pts ⇒ aviso, una vez al día**,
  y solo si las dos cotizaciones son frescas y del mismo día (un gemelo viejo
  no es un desfase).
- **Arrastre desde el alta**: al dar de alta se guardan el precio del ETF y del
  gemelo, leídos juntos; arrastre = ETF% − 3 × gemelo%. **Avisos en −5, −10 y
  −15 pts, uno por escalón, sin rearme.** El mensaje dice que se mide desde el
  alta, no desde la compra en el broker secundario. Cambiar referencia o umbrales con `/seguir`
  conserva la base, el contador y lo avisado. Un símbolo dado de alta antes del
  13/12 (el SOXL del 25/11) no tiene base: la toma al volver a darlo de alta.
- **Escenarios del día siguiente** (en el cierre y en `/seguimiento`): sector
  ±3%, ±5% y −10% ⇒ ×3, con precio y, con `x2`, el dinero en USD y en MXN si hay
  tasa del BCE. Es aproximado: el 3× es diario.
- **Umbrales a escala** al dar de alta: "−8% en el 3× ≈ −2,7% del sector".
- **Contador de sesiones** desde el alta, contado en el cierre de cada día
  hábil, una vez por día.
- **Reportes de componentes declarados a mano** (`comp=NVDA,AVGO`: la
  composición de los ETF es de pago, 403). Calendario de Finnhub una vez por
  día; aviso a ≤ 3 días y en la víspera (sin sesión entre hoy y el reporte), una
  vez cada uno. Sin calendario se dice "no disponible", no "ninguno".
- **¿Muy arriba / muy abajo?** Máximo y mínimo desde el alta (lecturas cada
  5 min), 52 semanas de `stock/metric` (una vez por día) y la posición en ese
  rango; aviso único al entrar a ≤ 3% de un extremo. Sin juicio de caro o
  barato, sin RSI ni medias. **Protección contra datos dudosos:** un extremo es
  "dudoso" si (a) está en `EXTREMOS_DUDOSOS_CONOCIDOS` —SOXL 25/11/2026, mínimo
  24,605 con cierre 32,02 el mismo día según el propio `quote`—, (b) queda a más
  de 5× del precio (huele a split no ajustado: el máximo de 302 del 22/06 contra
  ~32; **no se pudo descartar el split con el plan gratis**), o (c) se aleja
  > 20% del cierre de su día según los rangos diarios que el cierre guarda desde
  ahora (`dias`, ~1 año). Si ese día no está guardado, "sin verificar". Un
  extremo dudoso no avisa ni entra en la posición del rango.
- **Con dato viejo** (fin de semana, `/seguimiento` fuera de sesión) se muestra
  todo marcado, pero no se avisa nada ni se mueve la zona.
- Cuota: por pasada, 1 `quote` por símbolo + 1 por gemelo; `stock/metric` y el
  calendario, una vez por día y símbolo (un fallo no se cachea). Muy por debajo
  del límite propio de 50 por minuto.
- **Garantías, sin cambio:** todo sigue en `seguimiento.py`, `main.py` y
  `state_store.py` (el barrido de `src/` y `scripts/` lo fija); el módulo no
  importa nada de `src`; la pasada no toca IB, Claude ni la estrategia (el doble
  las tiene como trampas, ahora con SOXL como ETF); no mueve huella ni suelo.

**Predicción:** 19 pruebas nuevas, 1624. **Resultado:** 1624. 16 de 16
mutantes mueren: desfase sin umbral o repetido en el día, gemelo viejo tomado
como desfase, escalón repetido, los tres criterios de dudoso, un extremo dudoso
que avisa, víspera nunca detectada, reporte repetido, sesión contada dos veces,
base del arrastre no conservada, dato viejo que avisa, cantidad ignorada en los
escenarios, aviso marcado como dado aunque Telegram falle y la fecha de alta
que no se pone a un símbolo de la versión anterior.

**Ampliación del 13/12/2026, parte 3: cripto en el exchange de cripto.** El usuario compró BTC
y ETH en el exchange de cripto, en pesos (06-07/12/2026), y pidió un seguimiento aparte porque
es lo más volátil. Decisiones del usuario: **avisos 24/7** (cotiza también de
noche y en fin de semana) y **umbral en pesos perdidos**, no en %.

- `/cripto BTC 1859.30 x0.002 -200 +300`: total pagado en pesos, cantidad,
  avisar al perder 200 o ganar 300 MXN contra lo pagado. `/cripto` muestra el
  valor y el resultado; `/cripto BTC off` la quita. Tope de 5. Se guarda aparte
  (`cripto_seguida` en `trading_state.json`).
- **Precio: API pública del exchange de cripto** (`v3/ticker`, sin clave), el mismo libro MXN
  en que compró: sin tipo de cambio. El 13/12 daba lo mismo que la app (BTC
  945.450, ETH 29.112). Un libro inexistente da HTTP 400 ⇒ "exchange de cripto no tiene X";
  otro fallo ⇒ "no pude comprobar"; ninguno se guarda.
- Revisión cada 5 min **todos los días a toda hora**; aviso una vez por cruce
  (zona persistida solo si el mensaje salió; volver a "dentro" rearma). Un
  ticker de más de 20 min no avisa ni rearma. Resumen a las 09:00 y 21:00 NY.
- El resultado **no descuenta la comisión de vender**, y el mensaje lo dice.
- La entrada `BTC` de la lista de acciones (650 MXN, −40/+30) **no es bitcoin**:
  en Finnhub `BTC` es un ETF de bitcoin que cotiza en bolsa. Se le avisó al
  usuario; quitarla es decisión suya.
- Mismas garantías: solo `seguimiento.py`, `main.py` y `state_store.py` conocen
  la lista (las marcas `cripto_seguida` entraron al barrido); no toca IB, Claude
  ni la huella del panorama.

**Predicción:** 16 pruebas nuevas, 1641. **Resultado:** 1641. 7 de 7 mutantes
mueren (el que repetía el aviso sobrevivía tapado por el filtro de `main`; una
prueba directa de `hacer_pasada_cripto` lo mata).

### M-73 · Vitrina pública: copia saneada de `HEAD`, historia nueva, generada y escaneada por script (14/12/2026)

**Para qué.** El usuario quiere mostrar el proyecto en un repositorio público
de GitHub al buscar trabajo. Decisiones suyas: **dos repositorios** (este se
queda privado con su historia; el público nace con un solo commit), commit con
el correo *noreply* de GitHub, nunca el personal. Se reemplazan la IP y el
usuario SSH del servidor, la cuenta enmascarada, la llave del teléfono, las
rutas locales, el usuario del bot de Telegram, el broker de la posición manual
(«broker secundario», sin perder la idea de M-17), el exchange de cripto, los
montos personales de cripto y la ciudad («zona del usuario», UTC−6 sin horario
de verano). **Se quedan** los montos de la cuenta de papel y del estudio: M-09
es parte del valor.

**Cómo.** `scripts/publicar_vitrina.py` exporta `HEAD` con `git archive` (nunca
entra nada sin versionar ni ignorado), aplica `REEMPLAZOS` en orden (lo
específico antes que lo general), escanea con `PATRONES_SENSIBLES` y una regla
de cuentas con forma real fuera de la lista de ficticias, y solo si sale limpio
escribe `..\trading-bot-vitrina\` con `git init` y un commit. Una vitrina
anterior (todos sus commits del noreply) recibe su árbol nuevo como un commit
ENCIMA de su historia, para que el repo ya publicado reciba un push normal y
nunca uno forzado; sin cambios no comitea. Cualquier otra carpeta se rechaza, y
nunca escribe dentro del repo privado (2 pruebas más, 1676; mutantes "reinicia
la historia" y "commit vacío" mueren). La zona `America/…` de la ciudad pasa a `Etc/GMT+6`: mismo
desplazamiento fijo, las pruebas de zona horaria miden lo mismo.

**Excluidos** (la razón vive en `EXCLUIDOS`): `RESUMEN_SESION.md` (histórico
personal, ya no vale), `docs/CHECKLIST_LUNES.md` (guía de una sola sesión, en
hora local), y el exportador y su prueba, que contienen por necesidad la lista
literal de lo que borran. `.env`, `state/` y `logs/` se rechazan aunque
estuvieran versionados.

**Trampa encontrada al verificar.** Los montos de cripto aparecían también con
coma decimal en comentarios y como valores **derivados** en las aserciones (el
valor de la tenencia a un precio dado). El primer escaneo dio 0 y la suite de la
vitrina dio 1 rojo: el escáner no veía la forma con coma. Ahora los patrones la
cubren y los ejemplos elegidos (costo 1859,30, cantidad 0,002) conservan el
cruce de la prueba de avisos entre 829.000 y 830.000 MXN/BTC.

**Prueba** (`tests/test_vitrina.py`, 32): cero hallazgos sobre `HEAD`; control
positivo (el árbol crudo sí tiene); sin excluidos ni `.env`/`state/`/`logs/`;
**mutación por familia** (quitar cualquiera de las 9 familias de reemplazos la
pone roja); cada patrón ve su ejemplo; un binario también se escanea; no
escribe dentro del repo ni acepta un correo que no sea noreply. Mutante manual
(quitar la regla general del broker): rojo; restaurado.

**Predicción:** 32 nuevas, 1674. **Resultado:** 1674. En la vitrina
corren 1642 (las de aquí menos `test_vitrina.py`), en verde, y el escaneo de
la carpeta entera da 0. En este PC pytest necesita `--basetemp` propio: la
carpeta temporal compartida `pytest-current` da `WinError 5`; no es de la
vitrina.

**Fase 2 (aprobada el 14/12/2026):** `README.md` (inglés, para reclutadores),
`README.es.md` y `LICENSE` (MIT) viven en el repo privado, así el exportador
los regenera siempre y pasan por el mismo escáner. Después se añadió
`.github/workflows/tests.yml` (pytest en 3.12 y 3.13, solo en `main`, sin
secretos) con su badge en los dos README. `gh repo create --public` y el push, solo con
el OK explícito del usuario tras leer el README.
