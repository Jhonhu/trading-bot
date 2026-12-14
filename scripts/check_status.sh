#!/usr/bin/env bash
#
# Diagnóstico completo del sistema en un solo comando.
#
# Revisa, en este orden: servicios systemd, container de IBGateway, puerto de
# la API, archivos de estado y errores recientes.
#
# Uso:  ./scripts/check_status.sh
#
set -uo pipefail   # sin -e: queremos ver TODOS los fallos, no parar en el primero

DIRECTORIO_PROYECTO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${DIRECTORIO_PROYECTO}"

VERDE='\033[0;32m'; ROJO='\033[0;31m'; AMARILLO='\033[1;33m'; NEUTRO='\033[0m'

ok()    { echo -e "  ${VERDE}✓${NEUTRO} $1"; }
fallo() { echo -e "  ${ROJO}✗${NEUTRO} $1"; }
aviso() { echo -e "  ${AMARILLO}!${NEUTRO} $1"; }

titulo() {
    echo
    echo "═══════════════════════════════════════════════════════════════"
    echo "  $1"
    echo "═══════════════════════════════════════════════════════════════"
}

# ---------------------------------------------------------------------------
titulo "1. Servicios systemd"
# ---------------------------------------------------------------------------
for servicio in trading-bot health-check; do
    if ! systemctl list-unit-files "${servicio}.service" &>/dev/null; then
        fallo "${servicio}: no instalado (corre setup_systemd_services.sh)"
        continue
    fi

    estado="$(systemctl is-active "${servicio}" 2>/dev/null || true)"
    if [[ "${estado}" == "active" ]]; then
        desde="$(systemctl show "${servicio}" -p ActiveEnterTimestamp --value 2>/dev/null)"
        ok "${servicio}: activo desde ${desde}"
    else
        fallo "${servicio}: ${estado}"
        echo "      sudo journalctl -u ${servicio} -n 30 --no-pager"
    fi
done

