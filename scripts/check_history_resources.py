"""Verify the three approved historical sales workbooks without changing them."""

import json
import sys
from hashlib import file_digest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.modules.merchandise.history import DEFAULT_DIRECTORY, REQUIRED_FILES, resource_directory


def main():
    path = ROOT / "docs/RESOURCE_MANIFEST.json"
    if not path.is_file():
        print(
            "Для проверки исторических книг требуется локальный манифест docs/RESOURCE_MANIFEST.json.",
            file=sys.stderr,
        )
        return 1
    manifest = json.loads(path.read_text(encoding="utf-8"))
    directory = resource_directory()
    print(f"Каталог исторических книг: {directory}")
    errors = []
    for name in REQUIRED_FILES:
        try:
            with (directory / name).open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
        except OSError:
            errors.append(f"Книга недоступна: {name}")
            continue
        if digest != manifest[f"{DEFAULT_DIRECTORY.name}/{name}"]:
            errors.append(f"SHA-256 отличается: {name}")
    for error in errors:
        print(error, file=sys.stderr)
    if not errors:
        print("Все три исторические книги совпадают с манифестом.")
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())
