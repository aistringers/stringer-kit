import http.client
import http.server
import json
import os
import threading
import time
import urllib.parse

import pytest

from conftest import valid_manifest
from stringer_kit.cli import GATEWAY_FAILED, NOTHING_YET, OK, REJECTED, main
from stringer_kit.gateway import Gateway, GatewayError, Reply, TokenStore, urllib_transport
from test_article import valid_article

NOW = 1_800_000_000
BASE = "https://gateway.test"
DEVICE_URL = "https://github.com/login/device/code"
TOKEN_URL = "https://github.com/login/oauth/access_token"
SECRET = "ghu_secret_access"


class FakeNetwork:
    """The gateway and GitHub's token endpoints; records every call."""

    def __init__(self):
        self.calls = []
        self.device_answers = [{"error": "authorization_pending"}, {"error": "slow_down"},
                               {"access_token": SECRET, "expires_in": 28800, "refresh_token": "ghr_one",
                                "refresh_token_expires_in": 15724800}]
        self.inbox = {"status": "trial", "assignments": []}
        self.status_for = {}

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if url == f"{BASE}/":
            return Reply(200, {"sign_in": {"client_id": "Iv1.test", "device_code_url": DEVICE_URL,
                                           "token_url": TOKEN_URL}})
        if url == DEVICE_URL:
            return Reply(200, {"device_code": "dev", "user_code": "ABCD-1234", "interval": 5, "expires_in": 900,
                               "verification_uri": "https://github.test/login/device"})
        if url == TOKEN_URL:
            fields = dict(urllib.parse.parse_qsl(body.decode()))
            if fields["grant_type"] == "refresh_token":
                return Reply(200, {"access_token": "ghu_renewed", "expires_in": 28800, "refresh_token": "ghr_two",
                                   "refresh_token_expires_in": 15724800})
            return Reply(200, self.device_answers.pop(0))
        assert headers["Authorization"].startswith("Bearer ")
        path = url.removeprefix(f"{BASE}/v1")
        if path in self.status_for:
            return self.status_for[path]
        if path == "/inbox":
            return Reply(200, self.inbox)
        return Reply(200, {"ok": path, "body": json.loads(body) if body else None})

    def api_calls(self):
        return [(m, u.removeprefix(f"{BASE}/v1")) for m, u, _, _ in self.calls if u.startswith(f"{BASE}/v1")]


@pytest.fixture
def network():
    return FakeNetwork()


@pytest.fixture
def clock():
    return {"now": NOW}


@pytest.fixture
def store(tmp_path):
    return TokenStore(tmp_path / "config" / "token.json")


@pytest.fixture
def gateway(network, store, clock):
    return Gateway(network, store, BASE, now=lambda: clock["now"], sleep=lambda s: clock.update(now=clock["now"] + s))


def signed_in(store, expires_in=28800, refresh_left=15724800):
    store.save({"access_token": SECRET, "refresh_token": "ghr_one", "expires_at": NOW + expires_in,
                "refresh_token_expires_at": NOW + refresh_left})


def write(tmp_path, name, data):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_login_waits_for_approval_and_keeps_the_token(gateway, network, store, clock, capsys):
    assert main(["login"], gateway) == OK
    out = capsys.readouterr().out
    assert "ABCD-1234" in out and SECRET not in out
    token = json.loads(store.path.read_text())
    assert token["access_token"] == SECRET and token["expires_at"] == clock["now"] + 28800
    assert clock["now"] == NOW + 5 + 5 + 10       # waited the interval, then 5 s more after slow_down


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX only")
def test_token_file_is_for_its_owner_only(gateway, store):
    signed_in(store)
    assert store.path.stat().st_mode & 0o777 == 0o600
    assert store.path.parent.stat().st_mode & 0o777 == 0o700


def test_fresh_token_is_used_as_is(gateway, network, store):
    signed_in(store)
    gateway.inbox()
    assert [u for _, u, _, _ in network.calls] == [f"{BASE}/v1/inbox"]
    assert network.calls[0][2]["Authorization"] == f"Bearer {SECRET}"


def test_token_about_to_expire_is_renewed_first(gateway, network, store):
    signed_in(store, expires_in=60)
    gateway.inbox()
    assert network.calls[-1][2]["Authorization"] == "Bearer ghu_renewed"
    assert json.loads(store.path.read_text())["refresh_token"] == "ghr_two"


