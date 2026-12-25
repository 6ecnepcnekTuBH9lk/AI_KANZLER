"""One sealed file list for Docker, the installed application and the release CLI."""

import hashlib
import io
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from time import monotonic
from zipfile import ZIP_DEFLATED, ZipFile

LIST = ".dockerignore"
MANIFEST = "RELEASE.json"
HISTORY = "backend/app/private/marketplace-v1.bundle"
HISTORY_DIGEST = "2c5f688ed27998292485ff90dec22cba295e5dc2e65d4a9ceb0b47e320860bf9"
MAX_BYTES = 32 * 1024 * 1024
TIMEOUT = 30
COMMANDS = ["install.sh", "update.sh", "backup.sh", "restore.sh"]
REQUIRED = {
    *COMMANDS,
    "scripts/deploy.py",
    "scripts/storage_probe.py",
    "Dockerfile",
    "compose.yaml",
    "deploy.env.example",
    "alembic.ini",
    "requirements.runtime.lock.txt",
    "requirements.lock.txt",
    "start.ps1",
    "setup.ps1",
    "scripts/package_release.py",
    "docs/DEPLOYMENT.md",
    "docs/ARCHITECTURE.md",
    "docs/MARKETPLACE_AUTOMATION.md",
    "docs/MARKETPLACE_CATALOG_AUTOMATION.md",
    "docs/MARKETPLACE_MUP_ROS_FINANCE.md",
    "docs/LAMODA_API.md",
    "docs/LAMODA_DATA_MODEL.md",
    "docs/OZON_API.md",
    "docs/YANDEX_MARKET_API.md",
    "docs/WILDBERRIES_API.md",
    "docs/ONE_C_MASTER_DATA_IMPORT.md",
    "docs/PRODUCT_MATCHING.md",
    "frontend/package.json",
    "frontend/package-lock.json",
    "frontend/index.html",
    "frontend/tsconfig.json",
    "frontend/vite.config.ts",
    "frontend/public/kanzler-ai-logo.png",
    "backend/app/main.py",
    "backend/migrations/env.py",
    "backend/migrations/versions/0001_initial.py",
    "backend/app/shared/update_kit.py",
    "frontend/src/main.tsx",
}


class InvalidKit(ValueError):
    pass


def allowed(name):
    if name in REQUIRED or name == HISTORY:
        return True
    if not re.fullmatch(r"[A-Za-z0-9_./-]+", name):
        return False
    path = PurePosixPath(name)
    if path.as_posix() != name or any(
        part.startswith(".")
        or part.lower()
        in {
            "resources",
            "private",
            "credentials",
            "secrets",
            "tests",
            "fixtures",
            "node_modules",
            "data",
            "release",
            "__pycache__",
            "_corporate_smb.py",
            "marketplacetestfixtures.ts",
        }
        for part in path.parts
    ):
        return False
    if name.startswith(("backend/app/", "backend/migrations/")):
        return name.endswith(".py")
    return (
        name.startswith("frontend/src/")
        and path.suffix in {".ts", ".tsx", ".css", ".ico", ".png", ".svg"}
        and not any(p in name for p in (".test.", ".spec.", "test-setup."))
    )


def read_file(root, name, limit):
    path = root
    for part in PurePosixPath(name).parts:
        path /= part
        if path.is_symlink() or path.is_junction():
            raise InvalidKit
    if not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1:
        raise InvalidKit
    if path.stat().st_size > limit:
        raise InvalidKit
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise InvalidKit
    return data


def normalized(name, data):
    if name.endswith((".ico", ".png", ".bundle")):
        return data
    return data.replace(b"\r\n", b"\n")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def inventory(files):
    return [{"path": k, "bytes": len(v), "sha256": digest(v)} for k, v in sorted(files.items())]


def build_list(files):
    """Line endings may differ between a Windows checkout and a Linux build."""
    if not REQUIRED <= files.keys() or any(not allowed(name) for name in files):
        raise InvalidKit
    hashes = {name: digest(normalized(name, data)) for name, data in files.items()}
    hashes[HISTORY] = HISTORY_DIGEST
    seal = digest(json.dumps(hashes, sort_keys=True).encode())
    entries = "\n".join("!" + name for name in sorted(hashes))
    return f"# KANZLER AI sha256 {seal}\n**\n!{LIST}\n!{MANIFEST}\n{entries}\n".encode()


