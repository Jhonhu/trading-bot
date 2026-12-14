# Guía de Despliegue

Cómo instalar y poner en marcha el bot en el droplet de DigitalOcean.

**Infraestructura asumida** (ya existente):

- Droplet Ubuntu 24.04 — IP `<IP_SERVIDOR>`, usuario `trader`
- Python 3.12 con venv en `~/ib-bot/venv`
- IBGateway **10.45.1** en Docker, container `ib-docker-ib-gateway-1`, imagen
  `ghcr.io/gnzsnz/ib-gateway:stable`. Decía **10.48** hasta el 13/10/2026 y era
  falso: IB lo dice en cada reconexión con `error 2172` —*"the version of the
  application you are running, 1045.1"*—, y esa es la fuente, no nosotros.
  **Se desoporta el 15/12/2026**; plan en `ACTUALIZACION_IBGATEWAY_15DIC.md`.
  Ojo: la etiqueta `:stable` ya apunta a 10.50.1f, pero el container corre la
  imagen del último `pull`, no la que la etiqueta señale hoy.
- Puerto 4001 (API) y 5900 (VNC)
- Docker con `restart: unless-stopped`

---

## 1. Instalación inicial

### 1.1 Conectarse

```bash
ssh usuario@<IP_SERVIDOR>
```

### 1.2 Colocar el código

```bash
cd ~/ib-bot
git clone <tu-repositorio> trading-bot
cd trading-bot
```

Si no usas git, sube la carpeta con `scp` desde tu máquina:

```bash
scp -r trading-bot usuario@<IP_SERVIDOR>:~/ib-bot/
```

### 1.3 Instalar dependencias

```bash
source ~/ib-bot/venv/bin/activate
pip install --upgrade pip
pip install -r ~/ib-bot/trading-bot/requirements.txt
```

Verifica que quedaron las versiones exactas del archivo:

```bash
pip freeze | grep -E "ib-insync|anthropic|pandas|PyYAML"
```

### 1.4 Configurar el `.env`

```bash
cd ~/ib-bot/trading-bot
cp .env.example .env
nano .env
```

Rellena **todos** los valores. Los críticos:

| Variable | De dónde sale |
|---|---|
| `TRADING_MODE` | `paper` al principio. **Siempre.** |
| `IB_PAPER_ACCOUNT` | Número de cuenta paper (empieza por `DU`) |
| `ANTHROPIC_API_KEY` | console.anthropic.com |
| `FINNHUB_API_KEY` | finnhub.io (plan gratuito basta) |
| `TELEGRAM_BOT_TOKEN` | @BotFather en Telegram |
| `TELEGRAM_CHAT_ID` | @userinfobot en Telegram |

Protege el archivo:

```bash
chmod 600 .env
```

Verifica que `.env` está en `.gitignore`:

```bash
grep -q "^\.env$" .gitignore && echo "protegido" || echo "⚠️ AÑÁDELO"
```

### 1.5 Verificar la configuración antes de arrancar

```bash
cd ~/ib-bot/trading-bot
source ~/ib-bot/venv/bin/activate
python -c "from src.config import load_config; c = load_config(); print(f'OK — modo: {c.trading_mode}, símbolos: {c.simbolos_habilitados()}')"
```

Si algo falta o es incoherente, el comando falla con un mensaje explicando qué.
**Ese es el comportamiento correcto**: un bot mal configurado es peor que un bot
apagado.

### 1.6 Correr los tests

```bash
pytest tests/ -v
```

No despliegues con tests en rojo. Los de `test_order_executor.py` y
`test_account_validation.py` cubren los escenarios donde un fallo cuesta dinero.

---

## 2. Verificar IBGateway

### 2.1 ¿Está corriendo el container?

```bash
docker ps --format "{{.Names}}\t{{.Status}}"
```

Debe aparecer `ib-docker-ib-gateway-1` con estado `Up`.

> Si el nombre es distinto en tu máquina, **actualízalo en `config.yaml`**
> (`general.docker_container_name`). Está declarado en un solo sitio.

### 2.2 ¿Responde el puerto 4001?

```bash
timeout 5 bash -c "cat < /dev/null > /dev/tcp/127.0.0.1/4001" && echo "OK" || echo "NO RESPONDE"
```

### 2.3 ¿Está logueada la sesión?

Conéctate por VNC al puerto 5900 y comprueba que IBGateway diga `Connected` y
que la cuenta mostrada sea la correcta.

> El login requiere interfaz gráfica y 2FA. **No se puede automatizar** — es una
> medida de seguridad de Interactive Brokers, no una limitación del bot.

---

## 3. Instalar los servicios systemd

```bash
cd ~/ib-bot/trading-bot
chmod +x scripts/*.sh
sudo ./scripts/setup_systemd_services.sh
```

Instala **dos** servicios independientes:

| Servicio | Ejecuta | Función |
|---|---|---|
| `trading-bot.service` | `src/main.py` | Analiza, recomienda y opera |
| `health-check.service` | `health_check.py` | Vigila la conexión con IBGateway |

Son procesos separados a propósito: si uno falla, el otro sigue. Y cada uno
escribe su propio archivo de estado, para que no compitan por el mismo archivo.

### Arrancar

```bash
sudo systemctl start health-check
sudo systemctl start trading-bot
```

### Comprobar

```bash
./scripts/check_status.sh
```

O a mano:

```bash
sudo systemctl status trading-bot health-check
sudo journalctl -u trading-bot -n 50 --no-pager
```

---

## 4. Primera verificación desde Telegram

Escríbele a tu bot:

```
/ayuda
/health_check
/status
```

Si `/health_check` responde con la conexión OK y sin pausas activas, el
despliegue está completo.

Si no responde nada, revisa:

