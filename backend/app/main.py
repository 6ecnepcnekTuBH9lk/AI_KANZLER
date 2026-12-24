import logging
from contextlib import ExitStack, asynccontextmanager
from functools import partial
from hashlib import sha256
from threading import Lock

from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.core.config import ROOT, Settings
from app.core.database import make_database
from app.core.exceptions import BusinessError
from app.core.jobs import JobExecutor
from app.modules.catalog_automation.router import router as catalog_automation_router
from app.modules.catalog_automation.service import CatalogScheduler
from app.modules.certificates.router import router as certificates_router
from app.modules.certificates.service import run as certificates_run
from app.modules.lamoda_diagnostics.router import router as lamoda_router
from app.modules.marketplace_analytics.router import router as marketplace_analytics_router
from app.modules.marketplace_analytics.service import AnalyticsService
from app.modules.master_data.router import router as master_router
from app.modules.master_data.service import MasterService
from app.modules.merchandise.router import router as merchandise_router
from app.modules.merchandise.service import run as merchandise_run
from app.modules.order_invoice_reconciliation.router import router as order_invoice_router
from app.modules.order_invoice_reconciliation.service import run as order_invoice_run
from app.modules.ozon_diagnostics.router import router as ozon_router
from app.modules.product_matching.router import router as matching_router
from app.modules.product_matching.service import MatchingService
from app.modules.shipment_documents.router import router as shipment_documents_router
from app.modules.shipment_documents.service import run as shipment_documents_run
from app.modules.shipment_schedule.router import router as shipment_schedule_router
from app.modules.shipment_schedule.service import run as shipment_schedule_run
from app.modules.stock_kpi.aged_stock.operations import MODULE as AGED_STOCK
from app.modules.stock_kpi.aged_stock.router import router as aged_stock_router
from app.modules.stock_kpi.aged_stock.service import run as aged_stock_run
from app.modules.stock_kpi.corporate_gmroi.operations import MODULE as CORPORATE_GMROI
from app.modules.stock_kpi.corporate_gmroi.router import router as corporate_gmroi_router
from app.modules.stock_kpi.corporate_gmroi.service import run as corporate_gmroi_run
from app.modules.stock_kpi.delivery_gmroi.router import router as gmroi_router
from app.modules.stock_kpi.delivery_gmroi.service import run as gmroi_run
from app.modules.stock_kpi.inventory_months.operations import MODULE as INVENTORY_MONTHS
from app.modules.stock_kpi.inventory_months.router import router as inventory_months_router
from app.modules.stock_kpi.inventory_months.service import run as inventory_months_run
from app.modules.stock_kpi.seasonal_gmroi.router import router as seasonal_gmroi_router
from app.modules.stock_kpi.seasonal_gmroi.service import run as seasonal_gmroi_run
from app.modules.tnved.router import router as tnved_router
from app.modules.tnved.service import run as tnved_run
from app.modules.wildberries_diagnostics.router import router as wildberries_router
from app.modules.wildberries_diagnostics.service import run_with_credentials as wildberries_run
from app.modules.wildberries_diagnostics.storage import ExportPool, ExportStorage
from app.modules.yandex_market_diagnostics.router import router as yandex_market_router
from app.shared import update_kit
from app.shared.administration import router as administration_router
from app.shared.api import router as shared_router
from app.shared.connection_settings import ConnectionSettings
from app.shared.files import FileService
from app.shared.journals import router as journal_router
from app.shared.marketplaces.lamoda.client import LamodaClient
from app.shared.marketplaces.ozon.client import OzonClient
from app.shared.marketplaces.wildberries.client import WildberriesClient
from app.shared.marketplaces.yandex_market.client import YandexMarketClient
from app.shared.models import WB_DIAGNOSTIC_MODULE
from app.shared.operation_removal import recover_files
from app.shared.source_paths import MASTER, resolve


