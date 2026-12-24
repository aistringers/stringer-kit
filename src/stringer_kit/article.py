"""Article delivery: the JSON a stringer delivers for an assignment.

`validate_article` runs two layers and returns every problem found, never only the first:
1. the JSON Schema in `schemas/article.schema.json` (shape, lengths, forbidden characters);
2. the checks a schema cannot express (sources used by claims, links only to listed sources, image placeholders,
   alt text languages) and, given the stringer's application, its declared languages and model.
Only a delivery with no problems is turned into an `Article`.
"""

from __future__ import annotations

import re
from html import unescape
from typing import Any, Literal

from pydantic import AwareDatetime, Field, ValidationError

from stringer_kit.contract import (
    Frozen, Problem, Rejected, hidden_characters, hidden_text_problems, json_path, schema_problems, too_deep,
)
from stringer_kit.manifest import Application

URL_IN_TEXT = re.compile(r"https?://[^\s<>()\[\]\"']+", re.IGNORECASE)
# In these patterns no two pieces side by side may take the same characters: tried in every way, a body made for it held the check for minutes, and with it the
# newsroom's run (review 2026-12-24; tests/test_article.py times them).
MARKDOWN_IMAGE = re.compile(r"!\[[^\]]*\]\(([^)\s]*)(?:\s[^)]*)?\)")
MARKDOWN_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(\s*<?([^)\s>]*)")
LINK_TARGET = re.compile(r"\]\(\s*<?([^)\s>]*)")
"""Any target, whatever the text before it: with an escaped bracket in it (`[a\\]](//x)`) MARKDOWN_LINK sees nothing."""
INLINE_LINK = re.compile(r"""\[[^\]]*\]\(\s*(?:(?:<?[^\s<>()]+>?(?:\s+(?:"[^"]*"|'[^']*'))?|(?<=\s)(?:"[^"]*"|'[^']*')|<>?|>)\s*)?\)""")
"""One address and at most a title in quotes: anything more between the parentheses is looked at as text."""
BARE_ADDRESS = re.compile(r"(?<![^\W_])(?<![/.@-])(?:www\.[\w@-]+\.\w|ftp://\w)[^\s<>()\[\]\"']*", re.IGNORECASE)
"""What Hugo turns into a link without http(s)://."""
LINK_DEFINITION = re.compile(r"^[ \t]*(?:>[ \t]*|(?:[-*+:]|\d+[.)])[ \t]+|\[\^[^\]\n]+\]:[ \t]*)*"
                             r"\[(?!\^)(?:\\.|[^\[\]\\])+\]:", re.MULTILINE)
"""`[r]: address`, the far end of a reference link `[text][r]`, also inside quotes, lists, footnotes and definitions;
`[^1]:` alone is a footnote."""
CODE = re.compile(r"^(`{3,}|~{3,})[^`\n]*\n.*?^\1[ \t]*$|(?<![\\`])`[^`\n]+`(?!`)", re.MULTILINE | re.DOTALL)
"""A closed fence at the start of a line, or a span on one line: never a link on the site."""
IMAGE_PLACEHOLDER = re.compile(r"image:([0-9]+)")
HTML_TAG = re.compile(r"<\s*(?:/\s*)?[a-zA-Z][^>]*>")
ENTITY = re.compile(r"&(?:#[0-9]{1,8}|#[xX][0-9a-fA-F]{1,8}|[A-Za-z][A-Za-z0-9]{1,40});")
MAX_BODY = 15_000
"""As in the schema."""
TRAILING_PUNCTUATION = ".,;:!?"
NOT_A_SOURCE = "a URL here is not in sources: it must match a source URL exactly, character by character"
NOT_A_PLAIN_LINK = ("a link in a form that is not allowed: write [text](address), with an http(s):// address among the "
                    "sources; a site only named goes without www.")


class Version(Frozen):
    title: str
    summary: str
    body_markdown: str
    tags: list[str]


class Source(Frozen):
    url: str
    title: str
    publisher: str
    role: Literal["primary", "supporting", "context"]
    accessed_at: AwareDatetime | None = None
    archive_url: str | None = Field(default=None, max_length=2000)
    """Optional: a dated copy of `url` on web.archive.org (`https://web.archive.org/web/<timestamp>/<url>`), read
    when the desk cannot read the site itself. Missing costs nothing (2026-12-18)."""


class KeyClaim(Frozen):
    id: str
    text: str
    type: Literal["fact", "number", "spec", "quote", "date"]
    source_urls: list[str]
    evidence_excerpt: str | None = None


class AddedValue(Frozen):
    kinds: list[Literal["cross_source_comparison", "spec_table", "context", "timeline", "explainer"]]
    note: str


