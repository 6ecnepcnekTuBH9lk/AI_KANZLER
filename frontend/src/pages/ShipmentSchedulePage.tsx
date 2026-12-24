import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Button,
  Card,
  Checkbox,
  Descriptions,
  Input,
  Radio,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
} from "antd";
import { allRows, api, format, isRunning, type Job } from "../api";
import { displaySeparators } from "../app/displayText";
import { ModuleEmptyState, vedEmptyMessage } from "../app/ModuleEmptyState";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { PageHeader } from "../app/PageHeader";
import { VedFilePicker, VedUploadPanel } from "../app/VedUploadPanel";
import type { modules } from "../config/modules";

const endpoint = "/api/shipment-schedule";
const actionLabels: Record<string, string> = {
  add: "Добавить как новую отгрузку",
  update: "Обновить выбранную строку",
  skip: "Пропустить",
  defer: "Отложить на проверку",
  excluded: "Лист не выбран",
};
type Value = string | number | null;
type Resolution = {
  action: string;
  destination?: string;
  article?: string;
  target?: number;
  fields: string[];
};
type Decisions = {
  selected: string[];
  collections: Record<string, string[]>;
  destination?: string;
  supplier_record?: string;
  answers: Record<string, string>;
  rows: Record<string, Resolution>;
};
const emptyDecisions: Decisions = {
  selected: [],
  collections: {},
  answers: {},
  rows: {},
};

function decisionSignature(decisions: Decisions, destination?: string) {
  const sortedEntries = <T,>(record: Record<string, T>) =>
    Object.keys(record)
      .sort()
      .map((key) => [key, record[key]] as const);
  return JSON.stringify([
    decisions.destination ?? destination ?? null,
    decisions.supplier_record ?? null,
    [...decisions.selected].sort(),
    sortedEntries(decisions.collections)
      .filter(([, collections]) => collections.length > 0)
      .map(([sheet, collections]) => [sheet, [...collections].sort()]),
    sortedEntries(decisions.answers).filter(([, answer]) => answer !== ""),
    sortedEntries(decisions.rows).map(([id, row]) => [
      id,
      row.action,
      row.destination ?? null,
      row.article ?? null,
      row.target ?? null,
      [...row.fields].sort(),
    ]),
  ]);
}
type Candidate = {
  row: number;
  values: Record<string, Value>;
  differences: string[];
  changes: Record<string, { from: Value; to: Value; label: string }>;
};
type TransferRow = {
  id: string;
  article: string;
  sheet: string;
  row: number;
  collection?: string;
  supplier: string;
  included: boolean;
  duplicate: boolean;
  candidates: Candidate[];
  warnings: string[];
  values: Record<string, Value>;
  fields: Record<string, Value>;
  price?: number;
  currency?: string;
  action?: string;
  status?: string;
  schedule_row?: number;
};
type Supplier = {
  id: string;
  supplier: string;
  supplier_name: string;
  manager: string;
  country: string;
};
type Issue = {
  id?: string;
  message: string;
  file?: string;
  sheet?: string;
  row?: number;
  article?: string;
  options?: Record<string, string>;
};
type Preview = {
  master: string;
  supplier?: Supplier;
  supplier_options: Supplier[];
  destinations: string[];
  destination?: string;
  groups: {
    sheet: string;
    header_row: number;
    count: number;
    collections: string[];
    orders: string[];
  }[];
  ignored_sheets: string[];
  rows: TransferRow[];
  issues: Issue[];
  revision: number;
  ready: boolean;
  decisions: Decisions;
};

const fieldNames: Record<string, string> = {
  article: "Артикул",
  collection: "Коллекция",
  supplier: "Поставщик",
  supplier_name: "Наименование поставщика",
  country: "Страна",
  manager: "Менеджер",
  brand: "Бренд",
  name: "Описание",
  color: "Цвет",
  shell: "Состав верха",
  lining: "Подкладка",
  sizes: "Размеры",
  fit: "Посадка",
  quantity: "Количество",
  order_number: "Номер заказа",
  shipment_date: "Дата отгрузки поставщика",
  planned_date: "Плановая дата",
  actual_date: "Фактическая дата",
  etd: "ETD",
};
function label(field: string) {
  return (
    fieldNames[field] ??
    field.replace(/^price_?/, "Цена ").replace(/^amount_?/, "Стоимость ")
  );
}

