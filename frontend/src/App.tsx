import { lazy, Suspense, useEffect, useState } from "react";
import { MerchandiseInputs } from "./pages/MerchandiseInputs";
import {
  Alert,
  App as AntApp,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Drawer,
  Empty,
  Input,
  Select,
  Space,
  Spin,
  Statistic,
  Table,
  Tabs,
  Typography,
} from "antd";
import type { UploadFile } from "antd";
import { api, allRows, format, isRunning } from "./api";
import type { DataRow, Job } from "./api";

import { Shell } from "./app/Shell";
import { PageHeader } from "./app/PageHeader";
import { Status } from "./app/Status";
import { OperationStatusBar } from "./app/OperationStatusBar";
import { salesText, salesValue } from "./app/salesText";
import { VedFilePicker, VedUploadPanel } from "./app/VedUploadPanel";
import { ModuleEmptyState, vedEmptyMessage } from "./app/ModuleEmptyState";
import { useRoute } from "./app/routes";
import { modules, moduleHref, type ModuleId } from "./config/modules";
import { HomePage } from "./pages/HomePage";
import { HistoryPage } from "./pages/HistoryPage";
import { ProjectsPage } from "./pages/ProjectsPage";
import { lamodaAdministrationRoute, marketplaceApiRoute, masterDataRoute, matchingRoute, legacyWbRoute, ozonAdministrationRoute, stockKpiRoute, wbAdministrationRoute, yandexMarketAdministrationRoute } from "./config/modules";
import { UpdateArchive } from "./pages/UpdateArchive";
import { ConnectionSettingsCard } from "./pages/ConnectionSettings";

const { Title, Text } = Typography;
const tabs = [
  ["summary", "Сводка"],
  ["categories", "Категории"],
  ["articles", "Артикулы"],
  ["weekly-plan", "План по неделям"],
  ["pricing", "Ценовые решения"],
  ["second-wave", "Вторая волна"],
  ["actions", "Действия"],
  ["data-quality", "Качество данных"],
  ["monthly-plan", "План по месяцам"],
  ["history", "История"],
  ["methodology", "Методика"],
];
function ResultTable({
  rows,
  schema,
  onSelect,
  sales = false,
}: {
  rows: DataRow[];
  schema: [string, string][];
  onSelect?: (r: DataRow) => void;
  sales?: boolean;
}) {
  const display = (value: unknown, key: string) =>
    sales && key !== "article" ? salesValue(value, key) : format(value, key);
  const columns = schema.map(([key, label], i) => ({
    title: sales ? salesText(label) : label,
    dataIndex: key,
    key,
    width: i === 0 ? 175 : typeof rows[0]?.[key] === "number" ? 135 : 210,
    sorter: (a: DataRow, b: DataRow) =>
      typeof a[key] === "number" && typeof b[key] === "number"
        ? a[key] - b[key]
        : String(a[key] ?? "").localeCompare(String(b[key] ?? ""), "ru"),
    render: (v: unknown, row: DataRow) =>
      ["status", "preliminary_band", "operational_state"].includes(key) && v ? (
        <Status value={String(v)} />
      ) : key === "article" && onSelect && (row.article || row.name) ? (
        <button
          type="button"
          className="article-link"
          onClick={(event) => {
            event.stopPropagation();
            onSelect(row);
          }}
        >
          {format(row.article || row.name)}
        </button>
      ) : (
        <span
          title={display(key === "comment" ? (row.user_comment ?? v) : v, key)}
        >
          {display(
            key === "comment" ? (row.user_comment ?? v) : v,
            key === "value"
              ? row.format === "units"
                ? "base"
                : row.format === "percent"
                  ? "st"
                  : row.field || key
              : /^\d{4}-\d{2}-\d{2}$/.test(key)
                ? "st"
                : key,
          )}
        </span>
      ),
    fixed: i === 0 ? ("left" as const) : undefined,
  }));
  return (
    <Table
      size="small"
      columns={columns}
      dataSource={rows.map((r, i) => ({ ...r, __rowKey: i }))}
      rowKey="__rowKey"
      scroll={{ x: "max-content", y: 520 }}
      pagination={{
        defaultPageSize: 25,
        showSizeChanger: true,
        pageSizeOptions: [25, 50, 100],
        showTotal: (n) => `Строк: ${n}`,
      }}
      onRow={(r) => ({
        onClick: () => onSelect?.(r),
        style: { cursor: onSelect ? "pointer" : "default" },
      })}
      locale={{
        emptyText: <Empty description="Нет строк для выбранных условий" />,
      }}
    />
  );
}

