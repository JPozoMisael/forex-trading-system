# Base de datos

PostgreSQL 13+ (probado en 16.4). TimescaleDB es **opcional**: si el servidor la tiene, `candles` y `account_snapshots` se vuelven hypertables; si no, son tablas normales y el sistema funciona igual.

- Esquema completo: [infra/postgres/init.sql](../infra/postgres/init.sql) (versión 3, idempotente).
- Aplicarlo a cualquier BD: `python scripts/init_db.py`. Para ver el estado sin cambiar nada: `--verificar`.

## Cómo crear o actualizar la base

| Dónde está la BD | Qué hacer |
|---|---|
| Docker local (`docker-compose-dev.yml`) | Nada: `init.sql` se ejecuta solo al crear el volumen. Si el volumen ya existía, `python scripts/init_db.py`. |
| Dokploy / servidor | Crear la BD vacía (ya está hecha). Nada más: `scripts/run_all.py` ejecuta `init_db.py` en cada arranque (log: "✅ Esquema de la BD al día"). A mano, si hace falta: `python /app/scripts/init_db.py` en la terminal del contenedor. |
| Otra PC con Postgres | Si la BD aún no existe, ejecutar [00_create_database.sql](../infra/postgres/00_create_database.sql) como `postgres` (HeidiSQL o psql): crea el usuario `forex` y la BD vacía. Luego completar `POSTGRES_*` en `.env` y ejecutar `python scripts/init_db.py`. |
| BD con el esquema v1 | `python scripts/init_db.py`: agrega lo nuevo sin perder datos. Si además venía de la versión OANDA antigua, antes correr `migrations/001_xm_mt5.sql`. |

El script trabaja en **una sola transacción**: si algo falla, la BD queda como estaba.

## Diagrama

```mermaid
erDiagram
    signals ||--o{ orders : "signal_id"
    signals ||--o{ risk_events : "signal_id"
    orders  ||--o{ risk_events : "order_id"
    backtest_runs ||--o{ backtest_trades : "run_id"
    candles { text pair PK  text granularity PK  timestamptz timestamp PK  float open_high_low_close  bigint volume }
    signals { bigint id PK  text pair  text strategy_name  text direction  timestamptz timestamp  jsonb metadata }
    orders  { bigint id PK  text pair  text direction  text status  text execution_mode  float pnl  float r_multiple }
    account_snapshots { text source PK  timestamptz timestamp PK  float balance  float equity }
    risk_events { bigint id PK  text type  text reason }
    backtest_runs { bigint id PK  text strategy_name  jsonb metrics_oos  float p_value  text verdict }
    backtest_trades { bigint id PK  bigint run_id FK  text sample  float r_net }
```

## Tablas

| Tabla | Quién escribe | Para qué | Estado |
|---|---|---|---|
| `candles` | data-collector | Velas OHLC cerradas. PK `(pair, granularity, timestamp)` | En uso |
| `signals` | strategy-engine | Cada señal de cada estrategia | En uso |
| `model_evaluations` | strategy-engine | Lo que vio el modelo en **cada** vela, opere o no: probabilidades, precio, ATR, SL/TP y los datos que más pesaron. El reporte de las 8:00 lo usa para el repaso «qué habría pasado». PK `(pair, granularity, timestamp, strategy_name)` | En uso (v3) |
| `signal_context` | monitoring | Análisis por temporalidad de cada señal avisada: order blocks, liquidez, estructura (`analisis`) y lo que tenía a favor/en contra (`flags`). El aviso de cierre repite el análisis de entrada y el balance semanal compara el R según los flags. Se une a `orders` por `pair`, `strategy_name` y `metadata->'signal'->>'timestamp'`. PK `(pair, strategy_name, signal_ts)` | En uso (v5) |
| `retrain_exams` | `scripts/examen_reentrenamiento.py` (lo lanza el monitoring cada trimestre) | Examen de reentrenamiento: error del modelo sin reentrenar (campeón) y del reentrenado con 3 meses más (retador) en un trimestre que ninguno vio, su diferencia con IC 95 % y el veredicto. Solo medición. PK `(trimestre, pair, granularity)` | En uso (v7) |
| `orders` | risk-manager (reserva), execution-engine | Órdenes y posiciones, de `pending` a `closed`. Las limitadas (v6, solo simulación) pasan por `working` mientras esperan el precio; la señal original (con `order_type` y `expires_at`) va en `metadata->'signal'` | En uso |
| `schema_version` | `init.sql` | Versión del esquema aplicada | En uso |
| `account_snapshots` | execution-engine (pendiente) | Historial de balance y equity, para la curva de capital real | Preparada |
| `risk_events` | risk-manager | Señales rechazadas (con la señal y su SL/TP en `metadata`), para saber por qué no se operó y seguirlas en sombra (`monitoring/src/shadow.py`) | En uso desde 2026-12-29 |
| `backtest_runs` | backtester (fase 2) | Cada validación: periodo, parámetros, métricas IS/OOS, p-valor, IC, veredicto, commit | Preparada |
| `backtest_trades` | backtester (fase 2) | Operaciones de cada validación, en R | Preparada |

