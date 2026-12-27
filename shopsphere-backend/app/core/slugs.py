"""URL-safe slug generation and validation helpers."""

import re
import unicodedata

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_VALID_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def slugify(value: str) -> str:
    """Convert arbitrary text into a lowercase, hyphen-separated URL slug."""
    normalized = (
        unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    )
    slug = _NON_ALNUM_RE.sub("-", normalized.lower()).strip("-")
    if not slug:
        raise ValueError("Value must contain at least one alphanumeric character.")
    return slug


def is_valid_slug(value: str) -> bool:
    """Return True if ``value`` is already a safe URL-friendly slug."""
    return bool(_VALID_SLUG_RE.fullmatch(value))


def escape_like_pattern(value: str) -> str:
    """Escape SQL LIKE wildcard characters so searches treat them literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
