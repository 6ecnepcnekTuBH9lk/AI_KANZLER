import { ArrowRightOutlined, DownloadOutlined } from "@ant-design/icons";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Empty,
  Select,
  Spin,
  Table,
  Tabs,
  type TableColumnsType,
} from "antd";
import { useEffect, useRef, useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, isRunning, type Job } from "../api";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { PageHeader } from "../app/PageHeader";
import { modules, stockKpiRoute } from "../config/modules";

const endpoint = "/api/stock-kpi/seasonal-gmroi";
const { title, description } = modules.find(({ id }) => id === "seasonal_gmroi")!;
const formats = ["xlsx", "docx"] as const;
type Format = (typeof formats)[number];
type Kind = "A" | "S";
type SourceIssue = { file: string; message: string };
type Collection = {
  id: string;
  name: string;
  kind: Kind;
  year: number;
  calculated: string;
  exported: string;
  start: string | null;
  finished: boolean;
  status: string;
  reason: string | null;
  version: string;
};
type Catalog = {
  items: Collection[];
  defaults: string[];
  status: string;
  message: string;
  issues: SourceIssue[];
};
type Sales = {
  units: number;
  revenue: number;
  cost: number;
  profit: number;
  margin: number | null;
};
type Point = Sales & {
  step: number;
  date: string;
  days: number;
  duration: number;
  partial: boolean;
  start: string | null;
  end: string | null;
  inventory: number;
  average_inventory: number;
  inventory_units: number;
  warehouse_units: number;
  warehouse_cost: number;
  consignment_units: number;
  consignment_cost: number;
  gmroi: number | null;
  realization: number | null;
  remaining: number | null;
  interval: Sales;
};
type Channel = Sales & { code: number; name: string; share: number | null };
type Entry = {
  metadata: Collection;
  purchase: { quantity: number; cost: number };
  summary: Partial<Point>;
  points: Point[];
  groups: Record<string, Point[]>;
  channels: { total: Channel[]; steps: Record<string, Channel[]> };
  warnings: string[];
};
type Field =
  | "gmroi"
  | "revenue"
  | "profit"
  | "inventory"
  | "average_inventory"
  | "margin"
  | "realization";
type Compared = {
  days: number;
  values: Record<string, Record<Field, number | null>>;
};
type Analysis = {
  collections: Entry[];
  versions: Record<string, string>;
  comparison: Record<Kind, Compared[]>;
  conclusions: string[];
  method: string[];
  limits: string[];
  warnings: string[];
  source_issues: SourceIssue[];
};

const names: Record<Kind, string> = { A: "Осень-Зима", S: "Весна-Лето" };
const labels: Record<Format, string> = {
  xlsx: "Скачать Excel",
  docx: "Скачать Word",
};
const number = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const integer = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
const percentage = new Intl.NumberFormat("ru-RU", {
  style: "percent",
  maximumFractionDigits: 2,
});
const display = (value: number | null | undefined, format = number) =>
  value == null || !Number.isFinite(value) ? "-" : format.format(value);
const units = (value: number | null | undefined) => display(value, integer);
const money = (value: number | null | undefined) =>
  display(value == null ? null : value / 1_000_000);
const pct = (value: number | null | undefined) => display(value, percentage);
const date = (value?: string | null) =>
  value ? new Date(value).toLocaleDateString("ru-RU") : "-";
const dateTime = (value: string) =>
  new Date(value).toLocaleString("ru-RU", {
    dateStyle: "short",
    timeStyle: "short",
  });
const colors = [
  "#305496",
  "#9e6838",
  "#62774c",
  "#914d68",
  "#007781",
  "#805d1b",
];
const metrics: Record<Field, [string, typeof money]> = {
  gmroi: ["GMROI", display],
  profit: ["Накопленная валовая прибыль, млн руб.", money],
  revenue: ["Накопленная выручка, млн руб.", money],
  inventory: ["Запас, млн руб.", money],
  average_inventory: ["Средний запас, млн руб.", money],
  margin: ["Накопленная маржинальность", pct],
  realization: ["Реализация закупки", pct],
};
const reportUrl = (id: string, format: Format) =>
  `${endpoint}/runs/${encodeURIComponent(id)}/export/${format}`;

