"""
scrapers/base.py

"""

import logging
import re
import time
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field

import requests
from bs4 import BeautifulSoup, Tag
from requests.exceptions import ConnectTimeout

logger = logging.getLogger(__name__)

GENERIC_TRADE_SLUG = "allgemein-teil-iii-iv"
GENERIC_TRADE_NAME = "Wirtschaft, Recht, Pädagogik"

# Human-readable names for generic (trade-independent) exam parts
_GENERIC_PART_NAMES: dict[tuple[int, ...], str] = {
    (3,):    "Wirtschaft und Recht",
    (4,):    "Berufs- und Arbeitspädagogik",
    (3, 4):  "Wirtschaft und Recht, Pädagogik",
}

_ROMAN = {1: "I", 2: "II", 3: "III", 4: "IV"}

# Alternate chamber trade labels → canonical display name for filters and titles.
TRADE_CANONICAL_ALIASES: dict[str, str] = {
    "konditoren": "Konditor",
    "stuckateure": "Stuckateur",
    "friseure": "Friseur",
    "friseurinnen": "Friseur",
    "steinmetze und steinbildhauer": "Steinmetz und Steinbildhauer",
    "steinmetzen und steinbildhauer": "Steinmetz und Steinbildhauer",
    "edelsteinschleifer- und graveure": "Edelsteinschleifer und Graveur",
    "schilder- und lichtreklamehersteller-handwerk": "Schilder- und Lichtreklamehersteller",
    "maler": "Maler und Lackierer",
    "zahntechnik": "Zahntechniker",
}

# Specialization slugs that should appear under a parent trade in filters.
TRADE_FILTER_SLUG_ALIASES: dict[str, str] = {
    "maler-und-lackierer-fahrzeuglackierer": "maler-und-lackierer",
}


def slugify(value: str) -> str:
    """
    Minimal ASCII slugify matching Django's ``django.utils.text.slugify``
    output for the trade names this project sees (umlauts transliterate via
    NFKD, then non-word chars collapse to single hyphens).

    ``ß`` is expanded to ``ss`` first: unlike the umlauts, it has no NFKD
    decomposition and would otherwise be dropped entirely, turning
    "Straßenbauer" into "straenbauer" instead of "strassenbauer".
    """
    value = value.replace("ß", "ss").replace("ẞ", "ss")
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^\w\s-]", "", value.lower())
    return re.sub(r"[-\s]+", "-", value).strip("-_")


def german_amount(whole: str, cents: str | None = None) -> float:
    """
    Convert a German-formatted amount ("1.234", "56") to a float.

    Chamber pages agree on the notation — thousands dot, decimal comma — but
    each publishes it behind its own regex, so callers supply the two captured
    groups rather than the raw text. A missing cents group means "1.234,-".
    """
    return float(f"{whole.replace('.', '')}.{cents or '00'}")


# A bare city line: letters, spaces and hyphens only — no dots, digits or
# slashes, which is what distinguishes it from surrounding course prose.
_CITY_LINE_RE = re.compile(r"^[A-ZÄÖÜa-zäöüß][A-ZÄÖÜa-zäöüß\s\-]+$")


def city_between(
    text: str,
    duration_match: re.Match | None,
    availability_match: re.Match | None,
    *,
    default: str,
) -> str:
    """
    Pull the venue city out of the gap between a course's duration and its
    availability keyword.

    Several chamber CMSes render the city on its own line there without
    marking it up, so position is the only available signal. Callers pass
    their own already-run matches because the duration and availability
    patterns differ per chamber.
    """
    if not (duration_match and availability_match):
        return default
    if duration_match.end() >= availability_match.start():
        return default
    between = text[duration_match.end():availability_match.start()]
    for line in between.split("\n"):
        line = line.strip()
        if line and 2 < len(line) < 60 and _CITY_LINE_RE.match(line):
            return line
    return default