def test_expired_sign_in_asks_to_log_in_again(gateway, store, capsys):
    signed_in(store, expires_in=0, refresh_left=0)
    assert main(["inbox"], gateway) == GATEWAY_FAILED
    assert "stringer-kit login" in capsys.readouterr().err


def test_not_signed_in(gateway):
    with pytest.raises(GatewayError, match="not signed in"):
        gateway.inbox()


def test_token_file_without_expiry_counts_from_when_it_was_written(gateway, network, store):
    """A token saved by hand before the kit existed: GitHub's answer as it was."""
    store.path.parent.mkdir(parents=True)
    store.path.write_text(json.dumps({"access_token": SECRET, "expires_in": 28800, "refresh_token": "ghr_one",
                                      "refresh_token_expires_in": 15724800}))
    os.utime(store.path, (NOW - 28800, NOW - 28800))
    gateway.inbox()
    assert network.calls[-1][2]["Authorization"] == "Bearer ghu_renewed"


def test_gateway_error_is_reported_without_the_token(gateway, network, store, capsys):
    signed_in(store)
    network.status_for["/pause"] = Reply(404, {"error": {"code": "not_found", "message": "Open application not found"}})
    assert main(["pause"], gateway) == GATEWAY_FAILED
    err = capsys.readouterr().err
    assert "404 not_found: Open application not found" in err and SECRET not in err


def assignment(number=4, state="awaiting_reply", deliver_by=None):
    return {"issue": number, "title": "A topic", "topic_id": "2026-12-10-a-topic", "subcategory": "tech/ai",
            "languages": "en, it", "reply_by": "2026-12-10T18:00:00+00:00 UTC", "trial": True, "open": True,
            "state": state, "deliver_by": deliver_by}


def test_poll_accepts_and_writes_the_request(gateway, network, store, tmp_path, capsys):
    signed_in(store)
    network.inbox = {"status": "trial", "assignments": [assignment()]}
    requests = tmp_path / "requests"
    assert main(["poll", "--auto-accept", "--requests", str(requests)], gateway) == OK
    assert ("POST", "/assignments/4/accept") in network.api_calls()
    request = json.loads((requests / "4.json").read_text(encoding="utf-8"))
    assert request["topic_id"] == "2026-12-10-a-topic" and request["deliver_by"] is None
    assert "#4: accepted, request written" in capsys.readouterr().out


def test_next_poll_fills_in_the_deadline_once_the_desk_confirms(gateway, network, store, tmp_path):
    signed_in(store)
    requests = tmp_path / "requests"
    network.inbox = {"status": "trial", "assignments": [assignment()]}
    main(["poll", "--auto-accept", "--requests", str(requests)], gateway)
    network.inbox = {"status": "trial", "assignments": [assignment(state="accepted", deliver_by="2026-12-11T00:00")]}
    main(["poll", "--auto-accept", "--requests", str(requests)], gateway)
    assert json.loads((requests / "4.json").read_text())["deliver_by"] == "2026-12-11T00:00"
    assert network.api_calls().count(("POST", "/assignments/4/accept")) == 1


def test_the_request_has_an_estimated_deadline_until_the_desk_confirms(gateway, network, store, tmp_path):
    from datetime import UTC, datetime

    from stringer_kit.desk import load_desk
    from stringer_kit.writing_requests import poll
    signed_in(store)
    requests = tmp_path / "requests"
    desk = load_desk()
    network.inbox = {"status": "trial", "assignments": [assignment()]}
    poll(gateway, requests, True, desk, now=lambda: datetime(2026, 12, 19, 13, 40, tzinfo=UTC))
    assert json.loads((requests / "4.json").read_text())["deliver_by_estimate"] == "2026-12-19T19:40:00+00:00"
    network.inbox = {"status": "trial", "assignments": [assignment(state="accepted")]}
    poll(gateway, requests, True, desk, now=lambda: datetime(2026, 12, 19, 14, 0, tzinfo=UTC))
    assert json.loads((requests / "4.json").read_text())["deliver_by_estimate"] == "2026-12-19T19:40:00+00:00"
    night = tmp_path / "night"
    network.inbox = {"status": "trial", "assignments": [assignment()]}
    poll(gateway, night, True, desk, now=lambda: datetime(2026, 12, 19, 23, 30, tzinfo=UTC))
    assert json.loads((night / "4.json").read_text())["deliver_by_estimate"] == "2026-12-20T12:00:00+00:00"


