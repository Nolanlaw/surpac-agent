"""Pinned native examples can describe a different table view from the GUI."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.native_functions import body_for, declared_specs, _validate_locations


class NativeTableVariantTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {"VG RELOAD": {"frm20460": ["windows"]}}
        self.definitions = {"frm20460": dict(literal_parameters_available=True, fields={}, tables={
            "windows": dict(columns={
                "azimuth": dict(format="double", low_bound=0, high_bound=360, null=False),
                "plunge": dict(format="double", low_bound=-90, high_bound=90, null=False),
                "spread": dict(format="double", low_bound=0, high_bound=90, null=False),
                "horizontal_spread": dict(format="double", low_bound=0, high_bound=90),
            })})}
        self.documented = dict(parameters={}, forms={"frm20460": {"windows": dict(
            columns=["azimuth", "plunge", "spread", "chart_colour"])}})

    def render(self, columns, row, documented=True):
        specs = declared_specs(self.catalog["VG RELOAD"], self.definitions,
                               self.documented if documented else None)
        return body_for("VG RELOAD", {"frm20460": {"windows": dict(columns=columns, rows=[row])}},
                        self.catalog, parameter_specs=specs, mode="apply")

    def test_exact_documented_layout_keeps_hidden_native_column(self):
        body = self.render(["azimuth", "plunge", "spread", "chart_colour"], [90, 0, 90, "black"])
        self.assertIn("windows=table {azimuth plunge spread chart_colour}", body)
        self.assertIn('"90" "0" "90" "black"', body)

    def test_installed_layout_remains_available_with_pinned_example(self):
        body = self.render(["azimuth", "plunge", "spread", "horizontal_spread"], [90, 0, 90, 11.25])
        self.assertIn("windows=table {azimuth plunge spread horizontal_spread}", body)

    def test_reordered_hybrid_and_invented_layouts_are_rejected(self):
        for columns in (["plunge", "azimuth", "spread", "chart_colour"],
                        ["azimuth", "plunge", "chart_colour", "horizontal_spread"],
                        ["azimuth", "plunge", "spread", "arbitrary"]):
            with self.subTest(columns=columns), self.assertRaisesRegex(ValueError, "columns/order"):
                self.render(columns, [90, 0, 90, "black"])

    def test_shared_numeric_bounds_still_apply_to_documented_layout(self):
        with self.assertRaisesRegex(ValueError, "bound"):
            self.render(["azimuth", "plunge", "spread", "chart_colour"], [361, 0, 90, "black"])

    def test_hidden_column_needs_an_actual_documented_schema(self):
        with self.assertRaisesRegex(ValueError, "columns/order"):
            self.render(["azimuth", "plunge", "spread", "chart_colour"], [90, 0, 90, "black"], False)

    def test_scalar_table_conflict_is_still_an_error(self):
        self.documented["forms"]["frm20460"]["windows"] = "scalar"
        with self.assertRaisesRegex(ValueError, "structure"):
            declared_specs(self.catalog["VG RELOAD"], self.definitions, self.documented)

    def test_hidden_file_column_cannot_escape_owned_work_copy(self):
        self.documented["forms"]["frm20460"]["windows"]["columns"][-1] = "filename"
        self.render(["azimuth", "plunge", "spread", "filename"], [90, 0, 90, "safe.str"])
        with self.assertRaisesRegex(ValueError, "owned work-copy"):
            _validate_locations(ROOT / "runs/example", {"frm20460": {"windows": dict(
                columns=["azimuth", "plunge", "spread", "filename"],
                rows=[[90, 0, 90, "../original.str"]])}}, None)


if __name__ == "__main__":
    unittest.main()
