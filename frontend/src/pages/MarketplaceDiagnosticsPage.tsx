import { createContext, useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Alert, App, Button, Card, Checkbox, Collapse, Dropdown, Form, Input, Modal, Select, Space, Spin, Switch, Table, Tag, Tooltip, Typography } from "antd";
import { DeleteOutlined, DownloadOutlined } from "@ant-design/icons";
import { api, stateNames, type Job } from "../api";
import { displayMessage } from "../app/displayText";
import { sourceTitle } from "./marketplaceSourceTitle";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { PageHeader } from "../app/PageHeader";
import { marketplaceApiRoute, marketplaceApiTitle } from "../config/modules";
import { AutomationFacts, SourceAutomation, useSourceSchedules, type SourceCard } from "./CatalogAutomation";
import { completedDays, previousMonth, useMoscowDay } from "./marketplaceDates";

export type DiagnosticsDefinition = {
  name: string;
  title: string;
  description: string;
  route: string;
  endpoint: string;
  connector: string;
  sourceLabels: Record<string, string>;
  retiredSources?: ReadonlySet<string>;
  dateSources: ReadonlySet<string>;
  categoryLabels: Record<string, string>;
  statusText: (configured: boolean) => string;
  financePeriod?: boolean;
  showKeyDetails?: boolean;
  showResponseCount?: boolean;
  connectionName?: string;
  modelDownloads?: boolean;
  sourceCategory?: Record<string, string>;
  scopedDownloads?: {
    supportedModels: Record<string, readonly string[]>;
    dates: readonly { source: Source; field: DateField; label: string; type: "date" | "month" }[];
  };
};

const DefinitionContext = createContext<DiagnosticsDefinition | null>(null);
function useDefinition() {
  const definition = useContext(DefinitionContext);
  if (!definition) throw new Error("Не задано описание страницы диагностики.");
  return definition;
}
type Source = string;
type FulfillmentModel = "fbo" | "fbs";
type ModelCheck = { model: string; configured: boolean; seller_id?: string; auth: string; data: string;
  http_status?: number; checked_at?: string; diagnostic?: Diagnostic };
const fulfillmentModels: FulfillmentModel[] = ["fbo", "fbs"];
type DateField = "stocks_date" | "report_month" | "turnover_date";
type Shop = { campaign_id: number; business_id: number; name: string; model: string; availability?: string };
const shopAvailable = (shop: Shop) => !shop.availability || shop.availability === "AVAILABLE";
const shopAccess: Record<string, string> = {
  AVAILABLE: "Доступен",
  MANUALLY_DISABLED: "Отключен вручную",
  DISABLED_BY_INACTIVITY: "Отключен из-за неактивности",
  DISABLED_BY_NO_ACTIVE_CONTRACT: "Нет активного договора",
  DISABLED_BY_NO_PLACEMENT_TYPE: "Не подключена модель размещения",
};
const shopAccessLabel = (shop: Shop) => shop.availability
  ? shopAccess[shop.availability] ?? `Неизвестный статус (${shop.availability})`
  : "Статус API не указан";
type Sheet = { filename: string; name: string; preview: boolean };
type Diagnostic = { code: string; message: string; http_status: number | null };
function operationText(value: string): string {
  return displayMessage(value);
}
function diagnosticText(message: string, status?: number | null): string {
  const suffix = status && !new RegExp(`\\bHTTP\\s+${status}\\b`, "i").test(message) ? ` (HTTP ${status})` : "";
  return operationText(message) + suffix;
}
type SourceResult = {
  source: Source;
  period: { start: string; end: string } | null;
  status: "ok" | "empty" | "failed" | "partial";
  completeness: "complete" | "trial" | "incomplete";
  received_at: string;
  pages: number;
  records: number | null;
  saved_responses?: number;
  http_responses?: number;
  reports_downloaded?: number;
  business_ids?: number[];
  models?: string[];
  campaign_ids?: number[];
  includes_campaign_scope?: boolean;
  archives?: { filename: string; records: number | null; bytes: number; members?: Sheet[] }[];
  files?: { filename: string }[];
  bytes?: number;
  download: boolean;
  diagnostic?: Diagnostic;
  days?: { total: number; processed: string[] };
};
type Check = {
  kind: "connection";
  message: string;
  outcome: "complete" | "partial" | "failed";
  categories: Record<string, Partial<Diagnostic> & { checked_at: string; status?: string; diagnostic?: Diagnostic }>;
  shops?: Shop[];
  checks?: ModelCheck[];
  roles?: string[];
  expires_at?: string | null;
  key_state?: "active" | "expiring" | "expired" | "unknown";
  permitted_sources?: string[];
};
type Download = {
  kind: "download";
  message: string;
  outcome: "complete" | "trial" | "partial" | "failed";
  sources: SourceResult[];
  manifest_available?: boolean;
};
type Operation = Omit<Job, "module" | "result"> & { result?: Check | Download; missing_files?: string[] };
type Configuration = {
  configured: boolean; start: string; end: string; last_connection: Check | null;
  current_connection?: Check | null;
  client_id_configured?: boolean; api_key_configured?: boolean;
  models?: Record<FulfillmentModel, boolean>;
} & Partial<Record<DateField, string>>;
type Period = { start: string; end: string };
type HistorySummary = {
  sources?: Source[]; categories?: number; periods?: Period[]; selected_period?: Period | null;
  snapshot?: boolean; records?: number | null; duration_seconds: number | null;
  shops?: string[];
};
type HistoryRow = Omit<Operation, "result"> & { kind?: string; outcome?: Download["outcome"]; summary?: HistorySummary;
  trigger?: "manual" | "manual_batch" | "automatic" | "control"; control_cycle?: string; mode?: "trial" | "full" };
type History = { items: HistoryRow[]; total: number; offset?: number; active?: number };
type ClearedHistory = {
  warning?: string; deleted_ids: string[]; failed: number; failed_ids?: string[]; skipped_ids?: string[]; last_connection: Check | null;
  current_connection?: Check | null;
};
const historyPageSize = 10;
const selectable = (row: HistoryRow) => row.status === "completed" || row.status === "failed";
const hasActiveHistory = (history: History) => Boolean(history.active) ||
  history.items.some((row) => row.status === "queued" || row.status === "running");
const timeFormat = new Intl.DateTimeFormat("ru-RU", {
  dateStyle: "short", timeStyle: "short", timeZone: "Europe/Moscow",
});
const dateFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeZone: "UTC" });
const time = (instant: string) => timeFormat.format(new Date(instant));
const day = (iso: string) => dateFormat.format(new Date(iso));
const historyDate = new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", timeZone: "UTC" });
const historyNumber = new Intl.NumberFormat("ru-RU");
const periodText = ({ start, end }: Period) => [start, ...(start === end ? [] : [end])]
  .map((value) => historyDate.format(new Date(value))).join(" - ");

