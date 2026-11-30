import { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Drawer,
  Empty,
  Input,
  Segmented,
  Select,
  Space,
  Spin,
  Table,
  Tabs,
} from "antd";
import type { TableColumnsType, TablePaginationConfig } from "antd";
import { ArrowRightOutlined, DownloadOutlined } from "@ant-design/icons";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, isRunning, type Job } from "../api";
import { PageHeader } from "../app/PageHeader";
import { OpenModuleButton } from "../app/OpenModuleButton";
import { Status } from "../app/Status";
import { agedStockModule, moduleHref, stockKpiRoute } from "../config/modules";

const endpoint = "/api/stock-kpi/delivery-gmroi";
const title = "GMROI поставок и партий";
const description =
  "Результаты сезонных поставок и партий NOS по выгрузкам 1С.";
const route = `#${stockKpiRoute}/delivery_gmroi`;
const kindNames = { seasonal: "Сезонные", nos: "NOS" };
type Kind = keyof typeof kindNames;
type Filter = Kind | "all";
type Format = "xlsx" | "docx";
type Season = {
  id: string;
  season: string;
  calculated: string;
  exported: string;
  base: string;
  rows: number;
  schema: number;
  version: string;
  file: string;
};
type Supplier = { code: string; name: string };
type SourceStatus = {
  status: string;
  message: string;
  issues: { file: string; code: string; message: string }[];
};
type Source = SourceStatus & { items: Season[] };
type Metric = {
  gmroi: number | null;
  margin: number | null;
  sell_through: number | null;
  received: number;
  sold: number;
  revenue: number;
  cost: number;
  profit: number;
  average_inventory: number;
  inventory: number;
  units: number;
};
type Summary = Metric & { deliveries: number; suppliers: number };
type Delivery = Metric & {
  id: number;
  kind: Kind;
  supplier: string;
  supplier_code: string;
  number: string;
  first_receipt: string;
  days: number;
  steps: number;
  first_positive_interval_end: number | null;
  gmroi_90: number | null;
  gmroi_180: number | null;
  gmroi_270: number | null;
};
type Warning = {
  code: string;
  message: string;
  delivery_id: number;
  number: string;
  step: number | null;
};
type Trend = Metric & {
  kind: Kind;
  days: number;
  deliveries: number;
  interval_margin: number | null;
};
type SupplierRow = Supplier & Summary & { kind: Kind; delivery_ids: number[] };
type Dashboard = {
  source: SourceStatus;
  season: Season;
  choices: Supplier[];
  summaries: Partial<Record<Kind, Summary>>;
  total: Summary;
  deliveries: Delivery[];
  suppliers: SupplierRow[];
  dynamics: Trend[];
  warnings: Warning[];
  conclusions: string[];
  method: string[];
  limits: string[];
};
type Point = Metric & {
  step: number;
  days: number;
  point_date: string;
  step_profit: number;
  interval_margin: number | null;
  source: { received: number; revenue: number; cost: number; sold: number };
};
type Detail = Delivery & { points: Point[]; warnings: Warning[] };
type SavedReport = {
  season: Season;
  summaries: Dashboard["summaries"];
  reports: Partial<Record<Format, string>>;
  suppliers: string[];
  kind: Filter;
};

const numeric = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const percentage = new Intl.NumberFormat("ru-RU", {
  style: "percent",
  maximumFractionDigits: 2,
});
const number = (value: number | null | undefined) =>
  value == null ? "-" : numeric.format(value);
const percent = (value: number | null | undefined) =>
  value == null ? "-" : percentage.format(value);
const date = (value: string, time = false) =>
  new Date(value).toLocaleString("ru-RU", {
    dateStyle: "short",
    ...(time ? { timeStyle: "short" } : {}),
  });
