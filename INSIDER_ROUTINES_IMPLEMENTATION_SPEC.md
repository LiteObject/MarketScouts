# Insider Routines Implementation Specification

This document turns the onboarding prompt in `Example.md` into an implementation-ready plan for the MarketScouts app.

The goal is not to build an automatic trading system. The goal is to build a research alert system that collects public signals, classifies them into structured observations, and sends a notification only when enough independent scouts agree. The output should be treated as a prompt for human review, not financial advice and not an order to buy or sell.

## Recommended Approach

Use a hybrid architecture:

- Deterministic Python code fetches and parses source data.
- The LLM only summarizes or classifies evidence already collected by the code.
- Every signal is stored with source evidence, timestamps, and raw payload references.
- The consensus engine emits consensus only when multiple scouts agree on the same asset and direction.
- The Telegram dispatcher sends alerts but never places trades.

Avoid asking an LLM to independently browse the web and decide what happened. That creates unverifiable output. Fetch the data first, then ask the model to classify bounded evidence.

## System Overview

```mermaid
flowchart LR
    Sources[Public data sources] --> Ingest[Source adapters]
    Ingest --> Normalize[Normalize raw events]
    Normalize --> Scouts[Scout agents]
    Scouts --> Signals[(SQLite signals)]
    Signals --> ConsensusEngine[Consensus engine]
    ConsensusEngine --> Consensus[(SQLite consensus)]
    Consensus --> TelegramDispatcher[Telegram dispatcher]
    TelegramDispatcher --> Telegram[Telegram bot]
```

## Core Concepts

- Raw event: A source-specific observation, such as one Form 4 transaction or one 13F holding change.
- Signal: A scout's structured interpretation of one or more raw events.
- Consensus event: A grouped signal emitted when enough distinct scouts agree.
- Dispatch: A delivery attempt for one consensus event.
- Run: One execution of one agent, including status, duration, and error details.

## Repository Layout

MarketScouts is the app and `marketscouts` is the Python package.

```text
MarketScouts/
  marketscouts/
    __init__.py
    __main__.py
    cli.py
    config.py
    db.py
    models.py
    logging.py
    llm.py
    sources/
      sec.py
      federal_reserve.py
      onchain.py
      portfolio.py
    agents/
      base.py
      insider_buys.py
      institutional_holdings.py
      fed_tone.py
      onchain_whales.py
      portfolio_drift.py
      consensus.py
      telegram_dispatch.py
    prompts/
      scout_classification.md
      fed_classification.md
  config/
    agents.example.yaml
    portfolio_target.example.json
    portfolio_current.example.json
  tests/
    fixtures/
    test_sec_source.py
    test_fed_source.py
    test_consensus.py
    test_telegram_dispatcher.py
  README.md
  requirements.txt
```

## Dependencies

Start with a small dependency set. DeepSeek is called through its OpenAI-compatible HTTP API using `httpx`, so no provider SDK is required:

```text
httpx
pydantic
python-dotenv
pyyaml
tenacity
```

Optional dependencies:

```text
pytest
pytest-httpx
ruff
```

Keep the production pipeline independent of broad free-form chains for signal generation.

## Configuration

Use a `.env` file for secrets and a YAML file for non-secret runtime settings.

### `.env`

```dotenv
DEEPSEEK_API_KEY=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
ONCHAIN_API_KEY=
```

`ANTHROPIC_API_KEY` remains supported when `model.provider` is set to `anthropic`.

### `config/agents.example.yaml`

```yaml
database_path: ~/.marketscouts/state.db
log_dir: ~/.marketscouts/logs
model:
  provider: deepseek
  default: deepseek-chat
  fast: deepseek-chat
  deepseek:
    base_url: https://api.deepseek.com
    api_key_env: DEEPSEEK_API_KEY
sec:
  user_agent: MarketScouts contact@example.com
consensus:
  min_agree: 3
  window_days: 7
  cooldown_hours: 72
scouts:
  insider_buys:
    enabled: true
    use_llm: true
    min_buy_usd: 100000
  institutional_holdings:
    enabled: true
    use_llm: true
    min_change_usd: 50000000
  fed_tone:
    enabled: true
    use_llm: true
    lookback_days: 7
  onchain_whales:
    enabled: true
    use_llm: true
    min_transfer_usd: 5000000
  portfolio_drift:
    enabled: true
    use_llm: true
    drift_threshold_pp: 5.0
dispatch:
  telegram_enabled: true
  dry_run: false
```