function selectBody(ids: readonly string[]) {
  return { headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids }) };
}

function HistorySources({ summary }: { summary?: HistorySummary }) {
  const { sourceLabels } = useDefinition();
  if (summary?.categories !== undefined) {
    const form = new Intl.PluralRules("ru").select(summary.categories);
    return `${summary.categories} ${form === "one" ? "категория" : form === "few" ? "категории" : "категорий"} API`;
  }
  const sources = summary?.sources ?? [];
  if (!sources.length) return "-";
  const labels = sources.map((source) => sourceLabels[source]);
  const short = sources.slice(0, 2).map((source) => ({
    stocks_wb: "Остатки WB", stocks_seller: "Остатки продавца",
  } as Partial<Record<Source, string>>)[source] ?? sourceLabels[source]).join(", ");
  return <Tooltip title={labels.join(", ")} trigger={["hover", "focus", "click"]}><span tabIndex={0} className="wb-history-text">
    {short}{sources.length > 2 ? ` +${sources.length - 2}` : ""}
  </span></Tooltip>;
}

function HistoryPeriod({ summary }: { summary?: HistorySummary }) {
  if (!summary) return "-";
  const periods = summary.periods?.map(periodText) ?? [];
  const description = [periods.join(" / "), summary.snapshot ? periods.length ? "снимок" : "Снимок" : ""]
    .filter(Boolean).join(" + ");
  const selected = summary.selected_period ? periodText(summary.selected_period) : undefined;
  const title = selected && !periods.includes(selected) ? `${description}. Выбранный период: ${selected}.` : description;
  return description ? <Tooltip title={title} trigger={["hover", "focus", "click"]}><span tabIndex={0} className="wb-history-text">{description}</span></Tooltip> : "-";
}

function historyDuration(seconds?: number | null) {
  if (seconds == null) return "-";
  const minutes = Math.floor(seconds / 60);
  if (minutes >= 60) return `${Math.floor(minutes / 60)} ч ${minutes % 60} мин.`;
  return `${minutes ? `${minutes} мин. ` : ""}${seconds % 60} сек.`;
}

function HistoryStatus({ row }: { row: HistoryRow }) {
  const { showKeyDetails, scopedDownloads, modelDownloads } = useDefinition();
  const hasDetailedStatuses = showKeyDetails || scopedDownloads || modelDownloads;
  if (row.status === "queued" || row.status === "running") return stateNames[row.status];
  if (hasDetailedStatuses && row.outcome === "partial") {
    return <Tag color="warning">Частично</Tag>;
  }
  if (row.status !== "completed" || row.outcome === "failed" || row.outcome === "partial") {
    return <Tag color="error">Ошибка</Tag>;
  }
  if (hasDetailedStatuses && row.kind === "connection") return <Tag color="success">Подключение подтверждено</Tag>;
  return row.outcome === "trial"
    ? <Tag>Пробное получение</Tag>
    : <Tag color="success">Полное получение</Tag>;
}

function Connection({ result, models, historical = false }: { result: Check | null; models?: Configuration["models"]; historical?: boolean }) {
  const definition = useDefinition();
  const { showKeyDetails, scopedDownloads, modelDownloads } = definition;
  const categoryLabels = historical && result ? {
    ...definition.categoryLabels,
    ...Object.fromEntries(Object.keys(result.categories ?? {}).filter(key => !(key in definition.categoryLabels))
      .map(key => [key, definition.sourceLabels[key] ?? key])),
  } : definition.categoryLabels;
  if (modelDownloads) {
    const records: ModelCheck[] = result?.checks ?? fulfillmentModels.map((model) => ({
      model: model.toUpperCase(), configured: Boolean(models?.[model]), auth: "not_checked", data: "not_checked",
    }));
    const states: Record<string, string> = { ok: "Подтвержден", failed: "Ошибка", not_checked: "Не проверено", not_configured: "Не настроено" };
    return <Table<ModelCheck> size="small" rowKey="model" pagination={false} scroll={{ x: 680 }} dataSource={records}
      columns={[
        { title: "Модель", dataIndex: "model" },
        { title: "Реквизиты", render: (_, row) => row.configured ? "Настроены" : "Не настроены" },
        { title: "Seller ID", render: (_, row) => row.seller_id ?? "-" },
        { title: "Авторизация", render: (_, row) => states[row.auth] },
        { title: "Доступ к данным", render: (_, row) => states[row.data] },
        { title: "HTTP", render: (_, row) => row.http_status ?? "-" },
        { title: "Дата проверки", render: (_, row) => row.checked_at ? time(row.checked_at) : "-" },
      ]} />;
  }
  return (
    <>
    <Table
      size="small"
      pagination={false}
      scroll={{ x: 610 }}
      rowKey="category"
      dataSource={Object.keys(categoryLabels).map((category) => ({
        category,
        diagnostic: result?.categories[category],
      }))}
      columns={[
        { title: "Категория API", render: (_, row) => categoryLabels[row.category] },
        { title: "Состояние", render: (_, row) => {
          const status = operationText(row.diagnostic?.message ?? row.diagnostic?.diagnostic?.message ??
            ({ ok: "Доступ подтвержден", declared: "Заявлен в доступах ключа", forbidden: "Доступ запрещен",
              failed: "Ошибка проверки" } as Record<string, string>)[row.diagnostic?.status ?? ""] ?? "Не проверено");
          const authorization = row.category === (showKeyDetails ? "authorization" : "auth");
          const keyDetails = result && (result.roles?.length || result.expires_at ||
            result.key_state === "expiring" || result.key_state === "expired" ||
            (showKeyDetails && row.diagnostic?.code === "connected"));
          if (!authorization || !keyDetails) return status;
          return <div className="marketplace-authorization">
            <span>{status}</span>
            <Space wrap size={[8, 4]}>
              <span>Роли: {result.roles?.length ? result.roles.join(", ") : "нет сведений"}</span>
              <Tag variant="outlined" color={result.key_state === "expired" ? "error" : result.key_state === "expiring" ? "warning" : undefined}>
                {result.expires_at
                  ? `${result.key_state === "expired" ? "Срок действия ключа" : "Ключ действует до"} ${time(result.expires_at)}`
                  : "Срок действия ключа неизвестен"}
                {result.key_state === "expiring" && " - скоро истекает"}
                {result.key_state === "expired" && " - истек"}
              </Tag>
            </Space>
          </div>;
        } },
        { title: "HTTP", render: (_, row) => row.diagnostic?.http_status ?? "-" },
        { title: "Дата проверки", render: (_, row) => row.diagnostic ? time(row.diagnostic.checked_at) : "-" },
      ]}
    />
    {scopedDownloads && <>
      <h3 className="marketplace-shops-heading">Обнаруженные магазины</h3>
      <Table<Shop> size="small" rowKey="campaign_id" pagination={(result?.shops?.length ?? 0) > 10 ? { pageSize: 10 } : false}
        scroll={{ x: 520 }} dataSource={result?.shops ?? []} columns={[
          { title: "Магазин", dataIndex: "name", render: (name: string) => name || "-" },
          { title: "Модель реализации", dataIndex: "model", render: (model: string) => model || "-" },
          { title: "Campaign ID", dataIndex: "campaign_id" },
          { title: "Доступ к API", render: (_, shop) => shopAccessLabel(shop) },
          ...((new Set(result?.shops?.map((shop) => shop.business_id)).size > 1)
            ? [{ title: "Business ID", dataIndex: "business_id" }] : []),
        ]} />
    </>}
    </>
  );
}

