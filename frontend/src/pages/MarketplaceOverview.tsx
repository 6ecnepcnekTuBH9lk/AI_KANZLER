import { memo, useEffect, useRef, useState, type ReactNode } from "react";
import { Card, Empty, Segmented, Select, Space, Statistic, Table } from "antd";
import type { TableColumnsType } from "antd";
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { KpiFaces } from "./MarketplaceKpiFaces";
import { OverviewQuality } from "./MarketplaceOverviewQuality";
import {
  costMetrics, definitions, excluded, fixed, marketNames, metrics, number, percent,
  type Category, type Comparison, type MarketRow, type Metric, type OverviewSnapshot,
  type Value, type Values,
} from "./marketplaceOverviewModel";

export type { OverviewSnapshot } from "./marketplaceOverviewModel";

export const colors: Record<string, string> = { total: "#252320", wb: "#923198", ozon: "#2764ce", yandex: "#bd8214", lamoda: "#25806b" };
const platformKeys = ["wb", "ozon", "yandex", "lamoda"];
const views = { orders: ["order_amount", "order_units"], sales: ["net_sales", "net_units"], economy: ["cost", "mup", "profit", "ros"] } satisfies Record<string, Metric[]>;
const categoryMetrics: Metric[] = ["net_sales", "net_units", "order_amount", "order_units"];
const numeric = (value: Value | undefined) => value == null ? null : Number(value);

function display(value: Value | undefined, unit: string) {
  return value == null ? "-" : `${number.format(Number(value))} ${unit}`;
}

export function formatMup(value: Value | undefined) {
  return value == null ? "-" : fixed.format(Number(value));
}

function metricText(value: Value | undefined, metric: Metric) {
  return metric === "mup" ? formatMup(value) : display(value, definitions[metric].unit);
}

function axis(value: number, metric: Metric) {
  if (metric === "mup") return formatMup(value);
  if (definitions[metric].unit === "₽" && Math.abs(value) >= 1_000_000) return `${number.format(value / 1_000_000)} млн ₽`;
  return number.format(value);
}

function MetricValue({ values, metric }: { values?: Values; metric: Metric }) {
  return <>{metricText(values?.[metric], metric)}</>;
}

export function Change({ metric, value, detail }: { metric: Metric; value?: Value; detail?: Comparison[Metric] }) {
  const ratio = metric === "mup" || metric === "ros";
  const relative = detail?.relative ?? value;
  const absolute = !ratio && relative == null && detail?.absolute != null;
  const change = ratio ? detail?.absolute ?? value : absolute ? detail.absolute : relative;
  if (change == null || detail?.reason) return <span className="muted">-</span>;
  const amount = Number(change);
  const unit = metric === "ros" ? "п.п." : absolute ? definitions[metric].unit : "%";
  const risingIsGood = metric !== "expenses" && metric !== "refunds";
  const color = amount === 0 || metric === "cost" ? "muted" :
    (amount > 0) === risingIsGood ? "marketplace-change-positive" : "marketplace-change-negative";
  return <span className={color}>
    {amount > 0 ? "+" : ""}{metric === "mup" ? formatMup(change) : display(change, unit)}
  </span>;
}

export function KpiCards({ data, fields = metrics, product = false }: {
  data: OverviewSnapshot; fields?: Metric[]; product?: boolean;
}) {
  return <div className="marketplace-overview-cards">
    {fields.map(metric => {
      const info = data.current?.metric_status?.[metric];
      const value = data.current?.[metric];
      const omitted = value != null && excluded(info);
      const coverage = costMetrics.has(metric) && value != null && info?.cost_coverage;
      const content = <>
        <Statistic title={definitions[metric].title}
          value={value == null && info?.quality?.includes("unavailable") ? "Недоступно" : metricText(value, metric)} />
        <div className="marketplace-kpi-change">
          <Change metric={metric} detail={data.comparison_details?.[metric]} value={data.changes?.[metric]} />
        </div>
        <div className="marketplace-kpi-previous">Предыдущий период: <MetricValue values={data.previous} metric={metric} /></div>
        {(omitted || coverage) && <div className="marketplace-kpi-details">
          {omitted && <div>Без учета {omitted}</div>}
          {coverage && <>
            {metric === "compensation" && <div>По начислениям Ozon</div>}
            <div>Покрытие операций: {percent(coverage.line_coverage)}</div>
            <div>Покрытие оборота: {percent(coverage.amount_coverage)}</div>
          </>}
        </div>}
      </>;
      return <Card key={metric} className="marketplace-kpi">
        <KpiFaces comparison={data.comparison_details?.[metric]?.reason} metric={metric} info={info} product={product}>{content}</KpiFaces>
      </Card>;
    })}
  </div>;
}