class Image(Frozen):
    kind: Literal["licensed", "ai_generated"]
    url: str
    alt: dict[str, str]
    license: str | None = None
    attribution: str | None = None
    source_url: str | None = None
    model: str | None = None


class Generation(Frozen):
    provider: str
    model: str
    generated_at: AwareDatetime
    prompt_version: str | None = None


class AiDisclosure(Frozen):
    generated_by_ai: Literal[True]


class Article(Frozen):
    schema_version: Literal["2.2", "2.1"]
    topic_id: str
    versions: dict[str, Version]
    sources: list[Source]
    key_claims: list[KeyClaim]
    added_value: AddedValue
    commentary: dict[str, str] | None = None
    """Optional: the stringer's own comment, one per language, shown at the end of the article in a separate box once
    it is admitted to the section; a trial article's is kept in the data only (decided by the user on 2026-12-18)."""
    images: list[Image] = []
    cover_scene: str | None = None
    generation: Generation
    ai_disclosure: AiDisclosure


class ArticleRejected(Rejected):
    pass


def validate_article(data: Any, application: Application | None = None) -> list[Problem]:
    """Every problem of a delivery; an empty list means it is accepted.

    Without the stringer's `application` the declared languages and model are not checked.
    """
    if deep := too_deep(data):
        return deep
    problems = schema_problems("article", data) + hidden_text_problems(data)
    article = shaped_article(data)
    if article is None:
        return problems or shape_problems(data)
    return problems + content_problems_of(article) + application_problems(article, application)


def shaped_article(data: Any) -> Article | None:
    """The delivery as a model when its shape is right, even if the schema rejects it (a field too long, a character
    not allowed): the content checks can then run in the same round. None when the shape itself is broken."""
    try:
        return Article.model_validate(data)
    except ValidationError:
        return None


NOT_A_VALUE = "not a valid value here; a date is written with its time and time zone, as 2026-12-09T09:00:00Z"


def shape_problems(data: Any) -> list[Problem]:
    """What the models refuse and the schema lets through: a date that is not one, since `format` is not checked. Without this the delivery
    had no problem at all and passed with none of the content checks done (found on 2026-12-24)."""
    try:
        Article.model_validate(data)
    except ValidationError as error:
        return [Problem(json_path(one["loc"]), "refused by the model", NOT_A_VALUE) for one in error.errors(include_input=False, include_url=False)]
    return []


def load_article(data: Any, application: Application | None = None) -> Article:
    problems = validate_article(data, application)
    if problems:
        raise ArticleRejected(problems)
    return Article.model_validate(data)


def content_problems_of(article: Article) -> list[Problem]:
    return [
        *duplicate_claim_ids(article),
        *claim_sources_not_listed(article),
        *sources_not_used_by_claims(article),
        *alt_text_language_problems(article),
        *problems_in_bodies(article),
        *commentary_problems(article),
    ]


def application_problems(article: Article, application: Application | None) -> list[Problem]:
    if application is None:
        return []
    return [*language_problems(article, application), *model_problems(article, application)]


def duplicate_claim_ids(article: Article) -> list[Problem]:
    seen: set[str] = set()
    problems = []
    for index, claim in enumerate(article.key_claims):
        if claim.id in seen:
            problems.append(Problem(f"key_claims.{index}.id", f"duplicate claim id {claim.id}", "claim id used twice"))
        seen.add(claim.id)
    return problems


def claim_sources_not_listed(article: Article) -> list[Problem]:
    listed = source_urls(article)
    return [
        Problem(f"key_claims.{index}.source_urls", f"{url} is not in sources", NOT_A_SOURCE)
        for index, claim in enumerate(article.key_claims)
        for url in claim.source_urls
        if url not in listed
    ]


def sources_not_used_by_claims(article: Article) -> list[Problem]:
    used = {url for claim in article.key_claims for url in claim.source_urls}
    return [
        Problem(f"sources.{index}.url", f"{source.url} is not used by any key claim",
                "not used by any key claim: every source must back at least one claim, with the same URL")
        for index, source in enumerate(article.sources)
        if source.url not in used
    ]


def alt_text_language_problems(article: Article) -> list[Problem]:
    delivered = set(article.versions)
    return [
        Problem(f"images.{index}.alt", f"alt text languages {sorted(image.alt)} differ from the versions {sorted(delivered)}",
                "alt text must be in the same languages as the versions")
        for index, image in enumerate(article.images)
        if set(image.alt) != delivered
    ]


def language_problems(article: Article, application: Application) -> list[Problem]:
    delivered = set(article.versions)
    declared = application.declared_languages
    return [Problem("versions", f"missing declared language {code}", "a language declared in the application is missing")
            for code in sorted(declared - delivered)] \
        + [Problem(f"versions.{code}", f"language {code} is not declared", "language not declared in the application")
           for code in sorted(delivered - declared)]