function Results({ result, id, compact = false, missingFiles = [] }: {
  result: Download; id: string; compact?: boolean; missingFiles?: string[];
}) {
  const { endpoint, sourceLabels, showResponseCount, scopedDownloads, modelDownloads: rowUsesModel } = useDefinition();
  const [preview, setPreview] = useState<{ source: Source; sheet?: string; records?: string[]; error?: string }>();
  const [loading, setLoading] = useState(false);
  const base = `${endpoint}/jobs/${encodeURIComponent(id)}/data`;
  const fileBase = `${endpoint}/jobs/${encodeURIComponent(id)}`;
  const previewSheets = result.sources.find((row) => row.source === preview?.source)?.archives?.flatMap((archive) =>
    (archive.members ?? []).map((sheet) => ({ ...sheet, report: archive.filename }))
  ) ?? [];
  async function showPreview(source: Source, sheet?: string) {
    setPreview({ source, sheet });
    setLoading(true);
    try {
      const url = sheet ? `${fileBase}/sheets/${encodeURIComponent(sheet)}?preview=true` : `${base}/${source}?preview=true`;
      const records = await api<unknown[]>(url);
      setPreview({ source, sheet, records: records.map((record) => typeof record === "string" ? record : JSON.stringify(record, null, 2)) });
    } catch (exception) {
      setPreview({ source, sheet, error: String(exception instanceof Error ? exception.message : exception) });
    } finally {
      setLoading(false);
    }
  }
  const manifest = result.manifest_available === false || missingFiles.includes("manifest.json") ? null : (
    <Button icon={<DownloadOutlined aria-hidden="true" />} size={compact ? "small" : "middle"} href={`${base}/manifest`}>
      Скачать манифест
    </Button>
  );
  const content = (
    <>
      <div className="module-stack">
        {(result.outcome === "partial" || result.outcome === "failed") && (
          <Alert type={result.outcome === "partial" ? "warning" : "error"} title={operationText(result.message)} showIcon />
        )}
        {!!missingFiles.length && <Alert type="warning" title="Часть файлов операции отсутствует в хранилище." />}
        {compact && manifest && <div className="wb-history-downloads">{manifest}</div>}
        <Table<SourceResult>
          size="small"
          pagination={false}
          rowKey="source"
          scroll={{ x: showResponseCount ? 1280 : 1050 }}
          dataSource={result.sources}
          columns={[
            { title: "Источник", render: (_, row) => (
              <>
                {sourceLabels[row.source]}
                {!!row.models?.length && <div>{row.models.join(", ")}</div>}
                {scopedDownloads && !!row.business_ids?.length && <div>Кабинет {row.business_ids.join(", ")}</div>}
                {scopedDownloads && !!row.campaign_ids?.length &&
                  (!row.business_ids?.length || row.includes_campaign_scope) && <div>Campaign ID {row.campaign_ids.join(", ")}</div>}
              </>
            ) },
            { title: "Период", render: (_, row) => row.period ? `${day(row.period.start)} - ${day(row.period.end)}` : "Снимок" },
            { title: "Записей", dataIndex: "records", render: (count: number | null) => count ?? "-" },
            { title: "Страниц", dataIndex: "pages", render: (count: number, row) =>
              scopedDownloads && row.reports_downloaded !== undefined ? "-" : count },
            ...(showResponseCount ? [
              { title: "Ответов", dataIndex: scopedDownloads || rowUsesModel ? "http_responses" : "saved_responses" },
              ...(scopedDownloads ? [{ title: "Отчетов", dataIndex: "reports_downloaded",
                render: (count: number | undefined) => count ?? "-" }] : []),
              { title: "Размер", render: (_: unknown, row: SourceResult) => row.bytes == null ? "-" :
                historyNumber.format(row.bytes) + " Б" },
            ] : []),
            { title: "Получено", render: (_, row) => time(row.received_at) },
            {
              title: "Статус",
              render: (_, row) => row.diagnostic
                ? diagnosticText(row.diagnostic.message, row.diagnostic.http_status)
                : row.status === "empty" ? "Нет записей" : "Получено",
            },
            {
              title: "Полнота",
              render: (_, row) => (
                <>
                  {({ complete: "Полная", trial: "Пробная", incomplete: "Неполная" })[row.completeness]}
                  {row.days && <div>Дней: {row.days.processed.length} из {row.days.total}</div>}
                </>
              ),
            },
            {
              title: "Действия",
              width: 210,
              render: (_, row) => {
                const archives = row.archives?.filter(({ filename }) => !missingFiles.includes(filename)) ?? [];
                const postings = row.source === "realization_postings" ? row.files?.flatMap(({ filename }) => {
                  const index = /^realization_postings\.(\d{3})\.csv$/.exec(filename)?.[1];
                  return index && !missingFiles.includes(filename) ? [Number(index)] : [];
                }) ?? [] : [];
                const sheet = archives.flatMap((archive) => archive.members ?? []).find((member) => member.preview);
                return (row.download || !!archives.length) && (
                <Space wrap={Boolean(scopedDownloads)}>
                  {row.download && !missingFiles.includes(`${row.source}.preview.json`) &&
                    <Button size="small" onClick={() => void showPreview(row.source, sheet?.filename)}>Просмотр</Button>}
                  {row.download && !missingFiles.includes(`${row.source}.json`) &&
                    <Button size="small" icon={<DownloadOutlined aria-hidden="true" />} href={`${base}/${row.source}`}>Скачать JSON</Button>}
                  {postings.map(index => <Button key={index} size="small"
                    href={`${fileBase}/realization-postings/${index}`}>CSV отчета {index}</Button>)}
                  {archives.length === 1 &&
                    <Button size="small" href={`${fileBase}/archives/${encodeURIComponent(archives[0].filename)}`}>Скачать ZIP</Button>}
                  {archives.length > 1 && <Dropdown trigger={["click"]} menu={{ items: archives.map(({ filename }) => ({
                    key: filename, label: <a href={`${fileBase}/archives/${encodeURIComponent(filename)}`}>{filename}</a>,
                  })) }}>
                    <Button size="small">Архивы ({archives.length})</Button>
                  </Dropdown>}
                </Space>
                );
              },
            },
          ]}
        />
      </div>
      <Modal
        open={!!preview}
        title={preview && sourceLabels[preview.source]}
        footer={null}
        onCancel={() => setPreview(undefined)}
        closable={!loading}
        keyboard={!loading}
        mask={{ closable: !loading }}
      >
        {preview && previewSheets.length > 0 && <Space wrap className="marketplace-preview-files">
          <Select aria-label="Лист отчета" value={preview.sheet} disabled={loading}
            options={previewSheets.map((sheet) => ({ value: sheet.filename,
              label: previewSheets.length > 1 ? `${sheet.name} - ${sheet.report}` : sheet.name,
              disabled: !sheet.preview,
            }))} onChange={(sheet) => void showPreview(preview.source, sheet)} />
          {preview.sheet && <Button href={`${fileBase}/sheets/${encodeURIComponent(preview.sheet)}`}>Скачать лист</Button>}
        </Space>}
        {loading && <Spin />}
        {preview?.error && <Alert type="error" title={preview.error} />}
        {preview?.records?.length === 0 && <p>Нет записей для предпросмотра.</p>}
        {!!preview?.records?.length && (
          <pre className="wb-json-preview">{"[\n" + preview.records.join(",\n") + "\n]"}</pre>
        )}
      </Modal>
    </>
  );
  return compact ? content : <Card title="Результаты получения" extra={manifest}>{content}</Card>;
}

