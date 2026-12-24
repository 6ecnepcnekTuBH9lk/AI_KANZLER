import { displayMessage } from "../app/displayText";
import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Input,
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
import { VedFilePicker, VedUploadPanel } from "../app/VedUploadPanel";
import type { modules } from "../config/modules";

const endpoint = "/api/shipment-documents/runs";
const inputLabels = {
  items: "Выбрать перечень товара",
  invoice: "Выбрать инвойс",
  packing: "Выбрать упаковочный лист",
};
const roles = Object.keys(inputLabels) as (keyof typeof inputLabels)[];
const languages = ["ru", "en"] as const;
const sections = ["articles", "sizes", "deviations"] as const;
type Section = (typeof sections)[number];
type Row = Record<string, string | number | null>;
type Answer = string | string[];
type Question = {
  id: string;
  file: string;
  sheet: string | null;
  field: string;
  options: Record<string, string>;
  multiple: boolean;
  reason: string;
};
type Summary = {
  verdict: "match" | "mismatch" | "incomplete";
  started_at: string;
  message: string;
  totals: { items: number; invoice: number; packing: number };
  articles: number;
  article_differences: number;
  size_differences: number;
  packing_errors: number;
  size_pairs?: number;
  packing_rows?: number;
  boxes?: number;
  reports: Record<(typeof languages)[number], string>;
};
type CheckJob = Omit<Job, "result"> & {
  result?: Summary | { revision: number; questions: Question[] };
};
const columns = {
  articles: [
    ["article", "Артикул"],
    ["name", "Наименование"],
    ["items", "Перечень товара"],
    ["invoice", "Инвойс"],
    ["packing", "Упаковочный лист"],
    ["invoice_difference", "Разница с инвойсом"],
    ["packing_difference", "Разница с упаковочным листом"],
    ["status_label", "Статус"],
  ],
  sizes: [
    ["article", "Артикул"],
    ["size", "Размер"],
    ["items", "Перечень товара"],
    ["packing", "Упаковочный лист"],
    ["difference", "Разница"],
    ["status_label", "Статус"],
  ],
  deviations: [
    ["type_label", "Тип"],
    ["article", "Артикул"],
    ["size", "Размер"],
    ["source_label", "Документ"],
    ["message", "Описание"],
    ["expected", "Рассчитано"],
    ["actual", "Указано"],
    ["sheet", "Лист"],
    ["row", "Строка"],
    ["box", "Коробка"],
  ],
} as const;
const sectionTitles = {
  articles: "Сверка по артикулам",
  sizes: "Сверка по размерам",
  deviations: "Отклонения",
};
const statusColors: Record<string, string> = {
  match: "success",
  mismatch: "error",
  missing: "warning",
  incomplete: "warning",
};
const quantityFields = new Set([
  "items",
  "invoice",
  "packing",
  "invoice_difference",
  "packing_difference",
  "difference",
  "expected",
  "actual",
]);

function ResultTable({ section, rows }: { section: Section; rows: Row[] }) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<string>();
  const shown = rows.filter(
    (row) =>
      (!status || row.status_label === status) &&
      [row.article, row.name, row.size].some((value) =>
        String(value ?? "")
          .toLocaleLowerCase("ru")
          .includes(query.trim().toLocaleLowerCase("ru")),
      ),
  );
  return (
    <Card
      title={sectionTitles[section]}
      className="results-card shipment-document-results"
    >
      <Space className="table-tools" wrap>
        <Input.Search
          aria-label={`Поиск - ${sectionTitles[section]}`}
          placeholder="Артикул, размер или название"
          allowClear
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        {section !== "deviations" && (
          <Select
            className="result-status-filter"
            aria-label={`Фильтр - ${sectionTitles[section]}`}
            placeholder="Все статусы"
            value={status}
            onChange={setStatus}
            allowClear
            options={[
              ...new Set(rows.map((row) => String(row.status_label))),
            ].map((value) => ({ value, label: value }))}
          />
        )}
      </Space>
      <Table
        size="small"
        scroll={{ x: "max-content" }}
        rowKey="_key"
        dataSource={shown}
        pagination={{ defaultPageSize: 20 }}
        columns={columns[section].map(([field, title]) => ({
          title,
          dataIndex: field,
          key: field,
          sorter: (a: Row, b: Row) =>
            quantityFields.has(field)
              ? Number(a[field] ?? 0) - Number(b[field] ?? 0)
              : String(a[field] ?? "").localeCompare(
                  String(b[field] ?? ""),
                  "ru",
                  { numeric: true },
                ),
          render: (value: Row[string], row: Row) =>
            field === "status_label" ? (
              <Tag color={statusColors[String(row.status)]}>{value}</Tag>
            ) : quantityFields.has(field) ? (
              format(value, "quantity")
            ) : (
              value || "-"
            ),
        }))}
      />
    </Card>
  );
}

