import { useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Drawer,
  Input,
  Modal,
  Select,
  Space,
  Spin,
  Statistic,
  Table,
  Tooltip,
  Upload,
} from "antd";
import { allRows, api, format, isRunning, type Job } from "../api";
import { PageHeader } from "../app/PageHeader";
import { Status } from "../app/Status";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { VedFilePicker, VedUploadPanel } from "../app/VedUploadPanel";
import { ModuleEmptyState, vedEmptyMessage } from "../app/ModuleEmptyState";
import type { modules } from "../config/modules";

type Row = {
  sheet: string;
  row: number;
  article: string;
  supplier: string | null;
  name: string;
  initial: string | null;
  final: string | null;
  status: string;
  action: string;
  reason: string;
};
type Ref = { sheet: string; row: number };
type Criterion = {
  label: string;
  verdict: string;
  reason: string;
  order: unknown;
  registry: unknown;
};
type Candidate = Ref & {
  number: string;
  eligible: boolean;
  disposition?: "SUPPORTING" | "REVIEW" | "REJECTED";
  criteria: Record<string, Criterion>;
  limitations: string[];
};
type Decision = Row & {
  brand: string;
  code: string;
  country: string;
  composition: string;
  lining: string;
  filling: string;
  knit: string;
  shipment_date: string | null;
  shipment_source: string | null;
  registry_rows: Ref[];
  supporting_refs?: Ref[];
  review_candidate_refs?: Ref[];
  rejected_refs?: Ref[];
  alternatives: string[];
  candidates: Candidate[];
  missing: string[];
  conflicts: string[];
};
type Props = {
  definition: (typeof modules)[number];
  jobId: string | null;
  onCreated: (id: string) => void;
};
const statusLabels = [
  "Подтверждено",
  "Подтверждено с ограничениями",
  "Требует проверки",
  "Не найдено",
  "Конфликт",
];
const totals = [
  ["total", "Обработано"],
  ["added", "Добавлены номера"],
  ["kept", "Подтверждены существующие"],
  ["corrected", "Исправлены номера"],
  ["limited", "Подтверждено с ограничениями"],
  ["review", "Требует проверки"],
  ["missing", "Не найдено"],
  ["conflict", "Конфликт"],
];
const verdicts: Record<string, string> = {
  MATCH: "Совпадает",
  COMPATIBLE: "Совместимо",
  UNKNOWN: "Не подтверждено",
  CONFLICT: "Противоречие",
  NOT_APPLICABLE: "Не применимо",
  SUPPORTED_BY_CONTEXT: "Обосновано по контексту",
};
const dispositions = {
  SUPPORTING: "Подтверждает решение",
  REVIEW: "На проверку",
  REJECTED: "Отклонена",
};
const dateSources: Record<string, string> = {
  actual_date: "Фактическая",
  supplier_date: "Поставщика",
  commercial_date: "Коммерческого отдела",
};
const matches = (value: unknown, query: string) =>
  String(value ?? "")
    .toLocaleLowerCase("ru")
    .includes(query.trim().toLocaleLowerCase("ru"));
const refs = (rows: Ref[]) => rows.map((r) => `${r.sheet}!${r.row}`).join(", ");
const textOrder = new Intl.Collator("ru");
const textSorter =
  (key: "article" | "supplier" | "final" | "status" | "action" | "reason") =>
  (a: Row, b: Row) =>
    textOrder.compare(a[key] ?? "", b[key] ?? "");
const columnWidths = {
  article: 148,
  location: 104,
  supplier: 112,
  final: 205,
  status: 162,
  action: 162,
  reason: 420,
};
const tableWidth = Object.values(columnWidths).reduce(
  (sum, width) => sum + width,
  0,
);