## Data Model

Use Pydantic models for runtime validation and SQLite for storage.

```python
from datetime import datetime
from enum import StrEnum
from pydantic import BaseModel, Field


class Direction(StrEnum):
    bullish = "BULLISH"
    bearish = "BEARISH"
    neutral = "NEUTRAL"


class AssetClass(StrEnum):
    equity = "equity"
    crypto = "crypto"
    macro = "macro"


class RawEvent(BaseModel):
    source: str
    source_id: str
    asset: str
    asset_class: AssetClass
    event_type: str
    occurred_at: datetime
    url: str | None = None
    payload: dict = Field(default_factory=dict)


class Signal(BaseModel):
    scout: str
    asset: str
    asset_class: AssetClass
    direction: Direction
    confidence: int = Field(ge=1, le=5)
    reason: str
    evidence_ids: list[str]
    created_at: datetime


class ConsensusEvent(BaseModel):
    asset: str
    asset_class: AssetClass
    direction: Direction
    scout_names: list[str]
    signal_ids: list[int]
    reasons: list[str]
    created_at: datetime
```

## SQLite Schema

Create schema through `marketscouts/db.py`, not ad hoc SQL in every agent.

```sql
CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS raw_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    asset TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    event_type TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    url TEXT,
    payload_json TEXT NOT NULL,
    inserted_at TEXT NOT NULL,
    UNIQUE(source, source_id)
);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scout TEXT NOT NULL,
    asset TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    direction TEXT NOT NULL,
    confidence INTEGER NOT NULL,
    reason TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS consensus (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    direction TEXT NOT NULL,
    scouts_json TEXT NOT NULL,
    signal_ids_json TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    dispatched INTEGER NOT NULL DEFAULT 0,
    UNIQUE(asset, direction, scouts_json, date(created_at))
);

CREATE TABLE IF NOT EXISTS dispatch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    consensus_id INTEGER NOT NULL,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    error TEXT,
    FOREIGN KEY(consensus_id) REFERENCES consensus(id)
);
```

## Agent Interface

Each agent should expose the same interface.

```python
class Agent:
    name: str

    def run(self) -> int:
        """Run the agent once. Return process exit code."""
```

Each scout should do four things:

1. Load config.
2. Fetch or read source data.
3. Persist raw events.
4. Persist one or more structured signals.

The consensus engine and Telegram dispatcher should not call the LLM.

## Source Adapters

### SEC Adapter

File: `marketscouts/sources/sec.py`

Responsibilities:

- Set a SEC-compliant `User-Agent` header.
- Fetch recent Form 4 filings.
- Fetch 13F filings for a configured CIK list.
- Parse XML documents into typed raw events.
- Retry transient HTTP failures with backoff.

Recommended headers:

```python
HEADERS = {
    "User-Agent": "MarketScouts contact@example.com",
    "Accept-Encoding": "gzip, deflate",
}
```

Use a real contact address in production.

### Federal Reserve Adapter

File: `marketscouts/sources/federal_reserve.py`

Responsibilities:

- Read the Federal Reserve speeches page.
- Extract speech links, dates, titles, speakers, and body text.
- Filter by lookback window.
- Return bounded excerpts for LLM classification.

### On-chain Adapter

File: `marketscouts/sources/onchain.py`

Responsibilities:

- Provide a provider interface so the app can use Whale Alert, Etherscan, Bitquery, or another configured API.
- Normalize transfers into asset, amount, USD value, from label, to label, and transaction hash.
- Keep the scout disabled if no provider key is configured.

Do not pretend on-chain data is available if no provider is configured. Return a skipped run with a clear log message.

### Portfolio Adapter

File: `marketscouts/sources/portfolio.py`

Responsibilities:

- Read `portfolio_target.json` and `portfolio_current.json`.
- Validate allocation percentages and current values.
- Return drift calculations for the portfolio drift scout.

