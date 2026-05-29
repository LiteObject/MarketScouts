# MarketScouts

MarketScouts is a local research alert app. It collects public market signals, stores source evidence, builds consensus across independent scouts, and sends informational Telegram alerts for human review.

It is not an automatic trading system and does not place trades.

The bounded LLM classifier defaults to a local Ollama server, so the standard setup does not require an Anthropic key.

## Setup

```bash
python -m pip install -r requirements.txt
python -m marketscouts setup
python -m marketscouts init-db
```

`setup` only creates missing `.env`, `config/agents.yaml`, `config/portfolio_target.json`, and `config/portfolio_current.json` files. It preserves existing local files, so re-running it is safe.

Edit `.env` and `config/agents.yaml` for local settings. Keep secrets out of git.

Start Ollama locally and pull the default models before running the classifier:

```bash
ollama pull llama3.1:8b-instruct
ollama pull llama3.2:3b-instruct
```

To swap model providers or model names, edit the `model` block in `config/agents.yaml`.

## Smoke Test

```bash
python -m marketscouts smoke-test
```

That runs the local deterministic loop: seed demo signals, write the portfolio drift signal, build consensus, and render the Telegram alert in dry-run mode.

## CLI

```bash
python -m marketscouts status
python -m marketscouts run portfolio-drift
python -m marketscouts run insider-buys
python -m marketscouts run institutional-holdings
python -m marketscouts run fed-tone
python -m marketscouts run onchain-whales
python -m marketscouts run consensus
python -m marketscouts run telegram-dispatch
python -m marketscouts run-all-scouts
python -m marketscouts smoke-test
```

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
```
