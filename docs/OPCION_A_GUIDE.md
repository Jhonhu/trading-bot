# Guía de la Opción A — TTWO manual en el broker secundario

Cómo funciona TTWO, el símbolo que el bot **analiza pero nunca ejecuta**.

---

## 1. Qué es la Opción A

TTWO se opera en **broker secundario** (casa de bolsa mexicana), no en Interactive Brokers.

El bot no tiene acceso a broker secundario: ni para colocar órdenes, ni para consultar
posiciones. Así que su papel con TTWO es distinto:

| | NVDA | TTWO |
|---|---|---|
| Broker | Interactive Brokers | broker secundario |
| El bot analiza | ✅ | ✅ |
| El bot recomienda | ✅ | ✅ |
| El bot **ejecuta** | ✅ tras `/execute` | ❌ **Nunca** |
| El bot coloca stop/target | ✅ | ❌ Lo haces tú en el broker secundario |
| El bot ve la posición | ✅ vía API | ❌ Se la dices tú |

`execution_mode: "manual_suggestion_only"` en `config/symbols_config.yaml`.

---

## 2. La salvaguarda dura

El bot **no puede** enviar una orden de TTWO ni por error de programación.

`OrderExecutor.ejecutar_entrada_con_bracket()` comprueba el modo de ejecución
antes de tocar nada y lanza `PermissionError` si el símbolo no está autorizado.
Hay un test que lo verifica
(`test_order_executor.py::test_nunca_ejecuta_un_simbolo_de_solo_sugerencia`).

Y si intentas `/execute TTWO`:

```
❌ TTWO está configurado como 'manual_suggestion_only'. El bot no puede
   ejecutarlo: colócalo tú en el broker secundario y regístralo después con /ttwo_abierta
   para que no se sugiera una entrada encima.
```

---

## 3. El flujo completo

```
  Viernes 15:00 NY / Lunes 08:20 NY
              │
              ▼
  ┌────────────────────────────────┐
  │  El bot analiza TTWO igual     │
  │  que NVDA: indicadores,        │
  │  noticias, riesgo, psicología  │
  └───────────────┬────────────────┘
                  ▼
  ┌────────────────────────────────┐
  │  Sugerencia por Telegram       │
  │  ⚠️ marcada como MANUAL         │
  └───────────────┬────────────────┘
                  ▼
       Tú decides si operarla
                  │
        ┌─────────┴─────────┐
        ▼                   ▼
   La ejecutas          La ignoras
   en el broker secundario                    │
        │                    ▼
        ▼               (nada que hacer)
  /ttwo_abierta 20 152.30
        │
        ▼
  ┌────────────────────────────────┐
  │  El bot ya sabe que hay        │
  │  posición abierta:             │
  │  · no sugiere entradas nuevas  │
  │  · informa estado actual       │
  └───────────────┬────────────────┘
                  ▼
       Cierras en el broker secundario
                  │
                  ▼
       /ttwo_cerrada 158.10
                  │
                  ▼
  ┌────────────────────────────────┐
  │  P&L registrado en la bitácora │
  │  Cuenta para el reporte semanal│
  │  Se pueden sugerir entradas    │
  └────────────────────────────────┘
```

---

## 4. Los dos comandos

### Registrar una apertura

```
/ttwo_abierta [cantidad] [precio]
```

Ejemplo:

```
Tú:  /ttwo_abierta 20 152.30

Bot: ✅ Posición manual registrada: TTWO 20 acciones a $152.30.

     A partir de ahora el bot NO sugerirá una entrada nueva en TTWO: te
     enviará informes de estado actual. Cuando la cierres en el broker secundario, avísale
     con /ttwo_cerrada [precio].

     Recuerda: el stop-loss y el profit target de esta posición los
     administras tú en el broker secundario. El bot no puede colocarlos ni vigilarlos.
```

Si ya hay una posición registrada, el comando la rechaza: el bot no permite
apilar exposición sobre un símbolo con posición abierta, ni siquiera en el
registro manual.

### Registrar un cierre

```
/ttwo_cerrada [precio]
```

Ejemplo:

```
Tú:  /ttwo_cerrada 158.10

Bot: 🟢 Posición de TTWO cerrada.

     Entrada: $152.30 → Salida: $158.10
     Cantidad: 20 acciones
     P&L: $116.00

     Ya se registró en la bitácora y cuenta para el reporte semanal. El bot
     vuelve a poder sugerir entradas nuevas en TTWO.
```

---

## 5. Por qué el registro manual importa

Sin él, el bot no puede aplicar la **prevención de apilamiento** a TTWO.

