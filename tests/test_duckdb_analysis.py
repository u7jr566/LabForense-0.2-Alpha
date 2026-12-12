from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

from app.core import aggregate_decimal, inspect_csv_with_duckdb


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "DuckDB no está instalado en este entorno")
class DuckDBAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.csv_path = Path(self.temp.name) / "synthetic.csv"
        self.csv_path.write_text(
            "codigo,categoria,importe\n"
            "00123,Obras,0.10\n"
            "00124,Obras,0.20\n"
            "00125,Servicios,N/D\n"
            "00126,Servicios,texto\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_inspection_preserves_leading_zeroes(self):
        result = inspect_csv_with_duckdb(self.csv_path, ",")
        self.assertEqual(result["row_count"], 4)
        self.assertEqual(result["preview"][0]["codigo"], "00123")

    def test_decimal_aggregation_is_exact_and_reports_bad_values(self):
        result = aggregate_decimal(self.csv_path, ",", "categoria", "importe")
        self.assertEqual(result["rows"], 4)
        self.assertEqual(result["valid"], 2)
        self.assertEqual(result["null"], 1)
        self.assertEqual(result["invalid"], 1)
        obras = next(row for row in result["results"] if row["Categoría"] == "Obras")
        self.assertEqual(obras["Suma exacta (Decimal)"], "0.3")


if __name__ == "__main__":
    unittest.main(verbosity=2)
