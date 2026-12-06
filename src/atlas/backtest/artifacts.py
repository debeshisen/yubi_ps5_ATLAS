"""Atomic, immutable storage for deterministic backtest run artifacts."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Protocol


class _Artifact(Protocol):
    run: object

    def to_json(self) -> str: ...


@dataclass(frozen=True)
class PersistedArtifact:
    run_id: str
    path: Path
    sha256: str


class RunArtifactStore:
    """Store one canonical JSON artifact per run ID without overwriting.

    A staging directory is fully written and fsynced before it is atomically
    renamed into place. The detached digest is over the exact artifact bytes;
    filesystem timestamps remain operational metadata and are not in that digest.
    """

    def __init__(self, root: str | Path):
        self.root = Path(root)

    @staticmethod
    def _key(run_id: str) -> str:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be non-empty")
        return sha256(run_id.encode("utf-8")).hexdigest()

    def path_for(self, run_id: str) -> Path:
        """Return the deterministic storage path without reading or creating it."""
        return self.root / self._key(run_id) / "run.json"

    def persist(self, artifact: _Artifact) -> PersistedArtifact:
        run_id = getattr(getattr(artifact, "run", None), "run_id", None)
        if not isinstance(run_id, str) or not run_id.strip():
            raise TypeError("artifact must expose a non-empty run.run_id")
        encoded = artifact.to_json().encode("utf-8")
        digest = sha256(encoded).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.root / self._key(run_id)
        if target.exists():
            raise FileExistsError(f"run artifact already exists for run ID {run_id!r}")
        stage = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root))
        try:
            artifact_path = stage / "run.json"
            with artifact_path.open("xb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            with (stage / "run.sha256").open("x", encoding="ascii", newline="\n") as stream:
                stream.write(digest + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.rename(stage, target)
            except FileExistsError as exc:
                raise FileExistsError(f"run artifact already exists for run ID {run_id!r}") from exc
        except Exception:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)
            raise
        return PersistedArtifact(run_id, target / "run.json", digest)

    @classmethod
    def read_verified(cls, artifact_path: str | Path) -> tuple[dict, str]:
        path = Path(artifact_path)
        if not path.is_file():
            raise FileNotFoundError(path)
        sidecar = path.with_name("run.sha256")
        if not sidecar.is_file():
            raise FileNotFoundError(sidecar)
        raw = path.read_bytes()
        claimed = sidecar.read_text(encoding="ascii").strip().lower()
        actual = sha256(raw).hexdigest()
        if claimed != actual:
            raise ValueError("persisted artifact SHA-256 does not match its detached digest")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("persisted run artifact root must be a JSON object")
        return value, actual

