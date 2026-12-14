#!/usr/bin/env bash
#
# Despliegue e instalación del bot.
#
# Instala dependencias, valida la configuración, corre los tests y (si todo
# pasa) reinicia los servicios.
#
# Uso:
#   ./scripts/deploy.sh              # despliegue completo
#   ./scripts/deploy.sh --sin-tests  # salta los tests (NO recomendado)
#   ./scripts/deploy.sh --solo-verificar
#
set -euo pipefail

DIRECTORIO_PROYECTO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${DIRECTORIO_PROYECTO}"

VENV="${VENV_PATH:-${HOME}/ib-bot/venv}"
CORRER_TESTS=true
SOLO_VERIFICAR=false

for arg in "$@"; do
    case "${arg}" in
        --sin-tests)      CORRER_TESTS=false ;;
        --solo-verificar) SOLO_VERIFICAR=true ;;
        -h|--help)
            grep '^#' "$0" | head -12 | sed 's/^# \{0,1\}//'
            exit 0 ;;
        *) echo "Opción desconocida: ${arg}"; exit 1 ;;
    esac
done

VERDE='\033[0;32m'; ROJO='\033[0;31m'; AMARILLO='\033[1;33m'; NEUTRO='\033[0m'
paso()  { echo -e "\n${AMARILLO}▶ $1${NEUTRO}"; }
ok()    { echo -e "  ${VERDE}✓${NEUTRO} $1"; }
morir() { echo -e "  ${ROJO}✗ $1${NEUTRO}"; exit 1; }

echo "═══════════════════════════════════════════════════════════════"
echo "  Despliegue del bot de swing trading"
echo "  Proyecto: ${DIRECTORIO_PROYECTO}"
echo "═══════════════════════════════════════════════════════════════"

# ---------------------------------------------------------------------------
paso "1. Entorno virtual"
# ---------------------------------------------------------------------------
[[ -d "${VENV}" ]] || morir "No existe el venv en ${VENV}. Créalo con: python3 -m venv ${VENV}"
# shellcheck disable=SC1091
source "${VENV}/bin/activate"
ok "venv activo: $(python --version)"

# ---------------------------------------------------------------------------
paso "2. Dependencias"
# ---------------------------------------------------------------------------
if [[ "${SOLO_VERIFICAR}" == false ]]; then
    pip install --quiet --upgrade pip
    pip install --quiet -r requirements.txt
    ok "Dependencias instaladas desde requirements.txt"
else
    ok "(omitido: --solo-verificar)"
fi

# Todas las versiones deben estar fijadas con "==". Un rango permitiría que una
# actualización silenciosa cambiara el comportamiento de ejecución de órdenes.
if grep -E '^[a-zA-Z].*(>=|<=|~=|>|<)' requirements.txt | grep -v '==' | grep -q .; then
    morir "requirements.txt tiene versiones sin fijar. Todas deben usar '=='."
fi
ok "Todas las versiones están fijadas con '=='"

# ---------------------------------------------------------------------------
paso "3. Configuración"
# ---------------------------------------------------------------------------
[[ -f .env ]] || morir "Falta .env. Cópialo desde .env.example y rellénalo."

PERMISOS="$(stat -c "%a" .env)"
if [[ "${PERMISOS}" != "600" ]]; then
    chmod 600 .env
    ok ".env: permisos corregidos de ${PERMISOS} a 600"
else
    ok ".env con permisos correctos"
fi

grep -qE '^\.env$' .gitignore || morir ".env NO está en .gitignore. Añádelo antes de continuar."
ok ".env protegido en .gitignore"

# Validación completa: variables, zonas horarias, TIF, OCA, límites de riesgo.
python -c "
from src.config import load_config
c = load_config()
print(f'  ✓ Configuración válida — modo: {c.trading_mode}, símbolos: {\", \".join(c.simbolos_habilitados())}')
if c.is_live:
    print('  ⚠️  MODO LIVE: se operará con dinero real')
" || morir "La configuración no es válida. El mensaje de arriba dice qué falta."

# ---------------------------------------------------------------------------
paso "4. Tests"
# ---------------------------------------------------------------------------
if [[ "${CORRER_TESTS}" == true ]]; then
    if pytest tests/ -q --tb=short; then
        ok "Todos los tests pasan"
    else
        morir "Hay tests en rojo. NO se despliega con tests fallando."
    fi
else
    echo -e "  ${AMARILLO}!${NEUTRO} Tests omitidos (--sin-tests). No es buena idea en un sistema que maneja dinero."
fi

# ---------------------------------------------------------------------------
paso "5. IBGateway"
# ---------------------------------------------------------------------------
CONTAINER="$(grep -E '^\s*docker_container_name:' config.yaml \
    | head -1 | sed -E 's/.*:\s*"?([^"#]+)"?.*/\1/' | xargs)"

if docker ps --filter "name=^${CONTAINER}$" --format '{{.Status}}' 2>/dev/null | grep -q '^Up'; then
    ok "Container '${CONTAINER}' arriba"
else
    echo -e "  ${AMARILLO}!${NEUTRO} El container '${CONTAINER}' no está 'Up'."
    echo "      El bot arrancará pero no podrá operar hasta que lo esté."
fi

if timeout 5 bash -c "cat < /dev/null > /dev/tcp/127.0.0.1/4001" 2>/dev/null; then
    ok "Puerto 4001 responde"
else
    echo -e "  ${AMARILLO}!${NEUTRO} El puerto 4001 no responde. Revisa la sesión por VNC (5900)."
fi

# ---------------------------------------------------------------------------
paso "6. Directorios de trabajo"
# ---------------------------------------------------------------------------
mkdir -p state logs state/cache
ok "state/ y logs/ listos"

if [[ "${SOLO_VERIFICAR}" == true ]]; then
    echo -e "\n${VERDE}Verificación completa. No se reinició ningún servicio.${NEUTRO}\n"
    exit 0
fi

# ---------------------------------------------------------------------------
paso "7. Servicios"
# ---------------------------------------------------------------------------
if ! systemctl list-unit-files trading-bot.service &>/dev/null; then
    echo -e "  ${AMARILLO}!${NEUTRO} Los servicios no están instalados."
    echo "      Ejecuta:  sudo ./scripts/setup_systemd_services.sh"
    exit 0
fi

echo "  Reiniciando servicios..."
sudo systemctl restart health-check
sudo systemctl restart trading-bot
sleep 3

for servicio in trading-bot health-check; do
    if [[ "$(systemctl is-active "${servicio}")" == "active" ]]; then
        ok "${servicio} activo"
    else
        echo -e "  ${ROJO}✗ ${servicio} NO arrancó${NEUTRO}"
        sudo journalctl -u "${servicio}" -n 20 --no-pager
        exit 1
    fi
done

echo
echo "═══════════════════════════════════════════════════════════════"
echo -e "  ${VERDE}Despliegue completado${NEUTRO}"
echo "═══════════════════════════════════════════════════════════════"
echo
echo "  Verifica desde Telegram:  /health_check  y  /status"
echo "  Diagnóstico local:        ./scripts/check_status.sh"
echo "  Logs en vivo:             sudo journalctl -u trading-bot -f"
echo
echo "  NOTA: si TRADING_MODE y la cuenta logueada en IBGateway no coinciden,"
echo "  el bot se rehusará a arrancar y te avisará por Telegram."
echo