```bash
sudo journalctl -u trading-bot -n 100 | grep -i telegram
```

Un `INTENTO NO AUTORIZADO` en el log significa que tu `TELEGRAM_CHAT_ID` no
coincide con el chat desde el que escribes.

---

## 5. Operación diaria

### Comandos útiles

```bash
# Estado de ambos servicios
./scripts/check_status.sh

# Logs en vivo
sudo journalctl -u trading-bot -f

# Solo errores
sudo journalctl -u trading-bot -p err -n 50

# Reiniciar tras un cambio de código
sudo systemctl restart trading-bot
```

### Qué esperar cada semana

| Cuándo (hora NY) | Qué pasa |
|---|---|
| Viernes 15:00 | Pre-análisis. Puede llegar una recomendación. |
| Viernes 15:58 | Cancelación de remanentes de entrada. |
| Domingo 15:00-17:00 | IBGateway se desconecta. **Es normal.** Reconecta por VNC. |
| Domingo 18:00 | Reporte semanal de desempeño y auditoría de cumplimiento. |
| Lunes 08:20 | Pre-market. Puede llegar una recomendación. |
| Mercado abierto, cada 30 min | Monitoreo de posiciones abiertas. |

---

## 6. Actualizar el código

```bash
sudo systemctl stop trading-bot
cd ~/ib-bot/trading-bot
git pull
source ~/ib-bot/venv/bin/activate
pip install -r requirements.txt
pytest tests/ -q
sudo systemctl start trading-bot
```

> Detener el bot **no** desprotege tus posiciones: las órdenes GTC con vínculo
> OCA siguen vivas en IB. Ver
> [ORDER_MANAGEMENT_GUIDE.md](ORDER_MANAGEMENT_GUIDE.md), sección 6.

---

## 7. Transición de Paper a Live

⚠️ **A partir de aquí se opera con dinero real.** No hagas este paso hasta haber
completado el periodo de prueba en paper y revisado
[SAFETY_CHECKLIST.md](SAFETY_CHECKLIST.md).

Sigue el checklist **en este orden exacto**:

### 1. Detener el bot

```bash
sudo systemctl stop trading-bot
```

### 2. Cambiar `TRADING_MODE=live` en `docker-compose.yml`

Es el archivo del container de IBGateway, **no** el `.env` del bot. Usa las
credenciales de `IB_LIVE_USERNAME`.

```bash
cd ~/ib-docker    # o donde tengas el docker-compose.yml
nano docker-compose.yml
```

### 3. Aplicar el cambio

```bash
docker compose down && docker compose up -d
```

### 4. Reconectar manualmente vía VNC

Conéctate al puerto 5900. Haz login con las credenciales **live** y completa el
2FA.

### 5. Verificar en VNC

Comprueba que el estado diga `Connected` **y que la cuenta mostrada sea la
cuenta LIVE correcta**. Anota el número.

### 6. Cambiar `TRADING_MODE=live` en el `.env` del bot

```bash
nano ~/ib-bot/trading-bot/.env
```

Cambia `TRADING_MODE=paper` por `TRADING_MODE=live`, y asegúrate de que
`IB_LIVE_ACCOUNT` tiene el número que anotaste en el paso 5.

### 7. Reiniciar el bot

```bash
sudo systemctl start trading-bot
```

### 8. El bot valida la cuenta automáticamente

Al arrancar, compara la cuenta realmente conectada en IBGateway contra la
esperada según `TRADING_MODE`.

- **Si coinciden**: arranca y te avisa por Telegram.
- **Si NO coinciden**: **se rehúsa a arrancar**, termina el proceso y te manda
  una alerta crítica explicando qué revisar.

Esta misma validación se repite **en cada reconexión futura**, sin necesidad de
reiniciar el servicio. Si algún domingo te logueas por error en la cuenta
equivocada, el bot entra en `pausado_por_discrepancia_cuenta` y te avisa.

### 9. Verificar desde Telegram antes de operar

```
/health_check
/status
```

Confirma que el modo es `live`, que la cuenta es la correcta y que no hay
pausas activas.

---

> ⚠️ **Advertencia**: aunque el paso 8 da una red de seguridad automática, sigue
> siendo mala práctica cambiar solo uno de los dos archivos
> (`docker-compose.yml` o `.env`) sin el otro. La validación te avisa del
> problema; no te lo arregla.

### Para volver a paper

El mismo procedimiento a la inversa: `TRADING_MODE=paper` en ambos archivos,
`docker compose down && up -d`, login por VNC con las credenciales paper,
reiniciar el bot.

---

## 8. Problemas comunes

| Síntoma | Causa probable | Solución |
|---|---|---|
| El bot no arranca, error de configuración | Falta una variable en `.env` | El mensaje dice cuál. Revisa `.env.example`. |
| `El bot SE REHÚSA A ARRANCAR — discrepancia de cuenta` | `TRADING_MODE` y la cuenta logueada no coinciden | Pasos 5-6 de la transición |
| No llegan mensajes de Telegram | Token o chat_id incorrectos | `journalctl -u trading-bot \| grep -i telegram` |
| `/execute` responde "expirada" | Pasaron más de 2 horas | `/reanalizar NVDA` |
| Desconexión de IBGateway el domingo | Comportamiento normal de IB | Reconectar por VNC |
| Desconexión entre semana | Inesperado | Revisa `docker ps` y los logs del container |
| `pausado_por_discrepancia_cuenta` | Login en la cuenta equivocada | Corregir por VNC, luego `/reanudar` |

---

Ver también: [SAFETY_CHECKLIST.md](SAFETY_CHECKLIST.md) ·
[HEALTH_CHECK_GUIDE.md](HEALTH_CHECK_GUIDE.md)
