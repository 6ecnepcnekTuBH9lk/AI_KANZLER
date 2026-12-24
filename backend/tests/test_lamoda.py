import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from hashlib import sha256
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.lamoda_diagnostics import router as lamoda_router
from app.shared.connection_settings import LamodaCredentials
from app.shared.marketplaces.lamoda import client as transport
from app.shared.marketplaces.lamoda.client import LamodaClient, LamodaError
from app.shared.marketplaces.lamoda.sources import ACTIVE_LABELS as LABELS
from app.shared.marketplaces.lamoda.sources import BASE, bounds, pages
from app.shared.marketplaces.wildberries.limits import ExportLimits
from app.shared.models import LAMODA_DIAGNOSTIC_MODULE
from fastapi.testclient import TestClient

API = "/api/lamoda"
SETTINGS = "/api/settings/connections"
CREDENTIALS = {
    f"lamoda_{model}_{field}": value
    for model in ("fbo", "fbs")
    for field, value in (
        ("client_id", f"test-{model}"),
        ("client_secret", f"private-{model}"),
        ("seller_id", "00077"),
    )
}


def listing(request, key, records):
    size, page = (
        int(request.url.params.get(name, fallback)) for name, fallback in (("limit", "100"), ("page", "1"))
    )
    return httpx.Response(
        200,
        json={
            key: records[(page - 1) * size : page * size],
            "meta": {
                "page": page,
                "limit": size,
                "total": len(records),
                "totalPages": (len(records) + size - 1) // size,
            },
        },
    )


class Scenario:
    def __init__(self):
        self.calls = []
        self.tokens = Counter()
        self.reject = set()

    def __call__(self, request):
        method, path = request.method, request.url.path.removeprefix("/api")
        query = dict(request.url.params)
        authorization = request.headers.get("Authorization", "")
        self.calls.append((method, path, query, authorization))
        assert request.url.host == "public-api-seller.lamoda.ru"
        if path == "/v2/auth-token":
            body = json.loads(request.content)
            model = body["client_id"].split("-")[-1]
            assert (
                body["grant_type"] == "client_credentials"
                and request.headers["Content-Type"] == "application/json"
            )
            assert body["client_secret"] == f"private-{model}"
            assert not authorization
            self.tokens[model] += 1
            return httpx.Response(
                200,
                json={
                    "access_token": f"memory-{model}-{self.tokens[model]}",
                    "expires_in": 300,
                    "token_type": "bearer",
                    "scope": "fixture",
                },
            )
        assert method == "GET" and authorization.startswith("Bearer memory-")
        if path in self.reject:
            return httpx.Response(403, json={"error": {"message": "external-secret-error"}})
        if path == "/v2/nomenclatures":
            assert query["country"] == "RU"
            return listing(
                request,
                "nomenclatures",
                [
                    {
                        "sku": "Ёлка",
                        "parentSku": "P1",
                        "barcode": "00000012",
                        "id": 9007199254740993,
                        "custom": {"amount": 12345},
                    },
                    *[{"sku": f"SKU-{n:02}", "parentSku": "P1"} for n in range(30)],
                ],
            )
        if path == "/v2/promotions":
            return listing(
                request,
                "promotions",
                [{"id": "A", "promotionVariants": [{"promotionVariantId": "V"}]}]
                if query.get("finished", "false") == "false"
                else [],
            )
        if path == "/v2/nomenclature-categories":
            assert "sellerId" not in query
            return listing(request, "data", [{"categoryId": "coat"}])
        if path == "/v2/nomenclature-categories/coat/attributes":
            return listing(request, "data", [{"code": "gender", "dictionary": "gender"}])
        if path == "/v2/dictionaries/attributes":
            assert request.url.params.get_list("attributeNames") == ["gender"]
            return httpx.Response(200, json=[{"name": "gender", "options": {}}])
        if path == "/v2/fbs/return-boxes":
            return listing(request, "data", [{"id": "BOX1"}])
        if path == "/v2/fbs/return-items":
            return listing(request, "data", [{"id": "R1", "itemId": "ITEM1"}])
        if path == "/v2/orders":
            return listing(request, "orders", [{"id": "ORDER-DETAIL", "orderId": "PUBLIC"}])
        if path == "/v2/fbo/shipments":
            return listing(request, "shipments", [{"id": "SUPPLY"}])
        if path == "/v2/fbs/shipments":
            return listing(request, "items", [{"shipmentId": "SHIPMENT"}])
        for key, field in (
            (
                "/status-history",
                "statuses" if "/orders/" in path else "events" if "/fbo/" in path else "data",
            ),
            ("/item-statuses", "statuses"),
            ("/products", "products"),
            ("/available-products", "availableProducts"),
            ("/items", "items" if "/fbo/" in path else "data"),
            ("/boxes", "boxes"),
            ("/return-boxes-anomalies", "data"),
        ):
            if path.endswith(key):
                rows = [{"id": f"{path}-row", "status": "CREATED"}]
                if "/fbo/" in path and key == "/items":
                    rows[0].update(quantityPlanned=4, quantityAccepted=3, quantityMissing=1)
                if "/return-" in path and key == "/status-history":
                    return httpx.Response(200, json={field: rows})
                if "/fbo/" in path and key == "/status-history":
                    return httpx.Response(200, json={field: rows})
                return listing(request, field, rows)
        for operation in BASE.values():
            if operation.path == path and operation.key:
                return listing(request, operation.key, [{"id": "X", "sku": "Ёлка"}])
        return httpx.Response(200, json={"id": "X", "sku": "Ёлка"})


