import { useJournal } from "./Journal";
import { useEffect, useState } from "react";
import { Alert, Button, Card, Popconfirm, Space, Table, Typography } from "antd";
import { api } from "../api";
import { displayMessage } from "../app/displayText";
import { OperationProgress } from "../app/OperationProgress";
import { Status } from "../app/Status";
import { marketplaceSourceTitle, type MarketplaceSourceInfo } from "./marketplaceSourceTitle";

const endpoint = "/api/catalog-automation/control";
type Source = { state: string; attempts: { id: string }[]; retired_at?: string };
type CycleType = "planned" | "extraordinary";
type Cycle = { id: string; type?: CycleType; day: string; state: string; deadline?: string; started_at: string; finished_at?: string; next_regular?: string; sources: Record<string, Source>; publication_outcome?: string };
type CurrentSource = { key: string; state?: "queued" | "running"; records?: number | null; pages?: number | null; wait_until?: string };
type WaitingSource = { key: string; reason: "retry" | "quota" | "schedule" | "waiting"; retry_at?: string | null };
type Control = { cycle?: Cycle | null; enabled_sources: number; ordinary_pending: string[]; active_jobs: number;
  can_start: boolean; deadline: string; next_regular: string | null; source_info?: Record<string, MarketplaceSourceInfo | null>;
  current_sources?: CurrentSource[]; current_source?: CurrentSource; waiting_sources?: WaitingSource[];
  retry_at?: string; retry_reason?: WaitingSource["reason"]; estimated_finish_at?: string };
const dates = new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Moscow" });
const statusNames = { complete: "Выполнен", partial: "Завершен с ограничениями" };
const cycleNames = { planned: "Плановый", extraordinary: "Внеочередной" };
const duration = (seconds: number, approximate = false) => {
  const value = Math.max(0, Math.ceil(seconds));
  const hours = Math.floor(value / 3600);
  const minutes = Math.floor(value % 3600 / 60);
  const remainder = value % 60;
  if (hours) return `${hours} ч ${minutes} мин.`;
  if (approximate && value >= 60) return `${Math.ceil(value / 60)} мин.`;
  return minutes ? `${minutes} мин.${remainder ? ` ${remainder} сек.` : ""}` : `${remainder} сек.`;
};
const secondsBetween = (end: number, start: string) => Math.max(0, Math.floor((end - Date.parse(start)) / 1000));
const numbers = new Intl.NumberFormat("ru-RU");
const finalStates = new Set(["complete", "reused", "failed", "unavailable", "expired", "excluded"]);

