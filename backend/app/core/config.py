import json
import os
from dataclasses import dataclass
from pathlib import Path
from sys import platform

ROOT = Path(__file__).resolve().parents[3]
RESOURCES = ROOT / "backend/app/resources"
DEFAULT_JOB_WORKERS = 10
MAX_JOB_WORKERS = 10
WINDOWS_EXCHANGE_CONFIG = ROOT / "onec-exchange.local.json"


def exchange_directory() -> Path | None:
    override = os.getenv("KANZLER_1C_EXCHANGE_DIR", "").strip()
    if override:
        return Path(override)
    if platform != "win32":
        return None
    try:
        config = json.loads(WINDOWS_EXCHANGE_CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None
    value = config.get("exchange_dir") if isinstance(config, dict) else None
    if isinstance(value, str) and value.strip() and "\x00" not in value:
        path = Path(value.strip())
        if path.is_absolute():
            return path
    return None


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    database_url: str
    max_upload_bytes: int = 80 * 1024 * 1024
    workers: int = DEFAULT_JOB_WORKERS
    exchange_dir: Path | None = None

    @classmethod
    def from_env(cls):
        data = Path(os.getenv("KANZLER_DATA_DIR", str(ROOT / "data"))).resolve()
        try:
            workers = int(os.getenv("KANZLER_JOB_WORKERS", str(DEFAULT_JOB_WORKERS)))
            if not 1 <= workers <= MAX_JOB_WORKERS:
                raise ValueError
        except ValueError as exc:
            raise ValueError(
                f"KANZLER_JOB_WORKERS должна быть целым числом от 1 до {MAX_JOB_WORKERS}."
            ) from exc
        return cls(
            data,
            os.getenv("KANZLER_DATABASE_URL", f"sqlite:///{(data / 'database/platform.db').as_posix()}"),
            workers=workers,
            exchange_dir=exchange_directory(),
        )
