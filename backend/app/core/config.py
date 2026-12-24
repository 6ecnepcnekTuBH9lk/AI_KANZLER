import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from sys import platform

from app.shared.exchange import is_unc, probe_root
from app.shared.marketplaces.wildberries.limits import ExportLimits
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[3]
RESOURCES = ROOT / "backend/app/resources"
DEFAULT_JOB_WORKERS = 10
MAX_JOB_WORKERS = 10


def load_local_env(path: Path | None = None) -> bool:
    """Load Windows launch settings without interpolation or replacing inherited values."""
    return load_dotenv(path or ROOT / ".env", encoding="utf-8-sig", interpolate=False, override=False)


def runtime_secret(name):
    filename = os.getenv(f"{name}_FILE")
    if filename:
        try:
            value = Path(filename).read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeError):
            logging.getLogger(__name__).warning("Не удалось прочитать файл переменной %s_FILE", name)
        else:
            if value:
                return value
    return os.getenv(name, "").strip()


def ozon_minutes(name, default):
    value = int(os.getenv(name, str(default)))
    if not 1 <= value <= 1440:
        raise ValueError(f"{name} должна быть целым числом от 1 до 1440.")
    return value * 60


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
    wb_diagnostics: bool = False
    wb_api_token: str = field(default="", repr=False)
    wb_limits: ExportLimits = field(default_factory=ExportLimits)
    ozon_diagnostics: bool = False
    ozon_client_id: str = field(default="", repr=False)
    ozon_api_key: str = field(default="", repr=False)
    ozon_limits: ExportLimits = field(default_factory=ExportLimits)
    ozon_seller_seconds: int = 240 * 60
    ozon_analytics_seconds: int = 120 * 60
    marketplace_retention_enabled: bool = False
    yandex_market_diagnostics: bool = False
    yandex_market_key: str = field(default="", repr=False)
    yandex_market_limits: ExportLimits = field(default_factory=ExportLimits)
    lamoda_diagnostics: bool = False
    lamoda: dict[str, str] = field(default_factory=dict, repr=False)
    lamoda_limits: ExportLimits = field(default_factory=ExportLimits)
    master_exchange_dir: Path | str | None = None
    master_auto: bool = False
    master_reserve_mib: int = 2048
    master_review_drop_pct: int | None = None
    master_review_issue_growth_pp: int | None = None

    def resolve_exchange(self, overrides=None):
        if self.exchange_dir is None:
            return None, {"status": "not_configured"}
        result = (
            probe_root(str(self.exchange_dir), overrides) if overrides else probe_root(str(self.exchange_dir))
        )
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
        exchange_dir = None
        if override:
            exchange_dir = override if is_unc(override) else Path(override)
        master_override = os.getenv("KANZLER_MASTER_EXCHANGE_DIR")
        master_dir = exchange_dir if master_override is None else master_override.strip() or None
        return cls(
            data,
            os.getenv("KANZLER_DATABASE_URL", f"sqlite:///{(data / 'database/platform.db').as_posix()}"),
            workers=workers,
            exchange_dir=exchange_dir,
            wb_diagnostics=os.getenv("KANZLER_WB_DIAGNOSTICS", "1").strip() == "1",
            wb_api_token=os.getenv("KANZLER_WB_API_TOKEN", "").strip(),
            wb_limits=ExportLimits.from_env(os.getenv),
            ozon_diagnostics=os.getenv("KANZLER_OZON_DIAGNOSTICS", "1").strip() == "1",
            ozon_client_id=runtime_secret("KANZLER_OZON_CLIENT_ID"),
            ozon_api_key=runtime_secret("KANZLER_OZON_API_KEY"),
            ozon_limits=ExportLimits.from_env(os.getenv, prefix="KANZLER_OZON_"),
            ozon_seller_seconds=ozon_minutes("KANZLER_OZON_SELLER_MAX_MINUTES", 240),
            ozon_analytics_seconds=ozon_minutes("KANZLER_OZON_ANALYTICS_MAX_MINUTES", 120),
            marketplace_retention_enabled=os.getenv("KANZLER_MARKETPLACE_RETENTION", "0") == "1",
            yandex_market_diagnostics=os.getenv("KANZLER_YANDEX_MARKET_DIAGNOSTICS", "1").strip() == "1",
            yandex_market_key=runtime_secret("KANZLER_YANDEX_MARKET_API_KEY"),
            yandex_market_limits=ExportLimits.from_env(os.getenv, prefix="KANZLER_YANDEX_MARKET_"),
            lamoda_diagnostics=os.getenv("KANZLER_LAMODA_DIAGNOSTICS", "1").strip() == "1",
            lamoda={
                f"lamoda_{model}_{name}": runtime_secret(f"KANZLER_LAMODA_{model.upper()}_{name.upper()}")
                for model in ("fbo", "fbs")
                for name in ("client_id", "client_secret", "seller_id")
            },
            lamoda_limits=ExportLimits.from_env(os.getenv, prefix="KANZLER_LAMODA_"),
            master_exchange_dir=master_dir,
            master_auto=os.getenv("KANZLER_MASTER_AUTO", "1") == "1",
            master_reserve_mib=int(os.getenv("KANZLER_MASTER_RESERVE_MIB", "2048")),
            master_review_drop_pct=int(v) if (v := os.getenv("KANZLER_MASTER_REVIEW_DROP_PCT")) else None,
            master_review_issue_growth_pp=int(v)
            if (v := os.getenv("KANZLER_MASTER_REVIEW_GROWTH_PP"))
            else None,
        )


if __name__ == "__main__":
    _, report = Settings.from_env().resolve_exchange()
    print(json.dumps({"process": process_identity(), **report}, ensure_ascii=True, indent=2))
