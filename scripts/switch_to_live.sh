#!/usr/bin/env bash
#
# GUÍA INTERACTIVA para pasar de paper trading a live.
#
# ⚠️ ESTE SCRIPT NO EJECUTA EL CAMBIO. Es deliberado.
#
# Pasar a dinero real exige pasos manuales que no se pueden ni se deben
# automatizar: editar docker-compose.yml, hacer login por VNC con 2FA, y
# verificar con tus propios ojos que la cuenta conectada es la correcta.
#
# Lo que este script SÍ hace: verificar el estado actual, mostrarte el
# checklist paso a paso, y comprobar al final que todo quedó coherente.
#
# Uso:  ./scripts/switch_to_live.sh
#
set -uo pipefail

DIRECTORIO_PROYECTO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${DIRECTORIO_PROYECTO}"

VERDE='\033[0;32m'; ROJO='\033[0;31m'; AMARILLO='\033[1;33m'; NEUTRO='\033[0m'
ok()    { echo -e "  ${VERDE}✓${NEUTRO} $1"; }
fallo() { echo -e "  ${ROJO}✗${NEUTRO} $1"; }
aviso() { echo -e "  ${AMARILLO}!${NEUTRO} $1"; }
pausa() { echo; read -rp "  Pulsa ENTER cuando lo hayas completado... "; echo; }

cat <<'BANNER'

╔═══════════════════════════════════════════════════════════════╗
║                                                               ║
║        ⚠️   TRANSICIÓN DE PAPER TRADING A LIVE   ⚠️            ║
║                                                               ║
║   A partir de aquí se opera con DINERO REAL.                  ║
║                                                               ║
║   Este script NO ejecuta el cambio: te guía y verifica.       ║
║                                                               ║
╚═══════════════════════════════════════════════════════════════╝

BANNER

# ---------------------------------------------------------------------------
echo "═══════════════════════════════════════════════════════════════"
echo "  ESTADO ACTUAL"
echo "═══════════════════════════════════════════════════════════════"
# ---------------------------------------------------------------------------

MODO_ACTUAL="$(grep -E '^TRADING_MODE=' .env 2>/dev/null | cut -d= -f2 | xargs || echo "?")"
echo "  TRADING_MODE en .env : ${MODO_ACTUAL}"

if [[ "${MODO_ACTUAL}" == "live" ]]; then
    aviso "Ya estás en modo live. Si querías volver a paper, invierte los pasos."
fi

CUENTA_LIVE="$(grep -E '^IB_LIVE_ACCOUNT=' .env 2>/dev/null | cut -d= -f2 | xargs || echo "")"
if [[ -z "${CUENTA_LIVE}" ]]; then
    fallo "IB_LIVE_ACCOUNT está VACÍA en .env"
    echo
    echo "  Sin número de cuenta live, el bot no puede validar que IBGateway"
    echo "  esté conectado a la cuenta correcta — y esa validación es justo lo"
    echo "  que impide operar por accidente en la cuenta equivocada."
    echo
    echo "  Rellena IB_LIVE_ACCOUNT en .env antes de continuar."
    exit 1
fi
ok "IB_LIVE_ACCOUNT configurada"

USUARIO_LIVE="$(grep -E '^IB_LIVE_USERNAME=' .env 2>/dev/null | cut -d= -f2 | xargs || echo "")"
[[ -n "${USUARIO_LIVE}" ]] && ok "IB_LIVE_USERNAME configurado" \
    || aviso "IB_LIVE_USERNAME está vacío (lo necesitarás para el login por VNC)"

# ---------------------------------------------------------------------------
echo
echo "═══════════════════════════════════════════════════════════════"
echo "  REQUISITOS PREVIOS"
echo "═══════════════════════════════════════════════════════════════"
echo
echo "  Antes de continuar, confirma que:"
echo
echo "    [ ] Llevas al menos 30 días operando en paper"
echo "    [ ] /reporte muestra un win rate razonable"
echo "    [ ] /reporte cumplimiento NO muestra hallazgos críticos"
echo "    [ ] Verificaste MANUALMENTE el vínculo OCA en paper:"
echo "        al ejecutarse una protección, la otra desapareció de IB"
echo "    [ ] Completaste docs/SAFETY_CHECKLIST.md"
echo "    [ ] Entiendes que auto_close_position_if_protection_fails=true"
echo "        puede cerrar una posición buena por un error transitorio"
echo "    [ ] Sabes reconectar por VNC sin ayuda"
echo
read -rp "  ¿Completaste TODO lo anterior? (escribe 'si, completado'): " CONFIRMACION

if [[ "${CONFIRMACION}" != "si, completado" ]]; then
    echo
    echo "  Cancelado. Vuelve cuando hayas completado los requisitos."
    echo "  Ver: docs/SAFETY_CHECKLIST.md"
    exit 0
fi

# ---------------------------------------------------------------------------
echo
echo "═══════════════════════════════════════════════════════════════"
echo "  CHECKLIST — sigue los pasos EN ESTE ORDEN"
echo "═══════════════════════════════════════════════════════════════"
# ---------------------------------------------------------------------------

echo
echo "  PASO 1 — Detener el bot"
echo "  ─────────────────────────────────────────────────────────────"
echo "    sudo systemctl stop trading-bot"
echo
echo "    Tus posiciones abiertas NO quedan desprotegidas: las órdenes GTC"
echo "    con vínculo OCA siguen vivas en los servidores de IB."
pausa

