"""Reuse SHA-256 only while the file's observed identity is unchanged."""
from collections import OrderedDict
import hashlib
import os
from pathlib import Path
from threading import Lock


def _fingerprint(stat):
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


class FileFingerprintCache:
    def __init__(self, max_entries=2048, *, min_cache_bytes=0):
        self._entries = OrderedDict()
        self._max_entries = max_entries
        self._min_cache_bytes = min_cache_bytes
        self._lock = Lock()

    def read(self, path):
        path = Path(path).resolve(strict=True)
        key = os.path.normcase(str(path))
        with self._lock:
            for _ in range(2):
                before = _fingerprint(path.stat())
                cacheable = before[0] >= self._min_cache_bytes
                cached = self._entries.get(key) if cacheable else None
                if cached is not None and cached[:3] == before:
                    self._entries.move_to_end(key)
                    return cached[0], cached[3]
                with path.open('rb') as stream:
                    if _fingerprint(os.fstat(stream.fileno())) != before:
                        continue
                    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                    after = _fingerprint(os.fstat(stream.fileno()))
                if before != after or before != _fingerprint(path.stat()):
                    continue
                if cacheable:
                    self._entries[key] = (*before, digest)
                    self._entries.move_to_end(key)
                    if len(self._entries) > self._max_entries:
                        self._entries.popitem(last=False)
                else:
                    self._entries.pop(key, None)
                return before[0], digest
        raise OSError(f'File changed while hashing: {path}')
