"""The API answers only the browser pos handed its token to.

A shell command the agent runs (with POS_SHELL_NETWORK=1) shares the
machine's network: it can reach this server on localhost, and curl sends no
Origin. Without a token it could approve its own tool calls, add
connectors, or read any file through the file panel's routes.
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pos import files, folders, http_headers
from pos.app import app


@pytest.fixture
def stranger() -> TestClient:
    """A client with no cookie: curl from inside the sandbox."""
    client = TestClient(app)
    client.cookies.clear()
    return client


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.txt").write_text("hi")
    (root / "index.html").write_text("<h1>hi</h1>")
    return root


@pytest.mark.parametrize("method,path", [
    ("GET", "/tools"), ("GET", "/settings"), ("GET", "/sessions"), ("GET", "/mcp/servers"),
    ("POST", "/chat/stream"), ("POST", "/mcp/servers"), ("PUT", "/settings"),
    ("GET", "/fs/file?folder=/&path=etc/passwd"), ("GET", "/openapi.json"),
])
def test_api_refuses_requests_without_the_token(stranger, method, path):
    http_headers.claim()  # the user's browser already has it
    assert stranger.request(method, path).status_code == 401


def test_a_wrong_token_is_refused(stranger):
    http_headers.claim()
    stranger.cookies.set(http_headers.COOKIE, "guess")
    assert stranger.get("/tools").status_code == 401


def test_the_first_page_load_gets_the_cookie_and_no_one_after(stranger):
    first = stranger.get("/")
    assert first.status_code == 200
    cookie = first.headers["set-cookie"]
    assert f"{http_headers.COOKIE}={http_headers.api_token()}" in cookie
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie.replace("Strict", "strict")
    assert stranger.get("/tools").status_code == 200

    late = TestClient(app)
    late.cookies.clear()
    page = late.get("/")
    assert page.status_code == 401
    assert "set-cookie" not in page.headers
    assert late.get("/tools").status_code == 401


def test_the_token_link_hands_out_the_cookie(stranger):
    http_headers.claim()
    wrong = stranger.get("/?token=nope", follow_redirects=False)
    assert wrong.status_code == 401
    r = stranger.get(f"/?token={http_headers.api_token()}", follow_redirects=False)
    assert r.status_code in (302, 303, 307)
    assert r.headers["location"] == "/"
    assert stranger.get("/tools").status_code == 200


@pytest.fixture
def with_password():
    from pos import password

    password.reset_limit()
    password.set_password("correct horse")
    yield password
    password.clear()
    password.reset_limit()


def test_a_second_browser_signs_in_with_the_password(stranger, with_password):
    http_headers.claim()  # VS Code's browser got there first
    page = stranger.get("/")
    assert page.status_code == 401 and "name=password" in page.text
    wrong = stranger.post("/login", data={"password": "nope"}, follow_redirects=False)
    assert wrong.status_code == 401 and "set-cookie" not in wrong.headers
    r = stranger.post("/login", data={"password": "correct horse"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert stranger.get("/tools").status_code == 200


def test_wrong_passwords_are_rate_limited(stranger, with_password):
    http_headers.claim()
    for _ in range(5):
        assert stranger.post("/login", data={"password": "guess"}).status_code == 401
    # Even the right one waits: the limit stops guessing, not just wrong guesses.
    assert stranger.post("/login", data={"password": "correct horse"}).status_code == 429
    assert stranger.get("/tools").status_code == 401


def test_without_a_password_login_explains_how(stranger):
    http_headers.claim()
    r = stranger.post("/login", data={"password": "anything"})
    assert r.status_code == 401 and "pos password" in r.text
    assert "name=password" not in stranger.get("/").text


def test_the_password_is_stored_hashed(with_password):
    stored = with_password._path().read_text()
    assert "correct horse" not in stored and stored.startswith("scrypt$")
    assert with_password.check("correct horse") and not with_password.check("correct horsE")
    with pytest.raises(ValueError):
        with_password.set_password("short")


def test_static_files_and_the_oauth_callback_need_no_token(stranger):
    http_headers.claim()
    assert stranger.get("/favicon.ico").status_code == 200
    r = stranger.get("/mcp/oauth/callback", params={"state": "x", "code": "y"})
    assert r.status_code == 200


def test_file_routes_only_serve_folders_the_user_opened(client, project):
    root = str(Path("/").resolve())  # `C:\` on Windows, where a bare `/` isn't absolute
    assert client.get("/fs/file", params={"folder": root, "path": "etc/passwd"}).status_code == 403
    assert client.get("/fs/file", params={"folder": str(project), "path": "a.txt"}).status_code == 403
    folders.remember(str(project))
    assert client.get("/fs/file", params={"folder": str(project), "path": "a.txt"}).json()["content"] == "hi"


def test_a_chats_folder_counts_as_opened(client, project):
    from pos import db

    with db.connect() as conn:
        conn.execute("INSERT INTO sessions (id, folder, title) VALUES ('t', ?, 'x')", (str(project),))
    assert client.get("/fs/tree", params={"folder": str(project)}).status_code == 200


def test_preview_keys_cannot_be_forged(stranger, project):
    http_headers.claim()
    forged = base64.urlsafe_b64encode(b"/").decode().rstrip("=")
    assert stranger.get(f"/fs/preview/{forged}/etc/passwd").status_code in (400, 403)
    folders.remember(str(project))
    plain = base64.urlsafe_b64encode(str(project).encode()).decode().rstrip("=")
    assert stranger.get(f"/fs/preview/{plain}/a.txt").status_code in (400, 403)
    # The real key works without the cookie: a sandboxed preview page's
    # own requests may not carry it.
    key = files.folder_key(str(project))
    assert stranger.get(f"/fs/preview/{key}/index.html").text == "<h1>hi</h1>"


def test_a_preview_key_for_a_folder_never_opened_is_refused(project):
    with pytest.raises(files.FileAccessError):
        files.folder_from_key(files.folder_key(str(project)))


@pytest.mark.parametrize("path", [".aws/credentials", ".ssh/id_rsa", "id_ed25519", ".git-credentials", ".npmrc",
                                  ".pypirc", ".config/gh/hosts.yml", "keys/server.pem", ".docker/config.json"])
def test_file_panel_hides_every_secret_path(project, path):
    target = project / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("secret")
    with pytest.raises(files.FileAccessError) as e:
        files.resolve_inside(str(project), path)
    assert e.value.status == 403
