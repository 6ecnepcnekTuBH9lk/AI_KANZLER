import { ArrowRightOutlined, DownloadOutlined } from "@ant-design/icons";
import { Alert, Button, Card, Select, Spin } from "antd";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type ComponentProps,
  type ComponentType,
  type ReactNode,
} from "react";
import { api, isRunning, type Job } from "../api";
import { ModuleEmptyState } from "../app/ModuleEmptyState";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { PageHeader } from "../app/PageHeader";
import { stockKpiRoute } from "../config/modules";
import {
  freshness,
  month,
  preservePeriod,
  type Format,
  type Period,
  type Source as CorporateSource,
} from "./corporateGmroi";

type StockSource = Omit<CorporateSource, "target"> & { base?: string };
type Dates = Period & { base?: string };
type SourceStatus<S> = S | { available: false; code: string; message: string };
type StockAnalysis<S> = { source: S; period: Period };
type Config<S extends StockSource, A extends StockAnalysis<S>> = {
  module: Job["module"];
  endpoint: string;
  route: string;
  title: string;
  description: string;
  historyError: string;
  Results: ComponentType<{ data: A }>;
  sourceDetails?: (source: S) => ReactNode;
  baseDate?: boolean;
  refreshLabel?: string;
  analysisOptions?: (source: S) => object;
  savedOptions?: (data: A) => object;
  historyDetails?: (data: A) => ReactNode;
};

const formats = [
  ["xlsx", "Скачать Excel"],
  ["docx", "Скачать Word"],
] as const;
const reportUrl = (endpoint: string, id: string, format: Format) =>
  endpoint + "/runs/" + encodeURIComponent(id) + "/export/" + format;
const jobUrl = (id: string) => "/api/jobs/" + encodeURIComponent(id);

