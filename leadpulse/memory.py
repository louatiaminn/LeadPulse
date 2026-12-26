"""Lead memory: exact and fuzzy deduplication without heavy dependencies.

The default store is a JSON file. ChromaDB stays optional: if it is
installed, ChromaMemory can be used for semantic checks, but nothing in
the core pipeline requires it.
"""
from __future__ import annotations

import difflib
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from .core import Signal, norm_key, utcnow_iso


def _tokens(text: str) -> set[str]:
    return {t for t in norm_key(text).split() if len(t) > 2}


def similarity(a: Signal, b: Signal) -> float:
    """0..1 similarity from title/company tokens plus sequence ratio."""
    left = norm_key(f"{a.title} {a.company}")
    right = norm_key(f"{b.title} {b.company}")
    if not left or not right:
        return 0.0
    tokens_a, tokens_b = _tokens(left), _tokens(right)
    jaccard = len(tokens_a & tokens_b) / max(1, len(tokens_a | tokens_b))
    ratio = difflib.SequenceMatcher(None, left, right).ratio()
    score = 0.6 * jaccard + 0.4 * ratio
    # Same company plus a very similar title is a repost even if the
    # description changed.
    if norm_key(a.company) and norm_key(a.company) == norm_key(b.company):
        title_ratio = difflib.SequenceMatcher(
            None, norm_key(a.title), norm_key(b.title)).ratio()
        score = max(score, title_ratio)
    return round(score, 4)


class JsonMemory:
    """Persistent seen-lead store with fuzzy duplicate detection."""

    def __init__(self, path: str | Path | None = None,
                 fuzzy_threshold: float = 0.86,
                 retention_days: int = 180) -> None:
        if retention_days < 1:
            raise ValueError("retention_days must be at least 1")
        self.path = Path(path) if path else None
        self.fuzzy_threshold = fuzzy_threshold
        self.retention_days = retention_days
        self.records: dict[str, dict[str, Any]] = {}
        self.load_error = ""
        self.corrupt_backup_path: Path | None = None
        if self.path and self.path.exists():
            self.records = self._read_records(backup_corrupt=True)

    @contextmanager
    def _locked(self):
        """Best-effort POSIX file lock around read-merge-write cycles."""
        if not self.path or fcntl is None:
            yield
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        with lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _backup_corrupt(self) -> Path | None:
        if not self.path or not self.path.exists():
            return None
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = self.path.with_name(
            f"{self.path.name}.corrupt-{stamp}.bak")
        counter = 1
        while backup.exists():
            backup = self.path.with_name(
                f"{self.path.name}.corrupt-{stamp}-{counter}.bak")
            counter += 1
        os.replace(self.path, backup)
        self.corrupt_backup_path = backup
        return backup

    def _read_records(self, backup_corrupt: bool = False) -> dict[str, dict[str, Any]]:
        if not self.path or not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not all(
                    isinstance(v, dict) for v in data.values()):
                raise ValueError("memory file must contain an object of records")
            return data
        except (ValueError, OSError) as exc:
            self.load_error = f"{type(exc).__name__}: {exc}"
            if backup_corrupt:
                self._backup_corrupt()
            return {}

    def _is_expired(self, record: dict[str, Any],
                    now: datetime | None = None) -> bool:
        stamp = record.get("last_seen") or record.get("first_seen") or ""
        try:
            seen = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        except ValueError:
            return False
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        now = now or datetime.now(timezone.utc)
        return seen < now - timedelta(days=self.retention_days)

    def prune_expired(self, now: datetime | None = None) -> int:
        expired = [key for key, record in self.records.items()
                   if self._is_expired(record, now)]
        for key in expired:
            del self.records[key]
        return len(expired)

    def _as_signal(self, record: dict[str, Any]) -> Signal:
        return Signal(
            title=record.get("title", ""), company=record.get("company", ""),
            description=record.get("description", ""),
            source_url=record.get("source_url", ""), id=record.get("id", ""),
        )

    def check(self, signal: Signal) -> dict[str, Any]:
        """Return duplicate verdict without mutating the store."""
        exact = self.records.get(signal.id)
        if exact is not None and not self._is_expired(exact):
            return {"is_duplicate": True, "kind": "exact",
                    "matched_id": signal.id, "similarity": 1.0}
        for record in self.records.values():
            if self._is_expired(record):
                continue
            other = self._as_signal(record)
            if signal.source_url and signal.source_url == other.source_url:
                return {"is_duplicate": True, "kind": "same_url",
                        "matched_id": other.id, "similarity": 1.0}
            sim = similarity(signal, other)
            if sim >= self.fuzzy_threshold:
                return {"is_duplicate": True, "kind": "fuzzy",
                        "matched_id": other.id, "similarity": sim}
        return {"is_duplicate": False, "kind": "", "matched_id": "",
                "similarity": 0.0}

    def remember(self, signal: Signal, score: float | None = None) -> None:
        self.records[signal.id] = {
            "id": signal.id,
            "title": signal.title,
            "company": signal.company,
            "description": signal.description[:1000],
            "source_url": signal.source_url,
            "first_seen": (
                self.records.get(signal.id, {}).get("first_seen", utcnow_iso())
                if signal.id in self.records
                and not self._is_expired(self.records[signal.id])
                else utcnow_iso()),
            "last_seen": utcnow_iso(),
            "last_score": score,
        }

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._locked():
            # Merge records written by another process since this object
            # loaded. Current in-memory records win for the same ID.
            disk_records = self._read_records(backup_corrupt=True)
            merged = {**disk_records, **self.records}
            self.records = merged
            self.prune_expired()
            payload = json.dumps(self.records, indent=2, ensure_ascii=False)
            fd, tmp_name = tempfile.mkstemp(
                prefix=self.path.name + ".", suffix=".tmp",
                dir=str(self.path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self.path)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)

    def __len__(self) -> int:
        return len(self.records)


class ChromaMemory:
    """Optional semantic memory. Requires chromadb to be installed."""

    fuzzy_threshold = 0.86

    def __init__(self, directory: str = "./chroma_db",
                 retention_days: int = 180) -> None:
        self.retention_days = retention_days
        try:
            import chromadb  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "chromadb is not installed. Use JsonMemory, or install "
                "the optional extra: pip install chromadb"
            ) from exc
        client = chromadb.PersistentClient(path=directory)
        self.collection = client.get_or_create_collection(
            name="leadpulse_signals", metadata={"hnsw:space": "cosine"})

    def check(self, signal: Signal, max_distance: float = 0.15) -> dict[str, Any]:
        result = self.collection.query(query_texts=[signal.text], n_results=1)
        distances = (result.get("distances") or [[]])[0]
        ids = (result.get("ids") or [[]])[0]
        if distances and ids and distances[0] < max_distance and ids[0] != signal.id:
            return {"is_duplicate": True, "kind": "semantic",
                    "matched_id": ids[0],
                    "similarity": round(1 - distances[0], 4)}
        return {"is_duplicate": False, "kind": "", "matched_id": "",
                "similarity": 0.0}

    def remember(self, signal: Signal, score: float | None = None) -> None:
        self.collection.upsert(
            documents=[signal.text],
            metadatas=[{"title": signal.title, "company": signal.company,
                        "source_url": signal.source_url,
                        "last_seen": utcnow_iso(),
                        "last_score": -1 if score is None else score}],
            ids=[signal.id])

    def save(self) -> None:
        """Chroma persists on upsert, so there is no separate save step."""
        return None
