import { useJournal, runTime } from "./Journal";
import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Empty,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tabs,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { api, format, type Job } from "../api";
import { masterDataTitle } from "../config/modules";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { PageHeader } from "../app/PageHeader";
import {
  dateValue,
  detailRows,
  exactNumber,
  issueUsage,
  logical,
  propertyType,
  propertyValue,
  userText,
  valueText,
  type Row,
} from "./masterDataPresentation";

const prefix = "/api/master-data";
const labels: Record<string, string> = {
  items: "Номенклатура",
  characteristics: "Характеристики",
  barcodes: "Штрихкоды",
  packages: "Упаковки",
  properties: "Дополнительные реквизиты",
  costs: "История плановой себестоимости",
  issues: "Проблемы",
  variants: "Варианты номенклатуры",
};
const states: Record<string, string> = {
  queued: "В очереди",
  running: "Выполняется",
  completed: "Готово",
  failed: "Ошибка",
  unavailable: "Источник недоступен",
  unchanged: "Обновление не требуется",
  detected: "Обнаружена новая версия",
  importing: "Импорт выполняется",
  active: "Версия активна",
  review: "Требуется административная проверка",
  rolled_back: "Восстановлена предыдущая версия",
  pending_review: "Требуется проверка",
  verified: "Проверена",
  archived: "Архивирована",
  superseded: "Заменена новой проверкой",
};
const levels: Record<string, string> = {
  critical: "Критическая ошибка",
  local: "Локальная ошибка",
  warning: "Предупреждение",
};
const catalogFilters = [
  ["kind", "Вид номенклатуры"],
  ["collection", "Коллекция"],
  ["brand", "Бренд"],
  ["quality", "Качество"],
] as const;
type CatalogFilter = (typeof catalogFilters)[number][0] | "deleted";
type Page<T> = { items: T[]; total: number; labels?: Record<string, string> };
type Version = {
  id: string;
  export_id: string;
  formed_at: string;
  completed_at: string;
  imported_at: string;
  activated_at?: string;
  bytes: number;
  sqlite_bytes: number;
  status: string;
  summary: {
    counts: Record<string, number>;
    variants: number;
    quarantine: number;
    issues: Record<string, number>;
    timings: Record<string, number>;
  };
  comparison: {
    issues: Record<
      string,
      {
        delta: number;
        previous: number;
        rate: number | null;
        growth_pp: number | null;
        new: boolean;
      }
    >;
  };
};
type Operation = {
  id: string;
  status: Job["status"];
  progress: number;
  message: string;
  created_at: string;
  finished_at?: string;
  error?: { message: string };
  started_at?: string;
  result?: { counts?: Record<string, number>; outcome?: string };
  trigger?: string;
  action?: string;
  version?: Version;
};
type Status = {
  automatic: boolean;
  interval_seconds: number;
  source: string;
  source_status?: string;
  last_check_at?: string;
  next_check_at?: string;
  check_status?: string;
  check_message?: string;
  active?: Version;
  previous?: Version;
  pending_review?: Version;
  protected: string[];
  operation?: Operation;
};
type State<T> = { key: string; refresh: number; result?: T; error?: string };
const date = (v?: string) => (v ? new Date(v).toLocaleString("ru-RU", { timeZone: "Europe/Moscow" }) : "-");
const size = (v?: number) =>
  v == null
    ? "-"
    : (v / 1048576).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) +
      " МиБ";
const count = (v: number) => v.toLocaleString("ru-RU");
function request<T>(path: string, options?: RequestInit) {
  return api<T>(prefix + path, options);
}
function useRead<T>(path: string | null, version = "", poll = 0, refresh = 0) {
  const key = path ? path + version : null;
  const [state, setState] = useState<State<T>>();
  useEffect(() => {
    if (!key || !path) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const result = await request<T>(path!, {
          signal: controller.signal,
        });
        if (!controller.signal.aborted)
          setState({ key: key!, refresh, result });
      } catch (error) {
        if (!controller.signal.aborted)
          setState({ key: key!, refresh, error: (error as Error).message });
      } finally {
        if (poll && !controller.signal.aborted) timer = setTimeout(load, poll);
      }
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [key, path, poll, refresh]);
  return state?.key === key ? state : undefined;
}
function field(
  key: string,
  title: string,
  width: string,
  display: (value: unknown, row: Row) => string = valueText,
): ColumnsType<Row>[number] {
  return { key, title, dataIndex: key, width, render: display };
}
function issueCount(v: Version, severity: string) {
  return count(
    Object.entries(v.summary.issues)
      .filter(([key]) => key.startsWith(severity + ":"))
      .reduce((total, [, value]) => total + value, 0),
  );
}

