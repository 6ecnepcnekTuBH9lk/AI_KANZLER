"""Check a local 1C profile and optionally sample one approved catalog row."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.integrations.onec.config import OneCSettings
from app.integrations.onec.errors import OneCError
from app.integrations.onec.service import OneCService, ReadDataset


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", help="Approved catalog name, prefixed with Справочник.")
    parser.add_argument("--field", action="append", help="Approved field (repeat for multiple fields)")
    args = parser.parse_args()
    if bool(args.catalog) != bool(args.field) or (
        args.catalog and not args.catalog.startswith("Справочник.")
    ):
        parser.error("provide an approved --catalog with one or more --field options")

    service = OneCService(OneCSettings.from_env())
    report = {}
    try:
        status = service.check()
        report["connection"] = status.model_dump(mode="json", exclude={"database"})
        if status.status != "connected":
            return 1
        service.configuration()
        report["configuration_read"] = True
        service.metadata()
        report["metadata_read"] = True
        if args.catalog:
            dataset = ReadDataset(args.catalog, tuple(args.field))
            service.structure(dataset.table)
            report["structure_read"] = True
            rows = service.query(dataset, limit=1)["Строки"]
            values = rows[0].values() if rows else ()
            report["sample"] = {
                "rows": len(rows),
                "types": sorted({type(value).__name__ for value in values}),
                "contains_cyrillic": any(
                    isinstance(value, str) and any("\u0400" <= char <= "\u04ff" for char in value)
                    for value in values
                ),
            }
        return 0
    except OneCError as error:
        report["read_error"] = {"code": error.code, "message": str(error)}
        return 1
    finally:
        service.close()
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    sys.exit(main())
