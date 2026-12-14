# Checklist de Seguridad

Verificaciones antes de operar, y qué revisar cuando algo sale mal.

---

## 1. Antes del primer arranque (paper)

### Configuración

- [ ] `.env` existe, tiene permisos `600` y está en `.gitignore`
- [ ] `TRADING_MODE=paper`
- [ ] `IB_PAPER_ACCOUNT` coincide con la cuenta logueada en IBGateway
- [ ] `TELEGRAM_CHAT_ID` es **tu** chat, verificado con @userinfobot
- [ ] Ningún secreto aparece en `config.yaml`, `risk_config.yaml` ni
      `symbols_config.yaml`
- [ ] `python -c "from src.config import load_config; load_config()"` pasa

### Parámetros de riesgo

- [ ] `risk_per_trade: 0.02` — revisa que sea el que quieres
- [ ] `max_daily_loss: 0.05`, `max_monthly_loss: 0.15`, `max_drawdown: 0.20`
- [ ] `max_position_size_pct_of_equity: 0.50` — es un freno de emergencia, no
      la restricción que manda en el día a día
- [ ] `prevent_position_stacking: true`
- [ ] `risk_limit_breach_uses_pausado_manual: true`
- [ ] `use_oca_bracket_orders: true`
- [ ] `order_time_in_force_entry: DAY` y `order_time_in_force_exit: GTC`

> El bot **se rehúsa a arrancar** si cualquiera de los cuatro últimos está mal.
> No es opcional.

### Símbolos

- [ ] NVDA: `requires_manual_approval_then_automatic_via_ib`
- [ ] TTWO: `manual_suggestion_only`
- [ ] Un typo aquí convertiría "solo sugerir" en "ejecutar de verdad". El bot
      valida el valor contra la lista de modos permitidos

### Tests

- [ ] `pytest tests/ -v` pasa completo
- [ ] En particular: `test_order_executor.py`, `test_account_validation.py`,
      `test_risk.py`

---

## 2. Verificación en paper trading (antes de pensar en live)

Estas son cosas que **hay que ver funcionar de verdad**, no solo en tests.

### Vínculo OCA — verificación manual obligatoria

Los tests simulan el comportamiento OCA. **La cancelación real la hace el
servidor de IB.** Hay que confirmarla al menos una vez:

1. Deja que se ejecute una entrada en paper.
2. En IBGateway, comprueba que aparecen las dos órdenes de venta.
3. Anota que ambas muestran el mismo grupo OCA.
4. Espera a que se ejecute una de las dos (stop o target).
5. **Verifica que la otra desapareció de la lista de órdenes abiertas.**

- [x] **Verificado con un trade real en paper — 24/08/2026**

  Operación completa, de principio a fin:

  | | |
  |---|---|
  | Entrada | 20/08 09:59:44 NY — 2284 NVDA a $217.6321 |
  | Protecciones | `SELL LMT 235.50` y `SELL STP 212.00`, ambas GTC, **mismo `ocaGroup` 285800371**, `ocaType=1` |
  | Supervivencia | 4 reinicios del servicio y 2 fines de semana con las dos patas vivas |
  | Ejecución | 24/08 09:42 NY — saltó el **stop** a $211.8982 |
  | **La pata hermana** | **desapareció sola de las órdenes abiertas** ✅ |
  | Resultado | posición cerrada, cero órdenes vivas, P&L −$13.096,15 |

  Deslizamiento: 10 centavos sobre el nivel del stop (212.00 → 211.8982), sin
  hueco de apertura.

  El bot lo detectó por reconciliación de posiciones, dedujo la causa
  (`stop_loss`) comparando el precio de salida con los niveles conocidos, lo
  registró en la bitácora con su P&L real y avisó por Telegram. Aviso recibido
  y confirmado por el usuario.

Si la orden hermana sigue viva tras ejecutarse la primera, **no pases a live**.
Es exactamente el escenario de la posición corta no intencional descrito en
[ORDER_MANAGEMENT_GUIDE.md](ORDER_MANAGEMENT_GUIDE.md), sección 2.

### TIF de las protecciones

- [ ] Tras un cierre de mercado, las órdenes de stop y target **siguen vivas**
      en IBGateway al día siguiente
- [ ] La orden de entrada no llenada **sí** desapareció

### Flujo de aprobación

- [ ] `/execute` funciona y coloca el bracket completo
- [ ] `/skip` descarta la recomendación
- [ ] `/execute` sobre una recomendación expirada se **rechaza** y ofrece
      `/reanalizar`
- [ ] `/execute` con el bot pausado se **rechaza**

### Prevención de apilamiento

- [ ] Con posición abierta en NVDA, el ciclo siguiente produce un informe de
      **estado actual**, no una entrada nueva
