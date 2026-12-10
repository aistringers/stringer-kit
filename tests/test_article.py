import copy

import pytest

from stringer_kit.article import Article, ArticleRejected, load_article, validate_article

SOURCE_A = "https://example.com/announcement"
SOURCE_B = "https://example.org/review"
FILLER = "This sentence is only here to reach the minimum length of a delivered body. "


def body(intro: str) -> str:
    return f"{intro} See [the announcement]({SOURCE_A}).\n\n![](image:1)\n\n" + FILLER * 20


def version(title: str, intro: str) -> dict:
    return {
        "title": title,
        "summary": "A summary long enough to pass the minimum length of forty characters.",
        "body_markdown": body(intro),
        "tags": ["chips", "launch"],
    }


def valid_article() -> dict:
    return {
        "schema_version": "2.1",
        "topic_id": "2026-12-09-new-chip",
        "versions": {
            "it": version("Un nuovo chip annunciato oggi", "Il produttore ha annunciato un chip."),
            "en": version("A new chip announced today", "The maker announced a chip."),
        },
        "sources": [
            {"url": SOURCE_A, "title": "Announcement", "publisher": "Maker", "role": "primary"},
            {"url": SOURCE_B, "title": "Review", "publisher": "Lab", "role": "supporting",
             "accessed_at": "2026-12-09T08:00:00Z"},
        ],
        "key_claims": [
            {"id": "c1", "text": "The maker announced a chip.", "type": "fact", "source_urls": [SOURCE_A]},
            {"id": "c2", "text": "The chip is 20% faster.", "type": "number", "source_urls": [SOURCE_B],
             "evidence_excerpt": "20% faster than the previous generation"},
        ],
        "added_value": {"kinds": ["context"], "note": "Puts the launch in context."},
        "images": [
            {"kind": "ai_generated", "url": "https://img.example.net/chip.png", "model": "image-model-1",
             "alt": {"it": "Illustrazione di un chip", "en": "Illustration of a chip"}},
        ],
        "generation": {"provider": "example", "model": "model-1", "generated_at": "2026-12-09T09:00:00Z"},
        "ai_disclosure": {"generated_by_ai": True},
    }


def messages(data: dict, application=None) -> list[str]:
    return [f"{p.where}: {p.message}" for p in validate_article(data, application)]


def without_italian(d: dict) -> None:
    d["versions"].pop("it")
    d["images"][0]["alt"].pop("it")


def with_change(change) -> dict:
    data = copy.deepcopy(valid_article())
    change(data)
    return data


def test_valid_article_is_accepted():
    assert validate_article(valid_article()) == []
    assert isinstance(load_article(valid_article()), Article)


def test_english_is_required():
    data = with_change(lambda d: d["versions"].pop("en"))
    assert any("'en' is a required property" in m for m in messages(data))


def test_other_languages_are_optional():
    assert messages(with_change(without_italian)) == []


def test_version_keys_are_language_codes():
    data = with_change(lambda d: d["versions"].update(italian=d["versions"]["it"]))
    assert any(m.startswith("versions:") for m in messages(data))


def test_alt_text_in_the_languages_of_the_versions():
    data = with_change(lambda d: d["images"][0]["alt"].pop("it"))
    assert messages(data) == ["images.0.alt: alt text languages ['en'] differ from the versions ['en', 'it']"]


def test_accepted_with_the_stringer_application(application):
    assert messages(valid_article(), application) == []


def test_every_declared_language_must_be_delivered(application):
    assert messages(with_change(without_italian), application) == ["versions: missing declared language it"]


def test_undeclared_language_is_rejected(application):
    english_only = application.model_copy(update={"stringer": application.stringer.model_copy(update={"languages": []})})
    assert messages(valid_article(), english_only) == ["versions.it: language it is not declared"]


def test_model_must_be_the_declared_one(application):
    data = with_change(lambda d: d["generation"].update(model="model-2"))
    assert messages(data, application) == ["generation: model example/model-2 is not the declared one (example/model-1)"]


def test_category_is_not_part_of_the_delivery():
    data = with_change(lambda d: d.update(category="tech"))
    assert any("'category' was unexpected" in m for m in messages(data))


def test_sources_from_one_to_fifteen():
    no_sources = with_change(lambda d: d.update(sources=[]))
    assert any(m.startswith("sources:") for m in messages(no_sources))
    many = [{"url": f"https://example.com/{i}", "title": "t", "publisher": "p", "role": "context"} for i in range(16)]
    too_many = with_change(lambda d: d.update(sources=many))
    assert any(m.startswith("sources:") for m in messages(too_many))


