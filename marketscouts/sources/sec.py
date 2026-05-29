from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from urllib.parse import urljoin
import re
import xml.etree.ElementTree as ET

SEC_BASE_URL = "https://www.sec.gov"
SEC_HEADERS = {
    "User-Agent": "MarketScouts contact@example.com",
    "Accept-Encoding": "gzip, deflate",
}
SEC_CURRENT_FORM4_FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&owner=include&output=atom"


@dataclass(frozen=True)
class Form4Filing:
    accession_number: str
    filing_url: str
    filed_at: datetime
    xml_text: str
    xml_url: str | None = None


@dataclass(frozen=True)
class Form4Transaction:
    accession_number: str
    filing_url: str
    filed_at: datetime
    issuer_name: str
    ticker: str | None
    insider_name: str
    role: str
    transaction_code: str
    shares: float
    price_per_share: float | None
    transaction_value_usd: float
    transaction_date: datetime
    raw_xml: str
    transaction_id: str
    xml_url: str | None = None


@dataclass(frozen=True)
class ThirteenFFiling:
    fund_name: str
    cik: str
    accession_number: str
    filing_url: str
    filed_at: datetime
    xml_text: str
    xml_url: str | None = None


@dataclass(frozen=True)
class ThirteenFHolding:
    fund_name: str
    cik: str
    accession_number: str
    filing_url: str
    filed_at: datetime
    xml_url: str | None
    issuer_name: str
    cusip: str
    class_name: str
    value_usd: float
    shares: float
    share_type: str


@dataclass(frozen=True)
class ThirteenFHoldingChange:
    fund_name: str
    cik: str
    asset: str
    cusip: str
    change_type: str
    current_value_usd: float
    previous_value_usd: float
    delta_usd: float
    current_filing: ThirteenFFiling | None
    previous_filing: ThirteenFFiling | None


def fetch_recent_form4_filings(
    user_agent: str,
    lookback_days: int = 1,
    limit: int = 20,
) -> list[Form4Filing]:
    feed_text = _fetch_text(SEC_CURRENT_FORM4_FEED, user_agent=user_agent)
    feed = _strip_namespaces(ET.fromstring(feed_text))
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    filings: list[Form4Filing] = []

    for entry in feed.findall(".//entry")[:limit]:
        published_at = _parse_datetime(
            _text(entry, "updated", "") or _text(entry, "published", "")
        )
        if published_at is None or published_at < cutoff:
            continue

        filing_url = _entry_link(entry)
        if filing_url is None:
            continue

        index_html = _fetch_text(filing_url, user_agent=user_agent)
        xml_url = _discover_primary_xml_url(index_html, filing_url)
        if xml_url is None:
            continue

        filings.append(
            Form4Filing(
                accession_number=_accession_from_url(filing_url),
                filing_url=filing_url,
                filed_at=published_at,
                xml_text=_fetch_text(xml_url, user_agent=user_agent),
                xml_url=xml_url,
            )
        )

    return filings


def parse_form4_xml(
    xml_text: str,
    accession_number: str,
    filing_url: str,
    filed_at: datetime,
    xml_url: str | None = None,
) -> list[Form4Transaction]:
    root = _strip_namespaces(ET.fromstring(xml_text))
    issuer_name = _text(root, "issuer/issuerName", "")
    ticker = _text(root, "issuer/issuerTradingSymbol", "") or None
    owner_name, role = _extract_owner_identity(root)
    filing_date = _parse_datetime(
        _text(root, "periodOfReport", "") or _text(root, "filingDate", "")
    )

    transactions: list[Form4Transaction] = []
    for index, transaction_node in enumerate(
        root.findall(".//nonDerivativeTransaction")
    ):
        transaction_code = _text(
            transaction_node, "transactionCoding/transactionCode", ""
        ).upper()
        shares = _parse_float(
            _text(transaction_node, "transactionAmounts/transactionShares/value", "0")
        )
        price_per_share = _parse_float(
            _text(
                transaction_node,
                "transactionAmounts/transactionPricePerShare/value",
                "",
            )
        )
        transaction_date = _parse_datetime(
            _text(transaction_node, "transactionDate/value", "")
        )
        transaction_date = transaction_date or filing_date or filed_at
        transaction_value_usd = (
            round(shares * price_per_share, 2) if price_per_share else shares
        )

        transactions.append(
            Form4Transaction(
                accession_number=accession_number,
                filing_url=filing_url,
                filed_at=filed_at,
                issuer_name=issuer_name,
                ticker=ticker,
                insider_name=owner_name,
                role=role,
                transaction_code=transaction_code,
                shares=shares,
                price_per_share=price_per_share,
                transaction_value_usd=transaction_value_usd,
                transaction_date=transaction_date,
                raw_xml=ET.tostring(transaction_node, encoding="unicode"),
                transaction_id=f"{accession_number}:{index}",
                xml_url=xml_url,
            )
        )

    return transactions


