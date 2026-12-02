"""Deterministic validator and index builder for Simsima Community Packs."""
from __future__ import annotations

import argparse
from pathlib import Path
import hashlib
import json
import sys
from typing import Any

from pack_contract import (
    DEFAULT_BRANCH,
    DEFAULT_REPO_SLUG,
    PackContractError,
    author_index_filename,
    canonicalize_and_validate_pack,
    game_index_filename,
)


def load_authors_config(repo_root: Path) -> dict[str, Any]:
    config_path = repo_root / "config" / "authors.json"
    if not config_path.is_file():
        return {"schema_version": 1, "auto_publish_new_authors": False, "authors": {}}
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise PackContractError("config/authors.json must contain a JSON object")
    authors = raw.get("authors")
    if authors is None:
        authors = {}
    if not isinstance(authors, dict):
        raise PackContractError("config/authors.json 'authors' must be an object")
    return {
        "schema_version": int(raw.get("schema_version") or 1),
        "auto_publish_new_authors": bool(raw.get("auto_publish_new_authors", False)),
        "authors": authors,
    }


def resolve_author_trust_tier(
    github_user_id: int | str,
    config: dict[str, Any],
    fallback_tier: str = "new",
) -> str:
    authors = config.get("authors") or {}
    entry = authors.get(str(github_user_id))
    if isinstance(entry, dict):
        tier = str(entry.get("trust_tier") or "").strip().casefold()
        if tier in {"new", "trusted", "moderator", "banned"}:
            return tier
    clean_fallback = str(fallback_tier or "new").strip().casefold()
    return clean_fallback if clean_fallback in {"new", "trusted", "moderator", "banned"} else "new"


