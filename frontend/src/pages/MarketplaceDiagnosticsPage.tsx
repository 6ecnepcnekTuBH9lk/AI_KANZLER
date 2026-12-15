import { createContext, useContext, useEffect, useRef, useState, type CSSProperties } from "react";
import { Alert, App, Button, Card, Checkbox, Dropdown, Form, Input, Modal, Radio, Select, Space, Spin, Table, Tag, Tooltip } from "antd";
import { DeleteOutlined, DownloadOutlined } from "@ant-design/icons";
import { api, stateNames, type Job } from "../api";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { PageHeader } from "../app/PageHeader";

export type DiagnosticsDefinition = {
  name: string;
  title: string;
  route: string;
  endpoint: string;
  sourceLabels: Record<string, string>;
  dateSources: ReadonlySet<string>;
  categoryLabels: Record<string, string>;
  statusText: (configured: boolean) => string;
  financePeriod?: boolean;
  showKeyDetails?: boolean;
  showResponseCount?: boolean;
  sourceRows?: number;
  connectionName?: string;
  modelDownloads?: Record<string, readonly FulfillmentModel[]>;
  supplementarySources?: ReadonlySet<string>;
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
  return value.replaceAll("\u0451", "е").replaceAll("\u0401", "Е");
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
  client_id_configured?: boolean; api_key_configured?: boolean;
  models?: Record<FulfillmentModel, boolean>;
} & Partial<Record<DateField, string>>;
type Period = { start: string; end: string };
type HistorySummary = {
  sources?: Source[]; categories?: number; periods?: Period[]; selected_period?: Period | null;
  snapshot?: boolean; records?: number | null; duration_seconds: number | null;
  shops?: string[];
};
type HistoryRow = Omit<Operation, "result"> & { kind?: string; outcome?: Download["outcome"]; summary?: HistorySummary };
type History = { items: HistoryRow[]; total: number; offset?: number; active?: number };
type ClearedHistory = {
  deleted_ids: string[]; failed: number; failed_ids?: string[]; skipped_ids?: string[]; last_connection: Check | null;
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
  .map((value) => historyDate.format(new Date(value))).join(" — ");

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
  if (!sources.length) return "—";
  const labels = sources.map((source) => sourceLabels[source]);
  const short = sources.slice(0, 2).map((source) => ({
    stocks_wb: "Остатки WB", stocks_seller: "Остатки продавца",
  } as Partial<Record<Source, string>>)[source] ?? sourceLabels[source]).join(", ");
  return <Tooltip title={labels.join(", ")} trigger={["hover", "focus", "click"]}><span tabIndex={0} className="wb-history-text">
    {short}{sources.length > 2 ? ` +${sources.length - 2}` : ""}
  </span></Tooltip>;
}

function HistoryPeriod({ summary }: { summary?: HistorySummary }) {
  if (!summary) return "—";
  const periods = summary.periods?.map(periodText) ?? [];
  const description = [periods.join(" / "), summary.snapshot ? periods.length ? "снимок" : "Снимок" : ""]
    .filter(Boolean).join(" + ");
  const selected = summary.selected_period ? periodText(summary.selected_period) : undefined;
  const title = selected && !periods.includes(selected) ? `${description}. Выбранный период: ${selected}.` : description;
  return description ? <Tooltip title={title} trigger={["hover", "focus", "click"]}><span tabIndex={0} className="wb-history-text">{description}</span></Tooltip> : "—";
}

