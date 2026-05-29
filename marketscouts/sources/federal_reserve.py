from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import html
import re
from urllib.parse import urljoin

from ..models import Direction

FED_SPEECHES_URL = "https://www.federalreserve.gov/newsevents/speeches.htm"

HAWKISH_TERMS = {
    "inflation",
    "restrictive",
    "higher for longer",
    "tight",
    "tightening",
    "persistent",
    "elevated",
    "caution",
    "careful",
    "slower growth",
    "balance sheet runoff",
}

DOVISH_TERMS = {
    "disinflation",
    "lower rates",
    "easing",
    "accommodative",
    "support",
    "soft landing",
    "gradual",
    "headwinds",
    "cooling",
    "financial conditions",
}


@dataclass(frozen=True)
class FedSpeechLink:
    title: str
    speaker: str
    published_at: datetime
    url: str


@dataclass(frozen=True)
class FedSpeech:
    title: str
    speaker: str
    published_at: datetime
    url: str
    body_text: str
    excerpt: str
    tone: str
    score: int


def parse_speeches_page(
    html_text: str, base_url: str = "https://www.federalreserve.gov"
) -> list[FedSpeechLink]:
    links: list[FedSpeechLink] = []

    for block in _speech_blocks(html_text):
        href_match = re.search(
            r'href=["\']([^"\']*/newsevents/speech/[^"\']+)["\']',
            block,
            re.IGNORECASE,
        )
        if href_match is None:
            continue

        href = href_match.group(1)
        anchor_match = re.search(
            r'<a[^>]*href=["\'][^"\']*/newsevents/speech/[^"\']+["\'][^>]*>(.*?)</a>',
            block,
            re.IGNORECASE | re.DOTALL,
        )
        title = _clean_text(_strip_tags(anchor_match.group(1))) if anchor_match else ""
        if not title:
            continue

        speaker = _clean_text(
            _extract_tag_text(block, "speaker") or _extract_tag_text(block, "author")
        )
        published_text = _extract_time_text(block)
        published_at = _parse_datetime(published_text) or datetime.now(timezone.utc)

        links.append(
            FedSpeechLink(
                title=title,
                speaker=speaker,
                published_at=published_at,
                url=urljoin(base_url, href),
            )
        )

    return _dedupe_speech_links(links)


def extract_speech_body(html_text: str) -> str:
    paragraphs = [
        _clean_text(_strip_tags(match))
        for match in re.findall(r"(?is)<p[^>]*>(.*?)</p>", html_text)
    ]
    paragraphs = [paragraph for paragraph in paragraphs if paragraph]
    if paragraphs:
        return "\n".join(paragraphs)

    body_match = re.search(r"(?is)<body[^>]*>(.*?)</body>", html_text)
    body_text = body_match.group(1) if body_match is not None else html_text
    return _clean_text(_strip_tags(body_text))


def classify_fed_tone(body_text: str) -> tuple[Direction, int, str]:
    normalized = body_text.lower()
    hawkish_score = sum(normalized.count(term) for term in HAWKISH_TERMS)
    dovish_score = sum(normalized.count(term) for term in DOVISH_TERMS)
    net_score = dovish_score - hawkish_score

    if net_score > 0:
        direction = Direction.bullish
        tone = "dovish"
    elif net_score < 0:
        direction = Direction.bearish
        tone = "hawkish"
    else:
        direction = Direction.neutral
        tone = "neutral"

    quote = extract_supporting_quote(body_text, tone)
    confidence = _confidence_from_score(net_score, body_text)
    return direction, confidence, quote


def build_fed_speech(
    title: str,
    speaker: str,
    published_at: datetime,
    url: str,
    body_text: str,
) -> FedSpeech:
    direction, confidence, quote = classify_fed_tone(body_text)
    return FedSpeech(
        title=title,
        speaker=speaker,
        published_at=published_at,
        url=url,
        body_text=body_text,
        excerpt=quote,
        tone=direction.value.lower(),
        score=confidence,
    )