def test_every_source_must_back_a_claim():
    data = with_change(lambda d: d["key_claims"].pop())
    assert messages(data) == [f"sources.1.url: {SOURCE_B} is not used by any key claim"]


def test_claim_sources_must_be_listed():
    data = with_change(lambda d: d["key_claims"][0]["source_urls"].append("https://elsewhere.example/x"))
    assert messages(data) == ["key_claims.0.source_urls: https://elsewhere.example/x is not in sources"]


def test_duplicate_claim_ids_are_rejected():
    data = with_change(lambda d: d["key_claims"][1].update(id="c1"))
    assert messages(data) == ["key_claims.1.id: duplicate claim id c1"]


def test_links_only_to_listed_sources():
    data = with_change(lambda d: d["versions"]["it"].update(
        body_markdown=body("Vedi https://spam.example/offer e [qui](javascript:alert(1)).")))
    assert messages(data) == [
        "versions.it.body_markdown: link to 'https://spam.example/offer' is not in sources",
        "versions.it.body_markdown: link to 'javascript:alert(1' is not in sources",
    ]


def test_html_is_rejected_in_the_body():
    data = with_change(lambda d: d["versions"]["en"].update(body_markdown=body("Hello <img src=x onerror=y>.")))
    assert messages(data) == ["versions.en.body_markdown: HTML is not allowed: <img src=x onerror=y>"]


def test_images_must_be_placeholders():
    data = with_change(lambda d: d["versions"]["en"].update(
        body_markdown=body("Look ![](https://tracker.example/p.gif) here.")))
    assert "versions.en.body_markdown: image 'https://tracker.example/p.gif' is not a placeholder image:N" \
        in messages(data)


def test_placeholder_must_point_to_an_image():
    data = with_change(lambda d: d["versions"]["it"].update(body_markdown=body("Vedi ![](image:2).")))
    assert messages(data) == ["versions.it.body_markdown: placeholder image:2 has no image"]


def test_every_image_must_be_placed_in_every_version():
    data = with_change(lambda d: d["versions"]["en"].update(
        body_markdown=body("No image.").replace("![](image:1)", "")))
    assert messages(data) == ["versions.en.body_markdown: image 1 is not placed"]


def test_at_most_five_images():
    image = valid_article()["images"][0]
    data = with_change(lambda d: d.update(images=[image] * 6))
    assert any(m.startswith("images:") for m in messages(data))


def test_licensed_image_needs_license_and_origin():
    data = with_change(lambda d: d["images"][0].update(kind="licensed"))
    found = messages(data)
    assert any("'license' is a required property" in m for m in found)
    assert any("'source_url' is a required property" in m for m in found)


def test_ai_generated_image_needs_the_model():
    data = with_change(lambda d: d["images"][0].pop("model"))
    assert any("'model' is a required property" in m for m in messages(data))


def test_image_alt_text_in_english_is_required():
    data = with_change(lambda d: d["images"][0]["alt"].pop("en"))
    assert any("'en' is a required property" in m for m in messages(data))


def test_invisible_characters_are_rejected():
    data = with_change(lambda d: d["versions"]["it"].update(title="Titolo con​ carattere nascosto"))
    assert any(m.startswith("versions.it.title:") for m in messages(data))


def test_ai_disclosure_cannot_be_false():
    data = with_change(lambda d: d.update(ai_disclosure={"generated_by_ai": False}))
    assert any(m.startswith("ai_disclosure.generated_by_ai:") for m in messages(data))


def test_body_problems_are_reported_in_language_order():
    """Version 2.0 had fixed languages and reported Italian before English; versions are now any language codes,
    so they are reported in code order, the same for every delivery."""
    spam = body("See https://spam.example/offer.")
    data = with_change(lambda d: [d["versions"][code].update(body_markdown=spam) for code in ("it", "en")])
    assert [m.split(":")[0] for m in messages(data)] == ["versions.en.body_markdown", "versions.it.body_markdown"]


def test_load_article_reports_every_problem():
    data = with_change(lambda d: (d["key_claims"].pop(), d["versions"]["it"].update(
        body_markdown=body("Vedi https://spam.example/offer."))))
    with pytest.raises(ArticleRejected) as rejected:
        load_article(data)
    assert len(rejected.value.problems) == 2
