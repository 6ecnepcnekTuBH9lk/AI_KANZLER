import { marketplaceApiModules } from "../config/modules";
import { MarketplaceDiagnosticsPage, type DiagnosticsDefinition } from "./MarketplaceDiagnosticsPage";

const definition: DiagnosticsDefinition = {
  ...marketplaceApiModules.wb,
  name: "Wildberries",
  endpoint: "/api/wildberries",
  connector: "wb",
  sourceLabels: {
    products: "Карточки товаров",
    prices: "Цены и скидки",
    orders: "Заказы",
    sales: "Продажи и возвраты",
    stocks_wb: "Остатки на складах Wildberries",
    stocks_seller: "Остатки на складах продавца",
    finance: "Финансовые отчеты",
    settlement: "Сводки реализации и суммы к оплате",
    sales_funnel: "Воронка продаж",
  },
  dateSources: new Set(["orders", "sales", "finance", "settlement", "sales_funnel"]),
  categoryLabels: {
    common: "Общая информация", content: "Контент", prices: "Цены и скидки",
    statistics: "Статистика", analytics: "Аналитика", finance: "Финансы",
  },
  statusText: (configured) => configured ? "Токен настроен" : "Токен не обнаружен",
  financePeriod: true,
  sourceCategory: { products: "content", orders: "statistics", sales: "statistics", stocks_wb: "analytics",
    stocks_seller: "analytics", settlement: "finance", sales_funnel: "analytics" },
};

export default function WildberriesPage({ jobId }: { jobId: string | null }) {
  return <MarketplaceDiagnosticsPage jobId={jobId} definition={definition} />;
}