@pytest.fixture
def settings(tmp_path):
    return Settings(tmp_path, f"sqlite:///{(tmp_path / 'lamoda.sqlite').as_posix()}", lamoda_diagnostics=True)


def configure(client, values=CREDENTIALS):
    result = client.patch(SETTINGS, json=values)
    assert result.status_code == 200
    assert all(result.json()[name] is True for name in values)
    assert all(secret not in result.text for secret in ("private-fbo", "private-fbs", "test-fbo", "00077"))


def complete(client, endpoint, options=None):
    response = client.post(f"{API}/{endpoint}", json=options)
    assert response.status_code == 202, response.text
    return wait_for_result(client, response.json()["id"])


def wait_for_result(client, identifier):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        job = client.get(f"{API}/jobs/{identifier}").json()
        if job["status"] in {"failed", "completed"}:
            assert job["result"] is not None, job
            return identifier, job["result"]
        sleep(0.01)
    pytest.fail("Lamoda job did not finish")


def complete_legacy_promotions(client):
    # Reproduce an archived export with the mocked low-level collector, not through an enabled route.
    state = client.app.state
    credentials = {"fbo": state.connections.lamoda_credentials(create=True)["fbo"]}
    runner = partial(lamoda_router.run, state.lamoda, credentials, storage=state.lamoda_storage)
    identifier = state.jobs.submit(LAMODA_DIAGNOSTIC_MODULE, [],
        {"kind": "download", "sources": ["promos"], "models": ["fbo"], "mode": "full"}, runner=runner)
    return wait_for_result(client, identifier)


