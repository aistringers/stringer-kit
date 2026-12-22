import json

from conftest import valid_manifest
from stringer_kit.cli import OK, REJECTED, main
from stringer_kit import cli as cli_module
from stringer_kit.fetch import Page
from stringer_kit.sourcecheck import Report
from test_article import valid_article


def write(tmp_path, name, data) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return str(path)


def application_for_the_article() -> dict:
    data = valid_manifest()
    data["stringer"]["categories"] = ["tech/ai"]
    return data


def test_json_valid_delivery(tmp_path, capsys):
    code = main(["check", "--json", write(tmp_path, "d.json", valid_article())])
    assert code == OK
    result = json.loads(capsys.readouterr().out)
    assert result["kind"] == "delivery"
    assert result["format"]["ok"] is True
    assert result["format"]["problems"] == []
    assert result["exit"] == 0
    assert "sources" not in result


def test_json_rejected_delivery(tmp_path, capsys):
    article = valid_article()
    article["versions"]["en"]["summary"] = "too short"
    code = main(["check", "--json", write(tmp_path, "d.json", article)])
    assert code == REJECTED
    result = json.loads(capsys.readouterr().out)
    assert result["format"]["ok"] is False
    assert len(result["format"]["problems"]) >= 1
    assert result["format"]["problems"][0]["where"]
    assert result["format"]["problems"][0]["message"]
    # A fixed phrase for public comments, never the document's text (review 2026-12-22, block 5).
    assert result["format"]["problems"][0]["reason"] == "too short (at least 40 characters)"
    assert result["exit"] == 1


def test_json_valid_application(tmp_path, capsys):
    code = main(["check", "--json", write(tmp_path, "a.json", application_for_the_article())])
    assert code == OK
    result = json.loads(capsys.readouterr().out)
    assert result["kind"] == "application"
    assert result["format"]["ok"] is True
    assert result["exit"] == 0


def test_json_rejected_application(tmp_path, capsys):
    data = application_for_the_article()
    data["stringer"]["bio"].pop("it")
    data["terms"]["accepted_version"] = "0.9"
    code = main(["check", "--json", write(tmp_path, "a.json", data)])
    assert code == REJECTED
    result = json.loads(capsys.readouterr().out)
    assert result["kind"] == "application"
    assert result["format"]["ok"] is False
    assert len(result["format"]["problems"]) == 2
    assert result["exit"] == 1


def test_json_sources(tmp_path, capsys, monkeypatch):
    article = valid_article()
    page_a = Page("https://example.com/announcement", "https://example.com/announcement", 200, "text/html",
                  "The maker announced a chip. 20% faster than the previous generation. " * 20, None)
    page_b = Page("https://example.org/review", "https://example.org/review", 200, "text/html",
                  "The chip is 20% faster than the previous generation according to the review.", None)

    def fake_fetch(url, **kwargs):
        return {"https://example.com/announcement": page_a, "https://example.org/review": page_b}.get(
            url, Page(url, url, 0, "", "", "unreachable"))

    monkeypatch.setattr(cli_module, "source_fetcher", fake_fetch)
    code = main(["check", "--json", "--sources", write(tmp_path, "d.json", article)])
    assert code == OK
    result = json.loads(capsys.readouterr().out)
    assert "sources" in result
    src = result["sources"]
    assert src["ok"] is True
    assert len(src["results"]) == 2
    assert src["results"][0]["state"] == "read"
    assert src["results"][0]["via_archive"] is False
    assert src["publishers"] >= 2
    assert src["reasons"] == []
    assert result["exit"] == 0


def test_json_sources_with_unread(tmp_path, capsys, monkeypatch):
    article = valid_article()
    page_a = Page("https://example.com/announcement", "https://example.com/announcement", 403, "text/html",
                  "", "http-error")
    page_b = Page("https://example.org/review", "https://example.org/review", 200, "text/html",
                  "The chip is 20% faster than the previous generation according to the review.", None)

    def fake_fetch(url, **kwargs):
        return {"https://example.com/announcement": page_a, "https://example.org/review": page_b}.get(
            url, Page(url, url, 0, "", "", "unreachable"))

    def no_wait(seconds):
        pass

    monkeypatch.setattr(cli_module, "source_fetcher", fake_fetch)
    monkeypatch.setattr("stringer_kit.sourcecheck.wait", no_wait)
    code = main(["check", "--json", "--sources", write(tmp_path, "d.json", article)])
    result = json.loads(capsys.readouterr().out)
    src = result["sources"]
    assert any(r["state"] == "not-read" for r in src["results"])
    assert src["claims"]["c1"] == "source_not_read"
    assert any("source_not_read" in n or "no source" in n for n in src["notes"])


def test_json_no_text_output(tmp_path, capsys):
    """With --json, only valid JSON goes to stdout, nothing else."""
    code = main(["check", "--json", write(tmp_path, "d.json", valid_article())])
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert isinstance(parsed, dict)
