"""Drillhole snapshots through fixed parameterized queries and read-only transactions."""

from __future__ import annotations

from contextlib import closing, contextmanager
import csv
from dataclasses import dataclass
from enum import StrEnum
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Protocol


class SnapshotTemplate(StrEnum):
    COLLARS = 'collars'
    SURVEYS = 'surveys'
    ASSAYS = 'assays'


# Output order and unique ordering keys form part of the export contract.
_QUERIES = {
    SnapshotTemplate.COLLARS: ('collar', ('hole_id', 'x', 'y', 'z', 'max_depth'), ('hole_id',)),
    SnapshotTemplate.SURVEYS: ('survey', ('hole_id', 'depth', 'azimuth', 'dip'), ('hole_id', 'depth')),
    SnapshotTemplate.ASSAYS: ('assay', ('hole_id', 'from_depth', 'to_depth', 'grade'),
                              ('hole_id', 'from_depth', 'to_depth')),
}


class SnapshotError(ValueError):
    pass


class SnapshotDialect(Protocol):
    placeholder: str

    def transaction(self, table: str, columns: tuple[str, ...]): ...


@dataclass(frozen=True)
class SQLiteSnapshot:
    path: Path
    placeholder = '?'

    def __post_init__(self):
        path = Path(self.path).resolve(strict=True)
        if not path.is_file():
            raise SnapshotError('Select a local SQLite database file')
        object.__setattr__(self, 'path', path)

    @contextmanager
    def transaction(self, table, columns):
        # as_uri escapes ?/# etc. No caller-provided SQLite URI or query options.
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, isolation_level=None)) as connection:
            connection.execute('PRAGMA query_only=ON')
            connection.execute('PRAGMA trusted_schema=OFF')
            connection.execute('BEGIN')

            def authorize(action, name, column, database, origin):
                if not origin and (action == sqlite3.SQLITE_SELECT or
                        (action == sqlite3.SQLITE_READ and database == 'main' and name == table and column in columns)):
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            connection.set_authorizer(authorize)
            try:
                with closing(connection.cursor()) as cursor:
                    yield cursor
            finally:
                connection.set_authorizer(None)
                connection.rollback()


class PostgreSQLSnapshot:
    """Adapter for a host-provisioned, read-only DB-API connection factory."""
    placeholder = '%s'

    def __init__(self, connect_readonly):
        if not callable(connect_readonly):
            raise SnapshotError('A configured connection factory is required')
        self._connect = connect_readonly

    @contextmanager
    def transaction(self, table, columns):
        with closing(self._connect()) as connection:
            if connection.autocommit:
                raise SnapshotError('Provision a non-autocommit read-only PostgreSQL session')
            try:
                with closing(connection.cursor()) as setup:
                    setup.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                with closing(connection.cursor(name='surpac_drillhole_snapshot')) as cursor:
                    yield cursor
            finally:
                connection.rollback()


def _identifier(name):
    if type(name) is not str or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,62}', name):
        raise SnapshotError('Invalid provisioned SQL identifier')
    return '"' + name + '"'


class DrillholeSnapshot:
    def __init__(self, dialect: SnapshotDialect, *, tables=None):
        if dialect.placeholder not in ('?', '%s'):
            raise SnapshotError('Unregistered SQL parameter marker')
        self.dialect = dialect
        self._tables = {template: table for template, (table, _, _) in _QUERIES.items()}
        if tables:
            if set(tables) - self._tables.keys():
                raise SnapshotError('Unregistered drillhole template')
            self._tables.update(tables)
        for table in self._tables.values():
            _identifier(table)

    @classmethod
    def open_sqlite(cls, path, *, tables=None):
        return cls(SQLiteSnapshot(Path(path)), tables=tables)

    def _query(self, template, first_hole, last_hole, batch_rows):
        try:
            template = SnapshotTemplate(template)
        except (TypeError, ValueError):
            raise SnapshotError('Select a registered drillhole snapshot template') from None
        if (type(batch_rows) is not int or not 1 <= batch_rows <= 50_000
                or any(value is not None and (type(value) is not str or not value or len(value) > 256
                                              or any(ord(char) < 32 for char in value))
                       for value in (first_hole, last_hole))):
            raise SnapshotError('Invalid hole range or batch size')
        table = self._tables[template]
        _, columns, order = _QUERIES[template]
        query = 'SELECT ' + ', '.join(map(_identifier, columns)) + ' FROM ' + _identifier(table)
        parameters, conditions = [], []
        for symbol, value in (('>=', first_hole), ('<=', last_hole)):
            if value is not None:
                conditions.append(f'"hole_id" {symbol} {self.dialect.placeholder}')
                parameters.append(value)
        if conditions:
            query += ' WHERE ' + ' AND '.join(conditions)
        query += ' ORDER BY ' + ', '.join(map(_identifier, order))
        return table, columns, order, query, tuple(parameters)

    def scan(self, template=SnapshotTemplate.COLLARS, *, first_hole=None, last_hole=None, batch_rows=10_000):
        """Yield batches in key order inside one database snapshot."""
        table, columns, order, query, parameters = self._query(template, first_hole, last_hole, batch_rows)
        order_indexes = tuple(columns.index(name) for name in order)
        previous = None
        try:
            with self.dialect.transaction(table, columns) as cursor:
                cursor.execute(query, parameters)
                while batch := cursor.fetchmany(batch_rows):
                    for row in batch:
                        key = tuple(row[i] for i in order_indexes)
                        if any(value is None for value in key) or key == previous:
                            raise SnapshotError('Missing or duplicate drillhole snapshot key')
                        previous = key
                    yield batch
        except SnapshotError:
            raise
        except Exception:
            # The driver can embed a DSN or supplied input in its errors.
            raise SnapshotError('The selected read-only drillhole snapshot could not be completed') from None

    def export_csv(self, destination, template=SnapshotTemplate.COLLARS, *, first_hole=None, last_hole=None,
                   batch_rows=10_000):
        """Publish one complete ordered snapshot to a fresh file on the same volume."""
        _, columns, _, _, _ = self._query(template, first_hole, last_hole, batch_rows)
        destination = Path(destination)
        temporary = None
        count = 0
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=destination.parent,
                                             prefix='.snapshot-', delete=False) as stream:
                temporary = Path(stream.name)
                writer = csv.writer(stream, lineterminator='\n')
                writer.writerow(columns)
                with closing(self.scan(template, first_hole=first_hole, last_hole=last_hole,
                                       batch_rows=batch_rows)) as batches:
                    for batch in batches:
                        writer.writerows(batch)
                        count += len(batch)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return dict(rows=count, columns=list(columns))
