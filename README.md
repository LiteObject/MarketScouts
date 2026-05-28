# MarketScouts

MarketScouts is a local research alert app. It collects public market signals, stores source evidence, builds consensus across independent scouts, and sends informational Telegram alerts for human review.

It is not an automatic trading system and does not place trades.

## Setup

```bash
python -m pip install -r requirements-dev.txt
copy .env.example .env
copy config\agents.example.yaml config\agents.yaml
```

Edit `.env` and `config/agents.yaml` for local settings. Keep secrets out of git.

## Phase 1 Commands

```bash
python -m marketscouts init-db
python -m marketscouts status
```

The app falls back to `config/agents.example.yaml` when `config/agents.yaml` does not exist, so `status` can still show setup guidance on a fresh checkout.

## Phase 2 Loop

```bash
python -m marketscouts seed-demo-signals
python -m marketscouts run portfolio-drift
python -m marketscouts run consensus
python -m marketscouts run telegram-dispatch --dry-run
```

That sequence seeds two demo scouts, writes the third portfolio-drift signal, groups the consensus, and renders the Telegram alert without sending it.

## Tests

```bash
python -m pytest
python -m ruff check .
```
