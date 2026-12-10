import pytest

from trip_planner.config import ConfigError, load_config


def write(tmp_path, text):
    path = tmp_path / "c.toml"
    path.write_text(text)
    return str(path)


def test_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    config = load_config(env={})
    assert config.agent("flight").model == "claude-opus-5-5" and config.agent("intake").effort == "low"


def test_override_one_agent(tmp_path):
    path = write(tmp_path, '[agents.stay]\nmodel = "claude-sonnet-5-5"\neffort = "high"\n')
    config = load_config(path, env={"TRIP_PLANNER_DB": "/tmp/x.db"})
    assert config.agent("stay").model == "claude-sonnet-5-5" and config.agent("stay").effort == "high"
    assert config.agent("flight").model == "claude-opus-5-5" and config.storage.db_path == "/tmp/x.db"


@pytest.mark.parametrize("text,key", [
    ("[api]\nretries = 1\n", "api.retries"),
    ('[models]\ndefault = "gpt"\n', "models.default"),
    ('[agents.flight]\neffort = "huge"\n', "agents.flight.effort"),
])
def test_errors_name_the_key(tmp_path, text, key):
    with pytest.raises(ConfigError, match=key):
        load_config(write(tmp_path, text), env={})