El escenario: abres TTWO en el broker secundario el viernes. El lunes el bot analiza, no ve
ninguna posición (porque no puede verla), y te sugiere una entrada nueva. Si la
tomas, tienes el doble de exposición de la que el sistema de riesgo cree que
tienes.

Registrarla resuelve el problema: el bot trata esa posición **exactamente igual**
que una de IB para efectos de prevención de apilamiento y correlación.

> Es un compromiso: depende de que tú te acuerdes de avisarle. Si algún día
> TTWO se opera en IB (Fase 2 del roadmap), el registro manual dejaría de hacer
> falta.

---

## 6. Lo que el bot SÍ hace con TTWO

- ✅ Calcula los 5 indicadores técnicos
- ✅ Consulta noticias en Finnhub
- ✅ Pide análisis a Claude
- ✅ Calcula el tamaño de posición sugerido (para que sepas cuántas acciones)
- ✅ Propone stop-loss y profit target (para que los coloques tú)
- ✅ Aplica psicología, PDT y límites de riesgo
- ✅ Cuenta la correlación con NVDA
- ✅ Incluye su P&L en el reporte semanal
- ✅ Aplica prevención de apilamiento (con el registro manual)

## 7. Lo que el bot NO hace con TTWO

- ❌ Colocar la orden
- ❌ Colocar el stop-loss o el profit target
- ❌ Cerrar la posición
- ❌ Ver la posición sin que se la registres
- ❌ Detectar que el stop saltó — se lo tienes que decir con `/ttwo_cerrada`

---

## 8. Tu responsabilidad en el broker secundario

El bot te dice **qué** y **con qué niveles**, pero la ejecución y la protección
son tuyas:

- [ ] Colocar la orden de compra con la cantidad sugerida
- [ ] **Colocar el stop-loss en el broker secundario**, en el nivel que indica la recomendación
- [ ] **Colocar el profit target en el broker secundario**
- [ ] Verificar que broker secundario los mantiene activos entre sesiones
- [ ] Registrar la apertura con `/ttwo_abierta`
- [ ] Registrar el cierre con `/ttwo_cerrada`

> ⚠️ El punto más importante es el stop-loss. Con NVDA el bot lo coloca solo y
> se asegura de que sobreviva a las noches. Con TTWO **eso lo haces tú**. Una
> posición de swing sin stop es la forma más común de convertir una pérdida
> del 5% en una del 20%.

---

## 9. Qué recibes por Telegram

Con posición abierta registrada:

```
📊 TTWO — ESTADO DE POSICIÓN ABIERTA

Esto NO es una recomendación de entrada nueva. Ya tienes una posición abierta
en este símbolo, y el bot nunca sugiere una segunda entrada encima.

Sugerencia del análisis: MANTENER
Confianza: 71%

Posición: 20 acciones a $152.30. P&L no realizado: $116.00 (+3.81%).
TTWO es una posición registrada manualmente (broker secundario). El bot no puede verificar
ni gestionar su protección: eso lo administras tú en tu broker.
```

Sin posición abierta, si el análisis lo justifica:

```
🎯 TTWO — RECOMENDACIÓN DE ENTRADA

Acción: COMPRAR
Cantidad: 20 acciones
Precio de referencia: $152.30

🛑 Stop-loss: $144.69  (−5.0%)
🎯 Profit target: $167.53  (+10.0%)
⚖️ Relación R:B: 2.00

⚠️ Este símbolo es de ejecución MANUAL. El bot no colocará ninguna orden:
   tienes que ejecutarla tú en el broker secundario.

Cuando la ejecutes, regístrala con:
/ttwo_abierta 20 152.30
```

---

## 10. Diferencias horarias con el broker secundario

La Bolsa Mexicana opera en horario de Ciudad de México, que suele coincidir con
el de Nueva York en apertura y cierre — pero **no siempre**, porque México y
Estados Unidos cambian de horario de verano en fechas distintas, y desde 2022
la mayor parte de México ya no lo aplica.

El bot razona **siempre en hora de Nueva York**, porque es el mercado donde
cotiza TTWO. Si operas TTWO a través de un SIC en el broker secundario, verifica en tu plataforma
el horario real de esa emisora: puede tener una ventana más corta.

---

## 11. Futuro

Pasar TTWO a ejecución automática está en la **Fase 2** del roadmap. Requiere
una de dos cosas:

- abrir la posición en Interactive Brokers en vez del broker secundario, o
- integrar la API del broker secundario, si ofrece una.

Hasta entonces, la Opción A es el compromiso: análisis automático, ejecución
manual, registro por Telegram.

---

Ver también: [APPROVAL_FLOW_GUIDE.md](APPROVAL_FLOW_GUIDE.md) ·
[ROADMAP.md](ROADMAP.md)