def ancestor_matching(
    start: Tag,
    predicate: Callable[[str], bool],
    *,
    max_depth: int,
) -> Tag | None:
    """
    Walk up from ``start`` and return the first ancestor whose text satisfies
    ``predicate``, or None within ``max_depth`` levels.

    Chamber CMSes bury a course run's details in an ancestor of its date
    heading, but neither the nesting depth nor the marker tokens agree between
    chambers — hence both are supplied by the caller.
    """
    node: Tag | None = start
    for _ in range(max_depth):
        node = node.parent if node is not None else None
        if not isinstance(node, Tag):
            return None
        if predicate(node.get_text(" ", strip=True)):
            return node
    return None


def _lehrgangsort_from_soup(soup: BeautifulSoup) -> tuple[str, str] | None:
    """Return (street, zip_code) from a detail page's Lehrgangsort block."""
    text = soup.get_text("\n")
    idx = text.find("Lehrgangsort")
    if idx < 0:
        return None

    block = text[idx:idx + 300]
    zip_m = re.search(r"(\d{5})\s+(\S+.*)", block)
    if not zip_m:
        return None

    lines = block[:zip_m.start()].strip().split("\n")
    street = lines[-1].strip() if lines else ""
    # A real street line carries a house number; anything else is prose.
    if street and re.search(r"\d", street):
        return street, zip_m.group(1)
    return None


_KFZ_TECHNIKER_TITLE_RE = re.compile(
    r"kraftfahrzeugtechnik(?:er)?|kfz\.?\s*[-–]?\s*technik(?:er)?",
    re.IGNORECASE,
)


def is_kfz_techniker_title(title: str | None) -> bool:
    """Return True when a course title names the Kfz.-Techniker trade."""
    return bool(title and _KFZ_TECHNIKER_TITLE_RE.search(title))


