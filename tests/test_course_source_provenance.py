"""The legacy course importer must not invent the source of a local copy."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from surpac_bridge.datasets import TABLES, intake


class CourseSourceProvenanceTests(unittest.TestCase):
    def test_local_copy_does_not_claim_an_unknown_original_location(self):
        rows = {
            "collar": "H1,20,100,7,10,,core",
            "survey": "H1,0,-60,90",
            "lithology": "H1,S1,0,10,rock",
            "assay": "H1,S1,0,10,0.5",
        }
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            source = project / "data/raw/b0-drillholes"
            source.mkdir(parents=True)
            for table, (filename, _) in TABLES.items():
                (source / filename).write_text("孔号，字段\n" + rows[table] + "\n", encoding="gb18030")
            intake(project)
            manifest = json.loads((project / "data/manifests/b0-drillholes.json").read_text(encoding="utf-8"))
            self.assertTrue(manifest["source_root"] is None, "original source location must remain unknown")
            self.assertEqual(manifest["local_copy_root"], "data/raw/b0-drillholes")
            self.assertEqual({item["path"] for item in manifest["files"]}, {
                "data/raw/b0-drillholes/" + filename for filename, _ in TABLES.values()
            })


if __name__ == "__main__":
    unittest.main()
