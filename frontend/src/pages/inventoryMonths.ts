import type { Period, Source as CorporateSource } from "./corporateGmroi";

export type Value = number | null;
export const windows = [3, 6] as const;
export type Window = (typeof windows)[number];
export const total = "Общий итог";
export type Source = Omit<CorporateSource, "target"> & {
  min_reduction: number;
  max_reduction: number;
};
export type Goal = {
  base: Value;
  low: Value;
  high: Value;
  change: Value;
  status: string;
};
export type Metrics = {
  stock: Value;
  quantity: Value;
  share: Value;
  tim3: Value;
  tim6: Value;
  monthly3: Value;
  monthly6: Value;
};
type Sales = Record<
  `sold${Window}` | `sales${Window}` | `monthly${Window}`,
  number
>;
export type Channel = Sales & { name: string; share3: Value; share6: Value };
export type Group = Metrics &
  Sales & {
    name: string;
    warehouse_cost: number;
    warehouse_quantity: number;
    commission_cost: number;
    commission_quantity: number;
    goals: Record<Window, Goal>;
    channels: Channel[];
    missing_stock_count: number;
    missing_sales_count3: number;
    missing_sales_count6: number;
    unknown_count3: number;
    unknown_count6: number;
  };
export type Kind = Metrics & {
  id: string;
  name: string;
  group: string;
  issues: string[];
  absent_first: boolean;
  absent_current?: boolean;
  change: number;
};
export type Change = Pick<Kind, "id" | "name" | "group" | "change"> & {
  first: Value;
  last: Value;
  rate: Value;
};
export type Point = { date: string; groups: Group[]; types: Kind[] };
type Range = [number, number] | null;
export type Scenario = {
  stock_range: Range;
  sales_range: Range;
  stock_change: Range;
  sales_change: Range;
  stock_rate: Range;
  sales_rate: Range;
  message: string;
};
type Factors = {
  stock: number;
  sales: number;
  total: number;
  stock_change: number;
  sales_change: number;
  stock_rate: Value;
  sales_rate: Value;
};
export type Analysis = {
  source: Source & { base: string };
  period: Period;
  points: Point[];
  scenarios: Record<Window, Scenario>;
  factors: Record<Window, Factors | null>;
  structure: { up: Change[]; down: Change[] };
  conclusions: string[];
  method: string[];
  limits: string[];
};

export function modeledGoal(value: Value, goal: Goal) {
  if (value == null || goal.low == null || goal.high == null || !goal.base)
    return { change: null, status: "Не определён" };
  return {
    change: value / goal.base - 1,
    status:
      value > goal.high
        ? "Не достигнута"
        : value < goal.low
          ? "Сильнее цели"
          : "В цели",
  };
}