function valueColumn<Row>(
  label: string,
  get: (r: Row) => number | null | undefined,
  format = display,
): TableColumnsType<Row>[number] {
  return {
    title: label,
    key: label,
    width: 144,
    align: "right",
    render: (_, row) => format(get(row)),
    sorter: (a, b) =>
      (get(a) ?? -Infinity) === (get(b) ?? -Infinity)
        ? 0
        : (get(a) ?? -Infinity) - (get(b) ?? -Infinity),
  };
}

function Heading() {
  return (
    <PageHeader
      title={title}
      department="KPI запаса"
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
  );
}

function Summary({ entries }: { entries: Entry[] }) {
  const columns: TableColumnsType<Entry> = [
    { title: "Коллекция", render: (_, row) => row.metadata.name, width: 165 },
    {
      title: "Последняя точка",
      render: (_, row) => date(row.summary.date),
      width: 140,
    },
    valueColumn("Закупка, ед.", (r) => r.purchase.quantity, units),
    valueColumn("Закупка, млн руб.", (r) => r.purchase.cost, money),
    valueColumn("Продано, ед.", (r) => r.summary.units, units),
    valueColumn("Выручка, млн руб.", (r) => r.summary.revenue, money),
    valueColumn("Себестоимость, млн руб.", (r) => r.summary.cost, money),
    valueColumn("Прибыль, млн руб.", (r) => r.summary.profit, money),
    valueColumn("GMROI", (r) => r.summary.gmroi),
    valueColumn("Маржинальность", (r) => r.summary.margin, pct),
    valueColumn(
      "Средний запас, млн руб.",
      (r) => r.summary.average_inventory,
      money,
    ),
    valueColumn("Остаток, ед.", (r) => r.summary.inventory_units, units),
    valueColumn("Остаток, млн руб.", (r) => r.summary.inventory, money),
    valueColumn("Реализация закупки", (r) => r.summary.realization, pct),
    valueColumn("Доля остатка", (r) => r.summary.remaining, pct),
  ];
  return (
    <>
      <div
        className={
          entries.length > 1
            ? "gmroi-summaries gmroi-summaries-paired seasonal-summaries"
            : "gmroi-summaries seasonal-summaries"
        }
      >
        {entries.map(({ metadata: m, summary: s }) => (
          <Card key={m.id} title={m.name}>
            <Descriptions
              size="small"
              column={{ xs: 1, sm: 2 }}
              items={[
                ["Сезон", m.finished ? "Завершен" : "Текущий"],
                ["GMROI", <strong>{display(s.gmroi)}</strong>],
                ["Начало расчета", date(m.start)],
                ["Последняя точка", date(s.date)],
                ["Дней от начала", units(s.days)],
                ["Маржинальность", pct(s.margin)],
                ["Валовая прибыль, млн руб.", money(s.profit)],
                ["Средний запас, млн руб.", money(s.average_inventory)],
              ].map(([label, children]) => ({
                key: String(label),
                label,
                children,
              }))}
            />
            {m.reason && <p className="muted">{m.reason}</p>}
          </Card>
        ))}
      </div>
      <Card title="Итоговые показатели" className="results-card">
        <Table
          columns={columns}
          rowKey={(row) => row.metadata.id}
          dataSource={entries}
          pagination={false}
          scroll={{ x: 2020 }}
          size="small"
        />
      </Card>
    </>
  );
}

