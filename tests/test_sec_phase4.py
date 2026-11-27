from datetime import datetime, timezone
from pathlib import Path

from marketscouts.agents.insider_buys import run_insider_buys
from marketscouts.agents.institutional_holdings import run_institutional_holdings
from marketscouts.db import init_db, read_raw_events_by_ids, read_recent_signals
from marketscouts.sources.sec import (
    Form4Filing,
    ThirteenFFiling,
    compare_13f_holdings,
    parse_13f_information_table,
    parse_form4_xml,
    pick_best_form4_group,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "phase4"
BASE_TIME = datetime(2026, 1, 3, tzinfo=timezone.utc)


def test_form4_parser_prefers_grouped_buys():
    xml_text = (FIXTURE_DIR / "form4_aapl_buys.xml").read_text(encoding="utf-8")
    transactions = parse_form4_xml(
        xml_text,
        accession_number="0000000000-26-000001",
        filing_url="https://www.sec.gov/Archives/edgar/data/0000000000/000000000026000001/index.htm",
        filed_at=BASE_TIME,
        xml_url="https://www.sec.gov/Archives/edgar/data/0000000000/000000000026000001/form4.xml",
    )

    assert len(transactions) == 2
    assert {transaction.transaction_code for transaction in transactions} == {"P"}
    assert {transaction.ticker for transaction in transactions} == {"AAPL"}

    best_group = pick_best_form4_group(transactions, min_buy_usd=100_000)
    assert best_group is not None
    assert len(best_group) == 2
    assert (
        sum(transaction.transaction_value_usd for transaction in best_group) == 382500.0
    )


def test_insider_buys_runner_writes_signal_and_raw_events(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    xml_text = (FIXTURE_DIR / "form4_aapl_buys.xml").read_text(encoding="utf-8")
    filing = Form4Filing(
        accession_number="0000000000-26-000001",
        filing_url="https://www.sec.gov/Archives/edgar/data/0000000000/000000000026000001/index.htm",
        filed_at=BASE_TIME,
        xml_text=xml_text,
        xml_url="https://www.sec.gov/Archives/edgar/data/0000000000/000000000026000001/form4.xml",
    )

    result = run_insider_buys(
        database_path=database_path,
        filings=[filing],
        dry_run=False,
        now=BASE_TIME,
    )

    assert result["status"] == "signal_written"
    assert result["selected_signal"]["asset"] == "AAPL"
    assert result["selected_signal"]["direction"] == "BULLISH"
    assert len(result["selected_signal"]["evidence_ids"]) == 2
    assert result["raw_event_count"] == 2

    signals = read_recent_signals(database_path, days=1, now=BASE_TIME)
    assert len(signals) == 1
    assert signals[0].scout == "insider-buys"

    raw_events = read_raw_events_by_ids(
        database_path, result["selected_signal"]["evidence_ids"]
    )
    assert [event.payload["transaction_code"] for event in raw_events] == ["P", "P"]
    assert all(event.asset == "AAPL" for event in raw_events)


def test_insider_buys_runner_skips_malformed_filing(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    xml_text = (FIXTURE_DIR / "form4_aapl_buys.xml").read_text(encoding="utf-8")
    valid_filing = Form4Filing(
        accession_number="0000000000-26-000001",
        filing_url="https://www.sec.gov/Archives/edgar/data/0000000000/000000000026000001/index.htm",
        filed_at=BASE_TIME,
        xml_text=xml_text,
        xml_url="https://www.sec.gov/Archives/edgar/data/0000000000/000000000026000001/form4.xml",
    )
    malformed_filing = Form4Filing(
        accession_number="0000000000-26-000002",
        filing_url="https://www.sec.gov/Archives/edgar/data/0000000000/000000000026000002/index.htm",
        filed_at=BASE_TIME,
        xml_text="<ownershipDocument><issuer><issuerName>Bad XML</issuerName></issuer>",
        xml_url="https://www.sec.gov/Archives/edgar/data/0000000000/000000000026000002/form4.xml",
    )

    result = run_insider_buys(
        database_path=database_path,
        filings=[valid_filing, malformed_filing],
        dry_run=False,
        now=BASE_TIME,
    )

    assert result["status"] == "signal_written"
    assert result["filing_count"] == 2
    assert result["skipped_filing_count"] == 1
    assert len(result["skipped_filings"]) == 1
    assert result["selected_signal"]["asset"] == "AAPL"


def test_institutional_holdings_runner_detects_large_increase(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    current_xml = (FIXTURE_DIR / "thirteenf_current.xml").read_text(encoding="utf-8")
    previous_xml = (FIXTURE_DIR / "thirteenf_previous.xml").read_text(encoding="utf-8")

    current_holdings = parse_13f_information_table(
        current_xml,
        fund_name="Berkshire Hathaway",
        cik="0001067983",
        accession_number="0001067983-26-000010",
        filing_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798326000010/index.htm",
        filed_at=BASE_TIME,
        xml_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798326000010/current.xml",
    )
    previous_holdings = parse_13f_information_table(
        previous_xml,
        fund_name="Berkshire Hathaway",
        cik="0001067983",
        accession_number="0001067983-25-000099",
        filing_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798325000099/index.htm",
        filed_at=BASE_TIME.replace(year=2025),
        xml_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798325000099/previous.xml",
    )
    changes = compare_13f_holdings(current_holdings, previous_holdings)
    assert len(changes) == 1
    assert changes[0].change_type == "INCREASED"
    assert changes[0].delta_usd == 100000000.0

    current_filing = ThirteenFFiling(
        fund_name="Berkshire Hathaway",
        cik="0001067983",
        accession_number="0001067983-26-000010",
        filing_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798326000010/index.htm",
        filed_at=BASE_TIME,
        xml_text=current_xml,
        xml_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798326000010/current.xml",
    )
    previous_filing = ThirteenFFiling(
        fund_name="Berkshire Hathaway",
        cik="0001067983",
        accession_number="0001067983-25-000099",
        filing_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798325000099/index.htm",
        filed_at=BASE_TIME.replace(year=2025),
        xml_text=previous_xml,
        xml_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798325000099/previous.xml",
    )

    result = run_institutional_holdings(
        database_path=database_path,
        watchlist=[("Berkshire Hathaway", "0001067983")],
        filings_by_cik={"0001067983": (current_filing, previous_filing)},
        dry_run=False,
        now=BASE_TIME,
    )

    assert result["status"] == "signal_written"
    assert result["selected_signal"]["direction"] == "BULLISH"
    assert result["selected_signal"]["confidence"] >= 3
    assert result["selected_signal"]["asset"] == "APPLE INC."
    assert len(result["selected_signal"]["evidence_ids"]) == 1

    signals = read_recent_signals(database_path, days=1, now=BASE_TIME)
    assert len(signals) == 1
    assert signals[0].scout == "institutional-holdings"


def test_institutional_holdings_runner_skips_malformed_filing(tmp_path):
    database_path = tmp_path / "state.db"
    init_db(database_path)
    current_xml = (FIXTURE_DIR / "thirteenf_current.xml").read_text(encoding="utf-8")
    current_filing = ThirteenFFiling(
        fund_name="Berkshire Hathaway",
        cik="0001067983",
        accession_number="0001067983-26-000010",
        filing_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798326000010/index.htm",
        filed_at=BASE_TIME,
        xml_text=current_xml,
        xml_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798326000010/current.xml",
    )
    malformed_previous_filing = ThirteenFFiling(
        fund_name="Berkshire Hathaway",
        cik="0001067983",
        accession_number="0001067983-25-000099",
        filing_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798325000099/index.htm",
        filed_at=BASE_TIME.replace(year=2025),
        xml_text="<informationTable><infoTable><nameOfIssuer>Broken</nameOfIssuer></informationTable>",
        xml_url="https://www.sec.gov/Archives/edgar/data/1067983/000106798325000099/previous.xml",
    )

    result = run_institutional_holdings(
        database_path=database_path,
        watchlist=[("Berkshire Hathaway", "0001067983")],
        filings_by_cik={"0001067983": (current_filing, malformed_previous_filing)},
        dry_run=False,
        now=BASE_TIME,
    )

    assert result["status"] == "no_signal"
    assert result["fund_count"] == 1
    assert result["skipped_fund_count"] == 1
    assert len(result["skipped_funds"]) == 1