def check_time(start):
    if monotonic() - start > TIMEOUT:
        raise InvalidKit


def read_list(root):
    return normalized(LIST, read_file(root, LIST, 128 * 1024))


def read_kit(root, expected, start):
    if read_list(root) != expected:
        raise InvalidKit
    names = [line.removeprefix("!") for line in expected.decode().splitlines()[4:]]
    if len(names) > 1500 or len({n.lower() for n in names}) != len(names):
        raise InvalidKit
    files = {}
    remaining = MAX_BYTES - len(expected)
    for name in names:
        check_time(start)
        if not allowed(name):
            raise InvalidKit
        data = read_file(root, name, remaining)
        remaining -= len(data)
        files[name] = normalized(name, data) if name in COMMANDS else data
    if digest(files.get(HISTORY, b"")) != HISTORY_DIGEST or build_list(files) != expected:
        raise InvalidKit
    files[LIST] = read_file(root, LIST, 128 * 1024)
    if normalized(LIST, files[LIST]) != expected:
        raise InvalidKit
    return files


def installed_commit(root, files):
    if (root / MANIFEST).exists():
        meta = json.loads(read_file(root, MANIFEST, 512 * 1024))
        if (
            not isinstance(meta, dict)
            or meta.get("format") != 2
            or meta.get("deployment") != deployment()
            or meta.get("build_sha256") != files[LIST].splitlines()[0].split()[-1].decode()
            or meta.get("files") != inventory(files)
        ):
            raise InvalidKit
        commit = meta.get("git_commit")
        if commit is not None and not re.fullmatch(r"[0-9a-f]{40}", str(commit)):
            raise InvalidKit
        return commit
    if not (root / ".git").is_dir():
        return None

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL, timeout=4)

    try:
        commit = git("rev-parse", "HEAD").decode().strip()
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            return None
        blobs = {}
        for entry in git("ls-tree", "-rz", commit).split(b"\0"):
            if entry:
                mode, name = entry.split(b"\t", 1)
                blobs[name.decode()] = mode.split()[-1].decode("ascii")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    for name, data in files.items():
        if name == HISTORY:
            continue
        # Match Git's blob representation, independently of the state of the index.
        if not any(
            hashlib.sha1(f"blob {len(v)}\0".encode() + v, usedforsecurity=False).hexdigest()
            == blobs.get(name)
            for v in (data, normalized(name, data))
        ):
            return None
    return commit


def deployment():
    return {"scripts": COMMANDS, "data_dir": "/data", "backup_format": 1}


def archive(root: Path, expected: bytes):
    start = monotonic()
    files = read_kit(root, expected, start)
    commit = installed_commit(root, files)
    version = json.loads(files["frontend/package.json"])["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise InvalidKit
    now = datetime.now(UTC)
    build = expected.splitlines()[0].split()[-1].decode()
    meta = {
        "format": 2,
        "deployment": deployment(),
        "version": version,
        "created_at": now.isoformat(),
        "git_commit": commit,
        "build_sha256": build,
        "internal_only": True,
        "purpose": "KANZLER AI installation and update",
        "migrations": {"alembic": "0001", "marketplace": 1},
        "requirements": "Local Docker Linux, Python 3.9+, OpenSSL, persistent /data or Windows Python 3.12+, Node 22.13 (22.x) or 24+",
        "files": inventory(files),
    }
    files[MANIFEST] = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode()
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as package:
        for name in sorted(files):
            check_time(start)
            package.writestr(name, files[name])
    if output.tell() > MAX_BYTES:
        raise InvalidKit
    with ZipFile(output) as package:
        if package.namelist() != sorted(files) or package.testzip() is not None:
            raise InvalidKit
    check_time(start)
    return f"KANZLER_AI_update_{now.date()}_{version}_{build[:10]}.zip", output.getvalue()
