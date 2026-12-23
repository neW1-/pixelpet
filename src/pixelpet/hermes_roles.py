"""Canonical names for the configured Hermes role profiles.

Hermes identifies a profile in several spellings: the profile directory name
(``engineer``), the theme name (``hermes-engineer``), the default profile's
gateway names (``default``, ``main`` and the literal ``main~`` marker) and
whatever case or surrounding whitespace a caller happens to use. Everything
that selects role artwork or prints an agent name goes through this module so
those spellings cannot silently disagree.
"""
from __future__ import annotations

from .config import HERMES_THEMES

DEFAULT_ROLE = "hermes"
ROLE_PREFIX = "hermes-"
# Role suffixes with artwork: the default profile plus each ``hermes-<role>`` theme.
HERMES_ROLES: tuple[str, ...] = (
    DEFAULT_ROLE,
    *(theme[len(ROLE_PREFIX):] for theme in HERMES_THEMES if theme.startswith(ROLE_PREFIX)),
)
# Spellings of the default profile: its own name plus the gateway's aliases.
DEFAULT_NAMES = frozenset({"", "hermes", "default", "main"})


def _cleaned(name: object) -> str:
    role = str(name or "").strip().rstrip("~").strip()
    if role.lower().startswith(ROLE_PREFIX):
        role = role[len(ROLE_PREFIX):].strip()
    return role


def canonical_hermes_role(name: object) -> str:
    """Lowercase a profile/theme spelling, dropping ``hermes-`` and a trailing ``~``."""
    role = _cleaned(name).lower()
    return DEFAULT_ROLE if role in DEFAULT_NAMES else role


def configured_hermes_role(name: object) -> str | None:
    """The configured role suffix for a spelling, or None when it is unknown."""
    role = canonical_hermes_role(name)
    return role if role in HERMES_ROLES else None


def normalize_hermes_role(name: object) -> str:
    """A configured role suffix; unknown names fall back to the Hermes role."""
    return configured_hermes_role(name) or DEFAULT_ROLE


def hermes_profile_name(name: object) -> str:
    """Display name for a profile: ``Hermes`` for the default, a canonical role otherwise.

    Configured roles are lowercase profile names; an unconfigured profile keeps
    its own spelling so a custom profile is still recognizable.
    """
    role = canonical_hermes_role(name)
    if role == DEFAULT_ROLE:
        return "Hermes"
    return configured_hermes_role(role) or _cleaned(name) or DEFAULT_ROLE
