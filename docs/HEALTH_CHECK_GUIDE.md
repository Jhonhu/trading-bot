# Guía del Health Check

Cómo se vigila la conexión con IBGateway y qué hacer cuando se cae.

---

## 1. Por qué existe este servicio

**IBGateway se desconecta cada domingo.** No es un fallo: Interactive Brokers
reinicia sus servidores semanalmente y cierra las sesiones.

La reconexión exige interfaz gráfica, usuario, contraseña y 2FA. **No se puede
automatizar** — y no por falta de ganas, sino porque IB lo impide a propósito
como medida de seguridad.

Así que el servicio no intenta reconectar. Solo **detecta y avisa**.

---

## 2. Verificación dual

Cada minuto se comprueban dos cosas:

```
┌─────────────────────────────┐    ┌─────────────────────────────┐
│  1. ¿Container "Up"?        │    │  2. ¿Puerto 4001 responde?  │
│                             │    │                             │
│  docker ps --filter         │    │  socket TCP, timeout 5 s    │
│    name=^ib-docker-...$     │    │  127.0.0.1:4001             │
└──────────────┬──────────────┘    └──────────────┬──────────────┘
               └──────────────┬───────────────────┘
                              ▼
              Si CUALQUIERA falla → desconexión
```

### Por qué hacen falta las dos

Fallan de forma distinta:

- El container puede estar **`Up`** con IBGateway colgado por dentro: Docker
  dice que todo va bien, pero el socket no responde.
- El socket puede tardar unos segundos en cerrarse tras un `docker stop`: el
  puerto todavía acepta conexiones aunque el container ya no exista.

Comprobar solo una dejaría un hueco.

> El nombre del container se lee de `general.docker_container_name` en
> `config.yaml`. **Declaración única**: ningún módulo lo hardcodea.

---

## 3. Alertas diferenciadas

No todas las desconexiones son iguales.

| Cuándo | Tipo | Mensaje |
|---|---|---|
| Domingo 15:00-17:00 NY | 🟡 **Esperada** | "Desconexión de domingo (esperada)" |
| Cualquier otro momento | 🔴 **Inesperada** | "DESCONEXIÓN INESPERADA" |
| Más de 24 h caído | 🚨 **Prolongada** | Se repite cada hora |

La ventana del domingo se calcula en **hora de mercado**. Si se evaluara en hora
de la zona del usuario, una desconexión normal se reportaría como crítica y viceversa —
el desfase cambia con el horario de verano.

### Frecuencia de las alertas

- La primera alerta sale **de inmediato**.
- Mientras la desconexión dure menos de 24 h, **no se repite**. No tiene sentido
  spamear un domingo por la tarde.
- Superadas las 24 h, se recuerda **cada hora**.

---

## 4. Qué pasa con tus posiciones mientras está caído

**Nada.**

Las órdenes de protección (stop-loss y profit target, `TIF=GTC`, vinculadas por
OCA) viven en los **servidores de Interactive Brokers**. No dependen de que tu
bot esté conectado.

Lo que sí se detiene mientras no hay conexión:

- ❌ Analizar y generar recomendaciones nuevas
- ❌ Ejecutar `/execute`
- ❌ Monitorear el P&L en vivo

Lo que sigue funcionando:

- ✅ El stop-loss
- ✅ El profit target
- ✅ La cancelación automática de una por la otra (OCA)

---

## 5. Cómo reconectar

1. **Conéctate por VNC** al puerto 5900 del droplet.

   ```bash
   # Desde tu máquina, si prefieres túnel SSH:
   ssh -L 5900:localhost:5900 usuario@<IP_SERVIDOR>
   # Luego abre tu cliente VNC contra localhost:5900
   ```

2. **Haz login** en IBGateway con usuario, contraseña y 2FA.

3. **Verifica que dice `Connected`.**