function HistoryDetails({ id, updatedAt }: { id: string; updatedAt?: string | null }) {
  const { endpoint } = useDefinition();
  const [attempt, setAttempt] = useState(0);
  const [detail, setDetail] = useState<Operation>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    void api<Operation>(`${endpoint}/jobs/${encodeURIComponent(id)}`, { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setDetail(value); })
      .catch(() => { if (!controller.signal.aborted) setError("Не удалось загрузить сведения об операции."); });
    return () => controller.abort();
  }, [endpoint, id, attempt, updatedAt]);

  if (error) {
    return <Space wrap>
      <Alert type="error" title={error} />
      <Button onClick={() => { setError(""); setAttempt((value) => value + 1); }}>Повторить</Button>
    </Space>;
  }
  if (!detail) return <Spin aria-label="Загрузка деталей операции" />;
  if (detail.result?.kind === "connection") return <Connection result={detail.result} historical />;
  if (detail.result?.kind === "download") {
    return <Results result={detail.result} id={id} missingFiles={detail.missing_files} compact />;
  }
  return <p role="status">{displayMessage(detail.error?.message || detail.message)}</p>;
}

function useCurrentOperation(kind: "connection" | "downloads") {
  const { endpoint } = useDefinition();
  const [request, setRequest] = useState<{ id: string; target?: string }>();
  const [job, setJob] = useState<Operation | null>(null);
  const [lastCheck, setLastCheck] = useState<{ id: string; result: Check }>();
  const [completed, setCompleted] = useState<Record<string, Operation>>({});
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const loading = Boolean(request && !job && !error);
  const busy = submitting || loading || (!error && (job?.status === "queued" || job?.status === "running"));

  useEffect(() => {
    if (!request) return;
    const { id, target } = request;
    const controller = new AbortController();
    let timer: number;
    async function poll() {
      try {
        const value = await api<Operation>(`${endpoint}/jobs/${encodeURIComponent(id)}`, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        setJob(value);
        setError("");
        if (value.result?.kind === "connection") setLastCheck({ id, result: value.result });
        if (value.status === "queued" || value.status === "running") {
          timer = window.setTimeout(() => void poll(), 1200);
        } else if (target && value.result?.kind === "download") {
          setCompleted((previous) => ({ ...previous, [target]: value }));
        }
      } catch (exception) {
        if (!controller.signal.aborted) setError(exception instanceof Error ? exception.message : String(exception));
      }
    }
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [endpoint, request]);

  async function submit(parameters?: object, url = `${endpoint}/${kind}`, target?: string) {
    setError("");
    setSubmitting(true);
    try {
      const result = await api<{ id: string }>(url, {
        method: "POST",
        ...(parameters && {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(parameters),
        }),
      });
      setJob(null);
      setRequest({ ...result, target });
      return true;
    } catch (exception) {
      setError(exception instanceof Error ? exception.message : String(exception));
      return false;
    } finally {
      setSubmitting(false);
    }
  }

  function clearDeleted(deleted: Set<string>) {
    setLastCheck((previous) => previous && deleted.has(previous.id) ? undefined : previous);
    setCompleted((previous) => Object.fromEntries(Object.entries(previous).filter(([, operation]) => !deleted.has(operation.id))));
    if (!request || !deleted.has(request.id)) return;
    setRequest(undefined);
    setJob(null);
    setError("");
  }

  return { status: { job, error, submitting, loading }, request, busy, completed, lastCheck: lastCheck?.result, submit, clearDeleted };
}


type DownloadMode = "trial" | "full";
type PeriodNotice = { source: Source; period: Period | null; reason: string };

function DownloadHint({ children }: { children: ReactNode }) {
  return <Typography.Paragraph className="marketplace-download-hint" type="secondary">{children}</Typography.Paragraph>;
}

function TrialDayNotice({ date }: { date: string }) {
  return <DownloadHint>В пробном режиме будет получен один день: {day(date)}.</DownloadHint>;
}

function DownloadModeSelect({ mode, onChange, batch = false }: {
  mode: DownloadMode; onChange: (mode: DownloadMode) => void; batch?: boolean;
}) {
  return <Select className="marketplace-download-mode" aria-label={batch ? "Режим получения всех источников" : "Режим получения"}
    value={mode} onChange={onChange} options={[
      { value: "trial", label: "Пробное получение" }, { value: "full", label: "Полное получение" },
    ]} />;
}

function PeriodFields({ period, limit, onChange, batch = false }: {
  period: Period; limit: string; onChange: (period: Period) => void; batch?: boolean;
}) {
  const id = useId();
  return <div className={batch ? "marketplace-batch-period" : "wb-date-pair marketplace-source-period"}>
    <div className="marketplace-period-field">
      <label htmlFor={`${id}-start`}>Начало периода{batch ? "" : ":"}</label>
      <Input id={`${id}-start`} type="date" value={period.start} required max={period.end || limit}
        onChange={(event) => onChange({ ...period, start: event.target.value })} />
    </div>
    <div className="marketplace-period-field">
      <label htmlFor={`${id}-end`}>Конец периода{batch ? "" : ":"}</label>
      <Input id={`${id}-end`} type="date" value={period.end} required min={period.start} max={limit}
        onChange={(event) => onChange({ ...period, end: event.target.value })} />
    </div>
  </div>;
}

function validPeriod({ start, end }: Period, latest: string) {
  return Boolean(start && end && start <= end && end <= latest);
}

function ManualSource({ row, today, check, busy, onDownload }: {
  row: SourceCard;
  today: string;
  check?: Check | null;
  busy: boolean;
  onDownload: (parameters: object) => void;
}) {
  const definition = useDefinition();
  const { scopedDownloads, connector } = definition;
  const { source, model, available, reason } = row;
  const uid = useId();
  const defaults = completedDays(today);
  const lastMonth = previousMonth(today);
  const closedReport = connector === "ozon" && source === "realization_postings";
  const [mode, setMode] = useState<DownloadMode>("trial");
  const [selectedPeriod, setPeriod] = useState<Period | null>(null);
  const period = selectedPeriod ?? (closedReport ? lastMonth : defaults);
  const [campaignId, setCampaignId] = useState(0);
  const [financePeriod, setFinancePeriod] = useState("weekly");
  const extraDate = scopedDownloads?.dates.find((parameter) => parameter.source === source);
  const [selectedExtra, setExtra] = useState<string | null>(null);
  const extraLimit = extraDate?.type === "month" ? lastMonth.start.slice(0, 7) : defaults.end;
  const extra = selectedExtra ?? extraLimit;
  const usesDates = definition.dateSources.has(source);
  const usesFinancePeriod = definition.financePeriod && (source === "finance" || source === "settlement");
  const models = scopedDownloads?.supportedModels[source];
  const shops = (check?.shops ?? []).filter((shop) => shopAvailable(shop) && (!models || models.includes(shop.model)));
  const selectedShop = shops.find((shop) => shop.campaign_id === campaignId);
  const access = check?.categories[definition.sourceCategory?.[source] ?? source];
  const permission = check?.permitted_sources;
  const denied = available === false || access?.http_status === 401 || access?.http_status === 403 ||
    access?.status === "forbidden" || (permission && !permission.includes(source));
  const trialDay = mode === "trial" && usesDates && !closedReport &&
    (connector !== "wb" || source === "orders" || source === "sales");
  const ready = available && !denied && (!scopedDownloads || (shops.length > 0 && (!campaignId || selectedShop))) &&
    (!extraDate || Boolean(extra && extra <= extraLimit)) && (!usesDates || validPeriod(period, defaults.end));

  return <div className="module-stack marketplace-source-manual">
    {!available && <Typography.Text type="secondary">{reason}</Typography.Text>}
    <Form layout="vertical" onFinish={() => {
      if (!ready || busy) return;
      onDownload({ sources: [source], mode, ...(usesDates ? period : {}),
        ...(usesFinancePeriod ? { finance_period: financePeriod } : {}),
        ...(selectedShop ? { campaign_ids: [selectedShop.campaign_id] } : {}),
        ...(model ? { models: [model] } : {}), ...(extraDate ? { [extraDate.field]: extra } : {}) });
    }}>
      {usesDates && <PeriodFields period={period} limit={defaults.end} onChange={setPeriod} />}
      {usesFinancePeriod && <Form.Item label="Тип финансового отчета" htmlFor={`${uid}-finance`}>
        <Select id={`${uid}-finance`} value={financePeriod} onChange={setFinancePeriod} options={[
          { value: "weekly", label: "Еженедельный" }, { value: "daily", label: "Ежедневный" },
        ]} />
      </Form.Item>}
      {scopedDownloads && <Form.Item label="Магазины" htmlFor={`${uid}-shop`}>
        <Select id={`${uid}-shop`} value={campaignId} disabled={!shops.length} onChange={setCampaignId} options={[
          { label: "Все доступные магазины", value: 0 },
          ...shops.map((shop) => ({ label: `${shop.name || shop.campaign_id} - ${shop.model} - ${shop.campaign_id}`, value: shop.campaign_id })),
          ...(campaignId && !selectedShop ? [{ label: "Выбранный магазин недоступен", value: campaignId, disabled: true }] : []),
        ]} />
      </Form.Item>}
      {extraDate && <Form.Item label={extraDate.label} htmlFor={`${uid}-extra`}>
        <Input id={`${uid}-extra`} type={extraDate.type} value={extra}
          max={extraLimit} onChange={(event) => setExtra(event.target.value)} />
      </Form.Item>}
      {trialDay && period.end && <TrialDayNotice date={period.end} />}
      {closedReport && <DownloadHint>
        По умолчанию выбран последний закрытый месяц. Ozon возвращает готовые отчеты за выбранные даты.
        {mode === "trial" && " В пробном режиме будет запрошен один из них."}
      </DownloadHint>}
      <div className="marketplace-download-controls">
        <DownloadModeSelect mode={mode} onChange={setMode} />
        <Button type="primary" htmlType="submit" disabled={busy || !ready}>Получить данные</Button>
      </div>
    </Form>
  </div>;
}

function BatchDownload({ today, managementUrl, available, busy, onDownload }: {
  today: string; managementUrl: string; available: SourceCard[]; busy: boolean;
  onDownload: (parameters: object) => void;
}) {
  const { sourceLabels, connector } = useDefinition();
  const [mode, setMode] = useState<DownloadMode>("full");
  const [selectedPeriod, setPeriod] = useState<Period | null>(null);
  const [preview, setPreview] = useState<{ ref: string; notices?: PeriodNotice[]; error?: string }>();
  const defaults = completedDays(today);
  const period = selectedPeriod ?? defaults;
  const valid = validPeriod(period, defaults.end);
  const url = valid && available.length
    ? `${managementUrl}/download/preview?${new URLSearchParams({ mode, ...period })}` : "";
  const scope = available.map(({ source, model }) => `${source}:${model}`).join(",");
  const previewRef = `${url}|${scope}`;
  const currentPreview = preview?.ref === previewRef ? preview : undefined;

  useEffect(() => {
    if (!url) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const { notices } = await api<{ notices: PeriodNotice[] }>(url, { signal: controller.signal });
        if (!controller.signal.aborted) setPreview({ ref: previewRef, notices });
      } catch (error) {
        if (!controller.signal.aborted) setPreview({ ref: previewRef, error: (error as Error).message });
      }
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [url, previewRef]);

  const notices = new Map<string, string[]>();
  const trialDays = new Set<string>();
  let monthHint = "";
  for (const notice of currentPreview?.notices ?? []) {
    const actual = notice.period;
    if (mode === "trial" && actual && actual.start === actual.end && notice.reason === "Один день в пробном режиме.") {
      trialDays.add(actual.end);
      continue;
    }
    if (actual && connector === "ozon" && notice.source === "realization_postings") {
      monthHint = mode === "trial"
        ? "Для позаказного отчета Ozon в пробном режиме запрашивается один готовый отчет за последний закрытый календарный месяц."
        : "Позаказный отчет о реализации будет получен за последний закрытый календарный месяц.";
      continue;
    }
    if (actual && connector === "yandex" && notice.source === "realization") {
      monthHint = "Отчет по реализации Яндекс Маркета будет получен за последний закрытый календарный месяц.";
      continue;
    }
    const reason = displayMessage(notice.reason);
    const explanation = notice.period ? `${periodText(notice.period)}. ${reason}` : `Пропуск. ${reason}`;
    const sources = notices.get(explanation) ?? [];
    notices.set(explanation, [...sources, sourceLabels[notice.source] ?? notice.source]);
  }

  return <div className="module-stack">
    <form className="marketplace-download-controls marketplace-batch-controls" onSubmit={(event) => {
      event.preventDefault();
      if (!busy && currentPreview?.notices) onDownload({ mode, ...period });
    }}>
      <PeriodFields period={period} limit={defaults.end} onChange={setPeriod} batch />
      <DownloadModeSelect mode={mode} onChange={setMode} batch />
      <Button type="primary" htmlType="submit" disabled={busy || !currentPreview?.notices}>Получить все доступные данные</Button>
    </form>
    {currentPreview?.error && <Alert type="error" title={currentPreview.error} />}
    {(trialDays.size > 0 || monthHint || notices.size > 0) && <div className="marketplace-download-hints">
      {[...trialDays].map((date) => <TrialDayNotice key={date} date={date} />)}
      {monthHint && <DownloadHint>{monthHint}</DownloadHint>}
      {[...notices].map(([notice, sources]) => <DownloadHint key={notice}>{sources.join(", ")} - {notice}</DownloadHint>)}
    </div>}
  </div>;
}

function Diagnostics({ jobId, configuration }: { jobId: string | null; configuration: Configuration }) {
  const definition = useDefinition();
  const { endpoint, connector, name, scopedDownloads } = definition;
  const { message } = App.useApp();
  const today = useMoscowDay();
  const [downloadTarget, setDownloadTarget] = useState("");
  const [history, setHistory] = useState<History>({ items: [], total: 0 });
  const [historyPage, setHistoryPage] = useState<number>();
  const [expanded, setExpanded] = useState<readonly React.Key[]>(jobId ? [jobId] : []);
  const [historyError, setHistoryError] = useState("");
  const [lastConnection, setLastConnection] = useState(
    configuration.current_connection === undefined ? configuration.last_connection : configuration.current_connection,
  );
  const [historyRevision, setHistoryRevision] = useState(0);
  const [confirmDelete, setConfirmDelete] = useState<"all" | string[]>();
  const [clearing, setClearing] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const selectedRef = useRef(selected);
  const clearInFlight = useRef(false);
  const connection = useCurrentOperation("connection");
  const download = useCurrentOperation("downloads");
  const busy = connection.busy || download.busy;
  const currentDownload = download.request?.target === downloadTarget ? download.status.job : null;
  const batchResult = downloadTarget === "batch" ? currentDownload ?? download.completed.batch : download.completed.batch;
  const checkedConnection = connection.lastCheck ?? lastConnection;
  const revision = [connection.status.job?.finished_at, download.status.job?.finished_at].join(":");
  const management = useSourceSchedules(connector, revision);
  const sources = (management.sources ?? []).filter((row) => !definition.retiredSources?.has(row.source));
  const available = sources.filter((row) => row.available);
  const scheduled = available.flatMap((row) => row.schedule ? [row.schedule] : []);
  const enabled = scheduled.filter((row) => row.enabled).length;
  const allEnabled = scheduled.length > 0 && enabled === scheduled.length;
  const mixed = enabled > 0 && !allEnabled;
  const automaticState = !scheduled.length ? "Нет доступных регламентных заданий" : mixed ? "Часть регламентных заданий включена" :
    allEnabled ? "Все доступные регламентные задания включены" : "Все доступные регламентные задания выключены";
  const dailyTime = sources.find((row) => row.schedule)?.schedule?.window ?? "03:30";
  const next = scheduled.map((row) => row.next_at).filter(Boolean).sort()[0];
  const last = sources.flatMap((row) => [row.last_received_at, row.schedule?.last_success_at]).filter(Boolean).sort().at(-1);
  const activeSchedules = sources.map((row) => row.schedule?.operation?.id).filter(Boolean).join(",");
  const pageSelection = history.items.filter(selectable).map((row) => row.id);
  const selectedOnPage = pageSelection.filter((identifier) => selected.includes(identifier)).length;
  const deletingAll = confirmDelete === "all";

  useEffect(() => { selectedRef.current = selected; }, [selected]);

  useEffect(() => {
    if (jobId) {
      setExpanded([jobId]);
      setHistoryPage(undefined);
    }
  }, [jobId]);

  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    const anchor = historyPage === undefined && jobId ? `&anchor=${encodeURIComponent(jobId)}` : "";
    const offset = ((historyPage ?? 1) - 1) * historyPageSize;
    const url = `${endpoint}/history?offset=${offset}&limit=${historyPageSize}${anchor}`;
    async function refresh() {
      try {
        const data = await api<History>(url, { signal: controller.signal });
        if (controller.signal.aborted) return;
        const lastPage = Math.max(1, Math.ceil(data.total / historyPageSize));
        if (!anchor && (historyPage ?? 1) > lastPage) {
          setHistoryPage(lastPage);
          return;
        }
        setHistory(data);
        setHistoryError("");
        if (hasActiveHistory(data)) {
          timer = window.setTimeout(() => void refresh(), 1500);
        }
        const checked = selectedRef.current;
        if (checked.length) {
          const { ids } = await api<{ ids: string[] }>(`${endpoint}/history/selection`, {
            method: "POST", ...selectBody(checked), signal: controller.signal,
          });
          if (controller.signal.aborted) return;
          const verified = new Set(ids);
          const requested = new Set(checked);
          setSelected((previous) => previous.filter((id) => !requested.has(id) || verified.has(id)));
        }
      } catch (exception) {
        if (!controller.signal.aborted) {
          setHistoryError(exception instanceof Error ? exception.message : "Не удалось загрузить историю.");
        }
      }
    }
    void refresh();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [endpoint, historyPage, jobId, historyRevision, connection.request, download.request,
    connection.status.job?.finished_at, download.status.job?.finished_at, activeSchedules]);

  async function checkConnection() {
    if (busy || clearInFlight.current || !configuration.configured) return;
    if (await connection.submit()) setHistoryPage(1);
  }

  async function receive(target: string, options: object) {
    if (busy || clearInFlight.current || !configuration.configured) return;
    setDownloadTarget(target);
    const url = target === "batch" ? `${management.url}/download` : undefined;
    if (await download.submit(options, url, target)) setHistoryPage(1);
  }

  async function deleteHistory() {
    if (!confirmDelete || clearInFlight.current || (deletingAll && (busy || hasActiveHistory(history)))) return;
    clearInFlight.current = true;
    setClearing(true);
    try {
      const result = await api<ClearedHistory>(
        `${endpoint}/history${confirmDelete === "all" ? "" : "/selection"}`,
        { method: "DELETE", ...(confirmDelete === "all" ? {} : selectBody(confirmDelete)) },
      );
      const deleted = new Set(result.deleted_ids);
      const dropped = new Set([...deleted, ...(result.skipped_ids ?? [])]);
      connection.clearDeleted(deleted);
      download.clearDeleted(deleted);
      setLastConnection(result.current_connection === undefined ? result.last_connection : result.current_connection);
      setSelected((previous) => previous.filter((id) => !dropped.has(id)));
      setExpanded((previous) => deletingAll ? [] : previous.filter((id) => !deleted.has(String(id))));
      setHistoryPage(deletingAll ? 1 : historyPage ?? Math.floor((history.offset ?? 0) / historyPageSize) + 1);
      setHistory((previous) => ({
        ...previous,
        items: previous.items.filter((row) => !deleted.has(row.id)),
        total: Math.max(0, previous.total - deleted.size),
      }));
      const [path, query] = window.location.hash.split("?", 2);
      const parameters = new URLSearchParams(query);
      if (path === `#${definition.route}` && deleted.has(parameters.get("job") ?? "")) {
        parameters.delete("job");
        const remaining = parameters.toString();
        const hash = remaining ? `${path}?${remaining}` : path;
        window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search + hash);
        window.dispatchEvent(new HashChangeEvent("hashchange"));
      }
      if (result.warning) {
        const failed = result.failed ? ` Ошибки удаления файлов: ${result.failed}.` : "";
        message.warning(`Удалено операций: ${deleted.size}. ${result.warning}${failed}`, 10);
      } else if (deletingAll && result.failed) {
        message.error(`История очищена частично. Не удалось удалить файлы операций: ${result.failed}. Эти операции остались в истории.`);
      } else if (result.failed || result.skipped_ids?.length) {
        const failed = result.failed ? ` Ошибки удаления файлов: ${result.failed}.` : "";
        const skipped = result.skipped_ids?.length ? ` Операции недоступны для удаления: ${result.skipped_ids.length}.` : "";
        message.error(`Удалено операций: ${deleted.size}.${failed}${skipped}`);
      } else {
        message.success(deletingAll ? "История технических операций очищена." : "Выбранные операции удалены");
      }
    } catch (error) {
      message.error(`${deletingAll ? "Не удалось очистить историю." : "Не удалось удалить выбранные операции."} ${(error as Error).message}`);
    } finally {
      setHistoryRevision((value) => value + 1);
      setConfirmDelete(undefined);
      setClearing(false);
      clearInFlight.current = false;
    }
  }

  return (
    <div className="module-stack">
      <Card title="Управление источниками">
        <div className="module-stack">
          {management.error && <Alert type="error" title={management.error} />}
          {!management.sources && !management.error && <Spin aria-label="Загрузка источников" />}
          {management.sources && <AutomationFacts status={automaticState} view={{
            window: dailyTime, next_at: next, last_success_at: last,
          }} saveTime={management.saveTime} saving={management.saving} />}
          <Space wrap>
            <Switch aria-label="Автоматическое получение всех доступных источников" checked={allEnabled}
              disabled={!scheduled.length || management.saving} onChange={(value) => void management.toggle(null, value)} />
            <span>Автоматическое получение доступных источников</span>
            {mixed && <Button disabled={management.saving} onClick={() => void management.toggle(null, false)}>
              Выключить доступные регламентные задания
            </Button>}
          </Space>
          <Space wrap>
            <Button loading={connection.status.submitting} disabled={!configuration.configured || busy || clearing}
              onClick={() => void checkConnection()}>Проверить подключение</Button>
            <Tag variant="outlined" color={configuration.configured ? "success" : "error"}>
              {definition.statusText(configuration.configured)}
            </Tag>
            {definition.showKeyDetails && !configuration.configured && <span className="muted">{[
              configuration.client_id_configured === false && "Client ID Ozon",
              configuration.api_key_configured === false && "API-ключ Ozon",
            ].filter(Boolean).join(", ")}</span>}
          </Space>
          <OperationStatusBar {...connection.status} timeZone="Europe/Moscow" formatMessage={operationText} />
          <Connection result={checkedConnection} models={configuration.models} />
          <BatchDownload today={today} managementUrl={management.url} available={available}
            busy={!configuration.configured || busy || clearing} onDownload={(options) => void receive("batch", options)} />
          {(downloadTarget === "batch" || batchResult) && <>
            <OperationStatusBar {...(downloadTarget === "batch" ? { ...download.status, job: currentDownload } : { job: batchResult })}
              timeZone="Europe/Moscow" formatMessage={operationText} />
            {batchResult?.result?.kind === "download" && <Results key={batchResult.id}
              result={batchResult.result} id={batchResult.id} missingFiles={batchResult.missing_files} />}
          </>}
        </div>
      </Card>
      {sources.map((row) => {
        const key = `${row.source}:${row.model}`;
        const title = sourceTitle(row);
        const current = downloadTarget === key;
        const result = current ? currentDownload ?? download.completed[key] : download.completed[key];
        const active = history.items.find((entry) => (entry.status === "queued" || entry.status === "running") &&
          entry.trigger === "manual" && entry.summary?.sources?.length === 1 && entry.summary.sources.includes(row.source) &&
          (!row.model || entry.summary.shops?.includes(row.model.toUpperCase())));
        return <Collapse className="marketplace-source-card" key={key} items={[{ key, label: title, children: (
          <div className="module-stack">
            <SourceAutomation source={row} title={title} dailyTime={dailyTime} saving={management.saving}
              toggle={(scheduleKey, enabled) => void management.toggle(scheduleKey, enabled)} />
            <ManualSource row={row} today={today} check={checkedConnection} busy={busy || clearing}
              onDownload={(options) => void receive(key, options)} />
            {(current || active || result) && <div className="marketplace-source-result">
              <OperationStatusBar {...(current ? { ...download.status, job: currentDownload } : { job: active ?? result })}
                timeZone="Europe/Moscow" formatMessage={operationText} />
              {result?.result?.kind === "download" && <Results key={result.id}
                result={result.result} id={result.id} missingFiles={result.missing_files} />}
            </div>}
          </div>
        ) }]} />;
      })}
      <Card className="wb-history-card" title="История технических операций" extra={
        <div className="wb-history-actions">
          <Button icon={<DeleteOutlined aria-hidden="true" />} onClick={() => setConfirmDelete(selected)}
            disabled={!selected.length || clearing}>
            Удалить выбранные{selected.length ? ` (${selected.length})` : ""}
          </Button>
          <Button icon={<DeleteOutlined aria-hidden="true" />} onClick={() => setConfirmDelete("all")}
            disabled={!history.total || busy || clearing || hasActiveHistory(history)}>
            Очистить историю
          </Button>
        </div>
      }>
        {historyError && <Alert type="error" title={historyError} />}
        <Table<HistoryRow>
          size="small"
          rowKey="id"
          scroll={{ x: 1200 }}
          dataSource={history.items}
          locale={{ emptyText: "Сохраненных операций пока нет" }}
          pagination={{
            current: historyPage ?? Math.floor((history.offset ?? 0) / historyPageSize) + 1,
            total: history.total, pageSize: historyPageSize, showSizeChanger: false, onChange: setHistoryPage,
          }}
          expandable={{
            fixed: "start",
            expandedRowKeys: expanded,
            onExpandedRowsChange: setExpanded,
            expandedRowRender: (row) => {
              if (!expanded.includes(row.id)) return null;
              if (row.status === "queued" || row.status === "running") {
                return <OperationStatusBar job={row} timeZone="Europe/Moscow" formatMessage={operationText} />;
              }
              return <HistoryDetails id={row.id} updatedAt={row.finished_at} />;
            },
            expandIcon: ({ expanded: open, onExpand, record }) => (
              <Button size="small" type="text" aria-expanded={open}
                aria-label={open ? "Свернуть детали операции" : "Раскрыть детали операции"}
                onClick={(event) => onExpand(record, event)}>{open ? "−" : "+"}</Button>
            ),
          }}
          columns={[
            { title: "Дата", width: 152, render: (_, row) => time(row.created_at) },
            { title: "Операция", width: 175, render: (_, row) =>
              row.trigger === "control" ? "Контрольное получение" :
              row.trigger === "automatic" ? "Автоматическое получение" :
                row.trigger === "manual_batch" ? `Массовое получение${row.mode === "trial" ? " - пробное" : row.mode === "full" ? " - полное" : ""}` :
                row.kind === "connection" ? "Проверка подключения" :
                row.mode === "trial" ? "Пробное получение" : row.mode === "full" ? "Полное получение" : "Получение данных" },
            { title: "Источники", width: 245, render: (_, row) => <HistorySources summary={row.summary} /> },
            ...(scopedDownloads || definition.modelDownloads ? [{ title: "Область", width: 130, render: (_: unknown, row: HistoryRow) => {
              const names = row.summary?.shops;
              if (definition.modelDownloads) return names?.join(" и ") || "-";
              return names?.length ? <Tooltip title={names.join(", ")} trigger={["hover", "focus", "click"]}>
                <span tabIndex={0} className="wb-history-text">{names[0]}{names.length > 1 && ` +${names.length - 1}`}</span>
              </Tooltip> : "-";
            } }] : []),
            { title: "Период", width: 240, render: (_, row) => <HistoryPeriod summary={row.summary} /> },
            { title: "Записей", width: 96, align: "right", render: (_, row) =>
              row.summary?.records == null ? "-" : historyNumber.format(row.summary.records) },
            { title: "Длительность", width: 113, render: (_, row) => historyDuration(row.summary?.duration_seconds) },
            { title: "Статус", width: 137, render: (_, row) => <HistoryStatus row={row} /> },
            {
              width: 44, align: "center", fixed: "end",
              title: <Checkbox aria-label="Выбрать все операции текущей страницы"
                disabled={!pageSelection.length || clearing}
                checked={pageSelection.length > 0 && selectedOnPage === pageSelection.length}
                indeterminate={selectedOnPage > 0 && selectedOnPage < pageSelection.length}
                onChange={({ target }) => setSelected((previous) => target.checked
                  ? [...new Set([...previous, ...pageSelection])]
                  : previous.filter((id) => !pageSelection.includes(id)))} />,
              render: (_, row) => <Checkbox
                aria-label={`Выбрать операцию ${time(row.created_at)}`}
                disabled={!selectable(row) || clearing}
                checked={selected.includes(row.id)}
                onChange={({ target }) => setSelected((previous) => target.checked
                  ? [...previous, row.id] : previous.filter((id) => id !== row.id))} />,
            },
          ]}
        />
      </Card>
      <Modal
        open={!!confirmDelete}
        title={deletingAll ? "Очистить историю технических операций и удалить связанные результаты?" : `Удалить выбранные операции и их результаты (${confirmDelete?.length ?? 0})?`}
        okText={deletingAll ? "Очистить" : "Удалить"}
        cancelText="Отмена"
        okButtonProps={{ danger: true, disabled: deletingAll && (busy || hasActiveHistory(history)) }}
        cancelButtonProps={{ disabled: clearing }}
        confirmLoading={clearing}
        closable={!clearing}
        keyboard={!clearing}
        mask={{ closable: !clearing }}
        onOk={deleteHistory}
        onCancel={() => { if (!clearInFlight.current) setConfirmDelete(undefined); }}
      >
        {deletingAll
          ? <p>Все завершенные технические операции {name} и связанные с ними исходные выгрузки и сохраненные результаты будут удалены. Отменить это действие невозможно.</p>
          : <p>Выбранные операции {name} ({confirmDelete?.length ?? 0}) и связанные с ними исходные выгрузки и сохраненные результаты будут удалены. Отменить это действие невозможно.</p>}
      </Modal>
    </div>
  );
}

