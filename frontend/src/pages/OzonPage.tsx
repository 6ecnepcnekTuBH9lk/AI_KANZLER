import { marketplaceApiModules } from "../config/modules";
import { MarketplaceDiagnosticsPage, type DiagnosticsDefinition } from "./MarketplaceDiagnosticsPage";

const sourceLabels = {
  products: "Карточки товаров",
  prices: "Цены и скидки",
  stocks: "Остатки товаров",
  stocks_ozon: "Остатки на складах Ozon",
  stocks_seller: "Остатки на складах продавца",
  fbo: "Отправления FBO",
  fbs: "Отправления FBS",
  returns: "Возвраты",
  finance: "Финансовые начисления",
  realization_daily: "Отчет о реализации за день",
  realization_postings: "Позаказный отчет о реализации",
  analytics: "Аналитика продаж",
};

const definition: DiagnosticsDefinition = {
  ...marketplaceApiModules.ozon,
  name: "Ozon",
  endpoint: "/api/ozon",
  connector: "ozon",
  sourceLabels,
  retiredSources: new Set(["stocks_ozon", "analytics"]),
  dateSources: new Set(["fbo", "fbs", "returns", "finance", "realization_daily", "realization_postings"]),
  categoryLabels: {
    authorization: "Общая авторизация",
    products: "Товары",
    prices: sourceLabels.prices,
    stocks: "Остатки",
    fbo: sourceLabels.fbo,
    fbs: sourceLabels.fbs,
    returns: sourceLabels.returns,
    finance: "Финансы",
  },
  statusText: (configured) => configured ? "Реквизиты настроены" : "Реквизиты не обнаружены",
  showKeyDetails: true,
  showResponseCount: true,
  sourceCategory: { stocks_seller: "stocks", realization_daily: "finance" },
};

export default function OzonPage({ jobId }: { jobId: string | null }) {
  return <MarketplaceDiagnosticsPage jobId={jobId} definition={definition} />;
}
