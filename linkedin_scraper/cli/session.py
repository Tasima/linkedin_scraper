"""Auth source resolution and target URL validation for the CLI."""

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional, TextIO
from urllib.parse import urlsplit

from ..core.utils import is_linkedin_url
from .errors import CliUsageError

# `--cookie -` means "read the li_at value from stdin" (keeps it out of argv).
STDIN_COOKIE = "-"


@dataclass(frozen=True)
class AuthSource:
    """Resolved authentication method (`session` file path or `cookie` value)."""

    kind: str  # "session" | "cookie"
    value: str


# kind -> (required path prefix, example URL)
_URL_RULES = {
    "person": ("/in/", "https://www.linkedin.com/in/<username>/"),
    "company": ("/company/", "https://www.linkedin.com/company/<slug>/"),
    "posts": ("/company/", "https://www.linkedin.com/company/<slug>/"),
    "job": ("/jobs/", "https://www.linkedin.com/jobs/view/<id>/"),
}


def read_cookie_from_stdin(stdin: Optional[TextIO] = None) -> str:
    """Read one li_at value from stdin; raise CliUsageError if it is empty."""
    stream = stdin if stdin is not None else sys.stdin
    value = (stream.readline() if stream is not None else "").strip()
    if not value:
        raise CliUsageError(
            "--cookie - expects the li_at value on stdin, but stdin was empty."
        )
    return value


def resolve_auth_source(
    session_arg: Optional[str],
    cookie_arg: Optional[str],
    env: Mapping[str, str],
    cwd: Optional[Path] = None,
    home: Optional[Path] = None,
    stdin: Optional[TextIO] = None,
) -> Optional[AuthSource]:
    """Resolve auth with precedence:

    1. ``--session`` flag (must exist)
    2. ``$LINKEDIN_SESSION_PATH`` (must exist if set)
    3. ``--cookie`` flag (``-`` reads the value from stdin)
    4. ``$LINKEDIN_LI_AT``
    5. ``./linkedin_session.json`` (if exists)
    6. ``~/.config/linkedin-scraper/session.json`` (if exists)
    """
    cwd = cwd or Path.cwd()
    home = home or Path.home()

    if session_arg:
        path = Path(session_arg).expanduser()
        if not path.exists():
            raise CliUsageError(f"Session file not found: {session_arg}")
        return AuthSource(kind="session", value=str(path))

    env_session = env.get("LINKEDIN_SESSION_PATH")
    if env_session:
        path = Path(env_session).expanduser()
        if not path.exists():
            raise CliUsageError(
                f"Session file from LINKEDIN_SESSION_PATH not found: {env_session}"
            )
        return AuthSource(kind="session", value=str(path))

    if cookie_arg:
        if cookie_arg == STDIN_COOKIE:
            return AuthSource(kind="cookie", value=read_cookie_from_stdin(stdin))
        return AuthSource(kind="cookie", value=cookie_arg)

    env_cookie = env.get("LINKEDIN_LI_AT")
    if env_cookie:
        return AuthSource(kind="cookie", value=env_cookie)

    local_session = cwd / "linkedin_session.json"
    if local_session.exists():
        return AuthSource(kind="session", value=str(local_session))

    xdg_session = home / ".config" / "linkedin-scraper" / "session.json"
    if xdg_session.exists():
        return AuthSource(kind="session", value=str(xdg_session))

    return None


def default_session_save_path(
    session_arg: Optional[str],
    env: Mapping[str, str],
    cwd: Optional[Path] = None,
) -> str:
    """Target file path when ``auth login`` persists a session."""
    if session_arg:
        return session_arg
    if env.get("LINKEDIN_SESSION_PATH"):
        return env["LINKEDIN_SESSION_PATH"]
    return str((cwd or Path.cwd()) / "linkedin_session.json")


def validate_target_url(kind: str, url: str) -> str:
    """Fail fast with CliUsageError before starting Playwright on bad URLs."""
    prefix, example = _URL_RULES[kind]
    ok = is_linkedin_url(url) and urlsplit(url).path.lower().startswith(prefix)
    if not ok:
        raise CliUsageError(
            f"Invalid {kind} URL {url!r}. Expected an https://*.linkedin.com URL "
            f"whose path starts with '{prefix}' (e.g. {example})."
        )
    return url
