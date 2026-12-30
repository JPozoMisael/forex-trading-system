# Bitácora de trabajo

Registro corto de cada sesión, para retomar desde cualquier computadora. **Lo más reciente arriba.**
Formato: fecha · equipo · qué se hizo · qué quedó pendiente / siguiente paso.

---

## 2026-12-30 (canal verificado al arrancar; comparación antes/después; cierre simulado como en MT5) · DESKTOP-QQ3KOCN

- Redeploy de las 00:20 UTC verificado: 3 modelos reentrenados (el volumen `/app/models` **sigue sin persistir**, P13; falta captura de Advanced → Mounts), "Práctica OB: 7 order blocks ya avisados", sistema UP.
- El usuario sospechó que el vigía de noticias alteró lo que se opera. Revisado: las alarmas (Redis `alarm:*`) solo las lee monitoring; estrategia, riesgo y ejecución no las tocan. Nuevo `scripts/comparar_periodos.py` (solo lectura, correr en la terminal de Dokploy): señales, aprobadas, rechazos por motivo, activadas, vencidas, ganadoras, R medio y USD antes y después de un corte (por defecto 29/12 07:40 UTC, tramos iguales).
- Señales llegan al bot y no al canal (permisos del bot correctos: Gestionar mensajes 3/3). Nuevo `check_channel` al arrancar monitoring: getChat + getChatMember del bot; si no puede publicar lo dice en el log y por el chat privado con el motivo (ID sin -100, no admin, sin permiso de publicar), sin el token. Cada señal publicada en el canal deja "publicada en el canal" en el log; si Telegram la rechaza, error y no se manda el resto.
- **Causa encontrada:** en Dokploy `TELEGRAM_CHANNEL_ID=1005970880713` sin el signo menos (debe ser `-1005970880713`); `check_channel` ahora también detecta ese caso.
- **Cierre de la simulación como en MT5 (CAMBIO DE MEDICIÓN desde el deploy del 2026-12-30):** el usuario vio en su MT5 que una operación de oro tocó el SL ~9:00 (Ecuador) y el sistema avisó el cierre ~13:00. Causas: el simulador medía SL/TP con el precio MEDIO de Dukascopy (en MT5 la compra se cierra con el BID) y solo con velas de 1 hora cerradas. Ahora `brokers._hit` usa la línea de MT5 (medio ∓ medio spread típico de XM, como ya hacía el llenado de limitadas) y `MinuteFeed` revisa con velas de 1 minuto de Dukascopy (caché, 1 descarga/min por par; si falla o la operación tiene > 10 días, velas de 1 hora). Aviso de cierre y de llenado en 1–2 min. `SIM_MINUTE_CANDLES=true` por defecto. **Para la revisión de febrero:** las operaciones cerradas antes y después de este deploy se midieron distinto (antes algo más favorables: el stop "se salvaba" por medio spread); compararlas por separado. Pendiente de coherencia: el seguimiento en sombra y `tp_reached` (TP1/TP3) siguen con precio medio y velas de 1 hora.
- El usuario aclaró el objetivo: **capturar datos y perfeccionar el sistema, no operar**. No se conecta MT5 por ahora (la librería solo corre en Windows con el terminal de escritorio; la app de Android no sirve). Tiene cuenta real XM con bono de 30 USD: no se usa hasta la revisión de febrero.
- **Siguiente paso:** corregir la variable, redeploy y leer el aviso/log del canal; correr `python scripts/comparar_periodos.py`.

## 2026-12-29 (pruebas de solidez para febrero; colores por instrumento y avisos enlazados) · DESKTOP-QQ3KOCN

- Redeploy del 28/12 verificado: log sin duplicados, "CUENTA RECOMENDADA" en cada señal. Señal del **modelo** (52 %) VENTA XAU_USD abierta en simulación (0.03 lotes, 3616.64, SL 3649.31, TP 3567.63) y una práctica OB de oro llenada (3616.38). Dos prácticas OB (EUR_USD venta, USD_JPY compra) **rechazadas** por el cupo de 3 del grupo OB, pero el aviso decía "Enviada al gestor de riesgo" (no hay aviso de rechazo). Dos correos de señal fallaron ("Connection unexpectedly closed", 3 correos en 20 s); los de señal y de operación cerrada no se reintentan. **Pendiente de respuesta del usuario:** reintentos de correo y aviso de señal no abierta.
- El usuario preguntó por skills de Claude para trading en GitHub. Se leyó `backtest-expert` (tradermonty/claude-trading-skills: SKILL.md, references y `evaluate_backtest.py`; no se instaló nada). Lo que pide y ya hacemos: hipótesis y reglas fijadas antes, ≥ 10 años (15), walk-forward, registro de todas las variantes (Bonferroni, 44), muestra mínima; además nosotros tenemos permutación y bootstrap. Su puntuación 0–100 no sirve (pensada para acciones y más laxa que nuestro veredicto).
- **Propuesta para la revisión del 2027-02-09 (pruebas de solidez del modelo actual, NO estrategias nuevas; pre-registrar multiplicadores y regla de decisión en `config.yaml` antes de correr, y no elegir la mejor variante):**
  1. **Costos castigados:** repetir la validación con spread + deslizamiento ×1.5 y ×2. Regla tentativa: si con ×1.5 la expectativa queda ≤ 0, no se considera dinero real.
  2. **Sensibilidad de parámetros (mesetas, no picos):** stop al 50/75/100/125/150 % de 2 ATR y objetivo al 80–120 % de 3 ATR (o del 1.5R). Si solo funciona con los valores exactos, la ventaja es de ajuste.
  3. **Año por año y por régimen:** resultado de cada año (¿gana en la mayoría? ¿depende de 1–2 años?) y separado por volatilidad (ATR alto/bajo) y tendencia, en lugar del VIX de la skill.
  - Menor: entrar una vela después (la skill: desplazar la entrada ±15–30 min) para ver si la ventaja es frágil.
- **Mensajes más fáciles de seguir** (pedido del usuario: "dividir por color cada divisa o metal" y no perder qué cierre es de qué señal), `msg_links.py`:
  - **Color por instrumento**: cada aviso empieza con su círculo (🔵 EUR/USD, 🟣 USD/JPY, 🟡 oro, 🟠 BTC, 🟤 GBP/USD, ⚪ AUD/USD; sin verde ni rojo porque ya significan compra/venta). Telegram y asunto del correo. Los gráficos llevan una franja del mismo color a la izquierda.
  - **Enlace con la señal**: en Telegram, la orden abierta, el rechazo y el cierre salen como **respuesta** al mensaje de su señal (tocando la cita se salta a la señal). El id del mensaje se guarda en Redis 30 días (`tg:signal_msg:<par>:<estrategia>:<hora>`); la clave del cierre sale de `orders.metadata.signal`. Si falla Redis o el mensaje ya no existe, el aviso sale igual. El cierre dice además "Señal recibida: <fecha>".
  - **Rechazo más claro**: "❌ NO SE ABRIÓ · <par> (<estrategia>) · Motivo… no se opera y no te llegará su cierre" (antes "ALERTA DE GESTIÓN DE RIESGO · Señal Bloqueada"; ya existía, pero no se entendía).
  - **Reintentos de correo**: 2 reintentos (15 s y 45 s) en todos los correos; Telegram sale primero para no esperar al correo.
  - **Order blocks más visibles** en el gráfico de señal y en el de operación cerrada: relleno más fuerte, borde grueso y el rango de precios en la etiqueta.
- Tras el redeploy, la primera señal (compra limitada USD_JPY, práctica OB) llegó con 🟣, franja morada y OB visibles. Cuatro arreglos pedidos por el usuario: (1) se **dibujan** solo los OB que contienen la entrada y 2 por lado (`OB_DRAW_PER_SIDE`; el texto sigue listando 3 por lado); (2) fechas del eje: tras fin de semana o feriado dos días pegados ya no se enciman (se deja el más reciente); (3) el precio de la orden limitada con los decimales del instrumento (162.282, no 162.2825); (4) las distancias del bloque GRÁFICO se miden desde la **entrada** (igual que el análisis) y en órdenes limitadas una línea "📏" dice que se mide desde la entrada y a cuánto está el precio actual.
- **Bid/Ask en cada señal** (`bidask.py`; el usuario puso una compra limitada USD_JPY en demo y no sabía por qué el gráfico "toca" y no se activa): bloque "👁 EN METATRADER" en Telegram, correo y avisos de respaldo. Dice qué línea dispara cada nivel y dónde deben estar las **velas** (MT5 dibuja el Bid). Compra: la entrada se activa con el Ask (velas ≈ entrada − spread); stop y TP con el Bid, tal cual. Venta: entra al Bid; stop y TP con el Ask (el stop salta con las velas `spread` antes; el TP pide `spread` más). Spread = el mayor entre el del último minuto de Dukascopy y el típico de `shared/fx.py`; ⚠️ si el actual es ≥ 2× el típico. El gráfico marca con línea punteada "velas (Bid) ≈ …" la entrada de una compra limitada y el stop de una venta. No ve el Ask real de XM (avisa que puede ser mayor); no cambia la señal ni el simulador.
- **Fibonacci en cada señal** (`fib_signal.py`, pedido del usuario; solo contexto, NO decide: los setups de Fibonacci y `retroceso_50` ya se probaron sin ventaja). Bloque "🌀 FIBONACCI" con el último movimiento de la ventana del gráfico, de 4 horas y del diario: % de retroceso donde cae la entrada, zona (0–38.2, 38.2–50, **50–61.8**, 61.8–100, fuera) y si va a favor (compra en el retroceso de una subida o venta en el de una bajada). En el gráfico: diagonal del movimiento, niveles punteados dorados con etiqueta y franja 50–61.8 %. Se guarda en `signal_context.flags` (`fib_<TF>_ratio/zona/a_favor`) para medir en la revisión del 2027-02-09 si las entradas en 50–61.8 % salen mejor (hipótesis, no estrategia).
- **Señales rechazadas por el cupo, seguidas en sombra** (pregunta del usuario: "¿y si negamos una buena operación solo porque el límite lo dice?"; propuso priorizar las de mejores probabilidades). No se cambió la prioridad: hoy ninguna medida tiene evidencia de separar buenas de malas (la confianza del modelo no separó en noviembre; la práctica OB no tiene puntuación) y elegir una sería decidir a ojo antes de febrero. En su lugar se **mide**:
  - El risk-manager guarda cada rechazo en `risk_events` (tabla que existía sin uso) con la señal completa y su SL/TP (`record_rejection`, nunca lanza; `signal_levels` comparte el SL/TP por defecto con `evaluate_signal`).
  - `monitoring/src/shadow.py` resuelve los rechazos por cupo ("Límite de posiciones" y "Ya existe una posición activa") con las velas de la BD y las mismas reglas del simulador (entrada ± medio spread, limitada con ask/bid y vencimiento, SL/TP con precio medio, stop si ambos en la misma vela, en la vela de llenado solo el stop; 7 días máximo).
  - El **balance semanal** trae "¿El límite nos hace perder buenas operaciones?": por tipo (modelo / práctica / práctica OB) cuántas se rechazaron, su R en sombra y el de las que sí se abrieron. El aviso de rechazo dice "La seguimos en sombra…".
  - **Para la revisión del 2027-02-09:** si las rechazadas rinden más que las abiertas, el límite cuesta; si alguna medida guardada (confianza, Fibonacci `fib_*`, OB a favor) separa ganadoras de perdedoras, pre-registrar una regla de prioridad y validarla. Hacen falta ≥ 30 por grupo.
