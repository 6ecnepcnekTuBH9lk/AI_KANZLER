import re
from pathlib import Path


def test_application_copy_uses_plain_e():
    root = Path(__file__).resolve().parents[2]
    literal = re.compile(
        r"[ёЁ]|\\u(?:0*451|0*401)\b|\\N\{CYRILLIC (?:SMALL|CAPITAL) LETTER IO\}", re.IGNORECASE
    )
    entities = re.compile(r"&#(?:1105|1025|x0*(?:451|401));", re.IGNORECASE)
    exceptions = {
        "backend/app/modules/certificates/normalization.py": ('.replace("ё", "е")',),
        "backend/app/modules/master_data/catalog.py": ('.replace("ё", "е")',),
        "backend/app/modules/merchandise/importers.py": ('"Объём 2-й поставки", "Объем 2-й поставки"',),
        "backend/app/modules/merchandise/norms.py": (
            '"Утверждённый предел скидки"',
            '"Утверждённый срок наблюдения, дней"',
            '"Утверждённый срок проверки цены, дней"',
        ),
        "backend/app/modules/shipment_schedule/importers.py": ('.replace("ё", "е")',),
        "backend/app/modules/stock_kpi/seasonal_gmroi/importers.py": ('.replace("ё", "е")',),
        "backend/app/modules/tnved/alta.py": ('.replace("ё", "е")',),
        "backend/app/shared/excel.py": ('.replace("ё", "е")',),
        "frontend/src/app/Status.tsx": ('"Код определ\\u0451н"',),
        "frontend/src/app/displayText.ts": ('.replaceAll("\\u0451", "е").replaceAll("\\u0401", "Е")',),
        "frontend/src/pages/masterDataPresentation.ts": (r"/([а-яё])([А-ЯЁ\d])/g",),
        "frontend/src/pages/MarketplaceDiagnosticsPage.tsx": (
            '.replaceAll("\\u0451", "е").replaceAll("\\u0401", "Е")',
        ),
    }
    violations = []
    for source in (root / "backend/app", root / "frontend/src"):
        for path in source.rglob("*"):
            if path.suffix not in {".py", ".ts", ".tsx"} or ".test." in path.name:
                continue
            name = path.relative_to(root).as_posix()
            for number, original in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                line = original
                for fragment in exceptions.get(name, ()):
                    line = line.replace(fragment, "")
                if literal.search(line) or entities.search(line):
                    violations.append(f"{name}:{number}")
    assert not violations, "\n".join(violations)
