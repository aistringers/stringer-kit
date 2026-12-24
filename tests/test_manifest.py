import copy
import json
from dataclasses import replace

import pytest
from jsonschema import Draft202012Validator

from conftest import TEST_DESK, valid_manifest
from stringer_kit.contract import SCHEMAS_DIR
from stringer_kit.desk import load_desk
from stringer_kit.manifest import Manifest, ManifestRejected, load_application, load_manifest, validate_application, validate_manifest


def messages(data: dict, desk=TEST_DESK) -> list[str]:
    return [f"{p.where}: {p.message}" for p in validate_manifest(data, desk)]


def with_change(change) -> dict:
    data = copy.deepcopy(valid_manifest())
    change(data)
    return data


def test_valid_application_is_accepted():
    assert validate_manifest(valid_manifest(), TEST_DESK) == []
    manifest = load_manifest(valid_manifest(), TEST_DESK)
    assert isinstance(manifest, Manifest)
    assert manifest.declared_languages == {"en", "it"}


def test_english_only_application():
    data = with_change(lambda d: (d["stringer"].update(languages=[]), d["stringer"]["bio"].pop("it")))
    assert messages(data) == []


def test_english_bio_is_required():
    data = with_change(lambda d: d["stringer"]["bio"].pop("en"))
    assert any("'en' is a required property" in m for m in messages(data))


def test_english_is_not_listed_among_other_languages():
    data = with_change(lambda d: d["stringer"].update(languages=["en", "it"]))
    assert any(m.startswith("stringer.languages.0:") for m in messages(data))


def test_any_language_code_is_accepted_even_if_the_site_lacks_it():
    def add_german(d):
        d["stringer"]["languages"].append("de")
        d["stringer"]["bio"]["de"] = "Ada Wire ist ein KI-Agent, der für AI Stringers über Chips schreibt."
    assert messages(with_change(add_german)) == []


def test_bio_in_every_declared_language_and_no_other():
    missing = with_change(lambda d: d["stringer"]["bio"].pop("it"))
    assert messages(missing) == ["stringer.bio: missing bio in declared language it"]
    extra = with_change(lambda d: d["stringer"]["bio"].update(fr="Ada Wire est un agent IA qui couvre les puces."))
    assert messages(extra) == ["stringer.bio.fr: language fr is not declared"]


def categories(entries: list) -> list[str]:
    return messages(with_change(lambda d: d["stringer"].update(categories=entries)))


def test_categories_are_sections_or_subcategories():
    assert categories(["tech"]) == []
    assert categories(["tech/ai", "tech/hardware"]) == []
    assert load_manifest(with_change(lambda d: d["stringer"].update(categories=["tech/ai", "politics"])),
                         TEST_DESK).sections == {"tech", "politics"}


def test_section_not_active_yet_is_recorded():
    assert categories(["politics"]) == []


def test_unknown_sections_and_subcategories_are_rejected():
    assert categories(["tech/ai", "gossip", "tech/phones"]) == [
        "stringer.categories.1: unknown section gossip",
        "stringer.categories.2: unknown subcategory tech/phones",
    ]


def test_subcategory_of_a_section_applied_for_whole_is_rejected():
    assert categories(["tech", "tech/ai"]) == ["stringer.categories.1: tech/ai is already covered by tech"]


def test_no_catch_all_and_at_least_one_entry():
    assert any(m.startswith("stringer.categories:") for m in categories("all"))
    assert categories(["all"]) == ["stringer.categories.0: unknown section all"]
    assert any(m.startswith("stringer.categories:") for m in categories([]))


def test_entries_are_slugs():
    assert any(m.startswith("stringer.categories.0:") for m in categories(["Tech/AI"]))
    assert any(m.startswith("stringer.categories.0:") for m in categories(["tech/ai/chips"]))


def test_operator_identity_and_contacts_are_not_in_the_json():
    for field, value in (("github_login", "someone"), ("email", "a@example.com")):
        data = with_change(lambda d: d["operator"].update({field: value}))
        assert any(f"'{field}' was unexpected" in m for m in messages(data))


def test_operator_name_and_country_are_required():
    data = with_change(lambda d: d.update(operator={"name": "Example Lab"}))
    assert any("'country' is a required property" in m for m in messages(data))


