"""Surpac Official Offline HTML Help Library.

Provides offline indexing, full-text search, and bounded citation reading
for Dassault Systemes GEOVIA Surpac reference documentation.
Stdlib-only, portable, secure against path traversal and symlink escapes.
"""
from __future__ import annotations

import datetime
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

# Domain-specific mapping from Chinese mining/geological terms to English search terms.
# Does not claim a Chinese manual exists or invoke online translation.
CHINESE_SEARCH_ALIASES: dict[str, list[str]] = {
    # Drillhole database and survey
    "钻孔": ["drillhole", "drillholes"],
    "钻探": ["drillhole", "drilling"],
    "孔": ["drillhole"],
    "测斜": ["survey"],
    "方位角": ["azimuth"],
    "倾角": ["dip"],
    "井斜": ["survey", "dip"],
    "岩性": ["lithology"],
    "化验": ["assay"],
    "品位": ["assay", "grade"],
    "复合样": ["composite"],
    "组合样": ["composite"],
    "复合": ["composite"],
    "组合": ["composite"],
    "边界品位": ["cutoff", "cut-off"],
    "截止品位": ["cutoff"],
    "截断品位": ["cutoff"],
    "截断": ["cutoff"],
    "底标高": ["collar"],
    "孔口": ["collar"],
    # Macros and SCL/Tcl automation
    "宏": ["macro", "macros"],
    "脚本": ["script", "scripts", "scl", "tcl"],
    "命令": ["command", "scl"],
    "关键字": ["keyword", "keywords"],
    "回放": ["playback"],
    "录制": ["record"],
    # Estimation and Geostatistics
    "克里金": ["kriging"],
    "克里格": ["kriging"],
    "变异函数": ["variogram"],
    "反距离": ["inverse", "distance", "idw"],
    "距离幂反比": ["inverse", "distance", "idw"],
    "各向异性": ["anisotropy"],
    "块体模型": ["block", "model"],
    "块体": ["block", "model"],
    "块段": ["block"],
    "模型": ["model"],
    # Strings, Surfaces and Solids
    "线串": ["string"],
    "线": ["string"],
    "实体": ["solid", "dtm", "trimesh"],
    "三维实体": ["solid", "trimesh"],
    "闭合": ["closed", "solid"],
    "表面": ["surface", "dtm"],
    "地形": ["terrain", "dtm", "surface"],
    "数字地形": ["dtm", "digital", "terrain"],
    "等高线": ["contour", "contours"],
    "断层": ["fault"],
    "剖面": ["section"],
    "切割": ["cut", "section"],
    # Open pit and underground mining
    "采矿": ["mining"],
    "台阶": ["bench"],
    "露天": ["open", "pit"],
    "边坡": ["slope"],
    # CAD, Layers and Data
    "数字化": ["digitise", "digitize"],
    "属性": ["attribute"],
    "图层": ["layer"],
    "数据库": ["database"],
    "导入": ["import"],
    "导出": ["export"],
    "坐标": ["coordinate", "coordinates"],
    "高程": ["elevation"],
}