- **Gráficos con el diseño de TradingView** (pedido del usuario: "como un análisis en TradingView"; eligió tema oscuro y todos los gráficos): señal, operación cerrada (detallado y temporalidades), temporalidades y reporte diario. Fondo #131722, velas #26a69a/#ef5350, rejilla tenue en los dos ejes, **escala de precios a la derecha**, etiqueta del último precio sobre la escala, **marca de agua** con símbolo y temporalidad, encabezado arriba a la izquierda ("USD/JPY · 5 · Dukascopy  A… Máx… Mín… C… +x (+y %)") y valores de EMA 50/200 debajo (`charts.tv_header`, `HEADER_ROOM` deja espacio arriba). Resistencias #f23645, soportes #2962ff, liquidez #ba68c8, Fibonacci #e0b23a. Los **correos siguen claros** (`PAGE_*` en `charts.py`); solo las imágenes son oscuras. Leyendas actualizadas ("naranja" → "rojo").
- **Alarmas en tiempo real** (`monitoring/src/live_alerts.py`, hilo propio; pedido del usuario tras el bombardeo de EE. UU. a Cuba del 28/12: "¿cómo hacemos que el sistema se entere?"). Solo avisan y marcan; no operan:
  - **Alarma de mercado** (cada 5 min, velas de 1 min de Dukascopy, sin clave): rango de los últimos 10 min ≥ 4× la mediana de los rangos de 10 min de las últimas 24 h de mercado abierto (y ≥ 10 pips; oro ≥ 3 USD), **salto de apertura** tras > 2 h cerrado, o spread ≥ 4× la mediana y ≥ 2× el típico (no en el cambio de día de 5 p. m. de Nueva York). Un aviso por hora por instrumento (solo spread: uno cada 6 h). Calibrado con 5 días reales: 0 avisos en oro, 7 en USD/JPY (incluida la reacción del lunes 28 a la 01:10–02:25 UTC), y el spread de Navidad ya no repite cada hora.
  - **Vigía de noticias** (cada 20 min, `ANTHROPIC_API_KEY`): titulares nuevos de las últimas 2 h (mismas fuentes RSS del resumen), sin repetir (Redis 2 días); Claude (`NEWS_ALERT_MODEL`, por defecto Opus 5.5 con esfuerzo bajo, ~0.5–1 USD/día; Haiku 5.5 lo abarata) devuelve solo los de impacto alto fuera de calendario. Aviso "📰 NOTICIA DE IMPACTO ALTO" con instrumentos ↑/↓/↕.
  - Las dos quedan en `risk_events` (`market_alarm` / `news_alert`) y dejan una marca en Redis (1 h / 2 h). La **señal** que sale con una marca activa lo dice arriba ("⚡ OJO…" / "📰 OJO…") y guarda `alarma_mercado` / `noticia_alta` en `signal_context.flags` para medir en la revisión del 2027-02-09 si esas señales salen peores (hipótesis: "no abrir X min tras una alarma", a pre-registrar solo si los datos lo apoyan).
  - Config nueva en `.env.example`: `ENABLE_MARKET_ALARM`, `MARKET_ALARM_INTERVAL_MIN`, `MARKET_ALARM_FACTOR`, `ENABLE_NEWS_ALERTS`, `NEWS_ALERT_INTERVAL_MIN`, `NEWS_ALERT_MODEL`, `NEWS_ALERT_METHOD`. El vigía con Claude no se probó contra la API real (sin clave en DESKTOP-QQ3KOCN): revisar en el log del servidor "Alarmas en tiempo real: mercado sí … noticias sí".
- **Vigía de noticias gratis por palabras clave** (el usuario prefirió no comprar la clave de la API por ahora). `NEWS_ALERT_METHOD=auto` (por defecto): con `ANTHROPIC_API_KEY` lee Claude; sin clave, `classify_keywords` busca palabras de impacto alto en los titulares (conflicto armado: airstrike, missile, invasion, "strikes on"…; sanciones o aranceles nuevos; banco central fuera de calendario: emergency rate, intervenes…; crisis financiera: bank collapse, bankrupt, trading halt…; catástrofe). Palabras completas y frases concretas ("Fed strikes hawkish tone" no cuenta) y exclusiones ("price war", "intervention risks", "shrug off"). Instrumentos solo por mención (BoJ/yen → USD/JPY…; en conflicto, catástrofe o crisis también el oro), siempre "↕" (sin dirección). Máximo 3 por vuelta y una sola vez por tipo de noticia durante las 2 h de la marca. El aviso dice que es por palabras, sin IA. Probado con 67 titulares reales de 72 h: 4 coincidencias, todas reales (3 sobre el ataque a Cuba y la subida de aranceles a Canadá); llegando juntas serían 2 avisos por la regla de las 2 h. Las falsas alarmas de la primera prueba ("intervention risks", "markets shrug off") quedaron excluidas.
- **Vencimiento de las órdenes limitadas en hora de XM** (el usuario pone las de práctica OB como pendientes en MT5 y vio "unas 17 horas": el plazo cuenta 48 velas H1 desde que se formó el OB, no desde la señal). El bloque "👁 EN METATRADER" trae "⌛ Vencimiento en MT5: Especificado → 30.12.2026 17:00 (hora del servidor de XM)" (`bidask.mt5_expiry`, UTC+2 invierno / UTC+3 verano con `server_utc_offset_seconds`). Sin vencimiento MT5 la deja abierta para siempre. Ya existía el aviso "⌛ Orden limitada vencida" como respuesta a la señal, pero solo para las aceptadas: las rechazadas por cupo no se siguen (solo en sombra).
- **Señal en tarjeta corta** (el usuario: "me aburro de ver tanta información sobre las velas; quiero algo puntual"; eligió "Telegram en dos mensajes"). `signal_card.py`: ~10 líneas con tipo, instrumento, estrategia y cuenta; entrada, stop, objetivo (R); lote si hay saldo; vencimiento en MT5; dónde se activa con las velas (Ask); spread alto; alarmas; por qué en una línea; a favor / en contra (3 como mucho); cuánto falta para la entrada. Los 3 TP con TP2 marcado "← aquí cierra el sistema" (en la primera versión solo salía el TP2; lo notó el usuario). Telegram: la tarjeta es el pie del gráfico y el detalle de siempre (58 líneas) va como **respuesta** en un segundo mensaje (`send_long`, partido en trozos de 4096 por líneas; antes se cortaba a 4096). Correo: tarjeta arriba, "DETALLE" abajo. Nada de lo que se guarda para febrero cambió.
- **Gráficos en 4K** (el usuario: "al hacer zoom pierde demasiada calidad; quiero una imagen tipo 4K"): `DPI` 170 → 350, 3850×2310 px (~0.5 MB), mismas proporciones. Telegram reduce toda FOTO a 2560 px y la pasa a JPEG, así que los gráficos de señal, operación cerrada y temporalidades van además como **archivo PNG sin compresión** ("🔍 Gráfico en 4K…", `send_document`, respuesta a la foto; si falla, el aviso sigue). En el correo van en 4K.
- **El detalle de Telegram también se acortó** (el usuario pegó el segundo mensaje: "sigue siendo mucho texto"; repetía la tarjeta y listaba 9 order blocks). Ahora la respuesta es un **CONTEXTO** de ~7 líneas que no repite nada de la tarjeta (`signal_card.context_lines`): tendencia por temporalidad con flechas, OB donde entra, liquidez más cercana arriba/abajo, objetivo natural, Fibonacci de 4 h o diario y spread actual. El análisis completo queda **solo en el correo**.
- **Redeploy de la noche verificado** (log pegado por el usuario): 5 servicios UP, "noticias sí, con palabras clave". FXStreet responde 403 al RSS desde el servidor (quedan Investing y CNBC; pendiente reemplazarla). Cada redeploy reentrena los 3 modelos (P13: falta el volumen `/app/models` en Dokploy; se le explicó al usuario cómo crearlo).
- **Señales de práctica OB repetidas en cada redeploy** (arreglado): la estrategia recordaba los OB ya avisados solo en memoria; tras el redeploy de las 23:29 UTC repitió EUR_USD venta 1.06692 y USD_JPY compra 162.2825, el gestor las rechazó por "posición activa" y esos rechazos entraban al seguimiento en sombra. Ahora al arrancar lee de `signals` los OB avisados en los últimos 10 días (`load_sent_obs` + `OrderBlockPracticeStrategy.remember`, claves en UTC). Log: "Práctica OB: N order blocks ya avisados antes del arranque". Ojo en febrero: los rechazos "par_ocupado" de práctica OB del 2026-12-29 23:29 UTC son duplicados, no señales nuevas.
- **Canal de Telegram para compañeros** (`monitoring/src/channel.py`, `TELEGRAM_CHANNEL_ID`; el usuario creó el canal, ID `-1005970880713`, bot como administrador). Recibe: la señal con la tarjeta **sin lote ni saldo** y con "🎓 Práctica en cuenta demo · no es recomendación de inversión", el archivo 4K y el contexto; como respuesta a la señal: "✅ SE ACTIVÓ", "⛔ DESCARTADA" (sin el motivo interno) y "⌛ VENCIDA… cancélala en MT5"; el cierre con sus gráficos; y las alarmas de mercado y noticias (`Fanout`). Solo el chat privado: lote, saldo, rechazos detallados, salud, reportes, balances. Los ids de mensajes del canal se guardan en Redis con prefijo `canal:` (`PrefixedStore`). Sin la variable, todo igual que antes.
- Redeploy de las 23:43 UTC: "Canal de Telegram para compañeros activo" ✓ y "Práctica OB: 7 order blocks ya avisados" ✓ (sin señales repetidas). El usuario creó el volumen `/app/models` justo antes: ese redeploy entrenó y guardó los modelos; **verificar en el próximo redeploy** que ya no salga "No hay modelo… se entrena" (cierra P13).
- `scripts/probar_canal.py`: manda una prueba a tu chat y al canal y explica el error de Telegram en español (chat not found, sin permiso de publicar…). Sin token en DESKTOP-QQ3KOCN: correr en la terminal del contenedor (`python scripts/probar_canal.py`). Alternativa sin redeploy: `https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=-1005970880713&text=…` en el navegador.
- La orden limitada #72 (USD_JPY, señal de antes del canal) venció a las 00:00 UTC del 30/12: el aviso llegó al chat suelto (sin responder a su señal) y no al canal. Arreglos: (1) el execution-engine manda `order_id` en la alerta `limit_expired` y el monitoring busca la señal por la orden (`reply_for_event`), así el aviso responde a su señal; (2) el canal solo publica avisos (activó / descartada / vencida) de señales que **sí se publicaron allí** (sin `reply_to` no publica). Pendiente: confirmar que el bot puede publicar en el canal (prueba del navegador con el token real; el usuario probó con el texto "TU_TOKEN" literal → 404).
- Prueba del canal desde el navegador: `"ok":true`, publicó en «Trading_señales» (`type: channel`). El usuario pegó el token del bot en el chat; se le recomendó revocarlo con @BotFather y decidió no hacerlo.
- **Gráfico limpio de la señal** (`plot_signal_clean`; pendiente desde que el usuario pidió "entender bien los gráficos"): velas, EMA, entrada / stop / TP1–TP3, la marca de activación con el Ask, **solo el order block de la señal** (`signal_ob`: el de la práctica OB o el `ob_favor` del modelo) y la resistencia y el soporte más cercanos a la entrada (`nearest_zones`, nombrados por su posición: arriba resistencia, abajo soporte). Va a Telegram, al canal y arriba del correo. El gráfico de antes (Fibonacci, liquidez, todos los OB, techo/piso 24 h, anatomía de la vela) pasa a ser el **gráfico de estudio**, solo en el correo junto al detalle.
- 394 tests pasan.
- **Siguiente paso:** commit + push y redeploy; en el log debe aparecer "Alarmas en tiempo real: mercado sí … noticias sí, con palabras clave"; ver en la próxima señal el diseño TradingView, el bloque Bid/Ask y el Fibonacci; el próximo balance semanal ya trae las rechazadas desde hoy,  el círculo de color, la franja y los OB, y que la orden abierta/cerrada llegue como respuesta a la señal. Esperar el cierre de las dos ventas de oro para ver el gráfico detallado.

