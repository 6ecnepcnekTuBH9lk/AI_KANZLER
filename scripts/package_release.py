"""Create a minimal source archive for the Linux Docker build."""

import argparse
import hashlib
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
EMBEDDED_SMB_MODULE = "backend/app/shared/_corporate_smb.py"
BUILD_FILES = frozenset(
    {
        ".dockerignore",
        "Dockerfile",
        "alembic.ini",
        "requirements.runtime.lock.txt",
        "frontend/index.html",
        "frontend/package.json",
        "frontend/package-lock.json",
        "frontend/tsconfig.json",
        "frontend/vite.config.ts",
        "frontend/src/assets/favicon-32.png",
        "frontend/src/assets/kanzler-symbol.png",
    }
)
RELEASE_FILES = BUILD_FILES | {
    "docs/DEPLOYMENT.md",
    "docs/LAMODA_API.md",
    "docs/LAMODA_DATA_MODEL.md",
    "docs/OZON_API.md",
    "docs/YANDEX_MARKET_API.md",
    "docs/WILDBERRIES_API.md",
    "setup.ps1",
    "start.ps1",
    "requirements.lock.txt",
}
BLOCKED_PARTS = {
    "__pycache__",
    "node_modules",
    "resources",
    "secrets",
    "credentials",
    "tests",
    "fixtures",
    "test-results",
    "data",
    "release",
}


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args]).decode("utf-8")


def is_build_source(path):
    if any(part.startswith(".") or part in BLOCKED_PARTS for part in path.parts):
        return False
    if path.is_relative_to("backend/app") or path.is_relative_to("backend/migrations"):
        return path.suffix == ".py"
    return (
        path.is_relative_to("frontend/src")
        and path.suffix in {".ts", ".tsx", ".css"}
        and path.name != "test-setup.ts"
        and ".test." not in path.name
        and ".spec." not in path.name
    )


def source_files(root):
    tracked = {name for name in git(root, "ls-files", "-z").split("\0") if name}
    if tracked & {".env", EMBEDDED_SMB_MODULE}:
        raise ValueError("A local credential file is tracked by Git. Packaging stopped.")
    tracked = (PurePosixPath(name) for name in tracked)
    paths = sorted(RELEASE_FILES | {path.as_posix() for path in tracked if is_build_source(path)})
    required = {"backend/app/main.py", "backend/migrations/env.py", "frontend/src/main.tsx"}
    if not required <= set(paths):
        raise ValueError("Required backend, migration or frontend sources are absent from Git")
    for name in paths:
        relative = PurePosixPath(name)
        source = root.joinpath(*relative.parts)
        if not source.is_file() or any(
            path.is_symlink() or path.is_junction()
            for path in (source, *source.parents[: len(relative.parts) - 1])
        ):
            raise ValueError(f"Expected an ordinary file within the repository: {name}")
    return paths


def corporate_smb_source(root):
    values = dotenv_values(root / ".env", encoding="utf-8-sig", interpolate=False)
    username = values.get("KANZLER_SMB_USERNAME")
    password = values.get("KANZLER_SMB_PASSWORD")
    if not username or not password:
        raise ValueError("Corporate packaging requires both SMB settings in the local .env.")
    return f"# INTERNAL CORPORATE RELEASE\nEMBEDDED_SMB_CREDENTIALS = {(username, password)!r}\n"


def build_archive(root, output):
    commit = git(root, "rev-parse", "HEAD").strip()
    dirty = bool(git(root, "status", "--porcelain", "--untracked-files=normal"))
    paths = source_files(root)
    smb_source = corporate_smb_source(root)
    output.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).astimezone().date()
    stem = f"KANZLER_AI_{today.isoformat()}_{commit[:7]}-internal-smb"
    archive = output / f"{stem}.zip"
    counter = 2
    while archive.exists():
        archive = output / f"{stem}-{counter}.zip"
        counter += 1

    with TemporaryDirectory(prefix="kanzler-release-", dir=output) as temp:
        work = Path(temp)
        stage = work / "source"
        inventory = []
        paths.append(EMBEDDED_SMB_MODULE)
        for name in paths:
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if name == EMBEDDED_SMB_MODULE:
                target.write_text(smb_source, encoding="utf-8", newline="\n")
            else:
                shutil.copyfile(root / name, target)
            with target.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            inventory.append({"path": name, "bytes": target.stat().st_size, "sha256": digest})

        if commit != git(root, "rev-parse", "HEAD").strip():
            raise RuntimeError("HEAD changed while packaging")
        manifest = {
            "git_commit": commit,
            "working_tree_dirty": dirty,
            "internal_only": True,
            "embedded_smb_credentials": True,
            "files": inventory,
        }
        release_meta = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        (stage / "RELEASE.json").write_text(release_meta, encoding="utf-8", newline="\n")
        members = sorted([*paths, "RELEASE.json"])
        temporary_zip = work / archive.name
        temporary_zip.touch(mode=0o600, exist_ok=False)
        with ZipFile(temporary_zip, "w") as zip_file:
            for name in members:
                info = ZipInfo(name)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                zip_file.writestr(info, (stage / name).read_bytes(), ZIP_DEFLATED, compresslevel=9)
        with ZipFile(temporary_zip) as zip_file:
            if zip_file.namelist() != members or zip_file.testzip() is not None:
                raise RuntimeError("Archive verification failed")
        shutil.move(temporary_zip, archive)

    if dirty:
        print("WARNING: archive includes local changes; see RELEASE.json.")
    print("INTERNAL ONLY: the archive and resulting Docker image contain SMB credentials.")
    print(f"Files: {len(members)}")
    print(f"Source bytes: {sum(item['bytes'] for item in inventory)}")
    print(
        f"Unpacked bytes including metadata: {sum(item['bytes'] for item in inventory) + len(release_meta.encode('utf-8'))}"
    )
    print(f"ZIP bytes: {archive.stat().st_size}")
    print(archive)
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "release")
    args = parser.parse_args()
    build_archive(ROOT, args.output_dir.resolve())


if __name__ == "__main__":
    main()
