"""Read and normalize the platform's own completed marketplace catalog exports."""

import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from unicodedata import normalize
from uuid import UUID

from app.core.exceptions import BusinessError
from app.shared.models import (
    LAMODA_DIAGNOSTIC_MODULE,
    OZON_DIAGNOSTIC_MODULE,
    WB_DIAGNOSTIC_MODULE,
    YANDEX_MARKET_DIAGNOSTIC_MODULE,
    Job,
)
from sqlalchemy import select

MODULES = {
    WB_DIAGNOSTIC_MODULE: "wb",
    OZON_DIAGNOSTIC_MODULE: "ozon",
    YANDEX_MARKET_DIAGNOSTIC_MODULE: "yandex",
    LAMODA_DIAGNOSTIC_MODULE: "lamoda",
}


def folded(value):
    return normalize("NFC", value.strip()).casefold()


def code(value):
    return str(value) if type(value) in (int, str) else ""


def codes(values):
    if isinstance(values, (int, str)):
        values = [values]
    return tuple(dict.fromkeys(text for val in values or [] if (text := code(val)).strip()))


@dataclass(frozen=True)
class Scope:
    market: str
    account: str
    model: str = ""

    @property
    def key(self):
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class Product:
    scope: Scope
    key_type: str
    external_key: str
    card: str
    article: str
    name: str
    barcodes: tuple
    identifiers: dict
    sizes: tuple = ()
    brand: str = ""
    category: str = ""
    color: tuple = ()
    size_scale: str = ""
    signals: dict | None = None
    state: str = ""

    @property
    def id(self):
        return sha256(json.dumps([self.scope.key, self.key_type, self.external_key]).encode()).hexdigest()

    def payload(self):
        return {**asdict(self), "id": self.id}


@dataclass(frozen=True)
class Source:
    scope: Scope
    job: str
    path: Path
    digest: str
    size: int
    received: str
    records: int
    campaigns: tuple = ()
    content_digest: str | None = None
    equivalent_digests: tuple[str, ...] = ()

    @property
    def version(self):
        return self.content_digest or self.digest

    def matches(self, version):
        return version == self.version or version in self.equivalent_digests


def scopes(market, manifest, source, options):
    if market == "wb":
        return [Scope(market, code(options.get("_wb_revision")) or "legacy")]
    if market == "ozon":
        account = code(manifest.get("account_ref") or options.get("_account_ref"))
        return [Scope(market, account)] if account else []
    if market == "yandex":
        return [Scope(market, value) for value in codes(source.get("business_ids"))]
    models = set(source.get("models") or ())
    return [
        Scope(market, seller, str(model))
        for row in manifest.get("connections", [])
        if (model := row.get("model")) in models
        and model in {"FBO", "FBS"}
        and (seller := code(row.get("seller_id")))
    ]


def product_source(manifest):
    return next((row for row in manifest.get("sources", []) if row.get("source") == "products"), None)


def product_file(source):
    return next((row for row in source.get("files", []) if row.get("filename") == "products.json"), source)


def catalog_sources(market, manifest, options, directory, *, finished=None):
    source = product_source(manifest)
    if (
        not source
        or source.get("status") != "ok"
        or source.get("completeness") != "complete"
        or options.get("mode") not in (None, "full")
    ):
        return
    path = directory / "products.json"
    manifest_path = directory / "manifest.json"
    file = product_file(source)
    digest, size = file.get("sha256"), file.get("bytes")
    try:
        if (
            not digest
            or type(size) is not int
            or not path.is_file()
            or path.resolve() != path
            or path.stat().st_size != size
            or manifest_path.resolve() != manifest_path
        ):
            return
        saved = product_source(json.loads(manifest_path.read_text(encoding="utf-8")))
        if (
            not saved
            or any(saved.get(key) != source.get(key) for key in ("status", "completeness", "records"))
            or product_file(saved).get("sha256") != digest
            or product_file(saved).get("bytes") != size
        ):
            return
        for scope in scopes(market, manifest, source, options):
            versions = manifest.get("_catalog_versions")
            if versions is not None and scope.key not in versions:
                continue
            campaigns = tuple(
                code(row.get("campaign_id"))
                for row in manifest.get("shops", [])
                if code(row.get("business_id")) == scope.account
            )
            yield Source(
                scope,
                directory.name,
                path,
                digest,
                size,
                str(source.get("received_at") or manifest.get("received_at") or finished),
                int(source.get("records") or 0),
                campaigns,
                (versions or {}).get(scope.key),
                tuple(manifest.get("_catalog_equivalent", {}).get(scope.key, ())),
            )
    except (OSError, ValueError, TypeError, AttributeError):
        return