def _deterministic_json_bytes(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n").encode("utf-8")


def _select_published_version(metadata: dict[str, Any]) -> dict[str, Any] | None:
    versions = metadata.get("versions") or []
    published_ver = int(metadata.get("published_version") or 0)
    if published_ver <= 0:
        return None
    for item in versions:
        if isinstance(item, dict) and int(item.get("version_number") or 0) == published_ver:
            return item
    return None


def validate_and_collect_index(
    repo_root: Path,
    *,
    repo_slug: str = DEFAULT_REPO_SLUG,
    branch: str = DEFAULT_BRANCH,
    verify_blobs: bool = True,
) -> tuple[dict[Path, bytes], int]:
    """Validate packs on disk and return desired deterministic index file map."""
    config = load_authors_config(repo_root)
    packs_dir = repo_root / "packs"
    if not packs_dir.is_dir():
        packs_dir.mkdir(parents=True, exist_ok=True)

    games_map: dict[str, list[tuple[tuple[int, int, str, str], dict[str, Any]]]] = {}
    authors_map: dict[str, dict[str, Any]] = {}
    approved_pack_count = 0

    for pack_dir in sorted(p for p in packs_dir.iterdir() if p.is_dir()):
        meta_path = pack_dir / "metadata.json"
        if not meta_path.is_file():
            raise PackContractError(f"Pack directory missing metadata.json: {pack_dir.name}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise PackContractError(f"{meta_path} must contain a JSON object")

        pack_id = str(meta.get("pack_id") or "").strip()
        if not pack_id or pack_id != pack_dir.name:
            raise PackContractError(f"{meta_path} pack_id '{pack_id}' mismatches folder '{pack_dir.name}'")

        game_id = str(meta.get("game_id") or "").strip()
        if not game_id:
            raise PackContractError(f"{meta_path} missing game_id")

        author_raw = meta.get("author")
        if not isinstance(author_raw, dict):
            raise PackContractError(f"{meta_path} missing author object")
        gh_uid = str(author_raw.get("github_user_id") or "").strip()
        if not gh_uid.isdigit():
            raise PackContractError(f"{meta_path} author missing numeric github_user_id")
        trust_tier = resolve_author_trust_tier(
            gh_uid,
            config,
            fallback_tier=str(author_raw.get("trust_tier") or "new"),
        )
        author_obj = {
            "author_id": str(author_raw.get("author_id") or f"gh_{gh_uid}"),
            "github_user_id": int(gh_uid),
            "github_login": str(author_raw.get("github_login") or ""),
            "display_name": str(author_raw.get("display_name") or author_raw.get("github_login") or ""),
            "avatar_url": str(author_raw.get("avatar_url") or ""),
            "trust_tier": trust_tier,
        }

        versions = meta.get("versions")
        if not isinstance(versions, list) or not versions:
            raise PackContractError(f"{meta_path} must list at least one version")

        seen_versions: set[int] = set()
        for ver_meta in versions:
            if not isinstance(ver_meta, dict):
                raise PackContractError(f"{meta_path} contains non-object version entry")
            vnum = int(ver_meta.get("version_number") or 0)
            if vnum < 1 or vnum in seen_versions:
                raise PackContractError(f"{meta_path} has invalid or duplicate version_number={vnum}")
            seen_versions.add(vnum)
            rel_path = str(ver_meta.get("file_path") or f"packs/{pack_id}/v{vnum}.json")
            expected_rel = f"packs/{pack_id}/v{vnum}.json"
            if rel_path != expected_rel:
                raise PackContractError(
                    f"{meta_path} v{vnum} file_path '{rel_path}' must equal '{expected_rel}'"
                )
            blob_path = repo_root / rel_path
            if not blob_path.is_file():
                raise PackContractError(f"Missing pack version file: {rel_path}")
            if verify_blobs:
                disk_bytes = blob_path.read_bytes()
                validated = canonicalize_and_validate_pack(disk_bytes)
                if validated.game_id != game_id:
                    raise PackContractError(
                        f"{rel_path} game_id '{validated.game_id}' differs from metadata '{game_id}'"
                    )
                if disk_bytes != validated.canonical_bytes:
                    raise PackContractError(
                        f"{rel_path} is not formatted canonically (re-run ingest or canonicalizer)"
                    )
                disk_sha = hashlib.sha256(disk_bytes).hexdigest()
                meta_sha = str(ver_meta.get("pack_sha256") or "").strip().casefold()
                if meta_sha != disk_sha or disk_sha != validated.pack_sha256:
                    raise PackContractError(f"{rel_path} SHA-256 mismatch with metadata.json")
                if int(ver_meta.get("entry_count") or 0) != validated.entry_count:
                    raise PackContractError(f"{rel_path} entry_count mismatch with metadata.json")

        status = str(meta.get("status") or "pending_review").strip().casefold()
        published_ver = _select_published_version(meta)
        author_file_key = author_index_filename(gh_uid)
        author_bucket = authors_map.setdefault(
            author_file_key,
            {
                "schema_version": 1,
                "author": author_obj,
                "packs": [],
            },
        )
        author_bucket["packs"].append(
            {
                "pack_id": pack_id,
                "game_id": game_id,
                "game_title": str(meta.get("game_name") or game_id),
                "game_name": str(meta.get("game_name") or ""),
                "title": str(meta.get("title") or ""),
                "description": str(meta.get("description") or ""),
                "source_lang": str(meta.get("source_lang") or "auto"),
                "target_lang": str(meta.get("target_lang") or "ar"),
                "latest_version": int(meta.get("latest_version") or max(seen_versions)),
                "published_version": int(meta.get("published_version") or 0),
                "status": status,
                "downloads_count": int(meta.get("downloads_count") or 0),
                "created_at": str(meta.get("created_at") or ""),
                "updated_at": str(meta.get("updated_at") or ""),
            }
        )

        if status != "approved" or published_ver is None or trust_tier == "banned":
            continue

        approved_pack_count += 1
        rel_file = str(published_ver.get("file_path"))
        download_url = f"https://raw.githubusercontent.com/{repo_slug}/{branch}/{rel_file}"
        entry_count = int(published_ver.get("entry_count") or 0)
        byte_size = int(published_ver.get("byte_size") or 0)
        build_id = str(published_ver.get("build_id") or "")
        trust_counts_dict = dict(published_ver.get("trust_counts") or {})
        verified_count = int(trust_counts_dict.get("verified") or 0)
        verified_ratio = round(verified_count / entry_count, 4) if entry_count > 0 else 0.0
        latest_ver_obj = {
            "version_number": int(published_ver.get("version_number") or 1),
            "entry_count": entry_count,
            "pack_sha256": str(published_ver.get("pack_sha256") or ""),
            "byte_size": byte_size,
            "size_bytes": byte_size,
            "build_id": build_id,
            "target_build_id": build_id,
            "release_notes": str(published_ver.get("release_notes") or ""),
            "status": str(published_ver.get("status") or "published"),
            "file_path": rel_file,
            "download_url": download_url,
            "verified_count": verified_count,
            "verified_ratio": verified_ratio,
            "role_counts": dict(published_ver.get("role_counts") or {}),
            "trust_counts": trust_counts_dict,
            "review_counts": dict(published_ver.get("review_counts") or {}),
            "origin_counts": dict(published_ver.get("origin_counts") or {}),
            "created_at": str(published_ver.get("created_at") or ""),
        }
        summary = {
            "pack_id": pack_id,
            "game_id": game_id,
            "game_name": str(meta.get("game_name") or ""),
            "executable_name": str(meta.get("executable_name") or ""),
            "build_id": build_id or str(meta.get("build_id") or ""),
            "title": str(meta.get("title") or ""),
            "description": str(meta.get("description") or ""),
            "source_lang": str(meta.get("source_lang") or "auto"),
            "target_lang": str(meta.get("target_lang") or "ar"),
            "published_version": int(meta.get("published_version") or 1),
            "status": status,
            "downloads_count": int(meta.get("downloads_count") or 0),
            "created_at": str(meta.get("created_at") or ""),
            "updated_at": str(meta.get("updated_at") or ""),
            "author": author_obj,
            "latest_version": latest_ver_obj,
        }
        games_map.setdefault(game_id, []).append(summary)

    desired_files: dict[Path, bytes] = {}
    catalog_games: list[dict[str, Any]] = []

    for game_id in sorted(games_map):
        items = games_map[game_id]
        ordered_packs = sorted(
            items,
            key=lambda summary: (
                -int(((summary.get("latest_version") or {}).get("trust_counts") or {}).get("verified") or 0),
                -int((summary.get("latest_version") or {}).get("entry_count") or 0),
                summary.get("pack_id") or "",
            ),
        )
        game_file = repo_root / "index" / "games" / game_index_filename(game_id)
        desired_files[game_file] = _deterministic_json_bytes(
            {
                "schema_version": 1,
                "game_id": game_id,
                "index_file": game_file.name,
                "packs_count": len(ordered_packs),
                "packs": ordered_packs,
            }
        )
        first = ordered_packs[0]
        catalog_games.append(
            {
                "game_id": game_id,
                "game_name": first.get("game_name") or "",
                "index_path": f"index/games/{game_file.name}",
                "packs_count": len(ordered_packs),
                "latest_updated_at": max(
                    (str(p.get("updated_at") or "") for p in ordered_packs),
                    default="",
                ),
            }
        )

    for author_file_key, bucket in sorted(authors_map.items()):
        bucket["packs"].sort(key=lambda item: (item.get("game_id") or "", item.get("pack_id") or ""))
        author_file = repo_root / "index" / "authors" / author_file_key
        desired_files[author_file] = _deterministic_json_bytes(bucket)

    catalog_file = repo_root / "index" / "catalog.json"
    desired_files[catalog_file] = _deterministic_json_bytes(
        {
            "schema_version": 1,
            "packs_count": approved_pack_count,
            "games_count": len(catalog_games),
            "games": catalog_games,
        }
    )

    return desired_files, approved_pack_count


def sync_index_files(repo_root: Path, desired_files: dict[Path, bytes]) -> list[Path]:
    """Write changed index files and delete obsolete ones; return changed paths."""
    changed: list[Path] = []
    index_root = repo_root / "index"
    index_root.mkdir(parents=True, exist_ok=True)

    existing_json = set()
    for sub in (index_root / "games", index_root / "authors"):
        if sub.is_dir():
            existing_json.update(p for p in sub.glob("*.json"))
    if (index_root / "catalog.json").is_file():
        existing_json.add(index_root / "catalog.json")

    desired_paths = set(desired_files.keys())
    for obsolete in sorted(existing_json - desired_paths):
        obsolete.unlink()
        changed.append(obsolete)

    for path, content in sorted(desired_files.items()):
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_bytes() != content:
            path.write_bytes(content)
            changed.append(path)
    return changed


def verify_index_sync(repo_root: Path, desired_files: dict[Path, bytes]) -> None:
    index_root = repo_root / "index"
    existing_json = set()
    for sub in (index_root / "games", index_root / "authors"):
        if sub.is_dir():
            existing_json.update(p for p in sub.glob("*.json"))
    if (index_root / "catalog.json").is_file():
        existing_json.add(index_root / "catalog.json")

    desired_paths = set(desired_files.keys())
    stale = sorted(existing_json - desired_paths)
    if stale:
        raise PackContractError(f"Obsolete index file(s) present: {[p.name for p in stale]}")
    for path, content in sorted(desired_files.items()):
        if not path.is_file() or path.read_bytes() != content:
            raise PackContractError(f"Index file out of sync: {path.relative_to(repo_root)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Simsima packs and build index JSONs.")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--repo", default=DEFAULT_REPO_SLUG)
    parser.add_argument("--branch", default=DEFAULT_BRANCH)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="Validate packs and update index JSONs.")
    group.add_argument("--verify", action="store_true", help="Verify packs and index integrity.")
    parser.add_argument(
        "--skip-index-sync-check",
        action="store_true",
        help="Validate packs and metadata only without checking index JSON sync (useful for PRs).",
    )
    args = parser.parse_args(argv)

    root = Path(args.repo_root).resolve()
    desired_files, pack_count = validate_and_collect_index(
        root,
        repo_slug=args.repo,
        branch=args.branch,
        verify_blobs=True,
    )
    if args.write:
        changed = sync_index_files(root, desired_files)
        print(f"Indexed {pack_count} approved pack(s); updated {len(changed)} file(s).")
        return 0
    if not args.skip_index_sync_check:
        verify_index_sync(root, desired_files)
    print(f"Verified {pack_count} approved pack(s) cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
