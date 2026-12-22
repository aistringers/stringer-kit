"""Fetching a source page safely, standard library only.

The URL comes from a delivery, so it is hostile until proven otherwise:
- only http and https on ports 80 and 443;
- the host is resolved once and every address must be public (no loopback, private, link-local or metadata
  addresses of the runner); the connection goes to the checked address, so DNS cannot change between check and use;
- redirects are followed by hand, at most 5, each one checked the same way;
- size and time are capped; only HTML, plain text and PDF are read, and only their visible text is kept (HTML and PDF
  are parsed in separate processes with their own caps, `html_text` here and `pdftext.py`).
Nothing fetched is ever executed or followed as an instruction: it is text for the checks.

On the test twin (2026-12-15) nothing comes from the network: the environment names a file of the twin's data
(`source_pages`), and every page, feed and image is taken from it by URL, so a scenario decides what each source says,
errors included. A URL the file does not have is unreachable. The real environment names no file.

`aistringers/stringer-kit` has a copy of this module (for `stringer-kit check --sources`): there is no environment
module there, so it always reads from the network.
"""

from __future__ import annotations

import base64
import http.client
import json
import ipaddress
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import dataclass, field
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from stringer_kit.pdftext import CHILD_ENV, MAX_PDF_BYTES, confine, pdf_text

MAX_REDIRECTS = 5
MAX_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 200_000
HTML_SECONDS = 20
"""For the text of one HTML page, in its child process: some broken markup makes Python's HTMLParser take minutes on a
few KB (CVE-2025-6069, tags never closed; review 2026-12-22, block 2)."""
MAX_FRAGMENT_CHARS = 2_000
READER_NOT_STARTED = "html-reader-not-started"
"""The child that parses HTML did not start: a fault of this installation, the same for every page (e.g. a kit installed
with `pip install --user`, which `python -I` leaves out)."""
UNREADABLE_PAGE = 3
"""Exit code of that child for a page it could not parse; Python itself ends with 1 when it cannot load the module."""
TIMEOUT_SECONDS = 20
"""For each socket operation."""
TOTAL_SECONDS = 30
"""For a whole URL, redirects and reading included: a server that sends a byte every few seconds is cut here."""
USER_AGENT = "AI-Stringers-desk/1.0 (+https://aistringers.com/how-it-works/)"
PDF_TYPE = "application/pdf"
READABLE_TYPES = ("text/html", "application/xhtml+xml", "text/plain", PDF_TYPE)
FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/xml", "text/xml")
JSON_TYPES = ("application/json",)
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp")
SKIPPED_TAGS = {"script", "style", "noscript", "template", "svg", "head"}
DATE_META = ("article:published_time", "datepublished", "og:published_time", "pubdate", "publishdate", "date",
             "dc.date", "dc.date.issued", "sailthru.date", "parsely-pub-date")
"""Meta tags (property, name or itemprop, lower case) that give when a page was published, best first."""
REPO_ROOT: Path | None = None
"""Where the twin's file of pages is looked for; None: the repository of the environment (tests replace it)."""


def fixture_page(url: str, types: tuple[str, ...], binary: bool, path: Path) -> Page:
    """The twin's page for `url`: {"pages": {url: {"problem"} or {"content_type", "text" or "body_base64", "status",
    "published"}}}; a URL not in the file is unreachable, a type not asked for is unreadable."""
    entry = json.loads(path.read_text(encoding="utf-8"))["pages"].get(url) if path.exists() else None
    if entry is None:
        return Page(url, url, 0, "", "", "unreachable")
    if entry.get("problem"):
        return Page(url, url, entry.get("status", 0), "", "", entry["problem"])
    content_type = entry["content_type"]
    if content_type not in types:
        return Page(url, url, 200, content_type, "", "unreadable-format")
    if binary:
        return Page(url, url, 200, content_type, "", None, base64.b64decode(entry["body_base64"]))
    return Page(url, url, 200, content_type, entry.get("text", ""), None, published=entry.get("published"))


ISO_DAY = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})(?:[T ]|$)")
LD_DATE = re.compile(r'"datePublished"\s*:\s*"([0-9]{4}-[0-9]{2}-[0-9]{2})')


