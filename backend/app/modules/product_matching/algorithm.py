"""Deterministic evidence and decisions for a pinned 1C snapshot."""

from collections import defaultdict
from dataclasses import asdict, dataclass
from itertools import batched
from time import perf_counter

from .sources import folded

VERSION = 1
# Policy is category-scoped. Empty policy records signals without approving their semantics.
OZON_CONFIRMED_ATTRIBUTES: dict[str, frozenset[str]] = {}


@dataclass
class Decision:
    status: str
    method: str = ""
    target: dict | None = None
    candidates: tuple = ()
    evidence: tuple = ()
    warnings: tuple = ()
    identifiable: bool = False
    quantity_valid: bool = False

    def payload(self):
        return asdict(self)


def pair(row):
    return (row["item"], row["characteristic"] or "")


def normalized_barcodes(product):
    return tuple(dict.fromkeys(value.strip() for value in product.barcodes))


def gtin(value):
    return (
        len(value) in (8, 12, 13, 14)
        and value.isascii()
        and value.isdigit()
        and (sum(int(char) * (3 if index % 2 else 1) for index, char in enumerate(reversed(value))) % 10 == 0)
    )


def barcode_evidence(code, row):
    return {
        "code": code,
        "item": row["item"],
        "characteristic": row["characteristic"],
        "package": row["package"],
        "kind": "gtin" if gtin(code) else "invalid_gtin" if row["is_gtin"] else "internal",
        "identifiable": bool(row["identifiable"]),
        "quantity_valid": bool(row["quantity_valid"]),
    }


def decide(product, hits, variants, articles, fallback):
    signals = product.signals or {}
    warnings = []
    evidence = []
    confirmations = []
    ambiguous, quarantine, without_characteristic, conflict = False, False, False, False
    by_barcode = {}
    admissible = set()
    seen = set()
    for key in normalized_barcodes(product):
        for row in hits.get(key, []):
            candidate = pair(row)
            seen.add(candidate)
            info = barcode_evidence(key, row)
            evidence.append(info)
            if candidate in variants and row["identifiable"] and info["kind"] != "invalid_gtin":
                by_barcode.setdefault(key, set()).add(candidate)
                admissible.add(candidate)
            else:
                quarantine = quarantine or not row["identifiable"]
                without_characteristic = without_characteristic or (
                    bool(row["item"]) and not row["characteristic"] and candidate not in variants
                )
                if info["kind"] == "invalid_gtin":
                    warnings.append("invalid_gtin")
    ambiguous = any(len(group) > 1 for group in by_barcode.values())
    groups = list(by_barcode.values())
    conflict = any(left.isdisjoint(right) for i, left in enumerate(groups) for right in groups[i + 1 :])
    candidate_keys = seen | set(fallback if not admissible else ())
    candidates = tuple(
        variants.get(key, {"item": key[0], "characteristic": key[1], "missing": True})
        for key in sorted(candidate_keys)
    )
    target = variants[next(iter(admissible))] if len(admissible) == 1 else None
    relevant = [
        entry
        for entry in evidence
        if target
        and pair(entry) == pair(target)
        and entry["identifiable"]
        and entry["kind"] != "invalid_gtin"
    ]
    package_ids = {entry["package"] for entry in relevant}
    if len(package_ids) > 1:
        warnings.append("different_packages")
    if relevant and not all(entry["quantity_valid"] for entry in relevant):
        warnings.append("quantity_unavailable")
    if target:
        if target["deleted"]:
            warnings.append("item_deleted")
        if target["characteristic_deleted"]:
            warnings.append("characteristic_deleted")
        policy = OZON_CONFIRMED_ATTRIBUTES.get(product.category, frozenset())
        if signals.get("attribute_8292"):
            if "article" in policy:
                actual = {folded(value) for value in signals["attribute_8292"]}
                expected = folded(target["article"] or "")
                if expected and expected not in actual:
                    conflict = True
                    warnings.append("article_conflict")
            else:
                warnings.append("ozon_attribute_8292")
        size = folded(target["size"] or "")
        if product.sizes and size and size not in {folded(value) for value in product.sizes}:
            if product.scope.market == "ozon" and "size" in policy:
                conflict = True
                warnings.append("size_conflict")
            else:
                warnings.append("size_unverified")
        if articles and target["item"] not in articles:
            if product.scope.market != "ozon" and len(articles) == 1:
                conflict = True
                warnings.append("article_conflict")
            else:
                warnings.append("article_unverified")
        if target["item"] in articles:
            confirmations.append("article_match")
        if size and size in {folded(value) for value in product.sizes}:
            confirmations.append("literal_size_match")
        if len(by_barcode) > 1:
            confirmations.append("multiple_barcodes")
    elif signals.get("attribute_8292") and "article" not in OZON_CONFIRMED_ATTRIBUTES.get(
        product.category, ()
    ):
        warnings.append("ozon_attribute_8292")
    if signals.get("missing_external_key"):
        warnings.append("missing_external_key")
    if conflict:
        status = "conflict"
    elif ambiguous or len(admissible) > 1:
        status = "ambiguous"
    elif without_characteristic:
        status = "no_characteristic"
    elif quarantine:
        status = "quarantine"
    elif target and not signals.get("missing_external_key"):
        status = "automatic"
    elif candidates or articles or signals.get("missing_external_key"):
        status = "review"
    else:
        status = "not_found"
    if status == "automatic":
        target = {
            **target,
            "packages": sorted(package_ids),
            "barcodes": sorted({row["code"] for row in relevant}),
        }
    method = "barcode" if evidence else "article_size" if fallback else "article" if articles else ""
    return Decision(
        status,
        method,
        target if status == "automatic" else None,
        candidates,
        (*evidence, *({"signal": name} for name in confirmations)),
        tuple(dict.fromkeys(warnings)),
        status == "automatic",
        status == "automatic" and len(package_ids) == 1 and all(row["quantity_valid"] for row in relevant),
    )


