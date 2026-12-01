"""Out-of-band secrets for composed preseed files.

A preseed is served over the network and generated into a content store, so it
must never carry credential material in the repository. Fragments reference named
secrets with ``{{secret:<name>}}`` and the composer substitutes values read from a
file that lives outside the checkout.

Lookup order:
    1. ``$UGRUB_SECRETS``
    2. ``<repository>/.ugrpc-secrets.toml`` (git-ignored)
    3. ``~/.config/ugrpc/secrets.toml``

File format::

    [secrets]
    admiral_password_hash = "$6$..."
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path

from provisioning.errors import ValidationError

SECRET_TOKEN = re.compile(r"\{\{secret:([a-z0-9][a-z0-9_-]*)\}\}")
DEFAULT_FILENAME = ".ugrpc-secrets.toml"
USER_PATH = Path("~/.config/ugrpc/secrets.toml")


def candidate_paths(repository: Path | None = None) -> list[Path]:
    """Return the paths searched for a secrets file, most specific first."""
    paths: list[Path] = []
    configured = os.environ.get("UGRUB_SECRETS", "").strip()
    if configured:
        paths.append(Path(configured).expanduser())
    if repository is not None:
        paths.append(Path(repository) / DEFAULT_FILENAME)
    paths.append(USER_PATH.expanduser())
    return paths


def load_secrets(repository: Path | None = None) -> dict[str, str]:
    """Return the configured secrets, or an empty mapping when no file exists.

    Raises:
        ValidationError: If the file exists but cannot be parsed.
    """
    for path in candidate_paths(repository):
        if not path.is_file():
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ValidationError(f"cannot read secrets file {path}: {exc}") from exc
        section = data.get("secrets", {})
        if not isinstance(section, Mapping):
            raise ValidationError(f"{path}: [secrets] must be a table")
        return {str(key): str(value) for key, value in section.items()}
    return {}


def resolve(text: str, secrets: Mapping[str, str], *, where: str = "") -> str:
    """Substitute ``{{secret:name}}`` tokens in one value.

    Args:
        text: Value that may contain tokens.
        secrets: Secret values keyed by name.
        where: Human readable location used in the error message.

    Returns:
        The substituted value.

    Raises:
        ValidationError: If a referenced secret is not configured. The message
            names the secret but never prints the value of any other secret.
    """
    missing: list[str] = []

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        value = secrets.get(name)
        if value is None:
            missing.append(name)
            return match.group(0)
        return value

    resolved = SECRET_TOKEN.sub(replace, text)
    if missing:
        location = f" ({where})" if where else ""
        names = ", ".join(sorted(set(missing)))
        raise ValidationError(
            f"preseed secret not configured: {names}{location}; set UGRUB_SECRETS or write ~/.config/ugrpc/secrets.toml"
        )
    return resolved


def unresolved(text: str) -> list[str]:
    """Return the secret names still present in a value."""
    return SECRET_TOKEN.findall(text)