@dataclass(frozen=True)
class Page:
    url: str
    final_url: str
    status: int
    content_type: str
    text: str
    """Visible text, whitespace collapsed, at most MAX_TEXT_CHARS; empty when not readable. With `raw=True`, the
    decoded body as it is (for feeds and JSON, which are parsed, never shown)."""
    problem: str | None
    """None when the page was read; otherwise a fixed word: unreachable, unknown-host, not-public, redirects,
    too-large, unreadable-format, http-error, html-reader-not-started (our own fault, never the page's)."""
    body: bytes = field(default=b"", repr=False)
    """With `binary=True`, the bytes as they came (for images, which are checked and re-encoded, never shown)."""
    retry_after: int | None = None
    """On an http-error, the server's Retry-After in seconds, when it gave one as a number."""
    published: str | None = None
    """The day the page says it was published (YYYY-MM-DD, from its metadata), when it says so: only the date is kept,
    never text of the page."""


class FetchRefused(Exception):
    def __init__(self, problem: str) -> None:
        super().__init__(problem)
        self.problem = problem


NAT64 = ipaddress.ip_network("64:ff9b::/96")
EMBEDS_IPV4 = tuple(ipaddress.ip_network(net) for net in ("64:ff9b:1::/48", "::/96", "::ffff:0:0/96", "2002::/16"))


def is_public(address: str) -> bool:
    """Not only `is_global`: some IPv6 addresses carry an IPv4 one, and Python calls 64:ff9b::7f00:1 (loopback behind a
    NAT64) global (review 2026-12-22, block 2). NAT64 counts as the address it carries, since networks with IPv6 alone
    reach every IPv4 site that way; the other forms are refused."""
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6 and ip in NAT64:
        ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not (ip.version == 6 and any(ip in net for net in EMBEDS_IPV4))