function UploadRun({
  module,
  onCreated,
  disabled,
  needs,
  job = null,
  loadingJob,
  operationError,
}: {
  module: "merchandise" | "tnved";
  onCreated: (id: string) => void;
  disabled: boolean;
  needs?: string[];
  job?: Job | null;
  loadingJob?: boolean;
  operationError?: string;
}) {
  const [files, setFiles] = useState<UploadFile[]>([]);
  const [verify, setVerify] = useState(false);
  const [busy, setBusy] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const { message } = AntApp.useApp();
  async function start() {
    setSubmitError("");
    setBusy(true);
    try {
      const form = new FormData();
      files.forEach((f) =>
        form.append(
          module === "tnved" ? "file" : "files",
          f.originFileObj || (f as unknown as Blob),
        ),
      );
      if (module === "tnved") form.append("verify_existing", String(verify));
      else form.append("options", JSON.stringify(overrides));
      const response = await api<{ id: string }>(`/api/${module}/runs`, {
        method: "POST",
        body: form,
      });
      onCreated(response.id);
    } catch (e) {
      if (module === "tnved") setSubmitError((e as Error).message);
      else message.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const labels: Record<string, string> = {
    season: "Сезон, например ОЗ26",
    control_date: "Дата актуальности данных о продажах, ГГГГ-ММ-ДД",
    season_start: "Начало сезона, ГГГГ-ММ-ДД",
    season_end: "Конец сезона, ГГГГ-ММ-ДД",
  };
  const clarification = !!needs?.length && (
    <Space wrap className="clarification">
      {needs.map((key) => (
        <Input
          key={key}
          aria-label={labels[key]}
          placeholder={labels[key]}
          value={overrides[key] || ""}
          onChange={(e) =>
            setOverrides({ ...overrides, [key]: e.target.value })
          }
        />
      ))}
    </Space>
  );
  if (module === "tnved") {
    const error = submitError || operationError;
    return (
      <>
        <VedUploadPanel
          description="Загрузите номенклатуру. Результат сохранит листы, формулы и оформление исходного файла."
          downloadHref={
            job?.status === "completed" && job.output_name
              ? `/api/tnved/runs/${job.id}/export`
              : undefined
          }
          additional={clarification}
        >
          <VedFilePicker
            label="Выбрать номенклатуру"
            placeholder="Файл не выбран"
            name={files[0]?.name}
            disabled={disabled || busy}
            onRemove={() => setFiles([])}
            upload={{
              beforeUpload: () => false,
              fileList: files,
              onChange: (event) => {
                setFiles(event.fileList);
                setSubmitError("");
              },
            }}
          />
          <Button
            type="primary"
            onClick={start}
            loading={busy}
            disabled={disabled || files.length !== 1}
          >
            Запустить классификацию
          </Button>
          <Checkbox
            className="ved-upload-option"
            checked={verify}
            onChange={(e) => setVerify(e.target.checked)}
          >
            Проверить и исправить уже заполненные коды
          </Checkbox>
        </VedUploadPanel>
        <OperationStatusBar
          job={job}
          error={error}
          submitting={busy}
          loading={loadingJob}
        />
        {!job && !loadingJob && !busy && !error && (
          <ModuleEmptyState description={vedEmptyMessage} />
        )}
      </>
    );
  }
  return (
    <MerchandiseInputs
      job={job}
      disabled={disabled}
      overrides={overrides}
      clarification={clarification}
      onCreated={onCreated}
      loadingJob={loadingJob}
      operationError={operationError}
    />
  );
}

export function Details({
  row,
  onClose,
}: {
  row: DataRow | null;
  onClose: () => void;
}) {
  if (!row) return null;
  const tnved = "features" in row;
  return (
    <Drawer
      open
      title={row.article || row.name}
      size="large"
      onClose={onClose}
      className="details-drawer"
    >
      <Status value={row.status} />
      <Title level={5} className="details-subject">
        {tnved ? row.name : row.category}
      </Title>
      {tnved ? (
        <>
          <Descriptions
            bordered
            column={1}
            size="small"
            items={[
              { key: "code", label: "Код ТН ВЭД", children: format(row.code) },
              {
                key: "comment",
                label: "Комментарий",
                children: row.comment || "-",
              },
              {
                key: "type",
                label: "Вид изделия",
                children: format(row.features.kind),
              },
              {
                key: "gender",
                label: "Пол",
                children: format(row.features.gender),
              },
              {
                key: "knit",
                label: "Трикотаж",
                children: format(row.features.knit),
              },
              {
                key: "mat",
                label: "Классифицирующий материал",
                children: format(row.features.material),
              },
              {
                key: "comp",
                label: "Основной состав",
                children: row.features.main_text,
              },
              {
                key: "age",
                label: "Возрастная группа",
                children: format(row.features.age),
              },
              {
                key: "details",
                label: "Дополнительные признаки",
                children:
                  Object.entries(row.features.details || {})
                    .map(([key, value]) => `${key}: ${String(value)}`)
                    .join("; ") || "-",
              },
              {
                key: "missing",
                label: "Недостающие характеристики",
                children:
                  (row.missing_input || row.features.missing || []).join(
                    "; ",
                  ) || "-",
              },
              {
                key: "rules",
                label: "Непроверенные правила",
                children: (row.missing_rule || []).join("; ") || "-",
              },
              {
                key: "confirmation",
                label: "Основание решения",
                children:
                  row.confirmation || row.comment || "Код не подтвержден",
              },
              {
                key: "existing",
                label: "Проверка исходного кода",
                children: row.existing_verification
                  ? `${row.existing_verification.status}: ${row.existing_verification.reason || "см. основание решения"}`
                  : "-",
              },
              {
                key: "source",
                label: "Подтверждение Alta",
                children: row.evidence ? (
                  <a href={row.evidence.url} target="_blank" rel="noreferrer">
                    {row.evidence.description}
                  </a>
                ) : (
                  "Код не подтвержден"
                ),
              },
            ]}
          />
          {!!row.candidates?.length && (
            <>
              <Title level={5}>Проверка кандидатов Alta</Title>
              {row.candidates.map((c: DataRow) => (
                <details key={c.code}>
                  <summary>
                    {c.code} - {String(c.verdict).toUpperCase()}
                  </summary>
                  <a
                    href={`https://www.alta.ru/tnved/code/${c.code}/`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    {c.code}
                  </a>{" "}
                  - {c.description}
                  <p>
                    {[
                      ...(c.reasons || []),
                      ...(c.missing_input || []),
                      ...(c.missing_rule || []),
                    ].join("; ")}
                  </p>
                  {(c.conditions || []).map(
                    (condition: DataRow, index: number) => (
                      <p key={index}>
                        {String(condition.verdict).toUpperCase()}:{" "}
                        {condition.condition}
                      </p>
                    ),
                  )}
                </details>
              ))}
            </>
          )}
        </>
      ) : (
        <>
          <p>{salesValue(row.recommendation)}</p>
          {row.operational_snapshot_date && (
            <p className="muted">
              Остатки, цены, размеры и распределение приведены по данным на{" "}
              {format(row.operational_snapshot_date)}.
            </p>
          )}
          <Title level={5}>Коммерческий результат</Title>
          <Descriptions
            bordered
            column={1}
            items={[
              ["status", "Коммерческий статус"],
              ["preliminary_band", "Предварительный уровень выполнения"],
              ["status_reason", "Основание статуса"],
              ["season_observation_start", "Начало сезонного наблюдения"],
              ["season_observation_days", "Сезонное наблюдение, дней"],
              ["earliest_status_review_date", "Первая допустимая дата оценки"],
            ].map(([key, label]) => ({
              key,
              label,
              children: salesValue(row[key], key),
            }))}
          />
          <Descriptions
            bordered
            column={2}
            items={[
              ["base", "Начальный остаток"],
              ["season_plan", "План сезона, ед."],
              ["plan_units", "План на дату, ед."],
              ["season_fact", "Факт сезона, ед."],
              ["execution", "Выполнение плана"],
              [
                "preseason",
                row.preseason_estimated
                  ? "Предсезон, ед. - оценка"
                  : "Предсезон, ед.",
              ],
              ["deadline", "Срок реализации"],
              ["review_date", "Дата проверки"],
              ["strategy_label", "Стратегия оценки"],
              ["review_window", "Окно проверки"],
            ].map(([key, label]) => ({
              key,
              label,
              children: salesValue(row[key], key),
            }))}
          />
          <Title level={5}>Операционная диагностика</Title>
          <Status
            value={
              row.operational_state || "Нет отдельной оценки в старом запуске"
            }
          />
          <p>{row.operational_signal && salesText(row.operational_signal)}</p>
          <Descriptions
            bordered
            column={2}
            items={[
              ["sizes", "Размеров всего"],
              ["avg_sizes", "Среднее размеров"],
              ["size_availability", "Размерная доступность"],
              ["broken_ratio", "Доля магазинов с выбитостью"],
              ["stores", "Магазинов с остатком"],
              ["distribution", "Распределение"],
            ].map(([key, label]) => ({
              key,
              label,
              children: salesValue(row[key], key),
            }))}
          />
          <p>
            {row.diagnosis?.sizes?.limitation &&
              salesText(row.diagnosis.sizes.limitation)}
          </p>
          <ResultTable
            sales
            rows={row.operations || []}
            schema={[
              ["step", "Порядок"],
              ["check", "Проверка"],
              ["confirmed", "Подтверждено"],
            ]}
          />
          <p>{row.pricing?.reason && salesText(row.pricing.reason)}</p>
          <Title level={5}>Прогноз</Title>
          <Descriptions
            bordered
            column={2}
            items={[
              ["forecast", "Прогноз, ед."],
              ["forecast_st", "Прогноз реализации"],
              ["avg2", "Среднее за 2 недели, ед./нед."],
              ["avg4", "Среднее за 3-4 недели, ед./нед."],
              ["pace", "Устойчивый темп, ед./нед."],
              ["required", "Требуемый темп, ед./нед."],
              ["season_pace_weeks", "Недель темпа внутри сезона"],
              ["cover", "Запас в неделях продаж"],
            ].map(([key, label]) => ({
              key,
              label,
              children: salesValue(row[key], key),
            }))}
          />
          <p>
            {row.cover_interpretation && salesText(row.cover_interpretation)}
          </p>
          <Title level={5}>Вторая волна</Title>
          {row.second_wave ? (
            <>
              <Descriptions
                bordered
                column={2}
                items={[
                  ["second_date", "Дата поставки"],
                  ["second_qty", "Объем, ед."],
                  ["first_sales", "Подтвержденный факт партии, ед."],
                  ["forecast", "Подтвержденный прогноз, ед."],
                  ["scenario_forecast", "Условный прогноз, ед."],
                  ["risk", "Подтвержденный риск"],
                  ["scenario_risk", "Условный риск"],
                  ["decision", "Решение"],
                ].map(([key, label]) => ({
                  key,
                  label,
                  children: salesValue(row.second_wave[key], key),
                }))}
              />
              <p>
                {row.second_wave.comment && salesText(row.second_wave.comment)}
              </p>
            </>
          ) : (
            <p>Вторая поставка не задана.</p>
          )}
          <Title level={5}>Доказательства и качество данных</Title>
          <p>
            {row.recommendation_detail && salesText(row.recommendation_detail)}
          </p>
          <details>
            <summary>Основания диагноза</summary>
            {(row.diagnosis?.evidence || []).map((item: DataRow, i: number) => (
              <div key={i}>
                <strong>{item.diagnosis && salesText(item.diagnosis)}</strong>
                <p>{item.rule && salesText(item.rule)}</p>
                <ResultTable
                  sales
                  rows={item.inputs || []}
                  schema={[
                    ["label", "Показатель"],
                    ["value", "Значение"],
                    ["source", "Источник"],
                    ["sheet", "Лист"],
                    ["row", "Строка"],
                  ]}
                />
              </div>
            ))}
            <p>
              {salesText((row.diagnosis?.missing_evidence || []).join(" "))}
            </p>
          </details>
          <Title level={5}>Экономические нормативы</Title>
          <p>
            {salesText(
              row.norms_text || "Точные нормативы в источниках не найдены",
            )}
          </p>
          <ResultTable
            sales
            rows={row.economics || []}
            schema={[
              ["label", "Показатель"],
              ["actual_text", "Факт"],
              ["norm_text", "Норматив"],
              ["difference_text", "Отклонение"],
              ["source", "Источник"],
              ["comment", "Ограничение"],
            ]}
          />
          <Title level={5}>Накопительный план реализации</Title>
          {row.weekly_plan?.length ? (
            <Suspense fallback={<Spin />}>
              <SalesChart rows={row.weekly_plan} plan />
            </Suspense>
          ) : (
            <Empty description="Плановая кривая недоступна" />
          )}
          <Title level={5}>Фактические продажи по неделям</Title>
          <Suspense fallback={<Spin />}>
            <SalesChart rows={row.weekly_actual} />
          </Suspense>
          <Title level={5}>Исторический контекст</Title>
          <p>{row.historical_text && salesText(row.historical_text)}</p>
          <Alert
            type="warning"
            title="Качество данных"
            description={salesText(row.qa_text || "Ограничений не выявлено")}
          />
        </>
      )}
    </Drawer>
  );
}

export function Summary({ result }: { result: DataRow }) {
  const s = result.summary;
  const wb = result.wb_summary;
  return (
    <>
      <div className="kpi-grid">
        {[
          ["count", "Артикулов"],
          ["base", "Начальный остаток"],
          ["plan_units", "План на дату, ед."],
          ["season_fact", "Факт сезона, ед."],
          ["execution", "Выполнение плана"],
          ["forecast", "Прогноз, ед."],
        ].map(([key, label]) => {
          const incomplete = s[key] == null;
          const coverage =
            key === "execution" ? s.comparable : s.coverage?.[key];
          const count =
            key === "execution" ? coverage?.count : coverage?.known_count;
          const value =
            incomplete && count > 0
              ? key === "execution"
                ? coverage.execution
                : coverage.known_sum
              : s[key];
          return (
            <Card key={key}>
              <Statistic title={label} value={format(value, key)} />
              {(incomplete || coverage) && (
                <Text type="secondary">
                  {count > 0
                    ? `${key === "execution" ? "Сопоставимый набор" : "Доступные данные"}: ${count} из ${s.count} артикулов`
                    : "Недостаточно данных"}
                </Text>
              )}
            </Card>
          );
        })}
      </div>
      <Card title="Статусы коллекции">
        <Space wrap>
          {Object.entries(result.counts).map(([name, count]) => (
            <span key={name}>
              <Status value={name} />
              <strong>{String(count)}</strong>
            </span>
          ))}
        </Space>
        <p className="muted">
          {result.fact_cutoff && (
            <>
              Продажи на {format(result.fact_cutoff)} - контроль за неделю по{" "}
              {format(result.control_date)} ({result.control_week}). Неделя даты
              выгрузки исключена.
              <br />
            </>
          )}
          Период плана: {format(result.season_start)} -{" "}
          {format(result.season_end)}.{" "}
          {result.control_week
            ? "Накопительный факт учитывает подтвержденные продажи до начала сезона со дня входа артикула."
            : "Предсезонные продажи учитываются отдельно."}
        </p>
        <p className="muted">
          План на дату доступен для {s.planned_count} из {s.count} артикулов.
          Суммы показаны по известным данным с покрытием; неизвестные значения
          не заменены нулем.
        </p>
        {result.operational_snapshot_date && (
          <p className="muted">
            Остатки, цены, размеры и распределение взяты из выгрузки на{" "}
            {format(result.operational_snapshot_date)}. Этот снимок используется
            для оценки запаса в неделях продаж, ограничения прогноза и
            подготовки операционных рекомендаций.
          </p>
        )}
      </Card>
      {wb && (
        <Card title="Аутлеты и маркетплейсы">
          <Space size="large" wrap>
            <Statistic title="Артикулов" value={format(wb.count)} />
            <Statistic
              title="Продажи за контрольную неделю, ед."
              value={format(wb.current_week, "current_week")}
            />
            <Statistic
              title="Сопоставимых артикулов накопительно"
              value={format(wb.comparable?.count)}
            />
          </Space>
        </Card>
      )}
      <Card title="Расчет по доступным данным">
        <Space wrap>
          {Object.entries(s.coverage || {}).map(([key, value]) => {
            const c = value as DataRow;
            const labels: Record<string, string> = {
              base: "Начальный остаток",
              plan_units: "План на дату",
              season_fact: "Факт сезона",
              forecast: "Прогноз",
              preseason: "Предсезон - оценка",
            };
            return (
              <div className="coverage-value" key={key}>
                <Text type="secondary">
                  {labels[key]} - {c.known_count} артикулов
                </Text>
                <div>
                  <strong>{format(c.known_sum, key)} ед.</strong>
                </div>
              </div>
            );
          })}
        </Space>
        <p>
          Сопоставимый набор: {s.comparable?.count} артикулов с планом и фактом.
          Выполнение: {format(s.comparable?.execution, "execution")}.
        </p>
      </Card>
      <Card title="Управленческая сводка">
        {result.summary_rows ? (
          <ResultTable
            sales
            rows={result.summary_rows}
            schema={[
              ["label", "Показатель"],
              ["value", "Значение"],
              ["coverage", "Покрытие"],
              ["meaning", "Управленческий смысл"],
            ]}
          />
        ) : (
          <Descriptions
            bordered
            column={2}
            items={Object.entries(result.display_summary).map(
              ([label, value]) => ({
                key: label,
                label: salesText(label),
                children: salesValue(value),
              }),
            )}
          />
        )}
      </Card>
    </>
  );
}

function ModulePage({
  definition,
  jobId,
  onCreated,
}: {
  definition: (typeof modules)[number];
  jobId: string | null;
  onCreated: (id: string) => void;
}) {
  const module = definition.id === "tnved" ? "tnved" : "merchandise";
  const [job, setJob] = useState<Job | null>(null);
  const [tab, setTab] = useState("summary");
  const [rows, setRows] = useState<DataRow[]>([]);
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [selected, setSelected] = useState<DataRow | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    setJob(null);
    setRows([]);
    setError("");
    if (!jobId) return;
    const jobUrl = `/api/jobs/${encodeURIComponent(jobId)}`;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const j = await api<Job>(jobUrl);
        if (stopped) return;
        if (j.module !== module)
          throw new Error("Задание относится к другому модулю.");
        setJob(j);
        if (isRunning(j)) timer = setTimeout(poll, 1200);
      } catch (e) {
        if (!stopped) setError((e as Error).message);
      }
    }
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [jobId, module]);
  useEffect(() => {
    if (
      job?.status !== "completed" ||
      (module === "merchandise" && tab === "summary")
    ) {
      setLoading(false);
      return;
    }
    const id = job.id;
    let active = true;
    setLoading(true);
    setError("");
    void (async () => {
      try {
        const data = await allRows(
          `/api/${module}/runs/${id}/${module === "tnved" ? "items" : tab}`,
        );
        if (active) setRows(data);
      } catch (e) {
        if (active) setError((e as Error).message);
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [job, module, tab]);
  const filtered = rows.filter(
    (r) =>
      (!q ||
        Object.values(r).some(
          (v) =>
            typeof v === "string" &&
            (v.toLowerCase().includes(q.toLowerCase()) ||
              (module === "merchandise" &&
                salesText(v).toLowerCase().includes(q.toLowerCase()))),
        )) &&
      (!status || r.status === status),
  );
  let schema: [string, string][] = [];
  if (module === "tnved")
    schema = [
      ["article", "Артикул"],
      ["name", "Наименование"],
      ["code", "Код ТН ВЭД"],
      ["status", "Состояние"],
      ["comment", "Комментарий"],
    ];
  else if (tab === "weekly-plan")
    schema = [
      ["article", "Артикул"],
      ["code", "Код"],
      ["base", "Начальный остаток"],
      ...(job?.result?.week_columns || []).map(
        (w: DataRow) => [w.week_start, w.label] as [string, string],
      ),
    ];
  else schema = job?.result?.schemas?.[tab] || [];
  if (tab === "articles")
    schema = schema.filter(([key]) =>
      [
        "article",
        "category",
        "base",
        "plan_units",
        "season_fact",
        "execution",
        "forecast",
        "stock",
        "status",
        "preliminary_band",
        "operational_state",
        "operational_signal",
        "season_observation_days",
        "primary_cause",
      ].includes(key),
    );
  async function select(r: DataRow) {
    if (module === "tnved") {
      setSelected(r);
      return;
    }
    if (r.article && tab !== "data-quality")
      try {
        setSelected(
          await api<DataRow>(
            `/api/merchandise/runs/${jobId}/articles/${encodeURIComponent(r.article)}`,
          ),
        );
      } catch (e) {
        setError((e as Error).message);
      }
  }
  return (
    <>
      <PageHeader
        title={definition.title}
        department={definition.department}
        description={definition.description}
      />
      <UploadRun
        module={module}
        onCreated={onCreated}
        disabled={isRunning(job)}
        needs={job?.error?.details?.needs}
        job={job?.id === jobId ? job : null}
        loadingJob={Boolean(jobId && job?.id !== jobId)}
        operationError={
          module === "merchandise" && job?.status === "completed"
            ? undefined
            : error
        }
      />
      {module === "merchandise" && job?.status === "completed" && error && (
        <Alert
          type="error"
          title={salesText(error)}
          showIcon
          closable
          onClose={() => setError("")}
        />
      )}
      {job?.status === "completed" && job.result && (
        <>
          {module === "tnved" ? (
            <div className="kpi-grid">
              <Card>
                <Statistic title="Всего товаров" value={job.result.total} />
              </Card>
              {Object.entries(job.result.counts).map(([label, value]) => (
                <Card key={label}>
                  <Statistic title={label} value={Number(value)} />
                </Card>
              ))}
            </div>
          ) : (
            <Tabs
              activeKey={tab}
              onChange={(v) => {
                setRows([]);
                setTab(v);
                setQ("");
                setStatus("");
              }}
              items={tabs
                .filter(
                  ([key]) =>
                    !["monthly-plan", "history", "methodology"].includes(key) ||
                    job.result?.schemas?.[key],
                )
                .map(([key, label]) => ({ key, label }))}
            />
          )}
          {module === "merchandise" && tab === "summary" ? (
            <Summary result={job.result} />
          ) : (
            <Card
              className="results-card"
              title={
                module === "tnved" ? "Результаты классификации" : undefined
              }
            >
              {module === "merchandise" &&
                tab === "data-quality" &&
                job.result.quality_summary && (
                  <section
                    className="sales-quality"
                    aria-labelledby="sales-quality-heading"
                  >
                    <Title level={4} id="sales-quality-heading">
                      Группы проблем - {job.result.quality_summary.length}
                    </Title>
                    <ResultTable
                      sales
                      rows={job.result.quality_summary}
                      schema={[
                        ["message", "Проблема"],
                        ["source", "Источник"],
                        ["affected_articles", "Артикулов"],
                        ["occurrences", "Сообщений"],
                      ]}
                    />
                  </section>
                )}
              <Space className="table-tools" wrap>
                <Input.Search
                  aria-label="Поиск по результатам"
                  placeholder="Артикул, категория или причина"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                  allowClear
                  className="result-search"
                />
                <Select
                  aria-label="Фильтр статуса"
                  placeholder="Все статусы"
                  value={status || undefined}
                  allowClear
                  onChange={(v) => setStatus(v || "")}
                  options={[
                    ...new Set(rows.map((r) => r.status).filter(Boolean)),
                  ].map((s) => ({ label: s, value: s }))}
                  className="result-status-filter"
                />
                {module === "merchandise" && (
                  <Text type="secondary">Найдено: {filtered.length}</Text>
                )}
              </Space>
              <Spin spinning={loading}>
                <ResultTable
                  rows={filtered}
                  schema={schema}
                  sales={module === "merchandise"}
                  onSelect={
                    module === "tnved" ||
                    [
                      "articles",
                      "actions",
                      "pricing",
                      "second-wave",
                      "history",
                      "monthly-plan",
                      "weekly-plan",
                    ].includes(tab)
                      ? select
                      : undefined
                  }
                />
              </Spin>
            </Card>
          )}
        </>
      )}
      {module === "merchandise" && !job && (
        <ModuleEmptyState description="Загрузите четыре актуальных файла, чтобы начать анализ" />
      )}
      <Details row={selected} onClose={() => setSelected(null)} />
    </>
  );
}

function SettingsPage() {
  const [settings, setSettings] = useState<DataRow | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    api<DataRow>("/api/settings", { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setSettings(data);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message);
      });
    return () => controller.abort();
  }, []);
  return (
    <>
      <PageHeader title="Настройки" department="Администрирование" />
      <ConnectionSettingsCard />
      {error && <Alert type="error" title={error} />}
      <Card title="Параметры локальной платформы">
        {settings ? (
          <Descriptions
            bordered
            column={1}
            items={[
              { key: "v", label: "Версия", children: settings.version },
              { key: "db", label: "Хранилище", children: settings.storage },
              {
                key: "size",
                label: "Максимальный размер файла",
                children: `${settings.max_upload_mb} МБ`,
              },
              {
                key: "jobs",
                label: "Одновременные задания",
                children: settings.workers,
              },
            ]}
          />
        ) : (
          !error && <Spin />
        )}
      </Card>
      <UpdateArchive version={settings?.version} />
    </>
  );
}

const runPages = {
  merchandise: ModulePage,
  tnved: ModulePage,
  certificates: lazy(() =>
    import("./pages/CertificatesPage").then((m) => ({
      default: m.CertificatesPage,
    })),
  ),
  shipment_schedule: lazy(() =>
    import("./pages/ShipmentSchedulePage").then((m) => ({
      default: m.ShipmentSchedulePage,
    })),
  ),
  shipment_documents: lazy(() =>
    import("./pages/ShipmentDocumentsPage").then((m) => ({
      default: m.ShipmentDocumentsPage,
    })),
  ),
  order_invoice_reconciliation: lazy(() =>
    import("./pages/OrderInvoicePage").then((m) => ({
      default: m.OrderInvoicePage,
    })),
  ),
  delivery_gmroi: lazy(() =>
    import("./pages/DeliveryGmroiPage").then((m) => ({
      default: m.DeliveryGmroiPage,
    })),
  ),
  seasonal_gmroi: lazy(() =>
    import("./pages/SeasonalGmroiPage").then((m) => ({
      default: m.SeasonalGmroiPage,
    })),
  ),
  corporate_gmroi: lazy(() =>
    import("./pages/CorporateGmroiPage").then((m) => ({
      default: m.CorporateGmroiPage,
    })),
  ),
  aged_stock: lazy(() =>
    import("./pages/AgedStockPage").then((m) => ({ default: m.AgedStockPage })),
  ),
  inventory_months: lazy(() =>
    import("./pages/InventoryMonthsPage").then((m) => ({
      default: m.InventoryMonthsPage,
    })),
  ),
};
const StockKpiPage = lazy(() =>
  import("./pages/DeliveryGmroiPage").then((m) => ({
    default: m.StockKpiPage,
  })),
);
const SalesChart = lazy(() => import("./pages/SalesChart"));
const WildberriesPage = lazy(() => import("./pages/WildberriesPage"));
const OzonPage = lazy(() => import("./pages/OzonPage"));
const MasterDataPage = lazy(() => import("./pages/MasterDataPage"));
const ProductMatchingPage = lazy(() => import("./pages/ProductMatchingPage"));
const MarketplaceAnalyticsPage = lazy(() => import("./pages/MarketplaceAnalyticsPage"));
const MarketplaceApiPage = lazy(() => import("./pages/MarketplaceApiPage"));
const LamodaPage = lazy(() => import("./pages/LamodaPage"));
const YandexMarketPage = lazy(() => import("./pages/YandexMarketPage"));

export default function App() {
  const { path: requestedPath, jobId } = useRoute();
  const path = requestedPath === legacyWbRoute ? wbAdministrationRoute : requestedPath;
  useEffect(() => {
    if (requestedPath === legacyWbRoute) {
      window.location.replace(`#${wbAdministrationRoute}${jobId ? `?job=${encodeURIComponent(jobId)}` : ""}`);
    }
  }, [requestedPath, jobId]);
  const activeModule = modules.find((module) => module.route === path);
  const moduleId = activeModule?.id;
  const RunPage = runPages[moduleId && moduleId !== "marketplace_analytics" ? moduleId : "merchandise"];
  const [lastJobs, setLastJobs] = useState<Partial<Record<ModuleId, string>>>(
    {},
  );
  useEffect(() => {
    if (activeModule && jobId)
      setLastJobs((previous) =>
        previous[activeModule.id] === jobId
          ? previous
          : { ...previous, [activeModule.id]: jobId },
      );
  }, [activeModule, jobId]);

  return (
    <Shell path={path} lastJobs={lastJobs}>
      <Suspense
        fallback={
          <div
            className="gmroi-loading"
            role="status"
            aria-label="Загрузка страницы"
          >
            <Spin />
          </div>
        }
      >
        {path === "/" ? (
          <HomePage lastJobs={lastJobs} />
        ) : path === stockKpiRoute ? (
          <StockKpiPage />
        ) : moduleId === "marketplace_analytics" ? (
          <MarketplaceAnalyticsPage />
        ) : activeModule ? (
          <RunPage
            key={activeModule.id}
            definition={activeModule}
            jobId={jobId}
            onCreated={(id) => {
              setLastJobs((previous) => ({
                ...previous,
                [activeModule.id]: id,
              }));
              if (
                window.location.hash === moduleHref(activeModule, jobId) ||
                (!jobId &&
                  window.location.hash ===
                    moduleHref(activeModule, lastJobs[activeModule.id]))
              ) {
                window.location.hash = moduleHref(activeModule, id);
              }
            }}
          />
        ) : path === "/projects" ? (
          <ProjectsPage />
        ) : path === marketplaceApiRoute ? (
          <MarketplaceApiPage />
        ) : path === wbAdministrationRoute ? (
          <WildberriesPage jobId={jobId} />
        ) : path === ozonAdministrationRoute ? (
          <OzonPage jobId={jobId} />
        ) : path === masterDataRoute ? (
          <MasterDataPage />
        ) : path === matchingRoute ? (
          <ProductMatchingPage />
        ) : path === lamodaAdministrationRoute ? (
          <LamodaPage jobId={jobId} />
        ) : path === yandexMarketAdministrationRoute ? (
          <YandexMarketPage jobId={jobId} />
        ) : path === "/history" ? (
          <HistoryPage
            onCleared={(deletedIds) => {
              const deleted = new Set(deletedIds);
              setLastJobs((previous) =>
                Object.fromEntries(
                  Object.entries(previous).filter(([, id]) => !deleted.has(id)),
                ),
              );
            }}
          />
        ) : path === "/settings" ? (
          <SettingsPage />
        ) : (
          <>
            <PageHeader title="Страница не найдена" />
            <Button href="#/">На главную</Button>
          </>
        )}
      </Suspense>
    </Shell>
  );
}