function VersionInfo({ v }: { v: Version }) {
  const rows = [
    ["Начало выгрузки 1С", date(v.formed_at)],
    ["Окончание выгрузки 1С", date(v.completed_at)],
    ["Импорт", date(v.imported_at)],
    ["Активация", date(v.activated_at)],
    ["Размер JSON", size(v.bytes)],
    ["Размер SQLite", size(v.sqlite_bytes)],
    ["Импорт до активации", format(v.summary.timings.before_activation) + " с"],
    ...Object.entries(v.summary.counts).map(([k, n]) => [
      labels[k] || k,
      count(n),
    ]),
    ["Товарные варианты", count(v.summary.variants)],
    ["Карантин", count(v.summary.quarantine)],
    ...Object.entries(levels).map(([key, title]) => [
      title,
      issueCount(v, key),
    ]),
  ];
  return (
    <Descriptions
      bordered
      size="small"
      column={{ xs: 1, md: 2, xl: 3 }}
      items={rows.map(([label, children]) => ({ key: label, label, children }))}
    />
  );
}
const missingSource = new Set([
  "not_found",
  "missing_file",
  "missing_directory",
]);

function sourceState(status?: string) {
  if (!status) return "еще не проверен";
  if (status === "available") return "файл доступен";
  if (missingSource.has(status)) return "файл не найден";
  return "источник недоступен";
}

function overviewStatus(state: Status) {
  switch (state.check_status) {
    case "importing":
      return "выполняется импорт...";
    case "detected":
      return state.operation?.status === "running"
        ? "выполняется импорт..."
        : "обнаружена новая версия";
    case "failed":
      return "ошибка импорта";
    case "review":
      return "требуется проверка";
    case "rolled_back":
      return "восстановлена предыдущая версия";
    case "unavailable":
      return missingSource.has(state.source_status ?? "")
        ? "файл не найден"
        : "источник недоступен";
  }
  if (state.source_status && state.source_status !== "available")
    return sourceState(state.source_status);
  if (state.check_status === "unchanged") return "обновление не требуется";
  if (
    state.active &&
    state.check_status === "active" &&
    state.source_status === "available"
  )
    return "актуальная версия";
  return state.active
    ? "используется сохраненная версия"
    : "активная версия отсутствует";
}

function checkInterval({ automatic, interval_seconds }: Status) {
  if (!automatic) return "отключена";
  const minutes = interval_seconds / 60;
  if (minutes === 1) return "каждую минуту";
  const plural = new Intl.PluralRules("ru-RU").select(minutes);
  const unit =
    plural === "one" ? "минуту" : plural === "many" ? "минут" : "минуты";
  return "каждые " + format(minutes) + " " + unit;
}

function importDuration(seconds?: number) {
  if (seconds == null) return "-";
  const tenths = Math.round(seconds * 10);
  const minutes = Math.floor(tenths / 600);
  const remaining = format((tenths % 600) / 10) + " с";
  return minutes ? format(minutes) + " мин " + remaining : remaining;
}