def fetch_recent_fed_speeches(
    lookback_days: int = 7,
    user_agent: str = "MarketScouts contact@example.com",
    index_url: str = FED_SPEECHES_URL,
) -> list[FedSpeech]:
    index_html = _fetch_text(index_url, user_agent=user_agent)
    speeches: list[FedSpeech] = []
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)

    for link in parse_speeches_page(index_html):
        if link.published_at < cutoff:
            continue
        speech_html = _fetch_text(link.url, user_agent=user_agent)
        speeches.append(
            build_fed_speech(
                title=link.title,
                speaker=link.speaker,
                published_at=link.published_at,
                url=link.url,
                body_text=extract_speech_body(speech_html),
            )
        )

    return speeches


def extract_supporting_quote(body_text: str, tone: str) -> str:
    sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=[.!?])\s+", body_text)
        if sentence.strip()
    ]
    if not sentences:
        return body_text.strip()[:240]

    tone_terms = (
        DOVISH_TERMS
        if tone == "dovish"
        else HAWKISH_TERMS if tone == "hawkish" else set()
    )
    for sentence in sentences:
        lower_sentence = sentence.lower()
        if any(term in lower_sentence for term in tone_terms):
            return sentence[:240]

    return sentences[0][:240]


def _confidence_from_score(net_score: int, body_text: str) -> int:
    speech_count = max(1, body_text.count("\n") + 1)
    magnitude = abs(net_score)
    if magnitude >= 4 or (magnitude >= 3 and speech_count >= 2):
        return 5
    if magnitude >= 3:
        return 4
    if magnitude >= 2:
        return 3
    if magnitude == 1:
        return 2
    return 1


def _parse_datetime(value: str) -> datetime | None:
    if not value:
        return None
    normalized = value.replace("Z", "+00:00").strip()
    for parser in ("%Y-%m-%d", "%B %d, %Y", "%b. %d, %Y", "%b %d, %Y"):
        try:
            parsed = datetime.strptime(normalized, parser)
            return parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def _dedupe_speech_links(links: list[FedSpeechLink]) -> list[FedSpeechLink]:
    deduped: dict[tuple[str, str], FedSpeechLink] = {}
    for link in links:
        key = (link.title, link.url)
        deduped[key] = link
    return sorted(deduped.values(), key=lambda item: item.published_at, reverse=True)


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _strip_tags(value: str) -> str:
    return html.unescape(re.sub(r"(?is)<[^>]+>", " ", value))


def _speech_blocks(html_text: str) -> list[str]:
    blocks = re.findall(r"(?is)<article[^>]*>(.*?)</article>", html_text)
    return blocks if blocks else [html_text]


def _extract_tag_text(block: str, class_name: str) -> str:
    match = re.search(
        rf'(?is)<(?:span|div|p|time|a)[^>]*class=["\'][^"\']*{re.escape(class_name)}[^"\']*["\'][^>]*>(.*?)</(?:span|div|p|time|a)>',
        block,
    )
    if match is None:
        return ""
    return _clean_text(_strip_tags(match.group(1)))


def _extract_time_text(block: str) -> str:
    datetime_match = re.search(
        r'(?is)<time[^>]*datetime=["\']([^"\']+)["\'][^>]*>', block
    )
    if datetime_match is not None:
        return datetime_match.group(1)

    time_match = re.search(r"(?is)<time[^>]*>(.*?)</time>", block)
    if time_match is None:
        return ""
    return _clean_text(_strip_tags(time_match.group(1)))


def _fetch_text(url: str, *, user_agent: str) -> str:
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise RuntimeError(
            "Missing dependency httpx. Run: python -m pip install -r requirements.txt"
        ) from exc

    headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
    with httpx.Client(headers=headers, follow_redirects=True, timeout=20) as client:
        response = client.get(url)
        response.raise_for_status()
        return response.text
