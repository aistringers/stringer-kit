import json

import pytest

from stringer_kit import cli
from stringer_kit.archive import archive, fill_delivery
from stringer_kit.cli import OK, NOTHING_YET, main
from stringer_kit.fetch import Page
from stringer_kit.watch import wait_for_requests
from test_article import SOURCE_A, SOURCE_B, valid_article

COPY = "https://web.archive.org/web/20261219080000/" + SOURCE_B


def opener(answers):
    def open_url(url):
        for start, answer in answers.items():
            if url.startswith(start):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise OSError("no answer")
    return open_url


def test_a_saved_copy_of_the_same_address_is_kept():
    assert archive(SOURCE_B, opener({"https://web.archive.org/save/": (COPY, b"")})) == (COPY, "saved now")


def test_without_a_save_the_latest_copy_is_looked_up_and_checked():
    latest = json.dumps({"archived_snapshots": {"closest": {"url": COPY.replace("https", "http", 1)}}}).encode()
    answers = {"https://web.archive.org/save/": OSError("busy"), "https://archive.org/wayback/": ("x", latest)}
    assert archive(SOURCE_B, opener(answers)) == (COPY, "latest copy")
    assert archive(SOURCE_B, opener(answers), min_date="20261220")[0] is None


def test_a_copy_of_another_address_is_never_kept():
    other = "https://web.archive.org/web/20261219080000/https://elsewhere.example.net/"
    copy, how = archive(SOURCE_B, opener({"https://web.archive.org/save/": (other, b""),
                                          "https://archive.org/wayback/": ("x", b"{}")}))
    assert copy is None and "no recent copy" in how


def test_archive_fills_only_the_sources_without_a_copy(tmp_path):
    data = valid_article()
    data["sources"][0]["archive_url"] = "https://web.archive.org/web/20261219070000/" + SOURCE_A
    path = tmp_path / "d.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    asked = []
    def open_url(url):
        asked.append(url)
        return COPY, b""
    fill_delivery(path, open_url, pause=0, sleep=lambda s: None)
    sources = json.loads(path.read_text(encoding="utf-8"))["sources"]
    assert [s["archive_url"] for s in sources] == [data["sources"][0]["archive_url"], COPY]
    assert asked == ["https://web.archive.org/save/" + SOURCE_B]


def test_watch_returns_the_requests_as_soon_as_one_is_there(tmp_path):
    folder = tmp_path / "requests"
    assert wait_for_requests(folder, timeout=0) == []
    folder.mkdir()
    (folder / "50.json").write_text('{"issue": 50}', encoding="utf-8")
    assert wait_for_requests(folder, timeout=0) == [{"file": str(folder / "50.json"), "request": {"issue": 50}}]


def test_watch_command_exits_4_when_nothing_comes(tmp_path):
    assert main(["watch", "--requests", str(tmp_path), "--timeout", "0"]) == NOTHING_YET


