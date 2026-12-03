import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_index import validate_and_collect_index
from sync_public import apply_publication


class ProjectMirrorTests(unittest.TestCase):
    def test_published_version_and_withdrawal_preserve_legacy_and_private_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "packs").mkdir()
            record = {
                "id": "sc_" + "1" * 32,
                "version": 3,
                "game_id": "sample",
                "title": "Translation",
                "owner": 7,
                "login": "author",
                "created": "2026-12-03T12:00:00Z",
            }
            data = json.dumps(
                {
                    "format": "simsima.translation_pack",
                    "pack_schema_version": 1,
                    "game": {"game_id": "sample"},
                    "entries": [{"source_raw": "Hi", "target_logical": "مرحبا"}],
                }
            ).encode()
            record["digest"] = hashlib.sha256(data).hexdigest()
            with self.assertRaises(ValueError):
                apply_publication(root, record, lambda _: b"wrong")
            apply_publication(root, record, lambda _: data)
            apply_publication(root, record, lambda _: self.fail("duplicate download"))
            _, count = validate_and_collect_index(root)
            self.assertEqual(count, 1)
            folder = root / "packs" / record["id"]
            self.assertEqual(
                {p.name for p in folder.iterdir()}, {"metadata.json", "v3.json"}
            )
            other = root / "packs" / "pk_existing"
            other.mkdir()
            apply_publication(
                root, {"id": record["id"], "withdrawn": True}, lambda _: self.fail()
            )
            self.assertFalse(folder.exists())
            self.assertTrue(other.exists())
            with self.assertRaises(ValueError):
                apply_publication(
                    root,
                    {"id": "pk_existing", "withdrawn": True},
                    lambda _: self.fail(),
                )
