import { stockKpiRoute } from "../config/modules";
import { CorporateGmroiResults } from "./CorporateGmroiResults";
import { StockPeriodPage } from "./StockPeriodPage";

export function CorporateGmroiPage({ jobId }: { jobId: string | null }) {
  return (
    <StockPeriodPage
      jobId={jobId}
      config={{
        module: "corporate_gmroi",
        endpoint: "/api/stock-kpi/corporate-gmroi",
        route: "#" + stockKpiRoute + "/corporate_gmroi",
        title: "Корпоративный GMROI",
        description:
          "Динамика эффективности запаса компании и товарных групп за скользящие 12 месяцев.",
        historyError: "Операция корпоративного GMROI не найдена.",
        Results: CorporateGmroiResults,
      }}
    />
  );
}