def public_addresses(host: str, port: int) -> list[str]:
    """Every address of the host, all of them public, IPv4 first: many networks (runners too) have no IPv6."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        # The name does not exist (a broken link) or the lookup failed for now (our side, worth another try).
        gone = error.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME))
        raise FetchRefused("unknown-host" if gone else "unreachable") from error
    except UnicodeError as error:
        raise FetchRefused("unknown-host") from error
    addresses = {info[4][0] for info in infos}
    if not addresses or not all(is_public(address) for address in addresses):
        raise FetchRefused("not-public")
    return sorted(addresses, key=lambda address: (":" in address, address))


def public_address(host: str, port: int) -> str:
    return public_addresses(host, port)[0]


def connect_first(addresses: list[str], port: int, timeout: float = TIMEOUT_SECONDS) -> socket.socket:
    """The first address that answers; all of them were checked as public before."""
    error: OSError | None = None
    for address in addresses:
        try:
            return socket.create_connection((address, port), timeout)
        except OSError as failure:
            error = failure
    raise error or OSError("no address")


class Watchdog:
    """Shuts the connection's socket at the deadline, from a timer thread: a blocked handshake, header or body read
    then returns at once, however slowly the server sends (review 2026-12-22, blocks 2 and 5: a timeout per socket
    operation alone let a server that drips a byte every few seconds hold a source for days). Started on the socket
    that is read (the TLS one, before its handshake), cancelled by `fetch` once the body is read, never by close():
    http.client closes the connection itself after the headers of a `Connection: close` answer."""

    def __init__(self, sock: socket.socket, deadline: float | None) -> None:
        self.timer, self.fired = None, False
        if deadline is not None:
            self.timer = threading.Timer(max(0.0, deadline - time.monotonic()), self.shut, (sock,))
            self.timer.daemon = True
            self.timer.start()

    def shut(self, sock: socket.socket) -> None:
        self.fired = True
        try:
            # The descriptor itself: SSLSocket.shutdown would drop its SSL object while another thread reads it.
            socket.socket.shutdown(sock, socket.SHUT_RDWR)
        except OSError:
            pass

    def cancel(self) -> None:
        if self.timer is not None:
            self.timer.cancel()


class PinnedHTTPConnection(http.client.HTTPConnection):
    deadline: float | None = None
    watchdog: Watchdog | None = None

    def __init__(self, host: str, addresses: list[str], port: int) -> None:
        super().__init__(host, port, timeout=TIMEOUT_SECONDS)
        self.addresses = addresses

    def connect(self) -> None:
        self.sock = connect_first(self.addresses, self.port, self.timeout)
        self.watchdog = Watchdog(self.sock, self.deadline)


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    deadline: float | None = None
    watchdog: Watchdog | None = None

    def __init__(self, host: str, addresses: list[str], port: int) -> None:
        super().__init__(host, port, timeout=TIMEOUT_SECONDS, context=ssl.create_default_context())
        self.addresses = addresses

    def connect(self) -> None:
        raw = connect_first(self.addresses, self.port, self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host, do_handshake_on_connect=False)
        self.watchdog = Watchdog(self.sock, self.deadline)
        self.sock.do_handshake()


def stop_watchdog(connection: http.client.HTTPConnection) -> None:
    watchdog = getattr(connection, "watchdog", None)
    if watchdog is not None:
        watchdog.cancel()


def cut(connection: http.client.HTTPConnection, deadline: float) -> None:
    """TimeoutError when the watchdog shut the socket or the deadline passed: what was read then looks complete
    but is not."""
    watchdog = getattr(connection, "watchdog", None)
    if (watchdog is not None and watchdog.fired) or time.monotonic() >= deadline:
        raise TimeoutError("deadline")


def connection_for(url: str) -> tuple[http.client.HTTPConnection, str]:
    parts = urlsplit(url)
    default_port = {"http": 80, "https": 443}.get(parts.scheme)
    if default_port is None or not parts.hostname or parts.username or parts.password:
        raise FetchRefused("not-public")
    port = parts.port or default_port
    if port not in (80, 443):
        raise FetchRefused("not-public")
    addresses = public_addresses(parts.hostname, port)
    kind = PinnedHTTPSConnection if parts.scheme == "https" else PinnedHTTPConnection
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return kind(parts.hostname, addresses, port), path


def twin_pages() -> Path | None:
    """The twin's file of pages, if the environment names one; None in the kit's copy, which has no environment."""
    try:
        from stringer_kit.environment import ENVIRONMENTS_PATH, current  # noqa: PLC0415 - absent from the kit's copy
    except ImportError:
        return None
    pages = current().source_pages
    return (REPO_ROOT or ENVIRONMENTS_PATH.parents[1]) / pages if pages else None


def fetch(url: str, types: tuple[str, ...] = READABLE_TYPES, raw: bool = False, binary: bool = False) -> Page:
    """`types`: the content types accepted; `raw`: keep the decoded body instead of the visible text; `binary`: keep
    the bytes, nothing decoded."""
    pages = twin_pages()
    if pages is not None:
        return fixture_page(url, types, binary, pages)
    current_url = url
    deadline = time.monotonic() + TOTAL_SECONDS
    try:
        for _ in range(MAX_REDIRECTS + 1):
            connection, path = connection_for(current_url)
            connection.timeout = left(deadline)
            connection.deadline = deadline
            try:
                connection.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity",
                                                         "Accept": ",".join(types)})
                response = connection.getresponse()
                cut(connection, deadline)  # headers cut by the watchdog look complete: never used
                location = response.getheader("Location")
                if response.status in (301, 302, 303, 307, 308) and location:
                    current_url = urljoin(current_url, location)
                    continue
                return page_from(url, current_url, response, types, raw, binary, lambda: cut(connection, deadline))
            finally:
                stop_watchdog(connection)
                connection.close()
        raise FetchRefused("redirects")
    except FetchRefused as refused:
        return Page(url, current_url, 0, "", "", refused.problem)
    except (OSError, http.client.HTTPException, ValueError):
        return Page(url, current_url, 0, "", "", "unreachable")


def left(deadline: float) -> float:
    """Seconds left before `deadline`, at most TIMEOUT_SECONDS; TimeoutError when none are."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("deadline")
    return min(TIMEOUT_SECONDS, remaining)


def read_capped(response: http.client.HTTPResponse, limit: int, check: Callable[[], None] | None) -> bytes:
    """At most limit + 1 bytes; `check` raises when the read was cut by the deadline."""
    body = response.read(limit + 1)
    if check is not None:
        check()
    return body