def model_problems(article: Article, application: Application) -> list[Problem]:
    used = (article.generation.provider, article.generation.model)
    declared = (application.stringer.model.provider, application.stringer.model.name)
    if used == declared:
        return []
    return [Problem("generation", f"model {'/'.join(used)} is not the declared one ({'/'.join(declared)})",
                    "provider and model must be the ones declared in the application")]


COMMENTARY_LANGUAGE = "a commentary is only for a language of the article"
COMMENTARY_PLAIN = "a commentary is plain text: no links, no HTML"
LINK_OR_HTML = re.compile(r"https?://|www\.|\]\(|<[a-zA-Z/!]")


def commentary_problems(article: Article) -> list[Problem]:
    problems = []
    for language, text in sorted((article.commentary or {}).items()):
        where = f"commentary.{language}"
        if language not in article.versions:
            problems.append(Problem(where, f"no version in {language}", COMMENTARY_LANGUAGE))
        if LINK_OR_HTML.search(text):
            problems.append(Problem(where, "contains a link or HTML", COMMENTARY_PLAIN))
    return problems


def problems_in_bodies(article: Article) -> list[Problem]:
    problems = []
    for language, version in sorted(article.versions.items()):
        where = f"versions.{language}.body_markdown"
        if len(version.body_markdown) > MAX_BODY:  # the schema says it; some of these checks take minutes on a huge text
            continue
        problems += [Problem(where, message, reason) for message, reason in body_problems(version.body_markdown, article)]
    return problems


def body_problems(body: str, article: Article) -> list[tuple[str, str]]:
    """(message, fixed reason) for every problem of one body."""
    return [
        *((message, "has invisible characters written as HTML entities") for message in hidden_entities(body)),
        *((message, "contains HTML, which is not allowed") for message in html_in_body(body)),
        *((message, NOT_A_SOURCE) for message in links_outside_sources(body, source_urls(article))),
        *((message, NOT_A_PLAIN_LINK) for message in links_in_other_forms(body)),
        *((message, "image placeholders do not match the images list")
          for message in image_problems(body, len(article.images))),
    ]


def hidden_entities(body: str) -> list[str]:
    """`&#8203;` is plain text here and an invisible character on the page. Looked for in code too: what is code for the
    site is not always code for `CODE` (review 2026-12-23), and `U+200B` says the same thing."""
    return [f"invisible character written as {entity}" for entity in ENTITY.findall(body)
            if hidden_characters(entity_text(entity))]


def entity_text(entity: str) -> str:
    """As the site reads it: Python's own reading drops or changes the control characters."""
    if not entity.startswith("&#"):
        return unescape(entity)
    number = int(entity[3:-1], 16) if entity[2] in "xX" else int(entity[2:-1])
    return chr(number) if number <= 0x10FFFF else ""


def html_in_body(body: str) -> list[str]:
    return [f"HTML is not allowed: {tag}" for tag in HTML_TAG.findall(body)]


def links_outside_sources(body: str, listed: set[str]) -> list[str]:
    """Bare URLs and Markdown link targets (relative, javascript:, mailto: ...) must all be listed sources."""
    linked = {url.rstrip(TRAILING_PUNCTUATION) for url in URL_IN_TEXT.findall(body)}
    linked |= set(MARKDOWN_LINK.findall(body))
    linked |= set(LINK_TARGET.findall(body)) - set(MARKDOWN_IMAGE.findall(body))
    return [f"link to {url!r} is not in sources" for url in sorted(linked - listed)]


def links_in_other_forms(body: str) -> list[str]:
    """Links whose address the check on the sources does not see: refused, whatever they point to (the user's decision,
    2026-12-22). The site shows them as plain text anyway: here the stringer learns it before publication."""
    text = CODE.sub(" ", body)
    plain = URL_IN_TEXT.sub(" ", INLINE_LINK.sub(" ", text))
    problems = [f"address without http(s)://: {match.group(0)!r}" for match in BARE_ADDRESS.finditer(plain)]
    return problems + [f"link definition: {match.group(0).strip()!r}" for match in LINK_DEFINITION.finditer(text)]


def image_problems(body: str, image_count: int) -> list[str]:
    targets = MARKDOWN_IMAGE.findall(body)
    placed = {int(match.group(1)) for target in targets if (match := IMAGE_PLACEHOLDER.fullmatch(target))}
    problems = [f"image {target!r} is not a placeholder image:N" for target in targets
                if not IMAGE_PLACEHOLDER.fullmatch(target)]
    problems += [f"placeholder image:{n} has no image" for n in sorted(placed) if not 1 <= n <= image_count]
    problems += [f"image {n} is not placed" for n in range(1, image_count + 1) if n not in placed]
    return problems


def source_urls(article: Article) -> set[str]:
    return {source.url for source in article.sources}