def parse_13f_information_table(
    xml_text: str,
    *,
    fund_name: str,
    cik: str,
    accession_number: str,
    filing_url: str,
    filed_at: datetime,
    xml_url: str | None = None,
) -> list[ThirteenFHolding]:
    root = _strip_namespaces(ET.fromstring(xml_text))
    holdings: list[ThirteenFHolding] = []

    for holding_node in root.findall(".//infoTable"):
        issuer_name = _text(holding_node, "nameOfIssuer", "")
        cusip = _text(holding_node, "cusip", "")
        class_name = _text(holding_node, "titleOfClass", "")
        value_thousands = _parse_float(_text(holding_node, "value", "0"))
        shares = _parse_float(_text(holding_node, "sshPrnamt", "0"))
        share_type = _text(holding_node, "sshPrnamtType", "")

        holdings.append(
            ThirteenFHolding(
                fund_name=fund_name,
                cik=cik,
                accession_number=accession_number,
                filing_url=filing_url,
                filed_at=filed_at,
                xml_url=xml_url,
                issuer_name=issuer_name,
                cusip=cusip,
                class_name=class_name,
                value_usd=round(value_thousands * 1000, 2),
                shares=shares,
                share_type=share_type,
            )
        )

    return holdings


def compare_13f_holdings(
    current_holdings: list[ThirteenFHolding],
    previous_holdings: list[ThirteenFHolding],
) -> list[ThirteenFHoldingChange]:
    current_map = {_holding_key(holding): holding for holding in current_holdings}
    previous_map = {_holding_key(holding): holding for holding in previous_holdings}

    changes: list[ThirteenFHoldingChange] = []
    for key in sorted(set(current_map) | set(previous_map)):
        current = current_map.get(key)
        previous = previous_map.get(key)
        if current is None and previous is None:
            continue

        current_value = current.value_usd if current is not None else 0.0
        previous_value = previous.value_usd if previous is not None else 0.0

        if current is None:
            change_type = "EXITED"
            asset = previous.issuer_name
            fund_name = previous.fund_name
            cik = previous.cik
        elif previous is None:
            change_type = "NEW_POSITION"
            asset = current.issuer_name
            fund_name = current.fund_name
            cik = current.cik
        elif current_value > previous_value:
            change_type = "INCREASED"
            asset = current.issuer_name
            fund_name = current.fund_name
            cik = current.cik
        elif current_value < previous_value:
            change_type = "DECREASED"
            asset = current.issuer_name
            fund_name = current.fund_name
            cik = current.cik
        else:
            continue

        changes.append(
            ThirteenFHoldingChange(
                fund_name=fund_name,
                cik=cik,
                asset=asset,
                cusip=key,
                change_type=change_type,
                current_value_usd=round(current_value, 2),
                previous_value_usd=round(previous_value, 2),
                delta_usd=round(current_value - previous_value, 2),
                current_filing=current,
                previous_filing=previous,
            )
        )

    changes.sort(key=_change_sort_key, reverse=True)
    return changes


def fetch_recent_13f_filings(
    cik: str,
    user_agent: str,
    fund_name: str | None = None,
    lookback_days: int = 180,
    limit: int = 2,
) -> list[ThirteenFFiling]:
    feed_url = (
        f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}"
        "&type=13F-HR&owner=include&output=atom"
    )
    feed_text = _fetch_text(feed_url, user_agent=user_agent)
    feed = _strip_namespaces(ET.fromstring(feed_text))
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    filings: list[ThirteenFFiling] = []

    for entry in feed.findall(".//entry")[:limit]:
        published_at = _parse_datetime(
            _text(entry, "updated", "") or _text(entry, "published", "")
        )
        if published_at is None or published_at < cutoff:
            continue

        filing_url = _entry_link(entry)
        if filing_url is None:
            continue

        index_html = _fetch_text(filing_url, user_agent=user_agent)
        xml_url = _discover_primary_xml_url(index_html, filing_url)
        if xml_url is None:
            continue

        filings.append(
            ThirteenFFiling(
                fund_name=fund_name or _text(entry, "title", "") or cik,
                cik=cik,
                accession_number=_accession_from_url(filing_url),
                filing_url=filing_url,
                filed_at=published_at,
                xml_text=_fetch_text(xml_url, user_agent=user_agent),
                xml_url=xml_url,
            )
        )

    return filings


def classify_form4_role(role: str) -> str:
    normalized = role.upper()
    if "CEO" in normalized or "CHIEF EXECUTIVE" in normalized:
        return "CEO"
    if "CFO" in normalized or "CHIEF FINANCIAL" in normalized:
        return "CFO"
    if "PRESIDENT" in normalized:
        return "President"
    if "CHAIR" in normalized:
        return "Chairman"
    if "DIRECTOR" in normalized:
        return "Director"
    return role.strip() or "Unknown"


def is_qualifying_form4_role(role: str) -> bool:
    normalized = classify_form4_role(role)
    return normalized in {"CEO", "CFO", "President", "Chairman", "Director"}


def role_seniority(role: str) -> int:
    normalized = classify_form4_role(role)
    return {
        "CEO": 5,
        "Chairman": 4,
        "President": 4,
        "CFO": 4,
        "Director": 2,
        "Unknown": 1,
    }.get(normalized, 1)