class CleanHTMLParser(HTMLParser):
    """Extracts human title, headings, and clean plaintext lines from HTML.

    Skips scripts, styles, noscript, iframes, templates, and navigation/shell clutter
    common in MadCap WebHelp and generated documentation.
    """

    ALWAYS_SKIP_TAGS = {"script", "style", "noscript", "iframe", "svg", "canvas", "template"}
    BLOCK_TAGS = {
        "p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "div",
        "blockquote", "pre", "section", "article", "header", "footer", "aside"
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: str = ""
        self.headings: list[dict[str, str]] = []
        self.lines: list[str] = []
        self._current_line: list[str] = []
        self._in_title: bool = False
        self._in_heading: bool = False
        self._current_heading_tag: str = ""
        self._current_heading_text: list[str] = []
        self._skip_stack: list[str] = []

    def _flush_line(self) -> None:
        raw = " ".join(self._current_line).strip()
        if raw:
            # Replace non-breaking spaces and normalize consecutive whitespace
            cleaned = " ".join(raw.replace("\xa0", " ").split())
            if cleaned:
                self.lines.append(cleaned)
        self._current_line = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attr_dict = {k.lower(): (v or "") for k, v in attrs}

        # Detect elements to skip entirely along with their children
        should_skip = False
        if tag_lower in self.ALWAYS_SKIP_TAGS:
            should_skip = True
        else:
            cls = attr_dict.get("class", "")
            elem_id = attr_dict.get("id", "")
            if (
                "MCWebHelpFramesetLink" in cls
                or "MCBreadcrumbsBox" in cls
                or elem_id in ("banner", "top_spacing", "main_menu", "headerright", "main_headimg", "headerImg")
            ):
                should_skip = True

        if should_skip or self._skip_stack:
            self._skip_stack.append(tag_lower)
            return

        if tag_lower in self.BLOCK_TAGS or tag_lower == "br":
            self._flush_line()

        if tag_lower == "title":
            self._in_title = True
        elif tag_lower in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._in_heading = True
            self._current_heading_tag = tag_lower
            self._current_heading_text = []

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if self._skip_stack:
            if self._skip_stack[-1] == tag_lower:
                self._skip_stack.pop()
            else:
                for i in range(len(self._skip_stack) - 1, -1, -1):
                    if self._skip_stack[i] == tag_lower:
                        self._skip_stack = self._skip_stack[:i]
                        break
            return

        if tag_lower in self.BLOCK_TAGS:
            self._flush_line()

        if tag_lower == "title":
            self._in_title = False
        elif tag_lower in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._in_heading = False
            h_text = " ".join(self._current_heading_text).strip()
            if h_text:
                cleaned_h = " ".join(h_text.replace("\xa0", " ").split())
                if cleaned_h:
                    self.headings.append({"tag": self._current_heading_tag, "text": cleaned_h})
            self._current_heading_text = []
            self._current_heading_tag = ""

    def handle_data(self, data: str) -> None:
        if self._skip_stack:
            return
        if self._in_title:
            clean_t = data.strip().replace("\xa0", " ")
            if clean_t:
                self.title = (self.title + " " + clean_t).strip()
            return

        clean = data.strip()
        if not clean:
            return
        if self._in_heading:
            self._current_heading_text.append(clean)
        self._current_line.append(clean)

    def close(self) -> None:
        super().close()
        self._flush_line()


def read_html_file(file_path: Path, raw_bytes: bytes | None = None) -> str:
    """Reads HTML file content with robust charset detection (BOM, declared, legacy)."""
    if raw_bytes is None:
        raw_bytes = file_path.read_bytes()
    if not raw_bytes:
        return ""

    # 1. Check Byte Order Marks (BOM)
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return raw_bytes.decode("utf-8-sig", errors="replace")
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw_bytes.decode("utf-16", errors="replace")

    # 2. Try UTF-8 directly
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        pass

    # 3. Detect declared charset in the HTML head (first 2048 bytes)
    head_sample = raw_bytes[:2048].decode("ascii", errors="ignore")
    m = re.search(r'<meta[^>]+charset=["\']?([a-zA-Z0-9_\-]+)', head_sample, re.IGNORECASE)
    if not m:
        m = re.search(r'content=["\'][^"\']*charset=([a-zA-Z0-9_\-]+)', head_sample, re.IGNORECASE)
    if m:
        declared = m.group(1).strip()
        try:
            return raw_bytes.decode(declared, errors="replace")
        except (LookupError, UnicodeDecodeError):
            pass

    # 4. Fallback to windows-1252 / latin-1
    try:
        return raw_bytes.decode("windows-1252", errors="replace")
    except Exception:
        return raw_bytes.decode("latin-1", errors="replace")


def extract_query_concepts(query: str) -> tuple[list[list[str]], list[str], list[str]]:
    """Extracts concept groups, all distinct tokens, and matched Chinese aliases.

    Each concept group represents a required term or group of synonym aliases.
    Within a concept group, synonyms are alternatives (OR).
    Across concept groups, all concepts should be satisfied (AND).
    """
    if not query or not query.strip():
        return [], [], []

    matched_aliases: list[str] = []
    concept_groups: list[list[str]] = []
    working_q = query
    for k in sorted(CHINESE_SEARCH_ALIASES.keys(), key=len, reverse=True):
        if k in working_q:
            aliases = [a.lower() for a in CHINESE_SEARCH_ALIASES[k]]
            concept_groups.append(aliases)
            for a in aliases:
                if a not in matched_aliases:
                    matched_aliases.append(a)
            working_q = working_q.replace(k, " ")

    raw_tokens = re.findall(r"[a-zA-Z0-9]+", working_q)
    all_tokens: list[str] = []
    seen: set[str] = set()

    for g in concept_groups:
        for a in g:
            if a not in seen:
                seen.add(a)
                all_tokens.append(a)

    for t in raw_tokens:
        t_lower = t.lower()
        if t_lower:
            concept_groups.append([t_lower])
            if t_lower not in seen:
                seen.add(t_lower)
                all_tokens.append(t_lower)

    return concept_groups, all_tokens, matched_aliases


def tokenize_query(query: str) -> tuple[list[str], list[str]]:
    """Extracts safe literal tokens and maps Chinese keywords to English aliases.

    Guarantees query is treated as safe search literals, not arbitrary FTS syntax or code.
    """
    _, all_tokens, matched_aliases = extract_query_concepts(query)
    return all_tokens, matched_aliases


def extract_snippet(
    lines: list[str], tokens: list[str], max_lines: int = 3, max_chars: int = 300
) -> tuple[str, list[int]]:
    """Extracts a bounded relevant snippet around the best matching lines.

    Returns (snippet_text, [start_line, end_line]) using 1-based line numbering.
    """
    if not lines:
        return "", [1, 1]

    lower_tokens = [t.lower() for t in tokens if t]
    best_idx = 0
    best_score = -1

    for idx, line in enumerate(lines):
        line_lower = line.lower()
        score = sum(1 for t in lower_tokens if t in line_lower)
        if score > best_score:
            best_score = score
            best_idx = idx

    start_idx = best_idx
    end_idx = min(len(lines), start_idx + max_lines)

    snippet_lines = lines[start_idx:end_idx]
    snippet_text = "\n".join(snippet_lines)
    if len(snippet_text) > max_chars:
        snippet_text = snippet_text[:max_chars].rstrip() + "..."

    line_range = [start_idx + 1, end_idx]
    return snippet_text, line_range


class HelpIndexLock:
    """Ensures single-writer access when building or updating the local index."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self.fd: int | None = None

    def __enter__(self) -> HelpIndexLock:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
            payload = f"{os.getpid()} {time.time()}".encode("utf-8")
            os.write(self.fd, payload)
        except FileExistsError:
            raise RuntimeError(
                f"Index rebuild lock held at {self.lock_path}. Another build is in progress. Single writer only."
            )
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass


class HelpLibrary:
    """Offline HTML help library indexer, searcher, and reader.

    Indexes installed Surpac HTML documentation read-only and maintains a local
    SQLite search index and manifest under <project_root>/runs/help-library.
    """

    def __init__(self, project_root: Path | str, help_root: Path | str, version: str = "2020", *, tutorial_root=None) -> None:
        self.project_root = Path(project_root).resolve()
        self.help_root = Path(help_root).resolve()
        self.version = str(version).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}", self.version):
            raise ValueError("version must be a short filename-safe version label")
        from .native_tutorials import NativeTutorialLibrary
        if tutorial_root is None and tuple(p.lower() for p in self.help_root.parts[-3:]) == ("share", "refman", "english"):
            tutorial_root = self.help_root.parents[2] / "demo_data/tutorials"
        self.tutorials = NativeTutorialLibrary(tutorial_root, self.version)

        self.db_dir = self.project_root / "runs" / "help-library"
        if not self.db_dir.resolve().is_relative_to(self.project_root):
            raise ValueError("Help cache is redirected outside the project")
        self.db_path = self.db_dir / f"help_index_{self.version}.db"
        self.manifest_path = self.db_dir / f"manifest_{self.version}.json"
        self.lock_path = self.db_dir / f"help_index_{self.version}.lock"

    def _check_path_security(self, rel_or_abs: Path | str) -> Path:
        """Resolves target path and ensures it does not escape help_root via traversal or symlinks."""
        rel_path_str = str(rel_or_abs).strip()
        if ".." in rel_path_str.replace("\\", "/").split("/"):
            raise ValueError(f"Path traversal detected: {rel_or_abs} escapes help root")

        raw_target = self.help_root / rel_or_abs
        if raw_target.is_symlink():
            try:
                resolved_symlink = raw_target.resolve()
                resolved_symlink.relative_to(self.help_root)
            except ValueError:
                raise ValueError(f"Symlink escape detected: {raw_target} points outside help root")

        try:
            target = raw_target.resolve()
            target.relative_to(self.help_root)
        except ValueError:
            raise ValueError(f"Path traversal detected: {target} escapes help root {self.help_root}")

        return target

    def _ensure_valid_index(self) -> dict[str, Any]:
        """Validates that the index and manifest exist and match the requested version."""
        if not self.db_path.exists():
            raise FileNotFoundError(
                f"Help library index database does not exist at {self.db_path}. Please build index first using build_index()."
            )
        if not self.manifest_path.exists():
            raise FileNotFoundError(
                f"Help library manifest does not exist at {self.manifest_path}. Please build index first using build_index()."
            )

        try:
            manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except Exception as e:
            raise ValueError(
                f"Corrupt manifest file at {self.manifest_path}: {e}. Please rebuild index using build_index()."
            )

        manifest_version = str(manifest.get("version", ""))
        if manifest_version != self.version:
            raise ValueError(
                f"Index version mismatch: manifest contains version '{manifest_version}', but requested version is '{self.version}'. "
                f"No silent old-version results. Please rebuild index using build_index()."
            )

        try:
            from contextlib import closing
            with closing(sqlite3.connect(str(self.db_path))) as database:
                metadata = dict(database.execute("SELECT key,value FROM meta"))
        except sqlite3.Error as error:
            raise ValueError("Help database metadata is invalid; rebuild the index") from error
        for key in ("version", "index_checksum", "help_root"):
            if str(metadata.get(key)) != str(manifest.get(key)):
                raise ValueError("Help database/manifest snapshot mismatch; rebuild the index")
        if metadata.get("help_root") != str(self.help_root):
            raise ValueError("Help index belongs to another installation; rebuild the index")
        return manifest

    def build_index(self) -> dict[str, Any]:
        """Builds or rebuilds the offline help index from help_root into a local SQLite database.

        Uses a single-writer lock, builds into a temporary DB, and atomically replaces
        the active index only upon complete success.
        """
        if not self.help_root.exists() or not self.help_root.is_dir():
            raise FileNotFoundError(f"Help root directory not found or not a directory: {self.help_root}")

        self.db_dir.mkdir(parents=True, exist_ok=True)

        with HelpIndexLock(self.lock_path):
            # Scan for .htm and .html files
            candidate_files: list[Path] = []
            for root, dirs, files in os.walk(str(self.help_root)):
                root_path = Path(root)
                for f in files:
                    lower_name = f.lower()
                    if lower_name.endswith(".htm") or lower_name.endswith(".html"):
                        candidate_files.append(root_path / f)

            candidate_files.sort(key=lambda p: str(p.relative_to(self.help_root)).replace("\\", "/"))

            indexed_docs: list[dict[str, Any]] = []
            manifest_files: dict[str, Any] = {}
            checksum_entries: list[str] = []

            for file_path in candidate_files:
                # Forbid symlink escapes and verify canonical resolution
                try:
                    canonical_path = file_path.resolve()
                    canonical_path.relative_to(self.help_root)
                except ValueError:
                    continue
                if file_path.is_symlink():
                    try:
                        file_path.resolve().relative_to(self.help_root)
                    except ValueError:
                        continue

                rel_path = file_path.relative_to(self.help_root).as_posix()
                raw_bytes = file_path.read_bytes()
                source_sha256 = hashlib.sha256(raw_bytes).hexdigest()
                file_size = len(raw_bytes)

                # Parse HTML content
                # Decode the exact bytes that were fingerprinted, rather than
                # taking a second potentially different source snapshot.
                html_text = read_html_file(file_path, raw_bytes)
                parser = CleanHTMLParser()
                try:
                    parser.feed(html_text)
                    parser.close()
                except Exception:
                    # Fallback on malformed HTML: basic text fallback
                    pass

                # Determine human title
                title = parser.title.strip()
                if not title and parser.headings:
                    title = parser.headings[0]["text"]
                if not title:
                    title = Path(rel_path).stem.replace("_", " ").title()

                content_text = "\n".join(parser.lines)
                total_lines = len(parser.lines)
                headings_json = json.dumps(parser.headings, ensure_ascii=False)

                doc_info = {
                    "document_id": rel_path,
                    "relative_path": rel_path,
                    "title": title,
                    "source_sha256": source_sha256,
                    "file_size": file_size,
                    "total_lines": total_lines,
                    "headings": headings_json,
                    "content": content_text,
                }
                indexed_docs.append(doc_info)
                manifest_files[rel_path] = {
                    "document_id": rel_path,
                    "title": title,
                    "source_sha256": source_sha256,
                    "file_size": file_size,
                    "total_lines": total_lines,
                }
                checksum_entries.append(f"{rel_path}:{source_sha256}:{file_size}")

            index_checksum = hashlib.sha256("\n".join(checksum_entries).encode("utf-8")).hexdigest()

            # Build into temporary files
            timestamp_ns = time.time_ns()
            temp_db = self.db_dir / f"help_index_{self.version}.tmp.{os.getpid()}.{timestamp_ns}.db"
            temp_manifest = self.db_dir / f"manifest_{self.version}.tmp.{os.getpid()}.{timestamp_ns}.json"

            conn: sqlite3.Connection | None = None
            try:
                conn = sqlite3.connect(str(temp_db))
                cur = conn.cursor()

                # 1. Meta table
                cur.execute(
                    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                )

                # 2. Documents table
                cur.execute("""
                    CREATE TABLE documents (
                        document_id TEXT PRIMARY KEY,
                        relative_path TEXT UNIQUE,
                        title TEXT,
                        source_sha256 TEXT,
                        file_size INTEGER,
                        total_lines INTEGER,
                        headings TEXT,
                        content TEXT
                    );
                """)

                # 3. Full-Text Search (FTS5) table with LIKE fallback
                fts_enabled = 0
                try:
                    cur.execute("""
                        CREATE VIRTUAL TABLE documents_fts USING fts5(
                            document_id UNINDEXED,
                            title,
                            relative_path,
                            content,
                            tokenize='unicode61'
                        );
                    """)
                    fts_enabled = 1
                except sqlite3.OperationalError:
                    fts_enabled = 0

                for doc in indexed_docs:
                    cur.execute(
                        """
                        INSERT INTO documents (
                            document_id, relative_path, title, source_sha256,
                            file_size, total_lines, headings, content
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            doc["document_id"],
                            doc["relative_path"],
                            doc["title"],
                            doc["source_sha256"],
                            doc["file_size"],
                            doc["total_lines"],
                            doc["headings"],
                            doc["content"],
                        ),
                    )
                    if fts_enabled:
                        cur.execute(
                            """
                            INSERT INTO documents_fts (document_id, title, relative_path, content)
                            VALUES (?, ?, ?, ?);
                            """,
                            (doc["document_id"], doc["title"], doc["relative_path"], doc["content"]),
                        )

                meta_records = [
                    ("version", self.version),
                    ("file_count", str(len(indexed_docs))),
                    ("index_checksum", index_checksum),
                    ("built_at", datetime.datetime.now(datetime.timezone.utc).isoformat()),
                    ("help_root", str(self.help_root)),
                    ("fts_enabled", str(fts_enabled)),
                ]
                cur.executemany("INSERT INTO meta (key, value) VALUES (?, ?);", meta_records)

                conn.commit()
                conn.close()
                conn = None

                # Write manifest JSON
                manifest_data = {
                    "version": self.version,
                    "file_count": len(indexed_docs),
                    "index_checksum": index_checksum,
                    "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "help_root": str(self.help_root),
                    "fts_enabled": bool(fts_enabled),
                    "files": manifest_files,
                }
                temp_manifest.write_text(json.dumps(manifest_data, indent=2, ensure_ascii=False), encoding="utf-8")

                # Atomic replacement
                # Commit the DB last. If its rename fails, retain the active DB
                # and restore the previous manifest. A process crash between
                # the two renames is detected by _ensure_valid_index.
                prior_manifest = self.manifest_path.read_bytes() if self.manifest_path.exists() else None
                temp_manifest.replace(self.manifest_path)
                try:
                    temp_db.replace(self.db_path)
                except Exception:
                    if prior_manifest is None:
                        self.manifest_path.unlink(missing_ok=True)
                    else:
                        temp_manifest.write_bytes(prior_manifest)
                        temp_manifest.replace(self.manifest_path)
                    raise

            except Exception:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                temp_db.unlink(missing_ok=True)
                temp_manifest.unlink(missing_ok=True)
                raise

            return {
                "status": "success",
                "version": self.version,
                "file_count": len(indexed_docs),
                "index_checksum": index_checksum,
                "db_path": str(self.db_path),
                "manifest_path": str(self.manifest_path),
                "help_root": str(self.help_root),
            }

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        """Searches the help documentation index.

        Maps Chinese user queries to English technical aliases, safely tokenizes literals,
        weights title and path matches, and verifies that matching documents have not drifted.
        """
        if isinstance(query, str) and query.casefold().startswith("tutorial:"):
            return self.tutorials.search(query[len("tutorial:"):], limit)
        # Canonical command searches should reveal executable-data examples
        # without requiring the Agent to know a private query prefix. These are
        # parsed literal installed calls, not comments or arbitrary script text.
        # Keep ordinary prose queries on the manual index.
        canonical = query.strip() if isinstance(query, str) else ""
        if re.fullmatch(r"[A-Z0-9][A-Z0-9 /()._-]{2,119}", canonical):
            examples = self.tutorials.search(canonical, max(1, min(int(limit), 100)))
            exact = [hit for hit in examples["results"] if hit["function_name"] == canonical]
            if exact:
                return dict(examples, query=query, results=exact,
                            total_matches=len(exact),
                            lookup_strategy="EXACT_INSTALLED_SCL_EXAMPLE",
                            next_action="Read the hash-bound example before using its command/parameter citation. It is reference data; do not execute the tutorial script.")
        self._ensure_valid_index()
        bounded_limit = max(1, min(int(limit), 100))

        concept_groups, tokens, matched_aliases = extract_query_concepts(query)
        if not concept_groups or not tokens:
            return {
                "query": query,
                "limit": bounded_limit,
                "version": self.version,
                "total_matches": 0,
                "matched_aliases": matched_aliases,
                "results": [],
            }

        conn = sqlite3.connect(str(self.db_path))
        cur = conn.cursor()

        cur.execute("SELECT value FROM meta WHERE key = 'fts_enabled';")
        fts_row = cur.fetchone()
        fts_enabled = bool(fts_row and fts_row[0] == "1")

        raw_hits: list[dict[str, Any]] = []

        if fts_enabled:
            # Build safe literal match clause
            group_fts_clauses: list[str] = []
            for g in concept_groups:
                if len(g) == 1:
                    group_fts_clauses.append(f'"{g[0]}"*')
                else:
                    sub_clause = " OR ".join(f'"{t}"*' for t in g)
                    group_fts_clauses.append(f"({sub_clause})")
            safe_fts_query = " AND ".join(group_fts_clauses)
            try:
                cur.execute(
                    """
                    SELECT d.document_id, d.title, d.relative_path, d.source_sha256,
                           d.total_lines, d.content,
                           bm25(documents_fts, 5.0, 3.0, 1.0) AS score
                    FROM documents_fts
                    JOIN documents d ON d.document_id = documents_fts.document_id
                    WHERE documents_fts MATCH ?
                    ORDER BY score ASC
                    LIMIT ?;
                    """,
                    (safe_fts_query, bounded_limit * 3),
                )
                for row in cur.fetchall():
                    raw_bm25 = float(row[6])
                    hit_title = row[1]
                    hit_rel_path = row[2]
                    t_lower = hit_title.lower()
                    p_lower = hit_rel_path.lower()
                    t_bonus = 10.0 if any(t in t_lower for t in tokens) else 0.0
                    p_bonus = 5.0 if any(t in p_lower for t in tokens) else 0.0
                    score = round((-raw_bm25 * 1000.0) + t_bonus + p_bonus, 2)
                    raw_hits.append({
                        "document_id": row[0],
                        "title": hit_title,
                        "relative_path": hit_rel_path,
                        "source_sha256": row[3],
                        "total_lines": row[4],
                        "content": row[5],
                        "score": score,
                    })
                raw_hits.sort(key=lambda x: x["score"], reverse=True)
            except sqlite3.OperationalError:
                fts_enabled = False

        if not fts_enabled:
            # LIKE fallback
            group_like_clauses: list[str] = []
            params: list[Any] = []
            for g in concept_groups:
                sub_likes = []
                for t in g:
                    sub_likes.append("(d.title LIKE ? OR d.relative_path LIKE ? OR d.content LIKE ?)")
                    pattern = f"%{t}%"
                    params.extend([pattern, pattern, pattern])
                group_like_clauses.append(f"({' OR '.join(sub_likes)})")
            sql = f"""
                SELECT d.document_id, d.title, d.relative_path, d.source_sha256,
                       d.total_lines, d.content
                FROM documents d
                WHERE {" AND ".join(group_like_clauses)};
            """
            cur.execute(sql, params)
            for row in cur.fetchall():
                doc_id, title, rel_path, sha, total_lines, content = row
                t_lower = title.lower()
                p_lower = rel_path.lower()
                c_lower = content.lower()
                score = 0.0
                for t in tokens:
                    if t in t_lower:
                        score += 5.0
                    if t in p_lower:
                        score += 3.0
                    if t in c_lower:
                        score += 1.0
                raw_hits.append({
                    "document_id": doc_id,
                    "title": title,
                    "relative_path": rel_path,
                    "source_sha256": sha,
                    "total_lines": total_lines,
                    "content": content,
                    "score": round(score, 4),
                })
            raw_hits.sort(key=lambda x: x["score"], reverse=True)

        conn.close()

        # Verify source file drift and generate bounded snippets
        results: list[dict[str, Any]] = []
        for hit in raw_hits[:bounded_limit]:
            rel_path = hit["relative_path"]
            target_file = self._check_path_security(rel_path)
            if not target_file.exists():
                raise ValueError(
                    f"Source file byte drift detected for '{rel_path}': file is missing. "
                    f"Stale citation refused. Please rebuild index using build_index()."
                )

            current_sha = hashlib.sha256(target_file.read_bytes()).hexdigest()
            if current_sha.lower() != hit["source_sha256"].lower():
                raise ValueError(
                    f"Source file byte drift detected for '{rel_path}' (current sha256 {current_sha} != "
                    f"indexed {hit['source_sha256']}). Stale citation refused. Please rebuild index using build_index()."
                )

            lines = hit["content"].split("\n")
            snippet_text, line_range = extract_snippet(lines, tokens, max_lines=3, max_chars=300)

            results.append({
                "document_id": hit["document_id"],
                "title": hit["title"],
                "relative_path": hit["relative_path"],
                "source_path": str(target_file),
                "source_sha256": hit["source_sha256"],
                "version": self.version,
                "score": hit["score"],
                "line_range": line_range,
                "snippet": snippet_text,
            })

        return {
            "query": query,
            "limit": bounded_limit,
            "version": self.version,
            "total_matches": len(results),
            "matched_aliases": matched_aliases,
            "results": results,
        }

    def read(
        self,
        document_id: str,
        start_line: int = 1,
        max_lines: int = 80,
        expected_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Reads a bounded line range from an indexed document.

        Refuses stale citations if source bytes have drifted or do not match expected_sha256.
        Does not perform a full manual dump.
        """
        if isinstance(document_id, str) and document_id.startswith("Tutorials/"):
            return self.tutorials.read(document_id, start_line, max_lines, expected_sha256)
        self._ensure_valid_index()

        doc_id_str = str(document_id).strip()
        if not doc_id_str:
            raise ValueError("document_id must be a non-empty string")

        if start_line < 1:
            raise ValueError("start_line must be at least 1")
        if max_lines < 1:
            raise ValueError("max_lines must be at least 1")

        # Bound max_lines to prevent full manual dumps
        bounded_max_lines = min(max_lines, 200)

        # Security check: forbid path traversal in document_id
        norm_id = doc_id_str.replace("\\", "/")
        if ".." in norm_id.split("/"):
            raise ValueError(f"Path traversal detected in document_id: {document_id}")

        conn = sqlite3.connect(str(self.db_path))
        cur = conn.cursor()
        cur.execute(
            """
            SELECT document_id, relative_path, title, source_sha256, total_lines, content
            FROM documents
            WHERE document_id = ? OR relative_path = ?;
            """,
            (norm_id, norm_id),
        )
        row = cur.fetchone()
        conn.close()

        if not row:
            raise FileNotFoundError(f"Document '{document_id}' not found in help library.")

        doc_id, rel_path, title, indexed_sha, total_lines, content = row

        # Verify source file on disk
        target_file = self._check_path_security(rel_path)
        if not target_file.exists():
            raise FileNotFoundError(
                f"Source file '{target_file}' missing on disk. Stale citation refused. Please rebuild index using build_index()."
            )

        current_sha = hashlib.sha256(target_file.read_bytes()).hexdigest()
        if current_sha.lower() != indexed_sha.lower():
            raise ValueError(
                f"Source file byte drift detected for '{rel_path}' (current sha256 {current_sha} != "
                f"indexed {indexed_sha}). Stale citation refused. Please rebuild index using build_index()."
            )

        if expected_sha256 is not None:
            if expected_sha256.strip().lower() != current_sha.lower():
                raise ValueError(
                    f"Source file byte drift detected for '{rel_path}': expected sha256 {expected_sha256} "
                    f"!= actual sha256 {current_sha}. Stale citation refused. Please rebuild index using build_index()."
                )

        all_lines = content.split("\n") if content else []
        actual_total = len(all_lines)

        if start_line > actual_total:
            selected_lines: list[str] = []
            end_line = start_line - 1
        else:
            start_idx = start_line - 1
            end_idx = min(actual_total, start_idx + bounded_max_lines)
            selected_lines = all_lines[start_idx:end_idx]
            end_line = start_idx + len(selected_lines)

        content_snippet = "\n".join(selected_lines)
        line_objs = [{"line": start_line + i, "text": t} for i, t in enumerate(selected_lines)]

        return {
            "document_id": doc_id,
            "title": title,
            "relative_path": rel_path,
            "source_path": str(target_file),
            "source_sha256": current_sha,
            "version": self.version,
            "start_line": start_line,
            "end_line": end_line,
            "line_range": [start_line, end_line],
            "total_lines": actual_total,
            "content": content_snippet,
            "lines": line_objs,
        }
