"""Hash the predeclared conditions. Text hashes normalize CRLF to LF explicitly."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .protocol import ROOT, EvaluationError, canonical_bytes, read_json, sha256, write_json

FREEZE_GLOBS = (
    "evaluation/*.py", "evaluation/cases/*.json", "evaluation/config/*.json",
    "backend/app/*.py", "backend/tests/*.py", "backend/requirements*.txt",
    "docs/evaluation/*.md", "frontend/src/App.tsx", "frontend/src/api.ts",
    "frontend/tests/*.ts", "frontend/playwright.config.ts", ".github/workflows/ci.yml", ".gitattributes", ".gitignore",
)


def normalized_content(content: bytes) -> bytes:
    """Input files are UTF-8 text. Only line-endings are normalized; content is not."""
    return content.decode("utf-8-sig").replace("\r\n", "\n").encode("utf-8")


def protected_files(root: Path | None = None):
    root = root or ROOT
    return sorted({p.relative_to(root).as_posix() for pattern in FREEZE_GLOBS for p in root.glob(pattern) if p.is_file()})


def git(root, *args, input_bytes=None):
    try:
        return subprocess.check_output(["git", *args], cwd=root, input=input_bytes, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError) as error:
        raise EvaluationError("Gitのコミット状態を確認できません") from error


def create_manifest(path: str | Path, plan, config, dataset, root: Path | None = None):
    root = root or ROOT
    target = Path(path).resolve()
    if target.exists():
        raise EvaluationError("既存の固定マニフェストを上書きできません。新しい版と保存先を指定してください")
    files = {}
    for name in protected_files(root):
        content = normalized_content((root / name).read_bytes())
        files[name] = {"sha256": sha256(content), "git_blob": git(root, "hash-object", "--stdin", input_bytes=content).decode().strip()}
    manifest = {
        "format_version": 1, "experiment_id": config["experiment_id"],
        "hash_rule": "UTF-8 without BOM; CRLF normalized to LF; SHA-256 and Git blob of normalized bytes",
        "prepared_from_commit": git(root, "rev-parse", "HEAD").decode().strip(),
        "config_sha256": sha256(canonical_bytes(config)), "dataset_sha256": sha256(canonical_bytes(dataset)),
        "plan": plan, "protected_files": files,
    }
    write_json(target, manifest)
    return {"manifest": manifest, "manifest_sha256": manifest_hash(target), "path": str(target)}


def manifest_hash(path: str | Path):
    return sha256(canonical_bytes(read_json(path)))


def verify_manifest(path: str | Path, *, require_committed=False, root: Path | None = None):
    root = root or ROOT
    target = Path(path).resolve()
    manifest = read_json(target)
    if manifest.get("format_version") != 1 or not manifest.get("protected_files"):
        raise EvaluationError("固定マニフェストの形式が不正です")
    expected = manifest["protected_files"]
    if set(expected) != set(protected_files(root)):
        raise EvaluationError("固定した評価入力のファイル集合が変わっています。新しい版を事前固定してください")
    for name, record in expected.items():
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise EvaluationError("マニフェストの対象パスが不正です")
        content = normalized_content((root / name).read_bytes())
        if sha256(content) != record["sha256"]:
            raise EvaluationError(f"固定後に変更された入力があります: {name}")
        if require_committed:
            committed = normalized_content(git(root, "show", f"HEAD:{name}"))
            if sha256(committed) != record["sha256"]:
                raise EvaluationError(f"固定入力がHEADへコミットされていません: {name}")
    if require_committed:
        try:
            relative = target.relative_to(root).as_posix()
        except ValueError as error:
            raise EvaluationError("マニフェスト自体をプロジェクト内でコミットしてください") from error
        committed_manifest = git(root, "show", f"HEAD:{relative}")
        if sha256(canonical_bytes(json.loads(committed_manifest.decode("utf-8-sig")))) != manifest_hash(target):
            raise EvaluationError("マニフェスト自体がHEADと一致しません")
    return {"status": "verified", "manifest_sha256": manifest_hash(target), "files": len(expected), "committed": require_committed}