def _normalize_trade_label(trade_name: str) -> str:
    cleaned = trade_name.strip()
    cleaned = re.sub(r"^im\s+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*[-–]\s*$", "", cleaned).strip()
    cleaned = re.sub(
        r"\s*[-–]?\s*(?:handwerk|handerk)$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    return cleaned or trade_name.strip()


def canonicalize_trade_name(trade_name: str) -> str:
    """Map alternate chamber trade labels to the canonical display name."""
    original = trade_name.strip()
    cleaned = _normalize_trade_label(original)
    if is_kfz_techniker_title(cleaned):
        return "Kfz.-Techniker"
    return (
        TRADE_CANONICAL_ALIASES.get(cleaned.lower())
        or TRADE_CANONICAL_ALIASES.get(original.lower())
        or cleaned
    )


def normalize_trade(trade_name: str | None) -> tuple[str, str]:
    """
    Pure replacement for the old DB-backed ``_resolve_trade``.

    Returns ``(slug, display_name)``. ``None`` (generic Parts III/IV course)
    resolves to the shared generic trade.
    """
    if trade_name is None:
        return GENERIC_TRADE_SLUG, GENERIC_TRADE_NAME
    trade_name = canonicalize_trade_name(trade_name)
    slug = slugify(trade_name)
    slug = TRADE_FILTER_SLUG_ALIASES.get(slug, slug)
    return slug, trade_name


def harmonize_course_record(rec: dict) -> None:
    """Re-apply trade normalization and rebuild the display title."""
    raw = rec.get("trade_name")
    if raw is None or raw == GENERIC_TRADE_NAME:
        return
    trade_slug, trade_name = normalize_trade(raw)
    rec["trade_slug"] = trade_slug
    rec["trade_name"] = trade_name
    rec["title"] = build_course_title(trade_name, rec["parts"])


def build_course_title(trade_name: str | None, parts: list[int]) -> str:
    """
    Build a normalised, human-readable course title without the
    "Meistervorbereitungskurs" prefix (redundant on a platform dedicated
    to these courses).

    Trade-specific courses:
        "Metallbauer (Teile I + II)"
        "Friseur (Teil I)"

    Generic (trade-independent) courses use the official German part names:
        Part III only  → "Wirtschaft und Recht (Teil III)"
        Part IV only   → "Berufs- und Arbeitspädagogik (Teil IV)"
        Parts III + IV → "Wirtschaft und Recht, Pädagogik (Teile III + IV)"
    """
    parts_label = " + ".join(_ROMAN[p] for p in parts)
    prefix = "Teile" if len(parts) > 1 else "Teil"

    if trade_name:
        base = trade_name
    else:
        base = _GENERIC_PART_NAMES.get(tuple(sorted(parts)), "Allgemein")

    return f"{base} ({prefix} {parts_label})"


@dataclass
class RawCourseOffer:
    title:            str
    trade_name:       str | None
    parts:            list[int]
    format_key:       str
    teaching_mode:    str
    start_date:       str | None
    end_date:         str | None
    duration_hours:   int | None
    course_fee:       float | None
    city:             str
    # Fields with defaults (must come after all non-default fields)
    exam_fee_scraped: float | None = None   # stated on course page (e.g. HWK Trier)
    exam_fee_qualifier: str = ""            # e.g. "ca." when a published component is approximate
    start_date_note: str = ""               # e.g. when only month/year is published
    street:           str = ""
    zip_code:         str = ""
    availability:     str = "unknown"
    source_url:       str = ""
    scraped_raw:      dict = field(default_factory=dict)


@dataclass
class ScrapeResult:
    """In-memory output of one chamber scrape."""
    chamber_slug:    str
    chamber_name:    str
    chamber_region:  str
    chamber_website: str
    offers:          list[RawCourseOffer] = field(default_factory=list)
    exam_fee_rows:   list[dict] = field(default_factory=list)


class BaseScraper(ABC):
    chamber_slug:    str = ""
    chamber_name:    str = ""
    chamber_region:  str = ""
    chamber_website: str = ""
    source_url:      str = ""
    request_delay:   float = 1.0

    def __init__(self):
        if not self.chamber_slug:
            raise ValueError(f"{self.__class__.__name__} must define chamber_slug")
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (compatible; MeistervergleichBot/1.0; "
                "+https://meistervergleich.de/bot)"
            ),
            "Accept-Language": "de-DE,de;q=0.9",
        })

    @abstractmethod
    def fetch_raw_courses(self) -> list[RawCourseOffer]: ...

    max_retries: int = 3
    connect_timeout: float = 10.0
    read_timeout: float = 30.0

    def get(self, url: str, **kwargs) -> requests.Response | None:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                time.sleep(self.request_delay)
                r = self.session.get(
                    url, timeout=(self.connect_timeout, self.read_timeout), **kwargs,
                )
                r.raise_for_status()
                return r
            except requests.RequestException as exc:
                last_exc = exc
                if isinstance(exc, ConnectTimeout):
                    break
                if attempt + 1 < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))   # back off before retrying transient errors
        logger.warning("GET %s failed after %d attempts: %s", url, self.max_retries, last_exc)
        return None

    def parse_html(self, url: str, **kwargs) -> BeautifulSoup | None:
        r = self.get(url, **kwargs)
        return BeautifulSoup(r.text, "html.parser") if r else None

    def lehrgangsort_address(
        self,
        url: str,
        *,
        default_street: str,
        default_zip: str,
    ) -> tuple[str, str]:
        """
        Read the "Lehrgangsort" address off a course detail page.

        Returns (street, zip_code), falling back to the chamber's own
        Bildungsstätte when the page omits the block or the street line carries
        no house number.

        Any failure degrades to that fallback rather than propagating: the
        caller has already parsed the rest of the offer from the list card, and
        its per-card ``except`` would drop the whole course over a missing
        street.
        """
        if not url:
            return default_street, default_zip
        try:
            soup = self.parse_html(url)
            if soup is not None:
                address = _lehrgangsort_from_soup(soup)
                if address:
                    return address
        except Exception as exc:
            logger.warning("Could not fetch detail address from %s: %s", url, exc)
        return default_street, default_zip

    def scraped_exam_fee_rows(self, offers: list[RawCourseOffer]) -> list[dict]:
        """
        Derive exam-fee lookup rows from any offer carrying ``exam_fee_scraped``.

        Any scraper that sets ``exam_fee_scraped`` on its offers contributes
        scraped exam fees automatically (replacing the old per-chamber
        ``_save_courses`` overrides).

        Two offer shapes map to two different row kinds, matching how
        ``resolve_exam_fee`` consumes them:

        - **Single-part offer** (e.g. HWK Saarland's "Elektrotechniker Teil I",
          990 €) → a per-part row ``{part, fee}``. These feed the per-part sum.
        - **Multi-part combo offer** (e.g. the "Teile I+II+III+IV" Vollzeit
          course at one combined, discounted 1.790 €) → a single combo-bundle
          row ``{parts, fee}`` keyed on the exact set of parts.

        Emitting a combo as one exact-set row is essential: the combined fee is
        *not* the sum of its parts, and spreading it as a per-part fee onto each
        part (the previous behaviour) both overstated any part lacking its own
        single-part course and, once summed back up, produced a total far above
        the real combined price (Saarland Tischler resolved to 3.660 € instead
        of the scraped 1.300 €). Parts III/IV, which no trade sells on their own,
        still resolve via the trade-independent generic rows below.

        Trade-independent courses (Parts III/IV, ``trade_name is None``) are
        keyed with ``trade_slug=None`` — the same convention as the manual fee
        rows and the ``(chamber, None, part)`` fallback in ``resolve_exam_fee``
        — so that e.g. "Teil IV" resolves for every trade, not only when the
        literal generic slug happens to be queried.
        """
        rows: list[dict] = []
        for raw in offers:
            if raw.exam_fee_scraped is None:
                continue
            trade_slug = None if raw.trade_name is None else normalize_trade(raw.trade_name)[0]
            fee = float(raw.exam_fee_scraped)
            if len(raw.parts) == 1:
                rows.append({
                    "chamber_slug": self.chamber_slug,
                    "trade_slug":   trade_slug,
                    "part":         raw.parts[0],
                    "fee":          fee,
                    "qualifier":    raw.exam_fee_qualifier,
                    "source_url":   raw.source_url,
                })
            else:
                rows.append({
                    "chamber_slug": self.chamber_slug,
                    "trade_slug":   trade_slug,
                    "parts":        sorted(raw.parts),
                    "fee":          fee,
                    "qualifier":    raw.exam_fee_qualifier,
                    "source_url":   raw.source_url,
                })
        return rows

    def collect(
        self,
        *,
        include_courses: bool = True,
        include_published_fees: bool = False,
    ) -> ScrapeResult:
        """
        Run the scraper and return its in-memory result (no persistence).

        Daily course scrapes use ``include_courses=True`` and leave
        chamber-wide Gebührenverzeichnis rows to the weekly fee job
        (``include_published_fees=True``). Course-page ``exam_fee_scraped``
        values are always collected with the courses and keep priority at
        resolve time.
        """
        logger.info("Starting scraper: %s", self.__class__.__name__)
        offers: list[RawCourseOffer] = []
        exam_fee_rows: list[dict] = []

        if include_courses:
            offers = self.fetch_raw_courses()
            exam_fee_rows.extend(self.scraped_exam_fee_rows(offers))

        if include_published_fees:
            published = getattr(self, "published_exam_fee_rows", None)
            if callable(published):
                exam_fee_rows.extend(published())

        return ScrapeResult(
            chamber_slug=self.chamber_slug,
            chamber_name=self.chamber_name or self.chamber_slug,
            chamber_region=self.chamber_region,
            chamber_website=self.chamber_website,
            offers=offers,
            exam_fee_rows=exam_fee_rows,
        )