function DecisionDetails({ decision }: { decision: Decision }) {
  return (
    <>
      <Status value={decision.status} />
      <p>{decision.reason}</p>
      <Descriptions
        size="small"
        bordered
        column={1}
        items={(
          [
            ["Поставщик", decision.supplier],
            ["Бренд", decision.brand],
            ["Изделие", decision.name],
            ["ТН ВЭД", decision.code],
            ["Страна", decision.country],
            ["Трикотажность", decision.knit],
            ["Состав", decision.composition],
            ["Подкладка", decision.lining],
            ["Наполнитель", decision.filling],
            ["Исходное значение", decision.initial],
            ["Итоговое значение", decision.final],
            ["Действие", decision.action],
            ["Дата отгрузки", decision.shipment_date],
            ["Источник даты", dateSources[decision.shipment_source ?? ""]],
            [
              "Подтверждающие строки реестра",
              refs(decision.supporting_refs ?? decision.registry_rows),
            ],
            [
              "Строки реестра на проверку",
              refs(decision.review_candidate_refs ?? []),
            ],
            ["Отклонённые строки реестра", refs(decision.rejected_refs ?? [])],
            ["Другие кандидаты", decision.alternatives.join(", ")],
            ["Недостающие сведения", decision.missing.join(", ")],
            ["Противоречия", decision.conflicts.join(", ")],
          ] as const
        ).map(([label, value]) => ({
          key: label,
          label,
          children: format(value),
        }))}
      />
      <h3>Проверенные записи реестра</h3>
      {decision.candidates.length === 0 && (
        <p>По поставщику или исходному номеру записей нет.</p>
      )}
      {decision.candidates.map((candidate) => (
        <details key={refs([candidate])}>
          <summary>
            {candidate.number} - {refs([candidate])} -{" "}
            {candidate.disposition
              ? dispositions[candidate.disposition]
              : candidate.eligible
                ? "Применим"
                : "Применимость не подтверждена"}
          </summary>
          {candidate.limitations.map((text) => (
            <p key={text}>{text}</p>
          ))}
          <Table<Criterion>
            size="small"
            pagination={false}
            rowKey="label"
            scroll={{ x: 720 }}
            dataSource={Object.values(candidate.criteria)}
            columns={[
              { title: "Критерий", dataIndex: "label" },
              {
                title: "Результат",
                dataIndex: "verdict",
                render: (v: string) => verdicts[v] ?? v,
              },
              {
                title: "Заказ",
                dataIndex: "order",
                render: (v: unknown) => format(v),
              },
              {
                title: "Реестр",
                dataIndex: "registry",
                render: (v: unknown) => format(v),
              },
              { title: "Основание", dataIndex: "reason" },
            ]}
          />
        </details>
      ))}
    </>
  );
}

