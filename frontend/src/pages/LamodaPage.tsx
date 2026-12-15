import { lamodaAdministrationRoute } from "../config/modules";
import { MarketplaceDiagnosticsPage, type DiagnosticsDefinition } from "./MarketplaceDiagnosticsPage";

const definition: DiagnosticsDefinition = {
  name: "Lamoda",
  title: "API Lamoda",
  route: lamodaAdministrationRoute,
  endpoint: "/api/lamoda",
  sourceLabels: {
    products: "Карточки товаров",
    dictionaries: "Справочники и характеристики товаров",
    prices: "Цены и скидки",
    minimum_prices: "Минимальные цены",
    promos: "Акции",
    stocks_market: "Остатки на складах Lamoda",
    stocks_seller: "Остатки на складах продавца",
    stock_summary: "Сводка остатков",
    blocked_stocks: "Заблокированные остатки",
    orders: "Заказы",
    order_statuses: "История статусов заказов и позиций",
    returns: "Возвраты FBS",
    fbo_shipments: "Поставки FBO",
    fbs_shipments: "Отгрузки FBS",
    fbs_warehouses: "Склады FBS",
    fbs_transport: "Транспортные заявки FBS",
    fbs_pickups: "Заявки на вывоз FBS",
  },
  dateSources: new Set(["orders", "order_statuses", "returns", "fbo_shipments", "fbs_shipments", "fbs_transport", "fbs_pickups"]),
  categoryLabels: {},
  statusText: (configured) => configured ? "Реквизиты настроены" : "Реквизиты не обнаружены",
  showResponseCount: true,
  sourceRows: 7,
  supplementarySources: new Set(["fbs_warehouses", "fbs_transport", "fbs_pickups"]),
  modelDownloads: {
    dictionaries: [],
    stocks_market: ["fbo"],
    stocks_seller: ["fbs"],
    stock_summary: ["fbo"],
    blocked_stocks: ["fbo"],
    returns: ["fbs"],
    fbo_shipments: ["fbo"],
    fbs_shipments: [],
    fbs_warehouses: ["fbs"],
    fbs_transport: ["fbs"],
    fbs_pickups: ["fbs"],
  },
};

export default function LamodaPage({ jobId }: { jobId: string | null }) {
  return <MarketplaceDiagnosticsPage jobId={jobId} definition={definition} />;
}

