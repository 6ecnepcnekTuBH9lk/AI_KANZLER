import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RESOURCES = ROOT / "backend/app/resources"
DEFAULT_JOB_WORKERS = 10
MAX_JOB_WORKERS = 10


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    database_url: str
    max_upload_bytes: int = 80 * 1024 * 1024
    workers: int = DEFAULT_JOB_WORKERS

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
        )
