# CLAUDE.md — bot de swing trading en Interactive Brokers

Contexto para cualquier sesión de Claude Code en este repositorio. Se carga
solo, así que lleva **la regla, el número y la trampa**; el porqué completo de
cada medición está en `docs/MEDICIONES.md`, citado como `M-NN`.

Estado al 17/11/2026: **1562 tests**, `master` al día en git y corriendo en
producción sobre **cuenta de papel**. **`/sigue SIMBOLO`** manda esa fila en
cada pasada (cada 30 min en sesión), como mensaje aparte que no toca la huella
ni el suelo del panorama (M-59); vive en memoria, **un reinicio lo apaga**.
**`/panorama SIMBOLO`** (reinicio del 18/11 05:16 UTC) muestra un símbolo de la
última pasada, guardada antes de la huella y el suelo; ninguno de los dos
consulta a IB ni a Claude. El de las 04:42 UTC trajo el texto del panorama: los candidatos dicen
"Candidatos (confluencia mecánica)" y que falta la aprobación de Claude, no
"Comprables ahora" (8 de 9 `/reanalizar` del 09-16/11 salían ESPERAR). M-69 a
M-71 entraron con el del 12/11 04:42 UTC; M-66 a M-68, con el del 04/11 22:03. La parte B (M-62) rige desde
el reinicio del 28/10/2026 02:18 UTC (27/10 20:18 en la zona del usuario), y el arreglo
del planificador para el cambio de hora (M-63), desde el de las 02:59 UTC, y el
enfriamiento de la variante igual al del estudio (M-65), desde el de las 04:52. Las cifras en dólares
anteriores al 21/10/2026 miden otra configuración del estudio (M-33, M-40).

---

## 1. Restricciones duras (leer antes de tocar nada)

- **IBGateway ACTUALIZADO el 15/11/2026 a 10.50.1f**, fijado por digest
  (`sha256:1e223680…`) en `~/ib-docker/docker-compose.yml`; ya no sale el
  `error 2172`. Bot arriba desde las 22:26 UTC, cuenta de papel validada.
  **El compose declara `READ_ONLY_API=no`, y no se quita:** al recrear el
  contenedor la API quedó en solo lectura (`error 321`), sin poder enviar ni
  proteger órdenes; el ajuste viejo vivía dentro del contenedor y se perdió.
  Memoria del contenedor 217 → ~350-430 MiB (quedan ~210 disponibles con todo
  arriba). `TimeZone` sigue en `Africa/Abidjan` (al arrancar marcó `Etc/UTC`;
  la pasarela lo reescribió). **Paso 8 hecho el 17/11:** reconexiones solo en
  la hora 18 NY, 4-6 al día, sin 2172 ni 321. Imagen vieja borrada; si hiciera
  falta volver, `docker-compose.yml.antes-10.50` y el digest de `10.45.1h` en
  `docs/ACTUALIZACION_IBGATEWAY_15DIC.md` (el registro la sirve). Detalle: M-56.
- **NUNCA sobrescribir `state/` del droplet.** Contiene `trading_state.json`, el
  trade journal, el registro de gasto de API, los libros sombra y el estado de
  conexión. Es estado de producción y no se reemplaza con nada local. Los
  paquetes de despliegue **no incluyen** `state/`, `logs/` ni `.env` —
  verificarlo siempre antes de subir. Copiarlo HACIA el PC sí (§4, respaldo).
- **Credenciales y números de cuenta solo desde `.env`** por sustitución
  `${VAR}`. Nunca en `config.yaml` ni en ningún archivo versionado. Los números
  de cuenta van enmascarados en logs (`DU*******`). En el droplet hay **tres**
  archivos con credenciales, los tres en `600` desde el 26/10/2026:
  `ib-bot/app/.env` (el bot), `ib-docker/.env` (el contenedor de IBGateway) e
  `ib-bot/config.ini` (IBC). Todo lo que los lee corre como `trader`.
- **`.env` no se puede leer** (regla de permisos). Por eso `.env.example` sigue
  sin versionar: no se comitea un archivo que no se puede inspeccionar. **Nunca
  cargar el `.env` en un shell** (`set -a; . ./.env`): tiene CRLF y deja los
  secretos exportados en la sesión; usar `load_dotenv` dentro del proceso.
- **Cuenta de papel, siempre.** Nada de lo medido justifica pasar a dinero real
  (M-09; lista de condiciones en M-49).
- **El usuario ejecuta cada `systemctl restart`** y cada `sudo`. Claude no maneja
  la contraseña de sudo ni reinicia el servicio.
- **Preguntar antes de suponer** en decisiones ambiguas de riesgo financiero o
  seguridad. Es instrucción permanente del usuario.
- **Commit antes de cada despliegue** (desde el 26/10/2026): cada versión que
  corre en el droplet tiene su punto en el historial. Antes de esa fecha hubo
  tres semanas sin commits.

## 2. Qué es y cómo decide

Bot de swing trading largo-solo sobre 16 símbolos, con `ib_insync` 0.9.86 contra
IBGateway en Docker, **puerto 4001** (no 4002).

Dos ciclos de entrada por semana, en hora de **mercado (Nueva York)**:
pre-análisis el viernes 15:00 y pre-market el lunes 08:20.

Cadena de decisión, en orden:

1. ¿Hay posición abierta? Determina el tipo de recomendación y es la protección
   central contra apilamiento.
2. Análisis técnico: 5 indicadores, se exigen **3 alcistas**.
3. Noticias (Finnhub). No son puerta: solo añaden contexto al prompt (M-55).
4. Filtro local: ¿se justifica gastar en Claude?
5. Claude decide la **acción**. También propone niveles, pero **no se ejecutan**.
6. **Los niveles salen de la regla mecánica** —2 × ATR, banda 1,5-8%, R:B 4.0— y
   el gestor de riesgo los valida y calcula el tamaño.
7. PDT y psicología.

**DESDE EL 24/10/2026 LOS NIVELES SON MECÁNICOS, no de Claude** (decisión del
usuario). Claude ponía el stop a ~0,85 ATR, y simulado eso le quitaba dos tercios
de la ventaja a cada operación y hacía saltar el freno del 20% (M-47). Ahora la
orden lleva **la misma regla que se validó** en el estudio, el walk-forward, el
libro sombra y los frenos: `SwingTradingStrategy._niveles_mecanicos` es un solo
cálculo para el panorama y la entrada.

