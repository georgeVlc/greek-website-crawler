"""Verify the installed source tree cannot accidentally contain a nested project."""

from pathlib import Path
import importlib


def test_source_directory_has_only_the_python_package():
    """The project must live at root and Python modules directly in src/greekcrawler."""
    root = Path(__file__).resolve().parents[1]
    assert (root / "pyproject.toml").is_file()
    assert (root / "config" / "project.yaml").is_file()
    assert (root / "src" / "greekcrawler" / "greek.py").is_file()
    assert (root / "src" / "greekcrawler" / "urls.py").is_file()
    assert not (root / "src" / "greekcrawler" / "src").exists()
    assert not (root / "src" / "greekcrawler" / "pyproject.toml").exists()


def test_installed_package_exposes_real_source_modules():
    """This detects the exact ModuleNotFoundError from a nested source folder."""
    for module in ("greekcrawler.greek", "greekcrawler.urls", "greekcrawler.results"):
        assert importlib.import_module(module).__file__.endswith(".py")