function PreviewDecisions({
  preview,
  decisions,
  setDecisions,
  disabled,
  files,
}: {
  preview: Preview;
  decisions: Decisions;
  setDecisions: (value: Decisions) => void;
  disabled: boolean;
  files: Job["files"];
}) {
  const setAnswer = (id: string, value: string) =>
    setDecisions({
      ...decisions,
      answers: { ...decisions.answers, [id]: value },
    });
  return (
    <Card title="Предварительная проверка" className="results-card">
      <div className="shipment-summary">
        <Descriptions
          size="small"
          column={1}
          items={[
            {
              key: "master",
              label: "График отгрузок",
              children: files[0]?.name ?? preview.master,
            },
            {
              key: "order",
              label: "Заказ поставщику",
              children: files[1]?.name ?? "-",
            },
            {
              key: "registry",
              label: "Список поставщиков",
              children: files[2]?.name ?? "-",
            },
            {
              key: "supplier",
              label: "Поставщик",
              children: preview.supplier
                ? `${preview.supplier.supplier} - ${preview.supplier.supplier_name} - ${preview.supplier.country} - ${preview.supplier.manager}`
                : "Требуется уточнение",
            },
          ]}
        />
        <Descriptions
          size="small"
          column={1}
          items={[
            {
              key: "rows",
              label: "Найдено позиций в заказе",
              children: preview.rows.length,
            },
            {
              key: "duplicates",
              label: "Потенциальные повторы",
              children: preview.rows.filter(
                (row) => row.included && row.duplicate,
              ).length,
            },
            {
              key: "issues",
              label: "Вопросы и предупреждения",
              children: preview.rows.reduce(
                (count, row) =>
                  count + (row.included ? row.warnings.length : 0),
                preview.issues.length,
              ),
            },
            {
              key: "destination",
              label: "Лист назначения",
              children: preview.destinations.length ? (
                <Radio.Group
                  className="shipment-destinations"
                  aria-label="Лист назначения"
                  disabled={disabled}
                  value={
                    decisions.destination ?? preview.destination ?? undefined
                  }
                  options={preview.destinations}
                  onChange={({ target: { value: destination } }) =>
                    setDecisions({
                      ...decisions,
                      destination,
                      rows:
                        destination ===
                        (preview.decisions.destination ?? preview.destination)
                          ? preview.decisions.rows
                          : {},
                    })
                  }
                />
              ) : (
                "-"
              ),
            },
          ]}
        />
      </div>
      {preview.supplier_options.length > 1 && (
        <Select
          className="shipment-choice"
          aria-label="Запись поставщика"
          placeholder="Выберите запись справочника"
          value={decisions.supplier_record}
          disabled={disabled}
          onChange={(supplier_record) =>
            setDecisions({ ...decisions, supplier_record })
          }
          options={preview.supplier_options.map((item) => ({
            value: item.id,
            label: `${item.supplier_name} - ${item.country} - ${item.manager} - ${item.id}`,
          }))}
        />
      )}
      <h3>Листы заказа</h3>
      <Space orientation="vertical">
        {preview.groups.map((group) => (
          <div key={group.sheet}>
            <Checkbox
              disabled={disabled}
              checked={decisions.selected.includes(group.sheet)}
              onChange={(event) =>
                setDecisions({
                  ...decisions,
                  selected: event.target.checked
                    ? [...decisions.selected, group.sheet]
                    : decisions.selected.filter(
                        (sheet) => sheet !== group.sheet,
                      ),
                })
              }
            >
              {group.sheet} -{" "}
              {group.collections
                .map((value) => value || "Коллекция не определена")
                .join(", ") || "Коллекция не определена"}{" "}
              - {group.count} поз.
              {group.orders.length > 0 &&
                ` - Заказы ${group.orders.join(", ")}`}
            </Checkbox>
            {decisions.selected.includes(group.sheet) &&
              group.collections.length > 1 && (
                <Select
                  className="shipment-choice"
                  mode="multiple"
                  placeholder="Выберите коллекции"
                  aria-label={`Коллекции листа ${group.sheet}`}
                  disabled={disabled}
                  value={decisions.collections[group.sheet] || []}
                  options={group.collections.map((value) => ({
                    value,
                    label: value || "Коллекция не определена",
                  }))}
                  onChange={(value: string[]) =>
                    setDecisions({
                      ...decisions,
                      collections: {
                        ...decisions.collections,
                        [group.sheet]: value,
                      },
                    })
                  }
                />
              )}
          </div>
        ))}
      </Space>
      {preview.ignored_sheets.length > 0 && (
        <p className="muted">
          Листы без товарной таблицы: {preview.ignored_sheets.join(", ")}
        </p>
      )}
      {preview.issues.length > 0 && (
        <>
          <h3>Требуют уточнения</h3>
          <ul className="shipment-issues" role="list">
            {preview.issues.map((issue, index) => (
              <li key={issue.id ?? index}>
                <span aria-hidden="true">•</span>
                <div>
                  {[
                    issue.file,
                    issue.sheet,
                    issue.row,
                    issue.article,
                    displaySeparators(issue.message),
                  ]
                    .filter(Boolean)
                    .join(" - ")}
                  {issue.id &&
                    (issue.options ? (
                      Object.keys(issue.options).length > 0 && (
                        <Select
                          className="shipment-choice"
                          aria-label={displaySeparators(issue.message)}
                          placeholder="Выберите решение"
                          value={decisions.answers[issue.id] || undefined}
                          disabled={disabled}
                          options={Object.entries(issue.options).map(
                            ([value, text]) => ({
                              value,
                              label: text.startsWith(value + " · ") ? value + " - " + text.slice(value.length + 3) : text,
                            }),
                          )}
                          onChange={(value) => setAnswer(issue.id!, value)}
                        />
                      )
                    ) : (
                      <Input
                        className="shipment-choice"
                        aria-label={displaySeparators(issue.message)}
                        value={decisions.answers[issue.id] ?? ""}
                        disabled={disabled}
                        onChange={(event) =>
                          setAnswer(issue.id!, event.target.value)
                        }
                      />
                    ))}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}

function RowDetails({
  row,
  decisions,
  change,
  disabled,
}: {
  row: TransferRow;
  decisions?: Decisions;
  change: (id: string, resolution: Resolution) => void;
  disabled: boolean;
}) {
  const chosen = decisions?.rows[row.id];
  const candidate = row.candidates.find(
    (candidate) => candidate.row === chosen?.target,
  );
  return (
    <div className="shipment-row-details">
      <Descriptions
        size="small"
        column={{ xs: 1, sm: 2 }}
        items={Object.entries(row.values)
          .filter(([, value]) => value !== null && value !== "")
          .map(([field, value]) => ({
            key: field,
            label: label(field),
            children: field.startsWith("price") ? String(value) : format(value),
          }))}
      />
      {row.warnings.map((warning) => (
        <p key={warning} className="muted">
          {displaySeparators(warning)}
        </p>
      ))}
      {row.candidates.map((option) => (
        <details key={option.row}>
          <summary>
            Существующая строка {option.row} -{" "}
            {format(option.values.order_number)} -{" "}
            {format(option.values.shipment_date)} -{" "}
            {format(option.values.quantity)} шт.
          </summary>
          <p>
            {Object.entries(option.values)
              .filter(
                ([field, value]) => field.startsWith("price") && value != null,
              )
              .map(([field, value]) => `${label(field)}: ${value}`)
              .join(" - ")}
          </p>
          {Object.entries(option.changes).map(([key, value]) => (
            <div key={key}>
              {value.label}: {format(value.from)} → {format(value.to)}
            </div>
          ))}
          {option.differences.length > 0 && (
            <p>Различия: {option.differences.join(", ")}</p>
          )}
        </details>
      ))}
      {decisions && row.included && chosen?.action === "update" && (
        <div className="shipment-review-fields">
          <Select
            className="shipment-choice"
            aria-label={`Строка графика для ${row.article}`}
            placeholder="Выберите строку графика"
            disabled={disabled}
            value={chosen.target}
            options={row.candidates.map((option) => ({
              value: option.row,
              label: `Строка ${option.row}`,
            }))}
            onChange={(target) =>
              change(row.id, { ...chosen, target, fields: [] })
            }
          />
          {candidate && (
            <Checkbox.Group
              value={chosen.fields}
              disabled={disabled}
              options={Object.entries(candidate.changes).map(
                ([field, values]) => ({
                  value: field,
                  label: `${values.label}: ${format(values.from)} → ${format(values.to)}`,
                }),
              )}
              onChange={(fields) =>
                change(row.id, { ...chosen, fields: fields.map(String) })
              }
            />
          )}
        </div>
      )}
    </div>
  );
}

function TransferTable({
  rows,
  decisions,
  change,
  disabled,
  actions,
}: {
  rows: TransferRow[];
  decisions?: Decisions;
  change: (id: string, resolution: Resolution) => void;
  disabled: boolean;
  actions?: ReactNode;
}) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<string>();
  const shown = rows.filter(
    (row) =>
      (!filter || (row.status || row.action || "Уточнить") === filter) &&
      [row.article, row.sheet, row.collection, row.supplier].some((value) =>
        value
          ?.toLocaleLowerCase("ru")
          .includes(query.trim().toLocaleLowerCase("ru")),
      ),
  );
  const compare = (a: Value | undefined, b: Value | undefined) =>
    String(a ?? "").localeCompare(String(b ?? ""), "ru");
  const filters = (
    <Space wrap className="table-tools">
      <Input.Search
        aria-label="Поиск по позициям"
        placeholder="Артикул, лист или коллекция"
        value={query}
        allowClear
        onChange={(event) => setQuery(event.target.value)}
      />
      <Select
        aria-label="Фильтр действий"
        placeholder="Все действия"
        className="result-status-filter"
        allowClear
        value={filter}
        onChange={setFilter}
        options={[
          ...new Set(rows.map((row) => row.status || row.action || "Уточнить")),
        ].map((value) => ({ value, label: actionLabels[value] ?? value }))}
      />
    </Space>
  );
  return (
    <Card
      title={decisions ? "Товарные позиции заказа" : "Результаты переноса"}
      className="results-card"
    >
      {actions ? (
        <div className="shipment-table-toolbar">
          {filters}
          <Space wrap className="shipment-table-actions">
            {actions}
          </Space>
        </div>
      ) : (
        filters
      )}
      <Table<TransferRow>
        size="small"
        rowKey="id"
        dataSource={shown}
        scroll={{ x: 1260 }}
        pagination={{ defaultPageSize: 25 }}
        expandable={{
          expandedRowRender: (row) => (
            <RowDetails
              row={row}
              decisions={decisions}
              change={change}
              disabled={disabled}
            />
          ),
          expandedRowClassName: () => "shipment-expanded",
        }}
        columns={[
          {
            title: "Артикул",
            dataIndex: "article",
            width: 150,
            sorter: (a, b) => compare(a.article, b.article),
          },
          {
            title: "Лист и строка заказа",
            dataIndex: "id",
            width: 145,
            sorter: (a, b) => compare(a.sheet, b.sheet) || a.row - b.row,
          },
          {
            title: "Коллекция",
            dataIndex: "collection",
            width: 105,
            sorter: (a, b) => compare(a.collection, b.collection),
          },
          { title: "Поставщик", dataIndex: "supplier", width: 108 },
          {
            title: "Количество",
            width: 103,
            render: (_, row) => format(row.values.quantity, "quantity"),
            sorter: (a, b) =>
              Number(a.values.quantity ?? 0) - Number(b.values.quantity ?? 0),
          },
          {
            title: "Цена",
            width: 100,
            render: (_, row) =>
              row.price == null ? "-" : `${row.price} ${row.currency ?? ""}`,
          },
          {
            title: "Дата отгрузки",
            width: 114,
            render: (_, row) => format(row.values.shipment_date),
            sorter: (a, b) =>
              compare(a.values.shipment_date, b.values.shipment_date),
          },
          {
            title: "Строка графика",
            width: 105,
            render: (_, row) => row.schedule_row ?? "-",
          },
          {
            title: "Действие",
            width: 220,
            render: (_, row) => {
              if (!decisions || !row.included)
                return <Tag>{row.status ?? actionLabels.excluded}</Tag>;
              const choices = row.duplicate
                ? [
                    "add",
                    ...(row.candidates.length ? ["update"] : []),
                    "skip",
                    "defer",
                  ]
                : ["add", "skip", "defer"];
              return (
                <Select
                  className="shipment-choice shipment-row-action"
                  aria-label={`Действие для ${row.article}, ${row.id}`}
                  placeholder="Уточнить"
                  value={
                    decisions.rows[row.id]?.action ||
                    (!row.duplicate ? "add" : undefined)
                  }
                  disabled={disabled}
                  onChange={(action) => change(row.id, { action, fields: [] })}
                  options={choices.map((value) => ({
                    value,
                    label: actionLabels[value],
                  }))}
                />
              );
            },
          },
          {
            title: "Проверка",
            width: 140,
            render: (_, row) =>
              row.duplicate ? (
                "Возможный повтор"
              ) : row.warnings.length ? (
                <Tag>Предупреждения - {row.warnings.length}</Tag>
              ) : (
                "-"
              ),
          },
        ]}
      />
    </Card>
  );
}

export function ShipmentSchedulePage({
  definition,
  jobId,
  onCreated,
}: {
  definition: (typeof modules)[number];
  jobId: string | null;
  onCreated: (id: string) => void;
}) {
  const [files, setFiles] = useState<Record<string, File | null>>({
    schedule: null,
    order: null,
    suppliers: null,
  });
  const [directory, setDirectory] = useState<{ id: string; codes: string[] }>();
  const supplierLoad = useRef(0);
  const [supplier, setSupplier] = useState<string>();
  const [job, setJob] = useState<Job | null>(null);
  const [preview, setPreview] = useState<Preview>();
  const [decisions, setDecisions] = useState<Decisions>(emptyDecisions);
  const [rows, setRows] = useState<TransferRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [loadingDirectory, setLoadingDirectory] = useState(false);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const url = jobId ? `${endpoint}/runs/${encodeURIComponent(jobId)}` : "";
  const current = job?.id === jobId ? job : null;
  const running = isRunning(current);
  const dirty = preview
    ? decisionSignature(decisions, preview.destination) !==
      decisionSignature(preview.decisions, preview.destination)
    : false;

  useEffect(() => {
    setJob(null);
    setPreview(undefined);
    setRows([]);
    setError("");
    if (!jobId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const loaded = await api<Job>(
          `/api/jobs/${encodeURIComponent(jobId!)}`,
        );
        if (!active) return;
        if (loaded.module !== "shipment_schedule")
          throw new Error("Задание относится к другому модулю.");
        setJob(loaded);
        if (isRunning(loaded)) timer = setTimeout(poll, 1000);
        else if (loaded.status === "awaiting_review") {
          const data = await api<Preview>(`${url}/preview`);
          if (active) {
            setPreview(data);
            setDecisions(data.decisions);
          }
        } else if (loaded.status === "completed") {
          const data = await allRows<TransferRow>(`${url}/items`);
          if (active) setRows(data);
        }
      } catch (err) {
        if (active) setError((err as Error).message);
      }
    }
    void poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [jobId, url, refresh]);

  async function setFile(role: string, file: File | null) {
    setFiles((previous) => ({ ...previous, [role]: file }));
    setError("");
    if (role !== "suppliers") return;
    const token = ++supplierLoad.current;
    setSupplier(undefined);
    setDirectory(undefined);
    setLoadingDirectory(Boolean(file));
    if (!file) return;
    const data = new FormData();
    data.append("file", file);
    try {
      const loaded = await api<{ id: string; codes: string[] }>(
        `${endpoint}/suppliers`,
        { method: "POST", body: data },
      );
      if (token === supplierLoad.current) setDirectory(loaded);
    } catch (err) {
      if (token === supplierLoad.current) setError((err as Error).message);
    } finally {
      if (token === supplierLoad.current) setLoadingDirectory(false);
    }
  }

  async function start() {
    if (
      busy ||
      running ||
      !files.schedule ||
      !files.order ||
      !directory ||
      !supplier
    )
      return;
    setBusy(true);
    setError("");
    try {
      const data = new FormData();
      data.append("schedule", files.schedule);
      data.append("order", files.order);
      data.append("suppliers_id", directory.id);
      data.append("supplier", supplier);
      const result = await api<{ id: string }>(`${endpoint}/runs`, {
        method: "POST",
        body: data,
      });
      onCreated(result.id);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function change(id: string, value: Resolution) {
    const row = preview?.rows.find((item) => item.id === id);
    const next = { ...decisions.rows };
    if (
      value.action === "add" &&
      row &&
      !row.duplicate &&
      !preview?.decisions.rows[id]
    ) {
      delete next[id];
    } else {
      next[id] = {
        ...value,
        destination: preview?.destination ?? undefined,
        article: row?.article,
      };
    }
    setDecisions({ ...decisions, rows: next });
  }
  async function save(confirm = false) {
    if (
      !preview ||
      busy ||
      current?.status !== "awaiting_review" ||
      (confirm ? !preview.ready || dirty : !dirty)
    )
      return;
    setBusy(true);
    setError("");
    try {
      if (confirm) {
        await api(`${url}/confirm`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ revision: preview.revision }),
        });
        setRefresh((v) => v + 1);
      } else {
        const data = await api<Preview>(`${url}/review`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ revision: preview.revision, decisions }),
        });
        setPreview(data);
        setDecisions(data.decisions);
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const completed = current?.status === "completed";
  const activePreview =
    current?.status === "awaiting_review" ? preview : undefined;
  return (
    <>
      <PageHeader
        title={definition.title}
        department={definition.department}
        description={definition.description}
      />
      <VedUploadPanel
        className="shipment-upload"
        description="Загрузите три актуальные книги и выберите код поставщика. Проверьте план переноса перед формированием Excel."
        downloadHref={
          completed && current.output_name ? `${url}/export` : undefined
        }
      >
        {Object.entries({
          schedule: "Выбрать график отгрузок",
          order: "Выбрать заказ поставщику",
          suppliers: "Выбрать список поставщиков",
        }).map(([role, title]) => (
          <VedFilePicker
            key={role}
            label={title}
            placeholder="Файл не выбран"
            name={files[role]?.name}
            disabled={busy || running}
            onRemove={() => void setFile(role, null)}
            upload={{
              beforeUpload: (file) => {
                void setFile(role, file);
                return false;
              },
            }}
            actions={
              role === "order" && (
                <div className="shipment-upload-actions">
                  <Select
                    className="shipment-supplier"
                    showSearch
                    aria-label="Код поставщика"
                    placeholder="Код поставщика"
                    value={supplier}
                    disabled={!directory || busy || running}
                    onChange={setSupplier}
                    options={directory?.codes.map((code) => ({
                      value: code,
                      label: code,
                    }))}
                  />
                  <Button
                    type="primary"
                    disabled={
                      !files.schedule ||
                      !files.order ||
                      !supplier ||
                      !directory ||
                      busy ||
                      running
                    }
                    onClick={() => void start()}
                  >
                    Проверить данные
                  </Button>
                </div>
              )
            }
          />
        ))}
      </VedUploadPanel>
      <OperationStatusBar
        job={current}
        error={error}
        submitting={busy || loadingDirectory}
        loading={Boolean(jobId && !current)}
        startedAt={current?.result?.started_at}
      />
      {!jobId && !busy && !error && (
        <ModuleEmptyState description={vedEmptyMessage} />
      )}
      {activePreview && (
        <>
          <PreviewDecisions
            preview={activePreview}
            decisions={decisions}
            setDecisions={setDecisions}
            files={current?.files ?? []}
            disabled={busy}
          />
          <TransferTable
            rows={activePreview.rows}
            decisions={decisions}
            change={change}
            disabled={busy}
            actions={
              <>
                <Button
                  type="primary"
                  disabled={!dirty || busy}
                  onClick={() => void save()}
                >
                  Сохранить уточнения
                </Button>
                <Button
                  type="primary"
                  disabled={!activePreview.ready || dirty || busy}
                  onClick={() => void save(true)}
                >
                  Сформировать график
                </Button>
              </>
            }
          />
        </>
      )}
      {completed && current.result && (
        <>
          <div className="kpi-grid">
            {(
              [
                ["Обработано позиций", current.result.total],
                ["Добавлено", current.result.counts.add],
                ["Обновлено", current.result.counts.update],
                [
                  "Пропущено",
                  (current.result.counts.skip ?? 0) +
                    (current.result.counts.excluded ?? 0),
                ],
                ["Отложено", current.result.counts.defer],
                ["Предупреждения", current.result.warnings],
              ] as const
            ).map(([title, value]) => (
              <Card key={title}>
                <Statistic title={title} value={value ?? 0} />
              </Card>
            ))}
          </div>
          <TransferTable
            key={jobId ?? "completed"}
            rows={rows}
            change={change}
            disabled
          />
        </>
      )}
    </>
  );
}
