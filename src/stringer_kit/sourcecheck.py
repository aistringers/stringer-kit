"""The reading of the sources and the comparison of the excerpts: the part of the source check the desk shares.

`factcheck.py` runs it on every delivery, in the pipeline; `aistringers/stringer-kit` has a copy (`stringer-kit check
--sources`, decided by the user on 2026-12-19), so that a stringer sees before sending what the desk will see: which
sources count, which claims lack a source that counts, which excerpts the code cannot find. The copy reads the sources
from the stringer's own network: a site that refuses the desk's robot may let it in, so a source read there may still
be unread by the desk (an `archive_url` covers that case).

Rules:
- a source that does not answer (429, 5xx, network) is tried twice more; a source still unread and not broken is then
  read from web.archive.org: the copy the stringer gave (`archive_url`), else the latest copy, else a copy asked now;
- broken links (404, 410, unknown host) and refused addresses do not count, and a claim with no source that counts is
  a reason to discard; a source still unread for another reason (the site refuses robots, a format we cannot read)
  counts for independence and leaves its claims to an editor;
- an excerpt is found when it is in the text of a counting source of its claim, compared with case, quotes, dashes
  and spaces made uniform, or, from 20 characters, as its words and numbers only;
- the counting sources must come from at least `min_independent_publishers` publishers (site and declared name).
"""

from __future__ import annotations

import json
import math
import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from stringer_kit.contract import shown
from stringer_kit.fetch import READER_NOT_STARTED, Page, fetch

SOURCES_PATH = Path(__file__).resolve().parent / "sources.json"
SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "edu", "ne", "or", "go"}
QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "«": '"', "»": '"',
                        "–": "-", "—": "-", " ": " "})
CLAIM_ID = re.compile(r"c[0-9]{1,3}")
SPACE_BEFORE_PUNCTUATION = re.compile(r" (?=[.,;:!?)\]])")
SPACE_AFTER_BRACKET = re.compile(r"(?<=[(\[]) ")
# Words (letters of any script) and numbers, a number keeping its inner separators (5.11, 1,000, 24/7): "5.11"
# must not match "511". Excerpts shorter than MIN_LOOSE_EXCERPT characters in this form get no second comparison.
TOKEN = re.compile(r"[0-9]+(?:[.,:/][0-9]+)*|[^\W\d_]+")
MIN_LOOSE_EXCERPT = 20
RETRY_WAITS = (5, 20)
"""Seconds before the second and third try of a source that did not answer us (a Retry-After up to MAX_WAIT wins)."""
MAX_WAIT = 60
BROKEN_STATUSES = (404, 410)
"""What a broken link answers: the stringer's fault. Every other failure to read a source is ours."""
ARCHIVE_COPY = "https://web.archive.org/web/2id_/{url}"
"""The latest copy on web.archive.org, as the site sent it (no toolbar)."""
SAVE = "https://web.archive.org/save/{url}"
"""Asks web.archive.org for a copy now; its redirects end at the copy (10-20 seconds)."""
DATED_COPY = re.compile(r"^https://web\.archive\.org/web/([0-9]{8,14})[a-z_]*/(\S+)$")
ARCHIVED_AT = re.compile(r"^https://web\.archive\.org/web/[0-9]{8,14}id_/")
"""Where a real copy ends up after the redirects; anything else (the archive's home page, a search) is no copy."""
# A page that answers 200 but shows only a request to turn on JavaScript (2026-12-19, desk#64: the Acronis advisories
# gave "Please enable JavaScript to continue", 75 characters, and counted as read, so the claims resting on them came
# back to the stringer as "the sources do not say it"). Read as not read by the desk, like a 403: archive copies first,
# then an editor.
SCRIPT_ONLY = re.compile(r"\b(enable|turn on|activate|allow) javascript\b|\bjavascript (is )?(required|disabled|needed)\b"
                         r"|\brequires? javascript\b"
                         # A page that failed to load in a browser-like way (2026-12-22, desk#95: The Guardian answered
                         # "A required part of this site couldn't load. This may be due to a browser extension...").
                         r"|\brequired part of this (site|page) (could ?n[o'’]t|could not|failed to) load\b"
                         r"|\b(browser extension|ad ?blocker)s?,? network issues\b"
                         r"|\b(please )?(disable|turn off) (your |any |all )?ad ?blockers?\b"
                         r"|\bsomething went wrong\b.{0,80}\b(reload|refresh|try again)\b", re.IGNORECASE | re.DOTALL)