const compare = (a: Value | undefined, b: Value | undefined) => (numeric(a) ?? -Infinity) === (numeric(b) ?? -Infinity) ? 0 :
  (numeric(a) ?? -Infinity) > (numeric(b) ?? -Infinity) ? 1 : -1;

function orderPlatforms(rows: MarketRow[]) {
  return platformKeys.filter(key => rows.some(row => row.market === key));
}

function OrdersChart({ data, platforms }: { data: OverviewSnapshot; platforms: string[] }) {
  const [measure, setMeasure] = useState<"order_units" | "order_amount">("order_units");
  const [chosen, setChosen] = useState<string[]>(["total"]);
  const visible = chosen.filter(key => key === "total" || platforms.includes(key));
  const selected = visible.length ? visible : ["total"];
  const totalTitle = platforms.length < 4 ? "Выбранные площадки суммарно" : "Все площадки суммарно";
  const chart = (data.series ?? []).map(row => ({ day: row.day.split("-").reverse().join("."),
    total: numeric(row[measure]), ...Object.fromEntries(platforms.map(key => [key, numeric(row.markets?.[key]?.[measure])])) }));
  const available = chart.some(row => selected.some(key => row[key as keyof typeof row] != null));
  const update = (keys: string[]) => {
    if (!keys.length) setChosen(["total"]);
    else if (keys.includes("total") && keys.length > 1) setChosen(selected.includes("total") ? keys.filter(key => key !== "total") : ["total"]);
    else setChosen(keys);
  };
  return <Card title="Динамика заказов" extra={<Segmented aria-label="Единица динамики" value={measure} onChange={setMeasure}
    options={[{ label: "Единицы", value: "order_units" }, { label: "Рубли", value: "order_amount" }]} />}>
    <div className="marketplace-chart-controls"><Select mode="multiple" aria-label="Площадки на графике заказов" value={selected}
      onChange={update} options={[{ label: totalTitle, value: "total" }, ...platforms.map(value => ({ value, label: marketNames[value] }))]} /></div>
    {available ? <ResponsiveContainer width="100%" height={280}>
      <LineChart data={chart} margin={{ top: 12, right: 18 }}>
        <CartesianGrid stroke="#ebebeb" vertical={false} /><XAxis dataKey="day" tickFormatter={value => String(value).slice(0, 5)} />
        <YAxis width={92} tickFormatter={value => axis(value, measure)} />
        <Tooltip formatter={(value, name) => [metricText(value as number, measure), String(name)]} />
        <Legend />
        {selected.map(key => <Line key={key} dataKey={key} name={key === "total" ? totalTitle : marketNames[key]}
          type="linear" stroke={colors[key]} strokeWidth={2} connectNulls={false} isAnimationActive={false} />)}
      </LineChart>
    </ResponsiveContainer> : <Empty description="Нет подтвержденных данных за выбранный период" />}
  </Card>;
}

