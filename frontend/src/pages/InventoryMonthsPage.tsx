import { moduleHref, modules } from "../config/modules";
import { day, month } from "./corporateGmroi";
import { InventoryMonthsResults } from "./InventoryMonthsResults";
import type { Analysis, Source } from "./inventoryMonths";
import { StockPeriodPage } from "./StockPeriodPage";

const definition = modules.find(({ id }) => id === "inventory_months")!;

export function InventoryMonthsPage({ jobId }: { jobId: string | null }) {
  return (
    <StockPeriodPage<Source, Analysis>
      jobId={jobId}
      config={{
        module: "inventory_months",
        endpoint: "/api/stock-kpi/inventory-months",
        route: moduleHref(definition),
        title: definition.title,
        description: definition.description,
        historyError: "Операция TIM не найдена.",
        Results: InventoryMonthsResults,
        baseDate: true,
        sourceDetails: (source) => (
          <div className="muted tim-source-details">
            <div>
              Доступный период: {month(source.first)} - {month(source.last)}
            </div>
            <div>
              Цель: снижение TIM на {source.min_reduction}-
              {source.max_reduction}% относительно выбранной базовой даты.
            </div>
          </div>
        ),
        historyDetails: (data) => (
          <p className="muted">
            Период анализа: {month(data.period.first)} -{" "}
            {month(data.period.last)}. Базовая дата: {day(data.source.base)}.
            Цель: снижение TIM на {data.source.min_reduction}-
            {data.source.max_reduction}%.
          </p>
        ),
      }}
    />
  );
}