Tres garantías, cada una con su prueba en `TestLosNivelesSonMecanicos`:

* **Sin ATR no se entra.** Nunca se cae en silencio a los niveles de Claude.
* **Los de Claude se registran** (`stop_claude`, `target_claude` en la
  bitácora): la barra pareada de M-47 los necesita.
* **Un valor desconocido en el YAML cuenta como mecánico**: lo desconocido falla
  hacia lo validado. `niveles_de_entrada: claude` restaura lo anterior.

Con la fuente `claude`, sigue valiendo lo de antes: un stop fuera de los límites
duros invalida la recomendación completa; nunca se ajusta en silencio.

Nada se ejecuta sin `/execute` del usuario por Telegram.

## 3. Configuración que gobierna

Cada valor tiene su medición justificándolo en comentarios dentro del YAML. **No
cambiarlos sin medir.**

| parámetro | valor | archivo |
|---|---|---|
| riesgo por operación | 0,5% | `config/risk_config.yaml` |
| tope de posiciones simultáneas | 8 | idem |
| ratio riesgo/beneficio mínimo | **4.0** | idem |
| banda del stop | 1,5% – 8% | idem |
| tope del target | 35% | idem |
| stop mecánico | 2 × ATR(14) | idem |
| exposición máxima por posición | 50% del patrimonio | idem |
| pérdida diaria / mensual / drawdown | 5% / 15% / 20% | idem |
| umbral de correlación alta | 0,70 | idem |
| plazo máximo del libro sombra | 250 sesiones | idem |
| margen del límite de entrada | 0,6% (`entry_limit_slippage_delayed_pct`) | `config.yaml` |
| presupuesto de Claude | $15/mes (alerta 80%, solo Haiku 95%, corte 100%) | idem |
| sub-cupo de consultas manuales | $3/mes, 10/día | idem |

**VIGILAR Y OPERAR SON DOS LISTAS DISTINTAS desde el 20/10/2026.**

| | lista | cuántos | quién la usa |
|---|---|---|---|
| **operar** | `simbolos_habilitados()` | **8** | el ciclo de entrada, Claude, las órdenes |
| **vigilar** | `simbolos_declarados()` | **16** | el panorama, y por tanto los libros sombra |

Universo **habilitado desde el 05/10/2026: 8 símbolos, uno por sector** — NVDA
MSFT KO UNH JPM XOM CAT DIS. Los otros ocho siguen `enabled: false` y **el bot
no los opera**, pero el panorama **sí los vigila**.

**Why vigilar 16:** el libro sombra registra a partir del panorama, y su ritmo lo
limita el número de símbolos vigilados —una operación viva por símbolo—. El
panorama es mecánico y gratis: vigilar más no cuesta llamadas a Claude.

**Why NO habilitar 16**, que es la tentación obvia y no acelera nada: el libro
sombra no mira si el símbolo es operable, así que habilitarlos no añade una sola
operación al libro. Lo que sí haría es revertir la decisión medida del 05/10:
**con 16 símbolos y tope de 8 el tope rechazaba el 60% de las señales por orden
de llegada**, y aparecen pares sobre el umbral de correlación de 0,70. Los 8
elegidos no tienen ningún par sobre ese umbral.

**`FilaPanorama.operable`** mantiene honesto el mensaje: `es_candidato` lo exige,
y Telegram filtra por él los bloqueos y los huecos de datos. Sin eso, los 8
deshabilitados aparecerían como *"comprables ahora"*. Lo fija
`test_el_panorama_marca_operable_en_cada_fila`.

**Costes aceptados de vigilar 16:** más mensajes del panorama (con el suelo de
90 minutos como tope) y ~17 peticiones históricas al día contra un límite de 60
cada 10 minutos. Techo práctico sin control de ritmo: ~40 símbolos (M-13).

## 4. Comandos y pruebas

```bash
# Suite completa (usar el venv, no el python del sistema)
./venv/Scripts/python.exe -m pytest tests/ -q

# Un archivo
./venv/Scripts/python.exe -m pytest tests/test_panorama.py -q
```

En Windows hace falta `PYTHONIOENCODING=utf-8` (o `python -X utf8`) para
cualquier script que imprima emojis o acentos. **Tras cada cambio, comparar el
conteo de la suite con el esperado** (anterior + nuevas): si baja, algo se
perdió (el 26/10/2026 así se vio un archivo de pruebas sobrescrito).

### Datos del estudio y mediciones: en local

Copia validada en `%USERPROFILE%\Claude\datos-estudio-local\` (velas,
confluencia y reportes SEC; reproduce exacto 1.251 ops / $2.012.026 del
droplet). **Las mediciones corren aquí**, no en el droplet: allí el bot ocupa
~675 de 961 MiB y un estudio largo puede hacer que el kernel mate al bot. Los
originales siguen en `/home/trader/ib-bot/datos-estudio*` del droplet, fuera de
`app/`. Si hubiera que correr algo largo allí, las tres trampas (memoria,
`python -u`, `;` antes de `nohup` para que `$!` sea el PID correcto) están en
M-57.

### Respaldo de `state/` y reconciliación semanal

`scripts/respaldar_estado.ps1` copia `state/` del droplet a
`%USERPROFILE%\Claude\respaldos\trading-bot-state\state-AAAAMMDD-HHMM.zip`,
**solo lectura en el droplet** (scp), verifica que el libro sombra, la variante,
`trading_state.json` y la bitácora se lean, **reconcilia el libro sombra** sobre
la copia (partes A y B: M-51, M-62), conserva los 12 últimos y deja una línea por ejecución —también
los fallos— en `respaldos.log`. Tarea de Windows "trading-bot respaldo state",
domingos **15:00** en la zona del usuario (desde el 01/11/2026; antes 10:00), **con
batería permitida** (el valor por omisión la dejaba en cola para siempre) y
límite de 10 minutos. No despierta el PC: si está suspendido, corre al
despertar. **Si `respaldos.log` lleva más de una
semana sin `Respaldo OK`, el respaldo está roto; si dice `RECONCILIACION CON
DIFERENCIAS`, el libro sombra se separó de lo que dicen las velas.**

### Despliegue: el droplet NO es un repositorio git

Se despliega con tar + scp. El código que corre vive en
**`/home/trader/ib-bot/app`** (el `WorkingDirectory` de systemd). `~/ib-bot` es
la casa de IBC y del venv: extraer ahí no despliega nada.

Los bloques **locales** son bash, no PowerShell: la terminal por omisión del
usuario es PowerShell 5.1, que **no tiene `&&`**. O se corren en Git Bash, o se
parten en líneas sueltas.

```bash
# Local: armar y verificar el paquete
tar --exclude=__pycache__ --exclude=.pytest_cache -czf /c/tmp/deploy.tgz \
    src tests docs config config.yaml health_check.py requirements.txt pytest.ini scripts CLAUDE.md
