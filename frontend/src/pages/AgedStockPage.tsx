import { Alert } from "antd";
import { useEffect, useState } from "react";
import { agedStockModule, moduleHref } from "../config/modules";
import { day, freshness, month } from "./corporateGmroi";
import { StockPeriodPage } from "./StockPeriodPage";
import { AgedStockResults } from "./AgedStockResults";
import {
  ClassificationEditor,
  type Analysis,
  type Overrides,
  type Source,
} from "./agedStock";

function SourceDetails({ source }: { source: Source }) {
  const [previous, setPrevious] = useState({
    dates: source.dates,
    removed: [] as string[],
  });
  useEffect(() => {
    setPrevious((state) =>
      state.dates === source.dates
        ? state
        : {
            dates: source.dates,
            removed: state.dates.filter((date) => !source.dates.includes(date)),
          },
    );
  }, [source.dates]);
  return (
    <div className="muted tim-source-details">
      <div>
        Доступный период: {month(source.first)} - {month(source.last)}
      </div>
      {previous.removed.length > 0 && (
        <Alert
          type="warning"
          showIcon
          title={
            "В новой выгрузке отсутствуют даты: " +
            previous.removed.map(day).join(", ")
          }
        />
      )}
    </div>
  );
}

export function AgedStockPage({ jobId }: { jobId: string | null }) {
  const [overrides, setOverrides] = useState<Overrides>({});
  return (
    <ClassificationEditor.Provider
      value={
        jobId
          ? null
          : (date, names) => {
              setOverrides((current) => {
                const next = { ...current };
                if (names === undefined) delete next[date];
                else next[date] = names;
                return next;
              });
            }
      }
    >
      <StockPeriodPage<Source, Analysis>
        jobId={jobId}
        config={{
          module: agedStockModule.id,
          endpoint: "/api/stock-kpi/aged-stock",
          route: moduleHref(agedStockModule),
          title: agedStockModule.title,
          description: agedStockModule.description,
          refreshLabel: "Обновить",
          historyError: `Операция «${agedStockModule.title}» не найдена.`,
          Results: AgedStockResults,
          sourceDetails: (source) => <SourceDetails source={source} />,
          historyDetails: (data) => (
            <p className="muted">
              Период анализа: {month(data.period.first)} -{" "}
              {month(data.period.last)}. Актуальность данных:{" "}
              {freshness(data.source.exported)}.
            </p>
          ),
          analysisOptions: (source) => ({
            overrides: Object.fromEntries(
              Object.entries(overrides)
                .filter(([date]) => source.dates.includes(date))
                .map(([date, names]) => [
                  date,
                  names.filter((name) =>
                    [
                      ...source.collections[date],
                      ...source.calendar[date],
                    ].includes(name),
                  ),
                ]),
            ),
          }),
          savedOptions: (data) => ({
            overrides: Object.fromEntries(
              data.points
                .filter((point) => point.classification.manual)
                .map((point) => [point.date, point.classification.names]),
            ),
          }),
        }}
      />
    </ClassificationEditor.Provider>
  );
}