## Scout Specifications

### Insider Buy Scout

Purpose: Find meaningful open-market insider buys.

Inputs:

- Recent SEC Form 4 filings.
- Minimum transaction value from config, default `100000`.

Rules:

- Include transaction code `P` only.
- Include officers and directors only.
- Include buys with total value >= configured minimum.
- Group multiple buys by the same insider, issuer, and date.
- Emit the strongest single signal per run.

Signal direction:

- Qualifying insider buy: `BULLISH`.
- No qualifying event: either emit no signal, or emit `NEUTRAL` with low confidence. Prefer no signal for consensus purity.

Confidence guide:

- 1: Director or lower visibility insider near threshold.
- 3: CFO, president, chair, or multiple directors.
- 5: CEO buying more than $1M or clustered senior insider buying.

Evidence required:

- Filing accession number.
- Issuer name and ticker if available.
- Insider name and role.
- Transaction value.
- SEC filing URL.

### Institutional Holdings Scout

Purpose: Detect large public portfolio changes from watched funds.

Inputs:

- Watched CIKs.
- Current and previous 13F-HR information tables.
- Minimum position or change value from config, default `50000000`.

Default fund list:

```yaml
funds:
  - name: Berkshire Hathaway
    cik: "0001067983"
  - name: Bridgewater Associates
    cik: "0001350694"
  - name: Renaissance Technologies
    cik: "0001037389"
  - name: Citadel Advisors
    cik: "0001423053"
  - name: Two Sigma Investments
    cik: "0001179392"
```

Rules:

- Compare latest quarter against prior quarter for each fund.
- Classify as `NEW_POSITION`, `INCREASED`, `DECREASED`, or `EXITED`.
- Ignore changes below threshold.
- Emit the strongest move per run, or one signal per asset if you want broader coverage.

Signal direction:

- New or increased position: `BULLISH`.
- Exited or materially decreased position: `BEARISH`.

Confidence guide:

- 1: One fund, just over threshold.
- 3: Large move from one watched fund.
- 5: Multiple watched funds aligned or more than $1B from a high-conviction fund.

Evidence required:

- Fund name and CIK.
- Filing accession numbers for both quarters.
- Asset identifier.
- Prior value, current value, and delta.
- SEC filing URLs.

### Fed Tone Scout

Purpose: Detect macro tone from Federal Reserve communications.

Inputs:

- Fed speeches and statements from the last configured lookback period.
- Extracted quotes and metadata.

Rules:

- Classify each speech as hawkish, dovish, or neutral.
- Aggregate the window.
- Emit one `MACRO` signal.

Signal direction for risk assets:

- Dovish tilt: `BULLISH`.
- Hawkish tilt: `BEARISH`.
- Mixed or weak evidence: `NEUTRAL` or no signal.

LLM usage:

- Allowed for classification because the evidence text is bounded.
- The prompt must include only the extracted speech excerpts and require JSON output.

Evidence required:

- Speech title.
- Speaker.
- Date.
- URL.
- One supporting quote per classification.

### On-chain Whale Scout

Purpose: Detect large crypto transfers that may indicate accumulation or distribution.

Inputs:

- Configured on-chain provider.
- Transfers for BTC, ETH, WBTC, WETH, USDC, and USDT.
- Minimum USD threshold from config, default `5000000`.

Rules:

- CEX to private wallet: accumulation.
- Private wallet to CEX: distribution.
- Stablecoin inflows to exchanges are not automatically bullish. Treat them as `MACRO` with lower confidence unless paired with asset-specific evidence.
- Disable this scout if provider data is unavailable.

Signal direction:

- Accumulation: `BULLISH` on the asset.
- Distribution: `BEARISH` on the asset.
- Ambiguous labeled wallets: no signal.

Evidence required:

- Transaction hash.
- Chain.
- Asset.
- USD value.
- From and to labels.
- Provider URL.

### Portfolio Drift Scout

Purpose: Flag where the user's actual holdings drift from target allocation.

Inputs:

- `config/portfolio_target.json`
- `config/portfolio_current.json`

Rules:

