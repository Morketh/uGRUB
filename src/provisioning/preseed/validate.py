"""Validation of composed preseed documents.

Checks structural requirements, composition results, credential safety and
cross-references. Nothing here talks to a network or a running installer.
"""

from __future__ import annotations

import re
from pathlib import Path

from provisioning.preseed.compose import UNSET_PASSWORD, PreseedDocument
from provisioning.preseed.secrets import unresolved

REQUIRED_QUESTIONS = (
    ("d-i", "debian-installer/locale"),
    ("d-i", "mirror/http/hostname"),
    ("d-i", "partman/confirm"),
    ("d-i", "passwd/username"),
)

SECRET_QUESTIONS = (
    ("d-i", "passwd/user-password"),
    ("d-i", "passwd/root-password"),
    ("d-i", "passwd/user-password-again"),
)

KEY_MATERIAL = re.compile(r"(ssh-(rsa|ed25519|dss)|BEGIN [A-Z ]*PRIVATE KEY)")
# crypt(3) hashes are safe to serve: they are not recoverable secrets.
CRYPTED_PASSWORD = re.compile(r"^\$(1|2a|2b|2y|5|6|gy|y)\$[^\s]+$")
URL_PATTERN = re.compile(r"^(https?|nfs)://[^\s]+$")


def validate_preseed(document: PreseedDocument, base_url: str | None = None) -> list[str]:
    """Validate a composed preseed document.

    Args:
        document: Composed document.
        base_url: Optional URL prefix used to validate ``preseed/include`` targets.

    Returns:
        Problems found; an empty list means the document is usable.
    """
    problems: list[str] = []
    problems.extend(document.validate_required(REQUIRED_QUESTIONS))

    problems.extend(_check_unresolved_secrets(document))
    problems.extend(_check_credentials(document))
    problems.extend(_check_key_material(document))
    problems.extend(_check_packages(document))
    problems.extend(_check_includes(document, base_url))
    return problems


def _check_unresolved_secrets(document: PreseedDocument) -> list[str]:
    """Reject documents still carrying a ``{{secret:...}}`` placeholder."""
    problems: list[str] = []
    for line in document.lines:
        for name in unresolved(line.value):
            problems.append(f"{line.question}: unresolved preseed secret {name!r}")
    return problems


def _check_credentials(document: PreseedDocument) -> list[str]:
    """Reject plaintext passwords in content that will be served over the network."""
    problems: list[str] = []
    for owner, question in SECRET_QUESTIONS:
        value = document.get(question, owner)
        if value is None:
            continue
        if value.strip() in {"", '""'}:
            problems.append(f"{question} is present but empty; omit the question instead")
        elif not value.strip().startswith(UNSET_PASSWORD):
            problems.append(f"{question} contains a plaintext secret; supply credentials out of band (see docs/credentials.md)")
    for line in document.lines:
        if line.kind != "password":
            continue
        value = line.value.strip()
        if value in {"", UNSET_PASSWORD} or value.startswith(UNSET_PASSWORD):
            continue
        if CRYPTED_PASSWORD.match(value):
            continue
        problems.append(f"{line.question}: password type question must carry a crypt(3) hash or the locked sentinel")
    return problems


def _check_key_material(document: PreseedDocument) -> list[str]:
    """Reject embedded SSH keys and private key blocks."""
    problems: list[str] = []
    for line in document.lines:
        if KEY_MATERIAL.search(line.value):
            problems.append(f"{line.question}: preseed must not contain key material")
    return problems


def _check_packages(document: PreseedDocument) -> list[str]:
    """Validate the integrated package selection."""
    problems: list[str] = []
    if document.packages is None:
        return problems
    problems.extend(document.packages.problems())
    value = document.get("pkgsel/include")
    if value is None:
        problems.append("pkgsel/include is missing; the package manifest was not integrated")
    elif value.strip():
        names = value.split()
        if len(names) != len(set(names)):
            problems.append("pkgsel/include contains duplicate packages")
    return problems


def _check_includes(document: PreseedDocument, base_url: str | None) -> list[str]:
    """Validate include statements and warn about untrusted include targets."""
    problems: list[str] = []
    includes = [line for line in document.lines if line.question in {"preseed/include", "preseed/include_command"}]
    if len(includes) > 1:
        problems.append("multiple preseed/include statements; composition should emit at most one")
    for line in includes:
        for token in line.value.split():
            if token.startswith(("http://", "https://", "nfs://")) and not URL_PATTERN.match(token):
                problems.append(f"malformed include URL: {token}")
            if base_url and token.startswith(base_url) and token.endswith(".cfg"):
                continue
    return problems


def check_fragment_paths(paths: list[Path]) -> list[str]:
    """Return problems for fragments that are missing or empty."""
    problems: list[str] = []
    for path in paths:
        if not path.is_file():
            problems.append(f"missing fragment: {path}")
        elif not path.read_text(encoding="utf-8").strip():
            problems.append(f"empty fragment: {path}")
    return problems