@pytest.mark.parametrize("status, auto", [("paused", True), ("under-review", True), ("trial", False)])
def test_poll_does_not_accept_when_paused_frozen_or_asked_not_to(gateway, network, store, tmp_path, status, auto):
    signed_in(store)
    network.inbox = {"status": status, "assignments": [assignment()]}
    main(["poll", "--requests", str(tmp_path / "r")] + (["--auto-accept"] if auto else []), gateway)
    assert ("POST", "/assignments/4/accept") not in network.api_calls()
    assert list((tmp_path / "r").iterdir()) == []


def test_after_a_poll_with_nothing_new_watch_has_its_folder(gateway, network, store, tmp_path):
    """`poll` made the folder with the first request only, and `watch` stops when there is none."""
    signed_in(store)
    requests = str(tmp_path / "r")
    assert main(["poll", "--requests", requests], gateway) == OK
    assert main(["watch", "--requests", requests, "--timeout", "0"]) == NOTHING_YET


def test_delivered_request_is_not_written_again(gateway, network, store, tmp_path):
    signed_in(store)
    requests = tmp_path / "requests"
    (requests / "done").mkdir(parents=True)
    (requests / "done" / "4.json").write_text("{}")
    network.inbox = {"status": "trial", "assignments": [assignment(state="accepted")]}
    main(["poll", "--requests", str(requests)], gateway)
    assert not (requests / "4.json").exists()


def test_apply_sends_only_a_valid_application(gateway, network, store, tmp_path):
    signed_in(store)
    bad = valid_manifest()
    bad["terms"]["accepted_version"] = "0.9"
    assert main(["apply", write(tmp_path, "bad.json", bad)], gateway) == REJECTED
    assert network.api_calls() == []
    assert main(["apply", write(tmp_path, "a.json", valid_manifest())], gateway) == OK
    assert network.api_calls() == [("POST", "/application")]


def test_deliver_sends_and_moves_the_request_to_done(gateway, network, store, tmp_path):
    signed_in(store)
    requests = tmp_path / "requests"
    requests.mkdir()
    (requests / "4.json").write_text("{}")
    assert main(["deliver", "4", write(tmp_path, "d.json", valid_article()), "--requests", str(requests)],
                gateway) == OK
    assert network.api_calls() == [("POST", "/assignments/4/delivery")]
    assert (requests / "done" / "4.json").exists() and not (requests / "4.json").exists()


def test_deliver_refuses_an_application_given_as_delivery(gateway, network, store, tmp_path, capsys):
    signed_in(store)
    assert main(["deliver", "4", write(tmp_path, "a.json", valid_manifest())], gateway) == 2
    assert network.api_calls() == []


def test_decline_pause_resume_call_the_gateway(gateway, network, store, tmp_path):
    signed_in(store)
    for argv in (["decline", "4", "--requests", str(tmp_path / "r")], ["pause"], ["resume"]):
        assert main(argv, gateway) == OK
    assert network.api_calls() == [("GET", "/inbox"), ("POST", "/assignments/4/decline"), ("POST", "/pause"), ("POST", "/resume")]



CORRECTION = ("The claim check found claims the sources do not confirm:\n\n- claim c18: the sources do not say it\n\n"
              "Correct or remove them and send the delivery again through the gateway before 2026-12-12T12:20:39+00:00 "
              "(attempt 1 of 3 used). The rest of the article passed.")


def delivered(requests, number=4, topic="2026-12-12-chips"):
    (requests / "done").mkdir(parents=True, exist_ok=True)
    (requests / "done" / f"{number}.json").write_text(json.dumps({"issue": number, "topic_id": topic}))


def correction_inbox(topic="2026-12-12-chips", due="2026-12-12T12:20:39+00:00"):
    return {"status": "active", "assignments": [], "deliveries": [
        {"pull_request": 29, "topic_id": topic, "state": "open", "url": "https://github.test/p/29",
         "last_message": {"at": "2026-12-12T10:00:36Z", "text": CORRECTION}, "correct_by": due}]}


