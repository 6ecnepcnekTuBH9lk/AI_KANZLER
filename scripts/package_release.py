"""Build or verify a corporate release. Only maintainers need --seal."""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.shared import update_kit as kit


def seal(root):
    paths = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"]).decode().split("\0")
    names = kit.REQUIRED | {name for name in paths if kit.allowed(name)}
    files = {name: kit.read_file(root, name, kit.MAX_BYTES) for name in names}
    (root / kit.LIST).write_bytes(kit.build_list(files))


def build_archive(root, output):
    name, data = kit.archive(root, kit.read_list(root))
    output.mkdir(parents=True, exist_ok=True)
    path = output / name
    for n in range(2, 10000):
        if not path.exists():
            break
        path = output / f"{Path(name).stem}-{n}.zip"
    with path.open("xb") as stream:
        stream.write(data)
    print(path)
    print(f"SHA-256 {kit.digest(data)}")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "release")
    options = parser.add_mutually_exclusive_group()
    options.add_argument(
        "--seal", action="store_true", help="Review staged inputs before updating the build list"
    )
    options.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.seal:
        seal(ROOT)
    elif args.check:
        kit.archive(ROOT, kit.read_list(ROOT))
    else:
        build_archive(ROOT, args.output_dir.resolve())


if __name__ == "__main__":
    main()
