"""Tests for CLI flags, folder argument, and local-server auto-detection."""

from __future__ import annotations

import pytest

from pos import cli


def _parse(*argv: str):
    return cli._build_parser().parse_args(list(argv))


def test_explicit_flags_override_everything():
    assert cli._resolve_local_url(_parse("--llama"), env={}, file_env={}, probe=lambda _: False) == (
        cli.LLAMA_CPP_URL,
        "llama.cpp (--llama)",
    )
    assert cli._resolve_local_url(_parse("--lmstudio"), env={}, file_env={}, probe=lambda _: False) == (
        cli.LMSTUDIO_URL,
        "LM Studio (--lmstudio)",
    )
    assert cli._resolve_local_url(
        _parse("--url", "http://127.0.0.1:9999/v1"), env={}, file_env={}, probe=lambda _: False
    ) == (
        "http://127.0.0.1:9999/v1",
        "from --url",
    )


def test_server_flags_are_mutually_exclusive():
    with pytest.raises(SystemExit):
        _parse("--llama", "--lmstudio")
    with pytest.raises(SystemExit):
        _parse("--llama", "--url", "http://127.0.0.1:9999/v1")


def test_explicit_shell_env_var_is_respected_without_probing():
    probed: list[str] = []
    result = cli._resolve_local_url(
        _parse(),
        env={"LMSTUDIO_BASE_URL": "http://127.0.0.1:7777/v1"},
        file_env={},
        probe=lambda u: (probed.append(u), True)[1],
    )
    assert result == (None, None)
    assert probed == []


def test_auto_detects_llama_cpp_when_lmstudio_not_running():
    running = {cli.LLAMA_CPP_URL}
    result = cli._resolve_local_url(
        _parse(),
        env={},
        file_env={"LMSTUDIO_BASE_URL": cli.LMSTUDIO_URL},
        probe=lambda u: u in running,
    )
    assert result == (cli.LLAMA_CPP_URL, "auto-detected llama.cpp")


def test_auto_detects_lmstudio_when_nothing_configured():
    running = {cli.LMSTUDIO_URL}
    result = cli._resolve_local_url(
        _parse(),
        env={},
        file_env={},
        probe=lambda u: u in running,
    )
    assert result == (cli.LMSTUDIO_URL, "auto-detected LM Studio")


def test_keeps_reachable_dotenv_local_url():
    custom = "http://127.0.0.1:5555/v1"
    result = cli._resolve_local_url(
        _parse(),
        env={},
        file_env={"LMSTUDIO_BASE_URL": custom},
        probe=lambda u: u == custom,
    )
    assert result == (None, None)


def test_does_not_override_cloud_only_config():
    probed: list[str] = []
    result = cli._resolve_local_url(
        _parse(),
        env={},
        file_env={"OPENAI_API_KEY": "sk-test"},
        probe=lambda u: (probed.append(u), True)[1],
    )
    assert result == (None, None)
    assert probed == []


def test_folder_positional_argument():
    args = _parse("/tmp", "--llama", "--port", "9001")
    assert args.folder == "/tmp"
    assert args.llama is True
    assert args.port == 9001