def test_all_sources_history_and_shared_seller(settings, monkeypatch):
    upstream = Scenario()
    monkeypatch.setattr("app.main.LamodaClient", lambda: LamodaClient(httpx.MockTransport(upstream)))
    with TestClient(create_app(settings)) as client:
        configure(client)

        assert (
            client.post(
                f"{API}/downloads",
                json={
                    "models": ["fbs"],
                    "sources": ["fbs_shipments"],
                },
            ).status_code
            == 422
        )

        assert not upstream.calls
        assert (
            client.post(
                f"{API}/downloads", json={"models": ["fbo", "fbs"], "sources": ["dictionaries"]}
            ).status_code
            == 422
        )
        assert not upstream.calls
        check_id, check = complete(client, "connection")
        assert check["outcome"] == "complete"
        assert [row["data"] for row in check["checks"]] == ["ok", "ok"]
        assert client.get(f"{API}/status").json()["last_connection"] == check
        assert (
            client.post(f"{API}/downloads", json={"models": ["fbo"], "sources": ["returns"]}).status_code
            == 422
        )
        identifier, result = complete(
            client,
            "downloads",
            {
                "sources": [source for source in LABELS if source not in {"fbs_shipments", "dictionaries"}],
                "models": ["fbo", "fbs"],
                "start": "2026-11-01",
                "end": "2026-11-30",
            },
        )
        assert result["outcome"] == "trial", [(row["source"], row.get("status"), row.get("diagnostic")) for row in result["sources"]]
        for row in result["sources"]:
            assert row["pages"] >= 1 and row["download"]
            data = client.get(f"{API}/jobs/{identifier}/data/{row['source']}")
            assert data.status_code == 200 and data.headers["cache-control"] == "no-store"
            assert sha256(data.content).hexdigest() == row["sha256"]
            assert "private-" not in data.text and "Bearer memory" not in data.text
        assert upstream.tokens == {"fbo": 1, "fbs": 1}
        supply = next(row for row in result["sources"] if row["source"] == "fbo_shipments")
        assert supply["shipment_items"] == {
            "rows": 1,
            "quantities": {
                "quantityPlanned": {"units": 4, "rows": 1},
                "quantityAccepted": {"units": 3, "rows": 1},
                "quantityMissing": {"units": 1, "rows": 1},
            },
        }
        data = client.get(f"{API}/jobs/{identifier}/data/products").json()
        one = data[0]["response"]["nomenclatures"][0]
        assert len(data) == 1 and data[0]["scope"]["seller_id"] == "00077"
        assert (
            one["barcode"] == "00000012"
            and one["id"] == 9007199254740993
            and one["custom"] == {"amount": 12345}
        )
        preview = client.get(f"{API}/jobs/{identifier}/data/products?preview=true").json()
        assert preview[0]["id"] == "9007199254740993" and preview[0]["sku"] == "Ёлка"
        assert any(path == "/v2/orders/ORDER-DETAIL/item-statuses" for _, path, _, _ in upstream.calls)
        assert any(path == "/v2/fbo/shipments/SUPPLY/items" for _, path, _, _ in upstream.calls)
        assert not any(path.startswith("/v2/fbs/shipments") for _, path, _, _ in upstream.calls)
        assert not any(path.startswith("/v2/promotions") for _, path, _, _ in upstream.calls)
        assert not any(path.endswith("/available-products") for _, path, _, _ in upstream.calls)
        assert client.get(f"/api/yandex-market/jobs/{identifier}").status_code == 404
        assert client.get(f"{API}/jobs/{identifier}/data/unknown").status_code == 404
        history = client.get(f"{API}/history").json()
        assert history["total"] == 2
        assert next(row for row in history["items"] if row["id"] == identifier)["summary"]["shops"] == [
            "FBO",
            "FBS",
        ]
        assert {
            query["boxType"] for _, path, query, _ in upstream.calls if path == "/v2/fbs/return-boxes-summary"
        } == {"RETURN", "ANOMALY"}
        selected = client.post(f"{API}/history/selection", json={"ids": [identifier]}).json()
        assert selected["ids"] == [identifier]
        deleted = client.request("DELETE", f"{API}/history/selection", json={"ids": [identifier]}).json()
        assert deleted["deleted_ids"] == [identifier]
        assert client.delete(f"{API}/history").json()["deleted_ids"] == [check_id]
        assert not (settings.data_dir / "results" / identifier).exists()


def test_different_sellers_full_pages_and_partial(settings, monkeypatch):
    upstream = Scenario()
    upstream.reject.update({"/v2/fbs/stocks", "/v2/orders/ORDER-DETAIL"})
    monkeypatch.setattr("app.main.LamodaClient", lambda: LamodaClient(httpx.MockTransport(upstream)))
    with TestClient(create_app(settings)) as client:
        configure(client, {**CREDENTIALS, "lamoda_fbs_seller_id": "00088"})
        _, check = complete(client, "connection")
        assert check["outcome"] == "partial" and check["checks"][1]["http_status"] == 403
        _, result = complete(
            client,
            "downloads",
            {
                "sources": ["products", "orders", "stocks_seller"],
                "mode": "full",
                "start": "2026-11-01",
                "end": "2026-11-30",
            },
        )
        assert result["outcome"] == "partial"
        catalog, stocks, order = result["sources"]
        assert (catalog["records"], catalog["pages"]) == (62, 4)
        assert order["records"] == 2 and order["status"] == "partial"
        assert stocks["status"] == "failed"
        captured = [args for _, path, args, _ in upstream.calls if path == "/v2/orders"]
        assert {args["sellerId"] for args in captured} == {"00077", "00088"}
        assert captured[0]["createdAtFrom"] == "2026-10-31T21:00:00Z"
        assert captured[0]["createdAtTo"] == "2026-11-30T21:00:00Z"
        assert "external-secret-error" not in json.dumps(result)
        configure(client, {"lamoda_fbs_client_secret": "private-fbs"})
        assert client.get(f"{API}/status").json()["models"] == {"fbo": True, "fbs": True}


