# Briefing — decisión sobre datos de mercado de Interactive Brokers

*Documento autocontenido para consultar con una sesión que no conoce el proyecto.
Todo lo necesario para opinar está aquí; no hace falta ningún contexto previo.*

---

## 1. Qué es el proyecto

Un bot de swing trading en Python que opera **dos símbolos**:

- **NVDA** — ejecutado automáticamente a través de la API de Interactive Brokers,
  siempre previa aprobación manual del usuario por Telegram.
- **TTWO** — modo "solo sugerencia": el bot analiza y propone, pero el usuario
  coloca la orden a mano en otro bróker (broker secundario, México). El bot nunca la envía.

Características relevantes para esta decisión:

| Parámetro | Valor |
|---|---|
| Estilo | Swing trading, posiciones de **días a semanas** (no intradía) |
| Cuenta | **Paper** de IB, patrimonio simulado ~$1 003 000 USD |
| Riesgo por operación | 2 % del patrimonio |
| Stop-loss admitido | entre 1,5 % y 8 % |
| Relación riesgo/beneficio mínima | 1,5 |
| Margen sobre el precio de referencia al poner la orden límite de entrada | **0,3 %** |
| Frecuencia de análisis | 2 ciclos por semana (lunes pre-apertura, viernes por la tarde) |
| Ubicación del usuario | zona del usuario (UTC−6, sin horario de verano), México. Uso **no profesional** |

El bot lleva semanas desplegado en un servidor, corriendo 24/7 contra IBGateway.
**Todavía no ha ejecutado ninguna operación real.**

---

## 2. El problema encontrado

La cuenta **no tiene suscripción de datos de mercado en tiempo real**. Al pedir
precios, IB responde:

```
Error 10089: Requested market data requires additional subscription for API.
             ... Delayed market data is available.
```

Consecuencia que estuvo activa sin detectarse: el bot corrió su ciclo de
análisis **sin un solo precio de mercado**. No falló ni avisó — siguió adelante
usando los precios de los **datos históricos**, que sí funcionan sin suscripción.

Es decir, generó una recomendación de compra completa (cantidad, stop-loss,
objetivo) anclada al **cierre de la sesión anterior**.

### Verificación hecha contra IBGateway real, con el mercado abierto

| Tipo de dato solicitado | Resultado |
|---|---|
| `1` = tiempo real | **0 de 2 símbolos** — rechazado con Error 10089 |
| `3` = diferido (~15 min) | **2 de 2 símbolos** — NVDA 227.74, TTWO 244.22 |

Los datos diferidos **sí están disponibles y son gratuitos**, pero hay que
pedirlos explícitamente (`reqMarketDataType(3)`); IB no los entrega por omisión.
Eso ya está corregido en el código.

### El desfase, medido

La recomendación generada usaba **246.95** para TTWO (cierre del viernes).
El precio real diferido en ese momento era **244.22**.

**Diferencia: 1,1 %** — contra un margen de orden límite de **0,3 %**.

---

## 3. Estado actual del código

Se implementaron dos cambios, ya desplegados:

1. El bot ahora pide datos diferidos al conectar, así que **hay precio** donde
   antes no había nada.
2. El bot **distingue** si el precio es en vivo o diferido, y por omisión
   **bloquea el envío de órdenes reales cuando el precio no es en vivo**. El
   bloqueo es deliberado y configurable con un parámetro:
   `allow_execution_with_delayed_price` (hoy en `false`).

Con la configuración actual, un intento de ejecutar NVDA se bloquea con un
mensaje explicando por qué. TTWO no se ve afectado: como el usuario coloca esa
orden a mano en otro bróker, ve el precio real en pantalla al hacerlo.

**Nota aparte, no central pero relevante**: el indicador de "instrumento
suspendido de cotización" (*halted*, tick 49 de IB) **no llega ni siquiera con
los datos diferidos**. Así que esa protección no funciona hoy, con o sin
suscripción. Se desconoce si llegaría con datos en tiempo real.

---

## 4. La decisión

**¿Qué hacer con la falta de datos en tiempo real?**

### Opción A — Contratar la suscripción de datos de mercado en IB

- Los datos se contratan en la cuenta **live** y la cuenta **paper los hereda**.
- Coste mensual bajo para uso no profesional. *No se ha verificado la cifra
  exacta: hay que consultarla en el panel "Market Data Subscriptions" de IB.*
- Con esto el tipo de dato pasa a "en vivo", el bloqueo desaparece solo y no hay
  que tocar ninguna configuración.
- Implica tener una cuenta live abierta y probablemente fondeada, cuando hoy
  todo el uso es en paper.

### Opción B — Permitir ejecutar con precio diferido

- Un parámetro de configuración, cambio inmediato.
- Se opera con ~15 minutos de retraso. Riesgo concreto: la orden límite queda
  mal puesta. O no se llena (oportunidad perdida), o se llena peor de lo
  esperado. El **dimensionamiento de la posición** también se calcula sobre un
  precio desactualizado, así que el riesgo real en dólares se desvía del 2 %
  objetivo.
- Atenuante: son posiciones de días o semanas, no intradía. Entrar un 1 % peor
  no invalida la tesis de la operación.
- Agravante: en 15 minutos, un valor como NVDA se mueve con frecuencia más del
  0,3 % que tolera el margen de la orden.

### Opción C — Ampliar el margen de la orden límite

- Subir el 0,3 % a, por ejemplo, 1,5 % para absorber el desfase.
- Sube la probabilidad de llenado, pero **encarece sistemáticamente cada
  entrada**, incluso cuando el dato es bueno.
- Tapa un problema de calidad de datos con dinero, en todas las operaciones.

---

## 5. Lo que se pide opinar

1. Para un bot de **swing trading** con posiciones de días o semanas y 2 % de
   riesgo por operación, ¿es realmente inaceptable operar con datos diferidos de
   15 minutos, o es una precaución excesiva?
2. ¿Cambia la respuesta por tratarse de una **cuenta paper**, donde el objetivo
   actual es validar que el sistema funciona, no ganar dinero? ¿Tiene sentido
   permitir el dato diferido *mientras* se opera en paper y exigir dato en vivo
   antes de pasar a dinero real?
3. Sobre la Opción A: ¿qué suscripción concreta de IB hace falta para acciones
   de NASDAQ (NVDA, TTWO) con uso no profesional desde México, y qué implica en
   requisitos de cuenta?
4. ¿Hay una **cuarta opción** no considerada? Por ejemplo, usar otro tipo de
   orden que no dependa de un precio de referencia, u obtener el precio de otra
   fuente distinta de IB solo para dimensionar.
5. Si la recomendación es permitir el dato diferido, ¿qué salvaguardas
   adicionales convendría añadir para acotar el riesgo del desfase?

---

## 6. Restricciones y contexto adicional

- El usuario está aprendiendo Python; viene de C++ y JavaScript. Prefiere
  explicaciones claras y razonadas, no recetas.
- Prioriza la seguridad del capital sobre la oportunidad: el sistema ya tiene
  límites duros de pérdida, verificación cruzada de cuenta, y se niega a
  arrancar si detecta que está conectado a la cuenta equivocada.
- El criterio que se ha seguido en todo el proyecto: **ante la duda, no operar**.
  La pregunta es si este caso concreto merece esa misma regla o es una excepción
  razonable.