function OverviewVersion({ v }: { v: Version }) {
  const { counts, quarantine, timings, variants } = v.summary;
  const rows = [
    [
      ["Начало выгрузки 1С", date(v.formed_at)],
      ["Окончание выгрузки 1С", date(v.completed_at)],
      ["Импорт", date(v.imported_at)],
      ["Время импорта", importDuration(timings.before_activation)],
      ["Размер JSON", size(v.bytes)],
      ["Размер SQLite", size(v.sqlite_bytes)],
      ["Номенклатура", format(counts.items)],
      ["Дополнительные реквизиты", format(counts.properties)],
    ],
    [
      ["Характеристики", format(counts.characteristics)],
      ["Штрихкоды", format(counts.barcodes)],
      ["История плановой себестоимости", format(counts.costs)],
      ["Варианты номенклатуры", count(variants)],
      ["Локальные ошибки", issueCount(v, "local")],
      ["Предупреждения", issueCount(v, "warning")],
      ["Карантин", count(quarantine)],
      ["Критические ошибки", issueCount(v, "critical")],
    ],
  ];
  return (
    <div className="master-overview-tables">
      {rows.map((table, index) => (
        <table
          key={index}
          role="table"
          aria-label={
            index === 0
              ? "Сведения об активной версии"
              : "Состав и качество данных активной версии"
          }
        >
          <tbody role="rowgroup">
            {table.map(([label, value]) => (
              <tr key={label} role="row">
                <th scope="row" role="rowheader">
                  {label}
                </th>
                <td role="cell">{value}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ))}
    </div>
  );
}

function TablePage({
  page,
  onPage,
  data,
  fields,
  section,
  minWidth,
}: {
  page: number;
  onPage: (p: number) => void;
  data?: State<Page<Row>>;
  fields: ColumnsType<Row>;
  section?: string;
  minWidth?: number;
}) {
  return (
    <>
      {data?.error && <Alert type="error" title={userText(data.error)} />}
      <Table<Row>
        className="master-data-table"
        size="small"
        rowKey={(r) => String(r.id)}
        columns={fields}
        tableLayout="fixed"
        scroll={minWidth ? { x: minWidth } : undefined}
        loading={!data}
        dataSource={data?.result?.items || []}
        pagination={{
          current: page,
          pageSize: 25,
          total: data?.result?.total || 0,
          onChange: onPage,
          showSizeChanger: false,
        }}
        expandable={
          section
            ? {
                columnWidth: "5%",
                rowExpandable: (r) => !!r.source,
                expandedRowRender: (r) => (
                  <RecordDetails row={r} section={section} />
                ),
              }
            : undefined
        }
      />
    </>
  );
}

function RecordDetails({ row, section }: { row: Row; section: string }) {
  const items = detailRows(row, section);
  return items.length ? (
    <Descriptions
      className="master-data-record"
      bordered
      size="small"
      column={1}
      items={items}
    />
  ) : (
    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Нет реквизитов" />
  );
}

function issueColumns([
  level,
  problem,
  characteristic,
  barcode,
  usage,
]: readonly string[]) {
  return [
    field(
      "severity",
      "Уровень",
      level,
      (value) => levels[String(value)] || "-",
    ),
    field("message", "Проблема", problem),
    field("characteristic_label", "Характеристика", characteristic),
    {
      ...field("barcode", "Штрихкод", barcode),
      className: "master-table-nowrap",
    },
    field("usage", "Использование", usage, issueUsage),
  ];
}

const childColumns: Record<string, ColumnsType<Row>> = {
  characteristics: [
    field("name", "Характеристика", "62%"),
    field("deleted", "Пометка удаления", "33%", (_, row) =>
      logical((row.source as Row | undefined)?.ПометкаУдаления),
    ),
  ],
  barcodes: [
    { ...field("code", "Штрихкод", "29%"), className: "master-table-nowrap" },
    field("characteristic_label", "Характеристика", "35%"),
    field("package_label", "Упаковка", "31%"),
  ],
  packages: [
    field("name", "Упаковка", "23%"),
    field("numerator", "Числитель", "17%", exactNumber),
    field("denominator", "Знаменатель", "19%", exactNumber),
    field("unit", "Единица измерения", "19%", (_, row) =>
      valueText((row.source as Row | undefined)?.ЕдиницаИзмерения),
    ),
    field("deleted", "Пометка удаления", "17%", (_, row) =>
      logical((row.source as Row | undefined)?.ПометкаУдаления),
    ),
  ],
  properties: [
    field("name", "Свойство", "27%"),
    field("value_type", "Тип", "27%", propertyType),
    {
      ...field("value", "Значение", "41%", (_, row) => propertyValue(row)),
      className: "master-table-multiline",
    },
  ],
  costs: [
    field("period", "Период", "15%", dateValue),
    field("characteristic_label", "Характеристика", "19%"),
    field("quantity", "Количество закупки", "15%", exactNumber),
    field("purchase_cost", "Закупочная цена", "16%", exactNumber),
    field("extra_cost", "Допрасходы", "16%", exactNumber),
    field("full_cost", "Плановая цена", "14%", exactNumber),
  ],
  issues: issueColumns(["20%", "27%", "19%", "15%", "19%"]),
};
const childMinWidths: Record<string, number> = {
  barcodes: 400,
  costs: 720,
  packages: 580,
  properties: 465,
  issues: 710,
};

export function Details({ id, version }: { id: string; version: string }) {
  const [section, setSection] = useState("main");
  const [page, setPage] = useState(1);
  const base = "/items/" + encodeURIComponent(id);
  const detail = useRead<{ item: Row }>(base, version);
  const data = useRead<Page<Row>>(
    section === "main"
      ? null
      : base + "/" + section + "?offset=" + (page - 1) * 25,
    version,
  );
  return (
    <Tabs
      activeKey={section}
      onChange={(k) => {
        setSection(k);
        setPage(1);
      }}
      items={[
        {
          key: "main",
          label: "Реквизиты",
          children: detail?.error ? (
            <Alert type="error" title={userText(detail.error)} />
          ) : detail?.result ? (
            <RecordDetails row={detail.result.item} section="main" />
          ) : (
            <Typography.Text>Загрузка реквизитов…</Typography.Text>
          ),
        },
        ...Object.entries(childColumns).map(([key, fields]) => ({
          key,
          label: labels[key],
          children:
            section === key ? (
              <TablePage
                page={page}
                onPage={setPage}
                data={data}
                section={key === "issues" ? undefined : key}
                minWidth={childMinWidths[key]}
                fields={fields}
              />
            ) : null,
        })),
      ]}
    />
  );
}

const sorts = Object.entries({
  code: "кода",
  article: "артикула",
  name: "наименования",
  brand: "бренда",
  collection: "коллекции",
}).flatMap(([field, label]) => [
  { value: field, label: "По возрастанию " + label },
  { value: field + "-desc", label: "По убыванию " + label },
]);

const masterSelectClassNames = { popup: { root: "master-select-popup" } };

function CatalogTab({
  version,
  open,
}: {
  version: string;
  open: (id: string) => void;
}) {
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<
    Partial<Record<CatalogFilter, string>>
  >({});
  const [sort, setSort] = useState("code-desc");
  const opts = useRead<Record<string, { value: string; label: string }[]>>(
    "/filters",
    version,
  );
  const [key, direction] = sort.split("-");
  const params = new URLSearchParams({
    q,
    sort: key,
    descending: String(direction === "desc"),
    offset: String((page - 1) * 25),
    ...selected,
  });
  const data = useRead<Page<Row>>("/items?" + params, version);
  function filter(field: CatalogFilter, value?: string) {
    setSelected((old) => {
      const next = { ...old };
      if (typeof value === "string") next[field] = value;
      else delete next[field];
      return next;
    });
    setPage(1);
  }
  return (
    <>
      <Space wrap className="master-catalog-filters">
        <Input.Search
          aria-label="Поиск в каталоге"
          placeholder="Код, артикул, наименование или штрихкод"
          allowClear
          className="master-catalog-search"
          onSearch={(value) => {
            setQ(value);
            setPage(1);
          }}
        />
        <Select
          className="master-select master-select-sort"
          classNames={masterSelectClassNames}
          virtual={false}
          value={sort}
          aria-label="Сортировка"
          onChange={(v) => {
            setSort(v);
            setPage(1);
          }}
          options={sorts}
        />
        {catalogFilters.map(([k, label]) => (
          <Select
            key={k}
            placeholder={label}
            aria-label={label}
            allowClear
            showSearch={{ optionFilterProp: "label" }}
            className={`master-select master-select-${k}`}
            classNames={masterSelectClassNames}
            options={(opts?.result?.[k] || []).map(({ value, label }) => ({
              value,
              label: valueText(label),
            }))}
            onChange={(v) => filter(k, v)}
          />
        ))}
        <Select
          className="master-select master-select-deleted"
          classNames={masterSelectClassNames}
          placeholder="Пометка удаления"
          aria-label="Пометка удаления"
          allowClear
          options={[
            { value: "true", label: "Помечены" },
            { value: "false", label: "Не помечены" },
          ]}
          onChange={(v) => filter("deleted", v)}
        />
      </Space>
      {opts?.error && <Alert type="warning" title={userText(opts.error)} />}
      <TablePage
        page={page}
        onPage={setPage}
        data={data}
        minWidth={640}
        fields={[
          {
            title: "Код",
            width: "9%",
            className: "master-table-nowrap",
            render: (_, r) => (
              <Button type="link" onClick={() => open(String(r.id))}>
                {valueText(r.code)}
              </Button>
            ),
          },
          field("article", "Артикул", "18%"),
          field("name", "Наименование", "21%"),
          field("brand_label", "Бренд", "21%"),
          field("collection_label", "Коллекция", "18%"),
          {
            ...field("deletion", "Удаление", "13%", logical),
            className: "master-table-nowrap",
          },
        ]}
      />
    </>
  );
}
function Diagnostics({ v, open }: { v: Version; open: (id: string) => void }) {
  const [page, setPage] = useState(1);
  const [severity, setSeverity] = useState<string>();
  const [code, setCode] = useState<string>();
  const params = new URLSearchParams();
  if (severity) params.set("severity", severity);
  if (code) params.set("code", code);
  params.set("offset", String((page - 1) * 25));
  params.set("limit", "25");
  const data = useRead<Page<Row>>("/issues?" + params, v.id);
  const issueName = (code: string) =>
    data?.result?.labels?.[code] || "Описание недоступно";
  const summary = Object.entries(v.summary.issues).map(([key, n]) => {
    const [level, reason, section] = key.split(":");
    const diff = v.comparison.issues[key];
    return {
      key,
      level,
      reason,
      section,
      n,
      delta: diff?.delta,
      rate: diff?.rate,
      growth: diff?.growth_pp,
    };
  });
  return (
    <>
      <p className="master-quarantine">
        Карантин: {count(v.summary.quarantine)}
      </p>
      <Table
        size="small"
        rowKey="key"
        pagination={false}
        className="master-data-table"
        tableLayout="fixed"
        scroll={{ x: 760, y: 300 }}
        dataSource={summary}
        columns={[
          {
            title: "Уровень",
            width: "18%",
            render: (_, r) => levels[r.level] || "-",
          },
          {
            title: "Проблема",
            width: "23%",
            render: (_, row) => issueName(row.reason),
          },
          {
            title: "Раздел",
            width: "14%",
            render: (_, row) => labels[row.section] || "Другой раздел",
          },
          { title: "Строк", width: "8%", dataIndex: "n" },
          { title: "Доля, %", width: "9%", dataIndex: "rate" },
          { title: "Изменение", width: "13%", dataIndex: "delta" },
          { title: "Изменение доли, п.п.", width: "15%", dataIndex: "growth" },
        ]}
      />
      <Space wrap className="master-diagnostics-filters">
        <Select
          className="master-select master-select-severity"
          classNames={masterSelectClassNames}
          placeholder="Уровень"
          aria-label="Уровень"
          allowClear
          options={Object.entries(levels).map(([value, label]) => ({
            value,
            label,
          }))}
          onChange={(x) => {
            setSeverity(x);
            setPage(1);
          }}
        />
        <Select
          className="master-select master-select-issue"
          classNames={masterSelectClassNames}
          virtual={false}
          placeholder="Тип проблемы"
          aria-label="Тип проблемы"
          allowClear
          options={[...new Set(summary.map((x) => x.reason))].map((value) => ({
            value,
            label: issueName(value),
          }))}
          onChange={(x) => {
            setCode(x);
            setPage(1);
          }}
        />
      </Space>
      <TablePage
        page={page}
        onPage={setPage}
        data={data}
        minWidth={820}
        fields={[
          ...issueColumns(["17%", "20%", "17%", "12%", "15%"]),
          field(
            "section",
            "Раздел",
            "11%",
            (value) => labels[String(value)] || "Другой раздел",
          ),
          {
            title: "Товар",
            width: "8%",
            className: "master-table-nowrap",
            render: (_, r) =>
              r.item && r.item_label && r.item_label !== "Товар не найден" ? (
                <Button type="link" onClick={() => open(String(r.item))}>
                  {valueText(r.item_label)}
                </Button>
              ) : (
                valueText(r.item_label)
              ),
          },
        ]}
      />
    </>
  );
}
function History({
  state,
  serial,
  onApprove,
}: {
  state: Status;
  serial: number;
  onApprove: () => void;
}) {
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<Operation>();
  const [nonce, setNonce] = useState(0);
  const journal = useJournal<Operation>("/api/journals/master", "обновления справочника", () => {
    setSelected(undefined);
    setPage(1);
    setNonce(value => value + 1);
  });
  const data = useRead<Page<Operation>>(
    "/history?offset=" + (page - 1) * 25,
    serial + ":" + nonce,
    4000,
  );
  const message =
    selected?.error?.message ||
    (selected?.status === "completed" &&
    selected.message.trim() === "Справочник номенклатуры обновлен."
      ? undefined
      : selected?.message);
  return (
    <>
      <Card className="wb-history-card" title="История обновления справочника" extra={journal.actions}>
      {state.pending_review && (
        <Button
          className="master-history-approve"
          disabled={!!state.operation}
          onClick={onApprove}
        >
          Активировать после проверки
        </Button>
      )}
      {data?.error && <Alert type="error" title={data.error} />}
      <Table<Operation>
        rowKey="id"
        size="small"
        dataSource={data?.result?.items || []}
        loading={!data}
        className="master-data-table"
        scroll={{ x: 1230 }}
        pagination={{ current: page, pageSize: 25, total: data?.result?.total || 0, onChange: setPage, showSizeChanger: false }}
        columns={[
          { title: "Дата", render: (_, r) => date(r.started_at ?? r.created_at) },
          { title: "Тип запуска", render: (_, r) => r.trigger === "automatic" ? "Автоматический" : r.trigger === "manual" ? "Ручной" : "-" },
          { title: "Длительность", render: (_, r) => runTime(r.started_at, r.finished_at) },
          ...[["items", "Получено"], ["characteristics", "Характеристики"], ["costs", "Себестоимость, записей"]].map(([field, title]) => ({
            title, render: (_: unknown, r: Operation) => {
              const counts = r.result?.counts ?? (r.action === "import" && r.result?.outcome !== "unchanged" ? r.version?.summary?.counts : undefined);
              return counts?.[field] == null ? "-" : count(counts[field]);
            },
          })),
          { title: "Результат", render: (_, r) => r.result?.outcome === "unchanged" ? "Без изменений" :
            r.result?.outcome === "review" ? "Требует проверки" :
            r.status === "completed" && r.action === "rollback" ? "Выполнен возврат" :
            r.status === "completed" && r.action === "approve" ? "Версия активирована" : states[r.status] || "-" },
          {
            title: "Версия",
            render: (_, r) =>
              r.version && r.version.id === state.active?.id
                ? "Активная"
                : r.version && r.version.id === state.previous?.id
                  ? "Предыдущая"
                  : r.version && state.protected.includes(r.version.id)
                    ? "Защищена"
                    : states[r.version?.status || ""] || "-",
          },
          {
            title: "Подробнее",
            render: (_, r) => (
              <Button type="link" onClick={() => setSelected(r)}>
                Открыть
              </Button>
            ),
          },
          journal.column(data?.result?.items || []),
        ]}
      />
      </Card>
      <Modal
        open={!!selected}
        title="Операция справочника номенклатуры"
        footer={null}
        onCancel={() => setSelected(undefined)}
        width={960}
      >
        {selected && (
          <>
            {message && (
              <Typography.Paragraph>{userText(message)}</Typography.Paragraph>
            )}
            {selected.version && <VersionInfo v={selected.version} />}
          </>
        )}
      </Modal>
    </>
  );
}

export default function MasterDataPage() {
  const [tab, setTab] = useState("overview");
  const [item, setItem] = useState<string>();
  const [error, setError] = useState("");
  const [serial, setSerial] = useState(0);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const view = useRead<Status>("/status", "", 4000, serial);
  const state = view?.result;
  async function action(name: "check" | "approve") {
    setError("");
    setBusy(true);
    try {
      const response = await request<{ state: string; message?: string }>(
        "/" + name,
        {
          method: "POST",
          ...(name === "check"
            ? {}
            : {
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ confirmed: true }),
              }),
        },
      );
      if (response.state === "unavailable" || response.state === "failed")
        setError(response.message || "Проверка завершилась ошибкой.");
      setSerial((x) => x + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const retainedVersion =
    state?.active &&
    (state.check_status === "failed" || state.check_status === "unavailable");
  const overview = state && (
    <Space orientation="vertical" style={{ width: "100%" }}>
      <Card>
        <Space orientation="vertical">
          <Typography.Text>
            Статус: <em>{overviewStatus(state)}</em>
          </Typography.Text>
          <Typography.Text>
            Источник:{" "}
            <em>
              {state.source.split(/[/\\]/).at(-1)?.trim()} -{" "}
              {sourceState(state.source_status)}
            </em>
          </Typography.Text>
          <Typography.Text>
            Автопроверка: <em>{checkInterval(state)}</em>
          </Typography.Text>
          <Typography.Text>
            Последняя проверка: <em>{date(state.last_check_at)}</em>
          </Typography.Text>
          <Typography.Text>
            Следующая проверка: <em>{date(state.next_check_at)}</em>
          </Typography.Text>
          <Button
            type="primary"
            loading={busy}
            disabled={!!state.operation || view?.refresh !== serial}
            onClick={() => void action("check")}
          >
            Проверить обновления
          </Button>
        </Space>
      </Card>
      {(state.check_message || retainedVersion) && (
        <Alert
          type={state.check_status === "failed" ? "error" : "warning"}
          title={
            state.check_message
              ? userText(state.check_message)
              : "Не удалось обновить справочник."
          }
          description={
            retainedVersion
              ? "Продолжает использоваться ранее активированная версия."
              : undefined
          }
        />
      )}
      {state.operation && (
        <OperationStatusBar timeZone="Europe/Moscow" job={state.operation} formatMessage={userText} />
      )}
      {state.active ? (
        <OverviewVersion v={state.active} />
      ) : (
        <Empty description="Активная версия отсутствует" />
      )}
    </Space>
  );
  return (
    <Space orientation="vertical" style={{ width: "100%" }}>
      <PageHeader
        title={masterDataTitle}
        description="Номенклатура, характеристики и история плановой себестоимости."
      />
      {view?.error && <Alert type="error" title={userText(view.error)} />}
      {!view && <Typography.Text>Загрузка справочника…</Typography.Text>}
      {error && (
        <Alert
          type="error"
          closable
          onClose={() => setError("")}
          title={userText(error)}
        />
      )}
      {state && (
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            { key: "overview", label: "Обзор", children: overview },
            {
              key: "catalog",
              label: "Каталог",
              children:
                tab === "catalog" &&
                (state.active ? (
                  <CatalogTab version={state.active.id} open={setItem} />
                ) : (
                  <Empty description="Каталог еще не загружен" />
                )),
            },
            {
              key: "diagnostics",
              label: "Диагностика",
              children:
                tab === "diagnostics" &&
                (state.active ? (
                  <Diagnostics v={state.active} open={setItem} />
                ) : (
                  <Empty description="Нет активной версии" />
                )),
            },
            {
              key: "history",
              label: "История",
              children: tab === "history" && (
                <History
                  state={state}
                  serial={serial}
                  onApprove={() => setConfirm(true)}
                />
              ),
            },
          ]}
        />
      )}
      <Modal
        open={!!item}
        onCancel={() => setItem(undefined)}
        footer={null}
        width={1100}
        title="Карточка товара"
      >
        {item && (
          <Details key={item} id={item} version={state?.active?.id || ""} />
        )}
      </Modal>
      <Modal
        open={confirm}
        onCancel={() => setConfirm(false)}
        confirmLoading={busy}
        title="Активировать проверенную версию?"
        okText="Подтвердить"
        cancelText="Отмена"
        onOk={() => {
          void action("approve").finally(() => setConfirm(false));
        }}
      >
        Активная версия переключится для новых чтений. Начатые чтения
        продолжатся на закрепленной версии.
      </Modal>
    </Space>
  );
}
