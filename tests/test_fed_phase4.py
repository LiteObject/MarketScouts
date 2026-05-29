from datetime import datetime, timezone
from pathlib import Path

from marketscouts.agents.fed_tone import run_fed_tone
from marketscouts.db import init_db, read_recent_signals
from marketscouts.sources.federal_reserve import (
    FedSpeech,
    build_fed_speech,
    extract_speech_body,
    parse_speeches_page,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "phase4"
BASE_TIME = datetime(2026, 1, 3, tzinfo=timezone.utc)


def test_fed_parser_extracts_dovish_tone():
    index_html = (FIXTURE_DIR / "fed_index.html").read_text(encoding="utf-8")
    speech_html = (FIXTURE_DIR / "fed_speech_dovish.html").read_text(encoding="utf-8")

    links = parse_speeches_page(index_html)
    assert len(links) == 1
    assert links[0].speaker == "Governor Jane Doe"
    assert links[0].title == "Inflation is cooling and policy can ease gradually"

    body_text = extract_speech_body(speech_html)
    speech = build_fed_speech(
        title=links[0].title,
        speaker=links[0].speaker,
        published_at=links[0].published_at,
        url=links[0].url,
        body_text=body_text,
    )

    assert speech.tone == "bullish"
    assert speech.score >= 2
    assert "inflation is cooling" in speech.excerpt.lower()


def test_fed_tone_runner_writes_a_dovish_signal(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    index_html = (FIXTURE_DIR / "fed_index.html").read_text(encoding="utf-8")
    speech_html = (FIXTURE_DIR / "fed_speech_dovish.html").read_text(encoding="utf-8")
    links = parse_speeches_page(index_html)
    body_text = extract_speech_body(speech_html)
    speech = FedSpeech(
        title=links[0].title,
        speaker=links[0].speaker,
        published_at=links[0].published_at,
        url=links[0].url,
        body_text=body_text,
        excerpt=body_text.split(".")[0],
        tone="bullish",
        score=3,
    )

    result = run_fed_tone(
        database_path=database_path,
        speeches=[speech],
        dry_run=False,
        now=BASE_TIME,
    )

    assert result["status"] == "signal_written"
    assert result["selected_signal"]["asset"] == "FED_POLICY"
    assert result["selected_signal"]["direction"] == "BULLISH"
    assert result["selected_signal"]["confidence"] >= 2
    assert len(result["selected_signal"]["evidence_ids"]) == 1
    assert result["speech_summaries"][0]["direction"] == "BULLISH"

    signals = read_recent_signals(database_path, days=1, now=BASE_TIME)
    assert len(signals) == 1
    assert signals[0].scout == "fed-tone"