export function ShipmentDocumentsPage({
  definition,
  jobId,
  onCreated,
}: {
  definition: (typeof modules)[number];
  jobId: string | null;
  onCreated: (id: string) => void;
}) {
  const [files, setFiles] =
    useState<Partial<Record<(typeof roles)[number], File>>>();
  const [job, setJob] = useState<CheckJob | null>(null);
  const [results, setResults] = useState<Record<Section, Row[]>>();
  const [answers, setAnswers] = useState<Record<string, Answer>>({});
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const current = job?.id === jobId ? job : null;
  const url = jobId ? `${endpoint}/${encodeURIComponent(jobId)}` : "";
  const running = isRunning(current);

  useEffect(() => {
    setError("");
    setJob(null);
    setResults(undefined);
    setAnswers({});
    if (!jobId) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const next = await api<CheckJob>(
          `/api/jobs/${encodeURIComponent(jobId!)}`,
        );
        if (!alive) return;
        if (next.module !== "shipment_documents")
          throw new Error("Операция относится к другому модулю.");
        setJob(next);
        if (isRunning(next)) timer = setTimeout(load, 850);
        if (next.status === "completed") {
          const [articles, sizes, deviations] = await Promise.all(
            sections.map(async (section) =>
              (await allRows<Row>(`${url}/${section}`)).map((row, index) => ({
                ...row,
                _key: index,
              })),
            ),
          );
          if (alive) setResults({ articles, sizes, deviations });
        }
      } catch (err) {
        if (alive) setError((err as Error).message);
      }
    }
    void load();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [jobId, url, refresh]);

  const summary =
    current?.status === "completed" &&
    current.result &&
    "verdict" in current.result
      ? current.result
      : undefined;
  const review =
    current?.status === "awaiting_review" &&
    current.result &&
    "questions" in current.result
      ? current.result
      : undefined;
  const ready = roles.every((role) => files?.[role]);

  async function start() {
    if (!ready || busy || running) return;
    setError("");
    setBusy(true);
    try {
      const data = new FormData();
      for (const role of roles) data.append(role, files![role]!);
      const next = await api<{ id: string }>(endpoint, {
        method: "POST",
        body: data,
      });
      onCreated(next.id);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function clarify() {
    if (!review || busy) return;
    setError("");
    setBusy(true);
    try {
      await api(`${url}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision: review.revision, answers }),
      });
      setRefresh((value) => value + 1);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        title={definition.title}
        department={definition.department}
        description={definition.description}
      />
      <VedUploadPanel
        className="shipment-upload shipment-document-upload"
        description="Загрузите три документа поставщика в формате XLSX."
        downloadActions={
          <Space wrap>
            {languages.map((language) => (
              <Button
                key={language}
                type="primary"
                disabled={!summary?.reports[language]}
                icon={<DownloadOutlined aria-hidden="true" />}
                href={
                  summary?.reports[language]
                    ? `${url}/export/${language}`
                    : undefined
                }
              >
                Скачать {language.toUpperCase()}
              </Button>
            ))}
          </Space>
        }
      >
        {roles.map((role) => (
          <VedFilePicker
            key={role}
            label={inputLabels[role]}
            placeholder="Файл не выбран"
            name={files?.[role]?.name}
            disabled={busy || running}
            actions={
              role === "invoice" && (
                <div className="shipment-upload-actions">
                  <Button
                    type="primary"
                    disabled={!ready || busy || running}
                    onClick={() => void start()}
                  >
                    Проверить документы
                  </Button>
                </div>
              )
            }
            onRemove={() =>
              setFiles((previous) => ({ ...previous, [role]: undefined }))
            }
            upload={{
              beforeUpload: (file) => {
                setFiles((previous) => ({ ...previous, [role]: file }));
                return false;
              },
            }}
          />
        ))}
      </VedUploadPanel>
      <OperationStatusBar
        job={current}
        error={error}
        loading={Boolean(jobId && !current)}
        submitting={busy}
        startedAt={summary?.started_at}
      />
      {!jobId && !busy && !error && (
        <ModuleEmptyState description={vedEmptyMessage} />
      )}
      {review && (
        <Card title="Требуют уточнения" className="results-card">
          <Space orientation="vertical">
            {review.questions.map((question) => (
              <div key={question.id}>
                <p>
                  {[question.file, question.sheet, question.field]
                    .filter(Boolean)
                    .join(" - ")}
                </p>
                <p className="muted">{question.reason}</p>
                <Select
                  className="shipment-choice"
                  aria-label={question.field}
                  placeholder="Выберите из вариантов"
                  mode={question.multiple ? "multiple" : undefined}
                  disabled={busy}
                  value={answers[question.id]}
                  onChange={(value: Answer) =>
                    setAnswers({ ...answers, [question.id]: value })
                  }
                  options={Object.entries(question.options).map(
                    ([value, label]) => ({
                      value,
                      label: label.startsWith(value + " — ") ? value + " - " + label.slice(value.length + 3) : label,
                    }),
                  )}
                />
              </div>
            ))}
            <Button
              type="primary"
              disabled={
                busy || !review.questions.every((q) => answers[q.id]?.length)
              }
              onClick={() => void clarify()}
            >
              Продолжить проверку
            </Button>
          </Space>
        </Card>
      )}
      {summary && (
        <>
          <Alert
            showIcon
            type={summary.verdict === "match" ? "success" : "warning"}
            title={displayMessage(summary.message)}
          />
          <div className="kpi-grid shipment-document-kpis">
            {[
              ["Проверено артикулов", summary.articles],
              ["Количество в перечне товара", summary.totals.items],
              ["Количество в инвойсе", summary.totals.invoice],
              ["Количество в упаковочном листе", summary.totals.packing],
              ["Проверено пар «артикул + размер»", summary.size_pairs ?? "-"],
              [
                "Товарных строк / коробок",
                `${format(summary.packing_rows, "quantity")} / ${format(summary.boxes, "quantity")}`,
              ],
              ["Внутренние ошибки упаковочного листа", summary.packing_errors],
              ["Артикулы с расхождениями", summary.article_differences],
              ["Расхождения по размерам", summary.size_differences],
            ].map(([title, value]) => (
              <Card key={title}>
                <Statistic title={title} value={value} groupSeparator=" " />
              </Card>
            ))}
          </div>
          {results &&
            sections
              .filter(
                (section) =>
                  section !== "deviations" || results.deviations.length > 0,
              )
              .map((section) => (
                <ResultTable
                  key={section}
                  section={section}
                  rows={results[section]}
                />
              ))}
        </>
      )}
    </>
  );
}