- Calculate current percentage by current USD value.
- Compare current percentage against target percentage.
- Flag absolute drift >= configured threshold.
- Emit the largest drift.

Signal direction:

- Underweight: `BULLISH`, meaning the portfolio plan says to add.
- Overweight: `BEARISH`, meaning the portfolio plan says to trim.

Important wording: The portfolio drift scout is not saying the asset is good or bad. It is saying the user's allocation is off target.

## Consensus Engine

Purpose: Convert scout signals into higher-confidence alerts.

Inputs:

- Signals from the rolling configured window.
- Consensus config.

Rules:

- Ignore `NEUTRAL` signals.
- Group by `(asset, asset_class, direction)`.
- Count each scout at most once per group, using only its latest signal.
- Fire consensus when distinct scout count >= `min_agree`.
- Apply cooldown so the same asset and direction does not dispatch repeatedly.
- Store consensus with signal IDs and reasons.

Suggested default:

```yaml
min_agree: 3
window_days: 7
cooldown_hours: 72
```

Pseudo-code:

```python
signals = db.read_recent_signals(days=window_days)
groups = group_latest_by_scout(signals, key=(asset, asset_class, direction))

for key, group in groups.items():
    if len(group.distinct_scouts) < min_agree:
        continue
    if db.has_recent_consensus(key, hours=cooldown_hours):
        continue
    db.insert_consensus(key, group)
```

## Telegram Dispatcher

Purpose: Send pending consensus events.

Inputs:

- Undispatched consensus rows.
- Telegram bot settings.

Rules:

- Telegram is the only production dispatch channel.
- `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are required unless `dry_run` is enabled.
- In `dry_run`, render and log the message without calling Telegram.
- Mark consensus as dispatched only after Telegram delivery succeeds.
- Store all dispatch attempts.
- Never include direct trading instructions like "buy now" or "sell now".

Recommended Telegram message header:

```text
[MarketScouts] Consensus signal: BULLISH AAPL
```

Recommended Telegram message sections:

- Asset and direction.
- Scouts that agreed.
- Evidence summary.
- Links to source filings or transactions.
- Risk boundary: informational alert only.

Implementation notes:

- Use Telegram Bot API `sendMessage`.
- Prefer plain text at first to avoid Markdown escaping bugs.
- Keep messages under Telegram's length limit by truncating evidence summaries and preserving source links.

## LLM Prompt Contract

Use the LLM for bounded classification, not data discovery.

Prompt requirements:

- Include the exact evidence payload.
- Tell the model not to use outside information.
- Require JSON output.
- Validate JSON with Pydantic.
- Retry once with a repair prompt if JSON is malformed.

Example classification prompt:

```text
You classify financial evidence for a research alert system.

Rules:
- Use only the evidence below.
- Do not recommend trades.
- Do not invent missing facts.
- Return exactly one JSON object.

Allowed directions: BULLISH, BEARISH, NEUTRAL.
Confidence must be an integer from 1 to 5.

Evidence:
{evidence_json}

