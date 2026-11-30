import { format } from "../api";

export type Source = {
  available: true;
  first: string;
  last: string;
  dates: string[];
  exported: string;
  version: string;
  schema_version: number;
  target: number;
};
export type SourceStatus =
  Source | { available: false; code: string; message: string };
export type Period = { first: string; last: string };
export type Format = "xlsx" | "docx";
type Value = number | null;
export type Sales = {
  quantity: number;
  revenue: number;
  net_revenue: number;
  returns: number;
  cost: number;
  profit: number;
  margin: Value;
};
export type Metrics = Sales & {
  average_inventory: number;
  inventory: number;
  gmroi: Value;
};
export type Group = Metrics & {
  name: string;
  profit_share: Value;
  inventory_share: Value;
};
export type Stock = {
  warehouse_quantity: number;
  warehouse_cost: number;
  consignment_quantity: number;
  consignment_cost: number;
  quantity: number;
  cost: number;
  missing_positions: number;
  warehouse_missing: number;
  consignment_missing: number;
};
export type Goal = {
  deviation: Value;
  execution: Value;
  achieved: boolean | null;
  required_profit: Value;
  profit_shortfall: Value;
  profit_growth: Value;
  allowed_inventory: Value;
  inventory_excess: Value;
  inventory_reduction: Value;
};
export type Point = {
  date: string;
  start: string;
  company: Metrics;
  groups: Group[];
  goal: Goal;
  months: (Sales & { date: string })[];
  channels: (Sales & { name: string; code: number; revenue_share: Value })[];
  stocks: (Stock & { date: string; groups: (Stock & { name: string })[] })[];
};
export type Analysis = {
  source: Source;
  period: Period;
  points: Point[];
  changes: Record<
    "gmroi" | "profit" | "revenue" | "margin" | "average_inventory",
    { absolute: Value; relative: Value }
  >;
  factors: null | {
    profit: number;
    inventory: number;
    total: number;
    profit_share: Value;
    inventory_share: Value;
  };
  pace: {
    monthly: Value;
    intervals: number;
    months_to_target: Value;
    estimated_date: string | null;
  };
  conclusions: string[];
  sensitivities: string[];
  method: string[];
  limits: string[];
};

const decimal = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const signedDecimal = new Intl.NumberFormat("ru-RU", {
  maximumFractionDigits: 4,
  signDisplay: "exceptZero",
});
const precise = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 4 });
const integer = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
const percent = new Intl.NumberFormat("ru-RU", {
  style: "percent",
  maximumFractionDigits: 2,
});
const show = (value: Value | undefined, formatter: Intl.NumberFormat) =>
  value != null && Number.isFinite(value) ? formatter.format(value) : "-";

export const number = (value: Value | undefined) => show(value, decimal);
export const signed = (value: Value | undefined) => show(value, signedDecimal);
export const units = (value: Value | undefined) => show(value, integer);
export const pct = (value: Value | undefined) => show(value, percent);
export const millions = (value: Value | undefined) =>
  number(value == null ? null : value / 1_000_000);
export const day = (value?: string | null) => (value ? format(value) : "-");
export const month = (value: string) => day(value).slice(3);
export const freshness = (value: string) =>
  day(value.slice(0, 10)) + ", " + value.slice(11, 16);

export function gmroi(value: Value | undefined, target: number) {
  if (value != null && value !== target && number(value) === number(target)) {
    return show(value, precise) === show(target, precise)
      ? (value < target ? "< " : "> ") + number(target)
      : show(value, precise);
  }
  return number(value);
}

export function preservePeriod(
  period: Period | undefined,
  previous: Pick<Source, "first" | "last"> | undefined,
  source: Pick<Source, "first" | "last">,
): Period {
  if (
    !period ||
    (period.first === previous?.first && period.last === previous.last)
  ) {
    return { first: source.first, last: source.last };
  }
  const clamp = (date: string) =>
    date < source.first
      ? source.first
      : date > source.last
        ? source.last
        : date;
  return { first: clamp(period.first), last: clamp(period.last) };
}
