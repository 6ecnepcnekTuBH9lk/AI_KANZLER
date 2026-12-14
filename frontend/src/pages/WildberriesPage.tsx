import { wbAdministrationRoute } from "../config/modules";
import { MarketplaceDiagnosticsPage, type DiagnosticsDefinition } from "./MarketplaceDiagnosticsPage";

const definition: DiagnosticsDefinition = {
  name: "Wildberries",
  title: "API WB",
  route: wbAdministrationRoute,
  endpoint: "/api/wildberries",
  sourceLabels: {
    products: "Карточки товаров",
    prices: "Цены и скидки",
    orders: "Заказы",
    sales: "Продажи и возвраты",
    stocks_wb: "Остатки на складах Wildberries",
    stocks_seller: "Остатки на складах продавца",
    finance: "Финансовые отчеты",
    sales_funnel: "Воронка продаж",
  },
  dateSources: new Set(["orders", "sales", "finance", "sales_funnel"]),
  categoryLabels: {
    common: "Общая информация", content: "Контент", prices: "Цены и скидки",
    statistics: "Статистика", analytics: "Аналитика", finance: "Финансы",
  },
  statusText: (configured) => configured ? "Токен настроен" : "Токен не обнаружен",
  financePeriod: true,
};

export default function WildberriesPage({ jobId }: { jobId: string | null }) {
  return <MarketplaceDiagnosticsPage jobId={jobId} definition={definition} />;
}
