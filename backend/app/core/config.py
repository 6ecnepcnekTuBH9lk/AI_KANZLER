import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from sys import platform

from app.shared.exchange import is_unc, probe_root
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[3]
RESOURCES = ROOT / "backend/app/resources"
DEFAULT_JOB_WORKERS = 10
MAX_JOB_WORKERS = 10
DEFAULT_EXCHANGE_DIR = r"\\dfs-srv\KANZLER_AI_UT11"


def load_local_env(path: Path | None = None) -> bool:
    """Load Windows launch settings without interpolation or replacing inherited values."""
    return load_dotenv(path or ROOT / ".env", encoding="utf-8-sig", interpolate=False, override=False)


def process_identity() -> dict:
    if platform == "win32":
        executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/whoami.exe"
        try:
            user = subprocess.run(
                [str(executable)], capture_output=True, check=True, encoding="oem", timeout=5
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError, UnicodeError):
            user = None
        return {"user": user}
    import pwd

    uid, gid = os.geteuid(), os.getegid()
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        user = None
    return {"user": user, "uid": uid, "gid": gid, "supplementary_groups": os.getgroups()}


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    database_url: str
    max_upload_bytes: int = 80 * 1024 * 1024
    workers: int = DEFAULT_JOB_WORKERS
    exchange_dir: Path | str | None = None

    def resolve_exchange(self):
        if self.exchange_dir is None:
            return None, {"status": "not_configured"}
        result = probe_root(str(self.exchange_dir))
        return self.exchange_dir, {
            "root": str(self.exchange_dir) if result["status"] != "invalid_path" else None,
            **result,
        }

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
        override = os.getenv("KANZLER_1C_EXCHANGE_DIR", "").strip()
        exchange_dir = DEFAULT_EXCHANGE_DIR
        if override:
            exchange_dir = override if is_unc(override) else Path(override)
        return cls(
            data,
            os.getenv("KANZLER_DATABASE_URL", f"sqlite:///{(data / 'database/platform.db').as_posix()}"),
            workers=workers,
            exchange_dir=exchange_dir,
        )


if __name__ == "__main__":
    _, report = Settings.from_env().resolve_exchange()
    print(json.dumps({"process": process_identity(), **report}, ensure_ascii=True, indent=2))