def group_form4_transactions(
    transactions: Iterable[Form4Transaction],
) -> dict[tuple[str, str, datetime.date], list[Form4Transaction]]:
    groups: dict[tuple[str, str, datetime.date], list[Form4Transaction]] = {}
    for transaction in transactions:
        key = (
            transaction.insider_name,
            transaction.issuer_name,
            transaction.transaction_date.date(),
        )
        groups.setdefault(key, []).append(transaction)
    return groups


def pick_best_form4_group(
    transactions: Iterable[Form4Transaction], min_buy_usd: float
) -> list[Form4Transaction] | None:
    qualifying_transactions = [
        transaction
        for transaction in transactions
        if transaction.transaction_code == "P"
        and is_qualifying_form4_role(transaction.role)
        and transaction.transaction_value_usd >= min_buy_usd
    ]
    grouped = group_form4_transactions(qualifying_transactions)
    if not grouped:
        return None

    return max(
        grouped.values(),
        key=lambda group: (
            sum(item.transaction_value_usd for item in group),
            max(role_seniority(item.role) for item in group),
            len(group),
        ),
    )


def pick_best_13f_change(
    changes: Iterable[ThirteenFHoldingChange], min_change_usd: float
) -> ThirteenFHoldingChange | None:
    candidates = [
        change
        for change in changes
        if max(
            abs(change.delta_usd), change.current_value_usd, change.previous_value_usd
        )
        >= min_change_usd
    ]
    if not candidates:
        return None

    return max(candidates, key=_change_sort_key)


def _change_sort_key(change: ThirteenFHoldingChange) -> tuple[float, int, float]:
    change_priority = {
        "NEW_POSITION": 4,
        "INCREASED": 3,
        "EXITED": 2,
        "DECREASED": 1,
    }
    return (
        abs(change.delta_usd),
        change_priority.get(change.change_type, 0),
        max(change.current_value_usd, change.previous_value_usd),
    )


def _holding_key(holding: ThirteenFHolding) -> str:
    return holding.cusip or holding.issuer_name.strip().upper()


def _fetch_text(url: str, *, user_agent: str) -> str:
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise RuntimeError(
            "Missing dependency httpx. Run: python -m pip install -r requirements.txt"
        ) from exc

    client_headers = {
        "User-Agent": user_agent,
        "Accept-Encoding": "gzip, deflate",
    }

    with httpx.Client(
        headers=client_headers, follow_redirects=True, timeout=20
    ) as client:
        response = client.get(url)
        response.raise_for_status()
        return response.text


def _discover_primary_xml_url(index_html: str, index_url: str) -> str | None:
    candidates = []
    for href in re.findall(r'href=["\']([^"\']+)["\']', index_html, re.IGNORECASE):
        if ".xml" not in href.lower():
            continue
        candidate = urljoin(index_url, href)
        if re.search(r"\.xsd$|\.txt$", candidate, re.IGNORECASE):
            continue
        candidates.append(candidate)
    return candidates[0] if candidates else None


def _entry_link(entry: Any) -> str | None:
    link = entry.find("link")
    if link is None:
        return None
    href = link.get("href")
    return str(href) if href else None


def _accession_from_url(url: str) -> str:
    match = re.search(r"(\d{10}-\d{2}-\d{6})", url)
    if match:
        return match.group(1)
    return url.rstrip("/").split("/")[-1]


def _extract_owner_identity(root: ET.Element) -> tuple[str, str]:
    owners = root.findall(".//reportingOwner")
    if not owners:
        return "Unknown", "Unknown"

    owner = owners[0]
    owner_name = _text(owner, "reportingOwnerId/rptOwnerName", "Unknown")
    relationship = owner.find("reportingOwnerRelationship")
    roles: list[str] = []

    if relationship is not None:
        if _is_truthy(_text(relationship, "isDirector", "0")):
            roles.append("Director")
        if _is_truthy(_text(relationship, "isOfficer", "0")):
            officer_title = _text(relationship, "officerTitle", "")
            roles.append(classify_form4_role(officer_title or "Officer"))
        if _is_truthy(_text(relationship, "isTenPercentOwner", "0")):
            roles.append("Ten Percent Owner")

    if not roles:
        roles.append("Unknown")

    deduped_roles = list(dict.fromkeys(roles))
    return owner_name, ", ".join(deduped_roles)


def _strip_namespaces(root: ET.Element) -> ET.Element:
    for element in root.iter():
        if "}" in element.tag:
            element.tag = element.tag.rsplit("}", 1)[1]
    return root


def _text(element: ET.Element, path: str, default: str = "") -> str:
    node = element.find(path)
    if node is None or node.text is None:
        return default
    return node.text.strip()


def _parse_float(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_datetime(value: str) -> datetime | None:
    if not value:
        return None
    normalized = value.strip().replace("Z", "+00:00")
    for parser in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            parsed = datetime.strptime(normalized, parser)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def _is_truthy(value: str) -> bool:
    return str(value).strip() in {"1", "true", "True", "YES", "yes"}
