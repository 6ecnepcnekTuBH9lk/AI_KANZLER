from dataclasses import dataclass

MIB = 1024 * 1024


def mib_text(size):
    if size < MIB:
        return f"{size} Б"
    return f"{size / MIB:.2f}".rstrip("0").rstrip(".") + " МиБ"


@dataclass(frozen=True)
class ExportLimits:
    source_bytes: int = 4096 * MIB
    job_bytes: int = 8192 * MIB
    active_bytes: int = 16384 * MIB
    disk_reserve_bytes: int = 512 * MIB
    finance_pages: int = 240
    finance_seconds: int = 360 * 60

    @classmethod
    def from_env(cls, getenv, *, prefix="KANZLER_WB_"):
        values = {}
        for field, suffix, unit, maximum in (
            ("source_bytes", "SOURCE_MIB", MIB, None),
            ("job_bytes", "JOB_MIB", MIB, None),
            ("active_bytes", "ACTIVE_MIB", MIB, None),
            ("disk_reserve_bytes", "DISK_RESERVE_MIB", MIB, None),
            ("finance_pages", "FINANCE_MAX_PAGES", 1, 1000),
            ("finance_seconds", "FINANCE_MAX_MINUTES", 60, 1440),
        ):
            name = prefix + suffix
            raw = getenv(name)
            if raw is None:
                continue
            try:
                value = int(raw)
                if value < 1 or (maximum is not None and value > maximum):
                    raise ValueError
            except ValueError:
                interval = f"от 1 до {maximum}" if maximum else "больше нуля"
                raise ValueError(f"{name} должна быть целым числом {interval}.") from None
            values[field] = value * unit
        return cls(**values)
