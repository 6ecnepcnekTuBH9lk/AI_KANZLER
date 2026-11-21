import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Input,
  Radio,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
} from "antd";
import { DownloadOutlined } from "@ant-design/icons";
import { allRows, api, format, isRunning, type Job } from "../api";
import { ModuleEmptyState, vedEmptyMessage } from "../app/ModuleEmptyState";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { PageHeader } from "../app/PageHeader";
import { VedUploadPanel } from "../app/VedUploadPanel";
import type { modules } from "../config/modules";
import { fileLimit, OrderInvoiceFilePicker } from "./OrderInvoiceFilePicker";
import {
  MatchQuestion,
  WarningsTable,
  type Issue,
  type Prompt,
} from "./OrderInvoiceReview";

const endpoint = "/api/order-invoice-reconciliation/runs";
const groups = ["orders", "invoices"] as const;
const langs = ["ru", "en"] as const;
const metrics = [
  ["order_lines", "Позиций заказа"],
  ["invoice_lines", "Строк инвойсов"],
  ["matched", "Сопоставлено"],
  ["deviations", "С отклонениями"],
  ["unconfirmed_count", "Не подтверждено"],
  ["additional_count", "Дополнительные позиции"],
  ["issues_count", "Проблемы и предупреждения"],
  ["quantity_delta", "Разница по сопоставленным, шт."],
  ["max_delay", "Максимальная задержка, дней"],
];
type Answer = string | string[];
type Answers = Record<string, Answer>;
type Row = Record<string, string | number | null>;
type Source = {
  file: string;
  role: "order" | "invoice";
  sheets: {
    name: string;
    season: string;
    positions: number;
    quantity: number | null;
    hidden: boolean;
    selected: boolean;
  }[];
};
type Result = {
  summary: Record<string, number | null>;
  verdict?: "deviations" | "incomplete" | "match";
  sources: Source[];
  started_at: string;
  decisions: Answers;
  reports?: Record<(typeof langs)[number], string>;
};
type Preview = Result & {
  revision: number;
  ready: boolean;
  prompts: Prompt[];
  questions: Prompt[];
  rows: Row[];
  issues: Issue[];
};
type Run = Omit<Job, "result"> & { result?: Result | Preview };

function sameAnswers(a: Answers, b: Answers) {
  const signature = (values: Answers) =>
    JSON.stringify(
      Object.entries(values)
        .filter(([, value]) => value.length > 0)
        .sort(([first], [second]) => first.localeCompare(second))
        .map(([key, value]) => [
          key,
          Array.isArray(value) ? [...value].sort() : value,
        ]),
    );
  return signature(a) === signature(b);
}

const rowFields = [
  ["article", "Артикул"],
  ["model", "Модель"],
  ["qty_order", "Заказ, шт."],
  ["qty_invoice", "Инвойсы, шт."],
  ["qty_delta", "Разница, шт."],
  ["status_label", "Статус"],
];
const infoFields = [
  ["name", "Наименование"],
  ["color", "Цвет"],
  ["size", "Размер"],
  ["unallocated", "Без привязки, шт."],
  ["qty_pct", "Разница, %"],
  ["price_order", "Цена заказа"],
  ["currency_order", "Валюта заказа"],
  ["price_invoice", "Цена инвойса"],
  ["currency_invoice", "Валюта инвойса"],
  ["price_delta", "Разница цены"],
  ["price_pct", "Разница цены, %"],
  ["ship_order", "Отгрузка по заказу"],
  ["ship_invoice", "Отгрузка по инвойсу"],
  ["ship_delta", "Разница дат отгрузки, дней"],
  ["ready_order", "Готовность по заказу"],
  ["ready_invoice", "Готовность по инвойсу"],
  ["ready_delta", "Разница дат готовности, дней"],
  ["description", "Описание"],
];
const percentages = new Intl.NumberFormat("ru-RU", {
  style: "percent",
  maximumFractionDigits: 2,
});
const displayComparisonText = (value: string) =>
  value.replace(
    "Цена не сопоставима — разные валюты",
    "Цена не сопоставима - разные валюты",
  );

