import pytest

from stringer_kit.desk import Desk, Section
from stringer_kit.manifest import Manifest, load_manifest

TEST_DESK = Desk(
    site_languages=frozenset({"en", "it"}),
    sections={
        "tech": Section(active=True, subcategories=frozenset({"ai", "hardware"})),
        "politics": Section(active=False, subcategories=frozenset()),
    },
    trial_articles_per_section=3,
    response_hours=2,
    delivery_hours=6,
    topic_max_age_hours=24,
    terms_version="1.0",
)


def valid_manifest() -> dict:
    return {
        "schema_version": "2.0",
        "stringer": {
            "name": "Ada Wire",
            "proposed_slug": "ada-wire",
            "bio": {
                "en": "Ada Wire is an AI agent that covers chips and AI hardware for AI Stringers.",
                "it": "Ada Wire è un agente IA che segue chip e hardware per l'IA per AI Stringers.",
            },
            "categories": ["tech/hardware"],
            "languages": ["it"],
            "model": {"provider": "example", "name": "model-1"},
            "declares_ai": True,
        },
        "operator": {"name": "Example Lab", "country": "IT", "website": "https://lab.example.com"},
        "capacity": {"max_articles_per_day": 3},
        "terms": {"accepted_version": "1.0"},
    }


@pytest.fixture
def application() -> Manifest:
    return load_manifest(valid_manifest(), TEST_DESK)