export function MarketplaceControlCycle() {
  const [data, setData] = useState<Control>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(Date.now);
  const running = data?.cycle?.state === "running" || data?.cycle?.state === "publishing";
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running]);
  useEffect(() => {
    const controller = new AbortController();
    let refreshing = false;
    async function refresh() {
      if (refreshing) return;
      refreshing = true;
      try {
        const value = await api<Control>(endpoint, { signal: controller.signal });
        if (!controller.signal.aborted && typeof value?.can_start === "boolean") { setData(value); setNow(Date.now()); setError(""); }
      } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { refreshing = false; }
    }
    void refresh();
    const interval = setInterval(() => void refresh(), 5000);
    return () => { controller.abort(); clearInterval(interval); };
  }, []);
  async function launch() {
    setBusy(true); setError("");
    try {
      await api<Cycle>(endpoint, { method: "POST" });
      setData(await api<Control>(endpoint));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  const cycle = data?.cycle;
  const sources = Object.entries(cycle?.sources ?? {});
  const finished = sources.filter(([, source]) => finalStates.has(source.state)).length;
  const active = running ? data?.current_sources ?? (data?.current_source ? [data.current_source] : []) : [];
  const waiting = running ? data?.waiting_sources ?? [] : [];
  const retry = running && !waiting.length && !active.length && data?.retry_at && Date.parse(data.retry_at) > now ? data.retry_at : undefined;
  const estimate = data?.estimated_finish_at ? (Date.parse(data.estimated_finish_at) - now) / 1000 : 0;
  const percent = sources.length ? Math.floor(finished * 100 / sources.length) : 0;
  const next = data?.enabled_sources && data.next_regular && (running && cycle?.next_regular ? cycle.next_regular : data.next_regular);
  return <><Card title="Получение данных маркетплейсов" className="marketplace-control-cycle">
    <Space orientation="vertical" size="small" style={{ width: "100%" }}>
      {error && <Alert type="error" title={displayMessage(error)} />}
      {data && <>
        <Typography.Text>{next ? `Следующий регламент: ${dates.format(new Date(next))}` : "Регламентные задания отключены"}</Typography.Text>
        <Typography.Text>Включено источников: {data.enabled_sources}. Активных операций: {data.active_jobs}.</Typography.Text>
      </>}
      {running && cycle && <>
        <Typography.Text>Текущий цикл: {cycleNames[cycle.type ?? "extraordinary"].toLowerCase()}</Typography.Text>
        {!!cycle.started_at && <Typography.Text>Начало выполнения: {dates.format(new Date(cycle.started_at))}</Typography.Text>}
        {!!cycle.started_at && <Typography.Text>Продолжительность выполнения: {duration(secondsBetween(now, cycle.started_at))}</Typography.Text>}
        <Typography.Text>Ориентировочное время до завершения: {estimate > 0 ? duration(estimate, true) : "рассчитывается"}</Typography.Text>
        {cycle.type !== "planned" && cycle.deadline && <Typography.Text>Предельное время контрольного получения: {dates.format(new Date(cycle.deadline))}</Typography.Text>}
        <Typography.Text>Обработано {finished} из {sources.length}. Полных и переиспользованных: {sources.filter(([, source]) => ["complete", "reused"].includes(source.state)).length}.</Typography.Text>
        <div className="control-progress-row"><OperationProgress percent={percent} active={running} /><Typography.Text>{percent}%</Typography.Text></div>
        {active.map(source => {
          const wait = source.wait_until ? Math.max(0, Math.ceil((Date.parse(source.wait_until) - now) / 1000)) : 0;
          return <div key={source.key} className="control-source">
            <Typography.Text strong>{marketplaceSourceTitle(data?.source_info?.[source.key])}</Typography.Text>
            {(source.pages != null || source.records != null) && <Typography.Text>
              {source.pages != null && `Получено страниц: ${numbers.format(source.pages)}.`}
              {source.pages != null && source.records != null && " "}
              {source.records != null && `Получено записей: ${numbers.format(source.records)}.`}
            </Typography.Text>}
            {wait > 0 ? <Typography.Text>Ожидание следующего запроса: {duration(wait)}</Typography.Text> :
              source.pages == null && source.records == null && <Typography.Text>{source.state === "queued" ? "Ожидание запуска" : "Получение данных"}</Typography.Text>}
          </div>;
        })}
        {waiting.map(source => <div key={source.key} className="control-source">
          <Typography.Text strong>{marketplaceSourceTitle(data?.source_info?.[source.key])}</Typography.Text>
          <Typography.Text>{source.reason === "retry" ? "Ожидание повторной попытки" : source.reason === "quota" ? "Ожидание освобождения лимита API" : source.reason === "schedule" ? "Ожидание регламента" : "Ожидание запуска"}{source.retry_at ? `. Ближайший запуск: ${dates.format(new Date(source.retry_at))}` : ""}</Typography.Text>
        </div>)}
        {retry && <Typography.Text>{data?.retry_reason === "quota" ? "Ожидание освобождения лимита API." : "Ожидание повторных попыток."} Ближайшая попытка: {dates.format(new Date(retry))}.</Typography.Text>}
        {!active.length && !waiting.length && !retry && <Typography.Text>{finished === sources.length ? "Подготовка и публикация аналитической витрины." : "Ожидание запуска источников"}</Typography.Text>}
      </>}
      <Popconfirm title="Запустить контрольный цикл?" description="Будут выполнены реальные запросы к API включенных источников. Существующие файлы и регулярное расписание сохраняются."
        okText="Запустить" cancelText="Отмена" onConfirm={() => void launch()} disabled={!data?.can_start || busy}>
        <Button type="primary" disabled={!data?.can_start || busy} loading={busy}>Запустить внеочередной цикл</Button>
      </Popconfirm>
    </Space>
  </Card>
    <ControlCycleHistory revision={data ? running ? "running" : cycle?.id ?? "empty" : undefined} />
  </>;
}

type HistoryRow = {
  id: string;
  type?: CycleType;
  started_at: string;
  finished_at?: string;
  state: keyof typeof statusNames;
  total_sources: number;
  processed: number;
  successful: number;
  problematic_sources: { key: string; info: MarketplaceSourceInfo | null }[];
};
type History = { items: HistoryRow[]; total: number };
const historyPageSize = 10;

function ControlCycleHistory({ revision }: { revision?: string }) {
  const [page, setPage] = useState(1);
  const [nonce, setNonce] = useState(0);
  const journal = useJournal<HistoryRow>("/api/journals/cycles", "циклов получения данных", () => {
    setPage(1);
    setNonce(value => value + 1);
  });
  const [history, setHistory] = useState<History>({ items: [], total: 0 });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (revision === undefined) return;
    const controller = new AbortController();
    setLoading(true);
    const offset = (page - 1) * historyPageSize;
    void api<History>(`${endpoint}/history?offset=${offset}&limit=${historyPageSize}`, { signal: controller.signal })
      .then(value => {
        if (!controller.signal.aborted) {
          setHistory(value);
          setError("");
        }
      })
      .catch(error => {
        if (!controller.signal.aborted) setError(displayMessage((error as Error).message));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [revision, page, nonce]);

  return <Card className="wb-history-card" title="История циклов получения данных" extra={journal.actions}>
    {error && <Alert type="error" title={error} />}
    <Table<HistoryRow>
      size="small"
      rowKey="id"
      loading={loading}
      scroll={{ x: 1080 }}
      dataSource={history.items}
      locale={{ emptyText: "Сохраненных циклов получения данных пока нет" }}
      pagination={{ current: page, total: history.total, pageSize: historyPageSize, showSizeChanger: false, onChange: setPage }}
      columns={[
        { title: "Дата", width: 160, render: (_, row) => dates.format(new Date(row.started_at)) },
        { title: "Тип цикла", width: 130, render: (_, row) => cycleNames[row.type ?? "extraordinary"] },
        { title: "Длительность", width: 120, render: (_, row) => row.finished_at ? duration(secondsBetween(Date.parse(row.finished_at), row.started_at)) : "-" },
        { title: "Обработано", width: 110, align: "right", render: (_, row) => `${row.processed} из ${row.total_sources}` },
        { title: "Успешно", width: 90, align: "right", dataIndex: "successful" },
        { title: "Проблемные источники", render: (_, row) => row.problematic_sources.length
          ? row.problematic_sources.map(source => <div key={source.key}>{marketplaceSourceTitle(source.info)}</div>)
          : "-" },
        { title: "Результат", width: 210, render: (_, row) => <Status value={statusNames[row.state]} /> },
        journal.column(history.items),
      ]}
    />
  </Card>;
}