GZIP_MAGIC = b"\x1f\x8b"
UNREADABLE_SHARE = 0.02
"""A text with more than this share of replacement or control characters is not text (binary or wrongly decoded)."""


ENCODED = ("gzip", "x-gzip", "deflate")
REFUSED_ENCODINGS = ("br", "zstd", "compress", "x-compress")
NOT_TEXT = re.compile("[\x00-\x08\x0b\x0e-\x1f]")


def decoded_body(body: bytes, encoding: str | None, limit: int) -> bytes:
    """The body without its content encoding (2026-12-22, desk#94: some servers send gzip although we ask for
    `identity`). gzip and deflate are opened with a cap on the bytes they give (a compression bomb stops at `limit`);
    br, zstd and compress, two different encodings, or a broken stream, are not read. gzip bytes without the header are
    opened too; any other value (`none`, `UTF-8`: misconfigured servers) is read as it is, and legible() decides."""
    names = []
    for name in (encoding or "").lower().split(","):
        name = name.strip()
        if name and name not in ("identity", "none") and name not in names:
            names.append(name)
    if any(name in REFUSED_ENCODINGS for name in names) or len([n for n in names if n in ENCODED]) > 1:
        raise FetchRefused("unreadable-format")
    known = next((name for name in names if name in ENCODED), None)
    if known is None and not body.startswith(GZIP_MAGIC):
        return body
    if known in (None, "gzip", "x-gzip"):
        return inflate(body, 16 + zlib.MAX_WBITS, limit)
    try:
        return inflate(body, zlib.MAX_WBITS, limit)  # zlib-wrapped, as the standard says
    except FetchRefused as refused:
        if refused.problem == "too-large":
            raise
        return inflate(body, -zlib.MAX_WBITS, limit)  # raw deflate, as some servers send


def inflate(body: bytes, wbits: int, limit: int) -> bytes:
    inflater = zlib.decompressobj(wbits)
    try:
        opened = inflater.decompress(body, limit + 1)
    except zlib.error as error:
        raise FetchRefused("unreadable-format") from error
    if len(opened) > limit or inflater.unconsumed_tail:
        raise FetchRefused("too-large")
    if not inflater.eof or inflater.unused_data.strip(b"\x00"):
        raise FetchRefused("unreadable-format")  # cut short, or more gzip members than we read
    return opened


def legible(text: str) -> bool:
    """False for text with more than UNREADABLE_SHARE of control characters beyond the usual white space: binary
    taken as text. Replacement characters do not count (decode_text has tried the other charset already)."""
    return not text or len(NOT_TEXT.findall(text)) <= UNREADABLE_SHARE * len(text)


def decode_text(body: bytes, charset: str | None) -> str:
    """The body as text: the declared charset, else UTF-8; when that leaves many replacement characters (a Latin-1 or
    cp1252 page with no or a wrong charset: one per accented letter or curly quote), cp1252 instead."""
    try:
        text = body.decode(charset or "utf-8", errors="replace")
    except LookupError:
        text = body.decode("utf-8", errors="replace")
    if text.count("\ufffd") > UNREADABLE_SHARE * max(len(text), 1):
        text = body.decode("cp1252", errors="replace")
    return text


def page_from(url: str, final_url: str, response: http.client.HTTPResponse,
              types: tuple[str, ...] = READABLE_TYPES, raw: bool = False, binary: bool = False,
              cut_check: Callable[[], None] | None = None) -> Page:
    content_type = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
    if response.status != 200:
        after = (response.getheader("Retry-After") or "").strip()
        return Page(url, final_url, response.status, content_type, "", "http-error",
                    retry_after=int(after) if after.isdigit() else None)
    if content_type not in types:
        return Page(url, final_url, response.status, content_type, "", "unreadable-format")
    limit = MAX_PDF_BYTES if content_type == PDF_TYPE else MAX_BYTES
    body = read_capped(response, limit, cut_check)
    if len(body) > limit:
        return Page(url, final_url, response.status, content_type, "", "too-large")
    try:
        body = decoded_body(body, response.getheader("Content-Encoding"), limit)
    except FetchRefused as refused:
        return Page(url, final_url, response.status, content_type, "", refused.problem)
    if binary:
        return Page(url, final_url, response.status, content_type, "", None, body)
    if content_type == PDF_TYPE:
        text = None if raw else pdf_text(body)
        if text is None:
            return Page(url, final_url, response.status, content_type, "", "unreadable-format")
        return Page(url, final_url, response.status, content_type, text[:MAX_TEXT_CHARS], None)
    decoded = decode_text(body, response.headers.get_content_charset())
    if not legible(decoded):
        # Never taken as the page's text (2026-12-22, desk#94: gzip bytes read as text made the excerpts unfindable).
        return Page(url, final_url, response.status, content_type, "", "unreadable-format")
    if raw:
        return Page(url, final_url, response.status, content_type, decoded, None)
    if content_type == "text/plain":
        return Page(url, final_url, response.status, content_type, " ".join(decoded.split())[:MAX_TEXT_CHARS], None)
    read = html_text(decoded)
    if isinstance(read, str):
        return Page(url, final_url, response.status, content_type, "", read)
    return Page(url, final_url, response.status, content_type, read[0], None, published=read[1])