def collect_articles(view, products):
    requested = defaultdict(set)
    for product in products:
        if product.article.strip():
            requested[product.scope.market].add(folded(product.article))
    matches = defaultdict(set)
    if not requested:
        return matches
    for item, article, wb, lamoda in view.matching_articles():
        for market, values in (
            ("wb", (article, wb)),
            ("lamoda", (article, lamoda)),
            ("yandex", (article,)),
            ("ozon", (article,)),
        ):
            for value in values:
                if value and (key := folded(value)) in requested[market]:
                    matches[market, key].add(item)
    return matches


def match(view, products, progress, timings):
    started = perf_counter()
    progress(35, "Поиск по штрихкодам справочника 1С")
    code_set = dict.fromkeys(code for product in products.values() for code in normalized_barcodes(product))
    hits = {}
    for batch in batched(code_set, 400):
        for entry in view.find_barcodes(batch)["results"]:
            if entry["candidates"]:
                hits[entry["key"][0]] = entry["candidates"]
    variants = {
        pair(row): row for row in view.matching_variants(pair(row) for rows in hits.values() for row in rows)
    }
    timings["barcode_lookup"] = perf_counter() - started
    started = perf_counter()
    progress(58, "Проверка артикулов, размеров и ограничений")
    articles = collect_articles(view, products.values())
    # Use the expensive variant fanout only where a literal size is needed and no barcode was found.
    missing = [
        product
        for product in products.values()
        if product.sizes and not any(value in hits for value in normalized_barcodes(product))
    ]
    fallback = defaultdict(list)
    fallback_items = {
        item for product in missing for item in articles[product.scope.market, folded(product.article)]
    }
    for row in view.matching_variants(fallback_items, by_item=True):
        variants[pair(row)] = row
        if row["size"]:
            fallback[row["item"], folded(row["size"])].append(pair(row))
    decisions = {}
    for key, product in products.items():
        matched = articles[product.scope.market, folded(product.article)]
        candidates = (
            {
                candidate
                for item in matched
                for size in product.sizes
                for candidate in fallback[item, folded(size)]
            }
            if product.sizes and not any(value in hits for value in normalized_barcodes(product))
            else ()
        )
        decisions[key] = decide(product, hits, variants, matched, candidates)
    packages = [
        {"id": package}
        for package in dict.fromkeys(
            package
            for decision in decisions.values()
            if decision.target
            for package in decision.target["packages"]
            if package
        )
    ]
    for batch in batched(packages, 400):
        view.attach_labels(batch, "id", "master_packages", "name", "")
    labels = {entry["id"]: entry["id_label"] for entry in packages}
    for decision in decisions.values():
        if decision.target:
            decision.target["package_labels"] = [
                labels[package] for package in decision.target["packages"] if labels.get(package)
            ]
    timings["candidate_checks"] = perf_counter() - started
    return decisions
