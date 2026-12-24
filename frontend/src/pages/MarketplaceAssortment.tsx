import { useState } from "react";
import { Button, Select, Table, type TableColumnsType } from "antd";
import { Change, formatMup } from "./MarketplaceOverview";
import { number, percent, type Value } from "./marketplaceOverviewModel";

export type Product = {
  product: string; name: string; market: string; model: string; article: string; code: string;
  size: string; brand: string; category: string; collection: string; item_type: string; color: string;
  platform: string; units: Value; amount: Value; stock_day?: string;
  sale_price?: Value; change?: Value; net_units?: Value; net_sales?: Value; returns?: Value; cost?: Value; gross_profit?: Value;
  mup?: Value; stock?: Value; cost_percent?: Value; turnover_percent?: Value;
};

export type Order = { sort: string; direction: "asc" | "desc" };
const preferences = "marketplace-analytics.assortment.columns.v1";
const fields: [keyof Product, string, number, string?][] = [
  ["name", "Товар", 190], ["code", "Код", 96], ["article", "Артикул", 156],
  ["item_type", "Вид номенклатуры", 158], ["category", "Категория", 138], ["brand", "Бренд", 130],
  ["collection", "Коллекция", 120], ["color", "Цвет", 126], ["size", "Размер", 108], ["market", "Площадка", 144],
  ["units", "Заказано, шт.", 114, "шт."], ["amount", "Сумма заказов", 144, "₽"],
  ["change", "Динамика количества, %", 150, "%"], ["net_units", "Продано за вычетом возвратов, шт.", 152, "шт."],
  ["net_sales", "Чистые продажи", 144, "₽"], ["returns", "Возвраты, шт.", 114, "шт."],
  ["sale_price", "Средняя цена продажи до возвратов", 155, "₽"],
  ["cost", "Себестоимость продаж", 148, "₽"], ["cost_percent", "Оценено строк, %", 125, "%"],
  ["turnover_percent", "Оценено оборота, %", 128, "%"], ["mup", "MUP", 94, "ratio"], ["gross_profit", "Валовая прибыль", 144, "₽"],
  ["stock", "Остаток, шт.", 122, "шт."],
];
const defaults = fields.map(([key]) => key).filter(key => !["color", "gross_profit", "sale_price", "category"].includes(key));

function initialColumns(): string[] {
  try {
    const saved = JSON.parse(localStorage.getItem(preferences) ?? "null");
    if (Array.isArray(saved) && saved.includes("name")) return saved.filter(key => fields.some(([field]) => field === key));
  } catch { /* Storage may be disabled. */ }
  return defaults;
}

export function initialOrder(): Order {
  return initialColumns().includes("units") ? { sort: "units", direction: "desc" } : { sort: "name", direction: "asc" };
}

function show(row: Product, key: keyof Product, unit?: string) {
  if (key === "market") return row.platform;
  const value = row[key];
  if (value == null || value === "") return "-";
  if (key === "change") return <Change metric="order_units" value={value} />;
  if (unit === "ratio") return formatMup(value);
  if (unit === "%") return percent(value);
  if (!unit) return value;
  return <>{number.format(Number(value))}{unit === "₽" && " ₽"}
    {key === "stock" && row.stock_day && <div className="marketplace-metric-note">{row.stock_day.split("-").reverse().join(".")}</div>}
  </>;
}

export function Assortment({ items, total, order, page, onOrder, onPage, open }: {
  items: Product[]; total: number; order: Order; page: number; onOrder: (order: Order) => void;
  onPage: (page: number) => void; open: (row: Product) => void;
}) {
  const [visible, setVisible] = useState(initialColumns);
  function choose(next: string[]) {
    const columns = Array.from(new Set(["name", ...next]));
    setVisible(columns);
    if (!columns.includes(order.sort)) onOrder({ sort: "name", direction: "asc" });
    try { localStorage.setItem(preferences, JSON.stringify(columns)); } catch { /* Keep the session setting. */ }
  }
  const active = fields.filter(([key]) => visible.includes(key));
  const columns: TableColumnsType<Product> = active.map(([key, title, width, unit]) => ({
    key, title, width, fixed: key === "name" ? "left" : undefined, align: unit ? "right" : "left",
    sorter: true, sortOrder: order.sort === key ? (order.direction === "asc" ? "ascend" : "descend") : null,
    render: (_, row) => key === "name" ?
      <Button type="link" className="assortment-name" onClick={() => open(row)}>{row.name || row.article || "Без названия"}</Button>
      : show(row, key, unit),
  }));
  return <div className="marketplace-assortment">
    <div className="assortment-controls">
      <label htmlFor="assortment-columns">Состав колонок:</label>
      <Select id="assortment-columns" mode="multiple" aria-label="Колонки ассортимента" value={visible} maxTagCount={0}
        maxTagPlaceholder={() => `Колонки (${visible.length})`} onChange={choose} popupMatchSelectWidth={300}
        options={fields.map(([value, label]) => ({ value, label, disabled: value === "name" }))} />
      <Button onClick={() => choose(defaults)}>Стандартный набор</Button>
    </div>
    <Table<Product> size="small" rowKey={row => JSON.stringify([row.product, row.market, row.model, row.size])}
      dataSource={items} columns={columns} scroll={{ x: active.reduce((sum, item) => sum + item[2], 0) }}
      pagination={{ current: page, pageSize: 30, total, showSizeChanger: false, showLessItems: true }}
      sortDirections={["ascend", "descend", "ascend"]}
      onChange={(pagination, _, sorter, extra) => {
        if (extra.action === "paginate") onPage(pagination.current ?? 1);
        else if (!Array.isArray(sorter) && sorter.columnKey) onOrder({
          sort: String(sorter.columnKey), direction: sorter.order === "ascend" ? "asc" : "desc",
        });
      }} />
  </div>;
}