SCRIPT_ONLY_MAX_CHARS = 600
SOURCE_NOT_READ = "source_not_read"
EXCERPT_NOT_FOUND = "excerpt_not_found"
MIN_QUOTE_EXCERPT = 20
"""As in the schema, but counted on the normalized text: spaces do not make a quote's excerpt long enough."""


@dataclass(frozen=True)
class SourceRules:
    excluded_domains: frozenset[str]
    context_only_domains: frozenset[str]
    min_independent_publishers: int


def load_rules(path: Path = SOURCES_PATH) -> SourceRules:
    data = json.loads(path.read_text(encoding="utf-8"))
    return SourceRules(frozenset(data["excluded_domains"]), frozenset(data["context_only_domains"]),
                       data["min_independent_publishers"])


def site_of(url: str) -> str:
    """Registrable domain, approximated without the public suffix list: example.co.uk, news.example.com -> example.com."""
    labels = (urlsplit(url).hostname or "").lower().rstrip(".").split(".")
    if len(labels) >= 3 and labels[-2] in SECOND_LEVEL and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def on_domain(url: str, domains: frozenset[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def normalized(text: str) -> str:
    """Case, quotes, dashes and spaces made uniform. Spaces next to punctuation are dropped: text pulled out of HTML
    often gets a space where an inline tag closes ("Game of the Year ." from `<a>Game of the Year</a>.`). Invisible
    characters (soft hyphens, zero-width spaces: `contract.is_hidden`) are dropped: hyphenated pages are full of them."""
    seen = text.translate({ord(c): shown(c) for c in set(text) if shown(c) != c})
    spaced = " ".join(unicodedata.normalize("NFKC", seen).translate(QUOTES).casefold().split())
    return SPACE_AFTER_BRACKET.sub("", SPACE_BEFORE_PUNCTUATION.sub("", spaced))


def words_and_numbers(text: str) -> str:
    """Point 11, level 1 (decided 2026-12-11): the text as its words and numbers only, one space apart, with a space
    at each end so that a match is always on whole words ("ran 20" is not in "ran 200")."""
    return " " + " ".join(TOKEN.findall(normalized(text))) + " "


def excerpt_found(excerpt: str, texts: list[str]) -> bool:
    if any(normalized(excerpt) in normalized(text) for text in texts):
        return True
    loose = words_and_numbers(excerpt)
    return len(loose.strip()) >= MIN_LOOSE_EXCERPT and any(loose in words_and_numbers(text) for text in texts)


@dataclass
class Report:
    pages: dict[str, Page] = field(default_factory=dict)
    counted: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    publishers: int = 0
    unread: dict[str, str] = field(default_factory=dict)
    """URL -> problem, for the sources the desk could not read through no fault of the stringer."""
    notes: dict[str, str] = field(default_factory=dict)
    """Claim id -> SOURCE_NOT_READ or EXCERPT_NOT_FOUND: no reason to discard, the model and an editor decide."""
    via_archive: set[str] = field(default_factory=set)
    landing: dict[str, str] = field(default_factory=dict)
    """URL -> where it landed after redirects, when that is another address (not for archive copies)."""

    @property
    def passed(self) -> bool:
        return not self.reasons


def problem_text(page: Page) -> str:
    return f"{page.problem} {page.status}" if page.problem == "http-error" and page.status else str(page.problem)


def broken_link(page: Page) -> bool:
    """The stringer's fault: the page is gone or the address is not one we may fetch."""
    return page.problem in ("unknown-host", "not-public") or (
        page.problem == "http-error" and page.status in BROKEN_STATUSES)


def worth_retrying(page: Page) -> bool:
    return page.problem == "unreachable" or (page.problem == "http-error" and (page.status == 429 or page.status >= 500))


def script_only(page: Page) -> bool:
    """A page read without error whose text is empty or only a short notice (turn on JavaScript, the page could not
    load, an ad blocker): not the article. Short only: a real article that mentions such words stays an article."""
    if page.problem is not None:
        return False
    text = page.text.strip()
    return not text or (len(text) <= SCRIPT_ONLY_MAX_CHARS and bool(SCRIPT_ONLY.search(text)))


def as_read(page: Page) -> Page:
    return replace(page, text="", problem="needs-javascript") if script_only(page) else page


def read_source(url: str, fetcher: Callable[..., Page], sleep: Callable[[float], None],
                archive_url: str | None = None, left: Callable[[], float] = lambda: math.inf) -> tuple[Page, bool]:
    """The page, tried up to three times when it did not answer us, then from web.archive.org when it still cannot be
    read and the link is not broken (the stringer's copy, the latest copy, a copy asked now); True when the text came
    from the archive. `left`: the seconds the delivery still has; no wait longer than them, and no new request once they
    are over (one already sent ends within its own time limit)."""
    page = fetcher(url)
    for wait in RETRY_WAITS:
        if not worth_retrying(page):
            break
        after = page.retry_after
        seconds = after if after is not None and after <= MAX_WAIT else wait
        if seconds >= left():
            break
        sleep(seconds)
        page = fetcher(url)
    page = as_read(page)
    # With no HTML reader here a copy could not be read either.
    if page.problem is None or broken_link(page) or page.problem == READER_NOT_STARTED:
        return page, False
    given = raw_copy(archive_url, url) if archive_url else None
    for address in ([given] if given else []) + [ARCHIVE_COPY.format(url=url)]:
        if left() <= 0:
            return page, False
        if (copy := read_copy(url, address, fetcher)) is not None:
            return copy, True
    if left() <= 0:
        return page, False
    saved = fetcher(SAVE.format(url=url))
    address = raw_copy(saved.final_url, url) if saved.problem is None else None
    if address and left() > 0 and (copy := read_copy(url, address, fetcher)) is not None:
        return copy, True
    return page, False


def raw_copy(address: str, url: str) -> str | None:
    """The copy at `address` as the site sent it (no toolbar), only if it is a dated copy of `url` on web.archive.org:
    the text then comes from the archive's robot, whoever gave the address."""
    match = DATED_COPY.match(address or "")
    if match is None or match.group(2).rstrip("/") != url.rstrip("/"):
        return None
    return f"https://web.archive.org/web/{match.group(1)}id_/{match.group(2)}"


def read_copy(url: str, address: str, fetcher: Callable[..., Page]) -> Page | None:
    copy = as_read(fetcher(address))
    archived = ARCHIVED_AT.match(copy.final_url or "")
    # A copy of a redirect is a copy of another page (review 2026-12-22, block 2): it must stay on the source's site.
    if archived and site_of(copy.final_url[archived.end():]) != site_of(url):
        return None
    if copy.problem is None and copy.text and archived:
        return Page(url, copy.final_url, copy.status, copy.content_type, copy.text, None, published=copy.published)
    return None


def wait(seconds: float) -> None:
    """The pause between two tries of a source; replaced in the tests."""
    time.sleep(seconds)


DELIVERY_BUDGET_SECONDS = 300
"""Time for all the sources of one delivery (review 2026-12-22, block 2): past it, the rest is not read and counts as
unreachable (its claims go to an editor), so slow servers cannot hold up the run for every delivery."""


def check_sources(article: dict, rules: SourceRules, fetcher: Callable[..., Page] = fetch,
                  sleep: Callable[[float], None] | None = None,
                  clock: Callable[[], float] = time.monotonic) -> Report:
    sleep = sleep or (lambda seconds: wait(seconds))
    report = Report()
    ends = clock() + DELIVERY_BUDGET_SECONDS
    source_notes = []
    for index, source in enumerate(article["sources"], start=1):
        url = source["url"]
        if on_domain(url, rules.excluded_domains):
            source_notes.append(f"- source {index}: excluded domain, not counted")
            continue
        if url not in report.pages and clock() >= ends:
            report.pages[url] = Page(url, url, 0, "", "", "unreachable")
        if url not in report.pages:
            report.pages[url], archived = read_source(url, fetcher, sleep, source.get("archive_url"),
                                                      lambda: ends - clock())
            if archived:
                report.via_archive.add(url)
        page = report.pages[url]
        # Redirects count where they land (review 2026-12-22, block 2): a shortener to an excluded or context-only
        # site, or two shorteners to one publisher, must not count as independent sources.
        landed = page.final_url if page.problem is None and url not in report.via_archive else url
        if landed and landed != url:
            report.landing[url] = landed
            if on_domain(landed, rules.excluded_domains):
                source_notes.append(f"- source {index}: redirects to an excluded domain, not counted")
                continue
        if on_domain(url, rules.context_only_domains) or on_domain(report.landing.get(url, url),
                                                                   rules.context_only_domains):
            source_notes.append(f"- source {index}: context only, not counted")
        elif page.problem is None:
            report.counted.append(url)
        elif broken_link(page):
            source_notes.append(f"- source {index}: could not be read ({problem_text(page)}), not counted")
        else:
            report.unread[url] = problem_text(page)
    claim_reasons = [reason for claim in article["key_claims"] if (reason := claim_problem(claim, report))]
    # A source the desk could not read still counts for independence: its claims go to an editor anyway.
    report.publishers = independent_publishers(article["sources"], report.counted + list(report.unread), report.landing)
    independence = [] if report.publishers >= rules.min_independent_publishers else [
        f"- fewer than {rules.min_independent_publishers} independent publishers among the sources that count"]
    if claim_reasons or independence:
        report.reasons = claim_reasons + independence + source_notes
    return report


def claim_problem(claim: dict, report: Report) -> str | None:
    """A reason to discard, or None; a doubt that may be ours goes in `report.notes` instead."""
    claim_id = claim["id"] if CLAIM_ID.fullmatch(claim["id"]) else "?"
    counting = [url for url in claim["source_urls"] if url in report.counted]
    unread = [url for url in claim["source_urls"] if url in report.unread]
    if not counting:
        if unread:
            report.notes[claim_id] = SOURCE_NOT_READ
            return None
        return f"- claim {claim_id}: no source that counts"
    if unread:
        # A source the desk could not read, even next to one it read (review 2026-12-22, block 2): the judge may see
        # only part of what backs the claim, so it is never sent back nor discarded for it.
        report.notes[claim_id] = SOURCE_NOT_READ
        return None
    excerpt = claim.get("evidence_excerpt") or ""
    if claim.get("type") == "quote" and len(normalized(excerpt)) < MIN_QUOTE_EXCERPT:
        report.notes[claim_id] = EXCERPT_NOT_FOUND
    elif excerpt and not excerpt_found(excerpt, [report.pages[url].text for url in counting]):
        report.notes[claim_id] = EXCERPT_NOT_FOUND
    return None


def independent_publishers(sources: list[dict], counted: list[str], landing: dict[str, str] | None = None) -> int:
    """Groups of counting sources sharing a site (where they land, after redirects) or a declared publisher name
    count once."""
    landing = landing or {}
    groups: list[set[str]] = []
    for source in sources:
        if source["url"] not in counted:
            continue
        keys = {f"site:{site_of(source['url'])}", f"site:{site_of(landing.get(source['url'], source['url']))}",
                f"name:{normalized(source['publisher'])}"}
        joined = [group for group in groups if group & keys]
        merged = keys.union(*joined)
        groups = [group for group in groups if group not in joined] + [merged]
    return len(groups)
