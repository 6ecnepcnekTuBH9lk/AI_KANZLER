import { moduleHref, modules } from "../config/modules";
import { CorporateGmroiResults } from "./CorporateGmroiResults";
import { StockPeriodPage } from "./StockPeriodPage";

const definition = modules.find(({ id }) => id === "corporate_gmroi")!;

export function CorporateGmroiPage({ jobId }: { jobId: string | null }) {
  return (
    <StockPeriodPage
      jobId={jobId}
      config={{
        module: "corporate_gmroi",
        endpoint: "/api/stock-kpi/corporate-gmroi",
        route: moduleHref(definition),
        title: definition.title,
        description: definition.description,
        historyError: "Операция корпоративного GMROI не найдена.",
        Results: CorporateGmroiResults,
      }}
    />
  );
}