export function CertificatesPage({ definition, jobId, onCreated }: Props) {
  const [orders, setOrders] = useState<File | null>(null);
  const [registry, setRegistry] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [article, setArticle] = useState("");
  const [supplier, setSupplier] = useState<string>();
  const [status, setStatus] = useState<string>();
  const [selected, setSelected] = useState<Row | null>(null);
  const [decision, setDecision] = useState<Decision | null>(null);
  const [detailError, setDetailError] = useState("");
  const [reasonRow, setReasonRow] = useState<Row | null>(null);
  const current = job?.id === jobId ? job : null;
  const running = isRunning(current);
  const url = jobId
    ? `/api/certificates/runs/${encodeURIComponent(jobId)}`
    : "";
  const downloadHref =
    current?.status === "completed" && current.output_name
      ? `${url}/export`
      : undefined;
  useEffect(() => {
    setJob(null);
    setRows([]);
    setSelected(null);
    setReasonRow(null);
    setError("");
    if (!url) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const loaded = await api<Job>(url);
        if (stopped) return;
        setJob(loaded);
        if (isRunning(loaded)) timer = setTimeout(poll, 1200);
        else if (loaded.status === "completed") {
          const result = await allRows<Row>(`${url}/items`);
          if (!stopped) setRows(result);
        }
      } catch (err) {
        if (!stopped) setError((err as Error).message);
      }
    }
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [url]);

  useEffect(() => {
    if (!selected || !url) return;
    let stopped = false;
    api<Decision>(
      `${url}/items/${selected.row}?sheet=${encodeURIComponent(selected.sheet)}`,
    )
      .then((result) => {
        if (!stopped) setDecision(result);
      })
      .catch((err) => {
        if (!stopped) setDetailError((err as Error).message);
      });
    return () => {
      stopped = true;
    };
  }, [selected, url]);

  async function start() {
    if (!orders || !registry || busy || isRunning(current)) return;
    setError("");
    setBusy(true);
    const data = new FormData();
    data.append("orders", orders);
    data.append("registry", registry);
    try {
      const result = await api<{ id: string }>("/api/certificates/runs", {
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

  function input(
    label: string,
    placeholder: string,
    file: File | null,
    update: (file: File | null) => void,
  ) {
    return (
      <VedFilePicker
        label={label}
        placeholder={placeholder}
        name={file?.name}
        disabled={busy || running}
        onRemove={() => update(null)}
        upload={{
          beforeUpload: (value) => {
            if (!value.name.toLowerCase().endsWith(".xlsx")) {
              setError("Поддерживаются только книги .xlsx.");
              return Upload.LIST_IGNORE;
            }
            setError("");
            update(value);
            return false;
          },
        }}
      />
    );
  }

  const filtered = rows.filter(
    (r) =>
      (!status || r.status === status) &&
      (!supplier || r.supplier === supplier) &&
      matches(r.article, article) &&
      [r.article, r.supplier, r.name, r.initial, r.final, r.reason].some(
        (value) => matches(value, query),
      ),
  );
  const suppliers = [
    ...new Set(
      rows.map((r) => r.supplier).filter((x): x is string => Boolean(x)),
    ),
  ].sort();
  return (
    <>
      <PageHeader
        title={definition.title}
        department={definition.department}
        description={definition.description}
      />
      <VedUploadPanel
        className="ved-upload-rows"
        description="Для каждого запуска выберите заказы и актуальный реестр. Проверка выполняется по этим файлам."
        downloadHref={downloadHref}
      >
        <div className="ved-file-rows">
          {input("Выбрать заказы", "Заказы не выбраны", orders, setOrders)}
          {input("Выбрать реестр", "Реестр не выбран", registry, setRegistry)}
        </div>
        <Button
          type="primary"
          loading={busy}
          disabled={!orders || !registry || running}
          onClick={() => void start()}
        >
          Сопоставить сертификаты
        </Button>
      </VedUploadPanel>
      <OperationStatusBar
        job={current}
        error={error}
        submitting={busy}
        loading={Boolean(url && !current)}
      />
      {!url && !busy && !error && (
        <ModuleEmptyState description={vedEmptyMessage} />
      )}
      {current?.status === "completed" && current.result && (
        <>
          <div className="kpi-grid certificates-kpi-grid">
            {totals.map(([key, label]) => (
              <Card key={key}>
                <Statistic
                  title={label}
                  value={current.result?.counts?.[key] ?? 0}
                />
              </Card>
            ))}
          </div>
          <Card className="results-card" title="Результаты сопоставления">
            <Space wrap className="table-tools">
              <Input.Search
                className="result-search"
                aria-label="Поиск по результатам"
                placeholder="Поиск по результатам"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                allowClear
              />
              <Input
                aria-label="Артикул"
                placeholder="Артикул"
                value={article}
                onChange={(e) => setArticle(e.target.value)}
                allowClear
              />
              <Select
                aria-label="Поставщик"
                placeholder="Поставщик"
                options={suppliers.map((value) => ({ value, label: value }))}
                value={supplier}
                onChange={setSupplier}
                allowClear
                className="result-status-filter"
                showSearch
              />
              <Select
                aria-label="Статус"
                placeholder="Статус"
                options={statusLabels.map((value) => ({ value, label: value }))}
                value={status}
                onChange={setStatus}
                allowClear
                className="result-status-filter"
              />
            </Space>
            <Table<Row>
              className="certificate-results-table"
              rowKey={(row) => `${row.sheet}:${row.row}`}
              dataSource={filtered}
              size="small"
              tableLayout="fixed"
              scroll={{ x: tableWidth }}
              pagination={{
                defaultPageSize: 25,
                showTotal: (count) => `Строк: ${count}`,
              }}
              columns={[
                {
                  title: "Артикул",
                  dataIndex: "article",
                  sorter: textSorter("article"),
                  width: columnWidths.article,
                  render: (_, row) => (
                    <button
                      type="button"
                      className="article-link"
                      onClick={() => {
                        setDecision(null);
                        setDetailError("");
                        setSelected(row);
                      }}
                    >
                      {row.article}
                    </button>
                  ),
                },
                {
                  title: "Лист и строка",
                  key: "location",
                  sorter: (a, b) =>
                    textOrder.compare(a.sheet, b.sheet) || a.row - b.row,
                  width: columnWidths.location,
                  render: (_, row) => refs([row]),
                },
                {
                  title: "Поставщик",
                  dataIndex: "supplier",
                  width: columnWidths.supplier,
                  sorter: textSorter("supplier"),
                  className: "certificate-supplier",
                  render: (value: string | null) =>
                    value && (
                      <Tooltip title={value}>
                        <span className="certificate-supplier-code">
                          {value}
                        </span>
                      </Tooltip>
                    ),
                },
                {
                  title: "Итоговое значение",
                  dataIndex: "final",
                  sorter: textSorter("final"),
                  width: columnWidths.final,
                  render: (v: unknown) => format(v),
                },
                {
                  title: "Статус",
                  dataIndex: "status",
                  sorter: textSorter("status"),
                  width: columnWidths.status,
                  render: (v: string) => <Status value={v} />,
                },
                {
                  title: "Действие",
                  dataIndex: "action",
                  sorter: textSorter("action"),
                  width: columnWidths.action,
                },
                {
                  title: "Основание",
                  dataIndex: "reason",
                  sorter: textSorter("reason"),
                  render: (value: string, row) =>
                    value ? (
                      <button
                        type="button"
                        className="certificate-reason"
                        aria-label={`Полное основание для ${row.article} - ${refs([row])}`}
                        onClick={() => setReasonRow(row)}
                      >
                        {value}
                      </button>
                    ) : (
                      format(value)
                    ),
                },
              ]}
            />
          </Card>
        </>
      )}
      <Modal
        open={Boolean(reasonRow)}
        title={
          reasonRow
            ? `Основание - ${reasonRow.article} - ${refs([reasonRow])}`
            : "Основание"
        }
        footer={null}
        onCancel={() => setReasonRow(null)}
      >
        <p className="certificate-reason-full">{reasonRow?.reason}</p>
      </Modal>
      <Drawer
        open={Boolean(selected)}
        title={selected ? `${selected.article} - ${refs([selected])}` : ""}
        size="large"
        onClose={() => setSelected(null)}
      >
        {detailError ? (
          <Alert type="error" title={detailError} />
        ) : decision ? (
          <DecisionDetails decision={decision} />
        ) : (
          <Spin aria-label="Загрузка решения" />
        )}
      </Drawer>
    </>
  );
}
