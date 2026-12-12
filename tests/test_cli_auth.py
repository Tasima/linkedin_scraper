"""Unit tests for `auth status` and `auth login` commands using fake browser/auth."""
import io
import json

import pytest

from linkedin_scraper.cli.errors import EXIT_AUTH, EXIT_OK, CliUsageError
from linkedin_scraper.cli.parser import build_parser
from linkedin_scraper.cli.runner import run_command


class _FakePage:
    def __init__(self, url="https://www.linkedin.com/feed/"):
        self.url = url
        self.visited = []

    async def goto(self, url, **kwargs):
        self.visited.append(url)
        self.url = url


class _FakeBrowser:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.page = _FakePage()
        self.loaded_session = None
        self.saved_session = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def load_session(self, path):
        self.loaded_session = path

    async def save_session(self, path):
        self.saved_session = path


@pytest.mark.unit
@pytest.mark.asyncio
async def test_auth_status_without_any_session_returns_exit_auth(tmp_path, capsys):
    args = build_parser().parse_args(["auth", "status"])
    code = await run_command(
        args, env={}, cwd=tmp_path, home=tmp_path, browser_factory=_FakeBrowser
    )
    assert code == EXIT_AUTH
    data = json.loads(capsys.readouterr().out)
    assert data["logged_in"] is False
    assert data["auth_source"] is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_auth_status_with_valid_session_returns_ok(tmp_path, capsys):
    s = tmp_path / "linkedin_session.json"
    s.write_text("{}")

    async def fake_is_logged_in(page, wait_timeout=0):
        return True

    args = build_parser().parse_args(["auth", "status"])
    code = await run_command(
        args,
        env={},
        cwd=tmp_path,
        home=tmp_path,
        browser_factory=_FakeBrowser,
        auth_funcs={"is_logged_in": fake_is_logged_in},
    )
    assert code == EXIT_OK
    data = json.loads(capsys.readouterr().out)
    assert data["logged_in"] is True
    assert data["auth_source"] == {"kind": "session", "value": str(s)}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_auth_login_cookie_saves_session(tmp_path, capsys):
    out_session = tmp_path / "saved.json"
    created = []
    cookie_seen = []

    def factory(**kwargs):
        b = _FakeBrowser(**kwargs)
        created.append(b)
        return b

    async def fake_login_cookie(page, val):
        cookie_seen.append(val)

    args = build_parser().parse_args(
        ["auth", "login", "--cookie", "secret-li-at", "--session", str(out_session)]
    )
    code = await run_command(
        args,
        env={},
        cwd=tmp_path,
        home=tmp_path,
        browser_factory=factory,
        auth_funcs={"login_with_cookie": fake_login_cookie},
    )
    assert code == EXIT_OK
    assert cookie_seen == ["secret-li-at"]
    assert created[0].saved_session == str(out_session)
    data = json.loads(capsys.readouterr().out)
    assert data["saved_session"] == str(out_session)
    assert data["mode"] == "cookie"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_auth_login_manual_forces_headed_browser(tmp_path, capsys):
    created = []

    def factory(**kwargs):
        b = _FakeBrowser(**kwargs)
        created.append(b)
        return b

    async def fake_wait_manual(page, timeout=300000):
        assert timeout == 120000

    args = build_parser().parse_args(["auth", "login", "--manual", "--timeout", "120"])
    code = await run_command(
        args,
        env={},
        cwd=tmp_path,
        home=tmp_path,
        browser_factory=factory,
        auth_funcs={"wait_for_manual_login": fake_wait_manual},
    )
    assert code == EXIT_OK
    assert created[0].kwargs["headless"] is False
    assert created[0].page.visited == ["https://www.linkedin.com/login"]


def _recording_factory(created):
    def factory(**kwargs):
        b = _FakeBrowser(**kwargs)
        created.append(b)
        return b

    return factory


@pytest.mark.unit
@pytest.mark.asyncio
async def test_auth_login_literal_cookie_still_works_but_warns(tmp_path, capsys):
    seen = []

    async def fake_login_cookie(page, val):
        seen.append(val)

    args = build_parser().parse_args(
        ["auth", "login", "--cookie", "secret-li-at", "--session", str(tmp_path / "s.json")]
    )
    code = await run_command(
        args, env={}, cwd=tmp_path, home=tmp_path,
        browser_factory=_recording_factory([]),
        auth_funcs={"login_with_cookie": fake_login_cookie},
    )
    out, err = capsys.readouterr()
    assert code == EXIT_OK
    assert seen == ["secret-li-at"]
    assert "exposes it to other local users" in err
    assert "secret-li-at" not in err  # the warning never echoes the token
    assert json.loads(out)["mode"] == "cookie"  # stdout stays pure JSON


@pytest.mark.unit
@pytest.mark.asyncio
async def test_auth_login_cookie_env_reads_linkedin_li_at(tmp_path, capsys):
    seen = []

    async def fake_login_cookie(page, val):
        seen.append(val)

    args = build_parser().parse_args(
        ["auth", "login", "--cookie-env", "--session", str(tmp_path / "s.json")]
    )
    code = await run_command(
        args, env={"LINKEDIN_LI_AT": "env-li-at"}, cwd=tmp_path, home=tmp_path,
        browser_factory=_recording_factory([]),
        auth_funcs={"login_with_cookie": fake_login_cookie},
    )
    out, err = capsys.readouterr()
    assert code == EXIT_OK
    assert seen == ["env-li-at"]
    assert err == ""
    assert json.loads(out)["mode"] == "cookie"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_auth_login_cookie_env_missing_fails_before_browser(tmp_path):
    created = []
    args = build_parser().parse_args(["auth", "login", "--cookie-env"])
    with pytest.raises(CliUsageError, match="LINKEDIN_LI_AT"):
        await run_command(
            args, env={}, cwd=tmp_path, home=tmp_path,
            browser_factory=_recording_factory(created),
        )
    assert created == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_auth_login_cookie_dash_reads_stdin(tmp_path, capsys):
    seen = []

    async def fake_login_cookie(page, val):
        seen.append(val)

    args = build_parser().parse_args(
        ["auth", "login", "--cookie", "-", "--session", str(tmp_path / "s.json")]
    )
    code = await run_command(
        args, env={}, cwd=tmp_path, home=tmp_path,
        browser_factory=_recording_factory([]),
        auth_funcs={"login_with_cookie": fake_login_cookie},
        stdin=io.StringIO("piped-li-at\n"),
    )
    out, err = capsys.readouterr()
    assert code == EXIT_OK
    assert seen == ["piped-li-at"]
    assert err == ""


@pytest.mark.unit
def test_auth_login_cookie_modes_are_mutually_exclusive():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["auth", "login", "--cookie", "x", "--cookie-env"])


@pytest.mark.unit
@pytest.mark.asyncio
async def test_auth_status_literal_cookie_warns(tmp_path, capsys):
    async def ok_login_cookie(page, val):
        return None

    args = build_parser().parse_args(["auth", "status", "--cookie", "literal-li-at"])
    code = await run_command(
        args, env={}, cwd=tmp_path, home=tmp_path,
        browser_factory=_recording_factory([]),
        auth_funcs={"login_with_cookie": ok_login_cookie},
    )
    out, err = capsys.readouterr()
    assert code == EXIT_OK
    assert "exposes it to other local users" in err
    assert json.loads(out)["auth_source"] == {"kind": "cookie", "value": "<redacted>"}
