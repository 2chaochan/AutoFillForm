from dataclasses import replace

import pytest

from fill_agent.cli import main
from fill_agent.config import Settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    import os

    for key in os.environ:
        if key.startswith("FILL_AGENT_"):
            monkeypatch.delenv(key)


def test_env_overrides_and_secret_repr(monkeypatch):
    monkeypatch.setenv("FILL_AGENT_API_KEY", "test-secret")
    monkeypatch.setenv("FILL_AGENT_MAX_ITERATIONS", "12")
    settings = Settings.from_env()
    settings.validate()
    assert settings.max_iterations == 12
    assert "test-secret" not in repr(settings)


@pytest.mark.parametrize(
    "changes",
    [
        {"api_key": "xxx"},
        {"base_url": "xxx"},
        {"model": ""},
        {"max_iterations": 0},
        {"compact_max_messages": 2},
        {"db_path": ""},
        {"skills_dir": "nonexistent-skills-directory"},
    ],
)
def test_invalid_settings(changes):
    with pytest.raises(ValueError):
        replace(Settings(api_key="test"), **changes).validate()


def test_invalid_integer(monkeypatch):
    monkeypatch.setenv("FILL_AGENT_MAX_ITERATIONS", "abc")
    with pytest.raises(ValueError, match="必须是整数"):
        Settings.from_env()


def test_cli_fails_before_creating_runtime_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2
    assert not list(tmp_path.iterdir())


def test_env_file_does_not_override_environment(tmp_path, monkeypatch):
    env = tmp_path / "test.env"
    env.write_text("FILL_AGENT_API_KEY=from-file\n", encoding="utf-8")
    monkeypatch.setenv("FILL_AGENT_API_KEY", "xxx")
    with pytest.raises(SystemExit) as exc:
        main(["--env-file", str(env)])
    assert exc.value.code == 2