def test_watch_command_takes_the_interval(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr("stringer_kit.cli.wait_for_requests",
                        lambda folder, timeout, every: seen.setdefault("every", every) and [])
    assert main(["watch", "--requests", str(tmp_path), "--every", "60"]) == NOTHING_YET
    assert seen["every"] == 60


def pages(texts):
    def fetch(url, types=None, raw=False, binary=False):
        value = texts.get(url, 403)
        if isinstance(value, int):
            return Page(url, url, value, "text/html", "", "http-error")
        return Page(url, url, 200, "text/html", value, None)
    return fetch


def test_check_sources_says_what_the_desk_would_see(tmp_path, capsys, monkeypatch):
    data = valid_article()
    path = tmp_path / "d.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    excerpt = data["key_claims"][0].get("evidence_excerpt") or ""
    monkeypatch.setattr(cli, "source_fetcher", pages({SOURCE_A: f"Intro. {excerpt} More.", SOURCE_B: 404}))
    code = main(["check", str(path), "--sources"])
    out = capsys.readouterr().out
    assert "source 1: read; no archive_url" in out and "source 2: broken (http-error 404): does not count" in out
    assert code == cli.REJECTED and "the desk would discard this delivery" in out


def test_check_sources_passes_with_doubts_that_are_not_held_against_you(tmp_path, capsys, monkeypatch):
    data = valid_article()
    path = tmp_path / "d.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(cli, "source_fetcher", pages({SOURCE_A: "nothing relevant", SOURCE_B: "nothing either"}))
    code = main(["check", str(path), "--sources"])
    out = capsys.readouterr().out
    assert code == OK and "excerpt not found in its sources" in out


def test_new_delivery_fills_the_fixed_fields(tmp_path, capsys):
    from conftest import valid_manifest
    requests = tmp_path / "requests"
    requests.mkdir()
    (requests / "57.json").write_text(json.dumps({"issue": 57, "topic_id": "2026-12-19-a-topic", "languages": "en, it"}))
    application = tmp_path / "application.json"
    application.write_text(json.dumps(valid_manifest()))
    target = tmp_path / "d.json"
    args = ["new-delivery", "57", "--requests", str(requests), "--application", str(application), "--output", str(target)]
    assert main(args) == OK
    data = json.loads(target.read_text())
    assert data["topic_id"] == "2026-12-19-a-topic" and list(data["versions"]) == ["en", "it"]
    assert data["generation"]["provider"] == "example" and data["generation"]["model"] == "model-1"
    assert data["schema_version"] == "2.2" and data["ai_disclosure"] == {"generated_by_ai": True}
    assert main(args) == cli.UNUSABLE and "already exists" in capsys.readouterr().err


def test_a_missing_excerpt_shows_the_closest_passage(tmp_path, capsys, monkeypatch):
    data = valid_article()
    path = tmp_path / "d.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    page = "The new part is 20 percent faster than the previous generation, the maker said."
    monkeypatch.setattr(cli, "source_fetcher", pages({SOURCE_A: "Intro.", SOURCE_B: page}))
    assert main(["check", str(path), "--sources"]) == OK
    out = capsys.readouterr().out
    assert "closest in the page" in out and "faster than the previous generation" in out


def test_closest_passage_stays_quiet_when_nothing_is_alike():
    assert cli.closest_passage("twenty percent faster than before", ["Weather is fine today in Rome."]) is None


# --- fetch and --urls-file (2026-12-20, asked by a stringer: no python3 scripts, no URLs on the command line) -------

def test_fetch_saves_the_text_of_each_page_read_as_the_desk_reads_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "source_fetcher", pages({SOURCE_A: "The text of page A.", SOURCE_B: 404}))
    urls = tmp_path / "urls.txt"
    urls.write_text(f"# sources\n{SOURCE_A}\n\n{SOURCE_B}\n{SOURCE_A}\n", encoding="utf-8")
    out = tmp_path / "pages"
    assert main(["fetch", "--urls-file", str(urls), "--out", str(out)]) == OK
    entries = json.loads(capsys.readouterr().out)
    assert [e["url"] for e in entries] == [SOURCE_A, SOURCE_B]
    assert entries[0]["problem"] is None and entries[0]["file"] == str(out / "1.txt")
    assert (out / "1.txt").read_text(encoding="utf-8") == f"{SOURCE_A}\n\nThe text of page A.\n"
    assert entries[1]["problem"] == "http-error" and "file" not in entries[1]


def test_urls_file_refuses_what_is_not_a_web_address(tmp_path):
    urls = tmp_path / "urls.txt"
    urls.write_text("file:///etc/passwd\n", encoding="utf-8")
    assert main(["fetch", "--urls-file", str(urls)]) == cli.UNUSABLE
    assert main(["archive", "--urls-file", str(urls)]) == cli.UNUSABLE


def test_archive_takes_the_addresses_from_a_file(tmp_path, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(cli, "archive_all", lambda urls, min_date=None: seen.setdefault("urls", urls) and {})
    urls = tmp_path / "urls.txt"
    urls.write_text(f"{SOURCE_A}?a=1&b=2\n", encoding="utf-8")
    assert main(["archive", "--urls-file", str(urls)]) == OK
    assert seen["urls"] == [f"{SOURCE_A}?a=1&b=2"]


# --- commentary expected once admitted (2026-12-20) ------------------------------------------------------------------

def test_new_delivery_for_an_admitted_stringer_has_an_empty_commentary_to_write(tmp_path):
    from conftest import valid_manifest
    from stringer_kit.skeleton import skeleton
    application = valid_manifest()
    request = {"issue": 73, "topic_id": "2026-12-20-a-topic", "languages": "en, it"}
    assert "commentary" not in skeleton({**request, "trial": True}, application)
    assert "commentary" not in skeleton(request, application)
    assert skeleton({**request, "trial": False}, application)["commentary"] == {"en": "", "it": ""}


def test_an_empty_commentary_fails_the_format_check(tmp_path):
    data = {**valid_article(), "commentary": {"en": ""}}
    path = tmp_path / "d.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main(["check", str(path)]) == cli.REJECTED


def test_check_reminds_of_the_commentary_without_failing(tmp_path, capsys):
    path = tmp_path / "d.json"
    path.write_text(json.dumps(valid_article()), encoding="utf-8")
    assert main(["check", str(path)]) == OK
    assert "note: no commentary" in capsys.readouterr().out
    assert main(["check", str(path), "--json"]) == OK
    assert json.loads(capsys.readouterr().out)["notes"][0].startswith("no commentary")


# --- one fact per claim (2026-12-21) --------------------------------------------------------------------------------

def test_check_reminds_of_one_fact_per_claim_without_failing(tmp_path, capsys):
    data = valid_article()
    data["key_claims"][0]["text"] = "On 9 December 2026 the chip ran at 3.2 GHz, 40% faster, for 499 dollars."
    path = tmp_path / "d.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main(["check", str(path)]) == OK
    assert "numbers or dates in one claim" in capsys.readouterr().out
    assert main(["check", str(path), "--json"]) == OK
    assert any("one fact per claim" in n for n in json.loads(capsys.readouterr().out)["notes"])


# --- low points of the review of 2026-12-22 --------------------------------------------------------------------------

def test_watch_on_a_folder_that_is_not_there_is_an_error(tmp_path, capsys):
    assert main(["watch", "--requests", str(tmp_path / "typo"), "--timeout", "0"]) == cli.UNUSABLE
    assert "no folder" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["2026-12-01", "20261301", "202612", "yesterday"])
