from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.core import (
    DuplicateFileError,
    IntegrityError,
    LabStore,
    CSVValidationError,
    validate_csv_bytes,
)


class CSVValidationTests(unittest.TestCase):
    def test_detects_semicolon_and_keeps_leading_zero_header_values(self):
        data = "codigo;importe\n00123;10.20\n".encode("utf-8")
        header, rows, delimiter = validate_csv_bytes(data)
        self.assertEqual(header, ["codigo", "importe"])
        self.assertEqual(rows, 1)
        self.assertEqual(delimiter, ";")

    def test_rejects_ragged_rows(self):
        data = b"a,b\n1,2\n3\n"
        with self.assertRaises(CSVValidationError):
            validate_csv_bytes(data)

    def test_rejects_duplicate_headers(self):
        data = b"codigo,CODIGO\n1,2\n"
        with self.assertRaises(CSVValidationError):
            validate_csv_bytes(data)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = LabStore(self.root)
        self.store.initialize()

    def tearDown(self):
        self.temp.cleanup()

    def test_create_project_and_ingest_csv(self):
        project_id = self.store.create_project("Prueba sintética", "Datos ficticios")
        csv_data = b"codigo,importe\n00123,0.10\n00124,0.20\n"
        result = self.store.ingest_csv(project_id, "demo.csv", csv_data)
        self.assertEqual(result["row_count"], 2)
        self.assertEqual(result["column_count"], 2)
        self.assertEqual(len(result["sha256"]), 64)
        files = self.store.list_files(project_id)
        self.assertEqual(len(files), 1)
        with self.store.verified_snapshot(files[0]) as snapshot:
            self.assertEqual(snapshot.read_bytes(), csv_data)

    def test_duplicate_content_is_rejected(self):
        project_id = self.store.create_project("Duplicados")
        csv_data = b"a,b\n1,2\n"
        self.store.ingest_csv(project_id, "uno.csv", csv_data)
        with self.assertRaises(DuplicateFileError):
            self.store.ingest_csv(project_id, "dos.csv", csv_data)

    def test_activity_chain_validates(self):
        project_id = self.store.create_project("Cadena")
        self.store.ingest_csv(project_id, "demo.csv", b"a,b\n1,2\n")
        valid, count, reason = self.store.verify_activity_chain()
        self.assertTrue(valid, reason)
        self.assertEqual(count, 2)

    def test_modified_raw_file_is_blocked(self):
        project_id = self.store.create_project("Integridad")
        self.store.ingest_csv(project_id, "demo.csv", b"a,b\n1,2\n")
        file_record = self.store.list_files(project_id)[0]
        raw_path = self.store.resolve_file_path(file_record)
        raw_path.write_bytes(b"a,b\n9,9\n")
        with self.assertRaises(IntegrityError):
            with self.store.verified_snapshot(file_record):
                self.fail("El análisis no debe comenzar si el hash no coincide.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