Return schema:
{
  "asset": "string",
  "direction": "BULLISH|BEARISH|NEUTRAL",
  "confidence": 1,
  "reason": "one sentence",
  "supporting_evidence_ids": ["string"]
}
```

## CLI

Expose a command line interface so local runs and future schedulers use the same entry points.

```bash
python -m marketscouts init-db
python -m marketscouts run insider-buys
python -m marketscouts run institutional-holdings
python -m marketscouts run fed-tone
python -m marketscouts run onchain-whales
python -m marketscouts run portfolio-drift
python -m marketscouts run consensus
python -m marketscouts run telegram-dispatch
python -m marketscouts run-all-scouts
python -m marketscouts status
```

Useful flags:

```bash
--dry-run          # Do not write signals or send alerts
--since YYYY-MM-DD # Override lookback start
--json             # Print structured output
--verbose          # Include debug logs
```

## Scheduling

Scheduler scripts are deferred. The first implementation should focus on a reliable manual CLI loop, tests, and Telegram dry-runs before adding background execution.

The CLI should still be scheduler-friendly: every agent runs through `python -m marketscouts`, exits with a meaningful status code, and logs enough context for a future Task Scheduler, cron, launchd, or systemd integration.

Future default schedule:

```text
Insider Buy Scout              daily 06:00       SEC Form 4 insider buys
Institutional Holdings Scout   Sunday 19:00      13F institutional moves
Fed Tone Scout                 Monday 08:00      Fed speech sentiment
On-chain Whale Scout           every 6 hours     On-chain whale moves
Portfolio Drift Scout          daily 17:00       Portfolio drift
Consensus Engine               every 30 minutes  Consensus
Telegram Dispatcher            every 30 minutes  Dispatch
```

## Phase-by-Phase Implementation Plan

Create this plan before implementation and use it as the build order. Do not add scheduler scripts in the initial implementation.

### Phase 1: Application foundation

- Create the `marketscouts` package and CLI entry point.
- Add config loading from `.env` and `config/agents.yaml`.
- Add config templates without real secrets.
- Add Pydantic models for raw events, signals, consensus events, and dispatch attempts.
- Add SQLite schema creation in `marketscouts/db.py`.
- Add agent run tracking and structured logging.

Acceptance criteria:

- `python -m marketscouts init-db` creates all tables.
- `python -m marketscouts status` prints the config path, DB path, enabled scouts, and Telegram dry-run status without leaking secrets.
- Missing config files produce clear setup guidance.

### Phase 2: Local portfolio loop

- Implement the portfolio source adapter.
- Implement the portfolio drift scout first because it needs no external API.
- Add `seed-demo-signals` to create two extra fixture signals for the same asset and direction.
- Implement consensus grouping and cooldown.
- Implement Telegram dispatcher dry-run rendering without making a Telegram network call.

Acceptance criteria:

- The portfolio drift scout can read target/current portfolio JSON and emit a drift signal with evidence IDs.
- Three fixture signals from distinct scouts create one consensus event.
- Duplicate signals from the same scout do not count twice.
- Cooldown prevents repeated alerts.
- Telegram dispatcher dry-run renders the Telegram message and records a dispatch attempt without marking a failed send as delivered.

### Phase 3: Telegram dispatcher

- Implement Telegram Bot API delivery for the Telegram dispatcher.
- Require `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` when `dry_run` is false.
- Record every dispatch attempt in `dispatch_log`.
- Leave consensus undispatched when Telegram delivery fails.

Acceptance criteria:

- Mocked Telegram success marks consensus as dispatched.
- Mocked Telegram failure leaves consensus pending for retry.
- Only Telegram configuration, delivery code, and dispatcher tests are in scope.

### Phase 4: Deterministic external scouts

- Implement the insider buy scout with SEC Form 4 fixtures first, then live SEC fetching.
- Implement the institutional holdings scout with SEC 13F fixtures first, then live SEC fetching.
- Implement the Fed tone scout's Federal Reserve source parser with saved HTML fixtures.
- Implement the on-chain whale scout behind a provider interface and skip cleanly when no provider key exists.

Acceptance criteria:

- Each scout can run with fixtures in tests.
- Each scout persists raw events and signals.
- No scout emits a signal without evidence IDs and source links.
- Unit tests do not require live SEC, Fed, Telegram, or on-chain network access.

### Phase 5: Bounded LLM classification

- Add the `llm.py` wrapper.
- Add prompt templates for bounded classification.
- Require JSON output and validate it with Pydantic.
- Retry once with a repair prompt if JSON is malformed.
- Keep deterministic fallback rules where they are reliable.

Acceptance criteria:

- Bad model JSON fails gracefully and falls back to the deterministic result.
- Prompts cannot classify evidence not included in the payload.
- Missing or invalid provider credentials fall back to deterministic results for every scout.

### Phase 6: Operator workflow and hardening

- Add a smoke-test command or documented smoke-test sequence.
- Update `README.md` after the CLI and first scout are working.
- Add install/setup guidance that preserves existing `.env` and portfolio config files.
- Keep scheduler scripts explicitly deferred.

Acceptance criteria:

- A fresh user can initialize config and database from templates.
- Manual smoke tests work through the CLI.
- Re-running setup does not destroy user secrets or portfolio config.
- Tests pass without live network access.

Implemented in this repo:

- `python -m marketscouts setup` creates missing `.env`, `config/agents.yaml`, and portfolio config files from templates without overwriting existing local files.
- `python -m marketscouts smoke-test` runs the deterministic local loop end to end with Telegram dry-run delivery.

### Deferred: Scheduler scripts

- Windows Task Scheduler, cron, launchd, systemd timers, and APScheduler daemon support are out of scope for the first implementation.
- Add scheduling only after the manual CLI loop, Telegram dispatch, and core tests are stable.

## Tests

Use fixtures and mocked HTTP. Do not make unit tests depend on live SEC, Fed, or on-chain APIs.

Minimum test set:

- SEC Form 4 XML parser extracts insider buy fields.
- SEC 13F parser compares current and previous quarters.
- Fed parser extracts speech metadata and body text from fixture HTML.
- Portfolio drift calculation handles overweight, underweight, and missing files.
- Consensus engine counts distinct scouts correctly.
- Consensus engine cooldown suppresses duplicate consensus.
- Telegram dispatcher does not mark dispatched after Telegram failure.
- CLI returns non-zero exit code on invalid config.

Suggested commands:

```bash
python -m pytest
python -m ruff check .
```

## Security and Safety

- Never log API keys or Telegram tokens.
- Keep `.env` out of git.
- Make dispatch messages informational.
- Include source links in alerts.
- Include confidence and evidence count.
- Avoid language that implies guaranteed returns.
- Do not integrate brokerage APIs.
- Do not place trades.

## Failure Modes

Handle these explicitly:

- Missing Python dependency: print install command.
- Missing `.env`: copy example and open it.
- Bad DeepSeek key or unreachable provider: fall back to deterministic scout results.
- SEC rate limit: retry with backoff, then skip run.
- On-chain provider missing: skip the on-chain whale scout without failing the whole suite.
- Telegram delivery failure: keep consensus undispatched for retry.
- Scheduler permission failure: out of scope until scheduler scripts are added.

## Manual Smoke Test

After implementation, run this sequence:

```bash
python -m marketscouts init-db
python -m marketscouts run portfolio-drift --dry-run --verbose
python -m marketscouts run insider-buys --dry-run --verbose
python -m marketscouts run consensus --dry-run --verbose
python -m marketscouts run telegram-dispatch --dry-run --verbose
python -m marketscouts status
```

For a full end-to-end test without waiting for real scouts, add a fixture command:

```bash
python -m marketscouts seed-demo-signals
python -m marketscouts run consensus
python -m marketscouts run telegram-dispatch --dry-run
```

## Repository Notes for MarketScouts

This repository is the MarketScouts app.

Recommended setup:

1. Add the `marketscouts/` package described above.
2. Keep reusable source parsing and LLM classification code behind deterministic interfaces.
3. Replace broad prompts like "develop a trading strategy" with bounded scout prompts.
4. Add tests before live integrations.
5. Update `README.md` after the CLI and first scout are working.

## Acceptance Criteria for the Finished Project

The implementation is ready when all of the following are true:

- A fresh user can initialize config and database from templates.
- Each scout can run independently from the CLI.
- Each emitted signal has evidence IDs and source links.
- The consensus engine requires distinct scouts and obeys cooldown.
- The Telegram dispatcher can dry-run and send Telegram alerts.
- Re-running the installer does not destroy user secrets or portfolio config.
- Tests pass without live network access.
- Live smoke tests are documented separately from unit tests.

## What Not To Build

- Brokerage integrations.
- Automatic trading.
- Price target generation without a defined valuation model.
- Alerts based only on generic news search snippets.
- LLM browsing as the source of truth.

## First Implementation Step

Start with the portfolio drift scout, consensus engine, and database schema. That gives the project a working local loop without external API keys:

1. Read portfolio config.
2. Emit a drift signal.
3. Insert two additional demo signals.
4. Let the consensus engine create consensus.
5. Let the Telegram dispatcher dry-run the Telegram dispatch.

Once that path works, add the insider buy scout and institutional holdings scout with SEC fixtures. That sequence keeps the project testable while the external source adapters mature.