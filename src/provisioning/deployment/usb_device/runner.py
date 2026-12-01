"""Command execution abstraction.

Every external command goes through :class:`CommandRunner`, which takes an
argument vector and never a shell string. Tests substitute a fake runner, so no
test can touch a real block device.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class CommandResult:
    """Outcome of one external command.

    Attributes:
        argv: The argument vector that was executed.
        exit_code: Process exit status.
        stdout: Captured standard output.
        stderr: Captured standard error.
    """

    argv: tuple[str, ...]
    exit_code: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        """Return whether the command exited successfully."""
        return self.exit_code == 0

    def failure_reason(self) -> str:
        """Return a one line description suitable for a failure report."""
        detail = (self.stderr or self.stdout).strip().splitlines()
        first = detail[0] if detail else "no output"
        return f"{' '.join(self.argv)} exited {self.exit_code}: {first}"


class CommandRunner(Protocol):
    """Protocol implemented by every command runner."""

    def run(self, argv: Sequence[str], *, timeout: int = 300, stdin_text: str | None = None) -> CommandResult:
        """Execute an argument vector and return its result.

        Args:
            argv: Command and arguments.
            timeout: Seconds to wait before aborting the command.
            stdin_text: Optional text fed to standard input.
        """
        ...


class SubprocessRunner:
    """Production runner backed by :mod:`subprocess` with no shell involved."""

    def run(self, argv: Sequence[str], *, timeout: int = 300, stdin_text: str | None = None) -> CommandResult:
        """Execute an argument vector.

        Args:
            argv: Command and arguments.
            timeout: Seconds to wait before aborting the command.
            stdin_text: Optional text fed to standard input, used for fdisk scripts.

        Returns:
            The captured result.
        """
        try:
            completed = subprocess.run(
                list(argv),
                capture_output=True,
                text=True,
                timeout=timeout,
                input=stdin_text,
                check=False,
            )
        except FileNotFoundError as exc:
            return CommandResult(argv=tuple(argv), exit_code=127, stdout="", stderr=str(exc))
        except subprocess.TimeoutExpired as exc:
            return CommandResult(argv=tuple(argv), exit_code=124, stdout="", stderr=f"timed out after {exc.timeout}s")
        return CommandResult(argv=tuple(argv), exit_code=completed.returncode, stdout=completed.stdout, stderr=completed.stderr)
