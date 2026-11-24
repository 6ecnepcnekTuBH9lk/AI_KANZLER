import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.core.config import ROOT
from app.integrations.onec.errors import OneCError

LABEL = re.compile(r"[\w.-]{1,80}")


@dataclass(frozen=True)
class Connection:
    executable: Path
    config: Path
    database: str | None
    revision: tuple[int, int]


@dataclass(frozen=True)
class OneCSettings:
    enabled: bool = False
    bridge_exe: str = ""
    bridge_config: str = ""
    timeout: float = 15
    concurrency: int = 1
    database_label: str = ""
    invalid: bool = False
    data_reads_verified: bool = False

    @classmethod
    def from_env(cls):
        flag = os.getenv("KANZLER_1C_ENABLED", "0").strip().lower()
        if flag in {"0", "false", "no", "off"}:
            return cls()
        try:
            timeout = float(os.getenv("KANZLER_1C_TIMEOUT", "15"))
            concurrency = int(os.getenv("KANZLER_1C_CONCURRENCY", "1"))
            label = os.getenv("KANZLER_1C_DATABASE_LABEL", "").strip()
            if (
                flag not in {"1", "true", "yes", "on"}
                or not 1 <= timeout <= 60
                or concurrency not in {1, 2}
                or label
                and not LABEL.fullmatch(label)
            ):
                raise ValueError
        except ValueError:
            return cls(invalid=True)
        return cls(
            True,
            os.getenv("KANZLER_1C_BRIDGE_EXE", ""),
            os.getenv("KANZLER_1C_BRIDGE_CONFIG", ""),
            timeout,
            concurrency,
            label,
            data_reads_verified=os.getenv("KANZLER_1C_DATA_READS_VERIFIED", "0").strip() == "1",
        )

    def connection(self):
        if self.invalid:
            raise OneCError("settings")
        if not self.enabled or not self.bridge_exe.strip() or not self.bridge_config.strip():
            raise OneCError("not_configured")
        try:
            path = Path(self.bridge_config).expanduser()
            if not path.is_absolute():
                raise OneCError("config")
            config = path.resolve()
            if config.is_relative_to(ROOT):
                raise OneCError("config_location")
            if config.suffix.lower() != ".json":
                raise OneCError("config")
            with config.open("rb") as stream:
                revision = os.fstat(stream.fileno()).st_mtime_ns
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise OneCError("config")
            settings = json.loads(raw.decode("utf-8"))
            if not isinstance(settings, dict):
                raise OneCError("config")
        except (OSError, ValueError, RuntimeError):
            raise OneCError("config") from None
        kind = settings.get("kind")
        required = (
            {"server": ("server", "ref"), "file": ("file",)}.get(kind, ()) if isinstance(kind, str) else ()
        )
        direct = settings.get("connect", "")
        if not isinstance(direct, str):
            raise OneCError("config")
        if not direct.strip() and (
            not required
            or any(not isinstance(settings.get(key), str) or not settings[key].strip() for key in required)
        ):
            raise OneCError("config")
        if any(not isinstance(settings.get(key, ""), str) for key in ("user", "password")):
            raise OneCError("config")
        try:
            executable = Path(self.bridge_exe).expanduser()
            if not executable.is_absolute() or not executable.is_file():
                raise OneCError("bridge")
            executable = executable.resolve()
            executable_revision = executable.stat().st_mtime_ns
        except (OSError, ValueError, RuntimeError):
            raise OneCError("bridge") from None
        ref = settings.get("ref", "")
        database = self.database_label or (
            ref if not direct.strip() and isinstance(ref, str) and LABEL.fullmatch(ref) else None
        )
        return Connection(executable, config, database, (revision, executable_revision))
