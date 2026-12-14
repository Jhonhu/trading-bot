# Bot de Swing Trading — NVDA + TTWO

Bot de trading algorítmico con aprobación manual, gestión de riesgo
institucional y análisis asistido por Claude.

**Estado**: Fase 1 completa. En periodo de prueba en paper trading.

---

## Qué hace

Analiza NVDA y TTWO dos veces por semana, te manda una recomendación por
Telegram, y —si la apruebas— ejecuta la operación en Interactive Brokers con su
bracket de protección completo.

```
Viernes 15:00 NY  ──┐
                     ├──► Análisis ──► Telegram ──► /execute ──► Bracket en IB
Lunes 08:20 NY   ──┘                                              (entrada + stop + target)
```

**Lo que decides tú**: si se abre una posición.
**Lo que es automático**: todo lo que protege el capital.

---

## Empezar aquí

| Si quieres... | Lee |
|---|---|
| Instalarlo en el droplet | [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md) |
| Entender cómo decide | [TRADING_LOGIC_GUIDE.md](TRADING_LOGIC_GUIDE.md) |
| Entender el flujo de aprobación | [APPROVAL_FLOW_GUIDE.md](APPROVAL_FLOW_GUIDE.md) |
| Entender cómo protege el capital | [ORDER_MANAGEMENT_GUIDE.md](ORDER_MANAGEMENT_GUIDE.md) |
| Verificar antes de operar | [SAFETY_CHECKLIST.md](SAFETY_CHECKLIST.md) |
| Operar TTWO en el broker secundario | [OPCION_A_GUIDE.md](OPCION_A_GUIDE.md) |
| Saber qué hacer si se cae la conexión | [HEALTH_CHECK_GUIDE.md](HEALTH_CHECK_GUIDE.md) |
| Controlar el gasto de IA | [COST_OPTIMIZATION_GUIDE.md](COST_OPTIMIZATION_GUIDE.md) |
| Ver cómo está organizado el código | [ARCHITECTURE.md](ARCHITECTURE.md) |
| Saber qué viene después | [ROADMAP.md](ROADMAP.md) |

---

## Las protecciones, en una tabla

| Protección | Qué evita |
|---|---|
| **Vínculo OCA** entre stop y target | Que una orden huérfana abra una posición corta no intencional |
| **TIF=GTC** en las protecciones | Que la posición pase la noche sin stop ante un gap-down |
| **Riesgo del 2%** por operación | Que una sola operación mala haga daño real |
| **Prevención de apilamiento** | Que dos entradas dupliquen la exposición en silencio |
| **Límites −5% / −15% / −20%** | Que una mala racha se convierta en un desastre |
| **PDT checker** de doble capa | Que la cuenta quede marcada como Pattern Day Trader |
| **Psychology checker** | Sobretrading, revenge trading y FOMO |
| **Validación de cuenta** | Operar por accidente en la cuenta equivocada |
| **Cierre automático si falla la protección** | Capital vivo sin red de seguridad |
| **Freno de gasto de IA** | Quedarse sin presupuesto a mitad de mes |
| **Kill switch `/pausar`** | Que no puedas parar el sistema cuando quieras |

---

## Comandos de Telegram

```
/execute NVDA          aprueba y ejecuta la entrada sugerida
/skip NVDA             descarta la sugerencia
/reanalizar NVDA       fuerza un análisis nuevo (máx. 1 cada 5 min)

/pausar                kill switch
/reanudar              vuelve a operación normal

/status                posiciones, P&L, pausas, presupuesto de IA
/health_check          conexión con IB y estado de pausa
/reconnect_status      desde cuándo está caída la conexión
/force_check           verificación inmediata
/health_log            últimas 10 desconexiones
/reporte               desempeño de la semana
/reporte cumplimiento  auditoría: ¿se respetaron las reglas?

/ttwo_abierta 20 152.30    registra apertura manual en el broker secundario
/ttwo_cerrada 158.10       registra cierre manual
```

---

## Arranque rápido

```bash
# 1. Dependencias
source ~/ib-bot/venv/bin/activate
pip install -r requirements.txt

# 2. Configuración
cp .env.example .env && nano .env && chmod 600 .env

# 3. Verificar
python -c "from src.config import load_config; load_config(); print('OK')"
pytest tests/ -q

# 4. Servicios
sudo ./scripts/setup_systemd_services.sh
sudo systemctl start health-check trading-bot

# 5. Comprobar
./scripts/check_status.sh
```

Detalle completo en [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md).

---

## Estructura

```
trading-bot/
├── src/
│   ├── main.py              punto de entrada, planificador, bucle principal
│   ├── config.py            .env + YAML, validación al arrancar
│   ├── timeutils.py         zonas horarias y calendario de mercado
│   ├── broker/              conexión con IB y validación de cuenta
│   ├── trading/             estrategia, órdenes, posiciones, orquestador
│   ├── risk/                riesgo, PDT, psicología
│   ├── analysis/            técnico, noticias, filtro, correlación
│   ├── ai/                  cliente de Claude
│   ├── compliance/          bitácora y reportes
│   ├── notifications/       Telegram
│   └── data/                caché
├── health_check.py          servicio separado de vigilancia
├── config/                  risk_config.yaml, symbols_config.yaml
├── tests/                   15 archivos de tests
├── docs/                    esta documentación
├── scripts/                 despliegue y diagnóstico
└── state/                   archivos de estado (no versionados)
```

---

## Advertencias importantes

> **Este bot no garantiza ganancias.** Ninguna de sus protecciones evita perder
> dinero en un mercado adverso. Lo que evitan es perderlo por errores del
> sistema: una orden huérfana, un stop que expiró, una posición apilada, o una
> operación en la cuenta equivocada.

> **No pases a live sin completar [SAFETY_CHECKLIST.md](SAFETY_CHECKLIST.md).**
> En particular, la verificación manual del vínculo OCA contra un IBGateway real.

> **Claude no aprende entre llamadas.** Cada análisis es independiente. Todo el
> contexto se le construye y envía cada vez. La primera forma de aprendizaje
> real sería un modelo propio (Fase 4 del roadmap).

---

## Contexto del proyecto

- **Ubicación**: zona del usuario (UTC−6, sin horario de verano), México (UTC−6 todo el año)
- **Mercado**: Nueva York (UTC−5/−4 según la época)
- **Broker NVDA**: Interactive Brokers (IBGateway en Docker, puerto 4001)
- **Broker TTWO**: broker secundario, ejecución manual
- **Infraestructura**: Droplet DigitalOcean, Ubuntu 24.04
- **Presupuesto de IA**: $15/mes

---

Ver [ROADMAP.md](ROADMAP.md) para lo que viene y para la deuda técnica conocida.