function Comparison({ data }: { data: Analysis }) {
  const [kind, setKind] = useState<Kind>("A");
  const [field, setField] = useState<Field>("gmroi");
  const [hidden, setHidden] = useState<string[]>([]);
  const available = (["A", "S"] as const).filter((type) =>
    data.collections.some((e) => e.metadata.kind === type),
  );
  const active = available.includes(kind) ? kind : (available[0] ?? "A");
  const entries = data.collections.filter(
    (entry) => entry.metadata.kind === active,
  );
  const series = data.comparison[active];
  const [label, format] = metrics[field];
  const chart = series.map((point) => ({
    days: point.days,
    ...Object.fromEntries(
      entries.map((e) => [
        e.metadata.id,
        point.values[e.metadata.id]?.[field] ?? null,
      ]),
    ),
  }));
  const lines = entries.map(({ metadata: m }) => ({
    ...m,
    color: colors[(m.year + (m.kind === "S" ? 3 : 0)) % colors.length],
    dash: ["", "6 3", "3 2"][Math.floor(m.year / colors.length) % 3],
  }));
  const tableRows = [
    ...series.map((p) => ({
      key: String(p.days),
      label: units(p.days),
      values: Object.fromEntries(
        entries.map((e) => [
          e.metadata.id,
          format(p.values[e.metadata.id]?.[field]),
        ]),
      ),
    })),
    {
      key: "last",
      label: "Итог, фактические дни",
      values: Object.fromEntries(
        entries.map((e) => [
          e.metadata.id,
          e.summary.days == null
            ? "-"
            : `${format(e.summary[field])} / ${units(e.summary.days)} дн.`,
        ]),
      ),
    },
  ];
  return (
    <Card title="Сравнительная динамика" className="results-card">
      <div className="gmroi-stack module-stack">
        <div className="gmroi-refresh">
          <Select
            aria-label="Показатель графика"
            value={field}
            onChange={setField}
            className="seasonal-indicator"
            options={Object.entries(metrics).map(([value, [label]]) => ({
              value,
              label,
            }))}
          />
          {available.length > 1 && (
            <Select
              aria-label="Тип сезона"
              value={active}
              onChange={setKind}
              options={available.map((value) => ({
                value,
                label: names[value],
              }))}
            />
          )}
        </div>
        {chart.length ? (
          <>
            <div
              className="gmroi-chart seasonal-chart"
              role="img"
              aria-label={label}
            >
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={chart} margin={{ left: 8, right: 16 }}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  <XAxis
                    type="number"
                    dataKey="days"
                    unit=" дн."
                    domain={["dataMin", "dataMax"]}
                    ticks={series.map((point) => point.days)}
                    allowDecimals={false}
                  />
                  <YAxis width={78} tickFormatter={(value) => format(value)} />
                  <Tooltip
                    contentStyle={{
                      whiteSpace: "normal",
                      overflowWrap: "anywhere",
                      maxWidth: "min(240px, 65vw)",
                    }}
                    formatter={(value) =>
                      format(typeof value === "number" ? value : null)
                    }
                    labelFormatter={(value) => `${value} дн.`}
                  />
                  {lines.map((line) => (
                    <Line
                      key={line.id}
                      dataKey={line.id}
                      name={line.name}
                      stroke={line.color}
                      strokeDasharray={line.dash}
                      hide={hidden.includes(line.id)}
                      isAnimationActive={false}
                      connectNulls={false}
                      dot={{ r: 3 }}
                    />
                  ))}
                </LineChart>
              </ResponsiveContainer>
            </div>
            <div className="gmroi-refresh" aria-label="Линии коллекций">
              {lines.map((line) => (
                <Button
                  key={line.id}
                  size="small"
                  aria-pressed={!hidden.includes(line.id)}
                  icon={
                    <span
                      className="seasonal-line-color"
                      style={{ backgroundColor: line.color }}
                    />
                  }
                  onClick={() =>
                    setHidden((old) =>
                      old.includes(line.id)
                        ? old.filter((id) => id !== line.id)
                        : [...old, line.id],
                    )
                  }
                >
                  {line.name}
                </Button>
              ))}
            </div>
          </>
        ) : (
          <Empty description="Нет полных расчетных шагов" />
        )}
        <Table
          rowKey="key"
          dataSource={tableRows}
          pagination={false}
          size="small"
          scroll={{ x: 190 + 150 * entries.length }}
          columns={[
            { title: "Дней от начала", dataIndex: "label", width: 190 },
            ...entries.map(({ metadata: m }) => ({
              title: m.name,
              key: m.id,
              width: 150,
              render: (_: unknown, p: (typeof tableRows)[number]) =>
                p.values[m.id],
            })),
          ]}
        />
      </div>
    </Card>
  );
}