function historyDuration(seconds?: number | null) {
  if (seconds == null) return "—";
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

function Connection({ result, models }: { result: Check | null; models?: Configuration["models"] }) {
  const { categoryLabels, showKeyDetails, scopedDownloads, modelDownloads } = useDefinition();
  if (modelDownloads) {
    const records: ModelCheck[] = result?.checks ?? fulfillmentModels.map((model) => ({
      model: model.toUpperCase(), configured: Boolean(models?.[model]), auth: "not_checked", data: "not_checked",
    }));
    const states: Record<string, string> = { ok: "Подтвержден", failed: "Ошибка", not_checked: "Не проверено", not_configured: "Не настроено" };
    return <Table<ModelCheck> size="small" rowKey="model" pagination={false} scroll={{ x: 680 }} dataSource={records}
      columns={[
        { title: "Модель", dataIndex: "model" },
        { title: "Реквизиты", render: (_, row) => row.configured ? "Настроены" : "Не настроены" },
        { title: "Seller ID", render: (_, row) => row.seller_id ?? "—" },
        { title: "Авторизация", render: (_, row) => states[row.auth] },
        { title: "Доступ к данным", render: (_, row) => states[row.data] },
        { title: "HTTP", render: (_, row) => row.http_status ?? "—" },
        { title: "Дата проверки", render: (_, row) => row.checked_at ? time(row.checked_at) : "—" },
      ]} />;
  }
  return (
    <>
    {showKeyDetails && result?.categories.authorization?.code === "connected" && (
      <Space wrap>
        <span>Роли: {result.roles?.length ? result.roles.join(", ") : "нет сведений"}</span>
        <Tag variant="outlined" color={result.key_state === "expired" ? "error" : result.key_state === "expiring" ? "warning" : undefined}>
          {result.expires_at
            ? `${result.key_state === "expired" ? "Срок действия ключа" : "Ключ действует до"} ${time(result.expires_at)}`
            : "Срок действия ключа неизвестен"}
          {result.key_state === "expiring" && " · скоро истекает"}
          {result.key_state === "expired" && " · истек"}
        </Tag>
      </Space>
    )}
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
        { title: "Состояние", render: (_, row) => operationText(row.diagnostic?.message ?? row.diagnostic?.diagnostic?.message ??
          ({ ok: "Доступ подтвержден", declared: "Заявлен в доступах ключа", forbidden: "Доступ запрещен",
            failed: "Ошибка проверки" } as Record<string, string>)[row.diagnostic?.status ?? ""] ?? "Не проверено") },
        { title: "HTTP", render: (_, row) => row.diagnostic?.http_status ?? "-" },
        { title: "Дата проверки", render: (_, row) => row.diagnostic ? time(row.diagnostic.checked_at) : "-" },
      ]}
    />
    {scopedDownloads && <>
      <h3 className="marketplace-shops-heading">Обнаруженные магазины</h3>
      <Table<Shop> size="small" rowKey="campaign_id" pagination={(result?.shops?.length ?? 0) > 10 ? { pageSize: 10 } : false}
        scroll={{ x: 520 }} dataSource={result?.shops ?? []} columns={[
          { title: "Магазин", dataIndex: "name", render: (name: string) => name || "—" },
          { title: "Модель реализации", dataIndex: "model", render: (model: string) => model || "—" },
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
            { title: "Период", render: (_, row) => row.period ? `${day(row.period.start)} – ${day(row.period.end)}` : "Снимок" },
            { title: "Записей", dataIndex: "records", render: (count: number | null) => count ?? "—" },
            { title: "Страниц", dataIndex: "pages", render: (count: number, row) =>
              scopedDownloads && row.reports_downloaded !== undefined ? "—" : count },
            ...(showResponseCount ? [
              { title: "Ответов", dataIndex: scopedDownloads || rowUsesModel ? "http_responses" : "saved_responses" },
              ...(scopedDownloads ? [{ title: "Отчетов", dataIndex: "reports_downloaded",
                render: (count: number | undefined) => count ?? "—" }] : []),
              { title: "Размер", render: (_: unknown, row: SourceResult) => row.bytes == null ? "—" :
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
                const sheet = archives.flatMap((archive) => archive.members ?? []).find((member) => member.preview);
                return (row.download || !!archives.length) && (
                <Space wrap={Boolean(scopedDownloads)}>
                  {row.download && !missingFiles.includes(`${row.source}.preview.json`) &&
                    <Button size="small" onClick={() => void showPreview(row.source, sheet?.filename)}>Просмотр</Button>}
                  {row.download && !missingFiles.includes(`${row.source}.json`) &&
                    <Button size="small" icon={<DownloadOutlined aria-hidden="true" />} href={`${base}/${row.source}`}>Скачать JSON</Button>}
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
              label: previewSheets.length > 1 ? `${sheet.name} · ${sheet.report}` : sheet.name,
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
  if (detail.result?.kind === "connection") return <Connection result={detail.result} />;
  if (detail.result?.kind === "download") {
    return <Results result={detail.result} id={id} missingFiles={detail.missing_files} compact />;
  }
  return <p role="status">{detail.error?.message || detail.message}</p>;
}

function useCurrentOperation(kind: "connection" | "downloads") {
  const { endpoint } = useDefinition();
  const [request, setRequest] = useState<{ id: string }>();
  const [job, setJob] = useState<Operation | null>(null);
  const [lastCheck, setLastCheck] = useState<{ id: string; result: Check }>();
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const loading = Boolean(request && !job && !error);
  const busy = submitting || loading || (!error && (job?.status === "queued" || job?.status === "running"));

  useEffect(() => {
    if (!request) return;
    const { id } = request;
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

  async function submit(parameters?: object) {
    setError("");
    setSubmitting(true);
    try {
      const result = await api<{ id: string }>(`${endpoint}/${kind}`, {
        method: "POST",
        ...(parameters && {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(parameters),
        }),
      });
      setJob(null);
      setRequest(result);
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
    if (!request || !deleted.has(request.id)) return;
    setRequest(undefined);
    setJob(null);
    setError("");
  }

  return { status: { job, error, submitting, loading }, request, busy, lastCheck: lastCheck?.result, submit, clearDeleted };
}

function Diagnostics({ jobId, configuration }: { jobId: string | null; configuration: Configuration }) {
  const definition = useDefinition();
  const { endpoint, dateSources, sourceLabels, name, sourceRows, scopedDownloads, supplementarySources } = definition;
  const { message } = App.useApp();
  const [sources, setSources] = useState<Source[]>(["products"]);
  const [mode, setMode] = useState<"trial" | "full">("trial");
  const [start, setStart] = useState(configuration.start);
  const [end, setEnd] = useState(configuration.end);
  const [financePeriod, setFinancePeriod] = useState("weekly");
  const [campaignId, setCampaignId] = useState(0);
  const [fulfillment, setFulfillment] = useState<"both" | FulfillmentModel>("both");
  const configuredModels = fulfillmentModels.filter((model) => configuration.models?.[model]);
  const selectedModels = configuredModels.filter((model) => fulfillment === "both" || model === fulfillment);
  const [extraDates, setExtraDates] = useState<Partial<Record<DateField, string>>>({
    stocks_date: configuration.stocks_date, report_month: configuration.report_month,
    turnover_date: configuration.turnover_date,
  });
  const [history, setHistory] = useState<History>({ items: [], total: 0 });
  const [historyPage, setHistoryPage] = useState<number>();
  const [expanded, setExpanded] = useState<readonly React.Key[]>(jobId ? [jobId] : []);
  const [historyError, setHistoryError] = useState("");
  const [lastConnection, setLastConnection] = useState(configuration.last_connection);
  const [historyRevision, setHistoryRevision] = useState(0);
  const [confirmDelete, setConfirmDelete] = useState<"all" | string[]>();
  const [clearing, setClearing] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const selectedRef = useRef(selected);
  const clearInFlight = useRef(false);
  const connection = useCurrentOperation("connection");
  const download = useCurrentOperation("downloads");
  const busy = connection.busy || download.busy;
  const currentDownload = download.status.job;
  const checkedConnection = connection.lastCheck ?? lastConnection;
  const discoveredShops = checkedConnection?.shops ?? [];
  const shops = discoveredShops.filter(shopAvailable);
  const selectedShop = shops.find((shop) => shop.campaign_id === campaignId);
  const selectedShops = campaignId === 0 ? shops : selectedShop ? [selectedShop] : [];
  const unsupported = (source: Source, scope = selectedShops) => {
    if (definition.modelDownloads) {
      const supported = definition.modelDownloads[source] ?? fulfillmentModels;
      return !selectedModels.some((model) => supported.includes(model));
    }
    const models = scopedDownloads?.supportedModels[source];
    return Boolean(models && !scope.some((shop) => models.includes(shop.model)));
  };
  const sourceAccess = (source: Source) => {
    const models = scopedDownloads?.supportedModels[source];
    const blockedModels = discoveredShops.filter((shop) =>
      models?.includes(shop.model) && !shopAvailable(shop) && (!campaignId || campaignId === shop.campaign_id));
    const reasons = [...new Set(blockedModels.map(shopAccessLabel))];
    return reasons.length ? `Доступ к API подходящих магазинов закрыт. ${reasons.join(", ")}.` :
      "Источник недоступен для выбранных моделей магазинов.";
  };
  const changeCampaign = (identifier: number) => {
    const scope = identifier ? shops.filter((shop) => shop.campaign_id === identifier) : shops;
    setCampaignId(identifier);
    setSources((previous) => previous.filter((source) => !unsupported(source, scope)));
  };
  const appliedSources = sources.filter((source) => !unsupported(source));
  const activeDates = scopedDownloads?.dates.filter(({ source }) => appliedSources.includes(source)) ?? [];
  const usesDates = appliedSources.some((source) => dateSources.has(source));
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
    connection.status.job?.finished_at, download.status.job?.finished_at]);

  async function submit(kind: "connection" | "downloads") {
    if (busy || clearInFlight.current || !configuration.configured) return;
    if (kind === "downloads" && (!appliedSources.length || (scopedDownloads && !selectedShops.length))) return;
    const submitted = kind === "connection"
      ? await connection.submit()
      : await download.submit({
          sources: appliedSources, mode,
          ...(usesDates ? { start, end } : {}),
          ...(definition.financePeriod && sources.includes("finance") ? { finance_period: financePeriod } : {}),
          ...(selectedShop ? { campaign_ids: [selectedShop.campaign_id] } : {}),
          ...(definition.modelDownloads ? { models: selectedModels } : {}),
          ...Object.fromEntries(activeDates.map(({ field }) => [field, extraDates[field]])),
        });
    if (submitted) setHistoryPage(1);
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
      setLastConnection(result.last_connection);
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
      if (deletingAll && result.failed) {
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
      <Card title={`Подключение к ${definition.connectionName ?? name}`}>
        <div className="module-stack">
          <Space wrap>
            <Button loading={connection.status.submitting} disabled={!configuration.configured || busy || clearing}
              onClick={() => void submit("connection")}>Проверить подключение</Button>
            <Tag variant="outlined" color={configuration.configured ? "success" : "error"}>
              {definition.statusText(configuration.configured)}
            </Tag>
            {definition.showKeyDetails && !configuration.configured && (
              <span className="muted">{[
                configuration.client_id_configured === false && "Client ID Ozon",
                configuration.api_key_configured === false && "API-ключ Ozon",
              ].filter(Boolean).join(", ")}</span>
            )}
          </Space>
          <Connection result={checkedConnection} models={configuration.models} />
        </div>
      </Card>
      <OperationStatusBar {...connection.status} timeZone="Europe/Moscow" formatMessage={operationText} />
      <Card title="Получение данных">
        <Form layout="vertical" onFinish={() => void submit("downloads")}>
          <Form.Item label={<span className="wb-form-label">Режим</span>}>
            <Radio.Group value={mode} onChange={(event) => setMode(event.target.value)}>
              <Radio value="trial">Пробное получение</Radio>
              <Radio value="full">Полное получение</Radio>
            </Radio.Group>
          </Form.Item>
          {definition.modelDownloads && <Form.Item label="Модель реализации" htmlFor="marketplace-fulfillment">
            <Select id="marketplace-fulfillment" value={configuredModels.length === 1 ? configuredModels[0] : fulfillment}
              disabled={!configuredModels.length} onChange={(value: "both" | FulfillmentModel) => {
                setFulfillment(value);
                const next = configuredModels.filter((model) => value === "both" || value === model);
                setSources((previous) => previous.filter((source) => next.some((model) =>
                  (definition.modelDownloads?.[source] ?? fulfillmentModels).includes(model))));
              }} options={[
                { label: "FBO и FBS", value: "both", disabled: configuredModels.length < 2 },
                ...fulfillmentModels.map((model) => ({ label: model.toUpperCase(), value: model, disabled: !configuredModels.includes(model) })),
              ]} />
          </Form.Item>}
          {scopedDownloads && (
            <Form.Item className="marketplace-shop-select" label="Магазины" htmlFor="marketplace-campaign">
              <Select id="marketplace-campaign" value={campaignId}
                disabled={!shops.length} onChange={changeCampaign} options={[
                  { label: "Все доступные магазины", value: 0 },
                  ...shops.map((shop) => ({ label: `${shop.name || shop.campaign_id} · ${shop.model} · ${shop.campaign_id}`, value: shop.campaign_id })),
                  ...(campaignId && !selectedShop ? [{ label: "Выбранный магазин недоступен", value: campaignId, disabled: true }] : []),
                ]} />
              {!shops.length && configuration.configured && <span>{discoveredShops.length
                ? "Среди обнаруженных магазинов нет доступных по API."
                : "Сначала проверьте подключение."}</span>}
            </Form.Item>
          )}
          <Form.Item label={<span className="wb-form-label">Источники</span>}>
            <Checkbox.Group className="wb-source-options" style={{ "--source-rows": sourceRows } as CSSProperties}
              value={appliedSources.filter((source) => !supplementarySources?.has(source))}
              onChange={(next) => setSources([...next, ...appliedSources.filter((source) => supplementarySources?.has(source))])}>
              {Object.entries(sourceLabels).filter(([source]) => !supplementarySources?.has(source)).map(([source, label]) => (
                <Checkbox key={source} value={source} disabled={unsupported(source)}
                  title={unsupported(source) ? sourceAccess(source) : undefined}>{label}</Checkbox>
              ))}
            </Checkbox.Group>
          </Form.Item>
          {supplementarySources && <Form.Item label="Дополнительные источники">
            <Checkbox.Group value={appliedSources.filter((source) => supplementarySources.has(source))}
              onChange={(next) => setSources([...appliedSources.filter((source) => !supplementarySources.has(source)), ...next])}>
              {Object.entries(sourceLabels).filter(([source]) => supplementarySources.has(source)).map(([source, label]) => (
                <Checkbox key={source} value={source} disabled={unsupported(source)}
                  title={unsupported(source) ? sourceAccess(source) : undefined}>{label}</Checkbox>
              ))}
            </Checkbox.Group>
          </Form.Item>}
          <div className="wb-period-actions">
            <div className="wb-date-pair">
              <label htmlFor="wb-start">Начало периода:</label>
              <Input id="wb-start" type="date" value={start} max={end || configuration.end} disabled={!usesDates} onChange={(e) => setStart(e.target.value)} />
              <label htmlFor="wb-end">Конец периода:</label>
              <Input id="wb-end" type="date" value={end} min={start} max={configuration.end} disabled={!usesDates} onChange={(e) => setEnd(e.target.value)} />
            </div>
            <Button type="primary" htmlType="submit" disabled={
              !configuration.configured || busy || clearing || !appliedSources.length ||
              Boolean(scopedDownloads && !selectedShops.length) || activeDates.some(({ field }) => !extraDates[field]) ||
              (usesDates && (!start || !end || start > end || end > configuration.end))
            }>Получить данные</Button>
          </div>
          {activeDates.map(({ field, label, type }) => (
            <Form.Item key={field} className="wb-finance-period" label={label} htmlFor={`marketplace-${field}`}>
              <Input id={`marketplace-${field}`} type={type}
                max={type === "month" ? configuration.report_month : configuration.end}
                value={extraDates[field] ?? ""} onChange={(event) =>
                  setExtraDates({ ...extraDates, [field]: event.target.value })} />
            </Form.Item>
          ))}
          {definition.financePeriod && sources.includes("finance") && (
            <Form.Item className="wb-finance-period" label="Тип финансового отчета" htmlFor="wb-finance-period">
              <Select id="wb-finance-period" value={financePeriod} onChange={setFinancePeriod} options={[
                { value: "weekly", label: "Еженедельный" }, { value: "daily", label: "Ежедневный" },
              ]} />
            </Form.Item>
          )}
        </Form>
      </Card>
      <OperationStatusBar {...download.status} timeZone="Europe/Moscow" formatMessage={operationText} />
      {currentDownload?.result?.kind === "download" && (
        <Results key={currentDownload.id} result={currentDownload.result} id={currentDownload.id}
          missingFiles={currentDownload.missing_files} />
      )}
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
              ({ download: "Получение данных", connection: "Проверка подключения" })[row.kind as "download" | "connection"] ?? row.title },
            { title: "Источники", width: 245, render: (_, row) => <HistorySources summary={row.summary} /> },
            ...(scopedDownloads || definition.modelDownloads ? [{ title: "Область", width: 130, render: (_: unknown, row: HistoryRow) => {
              const names = row.summary?.shops;
              if (definition.modelDownloads) return names?.join(" и ") || "—";
              return names?.length ? <Tooltip title={names.join(", ")} trigger={["hover", "focus", "click"]}>
                <span tabIndex={0} className="wb-history-text">{names[0]}{names.length > 1 && ` +${names.length - 1}`}</span>
              </Tooltip> : "—";
            } }] : []),
            { title: "Период", width: 240, render: (_, row) => <HistoryPeriod summary={row.summary} /> },
            { title: "Записей", width: 96, align: "right", render: (_, row) =>
              row.summary?.records == null ? "—" : historyNumber.format(row.summary.records) },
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
        title={deletingAll ? "Очистить историю технических операций?" : "Удалить выбранные операции?"}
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
          ? <p>Все завершенные технические операции {name} и связанные с ними сохраненные результаты будут удалены. Отменить это действие невозможно.</p>
          : <p>Выбранные операции {name} ({confirmDelete?.length ?? 0}) и связанные с ними сохраненные результаты будут удалены. Отменить это действие невозможно.</p>}
      </Modal>
    </div>
  );
}

export function MarketplaceDiagnosticsPage({ jobId, definition }: { jobId: string | null; definition: DiagnosticsDefinition }) {
  const { endpoint, name, title } = definition;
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
      <PageHeader title={title} department="Администрирование" description={`Получение данных ${name} для последующего анализа продаж.`} />
      {state === "loading" && <Spin aria-label={`Загрузка настройки ${name}`} />}
      {state === "disabled" && <Alert type="info" title={`Диагностика ${name} недоступна в этой среде.`} />}
      {state === "error" && <Alert type="error" title={`Не удалось загрузить настройку ${name}.`} />}
      {state === "ready" && configuration && <Diagnostics jobId={jobId} configuration={configuration} />}
    </DefinitionContext.Provider>
  );
}
