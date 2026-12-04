"""Daedalus — a personal, self-developing Telegram agent on the protocore core."""

from importlib.metadata import PackageNotFoundError, version

__version__ = "0.1.0"

CORE_DISTRIBUTION = "protocore-rust"
"""The distribution the agent core is installed from. The core is a pinned dependency, not a checkout:
what this process runs on is the version of this distribution in its environment."""


def core_version() -> str:
    """The installed core's version, or an empty string where the environment has no record of it."""
    try:
        return version(CORE_DISTRIBUTION)
    except PackageNotFoundError:
        return ""