- [ ] `/execute` sobre ese informe se **rechaza**
- [ ] `/ttwo_abierta` hace que TTWO deje de generar entradas nuevas

### Kill switch

- [ ] `/pausar` cancela las órdenes de entrada en curso y lo reporta
- [ ] `/pausar` **no** cancela las órdenes de protección
- [ ] `/reanudar` devuelve el bot a operación normal

### Validación de cuenta

- [ ] Con `TRADING_MODE` y la cuenta logueada desalineados a propósito, el bot
      **se rehúsa a arrancar** y avisa por Telegram
- [ ] Tras una reconexión con la cuenta equivocada, entra en
      `pausado_por_discrepancia_cuenta` y `/status` explica que no hay datos

### Health check

- [ ] Deteniendo el container (`docker stop ib-docker-ib-gateway-1`) llega la
      alerta de desconexión
- [ ] Al volver a arrancarlo llega la alerta de reconexión
- [ ] `/health_check` reporta conexión **y** estado de pausa en un solo mensaje

### Costos

- [ ] Tras una semana, `/status` muestra un gasto de Claude API coherente
- [ ] Las tarifas de `config.yaml` coinciden con las publicadas por Anthropic

---

## 3. Antes de pasar a live

- [ ] Se completó todo el punto 2, **sin excepciones**
- [ ] Al menos 30 días de paper trading
- [ ] `/reporte` muestra un win rate razonable
- [ ] `/reporte cumplimiento` **no** muestra hallazgos críticos
- [ ] Ninguna posición quedó desprotegida en todo el periodo
- [ ] Entiendes qué hace `auto_close_position_if_protection_fails: true` y
      aceptas el trade-off
- [ ] Sabes reconectar por VNC sin ayuda
- [ ] `IB_LIVE_ACCOUNT` está relleno con el número correcto
- [ ] Has leído [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md), sección 7, completa

### El primer día en live

- [ ] Empieza con el capital mínimo con el que estarías tranquilo perdiendo el 20%
- [ ] Revisa `/status` al menos dos veces
- [ ] No apruebes ninguna recomendación que no entiendas

---

## 4. Revisión semanal

- [ ] Leer el reporte del domingo
- [ ] `/reporte cumplimiento` sin hallazgos críticos
- [ ] `/health_log` — ¿hubo desconexiones inesperadas?
- [ ] Gasto de Claude API dentro del presupuesto
- [ ] Revisar `logs/errores.log`

---

## 5. Revisión mensual

- [ ] `/reporte mes`
- [ ] ¿El win rate sigue cerca del baseline?
- [ ] ¿Los stops están saltando por ruido normal o por cambios reales?
- [ ] Actualizar la lista de festivos si empieza un año nuevo
      (`src/timeutils.py`)
- [ ] Verificar las tarifas de Claude API

---

## 6. Señales de alarma — qué hacer

| Señal | Gravedad | Qué hacer |
|---|---|---|
| `🚨 no se pudo colocar la protección` | **Máxima** | Entra a IB **ahora**. Verifica si la posición se cerró sola. Si sigue abierta, coloca el stop a mano |
| `pausado_por_discrepancia_cuenta` | Alta | Corrige la cuenta por VNC. Tu capital sigue protegido por las GTC |
| Circuit breaker abierto | Media | Revisa por qué falló la entrada. **No** hay capital expuesto |
| Alerta de win rate bajo (3 semanas) | Media | Revisa la estrategia. Considera `/pausar` mientras decides |
| Desconexión inesperada entre semana | Media | `docker ps`, logs del container. Las GTC siguen protegiendo |
| Desconexión de domingo | Baja | Normal. Reconecta por VNC |
| Presupuesto de IA al 95% | Baja | El bot ya está en modo degradado. Las protecciones no dependen de Claude |

---

## 7. Qué NO hace el bot (límites que conviene tener claros)

- **No reconecta IBGateway solo.** Requiere GUI y 2FA. Es una medida de
  seguridad de IB, no una limitación del bot.
- **No opera TTWO.** Solo sugiere. Tú lo ejecutas en el broker secundario.
- **No cierra posiciones por decisión de análisis.** Si Claude sugiere CERRAR,
  te lo dice; el stop y el target siguen gobernando la salida.
- **No hace scaling in.** El apilamiento está deliberadamente prevenido.
- **No aprende entre operaciones.** Cada llamada a Claude es independiente.
- **No garantiza ganancias.** Ninguna de estas protecciones evita perder dinero
  en un mercado adverso. Solo evitan perderlo por errores del sistema.

---

Ver también: [ORDER_MANAGEMENT_GUIDE.md](ORDER_MANAGEMENT_GUIDE.md) ·
[DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md)