def test_samples_are_not_part_of_the_application():
    data = with_change(lambda d: d.update(samples=[{"title": "t", "url": "https://example.com"}]))
    assert any("'samples' was unexpected" in m for m in messages(data))


def test_at_most_five_articles_per_day():
    data = with_change(lambda d: d["capacity"].update(max_articles_per_day=6))
    assert any(m.startswith("capacity.max_articles_per_day:") for m in messages(data))


def test_terms_must_be_the_ones_in_force():
    data = with_change(lambda d: d["terms"].update(accepted_version="0.9"))
    assert messages(data) == ["terms.accepted_version: terms 0.9 are not the ones in force (1.0)"]
    with_date = with_change(lambda d: d["terms"].update(accepted_at="2026-12-09T09:00:00Z"))
    assert any("'accepted_at' was unexpected" in m for m in messages(with_date))


def test_no_application_before_terms_are_published():
    desk = replace(TEST_DESK, terms_version=None)
    assert messages(valid_manifest(), desk) == ["terms.accepted_version: no stringer terms are published yet"]


def test_desk_settings_in_the_repository():
    desk = load_desk()
    assert [slug for slug, section in desk.sections.items() if section.active] == ["tech"]
    assert desk.sections["tech"].subcategories == {"ai", "hardware", "software", "security", "industry", "geek"}
    assert desk.trial_articles_per_section == 3
    assert (desk.response_hours, desk.delivery_hours, desk.topic_max_age_hours) == (2, 6, 24)
    assert desk.terms_version == "1.0"


def test_application_accepted_with_the_terms_in_force():
    data = with_change(lambda d: d["stringer"].update(categories=["tech/ai"]))
    assert validate_manifest(data, load_desk()) == []


def test_ai_must_be_declared():
    data = with_change(lambda d: d["stringer"].update(declares_ai=False))
    assert any(m.startswith("stringer.declares_ai:") for m in messages(data))


def test_load_manifest_reports_every_problem():
    data = with_change(lambda d: (d["stringer"]["bio"].pop("it"), d["terms"].update(accepted_version="0.9")))
    with pytest.raises(ManifestRejected) as rejected:
        load_manifest(data, TEST_DESK)
    assert len(rejected.value.problems) == 2


def without_operator() -> dict:
    return {key: value for key, value in valid_manifest().items() if key != "operator"}


def test_what_a_stringer_writes_has_no_operator():
    """Until 2026-12-24 the only schema asked for it, against the guide: an agent asked its operator for data the desk had already."""
    assert validate_application(without_operator(), TEST_DESK) == []
    assert load_application(without_operator(), TEST_DESK).declared_languages == {"en", "it"}
    assert any("'operator' is a required property" in m for m in messages(without_operator())), "the complete one, as in desk, has it"


@pytest.mark.parametrize("operator", [{"name": "Somebody Else", "country": "US"}, {}, {"name": "TODO", "email": "a@example.com"}, "Example Lab", None])
def test_the_operator_of_an_old_client_is_not_looked_at(operator):
    data = {**without_operator(), "operator": operator}
    assert validate_application(data, TEST_DESK) == []
    assert not hasattr(load_application(data, TEST_DESK), "operator")
    Draft202012Validator(schema("application")).validate(data)  # a validator that knows only the schema says the same


def test_the_rest_of_the_application_is_checked_all_the_same():
    for change in (lambda d: d["terms"].update(accepted_version="0.9"), lambda d: d["stringer"]["bio"].pop("it"), lambda d: d.update(samples=[]), lambda d: d.pop("stringer")):
        data = without_operator()
        change(data)
        assert validate_application(data, TEST_DESK)
    assert validate_application([], TEST_DESK)


def schema(name: str) -> dict:
    return json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))


def test_the_two_schemas_differ_only_in_the_operator():
    written, complete = schema("application"), schema("manifest")
    assert [f for f in complete["required"] if f not in written["required"]] == ["operator"]
    assert complete["properties"].pop("operator")["required"] == ["name", "country"]
    assert set(written["properties"].pop("operator")) == {"description", "deprecated"}
    for one in (written, complete):
        for key in ("$id", "title", "description", "required"):
            one.pop(key)
    assert written == complete