def discover(sessions, data_dir, market=None):
    """Select ranked complete snapshots. Never fall back to an incomplete export."""
    result = {}
    root = (data_dir / "results").resolve()
    only = [module for module, name in MODULES.items() if market in (None, name)]
    with sessions() as db:
        rows = db.scalars(
            select(Job)
            .where(Job.module.in_(only), Job.status == "completed")
            .order_by(Job.finished_at.desc(), Job.id.desc())
        )
        for job in rows:
            name = MODULES[job.module]
            if name == "wb" and any(scope.market == name for scope in result):
                continue  # The WB connector exposes one current credential slot.
            manifest = job.result or {}
            try:
                safe_id = UUID(job.id).hex
            except ValueError:
                continue
            if safe_id != job.id:
                continue
            for source in catalog_sources(
                name, manifest, job.options or {}, root / safe_id, finished=job.finished_at
            ):
                result.setdefault(source.scope, source)
    return result


def pages(source):
    yield from raw_pages(source.path, source.digest)


def raw_pages(path, expected_digest, *, decode=json.loads):
    """The export writer serializes each page on one line inside a JSON array."""
    digest = sha256()
    with path.open("rb") as stream:
        first = stream.readline()
        digest.update(first)
        if first.strip() != b"[":
            raise ValueError("Invalid catalog header")
        previous = None
        for raw in stream:
            digest.update(raw)
            line = raw.strip()
            if not line:
                continue
            if line == b"]":
                if previous is not None:
                    yield decode(previous)
                for tail in stream:
                    digest.update(tail)
                    if tail.strip():
                        raise ValueError("Invalid catalog trailer")
                break
            if previous is not None:
                if not previous.endswith(b","):
                    raise ValueError("Missing catalog separator")
                yield decode(previous[:-1])
            previous = line
        else:
            raise ValueError("Missing catalog trailer")
    if digest.hexdigest() != expected_digest:
        raise ValueError("Catalog digest mismatch")


def parameters(rows, id_key, value_key):
    result = defaultdict(list)
    for row in rows or []:
        value = row.get(value_key)
        if isinstance(value, list):
            result[row.get(id_key)].extend(v.get("value") for v in value if isinstance(v, dict))
        else:
            result[row.get(id_key)].append(value)
    return result


def wb(row, scope):
    card = code(row.get("nmID"))
    # WB characteristics use a list of scalar values, separately from Ozon's objects.
    colors = codes(
        value
        for item in row.get("characteristics", [])
        if item.get("name") == "Цвет"
        for value in codes(item.get("value"))
    )
    for size in row.get("sizes", []):
        variant = code(size.get("chrtID"))
        has_key = bool(card and variant)
        signals = {"technical_size": code(size.get("techSize")), "russian_size": code(size.get("wbSize"))}
        if not has_key:
            # Stable evidence record, never used as a claimed WB variant key.
            signals["missing_external_key"] = True
        key = card + ":" + variant if has_key else invalid_key({"card": card, "size": size})
        yield Product(
            scope,
            "nm_chrt" if has_key else "invalid",
            key,
            card,
            code(row.get("vendorCode")),
            code(row.get("title")),
            codes(size.get("skus")),
            {"nmID": card, "chrtID": variant},
            codes(v for v in signals.values() if code(v) != "0"),
            code(row.get("brand")),
            code(row.get("subjectName")),
            colors,
            signals=signals,
        )


