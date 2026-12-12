from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Iterator

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_COLUMNS = 500
MAX_ROWS = 2_000_000
MAX_DECIMAL_DIGITS = 38
MAX_DECIMAL_SCALE = 18
NULL_TOKENS = {"", "null", "none", "n/a", "na", "n/d", "nd"}
ALLOWED_DELIMITERS = {",", ";", "\t", "|"}


class LabForenseError(Exception):
    """Base exception for expected application errors."""


class CSVValidationError(LabForenseError):
    """Raised when a CSV is empty, malformed, or unsafe to parse."""


class DuplicateFileError(LabForenseError):
    """Raised when the same file content is already registered in a project."""


class IntegrityError(LabForenseError):
    """Raised when a stored file does not match its registered SHA-256."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def event_digest(
    project_id: str | None,
    action: str,
    details_json: str,
    timestamp_utc: str,
    previous_hash: str,
) -> str:
    payload = json.dumps(
        [project_id, action, details_json, timestamp_utc, previous_hash],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def quote_identifier(identifier: str) -> str:
    """Quote a DuckDB identifier. Never use user input as SQL syntax unquoted."""
    return '"' + identifier.replace('"', '""') + '"'


def validate_csv_bytes(data: bytes) -> tuple[list[str], int, str]:
    """Validate UTF-8 CSV shape while preserving all field values as text."""
    if not data:
        raise CSVValidationError("El archivo está vacío.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise CSVValidationError("El archivo supera el límite de 20 MB.")

    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CSVValidationError(
            "El CSV no está codificado como UTF-8/UTF-8-BOM. No se modificó el archivo original."
        ) from exc

    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        dialect = csv.excel
        delimiter = ","

    if delimiter not in ALLOWED_DELIMITERS:
        raise CSVValidationError("No se pudo identificar un separador CSV admitido.")

    reader = csv.reader(io.StringIO(text, newline=""), dialect=dialect, strict=True)
    try:
        header = next(reader)
    except StopIteration as exc:
        raise CSVValidationError("El archivo no contiene una fila de encabezados.") from exc
    except csv.Error as exc:
        raise CSVValidationError(f"Encabezado CSV inválido: {exc}") from exc

    if not header or len(header) > MAX_COLUMNS:
        raise CSVValidationError(f"El CSV debe contener entre 1 y {MAX_COLUMNS} columnas.")
    if any(not item.strip() for item in header):
        raise CSVValidationError("Hay encabezados vacíos. Corrige el CSV de trabajo, no el original.")

    normalized = [item.strip().casefold() for item in header]
    if len(set(normalized)) != len(normalized):
        raise CSVValidationError("Hay encabezados duplicados (ignorando mayúsculas y espacios exteriores).")

    row_count = 0
    try:
        for row in reader:
            if row == []:
                continue
            row_count += 1
            if row_count > MAX_ROWS:
                raise CSVValidationError(f"El CSV supera el límite de {MAX_ROWS:,} registros.")
            if len(row) != len(header):
                raise CSVValidationError(
                    f"Registro {row_count + 1}: se esperaban {len(header)} campos y se encontraron {len(row)}."
                )
    except csv.Error as exc:
        raise CSVValidationError(f"Estructura CSV inválida cerca de la línea {reader.line_num}: {exc}") from exc

    return header, row_count, delimiter


class LabStore:
    """SQLite and filesystem operations for one local LabForense workspace."""

    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self.db_dir = self.root / "database"
        self.db_path = self.db_dir / "labforense.sqlite3"
        self.projects_dir = self.root / "projects"

    def initialize(self) -> None:
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    project_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    created_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sources (
                    source_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    institution TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    registered_at_utc TEXT NOT NULL,
                    FOREIGN KEY (project_id) REFERENCES projects(project_id)
                );

                CREATE TABLE IF NOT EXISTS files (
                    file_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    source_id TEXT,
                    original_filename TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    delimiter TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    column_count INTEGER NOT NULL,
                    ingested_at_utc TEXT NOT NULL,
                    UNIQUE(project_id, sha256),
                    FOREIGN KEY (project_id) REFERENCES projects(project_id),
                    FOREIGN KEY (source_id) REFERENCES sources(source_id)
                );

                CREATE TABLE IF NOT EXISTS activity_log (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT,
                    action TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    timestamp_utc TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE,
                    FOREIGN KEY (project_id) REFERENCES projects(project_id)
                );
                """
            )
            current_version = conn.execute("PRAGMA user_version").fetchone()[0]
            if current_version > 1:
                raise LabForenseError(
                    f"La base tiene versión de esquema {current_version}; esta aplicación admite hasta 1."
                )
            conn.execute("PRAGMA user_version = 1")

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Open a read connection and always close it."""
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        self.db_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA synchronous = FULL")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _append_event(
        self,
        conn: sqlite3.Connection,
        project_id: str | None,
        action: str,
        details: dict[str, Any],
    ) -> None:
        details_json = json.dumps(details, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        timestamp = utc_now()
        previous = conn.execute(
            "SELECT event_hash FROM activity_log ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        previous_hash = previous["event_hash"] if previous else "0" * 64
        digest = event_digest(project_id, action, details_json, timestamp, previous_hash)
        conn.execute(
            """INSERT INTO activity_log
               (project_id, action, details_json, timestamp_utc, previous_hash, event_hash)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (project_id, action, details_json, timestamp, previous_hash, digest),
        )

    def create_project(self, name: str, description: str = "") -> str:
        clean_name = name.strip()
        if not clean_name:
            raise LabForenseError("El nombre de la investigación es obligatorio.")
        if len(clean_name) > 100 or len(description) > 500:
            raise LabForenseError("El nombre o la descripción supera el límite permitido.")

        project_id = uuid.uuid4().hex
        project_root = self.projects_dir / project_id
        for folder in ("raw", "work", "output", "logs", "manifests"):
            (project_root / folder).mkdir(parents=True, exist_ok=False)
        try:
            with self.transaction() as conn:
                conn.execute(
                    "INSERT INTO projects(project_id, name, description, created_at_utc) VALUES (?, ?, ?, ?)",
                    (project_id, clean_name, description.strip(), utc_now()),
                )
                self._append_event(conn, project_id, "PROJECT_CREATED", {"name": clean_name})
        except Exception:
            shutil.rmtree(project_root, ignore_errors=True)
            raise
        return project_id

    def list_projects(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT project_id, name, description, created_at_utc "
                "FROM projects ORDER BY created_at_utc DESC, project_id ASC"
            ).fetchall()
        return [dict(row) for row in rows]

    def list_files(self, project_id: str) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """SELECT file_id, project_id, original_filename, relative_path,
                          size_bytes, sha256, delimiter, row_count, column_count, ingested_at_utc
                   FROM files WHERE project_id = ?
                   ORDER BY ingested_at_utc DESC, file_id ASC""",
                (project_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def ingest_csv(
        self,
        project_id: str,
        original_filename: str,
        data: bytes,
        source_title: str = "",
        institution: str = "",
        source_url: str = "",
    ) -> dict[str, Any]:
        header, row_count, delimiter = validate_csv_bytes(data)
        incoming_hash = sha256_bytes(data)
        safe_name = Path(original_filename).name[:255] or "archivo.csv"
        file_id = uuid.uuid4().hex
        project_root = (self.projects_dir / project_id).resolve()
        if self.projects_dir.resolve() not in project_root.parents:
            raise LabForenseError("Identificador de investigación no válido.")
        raw_dir = project_root / "raw"
        stage_path = raw_dir / f".{file_id}.partial"
        final_path = raw_dir / f"{file_id}.csv"

        with self.connection() as conn:
            exists = conn.execute(
                "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
            duplicate = conn.execute(
                "SELECT original_filename FROM files WHERE project_id = ? AND sha256 = ?",
                (project_id, incoming_hash),
            ).fetchone()
        if not exists:
            raise LabForenseError("La investigación seleccionada ya no existe.")
        if duplicate:
            raise DuplicateFileError(
                f"El mismo contenido ya está registrado como {duplicate['original_filename']}."
            )

        raw_dir.mkdir(parents=True, exist_ok=True)
        final_created = False
        try:
            with stage_path.open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            stored_hash = sha256_file(stage_path)
            if stored_hash != incoming_hash:
                raise IntegrityError("El SHA-256 del archivo temporal no coincide con el recibido.")
            os.replace(stage_path, final_path)
            final_created = True

            relative_path = final_path.relative_to(self.root).as_posix()
            source_id: str | None = None
            with self.transaction() as conn:
                duplicate = conn.execute(
                    "SELECT original_filename FROM files WHERE project_id = ? AND sha256 = ?",
                    (project_id, incoming_hash),
                ).fetchone()
                if duplicate:
                    raise DuplicateFileError(
                        f"El mismo contenido ya está registrado como {duplicate['original_filename']}."
                    )
                if source_title.strip() or institution.strip() or source_url.strip():
                    source_id = uuid.uuid4().hex
                    conn.execute(
                        """INSERT INTO sources
                           (source_id, project_id, title, institution, source_url, registered_at_utc)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            source_id,
                            project_id,
                            source_title.strip() or safe_name,
                            institution.strip(),
                            source_url.strip(),
                            utc_now(),
                        ),
                    )
                conn.execute(
                    """INSERT INTO files
                       (file_id, project_id, source_id, original_filename, relative_path,
                        size_bytes, sha256, delimiter, row_count, column_count, ingested_at_utc)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        file_id,
                        project_id,
                        source_id,
                        safe_name,
                        relative_path,
                        len(data),
                        stored_hash,
                        delimiter,
                        row_count,
                        len(header),
                        utc_now(),
                    ),
                )
                self._append_event(
                    conn,
                    project_id,
                    "CSV_ACQUIRED",
                    {
                        "file_id": file_id,
                        "original_filename": safe_name,
                        "size_bytes": len(data),
                        "sha256": stored_hash,
                        "row_count": row_count,
                        "column_count": len(header),
                        "delimiter": "TAB" if delimiter == "\t" else delimiter,
                    },
                )
            return {
                "file_id": file_id,
                "original_filename": safe_name,
                "sha256": stored_hash,
                "row_count": row_count,
                "column_count": len(header),
                "size_bytes": len(data),
                "delimiter": delimiter,
            }
        except Exception:
            stage_path.unlink(missing_ok=True)
            if final_created:
                final_path.unlink(missing_ok=True)
            raise

    def resolve_file_path(self, file_record: dict[str, Any]) -> Path:
        candidate = (self.root / file_record["relative_path"]).resolve()
        projects_root = self.projects_dir.resolve()
        if projects_root not in candidate.parents or not candidate.is_file():
            raise LabForenseError("La ruta del archivo no existe o está fuera del directorio de proyectos.")
        return candidate

    @contextmanager
    def verified_snapshot(self, file_record: dict[str, Any]) -> Iterator[Path]:
        """Read the stored file once, verify bytes, and analyze a private snapshot."""
        original_path = self.resolve_file_path(file_record)
        data = original_path.read_bytes()
        current_hash = sha256_bytes(data)
        if current_hash != file_record["sha256"]:
            raise IntegrityError(
                "El SHA-256 actual no coincide con el registrado. Se bloqueó el análisis. "
                f"Registrado: {file_record['sha256']} | Actual: {current_hash}"
            )
        with tempfile.TemporaryDirectory(prefix="labforense_snapshot_") as temp_dir:
            snapshot_path = Path(temp_dir) / "verified_snapshot.csv"
            snapshot_path.write_bytes(data)
            if sha256_file(snapshot_path) != file_record["sha256"]:
                raise IntegrityError("La copia de análisis no conserva el SHA-256 verificado.")
            yield snapshot_path

    def log_analysis(self, project_id: str, details: dict[str, Any]) -> None:
        with self.transaction() as conn:
            self._append_event(conn, project_id, "CSV_DECIMAL_AGGREGATION", details)

    def verify_activity_chain(self) -> tuple[bool, int, str | None]:
        with self.connection() as conn:
            rows = conn.execute(
                """SELECT project_id, action, details_json, timestamp_utc,
                          previous_hash, event_hash
                   FROM activity_log ORDER BY sequence ASC"""
            ).fetchall()
        expected_previous = "0" * 64
        checked = 0
        for row in rows:
            if row["previous_hash"] != expected_previous:
                return False, checked, "El enlace con el evento anterior no coincide."
            expected_hash = event_digest(
                row["project_id"], row["action"], row["details_json"],
                row["timestamp_utc"], row["previous_hash"],
            )
            if row["event_hash"] != expected_hash:
                return False, checked, "El hash del evento no coincide con su contenido."
            expected_previous = row["event_hash"]
            checked += 1
        return True, checked, None

    def list_activity(self, project_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """SELECT sequence, action, details_json, timestamp_utc,
                          previous_hash, event_hash
                   FROM activity_log WHERE project_id = ?
                   ORDER BY sequence DESC LIMIT ?""",
                (project_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def find_orphaned_raw_files(self) -> list[str]:
        """Report unregistered files; never delete them automatically."""
        with self.connection() as conn:
            registered = {
                row[0] for row in conn.execute("SELECT relative_path FROM files").fetchall()
            }
        findings: list[str] = []
        if not self.projects_dir.exists():
            return findings
        for path in self.projects_dir.glob("*/raw/*"):
            if not path.is_file():
                continue
            relative = path.relative_to(self.root).as_posix()
            if relative not in registered:
                findings.append(relative)
        return sorted(findings)


def inspect_csv_with_duckdb(path: Path, delimiter: str) -> dict[str, Any]:
    import duckdb

    delimiter_sql = {",": "','", ";": "';'", "\t": "'\\t'", "|": "'|'"}[delimiter]
    conn = duckdb.connect(database=":memory:")
    try:
        conn.execute("SET threads = 2")
        conn.execute("SET memory_limit = '512MB'")
        source = f"read_csv(?, delim={delimiter_sql}, header=true, all_varchar=true)"
        cursor = conn.execute(f"SELECT * FROM {source} LIMIT 50", [str(path)])
        columns = [item[0] for item in cursor.description]
        preview = cursor.fetchall()
        total_rows = conn.execute(f"SELECT COUNT(*) FROM {source}", [str(path)]).fetchone()[0]
        return {
            "columns": columns,
            "preview": [dict(zip(columns, row)) for row in preview],
            "row_count": total_rows,
        }
    finally:
        conn.close()


def _parse_decimal(value: Any) -> tuple[Decimal | None, str]:
    if value is None:
        return None, "null"
    raw = str(value).strip()
    if raw.casefold() in NULL_TOKENS:
        return None, "null"
    try:
        parsed = Decimal(raw)
    except (InvalidOperation, ValueError):
        return None, "invalid"
    if not parsed.is_finite():
        return None, "invalid"
    digits = len(parsed.as_tuple().digits)
    scale = max(0, -parsed.as_tuple().exponent)
    if digits > MAX_DECIMAL_DIGITS or scale > MAX_DECIMAL_SCALE or parsed.adjusted() > 37:
        return None, "invalid"
    return parsed, "valid"


def aggregate_decimal(
    path: Path,
    delimiter: str,
    group_column: str,
    value_column: str,
    limit: int = 100,
) -> dict[str, Any]:
    """Aggregate numeric text with Decimal; invalid/nulls are counted, never silently hidden."""
    import duckdb

    group_sql = quote_identifier(group_column)
    value_sql = quote_identifier(value_column)
    delimiter_sql = {",": "','", ";": "';'", "\t": "'\\t'", "|": "'|'"}[delimiter]
    source = f"read_csv(?, delim={delimiter_sql}, header=true, all_varchar=true)"
    conn = duckdb.connect(database=":memory:")
    groups: dict[str, dict[str, Any]] = {}
    totals = {"rows": 0, "valid": 0, "null": 0, "invalid": 0}
    try:
        conn.execute("SET threads = 2")
        conn.execute("SET memory_limit = '512MB'")
        cursor = conn.execute(
            f"SELECT {group_sql}, {value_sql} FROM {source}", [str(path)]
        )
        with localcontext() as context:
            context.prec = 80
            while True:
                batch = cursor.fetchmany(10000)
                if not batch:
                    break
                for group_value, raw_value in batch:
                    totals["rows"] += 1
                    category = "(sin valor)" if group_value is None or str(group_value) == "" else str(group_value)
                    entry = groups.setdefault(
                        category,
                        {"category": category, "records": 0, "valid": 0, "null": 0, "invalid": 0, "sum": Decimal(0)},
                    )
                    entry["records"] += 1
                    number, status = _parse_decimal(raw_value)
                    entry[status] += 1
                    totals[status] += 1
                    if status == "valid" and number is not None:
                        entry["sum"] += number
        ordered = sorted(groups.values(), key=lambda item: (-item["records"], item["category"].casefold()))
        displayed = []
        for item in ordered[:limit]:
            amount = format(item["sum"], "f")
            if "." in amount:
                amount = amount.rstrip("0").rstrip(".")
            displayed.append(
                {
                    "Categoría": item["category"],
                    "Registros": item["records"],
                    "Valores válidos": item["valid"],
                    "Nulos": item["null"],
                    "Conversiones fallidas": item["invalid"],
                    "Suma exacta (Decimal)": amount or "0",
                }
            )
        return {
            "rows": totals["rows"],
            "valid": totals["valid"],
            "null": totals["null"],
            "invalid": totals["invalid"],
            "category_count": len(groups),
            "shown_category_count": len(displayed),
            "results": displayed,
        }
    finally:
        conn.close()
