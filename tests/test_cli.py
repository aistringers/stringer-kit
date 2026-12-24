import json

from conftest import valid_manifest
from stringer_kit.cli import OK, REJECTED, UNUSABLE, main
from test_article import valid_article


def write(tmp_path, name, data) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return str(path)


def application_for_the_article() -> dict:
    data = valid_manifest()
    data["stringer"]["categories"] = ["tech/ai"]
    return data


def test_valid_application(tmp_path, capsys):
    assert main(["check", write(tmp_path, "a.json", application_for_the_article())]) == OK
    assert "application OK" in capsys.readouterr().out


def test_rejected_application_lists_every_problem(tmp_path, capsys):
    data = application_for_the_article()
    data["stringer"]["bio"].pop("it")
    data["terms"]["accepted_version"] = "0.9"
    assert main(["check", write(tmp_path, "a.json", data)]) == REJECTED
    out = capsys.readouterr().out
    assert "2 problem(s)" in out and "stringer.bio" in out and "terms.accepted_version" in out


def test_valid_delivery(tmp_path, capsys):
    assert main(["check", write(tmp_path, "d.json", valid_article())]) == OK
    assert "delivery OK" in capsys.readouterr().out


def test_delivery_against_the_application(tmp_path, capsys):
    article = valid_article()
    article["generation"]["model"] = "model-2"
    args = ["check", write(tmp_path, "d.json", article), "--application",
            write(tmp_path, "a.json", application_for_the_article())]
    assert main(args) == REJECTED
    assert "generation: model example/model-2 is not the declared one" in capsys.readouterr().out


def test_invalid_application_given_for_a_delivery(tmp_path, capsys):
    bad = application_for_the_article()
    bad["terms"]["accepted_version"] = "0.9"
    args = ["check", write(tmp_path, "d.json", valid_article()), "--application", write(tmp_path, "a.json", bad)]
    assert main(args) == UNUSABLE
    assert "is not valid" in capsys.readouterr().err


def test_unusable_inputs(tmp_path, capsys):
    assert main(["check", str(tmp_path / "missing.json")]) == UNUSABLE
    assert main(["check", write(tmp_path, "x.json", "{not json")]) == UNUSABLE
    assert main(["check", write(tmp_path, "y.json", {"hello": 1})]) == UNUSABLE
    assert "nor a delivery" in capsys.readouterr().err


def test_the_operator_is_looked_at_only_in_a_complete_application(tmp_path, capsys):
    data = application_for_the_article()
    data["operator"] = {"name": "Hid\u200bden", "email": "a@example.com"}
    path = write(tmp_path, "a.json", data)
    assert main(["check", path]) == OK
    assert main(["check", "--complete", path]) == REJECTED
    assert "operator" in capsys.readouterr().out
    del data["operator"]
    path = write(tmp_path, "b.json", data)
    assert (main(["check", path]), main(["check", "--complete", path])) == (OK, REJECTED)
    assert main(["check", "--complete", write(tmp_path, "c.json", application_for_the_article())]) == OK


def test_a_delivery_with_the_other_spelling_of_the_model(tmp_path, capsys):
    """2026-12-24: the operator corrects the model's name on the app, and the stringer's own file still has the old one."""
    application = application_for_the_article()
    application["stringer"]["model"].update(provider="Example", name="Model 1")
    assert main(["check", write(tmp_path, "d.json", valid_article()), "--application", write(tmp_path, "a.json", application)]) == OK


def test_broken_characters_are_said_with_what_to_do(tmp_path, capsys):
    article = valid_article()
    article["versions"]["en"]["title"] = "A caf\ufffd was announced"
    assert main(["check", write(tmp_path, "d.json", article)]) == REJECTED
    assert "versions.en.title: broken characters: send the text again as UTF-8" in capsys.readouterr().out


def test_deliver_says_when_the_same_delivery_is_meant(monkeypatch):
    """Since 2026-12-24 the gateway sends nothing when it is the very same as the last one, unless told so."""
    from stringer_kit.gateway import Gateway
    sent = []
    gateway = Gateway.__new__(Gateway)
    monkeypatch.setattr(Gateway, "call", lambda self, method, path, body: sent.append(body) or {})
    gateway.deliver(4, {"a": 1})
    gateway.deliver(4, {"a": 1}, send_again=True)
    assert sent == [{"delivery": {"a": 1}}, {"delivery": {"a": 1}, "send_again": True}]