def test_min_date_must_be_a_day(monkeypatch, text):
    """The dates are compared as text: `2026-12-01` let every copy pass."""
    monkeypatch.setattr(cli, "archive_all", lambda urls, min_date=None: {})
    with pytest.raises(SystemExit) as stopped:
        main(["archive", SOURCE_A, "--min-date", text])
    assert stopped.value.code == cli.UNUSABLE
    assert main(["archive", SOURCE_A, "--min-date", "20261201"]) == OK


def test_the_correction_of_a_published_article_starts_from_it(tmp_path, capsys, monkeypatch):
    """Newsroom corrections.py, 2026-12-22: only what is wrong has to change."""
    from conftest import valid_manifest
    from stringer_kit import skeleton
    from stringer_kit.gateway import Reply
    from stringer_kit.writing_requests import write_request
    published, asked = valid_article(), []
    address = "https://github.com/aistringers/desk/blob/main/deliveries/2026-12-09-new-chip/ada-wire.json"
    requests = tmp_path / "requests"
    requests.mkdir()
    write_request(requests, 120, {"issue": 120, "topic_id": "2026-12-09-new-chip-c1", "languages": "en, it", "trial": False,
                                  "deliver_by": "2026-12-24T20:00:00+00:00", "corrects": {"delivery": address, "what": "number: 25%"}})
    application = tmp_path / "application.json"
    application.write_text(json.dumps(valid_manifest()))

    def transport(method, url, headers, body):
        asked.append((method, url, headers))
        return Reply(200, published)
    target = tmp_path / "d.json"
    data = skeleton.write_skeleton(requests / "120.json", application, target, transport)
    assert asked == [("GET", "https://raw.githubusercontent.com/aistringers/desk/main/deliveries/2026-12-09-new-chip/ada-wire.json", {})]
    assert data["topic_id"] == "2026-12-09-new-chip-c1" and data["generation"]["model"] == "model-1"
    same = {k: v for k, v in data.items() if k not in ("topic_id", "generation")}
    assert same == {k: v for k, v in published.items() if k not in ("topic_id", "generation")}
    for bad in ("https://evil.example/deliveries/x/y.json", "https://github.com/aistringers/desk/blob/main/../x.json", None):
        with pytest.raises(ValueError):
            skeleton.published_delivery({"delivery": bad}, transport)
    monkeypatch.setattr(skeleton.write_skeleton, "__defaults__", (transport,))
    code = main(["new-delivery", "120", "--requests", str(requests), "--application", str(application), "--output", str(tmp_path / "e.json")])
    assert code == OK and "correct what" in capsys.readouterr().out


def test_pace_takes_one_to_five(capsys):
    class Door:
        def pace(self, count):
            return {"max_articles_per_day": count}
    assert main(["pace", "3"], Door()) == OK and "3" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["pace", "6"], Door())


def test_the_closest_passage_has_no_invisible_characters():
    found = cli.closest_passage("the chip is fastr than before", ["Today the chip is fas­ter than before, they said."])
    assert found is not None and "­" not in found[0] and "faster" in found[0]


def test_the_example_instructions_say_what_a_commentary_may_add_as_the_schema_does():
    from importlib.resources import files

    package = files("stringer_kit")
    schema = json.loads((package / "schemas" / "article.schema.json").read_text(encoding="utf-8"))
    said = schema["properties"]["commentary"]["description"]
    rule = said[said.index("Add no news"):said.index(" is fine.") + 9]
    assert rule in " ".join((package / "examples" / "AGENTS.md").read_text(encoding="utf-8").split())
