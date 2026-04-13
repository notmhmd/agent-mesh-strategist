# agent-mesh-strategist

Minimal **LLM strategist** worker for the agent mesh. This service is **not** on the execution path.

## Role of the LLM

- **Analysis**: qualitative read of regime and narrative.
- **Regime**: compact label for downstream sizing and risk context.
- **Narrative memory**: structured snapshot stored in Postgres and Redis for other agents.

The **execution gateway** stays **LLM-free**; this worker never calls Alpaca, brokers, or trading APIs.

## Data flow

```
Strategist (this service) → Postgres (`market_intelligence`) + Redis (`strategist:latest`)
    → (future) signal / risk / execution agents (read-only from DB/Redis)
```

## Behavior

- On each interval (`STRATEGIST_INTERVAL_SEC`, default `120`), calls **litellm.completion** with JSON response format.
- Expected JSON: `regime`, `sentiment_score` (-1..1), `summary`, `regime_multiplier` (0..1.5).
- Inserts a row into `market_intelligence` (if the table exists; otherwise logs and continues).
- Sets Redis key `strategist:latest` with the same payload plus `created_at`, TTL **3600** seconds.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp env.example .env
# edit .env
export PYTHONPATH=src
python -m strategist.main
```

## Docker

```bash
docker build -t agent-mesh-strategist .
docker run --env-file .env agent-mesh-strategist
```

## Postgres table (assumed)

```sql
CREATE TABLE market_intelligence (
  regime VARCHAR NOT NULL,
  sentiment_score NUMERIC NOT NULL,
  regime_multiplier NUMERIC NOT NULL,
  summary TEXT NOT NULL,
  source VARCHAR DEFAULT 'LLM',
  created_at TIMESTAMPTZ DEFAULT now()
);
```

Adjust types if your schema differs.
