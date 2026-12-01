"""Check the exact bytes of evidence distributed in this standalone repository."""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
import re


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "docs/evaluation/shipped-evidence.sha256"
DIRECTORIES = ("docs/evaluation", "evaluation/cases")
HEX_DIGEST = re.compile(r"[0-9a-f]{64}")


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def evidence_paths(root: Path) -> set[str]:
    files = set()
    for base in DIRECTORIES:
        directory = root / base
        if not directory.is_dir() or directory.is_symlink() or not directory.resolve().is_relative_to(root):
            raise ValueError(f"Missing or unsafe evidence directory: {base}")
        for path in directory.rglob("*"):
            name = path.relative_to(root).as_posix()
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise ValueError(f"Unsafe evidence path: {name}")
            if path.is_file() and name != MANIFEST:
                files.add(name)
    return files


def checksums(root: Path) -> dict[str, str]:
    expected = {}
    for line in (root / MANIFEST).read_text(encoding="utf-8").splitlines():
        digest, separator, name = line.partition("  ")
        path = PurePosixPath(name)
        if (not separator or not HEX_DIGEST.fullmatch(digest) or path.is_absolute()
                or ".." in path.parts or path.as_posix() != name or "\\" in name or name in expected):
            raise ValueError("Invalid or duplicate checksum entry")
        expected[name] = digest
    return expected


def verify(root: Path = ROOT) -> int:
    actual = evidence_paths(root)
    expected = checksums(root)
    if not expected or actual != set(expected):
        differing = sorted(actual.symmetric_difference(expected))
        raise ValueError("Evidence file set changed: " + ", ".join(differing))
    for name, digest in expected.items():
        if sha256(root / name) != digest:
            raise ValueError(f"SHA-256 mismatch: {name}")
    return len(expected)


if __name__ == "__main__":
    try:
        count = verify()
    except (OSError, ValueError) as error:
        raise SystemExit(f"Published evidence check failed: {error}") from None
    print(f"Verified SHA-256 for {count} distributed evidence files. No Git history or AI API needed.")