def create_app(settings=None, services=None):
    settings = settings or Settings.from_env()
    runners = (
        dict(services)
        if services is not None
        else {
            "tnved": tnved_run,
            "merchandise": merchandise_run,
            "certificates": certificates_run,
            "shipment_schedule": shipment_schedule_run,
            "shipment_documents": shipment_documents_run,
            "order_invoice_reconciliation": order_invoice_run,
            "delivery_gmroi": gmroi_run,
            "seasonal_gmroi": seasonal_gmroi_run,
            CORPORATE_GMROI: corporate_gmroi_run,
            AGED_STOCK: aged_stock_run,
            INVENTORY_MONTHS: inventory_months_run,
        }
    )

    @asynccontextmanager
    async def lifespan(app):
        try:
            app.state.release_list = update_kit.read_list(ROOT)
        except (OSError, ValueError):
            app.state.release_list = None
        app.state.release_lock = Lock()
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        with ExitStack() as cleanup:
            handler = logging.FileHandler(settings.data_dir / "platform.log", encoding="utf-8")
            cleanup.callback(handler.close)
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
            root_logger = logging.getLogger()
            root_logger.addHandler(handler)
            cleanup.callback(root_logger.removeHandler, handler)
            engine, sessions = make_database(settings)
            cleanup.callback(engine.dispose)
            cfg = Config(str(ROOT / "alembic.ini"))
            cfg.set_main_option("script_location", str(ROOT / "backend/migrations"))
            with engine.begin() as connection:
                cfg.attributes["connection"] = connection
                command.upgrade(cfg, "head")
            connections = ConnectionSettings(
                sessions,
                settings.wb_api_token,
                settings.ozon_client_id,
                settings.ozon_api_key,
                settings.yandex_market_key,
                lamoda=settings.lamoda,
            )
            app.state.connections = connections
            connections.initialize_sources(settings)
            app.state.settings, app.state.sessions = settings, sessions
            app.state.files = FileService(settings, sessions)
            recover_files(app.state)
            app.state.wildberries = WildberriesClient(settings.wb_api_token)
            cleanup.callback(app.state.wildberries.close)
            app.state.ozon = OzonClient() if settings.ozon_diagnostics else None
            if app.state.ozon is not None:
                app.state.ozon.limiter.configure_persistence(settings.data_dir / "ozon_checkpoints")
                cleanup.callback(app.state.ozon.close)
            app.state.yandex_market = YandexMarketClient() if settings.yandex_market_diagnostics else None
            if app.state.yandex_market is not None:
                cleanup.callback(app.state.yandex_market.close)
            app.state.lamoda = LamodaClient() if settings.lamoda_diagnostics else None
            if app.state.lamoda is not None:
                cleanup.callback(app.state.lamoda.close)
            active_limits = [settings.wb_limits]
            if settings.ozon_diagnostics:
                active_limits.append(settings.ozon_limits)
            if settings.yandex_market_diagnostics:
                active_limits.append(settings.yandex_market_limits)
            if settings.lamoda_diagnostics:
                active_limits.append(settings.lamoda_limits)
            export_pool = ExportPool(
                min(limits.active_bytes for limits in active_limits),
                max(limits.disk_reserve_bytes for limits in active_limits),
            )
            app.state.ozon_storage = ExportStorage(settings.ozon_limits, export_pool)
            app.state.yandex_market_storage = ExportStorage(settings.yandex_market_limits, export_pool)
            app.state.lamoda_storage = ExportStorage(settings.lamoda_limits, export_pool)
            job_runners = {
                **runners,
                WB_DIAGNOSTIC_MODULE: partial(
                    wildberries_run,
                    app.state.wildberries,
                    connections.wb_token,
                    storage=ExportStorage(settings.wb_limits, export_pool),
                ),
            }
            app.state.jobs = JobExecutor(settings, sessions, job_runners)
            cleanup.callback(app.state.jobs.close)
            app.state.jobs.recover()
            app.state.master = app.state.matching = None
            activation = Lock()

            def activate_master():
                with activation:
                    if app.state.master is not None or not resolve(connections.sources()["paths"], MASTER):
                        return
                    master = MasterService(settings, app.state.jobs, connections)
                    matching = MatchingService(settings, app.state.jobs, master)
                    cleanup.callback(master.close)
                    cleanup.callback(matching.close)
                    master.startup()
                    matching.startup()
                    app.state.master, app.state.matching = master, matching

            app.state.activate_master = activate_master
            activate_master()
            app.state.marketplace_analytics = AnalyticsService(app.state)
            app.state.marketplace_analytics.recover_publication()
            app.state.marketplace_analytics.resume_manual()
            scheduler = app.state.catalog_automation = CatalogScheduler(app.state)
            scheduler.startup()
            cleanup.callback(scheduler.close)
            yield

    app = FastAPI(title="KANZLER Business Platform", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type"],
    )

    @app.exception_handler(BusinessError)
    async def business_error(request, exc):
        return JSONResponse(status_code=422, content={"message": exc.message, "details": exc.details})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse(
            status_code=422, content={"message": "Проверьте формат и обязательные поля запроса."}
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        logging.getLogger(__name__).exception("Request failed", exc_info=exc)
        return JSONResponse(
            status_code=500,
            content={"message": "Внутренняя ошибка приложения. Подробности сохранены в журнале."},
        )

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": "0.1.0"}

    @app.get("/api/settings")
    def app_settings():
        return {
            "version": "0.1.0",
            "storage": "SQLite" if settings.database_url.startswith("sqlite") else "Внешняя БД",
            "max_upload_mb": settings.max_upload_bytes // (1024 * 1024),
            "workers": settings.workers,
            "modules": [
                "Анализ продаж",
                "Подбор кодов ТН ВЭД",
                "Сопоставление сертификатов",
                "График отгрузок",
                "Проверка отгрузочных документов",
                "Сверка заказов и инвойсов",
                "GMROI поставок и партий",
                "GMROI коллекций",
                "Корпоративный GMROI",
                "Общий запас в месяцах (TIM)",
                "Доля старого запаса",
            ],
            "alta_source": "https://www.alta.ru/tnved/",
        }

    app.include_router(shared_router)
    app.include_router(administration_router)
    app.include_router(journal_router)
    app.include_router(master_router)
    app.include_router(matching_router)
    app.include_router(catalog_automation_router)
    app.include_router(marketplace_analytics_router)
    app.include_router(wildberries_router)
    app.include_router(ozon_router)
    app.include_router(yandex_market_router)
    app.include_router(lamoda_router)
    app.include_router(gmroi_router)
    app.include_router(seasonal_gmroi_router)
    app.include_router(corporate_gmroi_router)
    app.include_router(inventory_months_router)
    app.include_router(aged_stock_router)
    app.include_router(tnved_router)
    app.include_router(merchandise_router)
    app.include_router(certificates_router)
    app.include_router(shipment_schedule_router)
    app.include_router(shipment_documents_router)
    app.include_router(order_invoice_router)
    dist = ROOT / "frontend/dist"
    if (dist / "assets").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def index():
        try:
            html = (dist / "index.html").read_bytes()
        except FileNotFoundError:
            return JSONResponse(
                {"message": "Backend запущен. Соберите frontend или откройте Vite на порту 5173."},
                headers={"Cache-Control": "no-store"},
            )
        # The entry document is read per request, including a reload with stale validators.
        # A content validator identifies the exact build even if its size and mtime match.
        return Response(
            html,
            media_type="text/html",
            headers={
                "Cache-Control": "no-store",
                "ETag": f'"{sha256(html).hexdigest()}"',
            },
        )

    return app


app = create_app()
