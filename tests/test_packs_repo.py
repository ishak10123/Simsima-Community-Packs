"""Unit and workflow tests for Simsima Community Packs repository scripts."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from build_index import main as build_index_main, sync_index_files, validate_and_collect_index
from ingest_submission import SubmissionError, apply_submission_to_repo
from pack_contract import PackContractError, canonicalize_and_validate_pack, game_index_filename


def _sample_pack_bytes(
    *,
    game_id: str = "steam:2442460",
    title: str = "Citizen Sleeper 2",
    executable_name: str = r"C:\Users\alice\Desktop\Citizen Sleeper 2.exe",
    target_logical: str = "قائمة البداية",
    review_status: str = "approved",
) -> bytes:
    payload = {
        "format": "simsima.translation_pack",
        "pack_schema_version": 1,
        "game": {
            "game_id": game_id,
            "title": title,
            "engine_id": "unity",
            "runtime_variant": "mono",
            "executable_name": executable_name,
            "steam_appid": "2442460",
            "build_id": "1654321",
        },
        "source_language": "en",
        "target_language": "ar",
        "entry_count": 1,
        "entries": [
            {
                "unit_id": "u1",
                "source_lang": "en",
                "target_lang": "ar",
                "anchor_type": "text",
                "anchor_key": "",
                "role": "ui",
                "source_raw": "Start Menu",
                "target_logical": target_logical,
                "origin": "human_edited",
                "trust_level": "verified",
                "review_status": review_status,
                "extra_secret_field": "must_be_stripped",
            }
        ],
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class CommunityPacksRepoTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "config").mkdir(parents=True, exist_ok=True)
        (self.root / "packs").mkdir(parents=True, exist_ok=True)
        (self.root / "index").mkdir(parents=True, exist_ok=True)
        (self.root / "config" / "authors.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "auto_publish_new_authors": False,
                    "authors": {
                        "1001": {"github_login": "moduser", "trust_tier": "moderator"},
                        "2002": {"github_login": "trusteduser", "trust_tier": "trusted"},
                        "9999": {"github_login": "baduser", "trust_tier": "banned"},
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_game_index_filename_is_deterministic_and_url_safe(self) -> None:
        name = game_index_filename("steam:2442460")
        self.assertTrue(name.startswith("steam-2442460-"))
        self.assertTrue(name.endswith(".json"))
        self.assertNotIn(":", name)
        self.assertNotIn("%", name)
        self.assertEqual(name, game_index_filename("steam:2442460"))
        self.assertNotEqual(name, game_index_filename("steam:1466640"))

    def test_canonicalizer_strips_paths_and_rejects_shaped_arabic(self) -> None:
        validated = canonicalize_and_validate_pack(_sample_pack_bytes())
        self.assertEqual(validated.executable_name, "Citizen Sleeper 2.exe")
        canonical = json.loads(validated.canonical_bytes.decode("utf-8"))
        self.assertNotIn("extra_secret_field", canonical["entries"][0])

        shaped = _sample_pack_bytes(target_logical="ﻻ")
        with self.assertRaises(PackContractError):
            canonicalize_and_validate_pack(shaped)

    def test_trusted_direct_submission_updates_indexes_and_verifies_cleanly(self) -> None:
        res1 = apply_submission_to_repo(
            self.root,
            _sample_pack_bytes(target_logical="القائمة الرئيسية"),
            author_github_user_id=2002,
            author_github_login="trusteduser",
            title="تعريب تجربة",
            description="وصف مختصر",
            submission_id="sub-1",
            repo_slug="ishak10123/Simsima-Community-Packs",
        )
        self.assertEqual(res1["mode"], "direct")
        self.assertTrue(res1["published_immediately"])
        self.assertEqual(res1["version_number"], 1)

        pack_id = res1["pack_id"]
        game_file = self.root / "index" / "games" / game_index_filename("steam:2442460")
        self.assertTrue(game_file.is_file())
        game_index = json.loads(game_file.read_text(encoding="utf-8"))
        self.assertEqual(game_index["packs_count"], 1)
        entry = game_index["packs"][0]
        self.assertEqual(entry["pack_id"], pack_id)
        self.assertEqual(
            entry["latest_version"]["download_url"],
            f"https://raw.githubusercontent.com/ishak10123/Simsima-Community-Packs/main/packs/{pack_id}/v1.json",
        )

        # Updating version by another non-owner fails
        with self.assertRaises(SubmissionError):
            apply_submission_to_repo(
                self.root,
                _sample_pack_bytes(target_logical="محاولة انتحال"),
                author_github_user_id=3003,
                author_github_login="otheruser",
                pack_id=pack_id,
            )

        # Updating with exact same bytes fails duplicate check
        with self.assertRaises(SubmissionError):
            apply_submission_to_repo(
                self.root,
                _sample_pack_bytes(target_logical="القائمة الرئيسية"),
                author_github_user_id=2002,
                author_github_login="trusteduser",
                pack_id=pack_id,
            )

        # Real v2 update succeeds and passes --verify
        res2 = apply_submission_to_repo(
            self.root,
            _sample_pack_bytes(target_logical="القائمة الرئيسية المحدثة"),
            author_github_user_id=2002,
            author_github_login="trusteduser",
            pack_id=pack_id,
            release_notes="تحديث v2",
        )
        self.assertEqual(res2["version_number"], 2)
        rc = build_index_main(
            [
                "--repo-root",
                str(self.root),
                "--repo",
                "ishak10123/Simsima-Community-Packs",
                "--verify",
            ]
        )
        self.assertEqual(rc, 0)

    def test_new_contributor_uses_pull_request_mode_without_mutating_shared_index(self) -> None:
        res = apply_submission_to_repo(
            self.root,
            _sample_pack_bytes(target_logical="ترجمة مساهم جديد"),
            author_github_user_id=4004,
            author_github_login="newauthor",
            title="تعريب مساهم جديد",
            submission_id="sub-new",
        )
        self.assertEqual(res["mode"], "pull_request")
        self.assertFalse(res["published_immediately"])
        # Shared game index on main is not touched in PR mode until merged
        game_file = self.root / "index" / "games" / game_index_filename("steam:2442460")
        self.assertFalse(game_file.exists())

        # Verify succeeds in PR mode with --skip-index-sync-check
        rc = build_index_main(
            [
                "--repo-root",
                str(self.root),
                "--verify",
                "--skip-index-sync-check",
            ]
        )
        self.assertEqual(rc, 0)

        # Once merged to main, --write populates the game index cleanly
        build_index_main(
            [
                "--repo-root",
                str(self.root),
                "--repo",
                "ishak10123/Simsima-Community-Packs",
                "--write",
            ]
        )
        self.assertTrue(game_file.is_file())

    def test_banned_author_is_rejected_and_tampered_blob_fails_verify(self) -> None:
        with self.assertRaises(SubmissionError):
            apply_submission_to_repo(
                self.root,
                _sample_pack_bytes(),
                author_github_user_id=9999,
                author_github_login="baduser",
                title="محظور",
            )

        res = apply_submission_to_repo(
            self.root,
            _sample_pack_bytes(),
            author_github_user_id=1001,
            author_github_login="moduser",
            title="حزمة المشرف",
        )
        pack_file = self.root / "packs" / res["pack_id"] / "v1.json"
        pack_file.write_bytes(b'{"tampered": true}\n')
        with self.assertRaises(PackContractError):
            validate_and_collect_index(self.root, verify_blobs=True)

    def test_auto_publish_new_authors_allows_direct_publish_when_enabled(self) -> None:
        cfg_path = self.root / "config" / "authors.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["auto_publish_new_authors"] = True
        cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

        res = apply_submission_to_repo(
            self.root,
            _sample_pack_bytes(target_logical="نشر مباشر لمساهم جديد"),
            author_github_user_id=5005,
            author_github_login="brandnewuser",
            title="تعريب مباشر",
            submission_id="sub-auto",
        )
        self.assertEqual(res["mode"], "direct")
        self.assertTrue(res["published_immediately"])
        game_file = self.root / "index" / "games" / game_index_filename("steam:2442460")
        self.assertTrue(game_file.is_file())

    def test_actual_repo_state_verifies_cleanly(self) -> None:
        # Protects the real committed repository state and live policy on every CI run
        cfg = json.loads((REPO_ROOT / "config" / "authors.json").read_text(encoding="utf-8"))
        self.assertTrue(bool(cfg.get("auto_publish_new_authors")))
        rc = build_index_main(["--repo-root", str(REPO_ROOT), "--verify"])
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