const salesColumns = <T extends Sales>(): TableColumnsType<T> => [
  valueColumn("Продано, ед.", (r) => r.units, units),
  valueColumn("Выручка, млн руб.", (r) => r.revenue, money),
  valueColumn("Себестоимость, млн руб.", (r) => r.cost, money),
  valueColumn("Валовая прибыль, млн руб.", (r) => r.profit, money),
  valueColumn("Маржинальность", (r) => r.margin, pct),
];

function Detail({ entries }: { entries: Entry[] }) {
  const [selected, select] = useState("");
  const [steps, setSteps] = useState<Record<string, string>>({});
  const entry = entries.find((e) => e.metadata.id === selected) ?? entries[0];
  const groupRows = Object.entries(entry.groups).flatMap(([group, points]) =>
    points.map((p) => ({ ...p, group, key: `${group}:${p.step}` })),
  );
  const channelStep = steps[entry.metadata.id] ?? "all";
  const channels =
    channelStep === "all"
      ? entry.channels.total
      : (entry.channels.steps[channelStep] ?? []);
  const stepColumns: TableColumnsType<Point> = [
    {
      title: "Шаг",
      width: 110,
      render: (_, p) => (p.partial ? `${p.step} (неполный)` : p.step),
    },
    { title: "Начало", width: 124, render: (_, p) => date(p.start) },
    { title: "Конец", width: 124, render: (_, p) => date(p.end) },
    { title: "Дата точки", width: 124, render: (_, p) => date(p.date) },
    valueColumn("Дней от начала", (p) => p.days, units),
    valueColumn("Длительность", (p) => p.duration, units),
    valueColumn("Запас, млн руб.", (p) => p.inventory, money),
    valueColumn("Средний запас, млн руб.", (p) => p.average_inventory, money),
    valueColumn("Продано за шаг, ед.", (p) => p.interval.units, units),
    valueColumn("Продано накопл., ед.", (p) => p.units, units),
    ...salesColumns<Point>().slice(1),
    valueColumn("GMROI", (p) => p.gmroi),
    valueColumn("Реализация закупки", (p) => p.realization, pct),
    valueColumn("Доля остатка", (p) => p.remaining, pct),
  ];
  return (
    <Card title="Детализация коллекций" className="results-card">
      <div className="gmroi-stack module-stack">
        <Select
          aria-label="Коллекция для детализации"
          value={entry.metadata.id}
          onChange={select}
          className="seasonal-indicator"
          options={entries.map((e) => ({
            value: e.metadata.id,
            label: e.metadata.name,
          }))}
        />
        <Tabs
          items={[
            {
              key: "steps",
              label: "По шагам",
              children: (
                <Table
                  columns={stepColumns}
                  rowKey="step"
                  dataSource={entry.points}
                  size="small"
                  scroll={{ x: 2480 }}
                  locale={{
                    emptyText: entry.metadata.reason || "Нет расчетных точек",
                  }}
                />
              ),
            },
            {
              key: "groups",
              label: "По товарным группам",
              children: (
                <Table<(typeof groupRows)[number]>
                  rowKey="key"
                  size="small"
                  dataSource={groupRows}
                  scroll={{ x: 1870 }}
                  columns={[
                    {
                      title: "Товарная группа",
                      dataIndex: "group",
                      width: 195,
                    },
                    { title: "Шаг", dataIndex: "step", width: 80 },
                    valueColumn(
                      "На складах, ед.",
                      (p) => p.warehouse_units,
                      units,
                    ),
                    valueColumn(
                      "На складах, млн руб.",
                      (p) => p.warehouse_cost,
                      money,
                    ),
                    valueColumn(
                      "У комиссионеров, ед.",
                      (p) => p.consignment_units,
                      units,
                    ),
                    valueColumn(
                      "У комиссионеров, млн руб.",
                      (p) => p.consignment_cost,
                      money,
                    ),
                    ...salesColumns<(typeof groupRows)[number]>(),
                    valueColumn("GMROI группы", (p) => p.gmroi),
                  ]}
                />
              ),
            },
            {
              key: "channels",
              label: "По каналам",
              children: (
                <div className="module-stack">
                  <Select
                    aria-label="Шаг по каналам"
                    value={channelStep}
                    onChange={(value) =>
                      setSteps((previous) => ({
                        ...previous,
                        [entry.metadata.id]: value,
                      }))
                    }
                    className="seasonal-indicator"
                    options={[
                      { value: "all", label: "Накопленные показатели" },
                      ...entry.points
                        .filter((p) => p.step)
                        .map((p) => ({
                          value: String(p.step),
                          label: `Шаг ${p.step}${p.partial ? " (неполный)" : ""}`,
                        })),
                    ]}
                  />
                  {channels.some((channel) => channel.code === 9) && (
                    <Alert
                      type="warning"
                      showIcon
                      title="Неопределенный канал (9) учтен в итогах."
                    />
                  )}
                  <Table<Channel>
                    dataSource={channels}
                    rowKey="code"
                    size="small"
                    pagination={false}
                    scroll={{ x: 1200 }}
                    columns={[
                      { title: "Канал", dataIndex: "name", width: 190 },
                      ...salesColumns<Channel>(),
                      valueColumn("Доля выручки", (c) => c.share, pct),
                    ]}
                  />
                </div>
              ),
            },
          ]}
        />
      </div>
    </Card>
  );
}

