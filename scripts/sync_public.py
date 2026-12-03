"""Mirror explicit public snapshots into the legacy catalog. Never read private storage."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.request import Request, urlopen

from build_index import (
    load_authors_config,
    resolve_author_trust_tier,
    sync_index_files,
    validate_and_collect_index,
)
from pack_contract import canonicalize_and_validate_pack

ORIGIN = "https://simsima-community-gateway.simsima.workers.dev"
PROJECT = re.compile(r"sc_[0-9a-f]{32}")
MARKER = "simsima-community-v2"


def read_public(path):
    request = Request(
        ORIGIN + path,
        headers={"User-Agent": "Simsima-Community-Packs/1.0 (+https://github.com/ishak10123/Simsima-Community-Packs)"},
    )
    with urlopen(request, timeout=30) as response:
        data = response.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024:
        raise ValueError("Public response exceeded allowed size")
    return data


def apply_publication(root, item, download=read_public):
    project = item.get("id", "")
    if not PROJECT.fullmatch(project):
        raise ValueError("Invalid public project ID")
    folder = root / "packs" / project
    meta_file = folder / "metadata.json"
    if folder.is_symlink() or meta_file.is_symlink():
        raise ValueError("Unexpected project path")
    existing = json.loads(meta_file.read_bytes()) if meta_file.is_file() else None
    if folder.exists() and (not existing or existing.get("managed_by") != MARKER):
        raise ValueError("Refusing to replace an unmanaged pack")

    def remove_old_files(keep=None):
        for entry in folder.iterdir():
            if entry.is_symlink() or not (
                entry.name == "metadata.json"
                or re.fullmatch(r"v[1-9][0-9]*\.json", entry.name)
            ):
                raise ValueError("Unexpected managed file")
            if entry.name not in (keep, "metadata.json"):
                entry.unlink()

    config = load_authors_config(root)
    blocked = (
        not item.get("withdrawn")
        and resolve_author_trust_tier(item["owner"], config) == "banned"
    )
    if item.get("withdrawn") is True or blocked:
        if existing:
            remove_old_files()
            meta_file.unlink()
            folder.rmdir()
        return
    n = item["version"]
    if type(n) is not int or n < 1:
        raise ValueError("Invalid version")
    if existing and existing["gateway_snapshot"] == item:
        return
    raw = download(f"/v2/projects/{project}/versions/{n}/file")
    if hashlib.sha256(raw).hexdigest() != item["digest"]:
        raise ValueError("Public snapshot digest changed during sync")
    pack = canonicalize_and_validate_pack(raw)
    if pack.game_id != item["game_id"]:
        raise ValueError("Public snapshot game changed")
    name = f"v{n}.json"
    record = {
        "version_number": n,
        "file_path": f"packs/{project}/{name}",
        "pack_sha256": pack.pack_sha256,
        "byte_size": len(pack.canonical_bytes),
        "entry_count": pack.entry_count,
        "build_id": pack.target_build_id,
        "status": "published",
        "role_counts": pack.role_counts,
        "trust_counts": pack.trust_counts,
        "origin_counts": pack.origin_counts,
        "review_counts": pack.review_counts,
        "created_at": item["created"],
    }
    author = {
        "author_id": f"gh_{item['owner']}",
        "github_user_id": item["owner"],
        "github_login": item["login"],
        "display_name": item["login"],
        "trust_tier": resolve_author_trust_tier(item["owner"], config),
    }
    meta = {
        "managed_by": MARKER,
        "gateway_snapshot": item,
        "pack_id": project,
        "game_id": pack.game_id,
        "game_name": pack.game_title,
        "executable_name": pack.executable_name,
        "build_id": pack.target_build_id,
        "title": item["title"],
        "source_lang": pack.source_language,
        "target_lang": pack.target_language,
        "latest_version": n,
        "published_version": n,
        "status": "approved",
        "created_at": item["created"],
        "updated_at": item["created"],
        "author": author,
        "versions": [record],
    }
    folder.mkdir(exist_ok=True, parents=True)
    remove_old_files(name)
    (folder / name).write_bytes(pack.canonical_bytes)
    meta_file.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def snapshot():
    cursor = ""
    records = []
    while True:
        response = json.loads(read_public("/v2/publications?after=" + cursor))
        records.extend(response["items"])
        following = response["next"]
        if following is None:
            return records
        if not PROJECT.fullmatch(following) or following <= cursor:
            raise ValueError("Invalid catalog cursor")
        cursor = following


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    records = snapshot()
    for entry in records:
        apply_publication(root, entry)
    if records != snapshot():
        raise SystemExit("Public catalog changed during synchronization; retry.")
    files, _ = validate_and_collect_index(root)
    sync_index_files(root, files)