const freshness = new Intl.DateTimeFormat("ru-RU", {
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

const metricColumns: [keyof Metric, string][] = [
  ["received", "Поступило, ед."],
  ["sold", "Продано, ед."],
  ["sell_through", "Реализация"],
  ["revenue", "Выручка, тыс. руб."],
  ["cost", "Себестоимость, тыс. руб."],
  ["profit", "Валовая прибыль, тыс. руб."],
  ["margin", "Маржинальность"],
  ["average_inventory", "Средний запас, тыс. руб."],
  ["units", "Остаток, ед."],
  ["inventory", "Остаток, тыс. руб."],
];
const metricFormat = (key: string) =>
  key === "margin" || key === "sell_through" || key === "interval_margin"
    ? percent
    : number;

function metricColumn<T extends object>(
  key: keyof T,
  name: string,
): TableColumnsType<T>[number] {
  return {
    title: name,
    key: String(key),
    width: 135,
    align: "right",
    sorter: (a, b) => Number(a[key] ?? -Infinity) - Number(b[key] ?? -Infinity),
    render: (_, row) => metricFormat(String(key))(row[key] as number | null),
  };
}

export function StockKpiPage() {
  return (
    <>
      <PageHeader title="KPI запаса" department="Коммерческий отдел" />
      <div className="module-grid">
        <Card className="module-card">
          <h3>{title}</h3>
          <p>{description}</p>
          <OpenModuleButton href={route} />
        </Card>
        <Card className="module-card">
          <h3>GMROI коллекций</h3>
          <p>Анализ эффективности товарного запаса сезонных коллекций.</p>
          <OpenModuleButton href={`#${stockKpiRoute}/seasonal_gmroi`} />
        </Card>
        <Card className="module-card">
          <h3>Корпоративный GMROI</h3>
          <p>Динамика эффективности запаса компании за скользящие 12 месяцев.</p>
          <OpenModuleButton href={`#${stockKpiRoute}/corporate_gmroi`} />
        </Card>
        <Card className="module-card">
          <h3>Общий запас в месяцах (TIM)</h3>
          <p>Обеспеченность запасом, динамика TIM и выполнение цели по компании и товарным группам.</p>
          <OpenModuleButton href={`#${stockKpiRoute}/inventory_months`} />
        </Card>
        <Card className="module-card">
          <h3>{agedStockModule.title}</h3>
          <p>{agedStockModule.description}</p>
          <OpenModuleButton href={moduleHref(agedStockModule)} />
        </Card>
      </div>
    </>
  );
}

function SummaryCards({
  summaries,
  total,
}: {
  summaries: Dashboard["summaries"];
  total?: Summary;
}) {
  const kinds = Object.keys(summaries) as Kind[];
  return (
    <div
      className={
        kinds.length > 1
          ? "gmroi-summaries gmroi-summaries-paired"
          : "gmroi-summaries"
      }
    >
      {kinds.map((kind) => {
        const summary = summaries[kind]!;
        return (
          <Card key={kind} title={kindNames[kind]}>
            <Descriptions
              size="small"
              column={{ xs: 1, sm: 2 }}
              items={[
                {
                  key: "gmroi",
                  label: "GMROI",
                  children: <strong>{number(summary.gmroi)}</strong>,
                },
                {
                  key: "deliveries",
                  label: "Поставок",
                  children: number(summary.deliveries),
                },
                {
                  key: "suppliers",
                  label: "Поставщиков",
                  children: number(summary.suppliers),
                },
                ...metricColumns.map(([key, label]) => ({
                  key,
                  label,
                  children: metricFormat(key)(summary[key]),
                })),
              ]}
            />
          </Card>
        );
      })}
      {total && kinds.length > 1 && (
        <Card size="small" className="gmroi-summary-total">
          Агрегированный GMROI поставок - <strong>{number(total.gmroi)}</strong>
        </Card>
      )}
    </div>
  );
}

function DeliveryTable({
  rows,
  onSelect,
  compact = false,
  pagination,
}: {
  rows: Delivery[];
  onSelect: (id: number) => void;
  compact?: boolean;
  pagination?: TablePaginationConfig;
}) {
  const columns: TableColumnsType<Delivery> = [
    { title: "Тип", width: 108, render: (_, row) => kindNames[row.kind] },
    {
      title: "Поставщик",
      dataIndex: "supplier",
      width: 155,
      sorter: (a, b) => a.supplier.localeCompare(b.supplier, "ru"),
    },
    {
      title: "Поставка",
      width: 130,
      render: (_, row) => (
        <Button type="link" onClick={() => onSelect(row.id)}>
          {row.number}
        </Button>
      ),
    },
    {
      title: "Первое поступление",
      width: 150,
      sorter: (a, b) => a.first_receipt.localeCompare(b.first_receipt),
      render: (_, row) => date(row.first_receipt),
    },
    metricColumn("days", "Возраст, дней"),
    metricColumn("steps", "Точек"),
    ...metricColumns.map(([key, name]) => metricColumn<Delivery>(key, name)),
    metricColumn("gmroi_90", "GMROI 90 дней"),
    metricColumn("gmroi_180", "GMROI 180 дней"),
    metricColumn("gmroi_270", "GMROI 270 дней"),
    metricColumn("gmroi", "GMROI на дату"),
  ];
  return (
    <Table
      size="small"
      rowKey="id"
      columns={compact ? [columns[2], columns[3], columns.at(-1)!] : columns}
      dataSource={rows}
      scroll={compact ? undefined : { x: 2600 }}
      pagination={pagination ?? false}
      locale={{ emptyText: "В выборке нет поставок" }}
    />
  );
}

function Chart({
  heading,
  data,
  series,
}: {
  heading: string;
  data: Record<string, number | null>[];
  series: { key: string; name: string; color: string }[];
}) {
  const display = (value: number | null) =>
    heading.endsWith(", %") && value != null
      ? `${number(value)} %`
      : number(value);
  return (
    <Card size="small" title={heading}>
      <div className="gmroi-chart" role="img" aria-label={heading}>
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={data}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} />
            <XAxis
              dataKey="days"
              type="number"
              domain={["dataMin", "dataMax"]}
              unit=" дн."
              allowDecimals={false}
              tickFormatter={number}
            />
            <YAxis width={73} tickFormatter={display} />
            <Tooltip
              formatter={(value) =>
                display(typeof value === "number" ? value : null)
              }
              labelFormatter={(value) =>
                number(typeof value === "number" ? value : null)
              }
            />
            <Legend />
            {series.map(({ key, name, color }) => (
              <Line
                key={key}
                dataKey={key}
                name={name}
                stroke={color}
                dot={{ r: 2 }}
                strokeWidth={2}
                isAnimationActive={false}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </Card>
  );
}

function Dynamics({ rows }: { rows: Trend[] }) {
  if (!rows.length)
    return <Empty description="Нет полных 30-дневных горизонтов" />;
  const data = new Map<number, Record<string, number | null>>();
  for (const row of rows) {
    const values = data.get(row.days) ?? { days: row.days };
    for (const key of [
      "gmroi",
      "margin",
      "interval_margin",
      "profit",
      "average_inventory",
      "deliveries",
    ] as const) {
      values[`${row.kind}_${key}`] =
        key.includes("margin") && row[key] != null ? row[key] * 100 : row[key];
    }
    data.set(row.days, values);
  }
  const chartData = [...data.values()].sort(
    (a, b) => Number(a.days) - Number(b.days),
  );
  return (
    <div className="module-stack">
      <div className="gmroi-charts">
        {(
          [
            ["gmroi", "GMROI"],
            ["margin", "Накопленная маржа, %"],
            ["interval_margin", "Маржа за шаг, %"],
            ["profit", "Валовая прибыль, тыс. руб."],
            ["average_inventory", "Средний запас, тыс. руб."],
            ["deliveries", "Количество поставок"],
          ] as const
        ).map(([key, heading]) => (
          <Chart
            key={key}
            heading={heading}
            data={chartData}
            series={(Object.keys(kindNames) as Kind[])
              .filter((kind) => rows.some((row) => row.kind === kind))
              .map((kind) => ({
                key: `${kind}_${key}`,
                name: kindNames[kind],
                color: kind === "nos" ? "#9e6838" : "#305496",
              }))}
          />
        ))}
      </div>
      <Table<Trend>
        size="small"
        rowKey={(row) => `${row.kind}-${row.days}`}
        dataSource={rows}
        scroll={{ x: 950 }}
        pagination={false}
        columns={[
          { title: "Тип", render: (_, row) => kindNames[row.kind] },
          metricColumn("days", "Дней"),
          metricColumn("deliveries", "Поставок"),
          metricColumn("gmroi", "GMROI"),
          metricColumn("profit", "ВП, тыс. руб."),
          metricColumn("average_inventory", "Средний запас, тыс. руб."),
          metricColumn("margin", "Маржа накопл."),
          metricColumn("interval_margin", "Маржа за шаг"),
        ]}
      />
    </div>
  );
}

function QualityWarnings({
  warnings,
  pagination,
}: {
  warnings: Warning[];
  pagination: TablePaginationConfig;
}) {
  return warnings.length ? (
    <Table<Warning>
      size="small"
      rowKey={(row) => `${row.delivery_id}-${row.step}-${row.code}`}
      dataSource={warnings}
      pagination={pagination}
      columns={[
        { title: "Поставка", dataIndex: "number" },
        { title: "Шаг", dataIndex: "step", render: (value) => value ?? "-" },
        { title: "Предупреждение", dataIndex: "message" },
      ]}
    />
  ) : (
    <p>Предупреждений по выборке нет.</p>
  );
}

function DetailPanel({
  report,
  id,
  close,
  warningPagination,
}: {
  report: Dashboard;
  id: number;
  close: () => void;
  warningPagination: TablePaginationConfig;
}) {
  const [detail, setDetail] = useState<Detail>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    api<Detail>(
      `${endpoint}/seasons/${report.season.id}/deliveries/${id}?version=${report.season.version}`,
      { signal: controller.signal },
    )
      .then((data) => {
        if (!controller.signal.aborted) setDetail(data);
      })
      .catch((err: Error) => {
        if (!controller.signal.aborted) setError(err.message);
      });
    return () => controller.abort();
  }, [report.season.id, report.season.version, id]);
  const points =
    detail?.points.map((p) => ({
      days: p.days,
      gmroi: p.gmroi,
      inventory: p.inventory,
      units: p.units,
      revenue: p.revenue,
      profit: p.profit,
      margin: p.margin == null ? null : p.margin * 100,
    })) ?? [];
  return (
    <Drawer
      open
      onClose={close}
      title={detail ? `Поставка ${detail.number}` : "Поставка"}
      size="large"
    >
      {error ? (
        <Alert type="error" title={error} />
      ) : !detail ? (
        <Spin />
      ) : (
        <Space orientation="vertical" className="gmroi-stack">
          <p>
            {kindNames[detail.kind]} · {detail.supplier} · GMROI{" "}
            {number(detail.gmroi)} · реализация {percent(detail.sell_through)}
          </p>
          {detail.kind === "nos" && (
            <p>
              Первый интервал с положительными продажами, конец на день{" "}
              {number(detail.first_positive_interval_end)}
            </p>
          )}
          <Table<Point>
            rowKey="step"
            size="small"
            dataSource={detail.points}
            scroll={{ x: 1550 }}
            pagination={false}
            columns={[
              metricColumn("step", "Шаг"),
              { title: "Точка", render: (_, row) => date(row.point_date) },
              metricColumn("days", "Дней"),
              {
                title: "Выручка за шаг, тыс. руб.",
                render: (_, row) => number(row.source.revenue),
              },
              {
                title: "Себестоимость за шаг, тыс. руб.",
                render: (_, row) => number(row.source.cost),
              },
              {
                title: "Продано за шаг, ед.",
                render: (_, row) => number(row.source.sold),
              },
              {
                title: "Поступило накопл., ед.",
                render: (_, row) => number(row.source.received),
              },
              metricColumn("step_profit", "Прибыль за шаг, тыс. руб."),
              metricColumn("average_inventory", "Средний запас"),
              metricColumn("inventory", "Остаток, тыс. руб."),
              metricColumn("units", "Остаток, ед."),
              metricColumn("gmroi", "GMROI"),
            ]}
          />
          {(
            [
              ["gmroi", "GMROI"],
              ["inventory", "Остаток, тыс. руб."],
              ["units", "Остаток, ед."],
              ["revenue", "Накопленная выручка, тыс. руб."],
              ["profit", "Накопленная прибыль, тыс. руб."],
              ["margin", "Маржа, %"],
            ] as const
          ).map(([key, heading]) => (
            <Chart
              key={key}
              heading={heading}
              data={points}
              series={[{ key, name: heading, color: "#305496" }]}
            />
          ))}
          <QualityWarnings
            warnings={detail.warnings}
            pagination={warningPagination}
          />
        </Space>
      )}
    </Drawer>
  );
}

function HistoricalRun({ id }: { id: string }) {
  const [job, setJob] = useState<Job>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const data = await api<Job>(`/api/jobs/${encodeURIComponent(id)}`, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (data.module !== "delivery_gmroi")
          throw new Error("Операция GMROI не найдена.");
        setJob(data);
        if (isRunning(data)) timer = setTimeout(load, 1000);
      } catch (err) {
        if (!controller.signal.aborted) setError((err as Error).message);
      }
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [id]);
  const saved = job?.result as SavedReport | undefined;
  return (
    <>
      <PageHeader
        title={title}
        department="KPI запаса"
        description={description}
        action={<Button href={route}>К актуальным данным</Button>}
      />
      {error ? (
        <Alert type="error" title={error} />
      ) : !job ? (
        <Spin />
      ) : (
        <div className="module-stack">
          <Card>
            <Space wrap>
              <Status value={job.status} />
              {job.message}
            </Space>
            {saved && (
              <>
                <p>
                  {saved.season.season} · расчёт {date(saved.season.calculated)}{" "}
                  · выгрузка {date(saved.season.exported, true)}
                </p>
                <p>
                  Тип - {saved.kind === "all" ? "все" : kindNames[saved.kind]}.
                  Поставщики - {saved.suppliers.join(", ") || "все"}.
                </p>
                <Space>
                  {(["xlsx", "docx"] as const).map(
                    (format) =>
                      saved.reports[format] && (
                        <Button
                          key={format}
                          href={`${endpoint}/runs/${encodeURIComponent(id)}/export/${format}`}
                        >
                          Скачать {format === "xlsx" ? "Excel" : "Word"}
                        </Button>
                      ),
                  )}
                </Space>
              </>
            )}
          </Card>
          {saved && <SummaryCards summaries={saved.summaries} />}
        </div>
      )}
    </>
  );
}

export function DeliveryGmroiPage({ jobId }: { jobId: string | null }) {
  return jobId ? <HistoricalRun key={jobId} id={jobId} /> : <LiveDashboard />;
}

function LiveDashboard() {
  const [source, setSource] = useState<Source>();
  const [sourceError, setSourceError] = useState("");
  const [revision, refresh] = useState(0);
  const [season, setSeason] = useState("");
  const [kind, setKind] = useState<Filter>("all");
  const [suppliers, setSuppliers] = useState<string[]>([]);
  const [choices, setChoices] = useState<{
    season: string;
    items: Supplier[];
  }>();
  const [search, setSearch] = useState("");
  const [pageSizes, setPageSizes] = useState({
    deliveries: 20,
    suppliers: 20,
    warnings: 20,
  });
  function paginationFor(table: keyof typeof pageSizes): TablePaginationConfig {
    return {
      pageSize: pageSizes[table],
      showSizeChanger: true,
      pageSizeOptions: [10, 20, 50, 100],
      onShowSizeChange: (_page, pageSize) =>
        setPageSizes((previous) => ({ ...previous, [table]: pageSize })),
    };
  }
  const [detail, setDetail] = useState<number>();
  const [loaded, setLoaded] = useState<{
    key: string;
    data?: Dashboard;
    error?: string;
  }>();
  const [submitting, setSubmitting] = useState<
    Partial<Record<Format, boolean>>
  >({});
  const [submitError, setSubmitError] = useState("");
  const activeDownloads = useRef(new Map<Format, AbortController>());
  useEffect(() => {
    const downloads = activeDownloads.current;
    return () => downloads.forEach((controller) => controller.abort());
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    api<Source>(`${endpoint}/seasons`, { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return;
        setSource(value);
        setSeason((current) =>
          value.items.some((item) => item.id === current)
            ? current
            : (value.items[0]?.id ?? ""),
        );
      })
      .catch((err: Error) => {
        if (!controller.signal.aborted) setSourceError(err.message);
      });
    return () => controller.abort();
  }, [revision]);
  const query = new URLSearchParams({ kind });
  for (const supplier of suppliers) query.append("suppliers", supplier);
  const request =
    season && source?.items.some((item) => item.id === season)
      ? `${endpoint}/seasons/${season}?${query}`
      : "";
  const key = `${revision}:${request}`;
  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    api<Dashboard>(request, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) {
          setLoaded({ key, data });
          setChoices({ season: data.season.id, items: data.choices });
        }
      })
      .catch((err: Error) => {
        if (!controller.signal.aborted) setLoaded({ key, error: err.message });
      });
    return () => controller.abort();
  }, [request, key]);
  const report = loaded?.key === key ? loaded.data : undefined;
  const selectedSource = report?.source ?? source;

  async function submit(format: Format) {
    if (!report || activeDownloads.current.has(format)) return;
    const controller = new AbortController();
    activeDownloads.current.set(format, controller);
    const { signal } = controller;
    setSubmitting((previous) => ({ ...previous, [format]: true }));
    setSubmitError("");
    try {
      const result = await api<{ id: string }>(`${endpoint}/runs`, {
        method: "POST",
        signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          season_id: report.season.id,
          version: report.season.version,
          suppliers,
          kind,
          format,
        }),
      });
      const id = encodeURIComponent(result.id);
      while (!signal.aborted) {
        const job = await api<Job>(`/api/jobs/${id}`, { signal });
        if (signal.aborted) return;
        if (job.status === "completed" && job.result?.reports?.[format]) {
          const link = document.createElement("a");
          link.href = `${endpoint}/runs/${id}/export/${format}`;
          link.download = "";
          document.body.append(link);
          link.click();
          link.remove();
          return;
        }
        if (!isRunning(job)) {
          throw new Error(
            job.error?.message ||
              (job.status === "failed"
                ? job.message
                : "Готовый файл отчёта недоступен."),
          );
        }
        await new Promise<void>((resolve) => window.setTimeout(resolve, 750));
      }
    } catch (err) {
      if (!signal.aborted) setSubmitError((err as Error).message);
    } finally {
      activeDownloads.current.delete(format);
      if (!signal.aborted)
        setSubmitting((previous) => ({ ...previous, [format]: false }));
    }
  }

  const needle = search.trim().toLocaleLowerCase("ru");
  const shown =
    report?.deliveries.filter((row) =>
      [row.number, row.supplier, row.supplier_code].some((value) =>
        value.toLocaleLowerCase("ru").includes(needle),
      ),
    ) ?? [];
  return (
    <div className="gmroi-live module-stack">
      <PageHeader
        title={title}
        department="Коммерческий отдел"
        description={description}
        action={
          <Button
            href={`#${stockKpiRoute}`}
            icon={<ArrowRightOutlined aria-hidden="true" />}
          >
            Вернуться к KPI запаса
          </Button>
        }
      />
      <div className="gmroi-live-body module-stack">
        <Card title="Источник и параметры">
          <div className="gmroi-parameters">
            <div className="gmroi-filters">
              <label>
                <span>Сезон:</span>
                <Select
                  aria-label="Сезон"
                  value={season || undefined}
                  options={source?.items.map((item) => ({
                    value: item.id,
                    label: item.season,
                  }))}
                  onChange={(value) => {
                    setSeason(value);
                    setSuppliers([]);
                    setDetail(undefined);
                    setSearch("");
                  }}
                />
              </label>
              <label>
                <span>Поставщики:</span>
                <Select
                  aria-label="Поставщики"
                  mode="multiple"
                  allowClear
                  value={suppliers}
                  placeholder="Все поставщики"
                  options={
                    choices?.season === season
                      ? choices.items.map((item) => ({
                          value: item.code,
                          label: `${item.name} · ${item.code}`,
                        }))
                      : []
                  }
                  showSearch={{ optionFilterProp: "label" }}
                  onChange={(value) => {
                    setSuppliers(value);
                    setDetail(undefined);
                  }}
                />
              </label>
              <div className="gmroi-filter-row">
                <span id="gmroi-kind-label">Тип поставок:</span>
                <Segmented<Filter>
                  aria-label="Тип поставок"
                  aria-labelledby="gmroi-kind-label"
                  block
                  value={kind}
                  options={[
                    { label: "Все", value: "all" },
                    { label: "Сезонные", value: "seasonal" },
                    { label: "NOS", value: "nos" },
                  ]}
                  onChange={(value) => {
                    setKind(value);
                    setDetail(undefined);
                  }}
                />
              </div>
            </div>
            <div className="gmroi-refresh">
              <Button
                type="primary"
                onClick={() => {
                  setSource(undefined);
                  setSourceError("");
                  setSubmitError("");
                  setDetail(undefined);
                  refresh((value) => value + 1);
                }}
              >
                Обновить данные
              </Button>
              {report && (
                <span>
                  Актуальность данных:{" "}
                  <time dateTime={report.season.exported}>
                    {freshness.format(new Date(report.season.exported))}
                  </time>
                </span>
              )}
            </div>
            <div className="gmroi-downloads">
              {(
                [
                  ["xlsx", "Скачать Excel"],
                  ["docx", "Скачать Word"],
                ] as const
              ).map(([format, label]) => (
                <Button
                  key={format}
                  type="primary"
                  icon={<DownloadOutlined aria-hidden="true" />}
                  disabled={!report || submitting[format]}
                  loading={submitting[format]}
                  onClick={() => void submit(format)}
                >
                  {label}
                </Button>
              ))}
            </div>
          </div>
        </Card>
        {submitError && <Alert showIcon type="error" title={submitError} />}
        {!report &&
          selectedSource?.issues.map((issue, index) => (
            <Alert
              key={`${issue.file}-${index}`}
              type="warning"
              showIcon
              title={issue.file}
              description={issue.message}
            />
          ))}
        {sourceError || (loaded?.key === key && loaded.error) ? (
          <Alert showIcon type="error" title={sourceError || loaded?.error} />
        ) : !source || (request && !report) ? (
          <div
            className="gmroi-loading"
            role="status"
            aria-label="Загрузка аналитики GMROI"
          >
            <Spin />
          </div>
        ) : !report ? (
          <Empty description={source.message} />
        ) : (
          <>
            <SummaryCards summaries={report.summaries} total={report.total} />
            <Card title="Аналитические выводы">
              <ul>
                {report.conclusions.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </Card>
            <Card>
              <Tabs
                items={[
                  {
                    key: "deliveries",
                    label: "Поставки",
                    children: (
                      <Space orientation="vertical" className="gmroi-stack">
                        <Input.Search
                          aria-label="Поиск поставок"
                          placeholder="Поставка, поставщик или код"
                          value={search}
                          allowClear
                          onChange={(event) => setSearch(event.target.value)}
                        />
                        <DeliveryTable
                          rows={shown}
                          onSelect={setDetail}
                          pagination={paginationFor("deliveries")}
                        />
                      </Space>
                    ),
                  },
                  {
                    key: "suppliers",
                    label: "Поставщики",
                    children: (
                      <Table<SupplierRow>
                        size="small"
                        rowKey={(row) => `${row.kind}-${row.code}`}
                        dataSource={report.suppliers}
                        pagination={paginationFor("suppliers")}
                        scroll={{ x: 1100 }}
                        columns={[
                          {
                            title: "Тип",
                            render: (_, row) => kindNames[row.kind],
                          },
                          { title: "Поставщик", dataIndex: "name" },
                          { title: "Код", dataIndex: "code" },
                          metricColumn("deliveries", "Поставок"),
                          metricColumn("profit", "ВП, тыс. руб."),
                          metricColumn(
                            "average_inventory",
                            "Средний запас, тыс. руб.",
                          ),
                          metricColumn("margin", "Маржа"),
                          metricColumn("gmroi", "GMROI"),
                        ]}
                        expandable={{
                          expandedRowRender: (row) => (
                            <DeliveryTable
                              compact
                              rows={report.deliveries.filter((item) =>
                                row.delivery_ids.includes(item.id),
                              )}
                              onSelect={setDetail}
                            />
                          ),
                        }}
                      />
                    ),
                  },
                  {
                    key: "dynamics",
                    label: "Динамика",
                    children: <Dynamics rows={report.dynamics} />,
                  },
                ]}
              />
            </Card>
            {detail != null && (
              <DetailPanel
                key={`${report.season.version}-${detail}`}
                report={report}
                id={detail}
                close={() => setDetail(undefined)}
                warningPagination={paginationFor("warnings")}
              />
            )}
          </>
        )}
      </div>
    </div>
  );
}
