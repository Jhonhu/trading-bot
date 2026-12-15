# Bot de swing trading para Interactive Brokers — medido, no creído

*[English version](README.md)*

[![tests](https://github.com/Jhonhu/trading-bot/actions/workflows/tests.yml/badge.svg)](https://github.com/Jhonhu/trading-bot/actions/workflows/tests.yml)

Bot de swing trading, solo en largo, que corre 24/7 contra una **cuenta de
papel de Interactive Brokers**. Revisa un universo fijo de acciones de EE. UU.
en velas diarias, le pide a Claude (el LLM de Anthropic) un sí o un no sobre las
señales que califican, dimensiona con una regla mecánica de riesgo y envía una
orden bracket **solo después de que una persona la aprueba por Telegram**
(`/execute`).

Lo interesante no es la estrategia, sino la disciplina alrededor: cada
parámetro tiene una medición detrás, cada medición declara su predicción antes
de correr, y la conclusión principal del propio proyecto es que **todavía no
hay ventaja demostrada** (ver [M-09](docs/MEDICIONES.md)).

> **No es asesoría financiera.** Es un proyecto personal de ingeniería. Opera
> solo una cuenta de papel; nada de esto es una recomendación de compra o venta.

---

## Qué lo distingue

- **Walk-forward, no un solo backtest.** Un backtest de +$57.782 pasó a
  −$62.199 bajo walk-forward. Los parámetros se eligen en pliegues móviles y se
  evalúan en datos que la elección no vio. Re-optimizar por pliegue se midió y
  se **descartó**: perdía fuera de muestra (M-02).
- **Honesto con la contaminación.** El ratio 4.0 se eligió mirando los mismos
  datos con que se midió (M-11). Lo sostiene el **orden** entre ratios (monótono
  en 8 de 8 pliegues), no los dólares.
- **Libro sombra reconciliado contra un gemelo.** En producción, cada señal
  mecánica queda en un *libro sombra* que sigue lo que la regla habría hecho.
  Cada semana una implementación independiente (el «gemelo») reconstruye las
  mismas señales desde velas cerradas y se comparan operación por operación. La
  pregunta de marzo de 2027 es: *¿producción reproduce al gemelo?*
- **Potencia estadística, declarada de antemano.** Con 16 símbolos y ~120
  sesiones, la prueba de ventaja del libro sombra tiene **14% de potencia**;
  hacen falta ~260 operaciones cerradas (~3 años) para el 80% (M-12).
- **Prueba de mutación como hábito.** Un arreglo no se acepta hasta que
  romperlo a propósito pone las pruebas en rojo. Un «0 diferencias» solo vale si
  el comparador demostró ver una diferencia sembrada.
- **Predicción antes de medir.** Cada estudio de
  [`docs/MEDICIONES.md`](docs/MEDICIONES.md) (73 entradas) registra el
  resultado esperado y el criterio antes de correr, y después el resultado real,
  incluidos los que invalidaron conclusiones anteriores.
- **«No pude preguntar» ≠ «no hay nada».** Las consultas al broker devuelven
  `None` sin conexión, no una lista vacía: una respuesta faltante nunca se lee
  como «no hay posiciones» o «no hay órdenes de protección».

## Cómo decide

1. ¿Hay posición abierta? (evita apilar)
2. Análisis técnico en velas diarias: 5 indicadores, se exigen 3 alcistas.
3. Noticias (Finnhub): solo contexto para el prompt, nunca puerta.
4. Filtro local: ¿vale la pena gastar una llamada al LLM?
5. Claude decide la **acción**. Sus niveles se registran pero **no se usan**:
   simulados, quitaban ~63% de la ventaja (M-47).
6. **Niveles mecánicos**: stop a 2 × ATR(14), banda 1,5-8%, objetivo con R:B
   4.0; el gestor de riesgo valida y dimensiona al 0,5% del patrimonio.
7. Puertas de PDT y de caída (5% diaria / 15% mensual / 20% total).
8. Aprobación humana por Telegram y orden bracket GTC con stop y objetivo OCA.

## Arquitectura, stack y pruebas

Igual que en la [versión en inglés](README.md#architecture). Para correr las
pruebas no hace falta broker, claves ni red:

```bash
python -m venv venv
venv/bin/pip install -r requirements.txt        # Windows: venv\Scripts\pip
venv/bin/python -m pytest tests/ -q             # ~1.640 pruebas
```

## Estado

En producción sobre cuenta de papel. El dinero real está apagado a propósito:
ninguna medición lo justifica todavía (M-09, M-49).

## Licencia

[MIT](LICENSE)
