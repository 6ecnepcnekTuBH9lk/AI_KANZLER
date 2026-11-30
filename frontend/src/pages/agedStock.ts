import { createContext } from "react";
import type { Period, Source as CorporateSource } from "./corporateGmroi";

export type Overrides = Record<string, string[]>;
export type Source = Omit<CorporateSource, "target"> & {
  calendar: Overrides;
  collections: Overrides;
};

type Value = number | null;
type Balance = {
  warehouse_quantity: number;
  warehouse_cost: number;
  consignment_quantity: number;
  consignment_cost: number;
  cost: number;
  quantity: number;
  positions: number;
  missing_positions: number;
  warehouse_missing: number;
  consignment_missing: number;
};
type Part = Balance & { share: Value };
export type Group = Balance & {
  name: string;
  old_collection: number;
  share_collection: Value;
  old_arrival: number;
  share_arrival: Value;
  difference: number;
  difference_share: Value;
  consignment_share: Value;
  nos: number;
  nos_share: Value;
  nos_older: number;
  nos_unknown: number;
  ages: (Part & { age: string; nos: number; old_arrival: number })[];
  matrix: (Part & { label: string })[];
};
export type Collection = {
  group: string;
  collection: string;
  cost: number;
  quantity: number;
  old: boolean;
  old_collection: number;
  old_arrival: number;
  share_arrival: Value;
};
export type Breakdown = Balance & {
  group: string;
  collection: string;
  age: string;
  problem: boolean;
  old_collection: boolean;
  old_arrival: boolean;
};
export type Point = {
  date: string;
  classification: { names: string[]; manual: boolean };
  proposed: string[];
  groups: Group[];
  collections: Collection[];
  breakdown: Breakdown[];
};
export type Factor = Period & {
  initial: Value;
  final: Value;
  delta: Value;
  stock: Value;
  classification: Value;
  money_delta: number;
  money_stock: number;
  money_classification: number;
  manual: boolean;
  changed: boolean;
};
export type Analysis = {
  source: Source;
  period: Period;
  points: Point[];
  monthly: Factor[];
  factors: Factor | null;
  seasons: { name: string; cost: number; share: Value }[];
  season_changes: {
    collection: string;
    first: number;
    last: number;
    change: number;
  }[];
  conclusions: string[];
  method: string[];
};
export const ClassificationEditor = createContext<
  ((date: string, names?: string[]) => void) | null
>(null);
export const total = "Общий итог";
export const stockGroups = [
  "Аксессуары",
  "Обувь и аксессуары для обуви",
  "Одежда",
  total,
];
const two = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
export const amount = (v: Value) => (v === null ? "-" : two.format(v / 1e6));
export const percent = (v: Value) =>
  v === null ? "-" : two.format(v * 100) + "%";
export const pp = (v: Value) =>
  v === null ? "-" : (v > 0 ? "+" : "") + two.format(v * 100) + " п. п.";
export const quantity = (v: number) =>
  new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 }).format(v);
