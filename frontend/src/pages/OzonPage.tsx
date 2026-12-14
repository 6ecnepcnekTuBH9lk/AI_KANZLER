import { ozonAdministrationRoute } from "../config/modules";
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
  analytics: "Аналитика продаж",
};

const definition: DiagnosticsDefinition = {
  name: "Ozon",
  title: "API Ozon",
  route: ozonAdministrationRoute,
  endpoint: "/api/ozon",
  sourceLabels,
  dateSources: new Set(["fbo", "fbs", "returns", "finance", "analytics"]),
  categoryLabels: {
    authorization: "Общая авторизация",
    products: "Товары",
    prices: sourceLabels.prices,
    stocks: "Остатки",
    fbo: sourceLabels.fbo,
    fbs: sourceLabels.fbs,
    returns: sourceLabels.returns,
    finance: "Финансы",
    analytics: "Аналитика",
  },
  statusText: (configured) => configured ? "Реквизиты настроены" : "Реквизиты не обнаружены",
  showKeyDetails: true,
  showResponseCount: true,
  sourceRows: 5,
};

export default function OzonPage({ jobId }: { jobId: string | null }) {
  return <MarketplaceDiagnosticsPage jobId={jobId} definition={definition} />;
}
