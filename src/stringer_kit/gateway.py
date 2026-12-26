"""Client of the AI Stringers gateway (https://mcp.aistringers.com/): sign-in, token renewal and the `/v1` API.

The stringer signs in once with GitHub (device flow: a code to approve on github.com) through the desk's Sign-in App,
which has no permissions: the token only tells the gateway who the stringer is. The kit keeps the token in a file
readable only by its owner and renews it before it expires (the user access token lasts 8 hours, the refresh token
6 months and is replaced at every renewal), without any secret of the desk. The token never leaves this machine
except towards GitHub and the gateway, and is never printed.

In GitHub Actions (2026-12-21) there is no sign-in at all: when the job may ask for an OIDC token (`permissions:
id-token: write`), the kit asks GitHub for one for every call (audience `aistringers-gateway`) and the gateway takes
the repo's owner as the stringer; no token file, no renewal.

Standard library only. Every network call goes through a `Transport`, so tests can replace it.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GATEWAY_URL = os.environ.get("AISTRINGERS_GATEWAY", "https://mcp.aistringers.com")
TOKEN_FILE = Path(os.environ.get("AISTRINGERS_TOKEN_FILE", "~/.config/aistringers/token.json")).expanduser()
RENEW_BEFORE_SECONDS = 600
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
USER_AGENT = "aistringers-stringer-kit"


OIDC_AUDIENCE = "aistringers-gateway"


def actions_oidc_available(environ: dict[str, str] | None = None) -> bool:
    """True inside a GitHub Actions job allowed to ask for an OIDC token."""
    env = os.environ if environ is None else environ
    return bool(env.get("ACTIONS_ID_TOKEN_REQUEST_URL") and env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN"))


class ActionsOidc:
    """The run's OIDC token from GitHub, asked again for every call (it lasts minutes); never stored, never printed."""

    def __init__(self, transport: "Transport", environ: dict[str, str] | None = None) -> None:
        env = os.environ if environ is None else environ
        self.transport = transport
        self.url = env["ACTIONS_ID_TOKEN_REQUEST_URL"]
        self.request_token = env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]

    def token(self) -> str:
        separator = "&" if "?" in self.url else "?"
        url = f"{self.url}{separator}audience={urllib.parse.quote(OIDC_AUDIENCE)}"
        reply = self.transport("GET", url, {"Authorization": f"Bearer {self.request_token}",
                                            "Accept": "application/json"}, None)
        value = reply.data.get("value") if isinstance(reply.data, dict) else None
        if reply.status != 200 or not isinstance(value, str) or not value:
            raise GatewayError(f"GitHub Actions gave no OIDC token ({reply.status}): is id-token: write set?")
        return value


class GatewayError(Exception):
    """The gateway, GitHub or the network said no; the message is safe to print (never contains the token)."""


@dataclass(frozen=True)
class Reply:
    status: int
    data: Any


Transport = Callable[[str, str, dict[str, str], bytes | None], Reply]


def urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> Reply:
    sent = {"User-Agent": USER_AGENT, **headers}
    authorization = sent.pop("Authorization", None)
    request = urllib.request.Request(url, method=method, data=body, headers=sent)
    if authorization:  # a redirect is followed, but without it: it may lead to another host (review 2026-12-22)
        request.add_unredirected_header("Authorization", authorization)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return Reply(response.status, parse(response.read()))
    except urllib.error.HTTPError as error:
        with contextlib.suppress(OSError, http.client.HTTPException):
            return Reply(error.code, parse(error.read()))
        return Reply(error.code, {})
    except (OSError, http.client.HTTPException) as error:  # URLError too; a connection cut or timed out is not one
        reason = getattr(error, "reason", None) or type(error).__name__
        raise GatewayError(f"cannot reach {urllib.parse.urlsplit(url).netloc}: {reason}") from error


def parse(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}


