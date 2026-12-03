import hashlib
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_index import validate_and_collect_index
from sync_public import apply_publication, read_public


class ProjectMirrorTests(unittest.TestCase):
    def test_gateway_request_identifies_the_public_mirror(self):
        with patch("sync_public.urlopen") as open_request:
            open_request.return_value.__enter__.return_value.read.return_value = b"{}"
            self.assertEqual(read_public("/v2/publications"), b"{}")
            request = open_request.call_args.args[0]
            self.assertIn("Simsima-Community-Packs", request.get_header("User-agent"))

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