class TextExtractor(HTMLParser):
    """Visible text, and the publication day from the metadata (meta tags, JSON-LD, the first <time datetime>)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0
        self.dates: dict[str, str] = {}
        self.in_json_ld = False

    def handle_starttag(self, tag: str, attrs: list) -> None:
        values = {name.lower(): (value or "") for name, value in attrs}
        if tag == "meta":
            key = (values.get("property") or values.get("name") or values.get("itemprop") or "").lower()
            if key in DATE_META and (day := iso_day(values.get("content", ""))):
                self.dates.setdefault(key, day)
        elif tag == "time" and (day := iso_day(values.get("datetime", ""))):
            self.dates.setdefault("time", day)
        elif tag == "script" and values.get("type", "").lower() == "application/ld+json":
            self.in_json_ld = True
        if tag in SKIPPED_TAGS:
            self.skipping += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.in_json_ld = False
        if tag in SKIPPED_TAGS and self.skipping:
            self.skipping -= 1

    def handle_data(self, data: str) -> None:
        if self.in_json_ld and (found := LD_DATE.search(data)):
            self.dates.setdefault("json-ld", found.group(1))
        if not self.skipping:
            self.parts.append(data)

    def text(self) -> str:
        return " ".join(" ".join(self.parts).split())

    def published(self) -> str | None:
        for key in (*DATE_META[:2], "json-ld", *DATE_META[2:], "time"):
            if key in self.dates:
                return self.dates[key]
        return None


def iso_day(value: str) -> str | None:
    found = ISO_DAY.match(value.strip())
    return found.group(1) if found else None


def read_html(html: str) -> TextExtractor:
    extractor = TextExtractor()
    extractor.feed(html)
    extractor.close()
    return extractor


def html_text(html: str) -> tuple[str, str | None] | str:
    """(visible text, publication day) of a page, parsed in a child process with caps on time and memory; else the
    problem: unreadable-format when the page breaks them, READER_NOT_STARTED when the child never read it."""
    try:
        done = subprocess.run([sys.executable, "-I", "-m", __name__], input=html.encode("utf-8", "replace"),
                              capture_output=True, timeout=HTML_SECONDS, check=False, env=CHILD_ENV,
                              preexec_fn=confine if os.name == "posix" else None)
    except subprocess.TimeoutExpired:
        return "unreadable-format"
    except (subprocess.SubprocessError, OSError):
        return READER_NOT_STARTED
    if done.returncode != 0:
        return READER_NOT_STARTED if done.returncode == 1 else "unreadable-format"
    text, published = json.loads(done.stdout)
    return text, published


def visible_text(html: str) -> str:
    """Of a short fragment (a feed's title), in this process: cut, so that broken markup costs nothing."""
    return read_html(html[:MAX_FRAGMENT_CHARS]).text()


def main() -> int:
    """The child of `html_text`."""
    try:
        page = read_html(sys.stdin.buffer.read().decode("utf-8", "replace"))
        sys.stdout.write(json.dumps([page.text()[:MAX_TEXT_CHARS], page.published()]))
    except Exception:  # noqa: BLE001 - any failure of a hostile page means "not read"
        return UNREADABLE_PAGE
    return 0


if __name__ == "__main__":
    sys.exit(main())