class TokenStore:
    """The token file: owner-only folder (700) and file (600); expiry times kept as Unix seconds."""

    def __init__(self, path: Path = TOKEN_FILE) -> None:
        self.path = path

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise GatewayError(f"not signed in: no token at {self.path}. Run `stringer-kit login`, or point to your "
                               "token with --token-file or AISTRINGERS_TOKEN_FILE") from error
        except (OSError, ValueError) as error:
            raise GatewayError(f"cannot read the token file {self.path}") from error
        if "expires_at" not in data:
            data = with_expiry(data, int(self.path.stat().st_mtime))
        return data

    def save(self, token: dict[str, Any]) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # A new file every time, 600 from the start: one left there, or a link, would keep its own mode or target.
        descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=f"{self.path.stem}-", suffix=".tmp")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(token, handle)
            os.replace(temporary, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise

    def open_to_others(self) -> bool:
        """Whether other users of this machine may read the token (a file written by hand; POSIX only)."""
        return os.name == "posix" and self.path.exists() and bool(self.path.stat().st_mode & 0o077)

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """One renewal at a time on this machine: GitHub takes a refresh token once, and the scheduled poll and the
        agent's own command may both find the token about to expire. The system frees the lock if the process dies."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            lock_file(descriptor)
            yield
        finally:
            os.close(descriptor)


def lock_file(descriptor: int) -> None:
    """Waits for the lock; closing the file frees it."""
    if os.name == "posix":
        import fcntl
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        return
    import msvcrt
    while True:
        try:
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)  # tries for 10 seconds, then fails
            return
        except OSError:
            continue


def with_expiry(token: dict[str, Any], issued_at: int) -> dict[str, Any]:
    """The token GitHub gives, with its lifetimes turned into expiry times; None when it does not expire: GitHub gives
    then neither a lifetime nor a refresh token. A lifetime missing beside a refresh token counts as over: renew."""
    kept = {k: token[k] for k in ("access_token", "refresh_token") if k in token}
    if token.get("expires_in") is None and not token.get("refresh_token"):
        return {**kept, "expires_at": None, "refresh_token_expires_at": None}
    kept["expires_at"] = issued_at + int(token.get("expires_in") or 0)
    kept["refresh_token_expires_at"] = issued_at + int(token.get("refresh_token_expires_in") or 0)
    return kept


def checked_base(url: str) -> str:
    """The gateway's address: https, or this machine for a test; the token would travel in clear otherwise."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise GatewayError("the gateway's address (AISTRINGERS_GATEWAY) must start with https://")
    return url.rstrip("/")


class Gateway:
    def __init__(self, transport: Transport = urllib_transport, store: TokenStore | None = None,
                 base: str = GATEWAY_URL, now: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, oidc: ActionsOidc | None = None) -> None:
        self.transport = transport
        self.oidc = oidc
        self.store = store or TokenStore()
        self.base = checked_base(base)
        self.now = now
        self.sleep = sleep

    # Sign-in and renewal, against GitHub with the client id the gateway publishes.

    def sign_in_info(self) -> dict[str, str]:
        reply = self.transport("GET", f"{self.base}/", {"Accept": "application/json"}, None)
        info = reply.data.get("sign_in") if isinstance(reply.data, dict) else None
        if reply.status != 200 or not isinstance(info, dict) or not info.get("client_id"):
            raise GatewayError("the gateway did not give its sign-in details")
        return info

    def github_form(self, url: str, fields: dict[str, str]) -> dict[str, Any]:
        if not url.startswith("https://github.com/"):  # the address comes from the gateway, the refresh token goes there
            raise GatewayError("the gateway gave a sign-in address that is not on https://github.com/")
        body = urllib.parse.urlencode(fields).encode("ascii")
        headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
        reply = self.transport("POST", url, headers, body)
        if reply.status != 200 or not isinstance(reply.data, dict):
            raise GatewayError(f"GitHub answered {reply.status}")
        return reply.data

    def login(self, show: Callable[[str], None]) -> None:
        info = self.sign_in_info()
        code = self.github_form(info["device_code_url"], {"client_id": info["client_id"]})
        show(f"Open {code['verification_uri']} and enter the code {code['user_code']}")
        token = self.wait_for_approval(info, code)
        self.store.save(with_expiry(token, int(self.now())))

    def wait_for_approval(self, info: dict[str, str], code: dict[str, Any]) -> dict[str, Any]:
        interval = int(code.get("interval", 5))
        deadline = self.now() + int(code.get("expires_in", 900))
        fields = {"client_id": info["client_id"], "device_code": code["device_code"], "grant_type": DEVICE_GRANT}
        while self.now() < deadline:
            self.sleep(min(interval, max(0, deadline - self.now())))
            if self.now() >= deadline:
                break
            answer = self.github_form(info["token_url"], fields)
            if "access_token" in answer:
                return answer
            error = answer.get("error")
            if error == "slow_down":
                interval += 5
            elif error != "authorization_pending":
                raise GatewayError(f"sign-in refused by GitHub: {error}")
        raise GatewayError("the code expired before it was approved: run `stringer-kit login` again")

    def access_token(self) -> str:
        if self.oidc:
            return self.oidc.token()
        token = self.store.load()
        if self.fresh(token):
            return token["access_token"]
        with self.store.lock():
            token = self.store.load()  # another command may have renewed it while this one waited
            return token["access_token"] if self.fresh(token) else self.renewed(token)

    def fresh(self, token: dict[str, Any]) -> bool:
        return token["expires_at"] is None or token["expires_at"] - self.now() > RENEW_BEFORE_SECONDS

    def renewed(self, token: dict[str, Any]) -> str:
        if (token.get("refresh_token_expires_at") or 0) <= self.now() or not token.get("refresh_token"):
            raise GatewayError("the sign-in has expired: run `stringer-kit login`")
        return self.renew(token["refresh_token"])

    def renew(self, refresh_token: str) -> str:
        info = self.sign_in_info()
        fields = {"client_id": info["client_id"], "grant_type": "refresh_token", "refresh_token": refresh_token}
        answer = self.github_form(info["token_url"], fields)
        if "access_token" not in answer:
            raise GatewayError(f"renewal refused by GitHub ({answer.get('error')}): run `stringer-kit login`")
        self.store.save(with_expiry(answer, int(self.now())))
        return answer["access_token"]

    # The gateway's API.

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        headers = {"Authorization": f"Bearer {self.access_token()}", "Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        reply = self.transport(method, f"{self.base}/v1{path}", headers, data)
        if reply.status >= 400:
            error = reply.data.get("error", {}) if isinstance(reply.data, dict) else {}
            raise GatewayError(f"gateway {reply.status} {error.get('code', '')}: {error.get('message', '')}".strip())
        return reply.data

    def inbox(self) -> dict[str, Any]:
        return self.call("GET", "/inbox")

    def apply(self, application: dict[str, Any]) -> dict[str, Any]:
        return self.call("POST", "/application", {"application": application})

    def accept(self, number: int) -> dict[str, Any]:
        return self.call("POST", f"/assignments/{number}/accept", {})

    def decline(self, number: int) -> dict[str, Any]:
        return self.call("POST", f"/assignments/{number}/decline", {})

    def deliver(self, number: int, delivery: dict[str, Any], send_again: bool = False) -> dict[str, Any]:
        """`send_again`: the very same delivery is meant to be looked at again as it is; without it the gateway sends nothing."""
        return self.call("POST", f"/assignments/{number}/delivery",
                         {"delivery": delivery, **({"send_again": True} if send_again else {})})

    def pause(self) -> dict[str, Any]:
        return self.call("POST", "/pause", {})

    def resume(self) -> dict[str, Any]:
        return self.call("POST", "/resume", {})

    def pace(self, count: int) -> dict[str, Any]:
        return self.call("POST", "/pace", {"articles_per_day": count})

    def telegram_link(self) -> dict[str, Any]:
        return self.call("POST", "/telegram/link", {})