function Comparison({ data }: { data: OverviewSnapshot }) {
  const [view, setView] = useState<keyof typeof views>("orders");
  // The server also supplies a combined Lamoda row for the order timeline.
  const main = ["wb", "ozon", "yandex", "lamoda-fbo", "lamoda-fbs"].flatMap(key =>
    data.markets?.filter(row => row.market === key) ?? []);
  const shown = views[view] as Metric[];
  const totals: MarketRow = { market: "total", title: "Итого", current: data.current ?? {}, previous: data.previous ?? {}, changes: data.changes, comparison_details: data.comparison_details };
  const columns: TableColumnsType<MarketRow> = [{ title: "Площадка", dataIndex: "title", fixed: "left", width: 170, sorter: (a, b) => a.title.localeCompare(b.title, "ru") },
    ...shown.map(metric => ({ title: definitions[metric].title, children: [
      { title: "Текущий период", width: 140, align: "right" as const, sorter: (a: MarketRow, b: MarketRow) => compare(a.current[metric], b.current[metric]), render: (_: unknown, row: MarketRow) => <MetricValue values={row.current} metric={metric} /> },
      { title: "Предыдущий период", width: 140, align: "right" as const, sorter: (a: MarketRow, b: MarketRow) => compare(a.previous[metric], b.previous[metric]), render: (_: unknown, row: MarketRow) => <MetricValue values={row.previous} metric={metric} /> },
      { title: "Изменение", width: 110, align: "right" as const, sorter: (a: MarketRow, b: MarketRow) => compare(a.changes?.[metric] ?? a.comparison_details?.[metric]?.absolute, b.changes?.[metric] ?? b.comparison_details?.[metric]?.absolute), render: (_: unknown, row: MarketRow) => <Change metric={metric} detail={row.comparison_details?.[metric]} value={row.changes?.[metric]} /> },
    ] }))];
  return <Card title="Сравнение площадок" extra={<Segmented aria-label="Представление сравнения площадок" value={view} onChange={setView}
    options={[{ label: "Заказы", value: "orders" }, { label: "Продажи", value: "sales" }, { label: "Экономика", value: "economy" }]} />}>
    <Table rowKey="market" size="small" pagination={false} scroll={{ x: 170 + 390 * shown.length }} dataSource={main} columns={columns}
      summary={() => <Table.Summary.Row><Table.Summary.Cell index={0}><strong>Итого</strong></Table.Summary.Cell>
        {shown.flatMap((metric, i) => [<Table.Summary.Cell key={metric + "current"} index={i * 3 + 1} align="right"><strong><MetricValue values={totals.current} metric={metric} /></strong></Table.Summary.Cell>,
          <Table.Summary.Cell key={metric + "previous"} index={i * 3 + 2} align="right"><strong><MetricValue values={totals.previous} metric={metric} /></strong></Table.Summary.Cell>,
          <Table.Summary.Cell key={metric + "change"} index={i * 3 + 3} align="right"><Change metric={metric} detail={totals.comparison_details?.[metric]} value={totals.changes?.[metric]} /></Table.Summary.Cell>])}
      </Table.Summary.Row>} />
    <ComparisonChart main={main} />
  </Card>;
}

export function ComparisonChart({ main, options = metrics, initial = "order_amount" }: {
  main: MarketRow[]; options?: Metric[]; initial?: Metric;
}) {
  const [measure, setMeasure] = useState<Metric>(initial);
  const [chartWidth, setChartWidth] = useState(0);
  const available = options.filter(key => main.some(row => row.current[key] != null || row.previous[key] != null));
  const chosen = available.includes(measure) ? measure : available[0];
  const chart = chosen ? main.map(row => ({ name: row.title, previous: numeric(row.previous[chosen]), current: numeric(row.current[chosen]) })) : [];
  const narrow = chartWidth > 0 && main.length > 1 && chartWidth < 110 + main.length * 100;
  return <>
    <div className="marketplace-chart-controls"><Select aria-label="Показатель графика сравнения площадок" value={chosen} onChange={setMeasure}
      placeholder="Нет подтвержденных показателей" options={options.map(value => ({ value, label: definitions[value].title, disabled: !available.includes(value) }))} /></div>
    {chosen ? <ResponsiveContainer width="100%" height={narrow ? 342 : 270} onResize={width => setChartWidth(width)}>
      <BarChart data={chart} margin={{ top: 12, right: 18 }}><CartesianGrid stroke="#ebebeb" vertical={false} />
        <XAxis dataKey="name" interval={0} angle={narrow ? -58 : 0} height={narrow ? 102 : 30}
          textAnchor={narrow ? "end" : "middle"} />
        <YAxis width={92} tickFormatter={value => axis(value, chosen)} />
        <Tooltip formatter={(value, name) => [metricText(value as number, chosen), String(name)]} /><Legend />
        <Bar dataKey="previous" name="Предыдущий период" fill="#aea79e" isAnimationActive={false} />
        <Bar dataKey="current" name="Текущий период" fill="#315e78" isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer> : <Empty description="Нет подтвержденных показателей для сравнения" />}
  </>;
}

function CategoryCell({ values }: { values?: Values }) {
  return <div className="marketplace-category-cell"><div><MetricValue values={values} metric="order_units" /></div>
    <div className="muted"><MetricValue values={values} metric="order_amount" /></div></div>;
}