4. ⚠️ **Confirma que la cuenta es la correcta** según tu `TRADING_MODE`.

   Este es el error humano más probable de todo el sistema: loguearse por
   accidente en la cuenta live cuando el bot está en modo paper, o al revés.

   El bot lo detecta al reconectar y entra en
   `pausado_por_discrepancia_cuenta` — pero es mejor no llegar ahí.

5. El bot **revalida la cuenta automáticamente** en cuanto detecta la
   reconexión. No hace falta reiniciar el servicio.

---

## 6. Comandos de Telegram

| Comando | Qué muestra |
|---|---|
| `/health_check` | Conexión con IB **y** estado de pausa, en un solo mensaje |
| `/reconnect_status` | Desde cuándo está caída y cómo reconectar |
| `/force_check` | Verificación inmediata, sin esperar al siguiente ciclo |
| `/health_log` | Últimas 10 desconexiones, con duración y si fueron esperadas |

### Por qué `/health_check` lee dos archivos

`health-check.service` **no sabe nada** de pausas de trading. Su alcance es solo
conectividad.

Pero el **comando** `/health_check` sí lee los dos archivos de estado
(`connection_status.json` y `trading_state.json`) al construir su respuesta.

La razón es práctica: no deberías tener que ejecutar dos comandos distintos para
saber si "todo está bien". Que el servicio tenga un alcance limitado no
significa que el comando tenga que ser igual de limitado.

---

## 7. Alcance limitado, a propósito

`health_check.py` **nunca** debe implementar validación de `account_number` ni
ninguna consulta relacionada con cuentas de trading.

**Por qué**: para consultar cuentas tendría que abrir su propia sesión con la
API de IB, con un `clientId` distinto. Competiría con el bot por la conexión, y
un fallo suyo podría tumbar la sesión del proceso que sí ejecuta órdenes.

Se queda en dos comprobaciones que no requieren sesión: `docker ps` y un socket
TCP. La validación de cuenta es responsabilidad **exclusiva** de
`trading-bot.service`.

Hay tests que lo verifican (`test_health_check.py::TestAlcanceLimitado`): fallan
si alguien añade `ib_insync` o `managedAccounts` a este archivo.

---

## 8. Archivos de estado separados

| Archivo | Lo escribe | Contiene |
|---|---|---|
| `state/connection_status.json` | health-check | Conexión, historial de desconexiones |
| `state/trading_state.json` | trading-bot | Pausas, recomendaciones, posiciones manuales |

Dos procesos independientes escribiendo el mismo archivo producirían
condiciones de carrera. Y el estado de pausa es justo lo que no puede
corromperse: de él depende saber si el bot debe operar o no.

Cada uno escribe el suyo y lee el del otro.

---

## 9. Diagnóstico manual

```bash
# ¿Está corriendo el servicio?
sudo systemctl status health-check

# ¿Qué está viendo?
sudo journalctl -u health-check -n 30 --no-pager

# ¿Está el container arriba?
docker ps --format "{{.Names}}\t{{.Status}}"

# ¿Responde el puerto?
timeout 5 bash -c "cat < /dev/null > /dev/tcp/127.0.0.1/4001" && echo OK || echo FALLA

# Estado guardado
cat ~/ib-bot/trading-bot/state/connection_status.json
```

---

## 10. Problemas comunes

| Síntoma | Causa | Solución |
|---|---|---|
| No llega ninguna alerta | El servicio no corre | `sudo systemctl start health-check` |
| `No se encontró el comando 'docker'` | El usuario del servicio no tiene docker en el PATH | Verifica que `trader` está en el grupo `docker` |
| Container `Up` pero puerto sin responder | IBGateway colgado por dentro | `docker restart ib-docker-ib-gateway-1`, luego login por VNC |
| `El container no aparece en docker ps` | Nombre distinto al configurado | Corrige `general.docker_container_name` en `config.yaml` |
| Alertas de desconexión constantes | El container se reinicia en bucle | `docker logs ib-docker-ib-gateway-1` |

---

Ver también: [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md) ·
[ARCHITECTURE.md](ARCHITECTURE.md)
