"""Ingest community pack submissions into the GitHub packs repository."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from typing import Any
import urllib.error
import urllib.request

from build_index import (
    load_authors_config,
    resolve_author_trust_tier,
    sync_index_files,
    validate_and_collect_index,
)
from pack_contract import (
    DEFAULT_BRANCH,
    DEFAULT_REPO_SLUG,
    PackContractError,
    canonicalize_and_validate_pack,
)


class SubmissionError(RuntimeError):
    """Raised when a pack submission fails policy, ownership, or contract checks."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _generate_pack_id(packs_dir: Path, seed: str) -> str:
    for attempt in range(8):
        material = f"{seed}:{attempt}:{secrets.token_hex(8)}".encode("utf-8")
        candidate = "pk_" + hashlib.sha256(material).hexdigest()[:20]
        if not (packs_dir / candidate).exists():
            return candidate
    raise SubmissionError("Unable to allocate unique pack_id")


def apply_submission_to_repo(
    repo_root: Path,
    raw_bytes: bytes,
    *,
    author_github_user_id: int,
    author_github_login: str,
    author_display_name: str = "",
    author_avatar_url: str = "",
    pack_id: str = "",
    title: str = "",
    description: str = "",
    release_notes: str = "",
    submission_id: str = "",
    repo_slug: str = DEFAULT_REPO_SLUG,
    branch: str = DEFAULT_BRANCH,
    max_bytes: int = 16 * 1024 * 1024,
    max_entries: int = 250_000,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Validate and stage a new pack or version inside repo_root."""
    if int(author_github_user_id) <= 0:
        raise SubmissionError("author_github_user_id must be positive")
    clean_login = str(author_github_login or "").strip()
    if not clean_login:
        raise SubmissionError("author_github_login is required")

    config = load_authors_config(repo_root)
    trust_tier = resolve_author_trust_tier(author_github_user_id, config, fallback_tier="new")
    if trust_tier == "banned":
        raise SubmissionError("حساب المساهم محظور من النشر في مجتمع Simsima.")

    try:
        validated = canonicalize_and_validate_pack(
            raw_bytes,
            max_bytes=max_bytes,
            max_entries=max_entries,
        )
    except PackContractError as exc:
        raise SubmissionError(str(exc)) from exc

    packs_dir = repo_root / "packs"
    packs_dir.mkdir(parents=True, exist_ok=True)
    timestamp = now_iso or _utc_now_iso()
    clean_pack_id = str(pack_id or "").strip()
    clean_desc = str(description or "").strip()[:2000]
    clean_notes = str(release_notes or "").strip()[:1000]
    clean_display = str(author_display_name or clean_login).strip()[:120] or clean_login
    clean_avatar = str(author_avatar_url or "").strip()[:512]

    author_record = {
        "author_id": f"gh_{int(author_github_user_id)}",
        "github_user_id": int(author_github_user_id),
        "github_login": clean_login,
        "display_name": clean_display,
        "avatar_url": clean_avatar,
        "trust_tier": trust_tier,
    }

    is_new_pack = not clean_pack_id
    if is_new_pack:
        clean_title = str(title or "").strip()[:160]
        if len(clean_title) < 2:
            raise SubmissionError("عنوان التعريب يجب أن يحتوي على حرفين على الأقل.")
        clean_pack_id = _generate_pack_id(
            packs_dir, f"{author_github_user_id}:{validated.game_id}:{validated.pack_sha256}:{submission_id}"
        )
        version_number = 1
        meta: dict[str, Any] = {
            "pack_id": clean_pack_id,
            "game_id": validated.game_id,
            "game_name": validated.game_title,
            "executable_name": validated.executable_name,
            "build_id": validated.target_build_id,
            "title": clean_title,
            "description": clean_desc,
            "source_lang": validated.source_language,
            "target_lang": validated.target_language,
            "latest_version": 1,
            "published_version": 1,
            "status": "approved",
            "downloads_count": 0,
            "created_at": timestamp,
            "updated_at": timestamp,
            "author": author_record,
            "versions": [],
        }
    else:
        meta_path = packs_dir / clean_pack_id / "metadata.json"
        if not meta_path.is_file():
            raise SubmissionError(f"تعريب الهدف غير موجود: {clean_pack_id}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        existing_author = meta.get("author") or {}
        owner_uid = int(existing_author.get("github_user_id") or 0)
        if owner_uid != int(author_github_user_id) and trust_tier != "moderator":
            raise SubmissionError("لا تملك صلاحية نشر إصدار جديد لهذا التعريب.")
        if str(meta.get("game_id") or "") != validated.game_id:
            raise SubmissionError("معرّف اللعبة في الملف المرفوع لا يطابق التعريب المحدد.")

        versions = list(meta.get("versions") or [])
        if versions:
            last_sha = str(versions[-1].get("pack_sha256") or "").strip().casefold()
            if last_sha == validated.pack_sha256:
                raise SubmissionError("هذه النسخة مطابقة تمامًا لآخر إصدار محفوظ لهذا التعريب.")

        version_number = int(meta.get("latest_version") or len(versions)) + 1
        meta["latest_version"] = version_number
        meta["published_version"] = version_number
        meta["status"] = "approved"
        meta["updated_at"] = timestamp
        if validated.game_title:
            meta["game_name"] = validated.game_title
        if validated.executable_name:
            meta["executable_name"] = validated.executable_name
        if validated.target_build_id:
            meta["build_id"] = validated.target_build_id
        if clean_desc:
            meta["description"] = clean_desc
        if owner_uid == int(author_github_user_id):
            meta["author"] = author_record

    rel_pack_path = f"packs/{clean_pack_id}/v{version_number}.json"
    abs_pack_path = repo_root / rel_pack_path
    abs_pack_path.parent.mkdir(parents=True, exist_ok=True)
    abs_pack_path.write_bytes(validated.canonical_bytes)

    version_entry = {
        "version_number": version_number,
        "file_path": rel_pack_path,
        "pack_sha256": validated.pack_sha256,
        "byte_size": len(validated.canonical_bytes),
        "entry_count": validated.entry_count,
        "build_id": validated.target_build_id,
        "release_notes": clean_notes,
        "status": "published",
        "role_counts": validated.role_counts,
        "trust_counts": validated.trust_counts,
        "review_counts": validated.review_counts,
        "origin_counts": validated.origin_counts,
        "created_at": timestamp,
    }
    versions_list = list(meta.get("versions") or [])
    versions_list.append(version_entry)
    meta["versions"] = versions_list

    meta_out = packs_dir / clean_pack_id / "metadata.json"
    meta_out.write_bytes(
        (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )

    published_immediately = (
        trust_tier in {"trusted", "moderator"} or bool(config.get("auto_publish_new_authors"))
    )
    mode = "direct" if published_immediately else "pull_request"

    if mode == "direct":
        desired_files, _count = validate_and_collect_index(
            repo_root, repo_slug=repo_slug, branch=branch, verify_blobs=True
        )
        sync_index_files(repo_root, desired_files)

    return {
        "mode": mode,
        "published_immediately": published_immediately,
        "pack_id": clean_pack_id,
        "version_number": version_number,
        "game_id": validated.game_id,
        "game_name": validated.game_title,
        "title": meta["title"],
        "entry_count": validated.entry_count,
        "pack_sha256": validated.pack_sha256,
        "author_login": clean_login,
        "author_trust_tier": trust_tier,
        "pack_rel_path": rel_pack_path,
    }


class _NoAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            new_req.remove_header("Authorization")
            new_req.remove_header("authorization")
        return new_req


def _github_api_request(
    url: str,
    token: str,
    *,
    method: str = "GET",
    accept: str = "application/vnd.github+json",
    json_body: dict[str, Any] | None = None,
) -> tuple[int, bytes]:
    data = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": accept,
        "User-Agent": "Simsima-Community-Packs-Ingest",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoAuthRedirectHandler())
    try:
        with opener.open(req, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        raise SubmissionError(f"GitHub API {method} {url} failed ({exc.code}): {body[:300]!r}") from exc


def _run_git(repo_root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        text=True,
        capture_output=True,
        check=check,
    )


def _ingest_from_github_dispatch(repo_root: Path) -> int:
    event_path = os.environ.get("GITHUB_EVENT_PATH") or ""
    token = os.environ.get("GITHUB_TOKEN") or ""
    repo_slug = os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO_SLUG
    if not event_path or not Path(event_path).is_file():
        raise SubmissionError("GITHUB_EVENT_PATH is missing")
    if not token:
        raise SubmissionError("GITHUB_TOKEN is required for dispatch ingestion")

    event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    payload = event.get("client_payload") or {}
    asset_id = int(payload.get("asset_id") or 0)
    if asset_id <= 0:
        raise SubmissionError("client_payload.asset_id must be positive")

    asset_api_url = f"https://api.github.com/repos/{repo_slug}/releases/assets/{asset_id}"
    try:
        _status, raw_bytes = _github_api_request(
            asset_api_url,
            token,
            accept="application/octet-stream",
        )
        result = apply_submission_to_repo(
            repo_root,
            raw_bytes,
            author_github_user_id=int(payload.get("author_github_user_id") or 0),
            author_github_login=str(payload.get("author_github_login") or ""),
            author_display_name=str(payload.get("author_display_name") or ""),
            author_avatar_url=str(payload.get("author_avatar_url") or ""),
            pack_id=str(payload.get("pack_id") or ""),
            title=str(payload.get("title") or ""),
            description=str(payload.get("description") or ""),
            release_notes=str(payload.get("release_notes") or ""),
            submission_id=str(payload.get("submission_id") or ""),
            repo_slug=repo_slug,
            branch=DEFAULT_BRANCH,
        )
    finally:
        try:
            _github_api_request(asset_api_url, token, method="DELETE")
        except Exception as cleanup_exc:  # pragma: no cover - best effort cleanup
            print(f"Warning: failed to delete staging asset {asset_id}: {cleanup_exc}", file=sys.stderr)

    _run_git(repo_root, "config", "user.name", "simsima-community-bot")
    _run_git(repo_root, "config", "user.email", "simsima-bot@users.noreply.github.com")

    sub_tag = str(payload.get("submission_id") or "manual")[:16]
    commit_msg = (
        f"feat(pack): {result['pack_id']} v{result['version_number']} "
        f"({result['game_id']}) by @{result['author_login']} [sub:{sub_tag}]"
    )
    if result["mode"] == "direct":
        _run_git(repo_root, "add", "packs", "index")
        _run_git(repo_root, "commit", "-m", commit_msg)
        for attempt in range(3):
            push = _run_git(repo_root, "push", "origin", f"HEAD:{DEFAULT_BRANCH}", check=False)
            if push.returncode == 0:
                break
            if attempt == 2:
                raise SubmissionError(f"Failed to push direct pack commit: {push.stderr}")
            _run_git(repo_root, "pull", "--rebase", "origin", DEFAULT_BRANCH)
    else:
        branch_name = f"submissions/{result['pack_id']}-v{result['version_number']}-{sub_tag}"
        _run_git(repo_root, "checkout", "-b", branch_name)
        _run_git(repo_root, "add", "packs")
        _run_git(repo_root, "commit", "-m", commit_msg)
        _run_git(repo_root, "push", "origin", branch_name)
        pr_body = "\n".join(
            [
                f"### طلب نشر تعريب جديد للمراجعة ({result['pack_id']} `v{result['version_number']}`)",
                "",
                f"- **المساهم:** @{result['author_login']} (`{result['author_trust_tier']}`)",
                f"- **اللعبة:** `{result['game_id']}` — {result['game_name'] or '(بدون اسم)'}",
                f"- **العنوان:** {result['title']}",
                f"- **عدد الجمل:** `{result['entry_count']}`",
                f"- **SHA-256:** `{result['pack_sha256']}`",
                "",
                "عند الموافقة، اضغط **Merge Pull Request** ليُضاف التعريب تلقائيًا إلى فهرس اللعبة.",
            ]
        )
        _github_api_request(
            f"https://api.github.com/repos/{repo_slug}/pulls",
            token,
            method="POST",
            json_body={
                "title": f"[Submission] {result['title']} v{result['version_number']} ({result['game_id']})",
                "head": branch_name,
                "base": DEFAULT_BRANCH,
                "body": pr_body,
            },
        )

    print(json.dumps(result, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest Simsima community pack submissions.")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--from-dispatch", action="store_true")
    args = parser.parse_args(argv)
    if not args.from_dispatch:
        parser.error("Only --from-dispatch CLI mode is currently supported.")
    return _ingest_from_github_dispatch(Path(args.repo_root).resolve())


if __name__ == "__main__":
    sys.exit(main())