tar -tzf /c/tmp/deploy.tgz | grep -cE "^state/|\.env|logs/"   # DEBE dar 0
scp C:/tmp/deploy.tgz usuario@<IP_SERVIDOR>:/tmp/
```

```bash
# Droplet: extraer y probar
cd /home/trader/ib-bot/app && tar -xzf /tmp/deploy.tgz -C /home/trader/ib-bot/app \
  && find . -name "__pycache__" -type d -prune -exec rm -rf {} + \
  ; ~/ib-bot/venv/bin/python -m pytest tests/ -q
```

**CLAUDE.md va en el paquete desde el 26/10/2026:** `tests/test_claude_md_indice.py`
lo cruza con `docs/MEDICIONES.md`, y sin él el droplet corría la prueba contra un
CLAUDE.md del 12/10 y fallaba (bien: los dos documentos no cuadraban allí).

No hace falta parar el servicio: Python ya tiene su código en memoria y el cambio
entra en el siguiente reinicio, **que ejecuta el usuario**. **Antes de dar por
inocuo un cambio en `src/backtest/`**, comprobar qué importa el runtime: el bot
carga `replay.py` a través del libro sombra (M-37).

El log vive en `/home/trader/ib-bot/app/logs/trading_bot.log` (rota a `.log.1`
... a los 10 MB: buscar también ahí). Su columna de hora es **NY**, con la hora
local del usuario al lado. La unidad de systemd se llama **`trading-bot`**, no
`ib-bot` (M-07).

## 5. Mediciones y decisiones vigentes — índice de `docs/MEDICIONES.md`

Cada línea es la regla; el porqué, las tablas y la historia están en su `M-NN`.
**No reabrir lo cerrado sin una medición nueva.**

### Estado de la evidencia

- **M-09 · Sin ventaja demostrada.** Seis cerradas al 12/11: 4 por stop, todas
  perdedoras (−48.622) y todas con niveles de Claude, anteriores al 24/10, así
  que ninguna mide la regla validada; 2 manuales, excluidas de las métricas
  (UNH −1.212, DIS +7.609).
- **M-11 · El backtest está contaminado:** el ratio 4.0 se eligió mirando los
  mismos datos con que se midió.
- **M-12 · La barra de ventaja del libro sombra no tiene potencia.** Con 16
  símbolos y 122 sesiones, potencia 14%; la media vista sale positiva el 51% de
  las veces aunque el sistema gane. El 80% de potencia exige ~260 cerradas,
  ~3 años. Gemelo y método: `scripts/medir_potencia_libro_sombra.py`.
- **M-10 · La pregunta de marzo de 2027 es "¿producción reproduce al gemelo
  operación por operación?"** (decisión del usuario, 26/10/2026). Si lo
  reproduce, Claude y el paso 5 se deciden con la evidencia del estudio y sus
  límites; si no, se arregla primero. Claude se queda (~$2/mes): rechaza el
  **87,5%** de las señales que califican (el "82%" contaba `MANTENER`). Su barra
  de selección (30 aprobadas y 30 rechazadas, nulo = partición al azar, solo
  símbolos operables) está declarada pero es inalcanzable (~22 meses). **Sequía
  de aprobaciones: 30 símbolo-día más que califiquen con cero aprobaciones ⇒ se
  investiga**; una aprobación lo cierra. La unidad es el símbolo-día, no la
  fila, y **solo cuentan los ciclos regulares**: `/reanalizar` no, porque el
  símbolo lo elige el usuario (decisión del 28/10, tras ver UNH aprobado por esa
  vía). **CERRADA el 02/11: era azar** (KO aprobado en el `lunes_premarket`, con
  5 de 30); tasa regular 2 de 21 símbolo-día. Tarea del 18/11 desactivada.
- **M-13 · Dos barras para dos afirmaciones.** Mecánicas (llenado, llenado en el
  límite, nacidas fuera de banda): 30 observaciones, ya se leen. Ventaja: 30
  cerradas Y 122 sesiones, **ya no es puerta** (M-12). Lo rápido cierra primero:
  la tasa de acierto sale sesgada hacia abajo al principio y debe subir hacia
  ~28%. Más símbolos aceleran el conteo, no el calendario.

### Parámetros decididos

- **M-01 · El umbral 3/5 se queda.** Ganó a 4/5 en las 28 elecciones de pliegue,
  en los tres escenarios de coste.
- **M-02, M-31 · No optimizar parámetros por pliegue.** En el diferido pierde
  −397.667 contra producción fija (24 símbolos, 360 pliegues). Margen frágil a
  cómo se mide: se encoge con la cadencia real y se invierte con los 8 (M-15,
  M-43); la decisión se sostiene en los 24 y en el argumento de fondo.
- **M-03 · Ratio 4.0.** Lo que lo sostiene es el **ORDEN** entre ratios —monótono
  8 de 8, en los 24, en los 8 y con la cadencia real— y no los dólares. Coste: p90
  de sostenimiento de 41 a 122 días, y un hueco puede saltar el stop (peor
  operación −$94.312 con presupuesto de $20.000).
- **M-42 · Cifras reproducibles del estudio (21/10/2026):** 3/5, R:B 4.0,
  **+1.342.303 diferido** / +1.969.816 limpio, 1.211 ops, acierto **28,3%**.
  Código, datos y comando están en la entrada. Citar fila **y** escenario.
- **M-30 · Retiradas por no reproducibles:** +4.490.705 (07/10) y el `874`/31,4%
  (13/10). No inventarles causa; vale el orden.
- **M-32 · Las etiquetas de los estudios se derivan de los parámetros**, nunca se
  escriben a mano (una decía "R:B 1.5" con el ratio en 4.0 desde hacía semanas).
- **M-16, M-71 · R:B 6.0 contra 4.0: CERRADA, el 4.0 se queda** (28/10/2026,
  criterio aprobado antes de correr). Barra de soportabilidad con bandas:
  **NO PASA en 3 de 4 cruces**; empeoran los dólares de la peor racha y la
  racha por operación, el plazo p90 sube ~50%, y con modelo de llenado el 6.0
  **ni gana P&L en los 24** (−1% / −7%). En muestra: no valida el 4.0 (M-09).
- **M-15, M-43 · El estudio mide 24 símbolos y evalúa a diario; el bot opera 8 y
  dos ciclos.** `--solo-produccion` y `--cadencia-real` existen y **no son el
  defecto** (las cifras publicadas son de los 24 y diarias). `CADENCIA_REAL =
  {4}`, no `{0, 4}`: el portón filtra la vela de señal y se entra en la
  siguiente. Las dos conclusiones que gobiernan aguantan las dos restricciones.

### Fidelidad estudio ↔ producción

- **M-40 · `parametros_de_produccion` declara TODOS los campos**, atado por
  `test_produccion_declara_todos_los_campos` (lee la llamada con `ast`).
  `DESLIZAMIENTO_SALIDA = 0.001` es un **supuesto**, no una medición. Un flag
  que se anuncia sin filtrar es peor que no tenerlo: probar que `main` ENTREGA el
  parámetro, y derivar el aviso de los parámetros construidos.
- **M-33 · El presupuesto de riesgo es un techo** (desde el 12/10): el tamaño se
  calcula desde el peor llenado (`referencia × 1,006`); los niveles no se tocan.
  `replay.py` igual desde el 13/10 (precondición: deslizamiento ≤ margen).
  Llenar en el límite exacto es el peor caso y ocurre ~36% de las veces.
- **M-68 · Equilibrio de deslizamiento re-medido (28/10/2026): 186 pb**, 126
  sobre el tope de 60 (antes 80 y 20, del simulador anterior al 13/10, que
  además cobraba en cada stop el deslizamiento de entrada). Margen = deslizamiento,
  todo llena en su límite. **El deslizamiento no cambia qué operaciones
  ocurren** (1.215, 29,0% en todos los niveles): solo el P&L, $12.627 por pb.
  Solo lo lee la prueba del tope; no cambia producción.
- **M-45 · La ventana de 6 meses del bot no cambia las señales** (0,08% cambian
  de veredicto). **La vela parcial sí:** en sesión IB devuelve la vela de hoy a
  medio formar. El ciclo del lunes 08:20 ve velas cerradas (fiel). El libro
  sombra señalaba con ella (7 de 17 señales no existían con la vela cerrada) y
  **desde el 26/10/2026 señala con la última vela cerrada** (`_senal_de_vela_cerrada`):
  señal en d, entrada en d+1, límite sobre el cierre de d. Las 17 anteriores no
  se reconcilian. El ciclo del viernes 15:00 sigue usando ~85% de la vela
  (brecha declarada, no tocada).
- **M-47 · Los niveles de Claude (stop ~0,85 ATR) quitaban ~63% de la ventaja**
  por operación y hacían saltar el freno del 20%. Resuelto con niveles
  mecánicos (§2). Barra pareada de sus niveles declarada (30 pares), ~22 meses.
- **M-39 · Un hueco a la baja puede dejar el stop a distancia de ruido** (NVDA
  14/10: 0,21%). Regla derivada (llenado ≥ stop/0,985) medida: `descartar`
  INDISTINGUIBLE, `recalcular` indistinguible o intercambio (re-medido por
  salida el 28/10; antes salía peor en 1.5) → **se queda en `permitir`**.
  El reporte avisa de cada nacida fuera de banda y `--sin-fuera-de-banda` las
  excluye anunciándolo. Solo se comprueba el suelo, nunca el techo (8,55% es
  legítimo).
- **M-14 · Las no llenadas NO eran las ganadoras:** el hueco era todo el
  movimiento; 4 de 4 indistinguibles. El coste del dato diferido es de volumen.
  Trampa reutilizable: que la condición que define la cohorte no se cuele en lo
  medido (ancla en el cierre de la vela de ENTRADA). El backtest diario
  subestima el no-llenado 4-6 veces.
- **M-37 · `src/backtest/` no es todo estudio:** `libro_sombra` importa
  `resolver_llenado` y `resolver_salida` de `replay.py`, así que cambiar esas,
  `OperacionSombra` o `avanzar` **cambia producción**.
- **M-44 · Los frenos de pérdida no saltan en la trayectoria normal** (caída a
  mercado 12-15% contra 20%). **La caída real es un 32-35% mayor que la del
  estudio** (22-60% con el orden por entrada, corregido el 28/10):
  para comparar contra un freno, usar la curva a precio de mercado.
- **M-46 · Las puertas de psicología** casi no muerden hoy; la semanal no puede
  morder con dos ciclos por semana. **Si se evalúa el camino mecánico, decidir
  explícitamente qué puertas lo acompañan** en vez de heredarlas. Re-medido por
  salida el 28/10: sin filtro INDISTINGUIBLE (era NO PASA), **con la cadencia
  real PASA** (caída 9,1% → 6,9%). Es cota superior y del histórico completo: un
  dato a favor de las puertas, no permiso para heredarlas.

### Filtros medidos y no adoptados

- **M-18 · Régimen de mercado (SPY sobre su media):** medido, no adoptado; corta
  2022 y el COVID, no febrero de 2018. `strategy.py` no lo consulta.
- **M-19 · Un portón por fecha DESPLAZA entradas, no las quita.** Vale para
  cualquier filtro de entrada (confirmado otra vez con la cadencia, M-43).
- **M-20, M-24 · Enfriamiento tras stop:** solo empeora; **con el régimen
  delante deja de dañar** (0 de 8 plazos dañan). No prueba que gane.
- **M-29, M-28 · Variante congelada: `media 50 + enfriamiento 16`.** Una sola,
  sin probar 15/17/18. Régimen con sesiones cerradas de SPY; si SPY falla, no
  nace señal y se cuenta. Archivo aparte (`libro_sombra_variante.json`).
  **Enfriamiento = 16 sesiones ENTERAS: tras un stop en X, señal desde la X+17**
  (`sesiones <= 16` bloquea; hasta el 27/10 decía `<` y reentraba una antes, M-65).
- **M-17 · Reparto de ranuras:** con 8 habilitados y tope 8 no muerde por IB,
  pero sí con una posición manual (TTWO en el broker secundario cuenta para el tope).

### Método de medición

- **M-21, M-34 · Barra de soportabilidad** (`soportabilidad.py`): cinco medidas,
  ninguna decide sola. **PASA** solo si ninguna empeora; **INTERCAMBIO** lo
  decide el usuario; **INDISTINGUIBLE** no es fracaso. Un `NO PASA` anterior al
  13/10 pudo ser indistinguible.
- **M-23 · Las bandas se miden:** nulo "operar menos, al azar", 500
  adelgazamientos sin reemplazo, banda 5-95, semilla fija. Solo cuando la
  candidata opera MENOS.
- **M-22 · PASA en el histórico completo no basta**: tras mirar muchas celdas,
  validar hacia adelante.
- **M-61 · El doble de IB (`IBFalso`) se porta como IB real por omisión**,
  confirmado contra la cuenta paper el 26/10/2026 (cuatro supuestos,
  `scripts/verificar_supuestos_del_doble.py`). Si se toca algo que IB decide,
  añadir el supuesto al script y correrlo antes de fiarse.
- Siempre: **declarar la predicción y el criterio antes de correr**, y verificar
  que la verificación ve algo (mutación, o alterar datos reales y exigir que se
  detecte). Ver §7.

### Libro sombra: cómo leerlo

- **M-51 · Reconciliación, parte A (26/10/2026): la resolución de las 28
  operaciones de los dos libros coincide exacta con las velas cerradas.** Corre
  sola cada domingo con el respaldo (§4).
- **M-62 · Reconciliación, parte B (27/10/2026): las señales contra el gemelo**
  —vela, referencia, límite, confluencia, ATR, niveles— y las perdidas y
  sobrantes. Corre con la A cada domingo.
- **M-67 · Sobre de dolor re-medido (28/10/2026):** acierto **27,6%**, rachas
  p50 3 / p95 14 / máx 65, sequía 844 días (antes 25,2%, p95 18, 1.632 días: de
  un simulador anterior al 13/10, confirmado con el código del 05/10).
  Población C, elegida por el usuario: 24 símbolos, con modelo de llenado;
  reproduce exacto las 1.251 ops / $2.012.026. El script pide sus parámetros a
  `parametros_de_produccion`, y las ocho claves no tienen valor por omisión.
  **La procedencia que cita el reporte también sale del YAML**
  (`operaciones_de_referencia`, `poblacion_de_referencia`), y el script imprime
  el bloque entero para copiarlo: escrita a mano, decía "1.342 operaciones con
  la entrada regalada" después de re-medir.
- **M-66 · Limpieza del 27/10/2026:** sin alerta de win rate ni "baseline 62%"
  (de la época del R:B 1.5; empujaba a pausar en rachas normales). Lo esperado
  sale de `dolor_esperado` y de `1/(1+R:B)`. El criterio de dinero real ya no
  pide 60-65%. `config.yaml` sin `risk_management` ni `symbols` (nadie las leía;
  decían 2%). **`risk_per_trade` sin valor por omisión: sin él no arranca.**
- **M-69 · Los límites de riesgo, sin valor por omisión (28/10/2026):** las 13
  claves de `capital`, `limits` y `stop_and_target` están en `CLAVES_DE_RIESGO`
  (`config.py`) con su tipo; sin una, o fuera de rango, no arranca. **El código
  las lee sin valor por omisión**: tenía su copia y cuatro no cuadraban (R:B
  1.5, 2 posiciones, 25% de exposición, target 30%). Un barrido de `src/` falla
  si vuelve un `.get("<límite>", valor)`. Decisión del usuario.
- **M-65 · Gemelo de la variante (27/10/2026):** régimen de SPY en la vela de
  señal (sin media = "desconocido", no "bajista") y enfriamiento con señal desde
  la X+17. Primera corrida: 0 diferencias, no vacía (3 calificaban, ocupados y
  con régimen bajista; el control positivo los ve).
- **M-64 · El arreglo de la coma flotante (30/09) funciona en producción:** cero
  `niveles_invalidos` en 19 sesiones tras el reinicio del 30/09 22:40 NY (11 de
  13 pasadas el día antes), candidatos 1,1 → 4,2 en la transición. Los envíos
  bajaron sobre todo por el suelo de 90 min, no por el arreglo. El bug del
  ratio no costó ninguna entrada de Claude (27-30/09). Desde el 27/10 cada señal registra
  `inicio_ventana` y `atr` (sin ellos el stop no se rehace: una sesión de
  ventana lo mueve hasta 0,0049), y **el libro libera el símbolo como el gemelo:
  solo en una vela POSTERIOR a la salida** (`ultima_salida_por_simbolo`). Corte
  `DESDE_UTC` 27/10 04:57:45Z. Desde el 27/10 también las perdidas de la
  variante, con su gemelo de régimen y enfriamiento (M-65).
- **M-25 · Vigila 16 símbolos desde el 20/10** (antes 8): dos poblaciones para
  cifras por símbolo; las tasas agregadas no cambian.
- **M-26 · Dimensiona con el gestor de riesgo desde el 12/10**: las cifras en
  dólares cruzan dos reglas; normalizar por el riesgo asumido.
- **M-27 · No comparar conteos del libro base y la variante** en sus primeras
  semanas: mide cuándo empezó cada uno. `reportar_libro_sombra.py --desde`
  acota, pero no basta; comparar por símbolo.
- **M-35 · "No pude preguntar" ≠ "no hay nada":** `obtener_posiciones` devuelve
  `None` sin datos; `calcular_tamano_posicion` lo rechaza. Las pruebas fijan la
  DISCRIMINACIÓN. 36 avisos a las 23:45 UTC son ruido normal; en sesión, no.

### Operación y seguridad

- **M-07 · Las reconexiones diarias son ruido esperado:** autorreinicio de
  IBGateway a las **23:45 UTC fijo** —19:45 NY en verano, **18:45 NY desde el
  01/11**—, ~45 s, 4-6 líneas al día. Es la línea base para comparar tras
  actualizar IBGateway: por hora UTC, no NY. **Contar `Traceback` en
  `errores.log` cuenta doble** (excepciones encadenadas): 43 ≈ 21 eventos.
- **M-08 · "No pude preguntar" tampoco es "no hay órdenes":**
  `obtener_ordenes_abiertas` devuelve `None` sin conexión; una protección
  desconocida no se reconstruye; la tarea periódica revisa la conexión justo
  antes de enviar. **`asegurar_proteccion`** mira IB antes de cada intento: sin
  conexión no envía ni cierra (decisión del usuario, 26/10); protección completa
  → no duplica; ventas sobrantes → las retira verificando (`PendingCancel`
  cuenta viva) o pide revisión manual. Excepción declarada:
  `_restaurar_proteccion` pasa `encima_de_ventas_vivas=True`. A las 23:45 UTC
  debe salir un aviso, no un CRITICAL. **`obtener_ordenes_de_la_sesion`** también
  devuelve `None` desde el 26/10 (antes funcionaba por coincidencia: sus dos
  llamadores ya cuentan "sin dato" como viva).
- **M-41 · Una posición sin precio no puede callar al panorama:** conserva sus
  niveles, cuenta en `posiciones_sin_precio` y exime del suelo de cadencia.
- **M-36 · ClientIds únicos**, atados por `tests/test_client_ids.py`: un script
  nuevo que conecte a IB declara un `CLIENT_ID` libre y corre esa prueba.
- **M-50 · Mantenimiento del SO hecho el 25/10/2026:** kernel 6.8.0-147, el bot
  vuelve solo tras reiniciar el host, `PermitRootLogin no` (valor efectivo
  confirmado con `sudo sshd -T` el 28/10). `trader` está en el grupo `docker`:
  no es una frontera real. **Un reinicio del bot entre 06:00 y 07:00 UTC
  (01-02 NY) que nadie pidió es `unattended-upgrades` + `needrestart`**
  (14/11, libc6; confirmado en el journal): esperado, fuera de sesión, no se
  desactiva; containerd también se reinicia y la pasarela sobrevive. Se
  comprueba en
  `/var/log/apt/history.log`. **Exposición (17/11):** solo el 22 abierto, solo
  llaves; 4001 y 5900 en `127.0.0.1`. **Una sola llave activa, la de la PC**: la
  del teléfono está comentada en `authorized_keys` a
  pedido del usuario; reactivarla es quitar el `#`. Sin fail2ban a propósito.
