"""Keep the shared config path and simple CLI independent of terminal location."""

from greekcrawler.config import CONFIG_FILE, load_config
from greekcrawler.cli import parse_worker


def test_team_config_loads_from_any_working_directory(tmp_path, monkeypatch):
    """Loading the shared YAML must not depend on running commands from src/ or root."""
    monkeypatch.chdir(tmp_path)
    config = load_config()
    assert CONFIG_FILE.name == "project.yaml"
    assert config["qualification"]["min_greek_word_share"] == 0.5


def test_one_worker_argument_replaces_multiple_shard_options():
    """A compact worker ID encodes both the index and number of workers."""
    assert parse_worker("0/2") == (0, 2)
    assert parse_worker("1/2") == (1, 2)
