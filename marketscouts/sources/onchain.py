from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol, runtime_checkable

from ..models import AssetClass, Direction

DEFAULT_ONCHAIN_MIN_VALUE_USD = 1_000_000


@dataclass(frozen=True)
class OnchainTransfer:
    asset: str
    amount_usd: float
    timestamp: datetime
    transaction_hash: str
    transfer_type: str
    asset_class: AssetClass = AssetClass.crypto
    from_entity: str | None = None
    to_entity: str | None = None
    direction: Direction | None = None
    url: str | None = None


@runtime_checkable
class OnchainProvider(Protocol):
    name: str

    def fetch_recent_transfers(
        self, *, lookback_hours: int = 24
    ) -> list[OnchainTransfer]: ...


@dataclass(frozen=True)
class WhaleAlertProvider:
    api_key: str
    base_url: str = "https://api.whale-alert.io/v1/transactions"
    name: str = "whale-alert"

    def fetch_recent_transfers(
        self, *, lookback_hours: int = 24
    ) -> list[OnchainTransfer]:
        payload = _fetch_json(
            self.base_url,
            api_key=self.api_key,
            lookback_hours=lookback_hours,
        )
        return normalize_whale_alert_payload(payload)


def load_default_onchain_provider(api_key: str | None) -> OnchainProvider | None:
    if not api_key:
        return None
    return WhaleAlertProvider(api_key=api_key)


def normalize_whale_alert_payload(payload: Any) -> list[OnchainTransfer]:
    transactions = payload.get("transactions", []) if isinstance(payload, dict) else []
    transfers: list[OnchainTransfer] = []

    for transaction in transactions:
        if not isinstance(transaction, dict):
            continue
        asset = str(
            transaction.get("symbol") or transaction.get("asset") or "UNKNOWN"
        ).upper()
        amount_usd = _parse_float(
            transaction.get("amount_usd") or transaction.get("usd")
        )
        timestamp = _parse_datetime(
            str(
                transaction.get("timestamp")
                or transaction.get("date")
                or transaction.get("time")
                or ""
            )
        )
        if timestamp is None:
            continue

        transfers.append(
            OnchainTransfer(
                asset=asset,
                amount_usd=amount_usd,
                timestamp=timestamp,
                transaction_hash=str(
                    transaction.get("hash") or transaction.get("transaction_hash") or ""
                ),
                transfer_type=str(
                    transaction.get("transfer_type")
                    or transaction.get("type")
                    or "unknown"
                ),
                from_entity=_optional_text(transaction.get("from"))
                or _optional_text(transaction.get("from_entity")),
                to_entity=_optional_text(transaction.get("to"))
                or _optional_text(transaction.get("to_entity")),
                direction=_parse_direction(transaction.get("direction")),
                url=_optional_text(transaction.get("url")),
            )
        )

    return transfers


def classify_transfer_direction(transfer: OnchainTransfer) -> Direction:
    if transfer.direction is not None:
        return transfer.direction

    normalized = " ".join(
        part.lower()
        for part in (
            transfer.transfer_type,
            transfer.from_entity or "",
            transfer.to_entity or "",
        )
        if part
    )

    if any(
        token in normalized
        for token in ("exchange_in", "deposit", "to exchange", "to_exchange")
    ):
        return Direction.bearish
    if any(
        token in normalized
        for token in ("exchange_out", "withdraw", "from exchange", "from_exchange")
    ):
        return Direction.bullish
    if any(token in normalized for token in ("accumulation", "buy", "inflow")):
        return Direction.bullish
    if any(token in normalized for token in ("sell", "outflow", "distribution")):
        return Direction.bearish
    return Direction.neutral


def filter_transfers(
    transfers: list[OnchainTransfer],
    *,
    min_value_usd: float = DEFAULT_ONCHAIN_MIN_VALUE_USD,
) -> list[OnchainTransfer]:
    return [transfer for transfer in transfers if transfer.amount_usd >= min_value_usd]


def _fetch_json(url: str, *, api_key: str, lookback_hours: int) -> dict[str, Any]:
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise RuntimeError(
            "Missing dependency httpx. Run: python -m pip install -r requirements.txt"
        ) from exc

    params = {"api_key": api_key, "max_age": lookback_hours * 3600}
    headers = {"Accept": "application/json"}
    with httpx.Client(headers=headers, follow_redirects=True, timeout=20) as client:
        response = client.get(url, params=params)
        response.raise_for_status()
        return response.json()


def _parse_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_datetime(value: str) -> datetime | None:
    if not value:
        return None
    normalized = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def _parse_direction(value: Any) -> Direction | None:
    if value is None:
        return None
    normalized = str(value).strip().upper()
    try:
        return Direction(normalized)
    except ValueError:
        return None


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
