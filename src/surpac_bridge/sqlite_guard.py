"""Require a fixed SQLite runtime before enabling concurrent WAL use."""
import sqlite3

RECOMMENDED_MINIMUM = (3, 51, 3)


def sqlite_wal_safety_report():
    version = sqlite3.sqlite_version_info
    fixed = (version >= RECOMMENDED_MINIMUM
             or (3, 50, 7) <= version < (3, 51, 0)
             or (3, 44, 6) <= version < (3, 45, 0))
    return {
        'version': '.'.join(map(str, version)),
        'version_info': list(version),
        'wal_reset_bug_fixed': fixed,
        'safe_for_multi_connection_wal': fixed,
        'recommended_minimum_version': '.'.join(map(str, RECOMMENDED_MINIMUM)),
        'single_writer_required': True,
        'wal_constraints': 'Serialize writes and checkpoints through one writer, including on a fixed SQLite runtime.',
    }


def require_wal_safe_sqlite(multi_connection=True):
    """Fail before enabling WAL if multiple connections may use an affected build."""
    report = sqlite_wal_safety_report()
    if multi_connection and not report['safe_for_multi_connection_wal']:
        raise RuntimeError(f"SQLite {report['version']} is unsafe for multi-connection WAL. "
                           f"Use SQLite {report['recommended_minimum_version']}+, a supported fix backport, "
                           "or rollback journaling.")