def invalid_key(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def ozon(rows, attributes, scope):
    for row in rows.values():
        product_id = code(row.get("id"))
        attrs = parameters(attributes.get(product_id, {}).get("attributes"), "id", "values")
        identifiers = {
            "product_id": product_id,
            "offer_id": code(row.get("offer_id")),
            "sku": code(row.get("sku")),
        }
        for field in row.get("sources", []):
            name, sku = code(field.get("source")), code(field.get("sku"))
            if name and sku:
                field_key = name.lower() + "_sku"
                identifiers[field_key] = list(codes([*codes(identifiers.get(field_key)), sku]))
        sizes = codes(attrs[4295] + attrs[9533] + attrs[23103])
        yield Product(
            scope,
            "product_id",
            product_id,
            code((row.get("model_info") or {}).get("model_id")),
            identifiers["offer_id"],
            code(row.get("name")),
            codes(row.get("barcodes")),
            identifiers,
            sizes,
            codes(attrs[85])[0] if codes(attrs[85]) else "",
            code(row.get("description_category_id")),
            codes(attrs[10096]),
            signals={"attribute_8292": codes(attrs[8292]), "unverified_sizes": sizes},
            state="archived" if row.get("is_archived") else "",
        )


def yandex(row, scope, campaigns, archived):
    offer, mapping = row["offer"], row.get("mapping") or {}
    offer_id = code(offer.get("offerId"))
    params = parameters(offer.get("params"), "name", "value")
    ru = params["Российский размер"]
    assigned = codes(code(c.get("campaignId")) for c in offer.get("campaigns", []) if isinstance(c, dict))
    return Product(
        scope,
        "offerId",
        offer_id,
        code(offer.get("groupId")),
        code(offer.get("vendorCode")) or offer_id,
        code(offer.get("name")),
        codes(offer.get("barcodes")),
        {
            "offerId": offer_id,
            "marketSku": code(mapping.get("marketSku")),
            "campaigns": list(assigned or campaigns),
        },
        codes(ru + params["Размер производителя"] + params["Размер на бирке"]),
        code(offer.get("vendor")),
        code(mapping.get("marketCategoryName") or offer.get("category")),
        codes(params["Цвет товара"]),
        "ru" if ru else "",
        {"ru_sizes": codes(ru)},
        "archived" if archived else "",
    )


def lamoda(row, scope):
    sku = code(row.get("sku"))
    brand = row.get("brand")
    return Product(
        scope,
        "sku",
        sku,
        code(row.get("parentSku")),
        code(row.get("externalParentSku")) or code(row.get("externalSku")),
        code(row.get("name")),
        codes(row.get("barcode")),
        {
            "sku": sku,
            "externalSku": code(row.get("externalSku")),
            "parentSku": code(row.get("parentSku")),
            "externalParentSku": code(row.get("externalParentSku")),
        },
        codes(row.get("externalSize")),
        code(brand.get("name") if isinstance(brand, dict) else brand),
        state="unavailable" if row.get("isSellable") is False else "",
    )


def read_catalog(source):
    market = source.scope.market
    records, rows, attributes, declared = 0, {}, {}, set()
    products = {}
    seen_scope = False
    try:
        for page in pages(source):
            response, scope = page["response"], page.get("scope", {})
            if market == "wb":
                cards = response["cards"]
                records += len(cards)
                variants = (product for row in cards for product in wb(row, source.scope))
            elif market == "ozon":
                if page["method"] == "/v3/product/list":
                    batch = response["result"]["items"]
                    records += len(batch)
                    declared.update(code(row["product_id"]) for row in batch)
                elif page["method"] == "/v3/product/info/list":
                    rows.update((code(row["id"]), row) for row in response["items"])
                elif page["method"] == "/v4/product/info/attributes":
                    attributes.update((code(row["id"]), row) for row in response["result"])
                continue
            elif market == "yandex":
                batch = response.get("result", {}).get("offerMappings")
                if batch is None:
                    continue  # Auxiliary campaign data is not a second catalog.
                records += len(batch)
                if code(scope.get("business_id")) != source.scope.account:
                    continue
                variants = (
                    yandex(row, source.scope, source.campaigns, scope.get("archived")) for row in batch
                )
            else:
                batch = response["nomenclatures"]
                records += len(batch)
                if (code(scope.get("seller_id")), scope.get("model")) != (
                    source.scope.account,
                    source.scope.model,
                ):
                    continue
                variants = (lamoda(row, source.scope) for row in batch)
            seen_scope = True
            for product in variants:
                if not product.external_key:
                    raise ValueError("Missing primary product identifier")
                previous = products.get(product.id)
                if previous and previous != product:
                    raise ValueError("Conflicting records for the same external key")
                products[product.id] = product
        if market == "ozon":
            if declared != rows.keys() or declared != attributes.keys() or records != len(declared):
                raise ValueError("Inconsistent Ozon catalog coverage")
            products = {product.id: product for product in ozon(rows, attributes, source.scope)}
            seen_scope = True
        if not seen_scope or records != source.records:
            raise ValueError("Catalog coverage inconsistent with manifest")
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        raise BusinessError("Каталог не прошел проверку полноты или контрольной суммы.") from None
    return products


def canonical(value):
    if isinstance(value, dict):
        return {key: canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return sorted(canonical(item) for item in value)
    return value


def content_version(products):
    checksum = sha256()
    for key in sorted(products):
        checksum.update(
            json.dumps(
                canonical(products[key].payload()),
                sort_keys=True,
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode()
        )
        checksum.update(b"\n")
    return "catalog-v1:" + checksum.hexdigest()


def record_catalog_versions(module, result, options, directory, sessions):
    if options.get("mode") != "full" or "products" not in options.get("sources", ()):
        return
    versions, equivalents = {}, {}
    market = MODULES[module]
    current = list(catalog_sources(market, result, options, directory.parent.resolve() / directory.name))
    previous = discover(sessions, directory.parent.parent, market) if current else {}
    for source in current:
        try:
            version = content_version(read_catalog(source))
        except BusinessError:
            continue  # Keep the original export and its diagnostics, but exclude this scope from matching.
        versions[source.scope.key] = version
        prior = previous.get(source.scope)
        if prior and prior.content_digest == version:
            equivalents[source.scope.key] = prior.equivalent_digests
        elif prior and not prior.content_digest:
            try:
                same_content = (
                    source.digest == prior.digest or content_version(read_catalog(prior)) == version
                )
            except BusinessError:
                continue
            if same_content:
                equivalents[source.scope.key] = (prior.digest,)
    result["_catalog_versions"] = versions
    result["_catalog_equivalent"] = equivalents