- **M-56 · IBGateway 15/12** (ver §1).
- **M-72 · Lista de seguimiento** (`/seguir SIMBOLO [ref] [MXN] [-baja +sube]`,
  `/dejar`, `/seguimiento`): símbolos FUERA del universo, solo informa, en
  `trading_state.json`. Precio de **Finnhub `quote`, nunca IB**. **Desde el
  13/12:** el alta se comprueba con `quote` (ceros ⇒ "no conoce", fallo ⇒ "no
  pude comprobar"; ninguno se guarda); **USD/MXN del BCE vía Frankfurter**, una
  vez por día, con su fecha en el mensaje (sin tasa o de >4 días ⇒ falta, sin
  alertas en pesos); `solo-alertas` y `cada N` por símbolo. **ETF apalancados**
  (SOXL→SOXX 3×, o `gemelo=X factor=N`): desfase del día (>1,5 pts, aviso
  diario), arrastre desde el ALTA (avisos en −5/−10/−15 pts), escenarios con
  `x2`, sesiones, reportes de `comp=` declarados a mano, y 52 semanas con
  extremos dudosos marcados (SOXL 25/11 y ¿split? del máximo 302): un dudoso
  no avisa. Con dato viejo se muestra, no se avisa. **Cripto** (`/cripto BTC
  costo xCANT -pesos +pesos`, 13/12): precio de la API pública de **exchange de cripto**,
  avisos en pesos **24/7** cada 5 min, resumen 09:00 y 21:00 NY; el `BTC` de la
  lista de acciones es un ETF, no bitcoin. **Nada del universo
  medido la lee** (lo fija un barrido de `src/` y `scripts/`); tarea propia, no
  toca huella ni suelo (M-59). **Desplegada el 25/11/2026** (reinicio ~23:15
  NY), md5 iguales a `f739810`; sin errores al 02/12.
- **M-73 · Vitrina pública:** `scripts/publicar_vitrina.py` exporta `HEAD`,
  sanea y escribe `..\trading-bot-vitrina\` con un solo commit noreply;
  `tests/test_vitrina.py` falla si queda un dato privado. Sin push: la fase 2
  (README, MIT, `gh repo create`) la aprueba el usuario.
- **M-63 · Cambio de hora del 01/11/2026, revisado el 27/10:** sin desfases
  fijos; las horas fijas siguen en hora de NY. **El planificador mide los
  intervalos en UTC**: restando horas de mercado, la hora repetida de otoño daba
  −59 min y la tarea de seguridad se paraba una hora. La pasarela cuenta en UTC
  (`TimeZone=Africa/Abidjan`): su reinicio queda en 23:45 UTC = 18:45 NY.

### Datos, costes y reportes trimestrales

- **M-04 · `reqHistoricalData` es gratis**; límites de IB: 60 peticiones cada 10
  minutos, nada idéntico en 15 s (error 162).
- **M-05 · Los datos en vivo no se compran. M-06 · El coste de API no es
  obstáculo** (~$0,64 de $15 al mes).
- **M-52 · En papel se sostiene a través de los reportes**, sin intervenir
  (decisión del usuario, 25/10/2026). Medido, el 42-46% de las operaciones
  atraviesa uno (M-70; el "~1 de cada 3" era una estimación por la mediana).
- **M-53 · Fuente del histórico de reportes: SEC EDGAR, 8-K Item 2.02.** Finnhub
  gratis da el futuro pero no el pasado. `src/backtest/reportes.py` +
  `scripts/descargar_reportes_sec.py` (arreglos: EA por CIK directo, DIS y XOM
  unen CIK viejo y nuevo, TTWO 2023-02 a mano, fusión a <10 días). Usar
  `acceptanceDateTime`, no `reportDate`.
- **M-54 · Salir antes del reporte es un seguro con precio (INTERCAMBIO):** corta
  a la mitad la peor pérdida y cuesta 12-18% del P&L, con +48% de operaciones por
  reentradas, y en 24 diferido alarga la sequía (844 → 916 días). **Decisión
  del usuario pendiente, solo antes de dinero real; si no decide, se sostiene.**
- **M-70 · El seguro sin reentrada, medido (28/10/2026): vender antes del
  reporte cuesta POR SÍ SOLO ~45-56% del P&L**; las reentradas devuelven 30-38
  puntos y lo dejan en 12-18%. Protege igual (misma peor operación). **Si algún
  día se adopta el seguro, va CON reentrada**, nunca "vender y quedarse fuera".
  El 42-46% de las operaciones atraviesa un reporte (no ~1 de 3).
- **M-38 · Un portón de ENTRADA por reportes no es viable** (desplaza; la
  exposición solo la quita una regla de salida).
- **M-55 · Noticias:** el aviso de fin de semana ya no promete lo que no hace;
  la ventana del lunes NO se amplió (sin ventaja medida). Las noticias solo
  llegan al prompt de Claude.

### Antes de dinero real

- **M-49:** revertir `allow_execution_with_delayed_price` a `false`; decidir la
  concentración de TTWO entre broker secundario e IB. Y además: decidir la regla ante
  reportes (M-54).
- **M-48 · El 0,5% por operación no es duro ante huecos.** Un stop no garantiza
  precio.

## 6. Avisos sobre el panorama que conviene no olvidar

- **La señal se calcula sobre velas DIARIAS**, cacheadas 4 horas. **Pasar a velas
  horarias para "refrescar la señal" invalidaría el estudio walk-forward
  completo.**
- **Los tamaños del panorama son un techo**, no una promesa: dimensiona con
  `factor_correlacion = 1.0` y el ciclo real puede recortar.
- **Un candidato no tiene tramo (`zona`)**, y no es un olvido: sus niveles salen
  del precio de ahora, así que el avance vale siempre `1/(1+ratio)`.
- El panorama manda mensaje **solo si cambia algo discreto**, con suelo de 90
  minutos entre envíos. La urgencia —posición en el stop o junto a él, o **sin
  precio**— pasa la puerta de la huella sin cambios y se convierte en un
  **latido** paceado por el suelo (~4 al día de sesión); el salto del suelo
  queda reservado a que algo haya cambiado de verdad. Sin el suelo serían 48
  mensajes al día. Lo fija `TestElLatidoDeUrgencia` en
  `tests/test_panorama_envio.py`, con las dos mitades: que late, y que **respeta
  el suelo**. El defecto del 21/10 que lo motivó y el detalle: M-59.

  | huella | urgencia | suelo | ¿envía? |
  |---|---|---|---|
  | cambió | — | pasa | sí |
  | cambió | sí | no pasa | sí — exención original |
  | cambió | no | no pasa | no |
  | **igual** | **sí** | **pasa** | **sí — latido** |
  | igual | sí | no pasa | no, el suelo frena |
  | igual | no | — | no |

## 7. Cómo trabajar aquí

Convenciones del código, pedidas por el usuario (aprende Python, viene de C++ y
JS):

- Type hints en todo. **Docstrings estilo Google en español.**
- Comentarios que explican el **por qué** de cada decisión de riesgo, no el qué.
  Los valores de configuración llevan la medición que los justifica.
- Manejo explícito de excepciones, logging estructurado, dependencias pinneadas.
- **pytest para cada módulo**, y el nombre del test dice qué rompería si falla.

Hábitos que han pagado solos en este proyecto:

**Verificar contra la fuente, no inferir — y después verificar la verificación.**
Repetidamente una conclusión sólida se derrumbó al medirla bien: un backtest de
+57.782 pasó a −62.199 bajo walk-forward; conclusiones sacadas de 2 símbolos se
invirtieron con 24. Un "0 diferencias" solo vale si el comparador es capaz de
ver una: alterar datos reales a propósito y exigir que se detecte.

**Prueba de mutación como estándar.** Antes de dar un arreglo por bueno, romper
a propósito lo que arregla y confirmar que las pruebas se ponen rojas. Un mutante
que sobrevive casi siempre señala una prueba que no reproduce el caso real (el
doble de IB no fallaba como IB, una diferencia de 0,01 que también veía una
tolerancia de un centavo). Los scripts de mutación restauran en `finally`;
comprobar con git que no quedó residuo.

**Declarar la predicción antes de correr.** Varias veces fue lo único que
convirtió un número plausible en un defecto visible (M-40, M-43).

**Comprobar que un archivo no existe antes de crearlo.** `Write` sobrescribe sin
avisar; si dice "updated" en vez de "created", parar.

### El defecto recurrente de este proyecto

**Documentación o verificación que se separa en silencio de lo que de verdad
gobierna**, y su pariente: **un valor que colapsa dos estados con remedios
opuestos** ("no pude preguntar" leído como "no hay nada": M-08, M-35, M-41).
Ejemplos: el prompt anunciaba un ratio de 1.5 mientras la configuración decía
4.0; un test leía rutas falsas y pasaba por coincidencia; el validador rechazaba
el 49,5% de los niveles que el propio generador producía, por coma flotante en
el borde de la banda; el libro sombra heredaba el sesgo de las aprobaciones del
usuario; el libro sombra señalaba con la vela de hoy a medio formar.

Cuando algo se mide o se documenta, **la prueba tiene que atar el documento al
código**, no describirlo. Este mismo archivo está atado a `docs/MEDICIONES.md`
por `tests/test_claude_md_indice.py`.

### Zonas horarias: muerde

| zona | offset | para qué |
|---|---|---|
| UTC | — | todo lo persistido; el droplet |
| Mercado (Nueva York) | UTC−4 en verano, UTC−5 desde el 01/11 | **todas** las horas de tareas y la apertura/cierre |
| Usuario (zona del usuario) | UTC−6, **sin horario de verano** | solo para mostrar |

Después de las ~18:00 en la zona del usuario, la fecha del droplet ya es la del día
siguiente. Al filtrar el log, **anclar siempre la fecha**. Y al fechar algo,
usar la fecha de la zona del usuario: dos veces se escribió el día equivocado.

## 8. Dónde está lo demás

| documento | qué contiene |
|---|---|
| `docs/MEDICIONES.md` | **el texto completo de cada medición y decisión** (`M-NN`), con tablas, predicciones y errores |
| `docs/ROADMAP.md` | registro NARRATIVO hasta el 14/10: cómo se encontró cada cosa, qué se creía antes |
| `docs/ARCHITECTURE.md` | módulos y por qué están separados así |
| `docs/TRADING_LOGIC_GUIDE.md` | la lógica de decisión en detalle |
| `docs/APPROVAL_FLOW_GUIDE.md` | el flujo de `/execute` y sus cuatro puertas |
| `docs/ORDER_MANAGEMENT_GUIDE.md` | brackets GTC con vínculo OCA, cierres, remanentes |
| `docs/SAFETY_CHECKLIST.md` | qué verificar antes de cada cambio con riesgo |
| `docs/DEPLOYMENT_GUIDE.md` | despliegue y systemd |
| `docs/ACTUALIZACION_IBGATEWAY_15DIC.md` | el plan del corte del 15/12, con vuelta atrás. **Fecha fija.** |
| `docs/SIGUIENTE_PASO_SIMBOLOS.md` | decisiones del universo de 16 y el caso TTWO/broker secundario |
| `docs/auditoria_*` | scripts y datos crudos de auditorías puntuales (vela parcial, reportes SEC) |
| `RESUMEN_SESION.md` | **histórico hasta el 24/08**: semántica de IB aprendida (§4), qué md5 cambian al desplegar (§1), decisiones de origen. Su estado y pendientes ya no valen |

> **DÓNDE SE ESCRIBE QUÉ, decidido el 14/10/2026 y ajustado por el usuario el
> 26/10/2026.**
>
> **Lo que gobierna va en ESTE archivo:** la regla, el número, la trampa, el cómo
> aplicarlo, en una línea o pocas, con su `M-NN`. **El texto completo va en
> `docs/MEDICIONES.md`**, que no se carga solo. El 14/10 se decidió que las
> reglas no podían vivir en un archivo que no se carga; eso se mantiene: aquí
> sigue estando la regla, allí está el porqué. Lo que se cambió es que §5-§6
> llegó a 2.100 líneas de relato dentro del archivo que se carga siempre.
>
> **Para que los dos no se separen** (el miedo del 14/10): toda entrada de
> `MEDICIONES.md` tiene su línea aquí y toda referencia de aquí existe allí, lo
> comprueba `tests/test_claude_md_indice.py`; y una medición nueva se escribe
> completa allí, con el siguiente número, y resumida aquí. Lo que cambia la
> REGLA se corrige en los dos. El razonamiento original del 14/10 y la lista
> completa del defecto recurrente: M-58.

## 9. Hoja de ruta y pendientes

El usuario eligió este orden (la versión original, paso por paso, y el texto
completo de "vigilar 16, operar 8" de §3: M-60):

1. **Núcleo + panorama mecánico** — hecho.
2. **Consultas manuales** (`/pregunta`, `/analiza`) — hecho, con sub-cupo propio.
3. **Libro sombra** — hecho el 01/10/2026; señala con vela cerrada desde el
   26/10/2026. Guarda hechos crudos y con P&L bruto;
   `scripts/reportar_libro_sombra.py` aplica costes y el tope al leer.
4. **Claude solo en la transición a ≥3/5** — hecho en el filtro, con una muestra
   de control de 1 de cada 5 por debajo del umbral.
5. **Camino mecánico ejecutable** — último. **Se decide en marzo de 2027 con la
   pregunta de M-10**: si producción reproduce al gemelo, con la evidencia del
   estudio y sus límites; y decidiendo explícitamente qué puertas de psicología
   lo acompañan (M-46).

### Pendiente inmediato

1. Leer cada domingo la línea de `respaldos.log`: la parte B ya corre sola, para
   los dos libros. Las señales nacidas entre el 27/10
   04:57 y el 28/10 02:18 UTC no traen `inicio_ventana`: sus niveles salen
   `NO_VERIFICABLE`, no es un fallo.
2. **M-66, M-67 y M-68 desplegados el 04/11/2026** (reinicio 22:03 UTC), aparte
   de la actualización de IBGateway (15/11) a propósito: si algo se rompe
   después de esa, no es este despliegue. Arranque sin `ConfigError`,
   panorama del 05/11 09:30 NY enviado, sin alerta de win rate. Su paquete de
   vuelta atrás se borró el 17/11.
3. **M-69 desplegado el 12/11/2026** (reinicio 04:42 UTC, 11/11 22:42 en
   zona del usuario (UTC−6, sin horario de verano)), fuera de sesión y aparte de IBGateway (15/11). Arranque sin
   `ConfigError`, las 13 claves de riesgo válidas en el droplet, cuenta
   validada. Sin posiciones abiertas (UNH se cerró a mano el 03/11). Primera
   pasada del panorama el 12/11 09:30 NY: 16 símbolos, 0 posiciones, 2
   candidatos, enviada; sin errores desde el reinicio salvo el 2172. Su paquete
   de vuelta atrás se borró el 17/11.
   Fue con él la medición del seguro sin reentrada (M-70), que no cambia
   producción: el bot no ejecuta `repetir_senales`. Y la del R:B 6.0 (M-71),
   que solo añade un script y documentación. Y la re-medición por orden de
   salida de M-39, M-44, M-46, M-47 y M-54 (28/10), que solo toca scripts de
   medición y documentación.

### Fechas

| cuándo | qué |
|---|---|
| domingos 15:00 zona del usuario (UTC−6, sin horario de verano) | respaldo de `state/` + reconciliación A y B (automático; el PC debe estar encendido: el 08/11 no corrió y se lanzó a mano el 09/11) |
| 02/11/2026 | comprobar en el log el pre-market a las 08:20 NY y las reconexiones a las 18:45 NY (M-63) |
| 15/12/2026 | IBGateway 1045.1 deja de conectar |
| marzo de 2027 | decisión del paso 5 y de la capa de Claude (M-10) |

### Decisiones del usuario pendientes, sin prisa

- El seguro ante reportes (M-54), solo antes de dinero real. Ya medida la
  variante sin reentrada que pedía (M-70): si se adopta, con reentrada.
- TTWO entre broker secundario e IB (M-49).