# ---------------------------------------------------------------------------
titulo "2. IBGateway (Docker)"
# ---------------------------------------------------------------------------
CONTAINER="$(grep -E '^\s*docker_container_name:' config.yaml 2>/dev/null \
    | head -1 | sed -E 's/.*:\s*"?([^"#]+)"?.*/\1/' | xargs || echo "ib-docker-ib-gateway-1")"

echo "  Container configurado: ${CONTAINER}"

if ! command -v docker &>/dev/null; then
    fallo "docker no está en el PATH"
else
    ESTADO_CONTAINER="$(docker ps --filter "name=^${CONTAINER}$" --format '{{.Status}}' 2>/dev/null || true)"
    if [[ -z "${ESTADO_CONTAINER}" ]]; then
        fallo "El container no aparece en 'docker ps' (detenido o no existe)"
        echo "      docker ps -a --filter name=${CONTAINER}"
    elif [[ "${ESTADO_CONTAINER}" == Up* ]]; then
        ok "Container: ${ESTADO_CONTAINER}"
    else
        fallo "Container en estado '${ESTADO_CONTAINER}', no 'Up'"
    fi
fi

# ---------------------------------------------------------------------------
titulo "3. Puerto 4001 (API de IB)"
# ---------------------------------------------------------------------------
if timeout 5 bash -c "cat < /dev/null > /dev/tcp/127.0.0.1/4001" 2>/dev/null; then
    ok "El puerto 4001 acepta conexiones TCP"
else
    fallo "El puerto 4001 no responde"
    echo "      El container puede estar 'Up' con IBGateway colgado por dentro."
    echo "      Conéctate por VNC (puerto 5900) y verifica la sesión."
fi

# ---------------------------------------------------------------------------
titulo "4. Configuración"
# ---------------------------------------------------------------------------
if [[ ! -f .env ]]; then
    fallo "No existe el archivo .env"
else
    PERMISOS="$(stat -c "%a" .env)"
    if [[ "${PERMISOS}" == "600" ]]; then
        ok ".env con permisos correctos (600)"
    else
        aviso ".env con permisos ${PERMISOS} — debería ser 600 (chmod 600 .env)"
    fi

    MODO="$(grep -E '^TRADING_MODE=' .env | cut -d= -f2 | xargs || echo "?")"
    if [[ "${MODO}" == "live" ]]; then
        aviso "TRADING_MODE=live — OPERANDO CON DINERO REAL"
    else
        ok "TRADING_MODE=${MODO}"
    fi
fi

# ---------------------------------------------------------------------------
titulo "5. Estado de conexión (health-check.service)"
# ---------------------------------------------------------------------------
if [[ -f state/connection_status.json ]]; then
    python3 - <<'PY' 2>/dev/null || echo "  (no se pudo leer el archivo)"
import json, pathlib
d = json.loads(pathlib.Path("state/connection_status.json").read_text(encoding="utf-8"))
print(f"  Conectado          : {'sí' if d.get('conectado') else 'NO'}")
print(f"  Docker OK          : {'sí' if d.get('docker_ok') else 'NO'}")
print(f"  Socket OK          : {'sí' if d.get('socket_ok') else 'NO'}")
print(f"  Última verificación: {d.get('ultima_verificacion_utc') or 'nunca'}")
if d.get("desconectado_desde_utc"):
    print(f"  Desconectado desde : {d['desconectado_desde_utc']}")
    print(f"  Último motivo      : {d.get('ultimo_motivo', '')[:100]}")
print(f"  Desconexiones      : {len(d.get('historial', []))} registradas")
PY
else
    aviso "No existe state/connection_status.json — ¿corre health-check.service?"
fi

# ---------------------------------------------------------------------------
titulo "6. Estado de trading (trading-bot.service)"
# ---------------------------------------------------------------------------
if [[ -f state/trading_state.json ]]; then
    python3 - <<'PY' 2>/dev/null || echo "  (no se pudo leer el archivo)"
import json, pathlib
d = json.loads(pathlib.Path("state/trading_state.json").read_text(encoding="utf-8"))
pausa = d.get("pausa", {})
estado = pausa.get("estado", "activo")

if estado == "activo":
    print("  Pausa              : ninguna (operación normal)")
else:
    print(f"  Pausa              : {estado}")
    print(f"  Origen             : {pausa.get('origen', '?')}")
    print(f"  Desde              : {pausa.get('desde_utc', '?')}")
    print(f"  Motivo             : {pausa.get('motivo', '')[:140]}")

pendientes = d.get("recomendaciones_pendientes", {})
print(f"  Recomendaciones    : {len(pendientes)} pendiente(s)")
for simbolo, rec in pendientes.items():
    print(f"      {simbolo}: {rec.get('accion')} ({rec.get('tipo')}), válida hasta {rec.get('valida_hasta_utc')}")

manuales = d.get("posiciones_manuales", {})
if manuales:
    print(f"  Posiciones manuales: {', '.join(manuales)}")
PY
else
    aviso "No existe state/trading_state.json — ¿arrancó alguna vez el bot?"
fi

# ---------------------------------------------------------------------------
titulo "7. Gasto de Claude API"
# ---------------------------------------------------------------------------
if [[ -f state/claude_api_spend.json ]]; then
    python3 - <<'PY' 2>/dev/null || echo "  (no se pudo leer el archivo)"
import json, pathlib
d = json.loads(pathlib.Path("state/claude_api_spend.json").read_text(encoding="utf-8"))
print(f"  Mes                : {d.get('mes', '?')}")
print(f"  Gastado            : ${float(d.get('gastado_usd', 0)):.2f}")
print(f"  Llamadas           : {d.get('llamadas', 0)}")
if d.get("pico_patrimonio"):
    print(f"  Pico de patrimonio : ${float(d['pico_patrimonio']):,.2f}")
PY
else
    echo "  Sin registro de gasto todavía"
fi

# ---------------------------------------------------------------------------
titulo "8. Errores recientes"
# ---------------------------------------------------------------------------
if [[ -f logs/errores.log ]]; then
    NUM_ERRORES="$(wc -l < logs/errores.log)"
    if [[ "${NUM_ERRORES}" -eq 0 ]]; then
        ok "Sin errores registrados"
    else
        aviso "${NUM_ERRORES} línea(s) en logs/errores.log. Últimas 5:"
        tail -5 logs/errores.log | sed 's/^/      /'
    fi
else
    ok "Sin archivo de errores (todavía no hubo ninguno)"
fi

echo
echo "═══════════════════════════════════════════════════════════════"
echo "  Comandos útiles"
echo "═══════════════════════════════════════════════════════════════"
echo "  sudo journalctl -u trading-bot -f          logs en vivo"
echo "  sudo journalctl -u trading-bot -p err -n 50   solo errores"
echo "  sudo systemctl restart trading-bot         reiniciar"
echo
echo "  Desde Telegram: /status  /health_check  /reporte"
echo