## 2026-12-27/28 (log más limpio, gráfico detallado de operaciones) · DESKTOP-QQ3KOCN

- El usuario pegó el log del servidor (domingo, mercado cerrado): todo sano; las últimas velas de forex son del 25/12 07:00 UTC y del oro del 24/12 18:00 UTC (cierres de Navidad). Semana de fiestas: volumen ~30–40 % menor del 22 al 31 de diciembre (15 años de H1); lo normal vuelve desde el 5 de enero.
- Cada línea salía dos veces: algo configura el logger raíz y los nuestros propagaban. `get_logger` ya no propaga (`shared/logger.py`). Las líneas "DUKASCRIPT: current timestamp" (cada 40 s) se ocultan con un filtro que deja pasar solo avisos y errores de la librería (`shared/dukascopy.py`; la librería resetea su nivel a INFO en cada descarga). El test de OANDA que lee el log activa la propagación solo para él.
- 335 tests pasan.
- **Gráfico detallado de cada operación cerrada** (pedido del usuario, para aprender): `trade_chart.py`. (1) Recorrido: ★ lo más a favor y lo más en contra, TP1/TP3 con "✓" o cuánto faltó. (2) Análisis SMC al entrar dibujado (order blocks, liquidez pendiente, BOS/CHoCH de 1 h y 15 min, FVG), **recalculado con las velas cerradas antes de la entrada** (sin mirar el futuro). (3) Notas numeradas en el gráfico con su texto abajo y en el mensaje ("LO QUE MUESTRA EL GRÁFICO"): por qué entró, hasta dónde llegó, qué había en el camino, qué liquidez barrió y qué pasó en las 12 velas después de cerrar. (4) Segunda imagen con diario, 4 h, 1 h y 15 min y la operación marcada. Correo y Telegram (la segunda imagen va como otra foto). Si el detallado falla, sale el gráfico simple de siempre. Probado con la venta de EUR/USD del 24/12 (datos reales de Dukascopy): las notas coinciden con el "AL ENTRAR" guardado.
- **Siguiente paso:** push y redeploy; comprobar que el log sale sin duplicados y que la próxima operación cerrada trae las dos imágenes.

## 2026-12-23 (hipótesis del techo de 24 h, velas largas, recomendación DEMO/REAL) · DESKTOP-QQ3KOCN

- El usuario vio una compra de práctica en EUR_USD H1 (22/12, entrada 1.06987, SL 1.06753 = 23.3 pips, TP2 1.07336). Llegó **después del segundo impulso**, justo tras una mecha superior larga que rechazó el techo de 24 h (1.07199); al rato el precio iba ~8 pips en contra. El primer impulso (lunes 21, desde el soporte ~1.0670 / OB 15 min) sí habría dado 35–40 pips.
- Se habló de cerrar antes "a lo seguro": con el mismo stop, objetivos chicos exigen acertar mucho más (15 pips → >61 %, 10 pips → >70 %, sin spread). **No se cambia nada** por una operación.
- **Hipótesis (sin pre-registrar, no se ha medido):** las compras que salen poco después de un rechazo en el techo de 24 h (y, simétrico, las ventas tras un rechazo en el piso de 24 h) rinden peor que el resto. Falta definir antes de mirar datos: qué es "rechazo" (p. ej. mecha superior ≥ X veces el cuerpo tocando el techo), cuántas velas antes de la señal cuenta, qué estrategias e instrumentos, y la regla de decisión. Sumaría combinaciones al Bonferroni.
- **Conteo de velas H1 largas** (≥ 2× el ATR de las 14 anteriores, 15 años, solo descriptivo; script en el scratchpad, no en el repo): EUR_USD 13.5/semana (mediana 28 pips), USD_JPY 8.7 (33 pips), oro 10.3 (8.6 USD). Mitad suben y mitad bajan; ~1/3 cierran con mechas grandes. Se concentran 07:00–09:59 Ecuador (Nueva York + datos de EE.UU.; oro 50 %) y 02:00–03:59 (Londres; EUR_USD 27 %). El primer viernes 7:00–8:30 da vela larga en 51–63 % de los casos. Conclusión: previsibles en **cuándo**, no en **hacia dónde**. El usuario propuso scalping con ellas: se desaconsejó (costos y deslizamiento en noticias, la demo no los muestra, no hay datos M1 para medirlo).
- **Velas de 1 minuto en días de noticias** (2024-11 a 2026-11, Dukascopy M1 en `data/`, script en el scratchpad; solo descriptivo). Noticia = la vela de las 8:30 NY (7:30 Ecuador) recorre ≥ 4× lo normal: ~1 de cada 4 días hábiles. Esa vela mide ~15 pips EUR_USD, ~21 USD_JPY, ~10 USD oro (normal 1.5–2). Entrando a las 8:31 a favor de la primera vela, a los 15–60 min sigue a favor ~50 %: **moneda al aire**. Scalp ±5 pips sin costos: EUR_USD 54/43, USD_JPY 60/38; oro ±2 USD 42/58. Con spread y deslizamiento de XM no queda ventaja. **Solo el empleo (1.er viernes)** se vio mejor (EUR_USD ±5: 79/21; oro ±4: 75/25), pero son 12–14 casos y se hicieron muchas comparaciones: puede ser azar. **Hipótesis para febrero:** "en el dato de empleo, seguir la primera vela de 1 minuto", a pre-registrar y medir con 15 años de M1 (~180 casos) y costos de XM.
- **Recomendación de cuenta en cada señal** (pedido del usuario, para comparar): línea "CUENTA RECOMENDADA: DEMO/REAL (motivo)" en correo y Telegram. Regla en `config.yaml` (`recomendacion_cuenta`), fail-closed: REAL solo si la fecha es ≥ `real_desde` (2027-02-09), la estrategia está en `estrategias_real` (solo con VENTAJA CON EVIDENCIA; hoy vacía) y el lote mínimo cabe. Hoy todas dicen DEMO. Solo texto. `account_advice` en `email_alerts.py`; tests en `test_my_lot.py`.
- **Siguiente paso:** el usuario enviará la captura del resultado de esta señal (un ejemplo, no prueba nada). En la revisión del 2027-02-09: decidir si se pre-registra en `config.yaml` y se mide con 15 años de H1.

## 2026-12-20 (examen de reentrenamiento, solo medición) · DESKTOP-QQ3KOCN

- El usuario quiere que el sistema **aprenda**. Hasta hoy solo medía: el modelo se entrenó una vez y en cada redeploy se reentrena sin examen.
- **Examen de reentrenamiento trimestral** (reglas fijadas antes de verlo en `config.yaml`, `reentrenamiento`): campeón = modelo sin reentrenar (datos hasta el inicio del trimestre pasado); retador = con 3 meses más de datos; examen = cada hora del trimestre que ninguno vio. Se compara el error de sus probabilidades (Brier) con IC 95 % por semanas: EL NUEVO ACIERTA MÁS / MENOS / SIN DIFERENCIA CLARA. **Nunca cambia el modelo en vivo**; no suma combinaciones al Bonferroni.
- En el servidor lo lanza el monitoring (proceso aparte, `ENABLE_RETRAIN_EXAM`) a los 4 días de terminar cada trimestre; guarda en `retrain_exams` (**esquema v7**) y avisa por Telegram y correo. A mano: `python scripts/examen_reentrenamiento.py [--trimestre 2026-T3] [--datos-locales]`.
- Primer examen con los datos de esta PC (2026-T3, julio–septiembre): **SIN DIFERENCIA CLARA en los tres**. El reentrenado se equivoca un poco menos en todos, pero dentro del azar. Ninguno de los dos sabe más que "adivinar el promedio" (de −1 % a +1.4 %): coincide con P16. Informe en `reports/20261220_2332_reentrenamiento_2026-T3/`.
- El aviso incluye **las horas en que el reentrenado habría operado** (pedido del usuario): horas seguidas del mismo lado juntas en tramos, qué pasó (objetivo / stop / ninguno), R aproximado y si el modelo actual también habría operado. Telegram: resumen + un mensaje por instrumento (hasta 8 tramos); el correo y el informe llevan todos.
- Antes de esto: el pull falló por cambios locales (pre-registro `order_block` del 2026-12-13); quedaron en un stash porque el remoto ya traía `ob_filtro_h4` y el arreglo del vencimiento.
- **Siguiente paso:** commit + push y redeploy. En el log debe salir "✅ Esquema de la BD al día" (v7) y "🎓 Lanzando el examen de reentrenamiento 2026-T3"; luego llega el aviso. En la revisión del 2027-02-09: decidir si el reentrenado reemplaza al modelo cuando acierta más (pre-registrar esa regla) y arreglar P13 para que el modelo en vivo quede fijo entre exámenes.

## 2026-12-14 (prueba del filtro de 4 horas, preparada sin correr) · DESKTOP-RQRNV1C

- El usuario vio subidas del oro que el sistema no tomó. Entre el 24/11 y el 14/12 la tendencia de 4 h nunca fue alcista, así que la práctica OB solo dio ventas (5); sin el filtro habría dado también 4 compras. No se calculó si ganaban.
- **Pre-registrado** en `config.yaml` (`ob_filtro_h4`): práctica OB con y sin filtro de 4 h, cartera de EUR_USD, USD_JPY y XAU_USD, 15 años de H1, con la decisión fijada de antemano (quitar / mantener / sin conclusión). Son las combinaciones 43 y 44 (p < 0.00114).
- Código: `backtesting/src/ob_filtro.py` y `run_ob_filtro_h4.py`. Un test comprueba que sus señales son idénticas a las de la estrategia en vivo. **No se ha corrido con datos reales**: el script se niega antes del 2027-02-09 (plan del 2026-11-09) salvo `--adelantar`.
- **Error corregido en la práctica OB en vivo**: si la señal salía en la primera vela tras el fin de semana, la orden vencía ~3 meses después (tomaba 49 h como duración de una vela). Ahora vence a las 48 horas, y no se avisa un OB que ya las cumplió. El 13/12 ningún OB de EUR_USD, USD_JPY ni XAU_USD terminó en esa vela.
- 317 tests pasan.
- **Siguiente paso:** commit del pre-registro antes de correr; el usuario decide si se adelanta o se espera a febrero.

## 2026-12-14 (tu lote en cada señal) · DESKTOP-RQRNV1C

- Cada señal (correo y Telegram) trae el lote para el saldo del usuario: `MY_BALANCE_USD` (0 = no se muestra) y `MY_RISK_PCT` (1 por defecto), en Dokploy. `lot_for_risk` (`shared/fx.py`) redondea hacia abajo al 0.01; si ni el mínimo cabe en el riesgo, el mensaje recomienda no tomarla. Solo texto: no cambia el tamaño que opera el sistema.
- El aviso de orden abierta aclara que su tamaño es el de la cuenta simulada.
- Usa los contratos habituales (100.000 / 100 oz / 1 BTC): el usuario debe confirmarlos en XM (las cuentas Micro usan otros).
- **Siguiente paso:** poner `MY_BALANCE_USD` en Dokploy; push y redeploy.

