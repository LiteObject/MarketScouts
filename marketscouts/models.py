from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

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
    payload: dict[str, Any] = Field(default_factory=dict)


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


class DispatchAttempt(BaseModel):
    consensus_id: int
    channel: str
    status: str
    attempted_at: datetime
    error: str | None = None