## Vistas

Separan siempre por `execution_mode`, porque mezclar simulación (`sim`) con cuenta MT5 (`mt5`) engaña. Los días son días UTC.

| Vista | Muestra |
|---|---|
| `v_strategy_performance` | Por estrategia: operaciones, acierto, PnL, R promedio, profit factor |
| `v_pair_performance` | Lo mismo por par |
| `v_daily_pnl` | PnL y R por día |
| `v_equity_curve` | PnL y R acumulados, operación por operación |
| `v_open_positions` | Posiciones abiertas y desde hace cuántos minutos |
| `v_signal_funnel` | Por día: señales → órdenes reservadas → ejecutadas → cerradas |
| `v_backtest_summary` | Últimas validaciones con sus métricas fuera de muestra y el veredicto |

## Protecciones que pone la BD

- **Un trade activo por par y por grupo** (`ux_orders_un_activo_por_par_grupo`, v4; v6 con tres grupos y `working`): segunda barrera además de la regla del risk-manager. Si dos señales del mismo par y del mismo grupo llegan a la vez, la BD rechaza la segunda reserva y el risk-manager la descarta. Grupos: el modelo (0), la prueba/práctica (1, `SIDE_GROUP`) y la práctica OB con órdenes limitadas (2, `OB_GROUP`); así ninguna bloquea a las otras. Una orden limitada en espera (`working`) cuenta como activa. Las listas del índice deben coincidir con `shared/models.py` (lo comprueba un test).
- **CHECK** de valores válidos en `status`, `direction`, granularidad, `confidence` y precios de velas (`low > 0`, `low <= high`).
- **`updated_at` automático** (trigger) en `orders`.
- **`r_multiple`** calculado (`pnl / risk_amount`): el resultado de cada orden en R, la misma unidad que usa la validación del backtest.
- **Zona horaria UTC** como valor por defecto de la base.

## Reglas para cambiar el esquema

1. Editar `init.sql` manteniéndolo idempotente (`IF NOT EXISTS`, `pg_temp.agregar_restriccion`, `DROP VIEW` + `CREATE VIEW`), subir la versión en `schema_version` y probarlo dos veces seguidas sobre una BD vacía y sobre una con datos.
2. Precios y montos en `DOUBLE PRECISION`, nunca `NUMERIC`: psycopg2 devolvería `Decimal` y rompería la aritmética del simulador y de la reconciliación.
3. Nunca poner restricciones que puedan fallar al marcar una orden `filled` o `closed` (`exit_reason`, `units`, `execution_mode`, ticket). Si fallan, queda una posición real abierta sin registrar en la BD. Solo se permiten restricciones que fallen al **reservar**, que es seguro (la orden se rechaza).
4. Sin compresión de TimescaleDB en `candles`: el data-collector hace upsert de velas recientes, y en chunks comprimidos eso puede fallar.
