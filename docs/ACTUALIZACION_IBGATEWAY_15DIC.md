# Actualización de IBGateway antes del 15/12/2026

**Estado: INVESTIGADO el 13/10/2026, REVISADO el 27/10/2026, NO EJECUTADO.**
Este documento es el plan; nada de lo que describe se ha hecho todavía. La
revisión del 27/10 comprobó contra el registro y el droplet la etiqueta, la
vuelta atrás, el disco y la memoria, y añadió parar `health-check` (paso 4).

---

## 1. Qué obliga y desde cuándo

IB desoporta las versiones anteriores a **1050.1** el **15/12/2026**. Pasada esa
fecha el bot **deja de conectar**, y con él se paran el libro sombra y su
variante — justo las dos cosas que necesitan acumular muestra sin huecos.

Dos fuentes independientes dicen lo mismo:

- **El propio IB**, en cada conexión: `error 2172 (reqId=-1)`, visible el
  08/10/2026 al correr `scripts/verificar_indice.py`. Cita la versión que corre
  (**1045.1**) y el mínimo futuro (**1050.1**).
- **Un issue de QuantConnect** ([Lean.Brokerages.InteractiveBrokers#271](https://github.com/QuantConnect/Lean.Brokerages.InteractiveBrokers/issues/271)),
  con otra versión de partida (1039.1), la misma fecha y el mismo mínimo.

Que dos observaciones distintas coincidan en fecha y mínimo descarta que fuera
una lectura equivocada del error.

## 2. Lo que se encontró al investigar, y por qué es pequeño

```
image: ghcr.io/gnzsnz/ib-gateway:stable
restart: unless-stopped
ports: ...
```

Tres hechos que juntos hacen la actualización corta:

1. **La etiqueta es flotante** (`:stable`), no una versión fija. Y el canal
   `stable` de esa imagen **ya está en 10.50.1f**, que cumple el mínimo. Tabla de
   etiquetas de [gnzsnz/ib-gateway-docker](https://github.com/gnzsnz/ib-gateway-docker)
   al 13/10/2026:

   | canal | IBGateway | IBC |
   |---|---|---|
   | `stable` | **10.50.1f** | 3.24.2 |
   | `latest` | 10.51.1b | 3.24.2 |

   **Comprobado en el registro el 27/10/2026:** `stable`, `10.50` y `10.50.1f`
   son el mismo digest, `sha256:1e2236804ac949b789197c225a048c0c891c9958f948c87166226e5b647ff581`
   (construida el 06/10/2026, linux/amd64 y arm64, ~500 MB comprimidos).
   `latest` ya va por 10.51.1e.

   **No hay que editar ningún archivo.** `docker compose pull` trae la imagen
   nueva y `up -d` recrea el container.

2. **IBC viene dentro de la imagen** (3.24.2 en los dos canales), así que no hay
   una actualización de IBC por separado — que era el miedo original.

3. **NO hay `volumes:`**, así que los ajustes de TWS no se persisten. IBC los
   reconstruye desde las variables de entorno en cada arranque. No hay nada que
   migrar.

### Por qué el container que corre está viejo aunque la etiqueta esté bien

Una etiqueta flotante se resuelve **al hacer `pull`**, no al arrancar. El
container actual se creó cuando `stable` era 10.45.1, y ahí se quedó. El
`restart: unless-stopped` lo reinicia con la **misma** imagen, no con una nueva.

Corolario para no confundirse al verificar: **que el compose diga `:stable` no
significa que lo que corre sea stable.**

## 3. El riesgo real, que no es la versión

**Con una etiqueta flotante no hay vuelta atrás trivial.** No se puede
"despullear". Si la imagen nueva rompe el inicio de sesión automático, volver
exige fijar una etiqueta concreta en el compose — y para eso hay que saber
**cuál era la anterior**.

Ese dato existe hoy y **desaparece en cuanto se haga el pull**. Por eso es el
paso 1 y no un detalle del final.

El segundo riesgo es que los ajustes no persistidos se reconstruyan **distinto**.
En particular el **autorreinicio diario de la pasarela**, que cae a las 23:45
UTC y produce 4-6 reconexiones diarias — ver §5 de `CLAUDE.md`, donde está la
línea base. **Desde el 01/11/2026 eso son las 18:45 NY, no las 19:45** (M-63): la
pasarela cuenta la hora en UTC y no cambia con el horario de invierno. Si la
versión nueva lo mueve a horario de mercado, deja de ser ruido inocuo. **Ni
`AUTO_RESTART_TIME` ni `TWS_SETTINGS_PATH` están declarados en el compose**, así
que ese horario sale de un defecto que puede cambiar entre versiones.

## 4. Cuándo hacerlo

# FECHA FIJADA: **domingo 15 de noviembre de 2026, 17:00 NY** (16:00 zona del usuario (UTC−6, sin horario de verano), 22:00 UTC).

**Movida el 05/11/2026 desde el sábado 7/11** (decisión del usuario): la cuota
semanal de Claude iba al 91%, y una actualización que falle a medias puede
dejar el bot desconectado sin margen para arreglarlo. Donde este documento dice
"7/11", léase "15/11". **No antes de las 17:00 NY**: hasta esa hora corre el
mantenimiento de IB. El coste aceptado: queda solo la noche, no un día entero,
antes del pre-market del lunes 16/11 (08:20 NY); quedan de reserva los sábados
21 y 28 (30 días al 15/12). Lo de abajo es el razonamiento original del 7/11.

Acordada el 21/10/2026. **La razón del más temprano no es la fecha: son los
cuatro sábados de reserva.** Si el pull rompe el inicio de sesión automático,
quedan el 14, el 21 y el 28 antes del límite, en vez de una sola oportunidad.

| sábado | días al 15/12 | sábados de reserva |
|---|---|---|
| **7 nov** | **38** | **4** |
| 14 nov | 31 | 3 |
| 21 nov | 24 | 2 |
| 28 nov | 17 | 1 — y es el sábado tras Thanksgiving (26/11), con media sesión el 27 |

Y queda **34 días antes del 11/12**, que es cuando el libro sombra llega a sus 30
operaciones cerradas con el panorama a 16 símbolos. Una interrupción no caería
en la meta.

**Un sábado por la mañana.** Razones, en orden:

- Mercado cerrado, así que una caída no cuesta nada.
- **No domingo de 15:00 a 17:00 NY**: ahí IB desconecta por mantenimiento
  propio y los síntomas se mezclarían con los de la actualización.
- **No viernes**: el ciclo de pre-análisis corre a las 15:00 NY y sus señales
  resuelven el llenado contra el lunes. Una interrupción el viernes mete un
  hueco en el libro sombra.
- Un sábado deja el domingo entero para arreglar y el lunes como primera sesión
  de verificación real.

**No el día 14.** Si algo sale mal hace falta margen, y el margen es justo lo
que no hay el día antes del corte.

## 5. Pasos

### Paso 1 — ANOTAR LA VUELTA ATRÁS (antes de tocar nada)

```bash
docker images --digests | grep ib-gateway
docker inspect --format '{{.Image}}' ib-docker-ib-gateway-1
```

Guardar las dos salidas **fuera del droplet**. Son el único camino de regreso.

Y la zona y el autorreinicio con que corre la pasarela (solo esas claves: los dos
archivos tienen más cosas, y `config.ini` lleva la contraseña):

```bash
docker exec ib-docker-ib-gateway-1 grep -E '^TimeZone=' /home/ibgateway/Jts/jts.ini
docker exec ib-docker-ib-gateway-1 grep -E '^(AutoRestartTime|AutoLogoffTime|ColdRestartTime|ClosedownAt)=' /home/ibgateway/ibc/config.ini
```

El 27/10/2026: `TimeZone=Africa/Abidjan` (UTC sin horario de verano) y las cuatro
claves de IBC vacías. Si después del pull la zona es otra, el autorreinicio se
mueve con ella.

Y la memoria de la versión vieja, para comparar en el paso 5:

```bash
docker stats --no-stream --format "{{.Name}} {{.MemUsage}}"
```

El 27/10/2026: **258 MiB** de 961.

**CAPTURADO EL 23/10/2026** —durante una revisión de exposición a los incidentes
de seguridad del 21/10, no a propósito de este plan—:

```
ghcr.io/gnzsnz/ib-gateway   stable   sha256:d39c30526f2c20b37fa5ae89d81057e93d9c37fccd11120b68d8d2b1f2c80b66   d39c30526f2c   4 months ago   1.38GB
```

**CONFIRMADO EL 27/10/2026 desde el contenedor:** `docker inspect` devuelve el
mismo `sha256:d39c3052…` (contenedor creado el 08/08/2026). En el registro ese
digest es la etiqueta **`10.45.1h`**, y **el registro todavía lo sirve**: la
vuelta atrás funciona aunque la imagen local se borre. Correr igual las dos
salidas el 7/11 antes del pull, por si algo cambió en medio.

Para volver atrás si la nueva falla, en el `docker-compose.yml`:

```yaml
image: ghcr.io/gnzsnz/ib-gateway:10.45.1h@sha256:d39c30526f2c20b37fa5ae89d81057e93d9c37fccd11120b68d8d2b1f2c80b66
```

Con etiqueta y digest juntos, Docker usa el digest; la etiqueta queda para que
se lea qué versión es.

**Why importa más tras el 21/10/2026:** el troyano de LiteLLM se distribuyó
también por **imágenes Docker con etiqueta flotante** —quien hizo `pull` durante
la ventana se lo llevó—. `stable` es una etiqueta flotante. Para el 7/11 la
recomendación de fijar `10.50.1f` por versión, y mejor aún por digest, deja de
ser prudencia y pasa a ser la lección de un incidente real.

### Paso 2 — Confirmar qué versión corre de verdad

**RESUELTO el 13/10/2026: corre 1045.1.** Lo dice IB en el propio log, una vez
al día desde al menos el 06/10, al reconectar tras el autorreinicio:

```
IB error 2172 (reqId=-1): The version of the application you are running,
1045.1, needs to be upgraded, as it will be desupported on 20261215. The
minimum supported version at that time will be 1050.1.
```

`docs/DEPLOYMENT_GUIDE.md` decía **10.48** y estaba mal; ya corregido. La
comprobación no necesita entrar al container — el log del bot la tiene:

```bash
grep -m 1 '2172' /home/trader/ib-bot/app/logs/errores.log /home/trader/ib-bot/app/logs/trading_bot.log
```

Y después de actualizar, **esa línea debe desaparecer**. Es la verificación más
directa de que el pull sirvió.

### Paso 3 — Capturar la línea base de reconexiones

```bash
grep -iE 'timeouterror|reconect' /home/trader/ib-bot/app/logs/errores.log | grep -oE '^2026-..-.. ..' | cut -c12-13 | sort | uniq -c
```

Hoy: 281 de 312 en la hora 19 NY. Es el número contra el que comparar después,
**pero no tal cual**: desde el 01/11/2026 el reinicio cae en la hora **18** NY
(sigue siendo 23 UTC). Capturar la línea base el 06/11, con una semana ya de
horario de invierno, y comparar hora 18 contra hora 18. Comparar contra la
cifra de arriba haría parecer que la actualización movió el reinicio.

### Paso 4 — Parar el bot Y el health-check

El usuario ejecuta los dos `systemctl stop`, **en este orden**:

```bash
sudo systemctl stop health-check
sudo systemctl stop trading-bot
```

**No** dejar el bot reconectando contra una pasarela que se está recreando:
generaría ruido que luego se confunde con un síntoma.

**Y no dejar el health-check corriendo** (encontrado el 27/10/2026): el apagado
del bot no borra su archivo de latido, y el vigilante no mira si el proceso
sigue vivo. Con el bot parado más de 5 minutos mandaría a Telegram *"🚨 El bot
está vivo pero NO responde"* —falso: está parado a propósito— y a los 10
minutos de pasarela caída, la alerta de desconexión. Nunca se ha visto porque
un reinicio normal dura menos de 5 minutos; esta actualización no.

### Paso 5 — Fijar la versión y actualizar

Primero una copia del compose, y fijar `10.50.1f` por digest (ver §7):

```bash
cd ~/ib-docker
cp docker-compose.yml docker-compose.yml.antes-10.50
sed -i 's#image: ghcr.io/gnzsnz/ib-gateway:stable#image: ghcr.io/gnzsnz/ib-gateway:10.50.1f@sha256:1e2236804ac949b789197c225a048c0c891c9958f948c87166226e5b647ff581#' docker-compose.yml
grep image: docker-compose.yml
```

`grep` tiene que mostrar la línea nueva; si muestra `:stable`, el `sed` no
encontró la línea y **no se sigue**. (Probado el 27/10 sobre una copia del
compose del droplet: deja la línea bien.) Después:

```bash
docker compose pull
docker compose up -d
docker ps --format "{{.Names}}\t{{.Status}}"
docker stats --no-stream
free -m
```

**Memoria:** el 27/10 quedaban 335 MiB disponibles de 961 con todo corriendo. Si
la versión nueva de IBGateway pide bastante más, el kernel mata a algo. Anotar
lo que usa el contenedor y comparar con la vieja (`docker stats` en el paso 1).
Disco: 12 GB libres, sobra.

### Paso 6 — Verificar la pasarela ANTES de arrancar el bot

Por VNC (puerto 5900): que IBGateway diga **Connected**, que la cuenta sea la de
**papel**, y que la versión sea 10.50.1f o mayor.

Con el bot todavía parado, `scripts/verificar_indice.py` prueba el camino real
sin tocar el `clientId` del bot (usa el 82 y se niega a usar el 1):

```bash
~/ib-bot/venv/bin/python /home/trader/ib-bot/app/scripts/verificar_indice.py
```

(Ruta absoluta: la relativa `app/scripts/...` solo funcionaba desde `~/ib-bot`.)

**Debe dejar de aparecer el error 2172.** Si sigue apareciendo, la imagen no se
actualizó: comprobar que el `pull` trajo algo nuevo.

### Paso 7 — Arrancar el bot, mirar la validación de cuenta, y el health-check

El bot primero y el health-check después, para que encuentre un latido fresco:

```bash
sudo systemctl start trading-bot
sudo systemctl start health-check
systemctl is-active trading-bot health-check
```

Al conectar, el bot compara la cuenta realmente conectada contra la esperada. Si
la recreación dejó la pasarela en otra cuenta, entra en
`pausado_por_discrepancia_cuenta` y **suspende toda consulta de posiciones** —
que es el comportamiento correcto, y desde el 13/10/2026 devuelve `None`, no un
diccionario vacío.

### Paso 8 — Verificar al día siguiente

```bash
grep -iE 'timeouterror|reconect' /home/trader/ib-bot/app/logs/errores.log | grep -oE '^2026-..-.. ..' | cut -c12-13 | sort | uniq -c
```

**Lo que hay que mirar:** que las reconexiones sigan concentradas en la hora
**18 NY** (23 UTC: el 7/11 ya es horario de invierno, M-63) y sigan siendo 4-6
al día, contra la línea base del paso 3. Y que `TimeZone=` de `jts.ini` siga
siendo el anotado en el paso 1. Si se mueven a horario de mercado, la
actualización cambió el autorreinicio y hay que declarar `AUTO_RESTART_TIME`
explícitamente en el compose en vez de heredar el defecto.

### Vuelta atrás

Fijar en `docker-compose.yml` la línea de `10.45.1h` del paso 1 y
`docker compose up -d`. Después abrir la pregunta de qué rompió, con tiempo y
con el bot corriendo sobre la versión vieja.

**No hacer `docker image prune` hasta dar la nueva por buena** (paso 8): la
imagen vieja queda en el disco sin etiqueta y vuelve sin descargar nada. Si se
borrara, el registro la sigue sirviendo por su digest (comprobado el 27/10).

### Resultado del 15/11/2026

Hecho. 10.50.1f por digest, sin 2172. **La API quedó en solo lectura** al
recrear el contenedor (`error 321`): se arregló con `READ_ONLY_API=no` en el
`environment` del compose, que ahora queda así y no se quita. Memoria del
contenedor 217 → ~350-430 MiB. `TimeZone=Etc/UTC` (antes `Africa/Abidjan`).
**Paso 8 hecho el 17/11:** reconexiones solo en la hora 18 NY (4, 4, 4 y 6 del
14 al 17/11), sin 2172 ni 321; `TimeZone` volvió a `Africa/Abidjan` (la
pasarela lo reescribió). `prune` no la habría tocado —seguía con la etiqueta
`stable`—: se borró con `docker image rm d39c30526f2c`. Detalle en M-56.

## 6. Lo que NO se sabe

- **De dónde sale el autorreinicio de las 23:45 UTC** —en parte resuelto el
  27/10/2026—. No está declarado en el compose y las claves de IBC están
  vacías, así que es el horario por omisión de IBGateway (11:45 PM) contado en
  la zona de la pasarela, `Africa/Abidjan` = UTC. Lo que no se ha visto es el
  ajuste interno de IBGateway, que se guarda cifrado; la hipótesis cuadra con lo
  medido, 23:45 UTC todos los días. Puede cambiar entre versiones.
- **Si el paper login necesita 2FA** tras la actualización. Hoy no lo necesita.
  `TWOFA_TIMEOUT_ACTION` tampoco está declarado.
- ~~Si `docker compose pull` sobre `:stable` traerá 10.50.1f o algo más
  nuevo~~ — **ya no importa**: el paso 5 fija `10.50.1f` por digest, así que el
  pull trae exactamente lo comprobado el 27/10, se mueva o no `stable`.

## 7. Recomendación

Fijar la etiqueta a **`ghcr.io/gnzsnz/ib-gateway:10.50.1f`** en vez de pullear
`:stable`, **y por digest** (`@sha256:1e223680…`, el paso 5 tiene la línea
completa): la etiqueta se lee, el digest garantiza que nadie la re-empujó entre
el 27/10 y el día. Cuesta editar una línea y compra tres cosas: la versión queda
declarada en el repositorio en vez de depender de cuándo se hizo el último pull,
la vuelta atrás es cambiar un número, y se actualiza al mínimo que cumple en vez
de a lo que el canal tenga ese día.

Es la misma razón por la que en este proyecto las dependencias van pinneadas.
