# MarketScouts

MarketScouts is a local research alert app. It collects public market signals, stores source evidence, builds consensus across independent scouts, and sends informational Telegram alerts for human review.

It is not an automatic trading system and does not place trades.

The bounded LLM classifier defaults to **DeepSeek** (`deepseek-chat`) through its OpenAI-compatible API. Ollama remains available as an optional local alternative.

## Setup

```bash
python -m pip install -r requirements.txt
python -m marketscouts setup
python -m marketscouts init-db
```

`setup` only creates missing `.env`, `config/agents.yaml`, `config/portfolio_target.json`, and `config/portfolio_current.json` files. It preserves existing local files, so re-running it is safe.

Edit `.env` and `config/agents.yaml` for local settings. Keep secrets out of git.

## Environment Variables

`setup` creates `.env` from `.env.example`. `.env` is gitignored, so secrets stay local.

| Variable | Required | Purpose |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | For LLM classification | Authenticates the default DeepSeek provider (`deepseek-chat`). Without it, scouts keep their deterministic results. |
| `TELEGRAM_BOT_TOKEN` | For live Telegram alerts | Bot token used by `telegram-dispatch`. |
| `TELEGRAM_CHAT_ID` | For live Telegram alerts | Destination chat or channel ID. Dry runs work without both Telegram values. |
| `ONCHAIN_API_KEY` | Optional | Whale Alert API key for the on-chain whale scout. Without it, that scout reports `skipped_no_api_key`. |
| `WHALE_ALERT_API_KEY` | Optional | Legacy alias for `ONCHAIN_API_KEY`; either name works. |

The DeepSeek key is read from the variable named by `model.deepseek.api_key_env` (default `DEEPSEEK_API_KEY`). To use Ollama instead, change `model.provider` to `ollama` in `config/agents.yaml`; no code changes are required.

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
