"""Optional, call-time import-safe PostgreSQL adapter for :class:`WorkspaceStore` (#3048)."""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

from app.workspace.store import _SqlWorkspaceStoreBase


def connect_postgres(dsn: str) -> Any:
    """Open a PostgreSQL connection via optional ``psycopg`` (call-time import-safe)."""
    try:
        psycopg = importlib.import_module("psycopg")
    except ImportError as exc:
        raise ImportError(
            "PostgresWorkspaceStore requires the optional 'psycopg' package. "
            "Install it (e.g. pip install 'psycopg[binary]') or use SqliteWorkspaceStore."
        ) from exc
    return psycopg.connect(dsn)


class PostgresWorkspaceStore(_SqlWorkspaceStoreBase):
    """PostgreSQL DBAPI-2 implementation of :class:`WorkspaceStore`."""

    _placeholder = "%s"

    def __init__(
        self,
        dsn: Optional[str] = None,
        *,
        connection_factory: Optional[Callable[[], Any]] = None,
        init_schema: bool = True,
    ) -> None:
        super().__init__()
        if connection_factory is not None:
            self._conn = connection_factory()
        elif dsn is not None:
            self._conn = connect_postgres(dsn)
        else:
            raise ValueError("Provide either 'dsn' or 'connection_factory'")
        if init_schema:
            self._run_migrations()

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            finally:
                cur.close()

    @contextmanager
    def _read_cursor(self) -> Iterator[Any]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
            finally:
                cur.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "PostgresWorkspaceStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
