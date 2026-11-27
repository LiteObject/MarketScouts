# MarketScouts

MarketScouts is a local research alert app. It collects public market signals, stores source evidence, builds consensus across independent scouts, and sends informational Telegram alerts for human review.

It is not an automatic trading system and does not place trades.

The bounded LLM classifier defaults to **DeepSeek** (`deepseek-chat`) through its OpenAI-compatible API. Ollama and Anthropic remain optional alternatives.

## Setup

```bash
python -m pip install -r requirements.txt
python -m marketscouts setup
python -m marketscouts init-db
```

`setup` only creates missing `.env`, `config/agents.yaml`, `config/portfolio_target.json`, and `config/portfolio_current.json` files. It preserves existing local files, so re-running it is safe.

Edit `.env` and `config/agents.yaml` for local settings. Keep secrets out of git.

Add your DeepSeek API key to `.env`:

```dotenv
DEEPSEEK_API_KEY=sk-...
```

The key is read from the environment variable named by `model.deepseek.api_key_env` (default `DEEPSEEK_API_KEY`). To use Ollama or Anthropic instead, change `model.provider` in `config/agents.yaml` and set the matching provider section; no code changes are required.

## LLM Classification

Each scout has a `use_llm` flag. When it is `true`, the scout sends only the evidence it already collected to the configured model and uses the returned direction, confidence, and reason. If the model is unavailable, the API key is missing, or the response cannot be validated after one repair retry, the scout keeps its deterministic result instead of failing. Set `use_llm: false` per scout for fully offline operation.

`smoke-test` always runs with LLM classification disabled so the local loop stays deterministic.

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

`run-all-scouts` skips any scout whose `scouts.<name>.enabled` flag is `false`. Running a scout explicitly with `run <agent>` ignores the flag.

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

Raw events are written with an upsert keyed on `(source, source_id)`, so re-running a scout over an overlapping filing or feed window reuses the existing evidence row instead of failing on a unique constraint.

## Tests

```bash
python -m pytest
```