function Results({ data }: { data: Analysis }) {
  const qualityPrefix = "Предупреждения качества источников:";
  const warnings = [
    ...data.warnings,
    ...data.collections.flatMap((e) =>
      e.warnings.map((message) => `${e.metadata.name}: ${message}`),
    ),
  ];
  const conclusions = data.conclusions.filter(
    (line) => !line.startsWith(qualityPrefix),
  );
  return (
    <>
      <Summary entries={data.collections} />
      <Comparison data={data} />
      <Detail entries={data.collections} />
      {(conclusions.length > 0 || warnings.length > 0) && (
        <Card title="Аналитические выводы">
          <ul>
            {conclusions.map((line) => (
              <li key={line}>{line}</li>
            ))}
            {warnings.length > 0 && (
              <li>
                {qualityPrefix}{" "}
                {warnings
                  .map((message) =>
                    /[.!?]$/.test(message) ? message : `${message}.`,
                  )
                  .join(" ")}
              </li>
            )}
          </ul>
        </Card>
      )}
      <Card title="Методика и ограничения">
        <ul>
          {[...data.method, ...data.limits].map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </Card>
    </>
  );
}

function SourceIssues({ issues }: { issues: SourceIssue[] }) {
  return (
    issues.length > 0 && (
      <Alert
        type="warning"
        showIcon
        title="Предупреждения по файлам"
        description={
          <ul>
            {issues.map(({ file, message }) => (
              <li key={`${file}:${message}`}>
                {file}: {message}
              </li>
            ))}
          </ul>
        }
      />
    )
  );
}

function request<T>(route: string, body: unknown, signal: AbortSignal) {
  return api<T>(endpoint + route, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}

function download(href: string) {
  const link = document.createElement("a");
  link.href = href;
  link.download = "";
  document.body.append(link);
  link.click();
  link.remove();
}

function downloadButtons(
  render: (format: Format) => {
    href?: string;
    disabled?: boolean;
    loading?: boolean;
    onClick?: () => void;
  },
) {
  return formats.map((format) => (
    <Button
      key={format}
      type="primary"
      icon={<DownloadOutlined aria-hidden="true" />}
      {...render(format)}
    >
      {labels[format]}
    </Button>
  ));
}

function Loading() {
  return (
    <div
      className="gmroi-loading"
      role="status"
      aria-label="Загрузка аналитики GMROI"
    >
      <Spin />
    </div>
  );
}

function Live() {
  const [revision, refresh] = useState(0);
  const [catalogState, setCatalog] = useState<{
    revision: number;
    value?: Catalog;
    error?: string;
  }>();
  const [selected, setSelected] = useState<string[] | null>(null);
  const [result, setResult] = useState<{
    key: string;
    value?: Analysis;
    error?: string;
  }>();
  const [pending, setPending] = useState<Format[]>([]);
  const [job, setJob] = useState<Job | null>(null);
  const [reportError, setReportError] = useState("");
  const downloads = useRef(new Map<Format, AbortController>());

  useEffect(() => {
    const controller = new AbortController();
    api<Catalog>(endpoint + "/collections", { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) {
          setSelected((old) =>
            old === null
              ? value.items.length
                ? value.defaults
                : null
              : old.filter((id) => value.items.some((item) => item.id === id)),
          );
          setCatalog({ revision, value });
        }
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted)
          setCatalog({ revision, error: error.message });
      });
    return () => controller.abort();
  }, [revision]);

  const catalog = catalogState?.value;
  const currentCatalog = catalogState?.revision === revision;
  const key =
    selected?.length && currentCatalog && catalog
      ? JSON.stringify([revision, [...selected].sort()])
      : "";
  useEffect(() => {
    if (!key) return;
    const controller = new AbortController();
    const [, ids] = JSON.parse(key) as [number, string[]];
    request<Analysis>("/analysis", { ids }, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setResult({ key, value });
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted)
          setResult({ key, error: error.message });
      });
    return () => controller.abort();
  }, [key]);

  useEffect(() => {
    const active = downloads.current;
    return () => {
      active.forEach((controller) => controller.abort());
      active.clear();
    };
  }, []);

  const analysis = key && result?.key === key ? result.value : undefined;
  const error = currentCatalog
    ? catalogState?.error || (result?.key === key ? result?.error : undefined)
    : undefined;
  const selectedMetadata =
    analysis?.collections.map((e) => e.metadata) ??
    catalog?.items.filter((item) => selected?.includes(item.id)) ??
    [];
  const latestExport = selectedMetadata
    .map((item) => item.exported)
    .sort()
    .at(-1);
  const freshness = latestExport ? (
    <span
      title={selectedMetadata
        .map(
          (item) =>
            `${item.name}: срез ${date(item.calculated)}, выгрузка ${dateTime(item.exported)}`,
        )
        .join("\n")}
    >
      Актуальность данных: {dateTime(latestExport)}
    </span>
  ) : null;

  async function submit(format: Format) {
    if (!analysis || downloads.current.has(format)) return;
    if (!downloads.current.size) setJob(null);
    const controller = new AbortController();
    downloads.current.set(format, controller);
    setPending((old) => [...old, format]);
    setReportError("");
    try {
      const { id } = await request<{ id: string }>(
        "/runs",
        {
          ids: Object.keys(analysis.versions),
          versions: analysis.versions,
          format,
        },
        controller.signal,
      );
      while (!controller.signal.aborted) {
        const next = await api<Job>(`/api/jobs/${encodeURIComponent(id)}`, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        setJob(next);
        if (next.status === "completed" && next.result?.reports?.[format]) {
          download(reportUrl(id, format));
          return;
        }
        if (!isRunning(next))
          throw new Error(
            next.error?.message || "Запрошенный отчет недоступен.",
          );
        await new Promise<void>((resolve) => window.setTimeout(resolve, 750));
      }
    } catch (error) {
      if (!controller.signal.aborted) setReportError((error as Error).message);
    } finally {
      downloads.current.delete(format);
      if (!controller.signal.aborted)
        setPending((old) => old.filter((value) => value !== format));
    }
  }

  const loading = !currentCatalog || Boolean(key && key !== result?.key);
  return (
    <div className="gmroi-live module-stack">
      <Heading />
      <div className="gmroi-live-body module-stack">
        <Card title="Источник и параметры">
          <div className="gmroi-parameters seasonal-parameters">
            <div className="gmroi-filters">
              <label>
                <span>Коллекции:</span>
                <Select
                  mode="multiple"
                  aria-label="Коллекции"
                  classNames={{ content: "seasonal-collection-values" }}
                  styles={{
                    content: { flexWrap: "nowrap" },
                    itemRemove: { flexShrink: 0 },
                  }}
                  showSearch={{ optionFilterProp: "label" }}
                  placeholder="Выберите коллекции"
                  value={selected ?? []}
                  onChange={(ids) => {
                    setResult(undefined);
                    setSelected(ids);
                  }}
                  allowClear
                  maxTagCount={1}
                  loading={!currentCatalog}
                  disabled={!catalog?.items.length}
                  options={catalog?.items.map((item) => ({
                    value: item.id,
                    label: item.name,
                  }))}
                />
              </label>
            </div>
            <div className="gmroi-refresh">
              <Button
                type="primary"
                onClick={() => {
                  setReportError("");
                  refresh((old) => old + 1);
                }}
              >
                Обновить данные
              </Button>
              {freshness}
            </div>
            <div className="gmroi-downloads">
              {downloadButtons((format) => ({
                disabled: !analysis || pending.includes(format),
                loading: pending.includes(format),
                onClick: () => void submit(format),
              }))}
            </div>
          </div>
        </Card>
        {(pending.length > 0 || reportError) && (
          <OperationStatusBar
            job={job}
            submitting={!job && pending.length > 0}
            error={reportError}
          />
        )}
        {currentCatalog && (
          <SourceIssues
            issues={analysis?.source_issues ?? catalog?.issues ?? []}
          />
        )}
        {error ? (
          <Alert type="error" showIcon title={error} />
        ) : loading ? (
          <Loading />
        ) : analysis ? (
          <Results data={analysis} />
        ) : (
          <Card>
            <Empty
              description={
                catalog?.items.length
                  ? "Выберите одну или несколько коллекций"
                  : catalog?.message || "Нет доступных коллекций"
              }
            />
          </Card>
        )}
      </div>
    </div>
  );
}

