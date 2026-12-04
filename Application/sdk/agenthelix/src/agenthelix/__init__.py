"""Agent Helix CLI and SDK."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("agenthelix")     # one source: pyproject.toml's version, so `helix --version` never drifts
except PackageNotFoundError:                # running from a source checkout that was never installed
    __version__ = "0.0.0+source"
