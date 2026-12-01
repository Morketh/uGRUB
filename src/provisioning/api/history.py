"""Persistent operation history.

History is an append-only JSONL file in the workspace. It records what happened,
never credentials: no passwords, hashes, keys or authorization tokens.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from pathlib import Path

from provisioning.api.models import OperationRecord, utc_now
from provisioning.errors import ProvisioningError
from provisioning.log import get_logger

LOG = get_logger("api.history")
SECRET_KEYS = ("password", "passwd", "secret", "token", "private_key", "hash")


class OperationHistory:
    """Append-only operation log stored as JSON lines."""

    def __init__(self, path: Path) -> None:
        """Bind the history to a file path.

        Args:
            path: JSONL file used for persistence.
        """
        self.path = path

    def append(self, record: OperationRecord) -> OperationRecord:
        """Append a record and return it.

        Args:
            record: Operation to persist.

        Returns:
            The stored record.

        Raises:
            ProvisioningError: If the record carries a forbidden field.
        """
        self._reject_secrets(record)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record.to_dict(), sort_keys=True) + "\n")
        return record

    def start(self, kind: str, *, target: str = "", summary: str = "", media: tuple[str, ...] = (), profile: str = "", device: str = "") -> OperationRecord:
        """Record the start of an operation.

        Args:
            kind: Operation type.
            target: Deployment target.
            summary: Short description.
            media: Media ids involved.
            profile: Profile id.
            device: Device path.

        Returns:
            The stored running record.
        """
        record = OperationRecord(
            operation_id=f"{utc_now()}-{uuid.uuid4().hex[:6]}",
            kind=kind,
            status="running",
            started=utc_now(),
            target=target,
            summary=summary,
            media=media,
            profile=profile,
            device=device,
        )
        return self.append(record)

    def finish(
        self,
        record: OperationRecord,
        *,
        status: str,
        steps: tuple[str, ...] = (),
        problems: tuple[str, ...] = (),
        recovery: str = "",
        summary: str | None = None,
    ) -> OperationRecord:
        """Record the completion of an operation.

        Args:
            record: Record returned by :meth:`start`.
            status: Final status.
            steps: Executed step descriptions.
            problems: Problems encountered.
            recovery: Recovery report reference.
            summary: Replacement summary.

        Returns:
            The appended completion record.
        """
        finished = replace(
            record,
            status=status,
            finished=utc_now(),
            steps=steps,
            problems=problems,
            recovery=recovery,
            summary=summary if summary is not None else record.summary,
        )
        return self.append(finished)

    def list(self, limit: int = 50) -> list[OperationRecord]:
        """Return the most recent records, newest first.

        Args:
            limit: Maximum number of records.

        Returns:
            Parsed records; malformed lines are skipped.
        """
        if not self.path.is_file():
            return []
        by_operation: dict[str, OperationRecord] = {}
        for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = OperationRecord.from_dict(json.loads(line))
            except json.JSONDecodeError:
                LOG.warning("skipping malformed history line", extra={"path": str(self.path)})
                continue
            by_operation[record.operation_id] = record
        records = sorted(by_operation.values(), key=lambda item: (item.started, item.operation_id), reverse=True)
        return records[:limit]

    def _reject_secrets(self, record: OperationRecord) -> None:
        """Refuse to persist anything that looks like credential material."""
        blob = json.dumps(record.to_dict()).lower()
        for key in SECRET_KEYS:
            if key in blob:
                raise ProvisioningError(f"operation history refuses to store field {key!r}")