function Categories({ data, platforms }: { data: OverviewSnapshot; platforms: string[] }) {
  const [measure, setMeasure] = useState<Metric>("net_sales");
  const [market, setMarket] = useState("total");
  const selected = platforms.includes(market) ? market : "total";
  const rows = data.categories ?? [];
  const orders = rows.filter(row => row.has_orders).sort((a, b) => compare(b.order_units, a.order_units));
  const get = (row: Category) => selected === "total" ? row : row.markets[selected];
  const top = rows.map(row => ({ category: row.category, value: numeric(get(row)?.[measure]) }))
    .filter(row => row.value !== null).sort((a, b) => compare(b.value, a.value)).slice(0, 10);
  const columns: TableColumnsType<Category> = [
    { title: "Категория", dataIndex: "category", fixed: "left", width: 190, sorter: (a, b) => a.category.localeCompare(b.category, "ru") },
    { title: "Всего, шт.", align: "right", width: 115, sorter: (a, b) => compare(a.order_units, b.order_units), render: (_, row) => <MetricValue values={row} metric="order_units" /> },
    { title: "Общая сумма заказов", align: "right", width: 150, sorter: (a, b) => compare(a.order_amount, b.order_amount), render: (_, row) => <MetricValue values={row} metric="order_amount" /> },
    ...platformKeys.map(key => ({ title: marketNames[key], align: "right" as const, width: 145,
      sorter: (a: Category, b: Category) => compare(a.markets[key]?.order_amount, b.markets[key]?.order_amount), render: (_: unknown, row: Category) => <CategoryCell values={row.markets[key]} /> })),
  ];
  return <Card title="Заказы по категориям">
    <Table rowKey="category" size="small" pagination={{ defaultPageSize: 20, showSizeChanger: true, pageSizeOptions: [10, 20, 50, 100] }}
      scroll={{ x: 1035 }} dataSource={orders} columns={columns}
      summary={() => <Table.Summary.Row><Table.Summary.Cell index={0}><strong>Итого</strong></Table.Summary.Cell>
        <Table.Summary.Cell index={1} align="right"><strong><MetricValue values={data.current} metric="order_units" /></strong></Table.Summary.Cell>
        <Table.Summary.Cell index={2} align="right"><strong><MetricValue values={data.current} metric="order_amount" /></strong></Table.Summary.Cell>
        {platformKeys.map((key, index) => <Table.Summary.Cell key={key} index={index + 3} align="right"><strong><CategoryCell values={data.markets?.find(row => row.market === key)?.current} /></strong></Table.Summary.Cell>)}
      </Table.Summary.Row>} />
    <h3 className="marketplace-chart-title">Топ-10 категорий по продажам</h3>
    <div className="marketplace-chart-controls">
      <Select aria-label="Показатель топ-10 категорий" value={measure} onChange={setMeasure} options={categoryMetrics.map(value => ({ value,
        label: definitions[value].unit === "₽" ? `${definitions[value].title}, ₽` : definitions[value].title }))} />
      <Select aria-label="Площадки топ-10 категорий" value={selected} onChange={setMarket} options={[{ value: "total", label: platforms.length < 4 ? "Выбранные площадки суммарно" : "Все площадки суммарно" }, ...platforms.map(value => ({ value, label: marketNames[value] }))]} />
    </div>
    {top.length ? <ResponsiveContainer width="100%" height={Math.max(220, 42 * top.length + 30)}>
      <BarChart layout="vertical" data={top} margin={{ top: 5, right: 25, bottom: 5 }}><CartesianGrid stroke="#ebebeb" horizontal={false} />
        <XAxis type="number" tickFormatter={value => axis(value, measure)} /><YAxis type="category" dataKey="category" width={175} interval={0} />
        <Tooltip formatter={value => [metricText(value as number, measure), definitions[measure].title]} />
        <Bar dataKey="value" fill={selected === "total" ? "#315e78" : colors[selected]} isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer> : <Empty description="Нет подтвержденных данных по выбранному показателю" />}
  </Card>;
}

export function DeferredBlock({ children }: { children: ReactNode }) {
  const host = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (visible || !host.current) return;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) setVisible(true);
    }, { rootMargin: "240px" });
    observer.observe(host.current);
    return () => observer.disconnect();
  }, [visible]);
  return visible ? children : <div ref={host} style={{ minHeight: 300 }} aria-hidden />;
}

export const Overview = memo(function Overview({ data, product = false }: { data: OverviewSnapshot; product?: boolean }) {
  if (!data.current) return <Empty description="Аналитические данные пока отсутствуют" />;
  const platforms = orderPlatforms(data.markets ?? []);
  return <Space orientation="vertical" className="marketplace-analytics-stack" size="middle">
    <KpiCards data={data} product={product} />
    <DeferredBlock><OrdersChart data={data} platforms={platforms} /></DeferredBlock>
    <DeferredBlock><Comparison data={data} /></DeferredBlock>
    {(!product || (data.categories?.length ?? 0) > 1) && <DeferredBlock><Categories data={data} platforms={platforms} /></DeferredBlock>}
    <DeferredBlock><OverviewQuality data={data} product={product} /></DeferredBlock>
  </Space>;
});

export function ProductOverview({ data }: { data: OverviewSnapshot }) {
  return <div className="marketplace-product"><Overview data={data} product /></div>;
}