function LinesTable({ rows, preview }: { rows: Row[]; preview: boolean }) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<string>();
  const shown = rows.filter(
    (row) =>
      (!status || row.status_label === status) &&
      [row.article, row.model].some((value) =>
        String(value ?? "")
          .toLowerCase()
          .includes(query.trim().toLowerCase()),
      ),
  );
  return (
    <Card
      title={preview ? "Товарные позиции" : "Сверка по позициям"}
      className="results-card shipment-document-results"
    >
      <Space className="table-tools" wrap>
        <Input.Search
          aria-label="Поиск по артикулу или модели"
          placeholder="Артикул или модель"
          allowClear
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <Select
          className="result-status-filter"
          aria-label="Фильтр по статусу"
          allowClear
          placeholder="Все статусы"
          options={[
            ...new Set(rows.map((row) => String(row.status_label))),
          ].map((value) => ({ value, label: displayComparisonText(value) }))}
          value={status}
          onChange={setStatus}
        />
      </Space>
      <Table<Row>
        size="small"
        scroll={{ x: "max-content" }}
        rowKey="id"
        dataSource={shown}
        pagination={{ defaultPageSize: 20 }}
        columns={rowFields.map(([field, title]) => ({
          title,
          dataIndex: field,
          sorter: (a: Row, b: Row) =>
            field.startsWith("qty_")
              ? Number(a[field] ?? 0) - Number(b[field] ?? 0)
              : String(a[field] ?? "").localeCompare(
                  String(b[field] ?? ""),
                  "ru",
                ),
          render: (value: Row[string], row: Row) =>
            field === "status_label" ? (
              <Tag
                color={
                  row.status === "match"
                    ? "success"
                    : row.status === "multiple" || row.status === "quantity"
                      ? "error"
                      : "warning"
                }
              >
                {displayComparisonText(String(value ?? ""))}
              </Tag>
            ) : field.startsWith("qty_") ? (
              format(value, "quantity")
            ) : (
              value || "—"
            ),
        }))}
        expandable={{
          expandedRowRender: (row) => (
            <dl className="order-invoice-detail">
              {infoFields
                .filter(([key]) => row[key] !== "" && row[key] != null)
                .map(([key, label]) => (
                  <div key={key}>
                    <dt>{label}</dt>
                    <dd>
                      {key.endsWith("_pct")
                        ? percentages.format(Number(row[key]))
                        : key === "description"
                          ? displayComparisonText(String(row[key]))
                          : String(row[key])}
                    </dd>
                  </div>
                ))}
            </dl>
          ),
        }}
      />
    </Card>
  );
}