echo "  PASO 2 — Cambiar TRADING_MODE=live en docker-compose.yml"
echo "  ─────────────────────────────────────────────────────────────"
echo "    Es el archivo del container de IBGateway, NO el .env del bot."
echo "    Usa las credenciales de IB_LIVE_USERNAME."
echo
echo "    cd ~/ib-docker && nano docker-compose.yml"
pausa

echo "  PASO 3 — Aplicar el cambio"
echo "  ─────────────────────────────────────────────────────────────"
echo "    docker compose down && docker compose up -d"
pausa

echo "  PASO 4 — Reconectar manualmente por VNC"
echo "  ─────────────────────────────────────────────────────────────"
echo "    Conéctate al puerto 5900 y haz login con las credenciales LIVE."
echo "    Completa el 2FA."
echo
echo "    Esto NO se puede automatizar: es una medida de seguridad de IB."
pausa

echo "  PASO 5 — Verificar en VNC"
echo "  ─────────────────────────────────────────────────────────────"
echo "    Comprueba que IBGateway dice 'Connected' y ANOTA el número de"
echo "    cuenta que muestra."
echo
read -rp "  Escribe el número de cuenta que ves en IBGateway: " CUENTA_VISTA

if [[ "${CUENTA_VISTA}" != "${CUENTA_LIVE}" ]]; then
    echo
    fallo "NO COINCIDE con IB_LIVE_ACCOUNT del .env"
    echo
    echo "      En IBGateway ves : ${CUENTA_VISTA}"
    echo "      En .env tienes   : ${CUENTA_LIVE}"
    echo
    echo "  Corrige uno de los dos antes de continuar. Si arrancas el bot así,"
    echo "  se rehusará a iniciar (que es el comportamiento correcto), pero es"
    echo "  mejor no llegar a ese punto."
    exit 1
fi
ok "La cuenta coincide con IB_LIVE_ACCOUNT"

echo
echo "  PASO 6 — Cambiar TRADING_MODE=live en el .env del bot"
echo "  ─────────────────────────────────────────────────────────────"
echo "    nano ${DIRECTORIO_PROYECTO}/.env"
echo
echo "    Cambia:  TRADING_MODE=paper"
echo "    Por:     TRADING_MODE=live"
pausa

MODO_NUEVO="$(grep -E '^TRADING_MODE=' .env | cut -d= -f2 | xargs)"
if [[ "${MODO_NUEVO}" != "live" ]]; then
    fallo "TRADING_MODE sigue en '${MODO_NUEVO}'. Cámbialo a 'live' y vuelve a ejecutar."
    exit 1
fi
ok "TRADING_MODE=live en .env"

echo
echo "  PASO 7 — Reiniciar el bot"
echo "  ─────────────────────────────────────────────────────────────"
echo "    sudo systemctl start trading-bot"
pausa

echo "  PASO 8 — Validación automática de cuenta"
echo "  ─────────────────────────────────────────────────────────────"
echo "    El bot compara la cuenta conectada contra la esperada."
echo
echo "      · Si coinciden  → arranca y te avisa por Telegram"
echo "      · Si NO         → SE REHÚSA A ARRANCAR y manda alerta crítica"
echo
echo "    Esta validación se repite en CADA RECONEXIÓN futura, sin necesidad"
echo "    de reiniciar el servicio. Si algún domingo te logueas por error en"
echo "    otra cuenta, el bot entra en 'pausado_por_discrepancia_cuenta'."
echo
echo "    Comprobando estado del servicio..."
sleep 2

if [[ "$(systemctl is-active trading-bot 2>/dev/null)" == "active" ]]; then
    ok "trading-bot está activo"
else
    fallo "trading-bot NO está activo"
    echo
    echo "      Revisa el motivo:"
    echo "      sudo journalctl -u trading-bot -n 40 --no-pager"
    echo
    echo "      Si dice 'discrepancia de cuenta', vuelve a los pasos 5-6."
    exit 1
fi

echo
echo "  PASO 9 — Verificar desde Telegram"
echo "  ─────────────────────────────────────────────────────────────"
echo "    /health_check    conexión y estado de pausa"
echo "    /status          posiciones, P&L y modo activo"
echo
echo "    Confirma que el modo es 'live' y que no hay pausas activas."
pausa

# ---------------------------------------------------------------------------
cat <<'FINAL'

╔═══════════════════════════════════════════════════════════════╗
║                                                               ║
║            TRANSICIÓN A LIVE COMPLETADA                       ║
║                                                               ║
║   A partir de ahora se opera con dinero real.                 ║
║                                                               ║
║   Recomendaciones para los primeros días:                     ║
║                                                               ║
║   · Revisa /status al menos dos veces al día                  ║
║   · No apruebes ninguna recomendación que no entiendas        ║
║   · Ten /pausar a mano                                        ║
║   · Empieza con el capital que estarías tranquilo perdiendo   ║
║                                                               ║
╚═══════════════════════════════════════════════════════════════╝

  Para volver a paper: los mismos pasos, con TRADING_MODE=paper en
  AMBOS archivos (docker-compose.yml y .env).

  ⚠️  Cambiar solo uno de los dos deja el sistema incoherente. La
  validación automática te avisará, pero no te lo arreglará.

FINAL
