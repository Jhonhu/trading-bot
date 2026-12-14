#!/usr/bin/env bash
#
# Instala los DOS servicios systemd del proyecto.
#
#   trading-bot.service   → src/main.py       (analiza, recomienda, ejecuta)
#   health-check.service  → health_check.py   (vigila la conexión con IBGateway)
#
# Son procesos independientes a propósito: si uno cae, el otro sigue. Y cada
# uno escribe su propio archivo de estado, para que no compitan por el mismo.
#
# Uso:  sudo ./scripts/setup_systemd_services.sh
#
set -euo pipefail

# ---------------------------------------------------------------------------
# Comprobaciones previas
# ---------------------------------------------------------------------------
if [[ $EUID -ne 0 ]]; then
    echo "ERROR: este script necesita root para escribir en /etc/systemd/system."
    echo "Ejecuta:  sudo $0"
    exit 1
fi

DIRECTORIO_PROYECTO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
USUARIO="${SUDO_USER:-trader}"
VENV="${VENV_PATH:-$(eval echo "~${USUARIO}")/ib-bot/venv}"
PYTHON="${VENV}/bin/python"

echo "═══════════════════════════════════════════════════════════════"
echo "  Instalación de servicios systemd"
echo "═══════════════════════════════════════════════════════════════"
echo "  Proyecto : ${DIRECTORIO_PROYECTO}"
echo "  Usuario  : ${USUARIO}"
echo "  Python   : ${PYTHON}"
echo

if [[ ! -x "${PYTHON}" ]]; then
    echo "ERROR: no se encontró el intérprete de Python en ${PYTHON}"
    echo "Crea el venv primero, o pasa la ruta con:"
    echo "  sudo VENV_PATH=/ruta/al/venv $0"
    exit 1
fi

if [[ ! -f "${DIRECTORIO_PROYECTO}/.env" ]]; then
    echo "ERROR: falta ${DIRECTORIO_PROYECTO}/.env"
    echo "Cópialo desde .env.example y rellénalo antes de instalar los servicios."
    exit 1
fi

# El .env contiene secretos: debe ser legible solo por su dueño.
PERMISOS_ENV="$(stat -c "%a" "${DIRECTORIO_PROYECTO}/.env")"
if [[ "${PERMISOS_ENV}" != "600" ]]; then
    echo "AVISO: .env tiene permisos ${PERMISOS_ENV}. Se corrigen a 600."
    chmod 600 "${DIRECTORIO_PROYECTO}/.env"
fi

# Validar la configuración ANTES de instalar nada. Un bot mal configurado que
# arranca es peor que un bot que no arranca.
echo "Validando la configuración..."
if ! sudo -u "${USUARIO}" "${PYTHON}" -c "
import sys
sys.path.insert(0, '${DIRECTORIO_PROYECTO}')
from src.config import load_config
c = load_config()
print(f'  OK — modo: {c.trading_mode}, símbolos: {\", \".join(c.simbolos_habilitados())}')
"; then
    echo
    echo "ERROR: la configuración no es válida. Corrígela antes de instalar."
    exit 1
fi
echo

# ---------------------------------------------------------------------------
# trading-bot.service
# ---------------------------------------------------------------------------
echo "Escribiendo /etc/systemd/system/trading-bot.service ..."
cat > /etc/systemd/system/trading-bot.service <<EOF
[Unit]
Description=Bot de swing trading NVDA + TTWO
Documentation=file://${DIRECTORIO_PROYECTO}/docs/README.md
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
User=${USUARIO}
WorkingDirectory=${DIRECTORIO_PROYECTO}
EnvironmentFile=${DIRECTORIO_PROYECTO}/.env
ExecStart=${PYTHON} -m src.main

# Restart=always: el bot debe volver solo tras un crash. Al arrancar revalida
# la cuenta, así que un reinicio nunca lo deja operando a ciegas.
Restart=always
RestartSec=30

# Espera generosa al detener: el bot cierra la conexión con IB de forma
# ordenada y avisa por Telegram antes de terminar.
KillSignal=SIGTERM
TimeoutStopSec=60

StandardOutput=journal
StandardError=journal
SyslogIdentifier=trading-bot

# Endurecimiento básico
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=read-only
ReadWritePaths=${DIRECTORIO_PROYECTO}/state ${DIRECTORIO_PROYECTO}/logs

[Install]
WantedBy=multi-user.target
EOF

# ---------------------------------------------------------------------------
# health-check.service
# ---------------------------------------------------------------------------
echo "Escribiendo /etc/systemd/system/health-check.service ..."
cat > /etc/systemd/system/health-check.service <<EOF
[Unit]
Description=Vigilancia de la conexión con IBGateway
Documentation=file://${DIRECTORIO_PROYECTO}/docs/HEALTH_CHECK_GUIDE.md
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
User=${USUARIO}
WorkingDirectory=${DIRECTORIO_PROYECTO}
EnvironmentFile=${DIRECTORIO_PROYECTO}/.env
ExecStart=${PYTHON} health_check.py

Restart=always
RestartSec=30

KillSignal=SIGTERM
TimeoutStopSec=20

StandardOutput=journal
StandardError=journal
SyslogIdentifier=health-check

NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=read-only
ReadWritePaths=${DIRECTORIO_PROYECTO}/state ${DIRECTORIO_PROYECTO}/logs

[Install]
WantedBy=multi-user.target
EOF

# ---------------------------------------------------------------------------
# Directorios de trabajo
# ---------------------------------------------------------------------------
mkdir -p "${DIRECTORIO_PROYECTO}/state" "${DIRECTORIO_PROYECTO}/logs"
chown -R "${USUARIO}:${USUARIO}" "${DIRECTORIO_PROYECTO}/state" "${DIRECTORIO_PROYECTO}/logs"

# ---------------------------------------------------------------------------
# Activar
# ---------------------------------------------------------------------------
systemctl daemon-reload
systemctl enable trading-bot.service health-check.service

echo
echo "═══════════════════════════════════════════════════════════════"
echo "  Servicios instalados y habilitados"
echo "═══════════════════════════════════════════════════════════════"
echo
echo "Arrancar:"
echo "  sudo systemctl start health-check"
echo "  sudo systemctl start trading-bot"
echo
echo "Comprobar:"
echo "  ${DIRECTORIO_PROYECTO}/scripts/check_status.sh"
echo
echo "Logs en vivo:"
echo "  sudo journalctl -u trading-bot -f"
echo
echo "IMPORTANTE: el bot valida la cuenta al arrancar. Si TRADING_MODE y la"
echo "cuenta logueada en IBGateway no coinciden, SE REHUSARÁ A ARRANCAR y te"
echo "avisará por Telegram. Ese comportamiento es correcto."
echo
