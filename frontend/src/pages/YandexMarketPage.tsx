import { marketplaceApiModules } from "../config/modules";
import { MarketplaceDiagnosticsPage, type DiagnosticsDefinition } from "./MarketplaceDiagnosticsPage";

const definition: DiagnosticsDefinition = {
  ...marketplaceApiModules.yandex,
  name: "Яндекс Маркета",
  connectionName: "Яндекс Маркету",
  endpoint: "/api/yandex-market",
  connector: "yandex",
  sourceLabels: {
    products: "Карточки товаров",
    prices: "Цены и скидки",
    promos: "Акции",
    stocks_market: "Остатки на складах Маркета",
    stocks_seller: "Остатки на складах продавца",
    orders: "Заказы",
    orders_report: "Отчет по заказам",
    returns: "Невыкупы и возвраты",
    realization: "Отчет по реализации",
    services: "Стоимость услуг",
    payments: "Платежи",
    analytics: "Аналитика продаж",
    boost: "Буст продаж",
    movement: "Движение товаров",
    turnover: "Оборачиваемость",
  },
  dateSources: new Set(["orders", "orders_report", "returns", "services", "payments", "analytics", "movement", "boost"]),
  categoryLabels: {
    auth: "Общая авторизация",
    shops: "Кабинеты и магазины",
    products: "Товары",
    prices: "Цены и скидки",
    promos: "Акции",
    stocks: "Остатки",
    orders: "Заказы",
    returns: "Возвраты",
    finance: "Финансы",
    analytics: "Аналитика",
  },
  statusText: (configured) => configured ? "Ключ настроен" : "Ключ не обнаружен",
  showResponseCount: true,
  sourceCategory: { stocks_seller: "stocks", stocks_market: "stocks", orders_report: "orders", realization: "finance",
    services: "finance", payments: "finance", boost: "analytics", movement: "analytics", turnover: "analytics" },
  scopedDownloads: {
    supportedModels: {
      stocks_market: ["FBY", "LAAS"],
      stocks_seller: ["FBS", "DBS", "EXPRESS"],
      movement: ["FBY", "LAAS"],
      turnover: ["FBY"],
    },
    dates: [
      { source: "stocks_market", field: "stocks_date", label: "Дата снимка остатков Маркета", type: "date" },
      { source: "realization", field: "report_month", label: "Отчетный месяц", type: "month" },
      { source: "turnover", field: "turnover_date", label: "Дата расчета оборачиваемости", type: "date" },
    ],
  },
};

export default function YandexMarketPage({ jobId }: { jobId: string | null }) {
  return <MarketplaceDiagnosticsPage jobId={jobId} definition={definition} />;
}