## 2026-12-14 (medición del hueco FVG en la práctica OB) · DESKTOP-RQRNV1C

- Idea tomada de la descripción de un video de Justin Bennett (https://youtu.be/K-Vlf4ETBAE; no se pudieron leer los subtítulos). `impulse_gap` (`shared/smc_core.py`): ¿el impulso del OB dejó un hueco entre la vela OB y la siguiente al fin del impulso? Se guarda en la señal (`metadata.ob.fvg`, `impulso`), se dice en el mensaje y el balance semanal compara el R con y sin hueco. **Solo medición: no cambia las entradas.**
- Cuando la señal sale justo al terminar el impulso falta una vela para saberlo (~47 % de los casos): el balance lo completa con las velas de la BD.
- Conteo del último año (sin mirar resultados): **317 de 354 OB (90 %) tienen hueco**, porque ya se exige un impulso ≥ 2 ATR. El grupo "sin hueco" crece ~3 al mes entre los 4 instrumentos: llegar a 30 tardará alrededor de un año o más. Como filtro cambiaría poco.
- 293 tests pasan. La consulta nueva no se probó contra un Postgres real.
- **Siguiente paso:** push y redeploy con `BTC_USD` en `FOREX_PAIRS`.

## 2026-12-14 (Bitcoin en la práctica OB) · DESKTOP-RQRNV1C

- El usuario no quiso esperar a la revisión de febrero para Bitcoin. **BTC_USD entra solo en la práctica OB** (simulación), con las mismas reglas y sin haber visto resultados: `practica_ob.instrumentos` en `config.yaml`. No hay modelo de Bitcoin, así que no sale en la práctica de las horas de `REPORT_TIMES`.
- Datos: Dukascopy da BTC/USD H1 las 24 horas, también el fin de semana (spread mediano de 60 días: 50 USD). Costes fijados: spread 60 USD, slippage 10. Las reglas dan ~10 órdenes al mes (382 días, solo conteo), con stop mediano de ~440 USD.
- Las unidades son enteras en la BD y 0.20 BTC quedaba en 0: una unidad de BTC es 0.01 BTC (`shared/fx.py`, `quote_to_usd_rate` lo descuenta). Sin cambio de esquema. MT5 no está soportado para BTC (allí el contrato es 1).
- Salud del sistema: a Bitcoin se le exigen velas también el fin de semana.
- Ojo: el máximo de posiciones (`MAX_OPEN_POSITIONS=3`) cuenta para el grupo OB; con 4 instrumentos, la cuarta orden simultánea se rechaza con aviso. No se cambió.
- 290 tests pasan.
- **Siguiente paso:** push, añadir `BTC_USD` a `FOREX_PAIRS` en Dokploy y redesplegar; comparar el spread con el de XM. Propuesto: pre-registrar el modelo de Bitcoin (sería la prueba 43).

## 2026-12-14 (3 TP en cada señal) · DESKTOP-RQRNV1C

- Pedido del usuario: 3 TP por señal (una operación casi tocó el TP y se devolvió). `shared/targets.py`: TP1 = 1R, TP2 = objetivo de la estrategia (1.5R modelo y práctica, 2R práctica OB), TP3 = 3R. Salen en el mensaje (correo y Telegram) y en el gráfico.
- **La ejecución no cambia:** todo se cierra en TP2. No hay cierres parciales; serían otra regla de salida y habría que validarla antes.
- Se mide: el aviso de cierre en stop dice cuánto avanzó antes de devolverse, y el balance semanal muestra por tipo cuántas tocan cada TP, los R por operación si se cerrara todo ahí, y cuántas perdedoras habían tocado TP1. Se calcula de las velas en BD, así que incluye las operaciones ya cerradas.
- **Order blocks marcados en cada señal** (pedido del usuario): antes solo se dibujaba el de 1 hora si estaba a < 3 ATR. Ahora se listan y se dibujan los vigentes de D, H4, H1 y M15 más cercanos (hasta 3 por encima, 3 por debajo y los que contienen el precio), con temporalidad, zona y si ya fueron tocados. Los que quedan fuera del rango del gráfico salen solo en el texto. No cambian ni la definición del OB ni lo que se guarda para medir.
- Candidato a probar (espera respuesta del usuario): breaker block en backtest, comparado con el OB normal.
- 285 tests pasan. La consulta nueva del balance no se probó contra un Postgres real.
- **Siguiente paso:** commit + push y redeploy; con ≥ 30 operaciones por tipo, decidir si se prueba en backtest el cierre por partes.

## 2026-12-11 (órdenes limitadas y práctica OB) · DESKTOP-RQRNV1C

- El usuario pidió entrar en el order block con órdenes limitadas. Hecho **solo en simulación** (DRY_RUN): MT5 las rechaza hasta implementarlas y probarlas con órdenes pendientes reales.
- **Práctica OB** (`strategies/order_block.py`, estrategia `practica_ob`, reglas fijas en `config.yaml` → `practica_ob`): OB sin tocar de 1 hora a favor de la tendencia de 4 h, orden limitada en el borde, stop al otro borde + 0.1 ATR, objetivo 2R, vence a las 48 velas del OB. Se activa sola con `ENABLE_OB_PRACTICE=true` (por defecto) y DRY_RUN, además de `ACTIVE_STRATEGIES`. Con datos del último año: ~6 órdenes/mes por instrumento.
- Circuito: señal con `order_type=limit` y `expires_at` → risk-manager (grupo propio) → execution-engine la deja `working` → la reconciliación la llena (aviso de orden ejecutada) o la cancela al vencer (aviso "orden limitada vencida"). **Esquema v6**: estado `working` e índice de una por par con tres grupos.
- Detector de OB movido a `shared/smc_core.py` (lo usan monitoring y strategy-engine).
- Balance semanal: "Práctica OB (orden limitada)" aparte; no entra en el chequeo de probabilidad.
- Ojo (no corregido): el risk-manager rechaza señales con más de ~2 h desde la apertura de su vela. Si Dukascopy llega con 3 h de atraso (medido desde esta PC el 2026-12-07), se rechazan también las del modelo. Lo dirá la medición del atraso.
- 273 tests pasan. No se pudo probar `init.sql` contra un Postgres (no hay Docker en esta PC): revisar en el log del redeploy que `init_db` aplique la versión 6 sin avisos.
- **Siguiente paso:** commit + push y redeploy; ver la primera señal "LIMITADA" y su llenado o vencimiento.

## 2026-12-07 a 2026-12-10 (balance semanal, sin reporte diario) · DESKTOP-RQRNV1C

- El usuario casi no lee los reportes diarios; le interesan las señales. **`SEND_DAILY_REPORT=false`** (nuevo): no se envía el reporte, pero a las horas de `REPORT_TIMES` se sigue abriendo la práctica. **Hay que ponerlo en Dokploy.**
- **Balance semanal de señales** (`weekly_balance.py`, domingo 16:00 local): responde "¿el sistema funciona?" en R, con modelo y práctica separados, chequeo de si las de mayor probabilidad rinden más y comparación con el backtest. Se le explicó al usuario que el modelo no aprende de sus operaciones (se entrenó una vez); el balance mide si lo aprendido se cumple en vivo.
- Gráfico de señal: el título ahora dice la temporalidad ("velas de 1 hora"). Las prácticas salen solo a las horas del reporte; las del modelo, al cierre de cada vela H1.
- Datos: medido el retraso de Dukascopy desde esta PC: ~3 h (incluso ticks), es el servidor gratuito. En producción el 2026-11-26 llegaba en minutos (el "~4 h" anotado antes era un error). **Medición continua del retraso** (`shared/data_lag.py`): cada vela nueva anota cuánto tardó en llegar; el balance del domingo lo resume por par. Con 1–2 semanas se decide si Dukascopy sirve o hace falta MT5.
- **Análisis por temporalidad en cada señal** (`smc.py`, pedido del usuario: las señales no explicaban OB, liquidez, entrada ni temporalidad). Definición acordada el 2026-12-10 (docstring de `smc.py`). D, H4, H1 y M15: tendencia, BOS/CHoCH, OB, FVG, zona, liquidez y barridos; entrada y a favor / en contra. Dibujado en el gráfico, guardado en `signal_context` (**esquema v5**, lo aplica `run_all.py` al desplegar) y repetido en el aviso de cierre ("AL ENTRAR"). El balance semanal compara el R con y sin OB / barrido / D+H4 a favor. Solo medición: el modelo no lo usa. Hoy (datos de esta PC) ningún par tenía un OB de 1 hora cerca del precio: con esta definición estricta no aparecen en cada señal.
- Pendiente del OB: backtest del OB como estrategia propia y prácticas "OB" en vivo, cuando el balance muestre algo.
- 263 tests pasan.
- **Siguiente paso:** push y redeploy (verificar en el log `init_db` que aplicó la versión 5); revisar la próxima señal (análisis + gráfico) y el primer balance del domingo 2026-12-13.

## 2026-11-25 a 2026-12-07 (temporalidades, reintento del reporte, ideas a futuro) · DESKTOP-RQRNV1C

- **Correo de señal con tendencias por temporalidad** (`signal_chart.py`): diario, 4 horas y 1 hora con la regla del reporte y cuántas están a favor de la operación. Solo contexto: el modelo sigue usando solo H1 (features `base`); las temporalidades mayores ya se probaron en P16 y no mejoraron.
- **Pre-registrado para la revisión del 2027-02-09** (`config.yaml`, `filtro_temporalidades`): el modelo solo opera a favor de la tendencia de 4 horas y diaria. No correr antes; serían 42 combinaciones (p < 0.00119). Falta programar `run_filtro_temporalidades.py`.
- **2026-11-26 no llegaron los reportes** (sistema UP en el log). Probable causa: el formato de `EMAIL_RECIPIENT` (corregido después en `fa1d62b`). Además, **reintento del reporte** (`main.py`, `daily_report.py`): si falla el correo se reintenta solo el correo; si falla al armarse, el reporte completo cada 5 min (3 veces); si no sale, aviso por Telegram.
- Hablado con el usuario: **scalping** no por ahora (ya perdió en M5/M15 por costes y Dukascopy llega con horas de atraso). **Order block** y el registro de patrones quedan como ideas a futuro en DIAGNOSTICO.md, sección 4 (solo medición).
- Noticias por Telegram ("radar" cada ~2 h, solo noticias nuevas de impacto alto: conflictos, bancos centrales, Trump): propuesto, **pendiente** de que el usuario decida la frecuencia y cree `ANTHROPIC_API_KEY` (también la necesita el resumen del reporte).
- Esta computadora: `.venv` creado e instalado. 246 tests pasan.
- **Siguiente paso:** push; verificar en el próximo reporte la sección "TEMPORALIDADES" y que llegue por correo y Telegram.

## 2026-11-24 (dashboard web, solo lectura) · DESKTOP-QQ3KOCN

- Dos repos nuevos al lado de este (aún sin GitHub ni commits): `../trading-dashboard-api` (NestJS 11) y `../trading-dashboard-web` (React 19 + Vite, gráficos con lightweight-charts). Este repo no cambió.
- **Solo lectura**: la API abre cada sesión de Postgres con `default_transaction_read_only=on` y se recomienda el usuario `dashboard_ro` (`trading-dashboard-api/sql/usuario_solo_lectura.sql`). Redis con `XREAD` simple, **sin grupos de consumidores**: no le quita mensajes al risk-manager ni al monitoring.
- Login de un usuario (hash bcrypt en el entorno, cookie httpOnly). Pantallas: gráfico con herramientas de dibujo y "lo que ve el modelo", hora por hora, operaciones y rendimiento (modelo / práctica / prueba y sim / MT5 siempre separados).
- La traducción de factores a palabras está copiada de `_factor_text` (`daily_report.py`) en `trading-dashboard-web/src/lib/factors.ts`: si cambia allá, cambiarla allá también.
- **Siguiente paso:** crear los repos en GitHub, ejecutar el SQL del usuario de solo lectura y desplegar ambos en Dokploy (instrucciones en cada README). Pendiente: calibración en vivo en el dashboard (portar `review.py`).

- Medido el movimiento promedio por hora de Ecuador (H1, 2021-2026): las 05:00 es hora tranquila (EUR_USD 107, oro 86, con 100 = promedio); lo más movido es 07:00–10:00 y la apertura de Londres (02:00–03:00). Detalle en DIAGNOSTICO.md, sección 3.
- Para medir las 5:00 sin tocar código: `REPORT_TIMES=01:30,05:00,08:00` en Dokploy (decide el usuario). La práctica de cada turno queda con su hora de apertura para compararla en febrero.
- `EMAIL_RECIPIENT` acepta varios correos separados por coma (todos los avisos y reportes llegan a todos).
- P19 añadido al diagnóstico (la práctica bloqueaba al modelo; esquema v4 pendiente de verificar en el log del redeploy).

## 2026-11-23 (el porqué de cada señal) · DESKTOP-RC7UDV1

- Despliegue confirmado: el correo de orden ya llega como "ORDEN ABIERTA".
- **Correo de señal con "POR QUÉ"** (`signal_message` en `services/monitoring/src/email_alerts.py`): confianza explicada en palabras, niveles redondeados con la distancia en pips o USD/oz, y los 3 datos que más movieron la probabilidad del lado elegido (↑ a favor / ↓ en contra, misma descomposición de LightGBM que "Lo que más pesó" del reporte). La práctica aclara que no llega al umbral. Dice también lo que el modelo NO mira (noticias, soportes/resistencias dibujados, otros mercados).
  - Los datos viajan en `metadata.por_que` de la señal (modelo: `ml_strategy.py`; práctica: `practice.py`) y quedan guardados en `orders.metadata`.
  - Solo presentación: el modelo, el umbral y las reglas no cambian.
- **Gráfico en el correo de señal** (`services/monitoring/src/signal_chart.py`): últimas 72 velas con techo y piso de 24 h, las 2 resistencias y soportes más cercanos (máximos/mínimos de giro de 120 velas agrupados a media vela típica, con número de toques), EMA 50/200, la operación (entrada, SL, TP) y la última vela señalada (cuerpo y mechas). El texto explica cada nivel con su distancia, avisa si hay una resistencia/soporte antes del objetivo y qué significa la última vela (rechazo arriba/abajo, indecisión). Trae una guía "Cómo leer el gráfico" con imagen (partes de una vela, velas de rechazo/indecisión/dominio, soporte y resistencia y cómo un techo roto pasa a ser piso). Es ayuda visual para entrenar el ojo: el modelo no usa estos niveles. Si no hay velas, sale el texto sin gráfico.
- **Fallo arreglado (esquema v4)**: el 23/11 a las 04:00 una señal del modelo en XAU_USD llegó como "Alerta de riesgo": el risk-manager la aprobó (la práctica no bloquea al modelo), pero el índice único `ux_orders_un_activo_por_par` de la BD solo permitía una orden activa por par y ya había una práctica abierta en el oro. Ahora el índice es `ux_orders_un_activo_por_par_grupo`: una orden activa por par para el modelo y otra aparte para práctica/prueba. `run_all.py` lo aplica al arrancar (en el log: "✅ Esquema de la BD al día"). Un test compara la lista del índice con `SIDE_STRATEGIES`.
- Decidido con el usuario: no se agregan instrumentos (Bitcoin, índices) hasta la revisión de febrero.
- 232 tests pasan.

## 2026-11-17 (historial, desafío de cuenta pequeña y tiempo de respuesta) · DESKTOP-RC7UDV1

- Primera práctica cerrada: VENTA EUR_USD al 39 %, +29.6 pips, +$145.04 (+1.49 R). Las diferencias de precio entre el correo de señal y el de cierre son el medio spread del simulador (SL/TP se mueven igual; distancias idénticas).
- **Tiempo de respuesta medido**: Dukascopy publica la vela H1 ~12 s después del cierre; el collector consulta cada 15 s, así que la señal sale ~1 min después del cierre de la vela.
- Reporte: **historial de operaciones cerradas** (modelo y práctica, con confianza, lote, resultado y R) y **desafío de cuenta pequeña** (`services/monitoring/src/challenge.py`): cómo iría una cuenta de `CHALLENGE_START_BALANCE` ($20) que copiara esas operaciones arriesgando `CHALLENGE_RISK_PCT` (5 %) con interés compuesto, hitos hasta `CHALLENGE_TARGET` ($300) y el lote necesario (marca "Micro" si es < 0.01). Solo cálculo: no abre órdenes.
- 216 tests pasan.

## 2026-11-18 (noticias del mundo con Claude) · DESKTOP-RC7UDV1

- **"🌍 Lo que está moviendo el mundo"** en el reporte (`services/monitoring/src/news_digest.py`): titulares de las últimas 24 h de RSS públicos (FXStreet, Investing forex y economía, CNBC; `NEWS_FEEDS`), sin repetir. Claude (`NEWS_MODEL`, por defecto `claude-opus-5-5`, effort medium, salida JSON con esquema, fallback del servidor ante rechazos) elige hasta 6 noticias que puedan mover los instrumentos y dice en español por qué importan y si cada instrumento suele subir, bajar o es incierto.
  - Los titulares van como datos (el prompt ordena ignorar instrucciones dentro de ellos) y el texto de Claude se escapa antes de ir al HTML.
  - Solo contexto: el modelo no usa noticias y no abre operaciones por ellas.
  - Necesita `ANTHROPIC_API_KEY` (API de Anthropic, por uso, ~2 USD/mes con 2 reportes al día; es aparte de la suscripción de claude.ai). Sin clave la sección no sale; si la API o las fuentes fallan, el reporte sale con un aviso.
  - Dependencia nueva: `anthropic==2.10.0` (monitoring y requirements-local).
  - El comando `python` de esta computadora apunta al Python 3.13 desinstalado (`py` launcher): usar siempre `.venv\Scripts\python`.
- 222 tests pasan.

## 2026-11-11 (operación de prueba a mano) · DESKTOP-RC7UDV1

- En esta computadora el `.venv` apuntaba a un Python 3.13 que ya no existe (probablemente desinstalado): se rehízo con Python 3.11. Se añadió `six` a los requirements (oandapyV20 lo usa sin declararlo) y `pyrefly.toml` para el revisor de VS Code.
- **`scripts/operacion_prueba.py`**: manda una señal de estrategia `prueba` (stop 0.5 ATR, objetivo 1.5x, GBP_USD por defecto) que pasa por el risk-manager y el execution-engine y manda todos los correos. No cuenta en el balance simulado ni en las estadísticas (`TEST_STRATEGY` en `shared/models.py`). Se niega sin `DRY_RUN=true`.
- Uso en el servidor, tras el redeploy: terminal del contenedor en Dokploy → `python scripts/operacion_prueba.py` (`--par EUR_USD --venta` para otra).
- 209 tests pasan.
- **Operación de práctica en cada reporte** (pedido del usuario: "nos empezamos a equivocar, hacemos pruebas y vamos mejorando"):
  - En cada turno de `REPORT_TIMES` (1:30 y 8:00), el monitoring elige entre los instrumentos que opera el modelo la compra o venta de **mayor probabilidad aunque no llegue al 50 %**, saltando los que tienen posición abierta o el análisis viejo (`services/monitoring/src/practice.py`).
  - Se manda como señal de estrategia `practica` justo después del reporte, con los mismos SL/TP del modelo (2 y 3 ATR) y el 1 % de riesgo. Pasa por el risk-manager y el execution-engine y manda los correos de siempre; el de cierre dice "Práctica".
  - Se cuenta **aparte**: no mueve el balance simulado, no entra en el acumulado del modelo, no bloquea sus señales (`SIDE_STRATEGIES`). El reporte trae la sección "🎯 Operación de práctica" con su acumulado. Solo con `DRY_RUN`; se apaga con `ENABLE_PRACTICE_TRADES=false`. El envío manual (`--enviar`) no abre práctica.
  - Ojo al leer el resultado: la calibración en vivo dice que estas operaciones aciertan ~35-40 % y el empate con costos está en ~45 %. Sirve para medir, no se espera que gane.
  - 214 tests pasan.

## 2026-11-09 (plan hasta febrero) · DESKTOP-QQ3KOCN

- Reportes de 1:30 y 8:00 sin señal (máximo 46 %). La tabla de calibración en vivo va al revés: EUR_USD compra 40–50 % tocó objetivo el 21 % frente al 40 % con < 40 %; oro compra < 40 %: 69 %. Coincide con P16.
- **Plan decidido con el usuario (revisión el 2027-02-09):**
  - El sistema sigue en simulación sin cambios. No se prueban estrategias nuevas hasta la revisión (van 39).
  - El usuario opera a mano en su demo de XM: 1 % de riesgo, stop siempre, anotar el motivo. Cada mes manda el informe de historial de MT5 (Historial → Informe) y se analiza: expectativa, profit factor, drawdown, p-valor.
  - En la revisión se decide con la calibración en vivo y esas estadísticas. Dinero real solo con evidencia.
- Pendiente del usuario: volumen `/app/models` en Dokploy (P13) y rotar la contraseña de Postgres.
- **Siguiente paso:** cuando llegue el primer informe de MT5, analizarlo (si hace falta, un script que lea el HTML del informe).

## 2026-11-07 (seguimiento de tendencia de semanas, cartera de 8) · DESKTOP-QQ3KOCN

- **Pre-registrado** (`config.yaml`, sección `tendencia`, commit `a496738`): ruptura de Donchian 55/20 con stop de 2 ATR en velas diarias.
  - Cartera: EUR, GBP, AUD, NZD, JPY, CAD y CHF contra el USD, más el oro.
  - Costes con swap 3 % anual. Una sola combinación (la cartera).
  - Simulador en `backtesting/src/tendencia.py`; la prueba es `run_tendencia.py`.
- **No cumple.** Desarrollo: 497 operaciones, 25 % aciertos, −0.19 R. Final: 134 operaciones, 19 % aciertos, −0.29 R.
  - Antes de costes queda en cero (+0.03 R / −0.06 R): en las divisas de 2012 a 2026 no hubo tendencias que pagaran.
  - La curva baja casi sin pausa desde 2015.
  - Solo el oro gana en la final (+28.6 R), por su gran subida.
- Van **39 combinaciones probadas**: corto plazo (H1, M5, setups, TradingView, modelo) y ahora tendencia de semanas. Ninguna con ventaja después de costes.

## 2026-11-06 (método de un amigo: retroceso al 50 % en oro M5) · DESKTOP-QQ3KOCN

- Un amigo del usuario ganó 2 operaciones en demo el 04/11 (capturas en `assets/`).
  - Vendió en 4 066.64 → 4 056.61 (+$100.30) y compró en 4 055.40 → 4 065.48 (+$100.80), con 0.10 lotes.
  - La compra fue en el 50 % exacto del impulso 4 040 → 4 071, con stop de 2 USD (riesgo/beneficio ~1:5).
- **Pre-registrado** (`config.yaml`, sección `retroceso_50`, commit `40c8ae6`) y probado una vez con 6 años de oro M5:
  - Simulador con órdenes limitadas en `backtesting/src/retroceso50.py`; la prueba es `run_retroceso50.py`.
  - **No cumple.** Desarrollo: 593 operaciones, 18 % aciertos, −0.50 R. Final: 611 operaciones, 23 % aciertos, −0.20 R.
  - Causa: los costes (~0.31 R por operación con stop de ~2 USD) y el objetivo que solo se toca el 10 % de las veces.
- La regla sí detectó el impulso del 04/11, pero lo midió desde 4 029 (no desde 4 040 como el amigo): el punto de partida del movimiento es una elección subjetiva.
- Correo claro para cualquier persona con el resultado y las 4 operaciones de las últimas 2 semanas: `reports/20261107_0434_retroceso50/correo.html` (`--enviar` lo manda donde haya EMAIL_* en `.env`).
- Van 38 combinaciones probadas.

## 2026-11-02 ("Lo que ve el modelo" en el reporte) · DESKTOP-QQ3KOCN

- **El reporte muestra qué haría el modelo aunque no haya señal:**
  - En el gráfico de H1, a la derecha de la última vela, se dibuja la operación de mayor probabilidad: entrada, stop, objetivo y dinero, a lo largo de las 48 velas que mira el modelo. Lleva la etiqueta "SI COMPRARA AHORA · 39 % (necesita 50 %)".
  - En texto aparecen las dos operaciones posibles (compra y venta) con su stop y su objetivo, más lo que arriesgaría y lo que ganaría.
  - "Lo que más pesó": para cada probabilidad, los 3 datos que más la movieron, en palabras ("el precio está 2.1 velas típicas debajo de la EMA 200"). Es la descomposición exacta de LightGBM (`TradeModel.explain`, `pred_contrib`).
- El strategy-engine guarda en `state:strategy:<PAR>` el ATR, los múltiplos de SL/TP, el horizonte y los factores. Solo lo hace en vivo; el backtest no cambia ni se vuelve más lento. Si falta esa información (strategy-engine sin actualizar), el reporte sale como antes.
- Las noticias del Banco de Australia (y dos del Banco de Inglaterra) ahora salen en español.
- Discutido y **pendiente**: probar un filtro de temporalidades mayores ("solo comprar si el diario y el H4 no son bajistas"). Hay que pre-registrarlo en `config.yaml` antes de correrlo, porque cuenta como una combinación más. Darle más datos de temporalidades al modelo ya se probó (`v2_extendido`, −41 %).
- 150 tests pasan. Hay que redesplegar en Dokploy para que el servidor lo use.
- **Calibración** (`backtesting/src/run_calibracion.py`, informe `reports/20261103_0244_calibracion.md`, no versionado):
  - Para cada hora de la prueba final: qué probabilidad dio el modelo de ese momento y si la compra o la venta tocaron primero el objetivo, el stop o ninguno. Para separar esos tres casos se agregó `triple_barrier_outcomes` en `ml/labels.py`; la etiqueta del modelo no cambia.
  - **Resultado: el modelo casi no separa horas buenas de malas.** Por debajo del 50 %, el % que toca el objetivo es casi plano: EUR_USD compra 35 % en todos los tramos de menos de 30 % a 45 %; USD_JPY entre 36 y 39 %. Los tramos de 50 % o más tienen entre 4 y 204 horas seguidas (correlacionadas) y van en direcciones opuestas.
  - En el oro, las compras rinden ~40 % en todos los tramos por la subida del oro, no por el modelo. Las ventas pierden.
  - **No hay operaciones "casi señal" que se estén dejando pasar.** Nuevo problema P16 en el diagnóstico.
- **Estudio de patrones con herramientas de TradingView** (`backtesting/src/run_patrones.py`, `ml/tradingview.py`, informe `reports/20261103_0313_patrones/`):
  - 17 herramientas como datos, todas solo con velas cerradas: tendencia H1/H4/diario y su alineación, Fibonacci (dirección, retroceso, distancia al nivel), RSI, MACD, Bollinger (%B y ancho), estocástico, sesión, distancia al máximo y mínimo de ayer, envolventes y martillos. Nuevo conjunto `features: tradingview`.
  - Solo periodo de desarrollo (2012–2023), dividido en dos épocas. Un patrón cuenta si gana o pierde ≥ 3 puntos frente a lo normal en las dos épocas; se compara con un control de azar (futuro desordenado).
  - **Resultado: 0 patrones se repiten en EUR_USD, USD_JPY y XAU_USD** (el azar da 0–1).
  - El modelo con TradingView **no separa mejor** que el actual: el 10 % de horas que ve mejor gana casi lo mismo que el 10 % que ve peor (diferencias de −3 a +6 puntos, con 34–37 % de base).
  - Lo que más usa el modelo es volatilidad y día de la semana; de TradingView, la tendencia diaria y el retroceso de Fibonacci, pero sin mejorar el resultado.
  - Conclusión: con este planteamiento (stop 2 ATR, objetivo 3 ATR, 48 velas de H1), las herramientas clásicas no anticipan qué operaciones ganarán.
- 163 tests pasan.
- **Repaso diario "qué habría pasado"** (pedido del usuario):
  - El strategy-engine guarda cada evaluación horaria en la tabla nueva `model_evaluations` (esquema **v3**): probabilidades, precio, ATR, SL/TP, horizonte, señal y factores.
  - El reporte de las 8:00 (`REPORT_REVIEW_TIMES`) trae por instrumento la lista de las últimas 24 h. En cada hora: probabilidad y resultado de la compra y la venta (✓ objetivo, ✗ stop, ⏳ en curso) y si el sistema operó. También trae el acumulado en vivo por tramo de probabilidad.
  - La resolución usa las mismas reglas que el objetivo de entrenamiento (`services/monitoring/src/review.py`).
  - **Para activarlo en el servidor hay que correr `python /app/scripts/init_db.py` después del redeploy.** Sin eso, el reporte sale igual y avisa que faltan evaluaciones. `init.sql` v3 no se probó contra Postgres en DESKTOP-QQ3KOCN (sin Docker).
  - El modelo **no aprende solo** de esto: los registros sirven para medirlo en vivo y para reentrenarlo después (P15).
- **Setups de trader pre-registrados** en `config.yaml` (commit `8c7b0f9`) antes de programarlos: Fibonacci, EMA 50, ruptura del máximo de ayer en Londres y Bollinger + RSI. Código en `strategies/setups.py` y `backtesting/src/run_setups.py`; salida por tiempo opcional en el motor (`max_hold_bars`, apagada por defecto).
- **Auditoría de código** (`/code-review high` sobre `dd46671..HEAD`), con 10 hallazgos y todos los relevantes corregidos con test:
  1. **H4 y diario podían mirar el futuro** si los datos empezaban junto a un hueco: la duración de vela se tomaba de las 2 primeras filas. Ahora es la separación mínima (`bar_step`). No afectó al estudio ni a los backtests (los datos empiezan un jueves a las 9:00); sí habría afectado en vivo.
  2. El conjunto `tradingview` nunca evaluaba en vivo (`lookback_window` fijo en 1000).
  3. **"Ayer" el lunes era el trozo del domingo**, con rupturas falsas cada lunes. Ahora el domingo cuenta como lunes (`trading_day`). Tocó levemente dos datos del estudio de patrones; no cambia su conclusión.
  4. Un NaN en la explicación hacía perder la fila de `model_evaluations`.
  5. Si una vela no se podía evaluar, se guardaba la evaluación anterior con la hora nueva.
  6. El registro en BD iba antes de publicar la señal; ahora va después.
  7. Falsa alarma semanal del oro el domingo: abre una hora después que las divisas.
  8. El repaso era O(N²); ahora usa búsqueda binaria.
  - Pendiente menor: las features se calculan dos veces por vela en vivo.
  - La corrida de los setups que estaba en marcha **se detuvo y se borró sin leerla**: tenía los errores 1 y 3. La pasada válida es la de después de las correcciones.
- **Resultado de los setups** (`reports/20261103_0524_setups/informe.md`, con gráficos de una ganadora y una perdedora por setup): **ninguno cumple.**
  - Los 12 (4 setups × 3 instrumentos) pierden en 2012–2023 con costes reales: entre −5 % y −70 %, de −0.07 a −0.27 R por operación.
  - En 2023–2026, tres quedan apenas positivos (oro EMA 50 +2.3 %, oro Bollinger+RSI +2.0 %, USD_JPY ruptura +1.4 %), con p > 0.09 y habiendo perdido en el desarrollo.
  - Fibonacci tiene pocas operaciones (~20 en 3 años).
  - Van **37 combinaciones probadas**.
  - **Conclusión de la semana:** ni el modelo, ni las herramientas de TradingView hora por hora, ni los setups clásicos tienen ventaja en H1 con costes reales.
  - Siguiente paso sugerido: dejar el análisis técnico de corto plazo y, si se sigue investigando, probar seguimiento de tendencia a varias semanas con muchos instrumentos (pre-registrado), o quedarse en simulación.
- 191 tests pasan.

## 2026-10-31 (preparación de equipo nuevo) · DESKTOP-QQ3KOCN

- Primera sesión en esta computadora: se creó `.venv` con Python 3.13.14 y se instaló `requirements-local.txt`. Las 20 dependencias están bien.
- **146 tests pasan.** Informe en `docs/diagnosticos/2026-10-31_DESKTOP-QQ3KOCN.md`.
- **Falta para correr el sistema aquí:**
  - crear `.env` con las credenciales;
  - instalar Docker Desktop y levantar `docker-compose-dev.yml` (Postgres y Redis), luego `scripts/init_db.py`;
  - MetaTrader 5, solo si esta computadora usará la fuente MT5/XM.
- Siguiente paso: completar lo anterior y volver a correr `diagnostico.py --guardar`.

## 2026-10-30 (falsa alarma del oro) · DESKTOP-RC7UDV1

- **Falsa alarma el 29/10 a las 5:32 p. m.:** "XAU_USD sin velas nuevas hace 92 min", con recuperación a las 6:00.
  - Causa: el oro no cotiza de 17:00 a 18:00 de Nueva York todos los días, así que esa hora no tiene vela.
  - Arreglo: `health_check.daily_break` suma esa hora a la tolerancia de los metales.
- `market_open` sigue la hora de Nueva York: el mercado abre el domingo a las 17:00 y cierra el viernes a las 17:00, con horario de verano.
- **Tabla de temporalidades:** cada fila comparaba contra el cierre de su última vela completa. En el diario es el cierre de ayer, así que el reporte decía que el oro estaba "encima" de un nivel cuando ya estaba debajo. Ahora todas las filas usan el precio actual, el del título.
- 146 tests pasan.

## 2026-10-29 (prueba de swing H4 / diario) · DESKTOP-RC7UDV1

- **Swap en el backtester:** `financiamiento_anual_pct`, 0 por defecto, así que las pruebas anteriores no cambian.
- **Protocolo `swing` pre-registrado** en `config.yaml` (commit `a557af9`) y corrido una vez con `run_instrumentos.py --seccion swing`:

  | | H4 | D |
  |---|---|---|
  | EUR_USD | −23.7 % | −13.8 % |
  | GBP_USD | −7.9 % | −11.5 % |
  | USD_JPY | −20.2 % | −8.1 % |
  | AUD_USD | −35.2 % | −2.7 % |
  | XAU_USD | −0.4 % (+0.001 R) | −10.0 % |

  - **Ninguna cumple la regla.** El modelo v1 solo tiene algo en H1; queda `CANDLE_GRANULARITY=H1` sin cambios.
  - Llevamos 25 combinaciones probadas: para dinero real hace falta p < 0.002.
- `docs/DIAGNOSTICO.md` actualizado (P2 y P5 resueltos, nuevo P11 sobre el deslizamiento en noticias).
- **Calendario económico en el reporte** (`services/monitoring/src/econ_calendar.py`):
  - noticias de impacto alto de las próximas 24 h, de las monedas de los instrumentos seguidos (el oro con USD);
  - en hora de Ecuador, con nombre en español, previsión, dato anterior y a qué instrumento afecta;
  - la primera de las próximas 12 h va en el asunto.
  - Fuente: JSON público de ForexFactory (`ECON_CALENDAR_URL`, `ENABLE_ECON_CALENDAR`). Si falla, el reporte sale igual con un aviso. Solo informativo: el modelo no lo usa.
- **Sesiones con horario de verano:**
  - Londres y Nueva York se calculan de 8:00 a 17:00 en su ciudad (`zoneinfo`).
  - Antes estaban fijas en UTC de verano y el reporte decía "Londres abre 2:00 a. m." cuando desde el 25 de octubre abre a las 3:00. Desde el 1 de noviembre Nueva York abre a las 8:00 de Ecuador.
- Nuevos pendientes en DIAGNOSTICO: P12 (swap en la simulación), P13 (volumen de modelos), P14 (MT5 en Linux para dinero real), P15 (reentrenamiento).
- **Auditoría final.** Sin problemas de seguridad:
  - ningún secreto en git (`.env`, `models/`, `data/` y `reports/` ignorados);
  - `DRY_RUN=true` y `ALLOW_LIVE_TRADING=false` por defecto, y el execution-engine se niega a arrancar con una cuenta MT5 real sin el candado;
  - solo el execution-engine envía órdenes;
  - el risk-manager rechaza si falla la BD o Redis;
  - los lotes se redondean hacia abajo.
  - Corregido: si fallaba la cuadrícula de temporalidades, el correo mostraba una imagen rota.
  - Menor, aceptado: `scripts/run_all.py` lee `SERVICES` con `os.getenv` (es el supervisor, no un servicio).
- 143 tests pasan.
- **Siguiente paso:**
  - Redeploy en Dokploy (gráficos y calendario);
  - dejar correr el paper trading 2–3 meses y compararlo con `produccion.referencia_backtest`.

## 2026-10-28 (gráficos estilo TradingView) · DESKTOP-RC7UDV1

- La primera operación (VENTA EUR/USD 1.11265) cerró en el Stop Loss: −$99.45 = −1 R, lo previsto.
- **Correo de operación cerrada con gráfico** (`services/monitoring/src/trade_report.py`):
  - velas de antes, durante y después de la operación (M5/M15/H1/H4 según la duración, bajadas de Dukascopy);
  - herramienta "Posición larga/corta" con zonas de SL y TP, pips y dinero;
  - entrada, salida, rango de precios y duración;
  - explicación en palabras, en hora local.
  - Si falla la BD, la descarga o el gráfico, se envía igual: sin imagen, o el aviso en texto de antes.
- **Reporte con varias temporalidades** (`charts.py`):
  - cuadrícula Diario / 4 h / 30 min / 15 min por instrumento, con EMAs, Fibonacci y etiqueta del precio;
  - tabla de tendencia, vela típica (ATR), rango y precio frente a Fibonacci;
  - la posición abierta se dibuja con la herramienta de posición; imágenes a 170 dpi.
  - Es solo contexto: el modelo sigue decidiendo con H1.
- El monitoring necesita `dukascopy-python` (añadido a sus requirements). 135 tests pasan.

## 2026-10-28 (oro, más pares y reportes en hora de Ecuador) · DESKTOP-RC7UDV1

- **Primera operación del modelo en Dokploy:** VENTA de EUR/USD a 1.11265, abierta a las 5:00 a. m. de Ecuador (10:00 UTC), en simulación.
- **Reportes en hora local** (`shared/timefmt.py`, `REPORT_UTC_OFFSET_HOURS=-5`, `REPORT_TIMEZONE_NAME=Ecuador`). El usuario leyó "Abierta (UTC) 10:00" como una hora a la que había que esperar. Ahora todo sale en hora de Ecuador con a. m./p. m.:
  - cada posición explicada en palabras (cuánto se pierde en el SL, cuánto se gana en el TP, cómo va ahora y que no hay que hacer nada);
  - el modelo explicado ("probabilidad de que una COMPRA llegue a su objetivo: 20 %");
  - las sesiones en hora local;
  - `REPORT_TIMES=01:30,08:00` en hora local (reemplaza a `REPORT_TIMES_UTC`).
- **Oro y más pares:** lote de 100 onzas y costes por instrumento en `shared/fx.py`. Protocolo pre-registrado en `config.yaml` (`multi_instrumento`, commit `9daa499`) y corrido con `backtesting/src/run_instrumentos.py`. El strategy-engine carga un modelo por cada instrumento de `produccion.activos`.
- **Resultado de la prueba final, una pasada** (oct 2023 → oct 2026, `reports/20261028_1541_instrumentos.md`):

  | H1 | Retorno | Comprar y mantener | Ops | Expectativa | p | Veredicto |
  |---|---|---|---|---|---|---|
  | EUR_USD | +1.8 % | +5.3 % | 77 | +0.03 R | 0.34 | Positivo no concluyente |
  | GBP_USD | −19.4 % | +9.5 % | 76 | −0.28 R | 0.87 | Sin ventaja |
  | USD_JPY | +7.2 % | +3.3 % | 68 | +0.11 R | 0.11 | Positivo no concluyente |
  | AUD_USD | −0.1 % | +10.8 % | 38 | +0.01 R | 0.22 | Retorno ≤ 0: no cumple |
  | XAU_USD | +7.2 % | **+103.4 %** | 93 | +0.13 R | 0.023 | Positivo no concluyente |

  - M30 y M15: cumplen EUR_USD, USD_JPY y AUD_USD en M30 y USD_JPY en M15; el resto no. El oro no funciona por debajo de H1.
  - **Ninguna combinación llega a la evidencia para dinero real** (p < 0.0033 tras 15 pruebas). Con 15 pruebas cabe esperar ~0.8 "positivas" por azar.
  - El oro gana +7.2 % con un drawdown del 8 %, pero comprar y mantener oro dio +103 % en un mercado muy alcista.
- **Activados en paper trading (H1):** EUR_USD, USD_JPY y XAU_USD (`produccion.activos`). GBP_USD y AUD_USD solo aparecen en el reporte, marcados como "no opera". El reporte muestra la referencia de la prueba de cada instrumento.
- **Pendiente en Dokploy:** `FOREX_PAIRS=EUR_USD,USD_JPY,XAU_USD,GBP_USD,AUD_USD`. Al arrancar se entrenan 3 modelos (~2-3 min).

## 2026-10-27 (arreglo: reporte repetido cada minuto) · DESKTOP-RC7UDV1

- **Fallo:** el turno enviado se guardaba en Redis como string suelto (`set_json` no lo codifica en JSON) y `get_json` no podía leerlo, así que el reporte salía en cada chequeo (cada minuto). Ahora se guarda `{"turno": ...}`. Un test simula 8 h de chequeos con fakeredis y exige exactamente dos envíos.
- Los reportes salen **antes de cada sesión**: `REPORT_TIMES_UTC=06:30,13:00` (1:30 y 8:00 en Ecuador), de lunes a viernes. Si el servicio estuvo caído a esa hora, solo se recupera dentro de 2 h.
- **Pedido del usuario: más pares y oro (XAU/USD).** Hoy solo hay modelo para EUR_USD H1. Cada instrumento necesita su propio modelo validado con el mismo protocolo. El oro requiere además generalizar pip y contrato (P5).

## 2026-10-27 (avisos de fallo y reporte diario) · DESKTOP-RC7UDV1

- **Avisos de fallo** (`services/monitoring/src/health_check.py`): además de BD, Redis y cuenta, avisa si no llegan velas nuevas (solo con el mercado abierto, dom 22:00 → vie 21:00 UTC) o si el strategy-engine no evalúa la última vela (latido en Redis `state:strategy:<PAR>`). Avisa por email y Telegram solo si el fallo dura 3 chequeos seguidos (un redeploy no genera alertas), y una vez al recuperarse.
- **Reporte diario** (`daily_report.py`), de lunes a viernes (horarios en `REPORT_TIMES_UTC`, ver arreglo de arriba):
  - estado del sistema y probabilidades del modelo en la última vela;
  - cuenta simulada, operaciones de 24 h y acumulado frente al backtest;
  - gráfico con EMA 50/200, Fibonacci del último movimiento, sesiones de Londres y Nueva York, y posición abierta con SL/TP.
  - Si el monitoring estuvo caído a esa hora, lo envía al volver.
  - Prueba manual: `python services/monitoring/src/daily_report.py --enviar` (o `--guardar carpeta`).
- Fibonacci, EMAs y sesiones son contexto visual: el modelo no los usa. 115 tests pasan.
- **Idea anotada:** operar solo en las sesiones de Londres y Nueva York es una variante nueva del modelo. Hay que pre-registrarla y validarla con datos que no se hayan usado (paper trading o una prueba final nueva) antes de activarla.

## 2026-10-27 (paso 3: el modelo en Dokploy) · DESKTOP-RC7UDV1

- El strategy-engine desplegado usa el modelo en lugar de `ma_crossover` y `mean_reversion` (sin ventaja). Se elige con `ACTIVE_STRATEGIES` (por defecto `ml`).
- `ml/serving.py`: carga `models/ml_EUR_USD_H1.joblib` o, en un contenedor nuevo, lo entrena al arrancar con 15 años de Dukascopy (probado: 52 s, las mismas 96.661 muestras que el modelo local). `pipeline.py entrenar` guarda con la misma función.
- Con las 1000 velas que lee de la BD, la probabilidad es **idéntica** a la calculada con toda la historia (diferencia 0 en 200 velas): en vivo decide lo mismo que en el backtest.
- El modelo solo opera su par y temporalidad (`supports()`); avisa en el log si `FOREX_PAIRS`/`CANDLE_GRANULARITY` no coinciden con `config.yaml`.
- Dockerfile: `libgomp1` (LightGBM), `config.yaml` y dependencias del modelo. 100 tests pasan.
- Arreglo `96e67f8`: `_get_list` pasaba `ml` a mayúsculas y el strategy-engine se caía con "Estrategia desconocida 'ML'".
- **Verificado en Dokploy (21:34 UTC):** el modelo se entrenó en ~42 s con las mismas 96.661 muestras (2011-11-07 a 2026-10-23), `Estrategias activas: ['ML_LightGBM']`, data-collector con Dukascopy y monitoring `UP` (PG, Redis y Broker healthy).
- **Siguiente paso:** dejarlo correr semanas con `DRY_RUN=true` (unas 25 señales al año, así que pueden pasar días sin ninguna) y después comparar sus operaciones (tabla `orders`) con lo que da el backtest en las mismas fechas.

## 2026-10-27 (paso 2: Dukascopy en el pipeline desplegado) · DESKTOP-RC7UDV1

- `shared/dukascopy.py` es la única implementación de la descarga: la usan el backtester (`data_loader.py`) y el nuevo `DukascopyClient(MarketDataClient)`.
- `MARKET_DATA_PROVIDER=dukascopy` en el data-collector (P10 resuelto). Sin credenciales. Probado en real: backfill de 1000 velas H1 en ~3 s, solo velas cerradas, precio bid/ask de 1 minuto.
- `.env.production.example` y `.env.example` usan `dukascopy` por defecto. Dependencia `dukascopy-python` en `services/data-collector/requirements.txt`.
- **Pendiente en Dokploy:** `git push` y *Redeploy* (la variable `MARKET_DATA_PROVIDER=dukascopy` ya estaba puesta). El strategy-engine sigue con `ma_crossover` y `mean_reversion`, que no tienen ventaja; con `DRY_RUN=true` solo simula.

## 2026-10-27 (paso 1: mejorar el modelo) · DESKTOP-RC7UDV1

- **Protocolo anti-sobreajuste** (commit `f9a7a9c`, hecho ANTES de correr nada):
  - Historia desde 2011.
  - Corte `inicio_prueba_final = 2023-10-27`: las variantes se comparan solo antes de esa fecha (desarrollo, 18 ventanas de 2014-10 a 2023-10).
  - 4 variantes y la regla de selección quedaron registradas en `config.yaml`.
  - `backtesting/src/run_experiments.py` corre el desarrollo y, con `--final`, la prueba final.
- **Desarrollo:**

  | Variante | Retorno | PF | Ops | Expectativa | Veredicto |
  |---|---|---|---|---|---|
  | v1_base | +8.2 % | 1.02 | 695 | +0.019 R | Positivo no concluyente |
  | v2_extendido | −41.3 % | 0.91 | 830 | −0.057 R | Sin ventaja |
  | v3_extendido_regularizado | +3.6 % | 1.09 | 64 | +0.063 R | Positivo no concluyente |
  | v4_regularizado_umbral_055 | −2.4 % | 0.71 | 12 | −0.193 R | Insuficiente |

  La regla elige **v1_base** (v3 no llega a 100 operaciones). Las features extendidas empeoran el modelo.
- **Prueba final, una vez:** v1 entrenado desde 2011 da **+2.4 %**, DD 9.1 %, PF 1.05, 76 ops, +0.04 R, p = 0.31: **POSITIVO PERO NO CONCLUYENTE**. Gana a no operar (0 %) y a ma_crossover (−36.3 %), **pierde contra buy & hold (+5.3 %)**. Antes, con 6 años de historia, daba −16 %: más historia lo vuelve más selectivo (76 operaciones en vez de 569).
- La prueba final 2023-10 → 2026-10 **ya está usada**. Para la próxima ronda de variantes hace falta datos nuevos: paper trading hacia adelante o una prueba final más reciente.

## 2026-10-27 (cierre) · DESKTOP-RC7UDV1

- **Fase 6, informe** (`backtesting/src/report.py`): `reports/<fecha>_<PAR>_<TF>/` con `informe.md` (empieza respondiendo "¿el modelo supera a las líneas base?"), `equity.png` y las operaciones en CSV.
- **Fase 7, paper trading y pipeline:**
  - `backtesting/src/paper_trader.py` simula órdenes con las mismas reglas del backtester. Un test comprueba que da **las mismas operaciones** que el backtest, también tras reiniciarse.
  - `pipeline.py` hace todo con un comando: `datos`, `validar`, `entrenar`, `senales [--continuo]`. Logs y estado en `logs/paper/`; modelo en `models/`.
  - README con instalación, configuración, uso y el resultado actual. 86 tests pasan.
- Arreglo: `make_windows` aceptaba solo años enteros (lo detectó `tests/test_report.py`).
- **MVP de punta a punta terminado, pero el modelo no tiene ventaja.** Siguientes pasos posibles:
  1. Mejorar el modelo reservando el último año como prueba final intocable.
  2. Fuente Dukascopy en el pipeline desplegado (P10).
  3. Dejar `pipeline.py senales --continuo` corriendo unas semanas para comparar paper trading con backtest.

---

## 2026-10-27 (noche) · DESKTOP-RC7UDV1

- **Fase 4, validación** (`backtesting/src/validation.py`, `run_validation.py`, `config.yaml`): walk-forward con ventana creciente (3 años de entrenamiento y ventanas de prueba de 6 meses; 6 ventanas de 2023-10 a 2026-10), saldo encadenado, líneas base (no operar y buy & hold), permutación contra la operación opuesta, bootstrap y veredicto del Colab.
- **Fase 5, modelo** (`services/strategy-engine/src/ml/`, `strategies/ml_strategy.py`):
  - Features causales y target de triple barrera con SL 2 ATR, TP 3 ATR, horizonte de 48 velas y costos.
  - Dos LightGBM (compras y ventas); umbral de 0.50, fijado antes de ver resultados (punto de equilibrio ≈ 0.45).
  - `MLStrategy` hereda de `BaseStrategy`. Hay tests de que no hay fuga de datos (`tests/test_ml.py`).
- **Resultado fuera de muestra (costos reales), el modelo NO supera a las líneas base:**

  | Estrategia | Retorno | Max DD | Profit factor | Ops | Veredicto |
  |---|---|---|---|---|---|
  | Sin operar | 0 % | 0 % | – | 0 | – |
  | Buy & Hold | +5.3 % | 9.1 % | – | 6 | – |
  | **ML LightGBM** | **−16.0 %** | 30.2 % | 0.96 | 569 | SIN VENTAJA (−0.023 R, IC [−0.12, +0.08], p = 0.079) |
  | ma_crossover | −36.3 % | 47.0 % | 0.86 | 402 | SIN VENTAJA |

  La accuracy del clasificador (~0.62) no supera a la de predecir siempre la clase mayoritaria (0.61–0.68) en 11 de 12 casos. La precisión de las señales casi nunca llega al 44.6 % de equilibrio.
- **Siguiente paso:** fases 6 y 7 (informe con gráfico, paper trading y pipeline en un comando), para tener el flujo completo. Después, mejorar el modelo sin mirar el periodo de prueba (por ejemplo, reservar las últimas ventanas como prueba final intocable).

---

## 2026-10-27 (tarde) · DESKTOP-RC7UDV1

- **OANDA no acepta clientes de Ecuador** (la solicitud de cuenta redirige a FTMO). Se descarta como fuente y como broker.
- **Fase 3 hecha, datos de Dukascopy** (gratis, sin cuenta): `load_from_dukascopy()` en `backtesting/src/data_loader.py`. Calcula el precio medio desde bid/ask (convención del backtester), guarda el spread real por vela, solo velas cerradas y caché incremental en `data/dukascopy_<PAR>_<TF>.parquet`.
  - `python scripts/descargar_datos.py` descarga y revisa la calidad. EUR_USD H1: 37.416 velas (2020-10-27 → hoy) en 26 s. Los únicos huecos son Navidad y Año Nuevo.
  - `run_backtest.py` usa `--source dukascopy --granularity H1` por defecto.
- **Línea base real:** `ma_crossover` en 6 años de EUR_USD H1 con spread 1.0 + slippage 0.3 + comisión $7/lote: **−66.9 %**, profit factor 0.82, 788 operaciones. No tiene ventaja.
- **Dokploy arreglado salvo la fuente de datos:**
  - Se creó el servicio Redis en el proyecto (`REDIS_HOST` = su *Internal Host*, más `REDIS_PASSWORD`). Las variables definitivas están en `.env.production.example`.
  - `init_db.py` aplicó el esquema v2 en `tradingsystem-postgres-jgl1jl/trading` (PostgreSQL 15.19, sin TimescaleDB): 8 tablas y 7 vistas.
  - strategy-engine, risk-manager, monitoring y execution-engine arrancan bien. El data-collector falla con `MARKET_DATA_PROVIDER='dukascopy' no soportado` hasta implementar P10.
- **Siguiente paso:** fase 4 (`validation.py`, walk-forward + permutación + bootstrap) y fase 5 (`MLStrategy`).

## 2026-10-27 · DESKTOP-RC7UDV1

- **Backtester con costos y ejecución realistas** (`backtesting/src/engine.py`, commit `9ddf2bf`): spread completo (compra al ask, vende al bid sobre velas de precio medio), slippage en entrada y en todas las salidas, comisión por lote, entrada a la **apertura de la vela siguiente** a la señal, SL si SL y TP caen en la misma vela (un gap llena a la apertura) y límite de pérdida diaria igual que el circuit breaker en vivo. CLI: `--slippage`, `--commission`, `--max-daily-loss`. Un test por regla en `tests/test_backtester_execution.py` (62 tests pasan).
- `infra/postgres/00_create_database.sql`: crea el usuario `forex` y la BD vacía en un Postgres propio (paso previo a `init_db.py`).
- Diagnóstico de este equipo: falta `.env`; Docker, Postgres, Redis y MT5 no disponibles.
- El plan del Colab y el del modelo predictivo se unieron en uno solo: ver "Fases (plan combinado)" en [PLAN_INTEGRACION_COLAB.md](PLAN_INTEGRACION_COLAB.md).
- **Siguiente paso:** crear `.env` con el token de OANDA (cuenta demo) y hacer la fase 3 (descargar ≥ 5 años de EUR_USD H1 a `data/`).

## 2026-10-27 · DESKTOP-PL88VOS

- **Base de datos v2** (`infra/postgres/init.sql`): funciona con PostgreSQL normal o con TimescaleDB, se puede ejecutar varias veces y fija UTC. Tiene restricciones, una segunda barrera de "un trade por par", `r_multiple` por orden, 4 tablas preparadas (`account_snapshots`, `risk_events`, `backtest_runs`, `backtest_trades`) y 7 vistas. Guía en `docs/BASE_DE_DATOS.md`.
- `scripts/init_db.py`: aplica el esquema a la BD del `.env` en una transacción (`--verificar` solo muestra el estado).
- Probado en PostgreSQL 16.4 temporal: BD vacía, segunda ejecución sin cambios, actualización v1→v2 con datos, y el código real (DBWriter, reserve_order, claim/fill/close, SimulatedBroker), las vistas y las 7 consultas de Grafana. **No probado con TimescaleDB**: Docker Desktop no respondió.
- **Siguiente paso:** aplicar el esquema en la BD de Dokploy (`python /app/scripts/init_db.py` desde la terminal del contenedor). Después, empezar a escribir `account_snapshots` y `risk_events`, y seguir con la fase 2 (`validation.py`, que guarda en `backtest_runs`).

## 2026-10-26 · DESKTOP-PL88VOS

- Se creó la documentación para trabajar en varios dispositivos: `CLAUDE.md`, `docs/DIAGNOSTICO.md`, `docs/PLAN_INTEGRACION_COLAB.md`, esta bitácora y `scripts/diagnostico.py`.
- Se analizó el script de Google Colab (`sistema_trading.py`): validación IS/OOS con permutación y bootstrap, datos Dukascopy, estrategia SMC, informes PDF. Plan de integración en 9 fases.
- `.gitignore`: se añadieron `.coverage`, `.pytest_cache/`, `reports/` y las carpetas que genera el script de Colab.
- Diagnóstico de este equipo: falta `.env`, Docker apagado y `fakeredis` sin instalar. Los tests pasan (50 OK).
- El script completo (1.242 líneas) quedó en `research/colab/sistema_trading.py` y compila. En el plan se añadieron el mapa de secciones, más observaciones y la fase 10 (informe diario por Telegram).
- **Siguiente paso:** fase 2, crear `backtesting/src/validation.py` y aplicarlo a `ma_crossover` y `mean_reversion`.