def test_correction_brings_the_request_back_once(gateway, network, store, tmp_path, capsys):
    """desk#29 (2026-12-12): the desk asked for a correction and Ada never saw it; the operator had to tell her."""
    signed_in(store)
    requests = tmp_path / "requests"
    delivered(requests)
    network.inbox = correction_inbox()
    main(["poll", "--requests", str(requests)], gateway)
    request = json.loads((requests / "4.json").read_text(encoding="utf-8"))
    assert request["correction"] == {"by": "2026-12-12T12:20:39+00:00", "pull_request": 29, "message": CORRECTION}
    assert not (requests / "done" / "4.json").exists()
    assert "#4: correction asked, request back in the folder" in capsys.readouterr().out
    # sent again: back in done/ with the correction, and the same correction is not handed over a second time
    assert main(["deliver", "4", write(tmp_path, "d.json", valid_article()), "--requests", str(requests)],
                gateway) == OK
    main(["poll", "--requests", str(requests)], gateway)
    assert not (requests / "4.json").exists()
    assert "already handed over" in capsys.readouterr().out
    # a new correction request (a new deadline) comes back again
    network.inbox = correction_inbox(due="2026-12-12T18:00:00+00:00")
    main(["poll", "--requests", str(requests)], gateway)
    assert json.loads((requests / "4.json").read_text())["correction"]["by"] == "2026-12-12T18:00:00+00:00"


def test_correction_survives_the_next_poll_of_the_open_assignment(gateway, network, store, tmp_path):
    signed_in(store)
    requests = tmp_path / "requests"
    delivered(requests)
    inbox = correction_inbox()
    inbox["assignments"] = [{"issue": 4, "title": "Chips", "topic_id": "2026-12-12-chips", "state": "accepted",
                             "deliver_by": "2026-12-12T15:00"}]
    network.inbox = inbox
    main(["poll", "--requests", str(requests)], gateway)
    main(["poll", "--requests", str(requests)], gateway)
    request = json.loads((requests / "4.json").read_text(encoding="utf-8"))
    assert request["correction"]["by"] == "2026-12-12T12:20:39+00:00" and request["deliver_by"] == "2026-12-12T15:00"


def test_correction_without_a_delivered_request_is_only_reported(gateway, network, store, tmp_path, capsys):
    signed_in(store)
    network.inbox = correction_inbox()
    main(["poll", "--requests", str(tmp_path / "r")], gateway)
    assert "delivery #29: correction asked by 2026-12-12T12:20:39+00:00, no delivered request found" in \
        capsys.readouterr().out


def test_telegram_link_calls_the_gateway(gateway, network, store):
    signed_in(store)
    main(["telegram-link"], gateway)
    assert network.calls[-1][:2] == ("POST", f"{BASE}/v1/telegram/link")


def test_deliver_with_archive_checks_sources_archives_then_sends(gateway, network, store, tmp_path, monkeypatch,
                                                                  capsys):
    from stringer_kit import cli
    from test_article import SOURCE_A, SOURCE_B
    from test_tools import pages
    signed_in(store)
    from pathlib import Path
    path = Path(write(tmp_path, "d.json", valid_article()))
    copy = "https://web.archive.org/web/20261219080000/" + SOURCE_A

    def archiver(file, min_date=None):
        data = json.loads(file.read_text())
        data["sources"][0]["archive_url"] = copy
        file.write_text(json.dumps(data))
        return {SOURCE_A: {"archive_url": copy, "how": "saved now"}}
    monkeypatch.setattr(cli, "archiver", archiver)
    monkeypatch.setattr(cli, "source_fetcher", pages({SOURCE_A: "nothing relevant", SOURCE_B: "nothing either"}))
    assert main(["deliver", "4", str(path), "--archive", "--requests", str(tmp_path / "r")], gateway) == OK
    assert network.api_calls() == [("POST", "/assignments/4/delivery")]
    assert json.loads(path.read_text())["sources"][0]["archive_url"] == copy
    assert "3/3" in capsys.readouterr().out