function History({ id }: { id: string }) {
  const [job, setJob] = useState<Job | null>(null);
  const [data, setData] = useState<Analysis>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    async function load() {
      try {
        const safeId = encodeURIComponent(id);
        const item = await api<Job>(`/api/jobs/${safeId}`, { signal });
        if (signal.aborted) return;
        if (item.module !== "seasonal_gmroi")
          throw new Error("Операция GMROI коллекций не найдена.");
        setJob(item);
        if (isRunning(item)) timer = window.setTimeout(load, 1000);
        if (item.status === "completed") {
          const saved = await api<Analysis>(`${endpoint}/runs/${safeId}`, {
            signal,
          });
          if (!signal.aborted) setData(saved);
        }
      } catch (error) {
        if (!signal.aborted) setError((error as Error).message);
      }
    }
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [id]);

  return (
    <div className="gmroi-live module-stack">
      <Heading />
      <div className="gmroi-live-body module-stack">
        {job?.status === "completed" && (
          <Card title="Сохраненная операция">
            <div className="gmroi-downloads">
              {downloadButtons((format) => ({
                href: job.result?.reports?.[format]
                  ? reportUrl(id, format)
                  : undefined,
                disabled: !job.result?.reports?.[format],
              }))}
            </div>
          </Card>
        )}
        <OperationStatusBar job={job} loading={!job} error={error} />
        {data && (
          <>
            <SourceIssues issues={data.source_issues} />
            <Results data={data} />
          </>
        )}
      </div>
    </div>
  );
}

export function SeasonalGmroiPage({ jobId }: { jobId: string | null }) {
  return jobId ? <History id={jobId} key={jobId} /> : <Live />;
}