function post<T>(url: string, body: object, signal: AbortSignal) {
  return api<T>(url, {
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

function DownloadButtons({
  options,
}: {
  options: (format: Format) => ComponentProps<typeof Button>;
}) {
  return (
    <div className="gmroi-downloads">
      {formats.map(([format, label]) => (
        <Button
          key={format}
          type="primary"
          icon={<DownloadOutlined aria-hidden="true" />}
          {...options(format)}
        >
          {label}
        </Button>
      ))}
    </div>
  );
}

function Heading({
  route,
  title,
  description,
  historical = false,
}: {
  route: string;
  title: string;
  description: string;
  historical?: boolean;
}) {
  return (
    <PageHeader
      title={title}
      department="KPI запаса"
      description={description}
      action={
        <Button
          href={historical ? route : "#" + stockKpiRoute}
          icon={<ArrowRightOutlined aria-hidden="true" />}
        >
          {historical ? "К актуальным данным" : "Вернуться к KPI запаса"}
        </Button>
      }
    />
  );
}

type Catalog<S> = {
  revision: number;
  status: SourceStatus<S>;
  period?: Dates;
  replacedBase?: string;
};
type Loaded<A> = { key: string; data?: A; error?: string };

function loadingCatalog<S extends StockSource>(
  revision: number,
  status: SourceStatus<S>,
  previous: Catalog<S> | undefined,
  baseDate: boolean,
): Catalog<S> {
  if (!status.available) return { ...previous, revision, status };
  const period: Dates = preservePeriod(
    previous?.period,
    previous?.status.available ? previous.status : undefined,
    status,
  );
  if (!baseDate) return { revision, status, period };
  const oldBase = previous?.period?.base;
  const removed = oldBase && !status.dates.includes(oldBase);
  period.base = oldBase && !removed ? oldBase : status.first;
  if (period.base > period.last) period.last = period.base;
  return {
    revision,
    status,
    period,
    replacedBase: removed ? oldBase : previous?.replacedBase,
  };
}

function validDate(field: keyof Dates, value: string, dates: Dates) {
  if (field === "last")
    return value >= dates.first && (!dates.base || value >= dates.base);
  return value <= dates.last;
}

function Loading() {
  return (
    <div
      className="gmroi-loading"
      role="status"
      aria-label="Загрузка аналитики"
    >
      <Spin />
    </div>
  );
}

const periodFields: [keyof Dates, string][] = [
  ["first", "Начало периода"],
  ["last", "Конец периода"],
];
const baseField: [keyof Dates, string] = ["base", "Базовая дата"];

function Live<S extends StockSource, A extends StockAnalysis<S>>({
  config,
}: {
  config: Config<S, A>;
}) {
  const { endpoint, Results, sourceDetails, baseDate = false } = config;
  const fieldId = useId();
  const [revision, setRevision] = useState(0);
  const [catalog, setCatalog] = useState<Catalog<S>>();
  const [loaded, setLoaded] = useState<Loaded<A>>();
  const [pending, setPending] = useState<Format[]>([]);
  const [job, setJob] = useState<Job | null>(null);
  const [reportError, setReportError] = useState("");
  const requests = useRef(new Map<Format, AbortController>());

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    api<SourceStatus<S>>(endpoint + "/source", { signal })
      .then((status) => {
        if (signal.aborted) return;
        setCatalog((previous) =>
          loadingCatalog(revision, status, previous, baseDate),
        );
      })
      .catch((error: Error) => {
        if (!signal.aborted)
          setCatalog((previous) => ({
            ...previous,
            revision,
            status: {
              available: false,
              code: "request_failed",
              message: error.message,
            },
            period: previous?.period,
          }));
      });
    return () => controller.abort();
  }, [baseDate, endpoint, revision]);

  const currentCatalog = catalog?.revision === revision ? catalog : undefined;
  const source = currentCatalog?.status.available
    ? currentCatalog.status
    : undefined;
  const dates = currentCatalog?.period;
  const first = dates?.first;
  const last = dates?.last;
  const base = dates?.base;
  const version = source?.version;
  const options = JSON.stringify(
    (source && config.analysisOptions?.(source)) || {},
  );
  const key =
    version && first && last
      ? [revision, version, first, last, base, options].join("/")
      : undefined;

  useEffect(() => {
    if (!key || !version || !first || !last) return;
    const controller = new AbortController();
    const { signal } = controller;
    post<A>(
      endpoint + "/analysis",
      { first, last, base, ...JSON.parse(options) },
      signal,
    )
      .then((data) => {
        if (signal.aborted) return;
        if (
          data.source.version !== version ||
          (base && data.source.base !== base)
        ) {
          setLoaded({
            key,
            error: "Выгрузка изменилась. Нажмите «Обновить данные».",
          });
        } else {
          setLoaded({ key, data });
        }
      })
      .catch((error: Error) => {
        if (!signal.aborted)
          setLoaded((other) => ({
            key,
            data: other?.data,
            error: error.message,
          }));
      });
    return () => controller.abort();
  }, [endpoint, key, version, first, last, base, options]);

  useEffect(() => {
    const controllers = requests.current;
    return () => {
      controllers.forEach((controller) => controller.abort());
      controllers.clear();
    };
  }, []);

  const current = key && loaded?.key === key ? loaded : undefined;
  const analysis = current?.error ? undefined : current?.data;

  async function submit(format: Format) {
    if (!analysis || requests.current.has(format)) return;
    const controller = new AbortController();
    requests.current.set(format, controller);
    const { signal } = controller;
    setPending((list) => [...list, format]);
    setReportError("");
    try {
      const { id } = await post<{ id: string }>(
        endpoint + "/runs",
        {
          ...analysis.period,
          ...(baseDate && { base: analysis.source.base }),
          ...config.savedOptions?.(analysis),
          version: analysis.source.version,
          format,
        },
        signal,
      );
      while (!signal.aborted) {
        const item = await api<Job>(jobUrl(id), { signal });
        if (signal.aborted) return;
        setJob(item);
        if (item.status === "completed" && item.result?.reports?.[format]) {
          download(reportUrl(endpoint, id, format));
          return;
        }
        if (!isRunning(item))
          throw new Error(item.error?.message || "Отчёт недоступен.");
        await new Promise((resolve) => window.setTimeout(resolve, 750));
      }
    } catch (error) {
      if (!signal.aborted) setReportError((error as Error).message);
    } finally {
      requests.current.delete(format);
      if (!signal.aborted)
        setPending((list) => list.filter((item) => item !== format));
    }
  }

  function changePeriod(field: keyof Dates, value: string, source: S) {
    if (!source.dates.includes(value)) return;
    setCatalog((previous) =>
      !previous?.period || !validDate(field, value, previous.period)
        ? previous
        : {
            ...previous,
            period: { ...previous.period, [field]: value },
            replacedBase: field === "base" ? undefined : previous.replacedBase,
          },
    );
    setReportError("");
  }

  const displaySource = catalog?.status.available ? catalog.status : undefined;
  const loading = !currentCatalog || Boolean(key && !current);
  const noSource =
    currentCatalog?.status.available === false
      ? currentCatalog.status
      : undefined;
  return (
    <div className="gmroi-live module-stack">
      <Heading {...config} />
      <div className="gmroi-live-body module-stack">
        <Card title="Источник и параметры">
          <div className="gmroi-parameters seasonal-parameters corporate-parameters">
            <div className="gmroi-filters">
              {(baseDate ? [...periodFields, baseField] : periodFields).map(
                ([field, label]) => (
                  <label key={field}>
                    <span>{label}:</span>
                    <Select
                      id={fieldId + "-" + field}
                      aria-label={label}
                      value={catalog?.period?.[field]}
                      placeholder="Месяц"
                      disabled={!source}
                      options={displaySource?.dates.map((value) => ({
                        value,
                        label: month(value),
                        disabled: dates
                          ? !validDate(field, value, dates)
                          : false,
                      }))}
                      onChange={(value) => {
                        if (source) changePeriod(field, value, source);
                      }}
                    />
                  </label>
                ),
              )}
            </div>
            <div className="gmroi-refresh">
              <Button
                type="primary"
                onClick={() => {
                  setRevision((n) => n + 1);
                  setReportError("");
                }}
              >
                {config.refreshLabel ?? "Обновить данные"}
              </Button>
              {displaySource && (
                <span className="muted corporate-freshness">
                  Актуальность данных: {freshness(displaySource.exported)}
                </span>
              )}
            </div>
            <DownloadButtons
              options={(format) => ({
                disabled: !analysis || pending.includes(format),
                loading: pending.includes(format),
                onClick: () => void submit(format),
              })}
            />
          </div>
          {displaySource && sourceDetails?.(displaySource)}
          {source && dates?.base && currentCatalog?.replacedBase && (
            <Alert
              type="warning"
              showIcon
              title={
                "Базовая дата " +
                month(currentCatalog.replacedBase) +
                " отсутствует в новой выгрузке. Теперь выбрана " +
                month(dates.base) +
                "."
              }
            />
          )}
        </Card>
        <OperationStatusBar
          job={job}
          submitting={pending.length > 0}
          error={reportError}
        />
        {loading && <Loading />}
        {noSource &&
          (["not_configured", "missing_directory", "missing_file"].includes(
            noSource.code,
          ) ? (
            <ModuleEmptyState description={noSource.message} />
          ) : (
            <Alert type="error" showIcon title={noSource.message} />
          ))}
        {current?.error && !loading && (
          <Alert type="error" showIcon title={current.error} />
        )}
        {loaded?.data && (
          <div
            className="corporate-results module-stack"
            hidden={!analysis}
            inert={!analysis}
            aria-hidden={!analysis}
          >
            <Results data={loaded.data} />
          </div>
        )}
      </div>
    </div>
  );
}

function History<S extends StockSource, A extends StockAnalysis<S>>({
  id,
  config,
}: {
  id: string;
  config: Config<S, A>;
}) {
  const { endpoint, module, historyError, historyDetails, Results } = config;
  const [job, setJob] = useState<Job | null>(null);
  const [data, setData] = useState<A>();
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    async function load() {
      try {
        const item = await api<Job>(jobUrl(id), { signal });
        if (signal.aborted) return;
        if (item.module !== module) throw new Error(historyError);
        setJob(item);
        if (isRunning(item)) timer = window.setTimeout(load, 1000);
        if (item.status === "completed") {
          const saved = await api<A>(
            endpoint + "/runs/" + encodeURIComponent(id),
            { signal },
          );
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
  }, [endpoint, historyError, id, module]);

  return (
    <div className="gmroi-live module-stack">
      <Heading {...config} historical />
      <div className="gmroi-live-body module-stack">
        {job?.status === "completed" && (
          <Card title="Сохранённая операция">
            {data && historyDetails?.(data)}
            <DownloadButtons
              options={(format) => ({
                href: job.result?.reports?.[format]
                  ? reportUrl(endpoint, id, format)
                  : undefined,
                disabled: !job.result?.reports?.[format],
              })}
            />
          </Card>
        )}
        <OperationStatusBar job={job} error={error} />
        {!error && (!job || (job.status === "completed" && !data)) && (
          <Loading />
        )}
        {data && <Results data={data} />}
      </div>
    </div>
  );
}

export function StockPeriodPage<
  S extends StockSource,
  A extends StockAnalysis<S>,
>({ jobId, config }: { jobId: string | null; config: Config<S, A> }) {
  return jobId ? (
    <History id={jobId} key={jobId} config={config} />
  ) : (
    <Live config={config} />
  );
}