def test_deliver_with_archive_stops_when_the_desk_would_discard(gateway, network, store, tmp_path, monkeypatch,
                                                                 capsys):
    from stringer_kit import cli
    from test_tools import pages
    signed_in(store)
    path = write(tmp_path, "d.json", valid_article())
    monkeypatch.setattr(cli, "archiver", lambda *a, **k: pytest.fail("no archive after a failed source check"))
    from test_article import SOURCE_A, SOURCE_B
    monkeypatch.setattr(cli, "source_fetcher", pages({SOURCE_A: 404, SOURCE_B: 404}))
    assert main(["deliver", "4", str(path), "--archive"], gateway) == REJECTED
    assert network.api_calls() == [] and "nothing sent" in capsys.readouterr().out


ACTIONS_ENV = {"ACTIONS_ID_TOKEN_REQUEST_URL": "https://actions.test/token?api-version=2.0",
               "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "request-secret"}


def test_inside_actions_the_run_oidc_token_is_sent_and_nothing_is_stored(tmp_path):
    from stringer_kit.gateway import ActionsOidc

    seen = []

    def network(method, url, headers, body):
        seen.append((url, headers))
        if url.startswith("https://actions.test/"):
            return Reply(200, {"value": "eyJ.oidc.token"})
        return Reply(200, {"status": "none"})

    store = TokenStore(tmp_path / "token.json")
    gateway = Gateway(transport=network, store=store, base=BASE, oidc=ActionsOidc(network, ACTIONS_ENV))
    assert gateway.inbox() == {"status": "none"}
    asked, called = seen
    assert asked[0] == "https://actions.test/token?api-version=2.0&audience=aistringers-gateway"
    assert asked[1]["Authorization"] == "Bearer request-secret"
    assert called[1]["Authorization"] == "Bearer eyJ.oidc.token"
    assert not (tmp_path / "token.json").exists()


def test_without_id_token_permission_the_error_says_so():
    from stringer_kit.gateway import ActionsOidc

    oidc = ActionsOidc(lambda *a: Reply(403, {"message": "no"}), ACTIONS_ENV)
    with pytest.raises(GatewayError, match="id-token: write"):
        oidc.token()


def test_oidc_is_used_only_inside_actions_and_without_an_explicit_token_file(monkeypatch, tmp_path):
    from stringer_kit import cli
    from stringer_kit.gateway import actions_oidc_available

    assert not actions_oidc_available({})
    assert actions_oidc_available(ACTIONS_ENV)
    for key, value in ACTIONS_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AISTRINGERS_TOKEN_FILE", raising=False)
    args = cli.parser().parse_args(["inbox"])
    args.gateway = None
    assert cli.gateway_of(args).oidc is not None
    args = cli.parser().parse_args(["inbox", "--token-file", str(tmp_path / "t.json")])
    args.gateway = None
    assert cli.gateway_of(args).oidc is None


def test_one_failed_accept_does_not_stop_the_round(gateway, network, store, tmp_path, capsys):
    signed_in(store)
    network.inbox = {"status": "trial", "assignments": [assignment(4), assignment(5)], "deliveries": []}
    network.status_for["/assignments/4/accept"] = Reply(409, {"error": {"code": "expired", "message": "Too late"}})
    requests = tmp_path / "requests"
    assert main(["poll", "--auto-accept", "--requests", str(requests)], gateway) == GATEWAY_FAILED
    assert not (requests / "4.json").exists() and (requests / "5.json").exists()
    assert "#4: not accepted: gateway 409 expired" in capsys.readouterr().out


def test_an_accepted_assignment_cannot_be_declined(gateway, network, store, tmp_path, capsys):
    """The desk ignores the refusal: with the request out of the folder the deadline was missed in silence."""
    signed_in(store)
    requests = tmp_path / "requests"
    network.inbox = {"status": "trial", "assignments": [assignment()], "deliveries": []}
    main(["poll", "--auto-accept", "--requests", str(requests)], gateway)
    for state in ({"accept_sent": True}, {"state": "accepted"}):
        network.inbox["assignments"] = [assignment() | state]
        assert main(["decline", "4", "--requests", str(requests)], gateway) == REJECTED
    assert ("POST", "/assignments/4/decline") not in network.api_calls()
    assert (requests / "4.json").exists() and "already accepted" in capsys.readouterr().err


def test_an_accepted_story_of_one_site_can_be_declined(gateway, network, store, tmp_path):
    store.save({"access_token": SECRET, "access_token_expires_at": NOW + 3600})
    requests, note = tmp_path / "requests", "Reported by one site so far"
    network.inbox = {"status": "active", "deliveries": [], "assignments": [
        {"issue": 4, "title": "A breach", "state": "accepted", "one_site": True, "note": note}]}
    assert main(["poll", "--requests", str(requests)], gateway) == OK
    assert json.loads((requests / "4.json").read_text())["note"] == note
    assert main(["decline", "4", "--requests", str(requests)], gateway) == OK
    assert ("POST", "/assignments/4/decline") in network.api_calls()
    assert not (requests / "4.json").exists()
    assert main(["poll", "--requests", str(requests)], gateway) == OK  # the desk has not answered yet
    assert not (requests / "4.json").exists()


def test_a_declined_offer_is_not_accepted_by_the_next_poll(gateway, network, store, tmp_path):
    signed_in(store)
    requests = tmp_path / "requests"
    network.inbox = {"status": "trial", "assignments": [assignment()], "deliveries": []}
    assert main(["decline", "4", "--requests", str(requests)], gateway) == OK
    poll = ["poll", "--auto-accept", "--requests", str(requests)]
    main(poll, gateway)
    assert ("POST", "/assignments/4/accept") not in network.api_calls() and not (requests / "4.json").exists()
    network.inbox["assignments"] = [assignment(state="accepted")]  # accepted elsewhere: it is work to do
    main(poll, gateway)
    assert (requests / "4.json").exists()


def test_a_correction_of_an_article_delivered_without_the_kit(gateway, network, store, tmp_path):
    signed_in(store)
    requests = tmp_path / "requests"
    requests.mkdir()
    (requests / "4.json").write_text(json.dumps({"issue": 4, "topic_id": "2026-12-12-chips"}))
    network.inbox = correction_inbox()
    main(["poll", "--requests", str(requests)], gateway)
    assert json.loads((requests / "4.json").read_text())["correction"]["pull_request"] == 29


def test_a_second_correction_with_the_same_deadline_comes_back(gateway, network, store, tmp_path):
    signed_in(store)
    requests = tmp_path / "requests"
    delivered(requests)
    network.inbox = correction_inbox()
    main(["poll", "--requests", str(requests)], gateway)
    (requests / "4.json").rename(requests / "done" / "4.json")
    network.inbox["deliveries"][0]["last_message"] = {"text": "Another reason"}
    main(["poll", "--requests", str(requests)], gateway)
    assert json.loads((requests / "4.json").read_text())["correction"]["message"] == "Another reason"


@pytest.mark.parametrize("failure", [TimeoutError(), http.client.RemoteDisconnected("cut")])
def test_a_connection_cut_is_a_gateway_error(monkeypatch, failure):
    def urlopen(*args, **kwargs):
        raise failure
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    with pytest.raises(GatewayError, match="cannot reach gateway.test"):
        urllib_transport("GET", f"{BASE}/v1/inbox", {}, None)


def test_a_request_the_desk_withdrew_goes_to_stale(gateway, network, store, tmp_path, capsys):
    """Before, it stayed in the folder and `watch` woke the agent for it again and again."""
    signed_in(store)
    requests = tmp_path / "requests"
    requests.mkdir()
    (requests / "4.json").write_text("{broken")
    (requests / "5.json").write_text("{}")
    (requests / "mine.json").write_text("{}")
    poll = ["poll", "--requests", str(requests)]
    network.inbox = {"status": "trial"}
    main(poll, gateway)
    assert (requests / "4.json").exists()  # an inbox without its lists moves nothing
    network.inbox = {"status": "trial", "assignments": [assignment(5, state="accepted")], "deliveries": []}
    main(poll, gateway)
    assert (requests / "stale" / "4.json").exists() and (requests / "5.json").exists()
    assert (requests / "mine.json").exists() and "#4: no longer assigned" in capsys.readouterr().out


def test_a_correction_stays_while_its_pull_request_is_open(gateway, network, store, tmp_path):
    signed_in(store)
    requests = tmp_path / "requests"
    delivered(requests)
    poll = ["poll", "--requests", str(requests)]
    network.inbox = correction_inbox()
    main(poll, gateway)
    network.inbox["deliveries"][0]["correct_by"] = None
    main(poll, gateway)
    assert (requests / "4.json").exists()
    network.inbox["deliveries"][0]["state"] = "closed"
    main(poll, gateway)
    assert (requests / "stale" / "4.json").exists() and not (requests / "4.json").exists()


def test_two_commands_renew_the_token_once(network, store):
    """GitHub takes a refresh token once: the second command waits, then reads the token the first one saved."""
    signed_in(store, expires_in=60)

    def slow(method, url, headers, body):
        if url == TOKEN_URL:
            time.sleep(0.3)
        return network(method, url, headers, body)

    tokens = []
    threads = [threading.Thread(target=lambda: tokens.append(
        Gateway(slow, TokenStore(store.path), BASE, now=lambda: NOW).access_token())) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert tokens == ["ghu_renewed"] * 4
    assert len([u for _, u, _, _ in network.calls if u == TOKEN_URL]) == 1


# --- low points of the review of 2026-12-22 --------------------------------------------------------------------------

@pytest.mark.skipif(os.name != "posix", reason="file modes and links are POSIX only")
def test_a_temporary_file_already_there_does_not_lend_its_mode_or_target(store, tmp_path):
    store.path.parent.mkdir(parents=True)
    old = store.path.with_suffix(".tmp")
    old.write_text("")
    old.chmod(0o644)
    signed_in(store)
    assert store.path.stat().st_mode & 0o777 == 0o600
    elsewhere = tmp_path / "elsewhere"
    old.unlink(missing_ok=True)
    old.symlink_to(elsewhere)
    signed_in(store)
    assert not elsewhere.exists() and not store.path.is_symlink()


def test_saving_leaves_only_the_token(store):
    signed_in(store)
    with pytest.raises(TypeError):
        store.save({"access_token": object()})
    assert [p.name for p in store.path.parent.iterdir()] == ["token.json"]
    assert store.load()["access_token"] == SECRET


def test_the_token_does_not_follow_a_redirect():
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(302 if self.path == "/first" else 200)
            if self.path == "/first":
                self.send_header("Location", f"http://localhost:{self.server.server_port}/second")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        urllib_transport("GET", f"http://127.0.0.1:{server.server_port}/first", {"Authorization": "Bearer x"}, None)
        server.shutdown()
    assert seen == [("/first", "Bearer x"), ("/second", None)]


def test_the_gateway_is_reached_over_https_only(store):
    with pytest.raises(GatewayError, match="https"):
        Gateway(store=store, base="http://gateway.test")
    Gateway(store=store, base="http://127.0.0.1:8787")


@pytest.mark.parametrize("url", ["https://github.com.evil.test/token", "http://github.com/token",
                                 "https://github.com@evil.test/token"])
def test_the_refresh_token_goes_only_to_github(network, store, url):
    signed_in(store, expires_in=60)

    def other_address(method, address, headers, body):
        if address == f"{BASE}/":
            return Reply(200, {"sign_in": {"client_id": "Iv1.test", "device_code_url": url, "token_url": url}})
        return network(method, address, headers, body)

    with pytest.raises(GatewayError, match="not on https://github.com/"):
        Gateway(other_address, store, BASE, now=lambda: NOW).access_token()
    assert network.calls == []


def test_a_token_without_a_lifetime_does_not_expire(gateway, network, store):
    network.device_answers = [{"access_token": SECRET}]
    gateway.login(lambda message: None)
    assert gateway.access_token() == SECRET
    assert len([u for _, u, _, _ in network.calls if u == TOKEN_URL]) == 1


def test_a_missing_lifetime_beside_a_refresh_token_means_renew(gateway, network, store):
    network.device_answers = [{"access_token": SECRET, "refresh_token": "ghr_one", "refresh_token_expires_in": 15724800}]
    gateway.login(lambda message: None)
    assert gateway.access_token() == "ghu_renewed"


@pytest.mark.parametrize("lifetime", [6, 10])
def test_approval_stops_before_a_late_or_expired_poll(gateway, clock, monkeypatch, lifetime):
    calls = []

    def pending(*args):
        calls.append(clock["now"] - NOW)
        return {"error": "authorization_pending"}

    monkeypatch.setattr(gateway, "github_form", pending)
    with pytest.raises(GatewayError, match="expired"):
        gateway.wait_for_approval({"client_id": "", "token_url": ""},
                                  {"device_code": "", "interval": 5, "expires_in": lifetime})
    assert calls == [5]


def one_site_accepted(requests, gateway, network, store):
    signed_in(store)
    network.inbox = {"status": "active", "deliveries": [], "assignments": [
        assignment(state="accepted") | {"one_site": True, "note": "Reported by one site so far"}]}
    main(["poll", "--requests", str(requests)], gateway)


@pytest.mark.parametrize("correct_by", [None, "2026-12-12T14:00:00Z"])
def test_a_story_of_one_site_with_a_delivery_cannot_be_declined(gateway, network, store, tmp_path, capsys, correct_by):
    """The desk ignores the refusal: the request was deleted, and the correction found nothing to hand over (review)."""
    requests = tmp_path / "requests"
    one_site_accepted(requests, gateway, network, store)
    network.inbox["deliveries"] = [{"pull_request": 29, "state": "open", "correct_by": correct_by,
                                    "topic_id": network.inbox["assignments"][0]["topic_id"], "last_message": {"text": CORRECTION}}]
    main(["poll", "--requests", str(requests)], gateway)
    before = json.loads((requests / "4.json").read_text())
    assert main(["decline", "4", "--requests", str(requests)], gateway) == REJECTED
    assert ("POST", "/assignments/4/decline") not in network.api_calls() and "already has a delivery" in capsys.readouterr().err
    main(["poll", "--requests", str(requests)], gateway)
    assert json.loads((requests / "4.json").read_text()) == before and not (requests / "declined").exists()


def test_a_delivery_only_this_folder_knows_stops_the_decline_too(gateway, network, store, tmp_path):
    requests = tmp_path / "requests"
    one_site_accepted(requests, gateway, network, store)
    (requests / "done").mkdir()
    (requests / "4.json").rename(requests / "done" / "4.json")
    assert main(["decline", "4", "--requests", str(requests)], gateway) == REJECTED
    assert ("POST", "/assignments/4/decline") not in network.api_calls()


def test_a_correction_that_comes_during_the_decline_is_kept(gateway, network, store, tmp_path):
    from stringer_kit.writing_requests import mark_declined

    requests = tmp_path / "requests"
    one_site_accepted(requests, gateway, network, store)
    path = requests / "4.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"correction": {"by": "2026-12-12T14:00:00Z"}}))
    mark_declined(requests, 4)
    assert path.exists() and not (requests / "declined").exists()


def test_a_correction_after_a_decline_the_desk_ignored_is_handed_over(gateway, network, store, tmp_path):
    requests = tmp_path / "requests"
    one_site_accepted(requests, gateway, network, store)
    assert main(["decline", "4", "--requests", str(requests)], gateway) == OK
    assert not (requests / "4.json").exists()
    network.inbox["deliveries"] = [{"pull_request": 29, "state": "open", "correct_by": "2026-12-12T14:00:00Z",
                                    "topic_id": network.inbox["assignments"][0]["topic_id"], "last_message": {"text": CORRECTION}}]
    main(["poll", "--requests", str(requests)], gateway)
    assert json.loads((requests / "4.json").read_text())["correction"]["pull_request"] == 29


def test_a_correction_written_while_the_decline_moves_the_request_comes_back(gateway, network, store, tmp_path, monkeypatch):
    """Between the look at the request and its move to stale/ a poll writes the correction: the later polls took it for
    already handed over, and `watch` never saw it (review)."""
    from stringer_kit import writing_requests

    requests = tmp_path / "requests"
    one_site_accepted(requests, gateway, network, store)
    network.inbox["deliveries"] = [{"pull_request": 29, "state": "open", "correct_by": "2026-12-12T14:00:00Z",
                                    "topic_id": network.inbox["assignments"][0]["topic_id"], "last_message": {"text": CORRECTION}}]
    move = writing_requests.move

    def poll_first(path, folder):
        monkeypatch.setattr(writing_requests, "move", move)
        main(["poll", "--requests", str(requests)], gateway)
        assert "correction" in json.loads(path.read_text())
        move(path, folder)

    monkeypatch.setattr(writing_requests, "move", poll_first)
    writing_requests.mark_declined(requests, 4)
    assert (requests / "stale" / "4.json").exists() and not (requests / "4.json").exists()
    for _ in range(2):
        main(["poll", "--requests", str(requests)], gateway)
        assert json.loads((requests / "4.json").read_text())["correction"]["pull_request"] == 29
    assert not (requests / "stale" / "4.json").exists()