@pytest.mark.parametrize("auth_status", [200, 201])
def test_short_tokens_parallel_refresh_and_retry_after(monkeypatch, auth_status):
    clock = [100.0]
    attempts = Counter()
    pauses = []
    monkeypatch.setattr(transport, "monotonic", lambda: clock[0])

    def advance(delay):
        pauses.append(delay)
        clock[0] += delay

    monkeypatch.setattr(transport, "sleep", advance)

    def upstream(request):
        if request.url.path.endswith("auth-token"):
            model = json.loads(request.content)["client_id"]
            attempts[model] += 1
            return httpx.Response(
                auth_status,
                json={"access_token": f"{model}-{attempts[model]}", "expires_in": 2, "token_type": "bearer"},
            )
        attempts["request"] += 1
        if attempts["request"] == 1:
            return httpx.Response(401)
        if attempts["request"] == 2:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"ok": True})

    fbo = LamodaCredentials("fbo", "fbo", "secret-fbo", "01", "revision-1")
    fbs = LamodaCredentials("fbs", "fbs", "secret-fbs", "01", "revision-2")
    client = LamodaClient(httpx.MockTransport(upstream))
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            tokens = list(pool.map(lambda _: client.authorize(fbo, 130), range(8)))
        assert all(token is tokens[0] for token in tokens) and attempts["fbo"] == 1
        fbs_token = client.authorize(fbs, 130)
        assert client.get(fbo, "/v2/products", 130)[0] == {"ok": True}
        assert attempts["fbo"] == 2 and pauses == [1]
        assert client.authorize(fbs, 130) is fbs_token
        advance(1)
        assert client.authorize(fbs, 130) is not fbs_token
        client.invalidate("fbs")
        assert client.authorize(fbs, 130).value == "fbs-3"
    finally:
        client.close()


@pytest.mark.parametrize("fault", ["repeat", "metadata", "size"])
def test_previous_page_kept(settings, monkeypatch, fault):
    upstream = Scenario()

    def respond(request):
        if request.url.params.get("page") == "2":
            if fault == "metadata":
                return httpx.Response(200, json={"nomenclatures": [], "meta": {"page": 1}})
            if fault == "repeat":
                first_req = httpx.Request(
                    "GET", request.url.copy_set_param("page", "1"), headers=request.headers
                )
                one = upstream(first_req).json()
                sample = {**one, "meta": {**one["meta"], "page": 2, "total": 50}}
                return httpx.Response(200, json=sample)
        return upstream(request)

    if fault == "size":
        settings = replace(settings, lamoda_limits=ExportLimits(source_bytes=1600))
    monkeypatch.setattr("app.main.LamodaClient", lambda: LamodaClient(httpx.MockTransport(respond)))
    with TestClient(create_app(settings)) as client:
        configure(client, {key: value for key, value in CREDENTIALS.items() if "fbo" in key})
        identifier, result = complete(client, "downloads", {"sources": ["products"], "mode": "full"})
        row = result["sources"][0]
        assert row["status"] == "partial", row
        assert row["records"] == 25 and row["pages"] == 1
        result_file = client.get(f"{API}/jobs/{identifier}/data/products")
        assert len(result_file.json()) == 1


def test_bounds_calendar_cutoff():
    assert bounds("2026-11-01", "2026-11-30", trial=True) == (
        "2026-11-30",
        "2026-11-30",
        "2026-12-01",
        "2026-11-29T21:00:00Z",
        "2026-11-30T21:00:00Z",
    )


def test_full_promotions_reads_active_finished_and_participating_products(settings, monkeypatch):
    upstream = Scenario()
    monkeypatch.setattr("app.main.LamodaClient", lambda: LamodaClient(httpx.MockTransport(upstream)))
    with TestClient(create_app(settings)) as client:
        configure(client)
        assert client.post(f"{API}/downloads", json={"sources": ["promos"], "mode": "full"}).status_code == 422
        assert not upstream.calls
        identifier, result = complete_legacy_promotions(client)
        assert result["outcome"] == "complete"
        pages = client.get(f"{API}/jobs/{identifier}/data/promos").json()
        assert pages[0]["response"]["promotions"][0]["promotionVariants"]
        assert any(page["scope"]["endpoint"] == "/v2/promotions/A/products" for page in pages)
        requests = [(path, query) for _, path, query, _ in upstream.calls]
        assert {query["finished"] for path, query in requests if path == "/v2/promotions"} == {
            "true",
            "false",
        }
        assert all(not path.endswith("/available-products") for path, _ in requests)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