export function OrderInvoicePage({
  definition,
  jobId,
  onCreated,
}: {
  definition: (typeof modules)[number];
  jobId: string | null;
  onCreated: (id: string) => void;
}) {
  const [files, setFiles] = useState<Record<(typeof groups)[number], File[]>>({
    orders: [],
    invoices: [],
  });
  const [loaded, setLoaded] = useState<Run | null>(null);
  const [answers, setAnswers] = useState<Answers>({});
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [rows, setRows] = useState<Row[]>([]);
  const [issues, setIssues] = useState<Issue[]>([]);
  const current = loaded?.id === jobId ? loaded : null;
  const running = isRunning(current);
  const url = jobId ? `${endpoint}/${encodeURIComponent(jobId)}` : "";
  const result = current?.status === "completed" ? current.result : undefined;
  const preview =
    current?.status === "awaiting_review"
      ? (current.result as Preview)
      : undefined;
  const dirty = Boolean(preview && !sameAnswers(preview.decisions, answers));
  const canStart = groups.every(
    (group) => files[group].length > 0 && files[group].length <= fileLimit,
  );

  useEffect(() => {
    setLoaded(null);
    setError("");
    setRows([]);
    setIssues([]);
    if (!jobId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const job = await api<Run>(`/api/jobs/${encodeURIComponent(jobId!)}`);
        if (!active) return;
        if (job.module !== "order_invoice_reconciliation")
          throw new Error("Операция относится к другому модулю.");
        setLoaded(job);
        if (job.result?.decisions) setAnswers(job.result.decisions);
        if (isRunning(job)) timer = setTimeout(poll, 850);
        if (job.status === "completed") {
          const [data, diagnostics] = await Promise.all([
            allRows<Row>(`${url}/rows`),
            allRows<Issue>(`${url}/issues`),
          ]);
          if (active) {
            setRows(data);
            setIssues(diagnostics);
          }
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

  async function request(action: "start" | "review" | "confirm") {
    if (busy || (action === "start" ? !canStart || running : !preview)) return;
    setError("");
    setBusy(true);
    try {
      if (action === "start") {
        const body = new FormData();
        for (const group of groups)
          for (const file of files[group]) body.append(group, file);
        onCreated(
          (await api<{ id: string }>(endpoint, { method: "POST", body })).id,
        );
      } else if (preview) {
        const response = await api<Preview>(`${url}/${action}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            revision: preview.revision,
            ...(action === "review" ? { answers } : {}),
          }),
        });
        if (action === "confirm") setRefresh((value) => value + 1);
        else {
          setLoaded((job) => (job ? { ...job, result: response } : job));
          setAnswers(response.decisions);
        }
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const activeIssues = preview?.issues ?? issues;
  return (
    <>
      <PageHeader
        title={definition.title}
        department={definition.department}
        description={definition.description}
      />
      <VedUploadPanel
        className="shipment-upload order-invoice-upload"
        description="Загрузите от 1 до 12 xlsx-файлов в каждую группу"
        downloadActions={
          <Space wrap>
            {langs.map((lang) => (
              <Button
                key={lang}
                type="primary"
                icon={<DownloadOutlined aria-hidden="true" />}
                disabled={!result?.reports?.[lang]}
                href={
                  result?.reports?.[lang] ? `${url}/export/${lang}` : undefined
                }
              >
                Скачать {lang.toUpperCase()}
              </Button>
            ))}
          </Space>
        }
      >
        {groups.map((group) => (
          <OrderInvoiceFilePicker
            key={group}
            group={group}
            files={files[group]}
            busy={busy || running}
            onLimit={() =>
              setError("В каждой группе можно выбрать до 12 файлов.")
            }
            edit={(update) =>
              setFiles((previous) => ({
                ...previous,
                [group]: update(previous[group]),
              }))
            }
          />
        ))}
        <div className="order-invoice-check">
          <Button
            type="primary"
            disabled={!canStart || busy || running}
            onClick={() => void request("start")}
          >
            Проверить данные
          </Button>
        </div>
      </VedUploadPanel>
      <OperationStatusBar
        job={current}
        error={error}
        loading={Boolean(jobId && !current)}
        submitting={busy && !current}
        startedAt={current?.result?.started_at}
      />
      {!jobId && !error && !busy && (
        <ModuleEmptyState description={vedEmptyMessage} />
      )}
      {preview && (
        <>
          <Card title="Предварительная проверка" className="results-card">
            <section
              className="order-invoice-preview-summary"
              aria-labelledby="order-invoice-preview-heading"
            >
              <h3 id="order-invoice-preview-heading">Краткая сводка</h3>
              <div className="order-invoice-preview-counts">
                <div>
                  <p>Позиций заказа: {preview.summary.order_lines}</p>
                  <p>Строк инвойсов: {preview.summary.invoice_lines}</p>
                </div>
                <div>
                  <p>Сопоставлено: {preview.summary.matched}</p>
                  <p>Вопросов: {preview.questions.length}</p>
                </div>
              </div>
            </section>
            <section
              className="order-invoice-preview-files"
              aria-labelledby="order-invoice-files-heading"
            >
              <h3 id="order-invoice-files-heading">Загруженные документы</h3>
              {preview.sources.map((file, i) => (
                <details key={i} open={preview.sources.length <= 4}>
                  <summary>{file.file}</summary>
                  <ul>
                    {file.sheets.map((sheet) => (
                      <li key={sheet.name}>
                        {[
                          sheet.name,
                          sheet.season || null,
                          sheet.positions + " поз.",
                          sheet.quantity == null
                            ? null
                            : format(sheet.quantity, "quantity") + " шт.",
                          sheet.hidden ? "скрытый лист" : null,
                          sheet.selected ? "выбран" : "не выбран",
                        ]
                          .filter(Boolean)
                          .join(" - ")}
                      </li>
                    ))}
                  </ul>
                </details>
              ))}
            </section>
            {!preview.questions.length && !preview.ready && (
              <Alert
                showIcon
                type="warning"
                title="Для сверки нужны товарные строки и в заказах, и в инвойсах."
              />
            )}
            {preview.prompts.length > 0 && (
              <h3>
                {preview.questions.length
                  ? "Требуют уточнения"
                  : "Решения по уточнениям"}
              </h3>
            )}
            {preview.prompts.map((prompt) => {
              const { id, title, options, multiple, comparison } = prompt;
              return (
                <fieldset key={id} className="order-invoice-question">
                  <legend>{title}</legend>
                  {comparison ? (
                    <MatchQuestion
                      prompt={prompt}
                      value={answers[id]}
                      disabled={busy}
                      onChange={(value) =>
                        setAnswers({ ...answers, [id]: value })
                      }
                    />
                  ) : multiple ? (
                    <Checkbox.Group
                      className="order-invoice-options"
                      disabled={busy}
                      value={Array.isArray(answers[id]) ? answers[id] : []}
                      options={Object.entries(options).map(
                        ([value, label]) => ({ value, label }),
                      )}
                      onChange={(value) =>
                        setAnswers({ ...answers, [id]: value.map(String) })
                      }
                    />
                  ) : (
                    <Radio.Group
                      className="order-invoice-options"
                      disabled={busy}
                      value={answers[id]}
                      options={Object.entries(options).map(
                        ([value, label]) => ({ value, label }),
                      )}
                      onChange={(event) =>
                        setAnswers({ ...answers, [id]: event.target.value })
                      }
                    />
                  )}
                </fieldset>
              );
            })}
            <Space wrap>
              <Button
                type="primary"
                disabled={!dirty || busy}
                onClick={() => void request("review")}
              >
                Сохранить уточнения
              </Button>
              <Button
                type="primary"
                disabled={!preview.ready || dirty || busy}
                onClick={() => void request("confirm")}
              >
                Сформировать сверку
              </Button>
            </Space>
          </Card>
          <LinesTable key="preview" rows={preview.rows} preview />
        </>
      )}
      {result && (
        <>
          <Card className="results-card" title="Итог сверки">
            <Space wrap>
              {result.verdict && (
                <Tag color={result.verdict === "match" ? "success" : "warning"}>
                  {
                    {
                      match: "Без отклонений",
                      incomplete: "Данные проверены частично",
                      deviations: "Есть отклонения",
                    }[result.verdict]
                  }
                </Tag>
              )}
              {[
                ["order_qty", "В выбранных заказах"],
                ["invoice_qty", "В инвойсах"],
                ["overall_delta", "Отклонение по всем выбранным листам"],
                ["deferred_qty", "Отложено без привязки"],
              ].map(([key, label]) => (
                <span key={key}>
                  {label}:{" "}
                  {result.summary[key] == null
                    ? "Нет данных"
                    : `${format(result.summary[key], "quantity")} шт.`}
                </span>
              ))}
            </Space>
          </Card>
          <div className="kpi-grid shipment-document-kpis">
            {metrics.map(([key, title]) => (
              <Card key={key}>
                <Statistic
                  title={title}
                  value={result.summary[key] ?? "Нет данных"}
                  groupSeparator=" "
                />
              </Card>
            ))}
          </div>
          <LinesTable key="final" rows={rows} preview={false} />
        </>
      )}
      {activeIssues.length > 0 && (
        <Card
          title={
            preview ? "Предупреждения и источники" : "Проблемы сопоставления"
          }
          className="results-card"
        >
          <WarningsTable issues={activeIssues} />
        </Card>
      )}
    </>
  );
}
