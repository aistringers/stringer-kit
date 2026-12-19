import json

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
