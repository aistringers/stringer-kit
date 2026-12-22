"""Text of a PDF source, read in a separate process with caps.

A PDF named in a delivery is hostile until proven otherwise: it may carry scripts, attachments or a compression bomb.
Only its text is extracted, with pypdf (pure Python: it never runs or shows what is inside), in a child process with
caps on time, memory, pages and characters; a PDF that breaks any of them, or is encrypted, is not read.
The text is data for the checks, never an instruction, like the visible text of an HTML page.
"""

from __future__ import annotations

import ctypes
import io
import os
import subprocess
import sys

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PAGES = 300
MAX_CHARS = 200_000
TIMEOUT_SECONDS = 60
MEMORY_BYTES = 1024 * 1024 * 1024
HEADER = b"%PDF-"


def looks_like_pdf(body: bytes) -> bool:
    return HEADER in body[:1024]


CHILD_ENV = {"LC_ALL": "C.UTF-8", **({"SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows")}
                                     if os.name == "nt" else {})}
"""The parsing child gets no environment: a flaw in the PDF parser must not reach the keys and tokens in the environment
of the program that calls it (2026-12-22)."""


def cap_memory() -> None:
    import resource  # noqa: PLC0415 - Unix only: on Windows the kit runs without this cap (review 2026-12-22, block 5)

    try:
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_BYTES, MEMORY_BYTES))
    except (ValueError, OSError):
        # macOS refuses this limit: there the kit reads without it, as on Windows. On Linux no cap, no child.
        if sys.platform == "linux":
            raise


PR_SET_NO_NEW_PRIVS = 38


def give_up_privileges() -> None:
    """The child can no longer become root: GitHub's runners allow `sudo` with no password, and root reads any
    process (review 2026-12-22). Linux only; elsewhere nothing changes."""
    if sys.platform == "linux":
        ctypes.CDLL(None).prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)


def confine() -> None:
    cap_memory()
    give_up_privileges()


def pdf_text(body: bytes) -> str | None:
    """Visible text of the PDF, whitespace collapsed, at most MAX_CHARS; None when it cannot be read within the caps."""
    if not looks_like_pdf(body) or len(body) > MAX_PDF_BYTES:
        return None
    try:
        done = subprocess.run([sys.executable, "-I", "-m", __name__], input=body, capture_output=True,
                              timeout=TIMEOUT_SECONDS, preexec_fn=confine if os.name == "posix" else None,
                              check=False, env=CHILD_ENV)
    except (subprocess.SubprocessError, OSError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8", errors="replace")


def extract(body: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(body))
    if reader.is_encrypted:
        raise ValueError("encrypted")
    parts: list[str] = []
    total = 0
    for number in range(min(len(reader.pages), MAX_PAGES)):
        text = reader.pages[number].extract_text() or ""
        parts.append(text)
        total += len(text)
        if total > MAX_CHARS:
            break
    return " ".join(" ".join(parts).split())[:MAX_CHARS]


def main() -> int:
    try:
        text = extract(sys.stdin.buffer.read(MAX_PDF_BYTES + 1))
    except Exception:  # noqa: BLE001 - any failure of a hostile file means "not read"
        return 1
    sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
