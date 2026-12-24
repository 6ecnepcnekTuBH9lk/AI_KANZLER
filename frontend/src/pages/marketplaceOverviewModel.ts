export const definitions = {
  order_amount: { title: "Сумма заказов", unit: "₽" },
  order_units: { title: "Заказано, шт.", unit: "шт." },
  net_sales: { title: "Чистые продажи", unit: "₽" },
  net_units: { title: "Продано за вычетом возвратов, шт.", unit: "шт." },
  cost: { title: "Продажи в себестоимости", unit: "₽" },
  mup: { title: "MUP", unit: "" },
  profit: { title: "Прибыль после расходов площадки", unit: "₽" },
  ros: { title: "ROS", unit: "%" },
  gross_sales: { title: "Валовые продажи", unit: "₽" },
  refunds: { title: "Возвраты", unit: "₽" },
  gross_profit: { title: "Валовая прибыль", unit: "₽" },
  expenses: { title: "Расходы площадок", unit: "₽" },
  compensation: { title: "Компенсации", unit: "₽" },
  payout: { title: "К перечислению по отчету", unit: "₽" },
} as const;
export type Metric = keyof typeof definitions;
export type Value = number | string | null;
export type MetricStatus = { areas: string[]; included: string[]; complete: string[]; comparable?: string[]; reasons: string[]; basis?: Record<string, string>;
  quality?: string[]; operations?: { included: number; total: number; excluded: number };
  cost_coverage?: { line_coverage: Value; amount_coverage: Value; lines: number; total_lines: number } };
export type Values = Partial<Record<Metric, Value>> & { metric_status?: Partial<Record<Metric, MetricStatus>>;
  costed_subset?: { cost: Value; mup: Value; lines: number; total_lines: number } | null;
  coverage?: number; expected?: number; lines?: number; mapped?: number };
export type Comparison = Partial<Record<Metric, { absolute: Value; relative: Value; reason: string }>>;
export type Changes = Partial<Record<Metric, Value>>;
export type MarketRow = { market: string; title: string; current: Values; previous: Values; changes?: Changes; comparison_details?: Comparison };
export type Category = Values & { category: string; has_orders: boolean; markets: Record<string, Values> };
export type Day = Values & { day: string; markets?: Record<string, Values> };
export type OverviewSnapshot = {
  current?: Values; previous?: Values; changes?: Changes; comparison_details?: Comparison; markets?: MarketRow[]; categories?: Category[]; series?: Day[];
};

export const marketNames: Record<string, string> = { wb: "Wildberries", ozon: "Ozon", yandex: "Яндекс Маркет", lamoda: "Lamoda",
  "lamoda-fbo": "Lamoda FBO", "lamoda-fbs": "Lamoda FBS" };
export const metrics: Metric[] = ["order_amount", "order_units", "net_sales", "net_units", "cost", "mup", "profit", "ros"];
export const financeMetrics: Metric[] = ["net_sales", "cost", "gross_profit", "mup", "expenses", "compensation", "profit", "ros"];
export const number = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
export const fixed = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export const costMetrics = new Set<Metric>(["gross_profit", "compensation", "cost", "mup", "profit", "ros"]);
export const percent = (value: Value | undefined) => value == null ? "-" : `${fixed.format(Number(value))}%`;

export function names(keys: string[], combineLamoda = false) {
  const both = combineLamoda && keys.includes("lamoda-fbo") && keys.includes("lamoda-fbs");
  const labels = keys.map(key => both && key.startsWith("lamoda-") ? "Lamoda" : marketNames[key] ?? key);
  return [...new Set(labels)].join(", ");
}

export function excluded(info?: MetricStatus) {
  if (!info?.included.length) return "";
  return names(info.areas.filter(area => !info.included.includes(area)), true);
}

export type QualityRow = {
  metrics: Metric[];
  current?: MetricStatus;
  previous?: MetricStatus;
  comparison?: string;
};

export const metricTitles = (keys: Metric[]) => keys.map(key => definitions[key].title).join(", ");

export function qualityRows(data: OverviewSnapshot) {
  const rows = new Map<string, QualityRow>();
  for (const metric of metrics) {
    const current = data.current?.metric_status?.[metric];
    const previous = data.previous?.metric_status?.[metric];
    const comparison = data.comparison_details?.[metric]?.reason;
    // Only group metrics when both periods and all reported limitations agree.
    const signature = (info?: MetricStatus) => info && [info.areas, info.included, info.complete, info.basis,
      info.quality, info.reasons, info.comparable, info.cost_coverage, info.operations];
    const group = metric === "mup" ? "cost" : metric === "ros" ? "profit" : metric;
    const key = current && previous ? JSON.stringify([group, signature(current), signature(previous), comparison]) : metric;
    const row = rows.get(key);
    if (row) row.metrics.push(metric);
    else rows.set(key, { metrics: [metric], current, previous, comparison });
  }
  return [...rows.values()];
}

export function operational(info?: MetricStatus) {
  return info?.included.filter(area => info.basis?.[area] === "operational") ?? [];
}

export function incompleteCost(info?: MetricStatus) {
  const coverage = info?.cost_coverage;
  return Boolean(coverage && (coverage.lines < coverage.total_lines ||
    [coverage.line_coverage, coverage.amount_coverage].some(value => value != null && Number(value) < 100)));
}

export function missingLamodaExpenses(info?: MetricStatus) {
  return info?.areas.some(key => key.startsWith("lamoda") && !info.included.includes(key))
    && info.reasons.some(text => /расходы (площадки )?(Lamoda )?не подтверждены|не подтверждены расходы Lamoda/i.test(text));
}

export const kinds: Record<string, string> = {
  report_sale: "Продажи в отчете реализации", report_return: "Возвраты в отчете реализации", report_other: "Другие операции WB",
  operational_report_sale: "Оперативная реализация", operational_report_return: "Оперативные финансовые возвраты",
  operational_sale: "Оперативные продажи", operational_return: "Оперативные возвраты", posting: "Отправления",
  lamoda_buyout: "Выкуп", lamoda_claim_return: "Принятый возврат",
  return_flow: "Логистический возвратный поток",
};