export function MarketplaceDiagnosticsPage({ jobId, definition }: { jobId: string | null; definition: DiagnosticsDefinition }) {
  const { description, endpoint, name, title } = definition;
  const [configuration, setConfiguration] = useState<Configuration | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "disabled" | "error">("loading");
  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    void api<{ enabled: boolean }>(`${endpoint}/availability`, options)
      .then(async ({ enabled }) => {
        if (!enabled) { setState("disabled"); return; }
        const data = await api<Configuration>(`${endpoint}/status`, options);
        setConfiguration(data);
        setState("ready");
      })
      .catch(() => { if (!controller.signal.aborted) setState("error"); });
    return () => controller.abort();
  }, [endpoint]);
  return (
    <DefinitionContext.Provider value={definition}>
      <PageHeader title={title} department="Администрирование"
        parents={[{ title: marketplaceApiTitle, href: `#${marketplaceApiRoute}` }]}
        description={description} />
      {state === "loading" && <Spin aria-label={`Загрузка настройки ${name}`} />}
      {state === "disabled" && <Alert type="info" title={`Диагностика ${name} недоступна в этой среде.`} />}
      {state === "error" && <Alert type="error" title={`Не удалось загрузить настройку ${name}.`} />}
      {state === "ready" && configuration && <Diagnostics key={endpoint} jobId={jobId} configuration={configuration} />}
    </DefinitionContext.Provider>
  );
}
