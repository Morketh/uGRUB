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

    [users]
    zaine = "$6$..."

``[secrets]`` supplies named values for ``{{secret:<name>}}`` tokens; ``[users]``
maps additional operating system accounts to crypt(3) hashes and is expanded by
the ``{{accounts}}`` token into ``useradd``/``usermod``/``chpasswd`` commands.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path

from provisioning.errors import ValidationError

SECRET_TOKEN = re.compile(r"\{\{secret:([a-z0-9][a-z0-9_-]*)\}\}")
ACCOUNTS_TOKEN = "{{accounts}}"
USERNAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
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


def _load_section(repository: Path | None, section_name: str) -> dict[str, str]:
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
        section = data.get(section_name, {})
        if not isinstance(section, Mapping):
            raise ValidationError(f"{path}: [{section_name}] must be a table")
        return {str(key): str(value) for key, value in section.items()}
    return {}


def load_secrets(repository: Path | None = None) -> dict[str, str]:
    """Return the named secrets from the ``[secrets]`` table."""
    return _load_section(repository, "secrets")


def load_users(repository: Path | None = None) -> dict[str, str]:
    """Return additional OS accounts from the ``[users]`` table (name -> hash)."""
    users = _load_section(repository, "users")
    for name in users:
        if not USERNAME.match(name):
            raise ValidationError(f"invalid user name in secrets file: {name!r}")
    return users


def accounts_snippet(users: Mapping[str, str], primary: str = "") -> str:
    """Return the installer commands that create and authorise extra accounts.

    Args:
        users: Account name to crypt(3) hash.
        primary: Account the installer itself creates; it is not created twice,
            but it is still added to the sudo group.

    Returns:
        A ``;`` joined command list suitable for ``preseed/late_command``, or an
        empty string when no accounts are configured.
    """
    parts: list[str] = []
    for name in sorted(users):
        password_hash = users[name]
        if not password_hash.startswith("$"):
            raise ValidationError(f"user {name!r} needs a crypt(3) hash in the secrets file")
        if name != primary:
            # Idempotent on purpose. finish-install can run more than once in a boot
            # (d-i re-enters the menu whenever a step reports itself unconfigured), and
            # a bare useradd exits 9 with "user already exists" on the second pass --
            # which fails finish-install again and puts the installer in a loop instead
            # of finishing. `id -u` makes a re-run a no-op with a zero exit status.
            parts.append(f"in-target sh -c 'id -u {name} >/dev/null 2>&1 || useradd -m -s /bin/bash {name}'")
        parts.append(f"in-target usermod -aG sudo {name}")
        if name != primary:
            # Do not pipe into in-target. It exports DEBCONF_READFD=0, so any
            # db_get executed by chroot_setup reads the hydrated password off
            # stdin as if it were the debconf reply, and confmodule dies on
            # `return "$_db_status"` with "Illegal number: <hash>". That
            # non-zero status is what made finish-install report itself
            # "left unconfigured" and loop instead of rebooting. Writing the
            # hash into the target keeps the pipe inside the target's own
            # shell, where nothing is speaking the debconf protocol.
            parts.append(f"echo '{name}:{password_hash}' > /target/tmp/{name}.pwhash")
            parts.append(f"in-target sh -c 'chpasswd -e < /tmp/{name}.pwhash && rm -f /tmp/{name}.pwhash'")
    return " ; ".join(parts)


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
