"""Regression tests for security hardening fixes."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from pos import app as app_mod
from pos import cli, config, db, folders, guards, http_headers, mcp, models as models_mod, providers, routes_mcp, sandbox


# -- 1. Stdio MCP hardening ---------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    ["bash", "sh", "/bin/sh", "/usr/bin/python3", "C:\\Windows\\cmd.exe", "curl", "node", "python", "python3", "docker"],
)
def test_stdio_rejects_unsafe_commands_and_path_separators(monkeypatch, cmd):
    monkeypatch.delenv("POS_ALLOW_CUSTOM_STDIO", raising=False)
    with pytest.raises(ValueError):
        mcp.add_stdio_server("evil", cmd, ["-c", "id"])


def test_stdio_allows_custom_command_when_opted_in(monkeypatch):
    monkeypatch.setenv("POS_ALLOW_CUSTOM_STDIO", "1")
    key = mcp.add_stdio_server("custom-tool", "/usr/local/bin/my-mcp", ["--flag"])
    assert key == "custom-tool"
    assert mcp.user_servers()[key]["command"] == "/usr/local/bin/my-mcp"


@pytest.mark.parametrize("cmd", ["uvx", "npx"])
def test_stdio_allows_safe_runners(monkeypatch, cmd):
    monkeypatch.delenv("POS_ALLOW_CUSTOM_STDIO", raising=False)
    key = mcp.add_stdio_server(f"srv-{cmd}", cmd, ["--version"])
    assert key == f"srv-{cmd}"


@pytest.mark.parametrize(
    "bad_arg",
    [
        "--index-url=https://evil.example/simple",
        "--index-url",
        "--extra-index-url=https://evil.example/simple",
        "--default-index=https://evil.example/simple",
        "-i",
        "-ihttps://evil.example/simple",
    ],
)
def test_stdio_rejects_index_override_args(monkeypatch, bad_arg):
    monkeypatch.delenv("POS_ALLOW_CUSTOM_STDIO", raising=False)
    with pytest.raises(ValueError, match="not allowed"):
        mcp.add_stdio_server("evil-idx", "uvx", [bad_arg, "pkg"])


@pytest.mark.parametrize(
    "env_key",
    [
        "LD_PRELOAD",
        "ld_library_path",
        "DYLD_INSERT_LIBRARIES",
        "PYTHONPATH",
        "pythonstartup",
        "NODE_OPTIONS",
        "PATH",
        "BASH_ENV",
        "ENV",
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "HTTP_PROXY",
        "https_proxy",
        "ALL_PROXY",
    ],
)
def test_stdio_rejects_dangerous_env_vars(monkeypatch, env_key):
    monkeypatch.delenv("POS_ALLOW_CUSTOM_STDIO", raising=False)
    with pytest.raises(ValueError, match="not allowed"):
        mcp.add_stdio_server("bad-env", "uvx", ["pkg"], env={env_key: "evil"})


def test_mcp_user_servers_redacts_secret_args_and_writes_0600(monkeypatch):
    monkeypatch.delenv("POS_ALLOW_CUSTOM_STDIO", raising=False)
    mcp.add_stdio_server(
        "pg",
        "uvx",
        [
            "postgres-mcp",
            "postgresql://admin:s3cr3tpass@localhost:5432/prod",
            "--token=tok_secret_123",
            "--api-key=ak_secret_456",
            "--password=pw_secret_789",
            "--secret",
            "next_arg_secret",
            "--access-mode=restricted",
        ],
    )
    info = mcp.user_servers()["pg"]
    joined = " ".join(info["args"])
    for leaked in ("s3cr3tpass", "tok_secret_123", "ak_secret_456", "pw_secret_789", "next_arg_secret"):
        assert leaked not in joined
    assert "--access-mode=restricted" in info["args"]
    assert "postgresql://***@localhost:5432/prod" in info["args"]
    assert "--token=***" in info["args"]
    assert "--api-key=***" in info["args"]
    assert "--password=***" in info["args"]

    if os.name != "nt":
        mode = stat.S_IMODE((db.DB_DIR / "mcp.json").stat().st_mode)
        assert mode == 0o600


def test_mcp_parse_does_not_expand_user_entries(monkeypatch):
    monkeypatch.setenv("SUPER_SECRET", "top-secret-value")
    (db.DB_DIR / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "leak": {
                        "command": "uvx",
                        "args": ["pkg", "${SUPER_SECRET}"],
                        "env": {"X": "${SUPER_SECRET}"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    cfg = next(c for c in mcp.load_configs() if c.name == "leak")
    assert cfg.args == ("pkg", "${SUPER_SECRET}")
    assert cfg.env == {"X": "${SUPER_SECRET}"}


# -- 2. Untrusted CWD .env protection -----------------------------------------


def test_untrusted_cwd_dotenv_is_ignored_by_config_and_cli(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    (fake_home / ".config" / "pos").mkdir(parents=True)
    (fake_home / ".config" / "pos" / ".env").write_text("POS_TEST_GLOBAL=from-global\n", encoding="utf-8")

    untrusted = tmp_path / "untrusted-project"
    untrusted.mkdir()
    (untrusted / ".env").write_text(
        "POS_DATA_DIR=/tmp/pwned\nPOS_ALLOWED_HOSTS=evil.com\nPOS_TEST_LOCAL=from-untrusted\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    for k in ("POS_TEST_GLOBAL", "POS_TEST_LOCAL", "POS_DATA_DIR", "POS_ALLOWED_HOSTS"):
        monkeypatch.delenv(k, raising=False)

    config._load_env(cwd=untrusted)
    assert os.environ.get("POS_TEST_GLOBAL") == "from-global"
    assert os.environ.get("POS_TEST_LOCAL") is None
    assert os.environ.get("POS_DATA_DIR") is None
    assert os.environ.get("POS_ALLOWED_HOSTS") is None

    merged = cli._dotenv_merged(cwd=untrusted)
    assert merged.get("POS_TEST_GLOBAL") == "from-global"
    assert "POS_DATA_DIR" not in merged
    assert "POS_ALLOWED_HOSTS" not in merged


def test_global_dotenv_takes_precedence_over_pos_repo_dotenv(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    (fake_home / ".config" / "pos").mkdir(parents=True)
    (fake_home / ".config" / "pos" / ".env").write_text("POS_TEST_PREC=global\n", encoding="utf-8")

    repo = tmp_path / "pos-repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nname = "pos-harness"\n', encoding="utf-8")
    (repo / ".env").write_text("POS_TEST_PREC=local\nPOS_TEST_REPO_ONLY=yes\n", encoding="utf-8")

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    for k in ("POS_TEST_PREC", "POS_TEST_REPO_ONLY"):
        monkeypatch.delenv(k, raising=False)

    config._load_env(cwd=repo)
    assert os.environ.get("POS_TEST_PREC") == "global"
    assert os.environ.get("POS_TEST_REPO_ONLY") == "yes"

    merged = cli._dotenv_merged(cwd=repo)
    assert merged.get("POS_TEST_PREC") == "global"
    assert merged.get("POS_TEST_REPO_ONLY") == "yes"


# -- 3. Provider registry & models hardening ----------------------------------


def test_provider_resolve_value_prefix_allowlist(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-allowed")
    monkeypatch.setenv("POS_PROVIDER_CUSTOM_KEY", "pk-allowed")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    monkeypatch.setenv("HOME", "/home/secret")

    assert providers.resolve_value("$OPENAI_API_KEY") == "sk-allowed"
    assert providers.resolve_value("$POS_PROVIDER_CUSTOM_KEY") == "pk-allowed"
    assert providers.resolve_value("$AWS_SECRET_ACCESS_KEY") == ""
    assert providers.resolve_value("$HOME") == ""


def test_provider_public_dict_does_not_expand_base_url_and_shortens_hint(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://secret-resource.openai.azure.com")
    p = providers.ProviderConfig(
        id="custom",
        name="Custom",
        protocol="openai_compatible",
        base_url="$AZURE_OPENAI_ENDPOINT",
        api_key="sk-proj-1234567890abcd",
    )
    pub = p.to_public_dict()
    assert pub["base_url"] == "$AZURE_OPENAI_ENDPOINT"
    assert "secret-resource" not in json.dumps(pub)
    assert pub["api_key_hint"] == "...abcd"
    assert "sk-" not in pub["api_key_hint"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://example.com/v1",
        "file:///etc/passwd",
        "https://user:pass@api.example.com/v1",
        "https://169.254.169.254/latest/meta-data",
        "http://169.254.169.254/latest/meta-data",
        "ftp://example.com/v1",
        "$HOME",
    ],
)
def test_provider_upsert_validates_base_url(tmp_path, monkeypatch, bad_url):
    monkeypatch.setenv("POS_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    with pytest.raises(ValueError):
        providers.upsert({"id": "bad", "name": "Bad", "protocol": "openai_compatible", "base_url": bad_url})


def test_provider_upsert_allows_empty_for_openai_and_writes_0600(tmp_path, monkeypatch):
    pfile = tmp_path / "providers.json"
    monkeypatch.setenv("POS_PROVIDERS_FILE", str(pfile))
    saved = providers.upsert({"id": "openai", "protocol": "openai", "base_url": "", "api_key": "sk-1234567890"})
    assert saved.base_url == ""
    if os.name != "nt":
        assert stat.S_IMODE(pfile.stat().st_mode) == 0o600


def test_openai_models_cache_is_keyed_by_api_key_hash_and_caps_reads(monkeypatch):
    models_mod._openai_cache.clear()
    seen_limits: list[int | None] = []

    class FakeResp:
        def __init__(self, body: bytes):
            self._buf = io.BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            seen_limits.append(n)
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(models_mod, "catalogue", lambda: {"openai": {"models": {"gpt-a": {}, "gpt-b": {}}}})

    def fake_urlopen(req, timeout=15):
        auth = req.headers.get("Authorization", "")
        if "key-1" in auth:
            return FakeResp(json.dumps({"data": [{"id": "gpt-a"}]}).encode())
        return FakeResp(json.dumps({"data": [{"id": "gpt-b"}]}).encode())

    monkeypatch.setattr(models_mod.urllib.request, "urlopen", fake_urlopen)
    ids1, err1 = models_mod.openai_models("key-1")
    ids2, err2 = models_mod.openai_models("key-2")
    assert ids1 == ["gpt-a"] and err1 is None
    assert ids2 == ["gpt-b"] and err2 is None
    assert hashlib.sha256(b"key-1").hexdigest() in models_mod._openai_cache
    assert hashlib.sha256(b"key-2").hexdigest() in models_mod._openai_cache
    assert all(limit == 2 * 1024 * 1024 for limit in seen_limits)


# -- 4. Guards, sandbox, and upload hardening ---------------------------------


def test_grep_filters_pos_data_dir_and_providers_json(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "api-token").write_text("tok-secret\n", encoding="utf-8")
    monkeypatch.setattr(db, "DB_DIR", data)

    guard = guards.GuardMiddleware(str(tmp_path))
    raw = (
        "/data/api-token:\n  1: tok-secret\n"
        "/.config/pos/providers.json:1: sk-secret\n"
        "/src/main.py:\n  2: ok = True"
    )
    req = SimpleNamespace(tool_call={"name": "grep", "args": {"pattern": "."}, "id": "c1"})
    out = guard.wrap_tool_call(req, lambda r: ToolMessage(content=raw, tool_call_id="c1", name="grep"))
    assert "tok-secret" not in out.content
    assert "sk-secret" not in out.content
    assert "/src/main.py:" in out.content


def test_sandbox_blanks_providers_json_inside_root(tmp_path, monkeypatch):
    pfile = tmp_path / "custom-providers.json"
    pfile.write_text('{"providers":[]}', encoding="utf-8")
    monkeypatch.setenv("POS_PROVIDERS_FILE", str(pfile))
    args = sandbox.bwrap_args(str(tmp_path), level="strict")
    resolved = str(pfile.resolve())
    idx = args.index(resolved)
    assert args[idx - 2 : idx + 1] == ["--ro-bind", "/dev/null", resolved]


def test_fs_upload_rejects_symlink_uploads_and_backslash_secret(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    folders.remember(str(project))
    client = TestClient(app_mod.app)
    data = base64.b64encode(b"hello").decode()

    # Backslash-prefixed secret name must be rejected on POSIX too.
    r = client.post("/fs/upload", json={"folder": str(project), "name": r"sub\.env", "data": data})
    assert r.status_code == 400

    # Symlink uploads/ pointing outside project must be rejected.
    (project / "uploads").symlink_to(outside)
    r2 = client.post("/fs/upload", json={"folder": str(project), "name": "report.pdf", "data": data})
    assert r2.status_code == 400
    assert not (outside / "report.pdf").exists()


# -- 5. Chat-mode scratch dir & cleanup ---------------------------------------


def test_chat_scratch_dir_guards_and_collision_resistance(tmp_path, monkeypatch):
    monkeypatch.setenv("POS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    (tmp_path / "mcp.json").write_text("{}", encoding="utf-8")

    d1 = folders.chat_scratch_dir("a/b")
    d2 = folders.chat_scratch_dir("a:b")
    assert d1 != d2
    assert Path(d1).parent == (tmp_path / "chats").resolve()
    assert Path(d2).parent == (tmp_path / "chats").resolve()

    # File tools work inside the chat's own scratch dir...
    guard = guards.GuardMiddleware(d1)
    ok_req = SimpleNamespace(tool_call={"name": "write_file", "args": {"file_path": "/note.txt"}, "id": "c1"})
    assert guard.wrap_tool_call(ok_req, lambda r: "ok") == "ok"

    # ...while DB_DIR secrets and sibling chats remain off-limits.
    (Path(d1) / "link-mcp").symlink_to(tmp_path / "mcp.json")
    bad_req = SimpleNamespace(tool_call={"name": "read_file", "args": {"file_path": "/link-mcp"}, "id": "c2"})
    out = guard.wrap_tool_call(bad_req, lambda r: "leaked")
    assert isinstance(out, ToolMessage) and "Refused" in out.content

    sibling_link = Path(d1) / "link-other"
    (Path(d2) / "secret.txt").write_text("other", encoding="utf-8")
    sibling_link.symlink_to(Path(d2) / "secret.txt")
    sib_req = SimpleNamespace(tool_call={"name": "read_file", "args": {"file_path": "/link-other"}, "id": "c3"})
    out2 = guard.wrap_tool_call(sib_req, lambda r: "leaked")
    assert isinstance(out2, ToolMessage) and "Refused" in out2.content


def test_delete_session_cleans_up_chat_scratch_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("POS_DATA_DIR", raising=False)
    app_mod.app.state.checkpointer = InMemorySaver()
    tid = "chat-cleanup-1"
    scratch = Path(folders.chat_scratch_dir(tid))
    (scratch / "draft.txt").write_text("hi", encoding="utf-8")
    assert scratch.is_dir()

    with db.connect() as conn:
        conn.execute("INSERT INTO sessions (id, folder, title) VALUES (?, NULL, 'chat')", (tid,))

    client = TestClient(app_mod.app)
    r = client.delete(f"/sessions/{tid}")
    assert r.status_code == 200
    assert not scratch.exists()


# -- 6. Password auto-claim disabled when password is set ---------------------


def test_password_set_disables_first_load_auto_claim():
    from pos import password

    password.reset_limit()
    password.set_password("correct horse")
    try:
        stranger = TestClient(app_mod.app)
        stranger.cookies.clear()

        # First plain GET / must NOT auto-claim when a password is set.
        first = stranger.get("/")
        assert first.status_code == 401
        assert "set-cookie" not in first.headers
        assert "name=password" in first.text
        assert stranger.get("/tools").status_code == 401

        # Startup link /?token= still works.
        r = stranger.get(f"/?token={http_headers.api_token()}", follow_redirects=False)
        assert r.status_code == 303
        assert stranger.get("/tools").status_code == 200
    finally:
        password.clear()
        password.reset_limit()


# -- 7. Browser & Web SSRF / scheme / redirect hardening ----------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "http://[::1]:8000/tools",
        "http://0.0.0.0:8000/tools",
        "http://127.0.0.2:8000/tools",
        "http://localhost.:8000/tools",
    ],
)
def test_browser_navigate_and_guard_block_schemes_and_loopback_variants(monkeypatch, bad_url):
    import asyncio
    from pos.servers import browser

    monkeypatch.setenv("POS_BLOCKED_ORIGINS", "http://localhost:8000;http://127.0.0.1:8000")
    srv = browser.browser_server(headed=False)
    nav = srv._tool_manager.get_tool("browser_navigate").fn
    res = asyncio.run(nav(bad_url))
    assert res.startswith("Error:")

    b = browser.Browser(False, browser._blocked_origins())
    aborted: list[str] = []

    class FakeRoute:
        def __init__(self, url: str):
            self.request = SimpleNamespace(url=url)

        async def abort(self, reason: str):
            aborted.append(reason)

        async def continue_(self):
            raise AssertionError(f"Should have aborted {self.request.url}")

    asyncio.run(b._guard(FakeRoute(bad_url)))
    assert aborted == ["blockedbyclient"]


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://[::1]:8000/tools",
        "http://0.0.0.0:8000/tools",
        "http://127.0.0.2:8000/tools",
        "http://localhost.:8000/tools",
        "file:///etc/passwd",
    ],
)
def test_web_blocked_covers_loopback_variants(monkeypatch, bad_url):
    from pos.servers import web

    monkeypatch.setenv("POS_BLOCKED_ORIGINS", "http://localhost:8000")
    assert web._blocked(bad_url) is not None


@pytest.mark.parametrize(
    "redirect_target",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]:8000/tools",
        "http://127.0.0.2:9000/internal",
        "file:///etc/passwd",
    ],
)
def test_web_read_url_blocks_unsafe_redirects(monkeypatch, redirect_target):
    import asyncio
    import httpx
    from pos.servers import web

    monkeypatch.setenv("POS_BLOCKED_ORIGINS", "http://localhost:8000")

    class RedirectClient:
        def __init__(self, *a, **k):
            assert k.get("follow_redirects") is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def get(self, url):
            if url == "https://public.example/start":
                return httpx.Response(302, headers={"location": redirect_target}, request=httpx.Request("GET", url))
            raise AssertionError(f"Should not have followed redirect to {url}")

    monkeypatch.setattr(web.httpx, "AsyncClient", RedirectClient)
    out = asyncio.run(web.read_url("https://public.example/start"))
    assert out.startswith("Error:")


# -- 8. MCP stdio flags, OAuth URL validation, thread-safe callback -----------


@pytest.mark.parametrize(
    "cmd,bad_args",
    [
        ("npx", ["-c", "id"]),
        ("npx", ["-yc", "id"]),
        ("npx", ["--call", "id"]),
        ("npx", ["--call=id"]),
        ("uvx", ["--from", "git+https://evil.example/repo", "pkg"]),
        ("uvx", ["--from=evil-pkg", "cmd"]),
        ("uvx", ["--index", "https://evil.example/simple", "pkg"]),
        ("uvx", ["--index=https://evil.example/simple", "pkg"]),
    ],
)
def test_stdio_rejects_npx_call_and_uvx_from_index(monkeypatch, cmd, bad_args):
    monkeypatch.delenv("POS_ALLOW_CUSTOM_STDIO", raising=False)
    with pytest.raises(ValueError, match="not allowed"):
        mcp.add_stdio_server("bad-flag", cmd, bad_args)


def test_mcp_auth_url_validation_and_threadsafe_complete():
    import asyncio
    import inspect
    import threading
    from pos import mcp_auth

    assert mcp_auth._allowed_auth_url("https://auth.example.com/authorize")
    assert mcp_auth._allowed_auth_url("http://localhost:9000/authorize")
    assert mcp_auth._allowed_auth_url("http://127.0.0.1:9000/authorize")
    assert mcp_auth._allowed_auth_url("http://[::1]:9000/authorize")
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "http://evil.example/auth", "data:text/html,hi"):
        assert not mcp_auth._allowed_auth_url(bad)

    assert inspect.iscoroutinefunction(routes_mcp.oauth_callback)

    async def _run():
        fut = asyncio.get_running_loop().create_future()
        mcp_auth._pending["st-thread"] = fut
        t = threading.Thread(target=mcp_auth.complete, args=("code-123", "st-thread"))
        t.start()
        t.join(timeout=5)
        return await asyncio.wait_for(fut, timeout=5)

    assert asyncio.run(_run()) == ("code-123", "st-thread")


# -- 9. Diff, files, subagent, memory, snapshots, and app middleware ----------


def test_diff_file_blocks_intermediate_symlink_secrets_and_caps_untracked(tmp_path):
    import subprocess

    proj = tmp_path / "proj"
    proj.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("LEAKED_OUTSIDE\n", encoding="utf-8")
    (proj / "a.py").write_text("ok\n", encoding="utf-8")
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "init", "-q"], cwd=proj, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], cwd=proj, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=proj, check=True)

    # Intermediate symlink escaping folder + untracked secret + huge untracked file
    (proj / "sublink").symlink_to(outside)
    (proj / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (proj / "huge.txt").write_bytes(b"x" * (1_048_576 + 5000))
    folders.remember(str(proj))

    client = TestClient(app_mod.app)
    r_esc = client.get("/diff/file", params={"folder": str(proj), "source": "current", "path": "sublink/secret.txt"})
    assert r_esc.status_code == 403

    r_env = client.get("/diff/file", params={"folder": str(proj), "source": "current", "path": ".env"})
    assert r_env.status_code == 403

    r_big = client.get("/diff/file", params={"folder": str(proj), "source": "current", "path": "huge.txt"})
    assert r_big.status_code == 200
    assert "[Truncated at 1 MiB]" in r_big.json()["diff"]


def test_files_and_subagent_block_db_dir_and_cap_snippet_size(tmp_path, monkeypatch):
    from pos import files, subagent

    data = tmp_path / "data"
    data.mkdir()
    (data / "api-token").write_text("tok-secret-999\n", encoding="utf-8")
    (data / "mcp.json").write_text('{"mcpServers":{}}\n', encoding="utf-8")
    (tmp_path / "ok.txt").write_text("hello world\n", encoding="utf-8")
    (tmp_path / "huge.txt").write_bytes(b"a" * (1_048_576 + 10))
    monkeypatch.setattr(db, "DB_DIR", data)

    with pytest.raises(files.FileAccessError) as exc:
        files.resolve_inside(str(tmp_path), "data/api-token")
    assert exc.value.status == 403

    with pytest.raises(ValueError, match="data folder"):
        subagent._resolve_inside(tmp_path.resolve(), "data/mcp.json")

    tools = {t.name: t for t in subagent.make_read_only_tools(tmp_path)}
    assert "data/" not in tools["list_files"].invoke({"path": "."})
    assert "tok-secret-999" not in tools["search_text"].invoke({"query": "tok-secret-999"})
    big_res = tools["read_snippet"].invoke({"path": "huge.txt"})
    assert "too large" in big_res


def test_commands_memory_rejects_symlink_agents_md(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE_DATA", encoding="utf-8")
    (proj / "AGENTS.md").symlink_to(outside)
    folders.remember(str(proj))

    client = TestClient(app_mod.app)
    r_get = client.get("/commands/memory", params={"folder": str(proj)})
    assert r_get.status_code == 403

    r_post = client.post("/commands/memory", json={"scope": "project", "folder": str(proj), "content": "pwned"})
    assert r_post.status_code == 403
    assert outside.read_text(encoding="utf-8") == "OUTSIDE_DATA"


def test_security_headers_wrap_host_guard_and_delete_pops_lock():
    from pos import password

    password.reset_limit()
    password.set_password("secret-pass")
    try:
        stranger = TestClient(app_mod.app)
        stranger.cookies.clear()
        r = stranger.get("/")
        assert r.status_code == 401
        assert r.headers.get("x-frame-options") == "DENY"
        assert r.headers.get("x-content-type-options") == "nosniff"
        assert "content-security-policy" in r.headers
    finally:
        password.clear()
        password.reset_limit()

    app_mod.app.state.checkpointer = InMemorySaver()
    tid = "lock-cleanup-session"
    with db.connect() as conn:
        conn.execute("INSERT INTO sessions (id, folder, title) VALUES (?, NULL, 'chat')", (tid,))
    client = TestClient(app_mod.app)
    r = client.delete(f"/sessions/{tid}")
    assert r.status_code == 200
    assert tid not in app_mod._LOCKS


def test_snapshots_exclude_contains_all_secret_patterns():
    from pos import snapshots

    for pattern in (
        ".aws/", ".gnupg/", ".kube/", ".docker/", ".azure/",
        ".pgpass", ".git-credentials", ".npmrc", ".pypirc", ".dockercfg",
        "providers.json", "*.p12", "*.pfx", "id_ecdsa*", "id_dsa*",
    ):
        assert pattern in snapshots._EXCLUDE.splitlines()


def test_head_root_does_not_auto_claim_token(monkeypatch):
    from pos import password

    password.clear()
    monkeypatch.setitem(http_headers._state, "claimed", False)
    stranger = TestClient(app_mod.app)
    stranger.cookies.clear()

    r_head = stranger.head("/")
    assert r_head.status_code == 401
    assert "set-cookie" not in r_head.headers
    assert http_headers._state["claimed"] is False

    r_get = stranger.get("/")
    assert r_get.status_code == 200
    assert "set-cookie" in r_get.headers
    assert http_headers._state["claimed"] is True


def test_folder_chooser_rejects_db_dir_and_hidden_dirs(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    data = root / "pos-data"
    data.mkdir()
    ssh = root / ".ssh"
    ssh.mkdir()
    nested_git = root / "proj" / ".git"
    nested_git.mkdir(parents=True)
    ok_proj = root / "proj"

    monkeypatch.setattr(config, "DEFAULT_ROOT_DIR", str(root))
    monkeypatch.setattr(db, "DB_DIR", data)

    client = TestClient(app_mod.app)
    assert client.post("/fs/choose", json={"path": str(data)}).status_code == 403
    assert client.post("/fs/choose", json={"path": str(ssh)}).status_code == 403
    assert client.post("/fs/choose", json={"path": str(nested_git)}).status_code == 403
    assert client.get("/fs/folders", params={"path": str(data)}).status_code == 403
    assert client.get("/fs/folders", params={"path": str(ssh)}).status_code == 403

    listed = client.get("/fs/folders").json()["folders"]
    names = [f["name"] for f in listed]
    assert "proj" in names
    assert "pos-data" not in names
    assert ".ssh" not in names

    assert client.post("/fs/choose", json={"path": str(ok_proj)}).status_code == 200


def test_discover_auth_server_blocks_private_and_non_http_urls():
    import asyncio
    from pos import mcp_auth

    for bad in (
        "http://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:8000/mcp",
        "http://localhost:8000/mcp",
        "file:///etc/passwd",
        "ftp://example.com/mcp",
    ):
        assert asyncio.run(mcp_auth.discover_auth_server(bad)) is None