def test_final_http_errors_do_not_leak_response(status, monkeypatch):
    def respond(request):
        if request.url.path.endswith("auth-token"):
            return httpx.Response(
                200, json={"access_token": "fixture", "expires_in": 30, "token_type": "bearer"}
            )
        return httpx.Response(status, headers={"Retry-After": "0"}, json={"message": "private response"})

    monkeypatch.setattr(transport, "monotonic", lambda: 100)
    monkeypatch.setattr(transport, "sleep", lambda _: None)
    client = LamodaClient(httpx.MockTransport(respond))
    try:
        with pytest.raises(LamodaError) as error:
            client.get(LamodaCredentials("fbo", "client", "secret", "1", "revision"), "/v2/orders", 150)
        assert error.value.status == status
        assert "private response" not in str(error.value)
    finally:
        client.close()


@pytest.mark.parametrize(("total", "last"), [(0, 0), (0, 1), (1, 1)])
def test_empty_page_contract(total, last):
    def fetch(method, query):
        assert query == {"page": 1, "limit": 1}
        return {"items": [], "meta": {"page": 1, "limit": 1, "total": total, "totalPages": last}}, b"{}"

    result = pages(fetch, BASE["fbs_shipments"], {}, trial=True)
    if total:
        with pytest.raises(LamodaError, match=r"totalPages=1, total=1"):
            list(result)
    else:
        assert next(result)[2] == []


@pytest.mark.parametrize(
    ("source", "rows", "expected"),
    [
        ("returns", [], ["FBS"]),
        ("fbo_shipments", [], ["FBO"]),
        ("products", [], ["FBO", "FBS"]),
        ("products", [{"models": ["FBS"]}], ["FBS"]),
        ("fbs_shipments", [{"models": ["FBS"]}], ["FBS"]),
    ],
)
def test_history_scope(source, rows, expected, monkeypatch):
    monkeypatch.setattr(lamoda_router, "history_summary", lambda *args, **kwargs: {"summary": {}})
    operation = SimpleNamespace(
        options={"models": ["fbo", "fbs"], "sources": [source]}, result={"sources": rows} if rows else None
    )
    assert lamoda_router.summarize(operation, None, None, root=None)["summary"]["shops"] == expected


@pytest.mark.parametrize("fault", ["none", "short", "duplicate", "metadata"])
def test_promotions_pagination_before_details_and_partial_results(settings, monkeypatch, fault):
    upstream = Scenario()
    calls = []

    def respond(request):
        path = request.url.path.removeprefix("/api")
        if path == "/v2/promotions":
            page = int(request.url.params["page"])
            finished = request.url.params.get("finished")
            calls.append((finished, page))
            if finished == "false":
                sizes = [100, 100, 91, 59 if fault != "short" else 50]
                start = sum(sizes[: page - 1])
                rows = [
                    {"id": str(i), "promotionVariants": [{"promotionVariantId": "variant"}]}
                    for i in range(start, start + sizes[page - 1])
                ]
                if fault == "duplicate" and page == 3:
                    rows[0]["id"] = "0"
                meta = {
                    "page": page,
                    "limit": 100,
                    "total": 351 if fault == "metadata" and page == 2 else 350,
                    "totalPages": 4,
                }
                return httpx.Response(200, json={"promotions": rows, "meta": meta})
            return listing(request, "promotions", [])
        if path.endswith("/products"):
            calls.append(("products", path))
            return listing(request, "products", [])
        return upstream(request)

    monkeypatch.setattr("app.main.LamodaClient", lambda: LamodaClient(httpx.MockTransport(respond)))
    with TestClient(create_app(settings)) as client:
        configure(client, {k: v for k, v in CREDENTIALS.items() if "fbo" in k})
        identifier, result = complete_legacy_promotions(client)
        if fault == "none":
            assert result["outcome"] == "complete"
            assert calls[:4] == [("false", 1), ("false", 2), ("false", 3), ("false", 4)]
            assert len([call for call in calls if call[0] == "products"]) == 350
            assert ("true", 1) in calls
            assert all("available-products" not in str(call) for call in calls)
        else:
            assert result["outcome"] == "partial"
            assert not any(call[0] == "products" for call in calls)
            data = client.get(f"{API}/jobs/{identifier}/data/promos").json()
            assert len(data) >= 1
