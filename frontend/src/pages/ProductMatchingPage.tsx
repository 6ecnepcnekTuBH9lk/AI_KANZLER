import { useJournal, runTime } from "./Journal";
import { useEffect, useState } from "react";
import {
  Alert, Button, Card, Descriptions, Empty, Input, Modal, Select, Space, Table, Tabs, Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { api, type Job } from "../api";
import { displaySeparators } from "../app/displayText";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { PageHeader } from "../app/PageHeader";
import { matchingTitle } from "../config/modules";
import { Details as MasterDetails } from "./MasterDataPage";
import { dateValue, userText, valueText } from "./masterDataPresentation";

const root = "/api/product-matching";
const markets: Record<string, string> = {
  wb: "Wildberries", ozon: "Ozon", yandex: "Яндекс Маркет", lamoda: "Lamoda",
};
const marketOptions = [
  { value: "wb", label: markets.wb }, { value: "ozon", label: markets.ozon },
  { value: "yandex", label: markets.yandex },
  { value: "lamoda:FBO", label: "Lamoda FBO" }, { value: "lamoda:FBS", label: "Lamoda FBS" },
];
const searchHelp = "Поиск по артикулу, коду 1С, штрихкоду, наименованию и внешнему идентификатору";
const overviewStates = {
  completed: "сопоставление выполнено",
  running: "выполняется сопоставление...",
  unchanged: "обновление не требуется",
  not_run: "сопоставление еще не выполнялось",
  detected: "обнаружены обновления",
  failed: "ошибка сопоставления",
  master_unavailable: "справочник 1С недоступен",
  catalogs_unavailable: "каталоги маркетплейсов недоступны",
};
const identifierLabels: Record<string, string> = {
  nmID: "Карточка WB", chrtID: "Вариант WB", product_id: "Товар Ozon",
  offer_id: "Артикул продавца", offerId: "Предложение Маркета", marketSku: "SKU Маркета",
  fbo_sku: "SKU FBO", fbs_sku: "SKU FBS", sku: "SKU", externalSku: "Внешний SKU",
  parentSku: "SKU модели", externalParentSku: "Внешний SKU модели", campaigns: "Кампании",
};
type Dict = Record<string, string>;
type Scope = { market: string; account: string; model: string };
type Target = {
  item: string; characteristic: string; code?: string; article?: string; name?: string; size?: string;
  brand?: string; collection?: string; barcodes?: string[]; deleted?: number; characteristic_deleted?: number;
  package_labels?: string[];
  missing?: boolean;
};
type Product = {
  scope: Scope; name: string; article: string; external_key: string; brand: string;
  sizes: string[]; barcodes: string[]; identifiers: Record<string, unknown>;
  signals?: { attribute_8292?: string[]; unverified_sizes?: string[] };
};
type Decision = {
  status: string; method: string; target?: Target; warnings: string[]; candidates: Target[];
  identifiable: boolean; quantity_valid: boolean;
};
type Entry = {
  id: string; product: Product; decision: Decision; available: number; master: string;
  revision: number; updated: string;
};
type History = Pick<Entry, "revision" | "decision" | "available"> & {
  reason?: string; created: string; source: string; previous_target?: Target;
  valid_from?: string; valid_until?: string;
};
type Stats = Scope & {
  scope: string; total: number; missing: number; warnings: number; counts: Record<string, number>;
  coverage: number | null; received: string; source_unavailable?: boolean;
};
type Labels = { statuses: Dict; warnings: Dict; methods: Dict };
type Overview = {
  master?: { formed_at: string }; last?: string; operation?: Job; state: keyof typeof overviewStates;
  automatic: boolean; interval_seconds: number; last_check_at?: string; next_check_at?: string; error?: string;
  sources: (Scope & { received: string })[]; summary: Stats[]; labels: Labels;
};
type Page<T> = { items: T[]; total: number };

const noLabels: Labels = { statuses: {}, warnings: {}, methods: {} };
const statusLabel = (record: Entry, labels: Labels) =>
  record.available ? labels.statuses[record.decision.status] || "-" : "Отсутствует в актуальном каталоге";
const scopeLabel = (scope: Scope) => [markets[scope.market], scope.model].filter(Boolean).join(" ");
const cabinetLabel = (scope: Scope) =>
  scope.market === "ozon" || scope.market === "wb" ? "Кабинет продавца" : valueText(scope.account);
const yesNo = (value?: boolean) => value === undefined ? "-" : value ? "Да" : "Нет";
const number = (value: number) => value.toLocaleString("ru-RU", { maximumFractionDigits: 2 });
const setOptions = (values: Dict) => Object.entries(values).map(([value, label]) => ({ value, label }));

function checkInterval(view?: Overview) {
  if (!view) return "-";
  if (!view.automatic) return "отключена";
  const minutes = view.interval_seconds / 60;
  if (minutes === 1) return "каждую минуту";
  const plural = new Intl.PluralRules("ru-RU").select(minutes);
  const unit = plural === "one" ? "минуту" : plural === "many" ? "минут" : "минуты";
  return "каждые " + number(minutes) + " " + unit;
}

function useResource<T>(path: string | null, refresh: number | string, poll = false) {
  const [state, setState] = useState<{ path: string; data?: T; error?: string }>();
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const data = await api<T>(path, { signal: controller.signal });
        if (!controller.signal.aborted) setState({ path, data });
      } catch (e) {
        if (!controller.signal.aborted) setState({ path, error: (e as Error).message });
      } finally {
        if (poll && !controller.signal.aborted) timer = setTimeout(load, 4000);
      }
    };
    void load();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [path, refresh, poll]);
  return state?.path === path ? state : undefined;
}

type Counts = { matched: number; unmatched: number; conflicts: number };
type Run = {
  id: string; status: string; started_at?: string; created_at?: string; finished_at?: string; trigger?: string;
  variants?: number; outcome?: string; message?: string; breakdown?: (Scope & Counts)[];
  unavailable?: (Scope & { reason: string })[];
};

function MatchingHistory({ revision }: { revision: string }) {
  const [page, setPage] = useState(1);
  const [nonce, setNonce] = useState(0);
  const journal = useJournal<Run>("/api/journals/matching", "сопоставления номенклатуры", () => {
    setPage(1);
    setNonce(value => value + 1);
  });
  const response = useResource<{ items: Run[]; total: number }>(
    root + "/history?limit=25&offset=" + (page - 1) * 25, revision + ":" + nonce,
  );
  const rows = response?.data?.items ?? [];
  const total = (row: Run, field: keyof Counts) => row.breakdown?.length
    ? number(row.breakdown.reduce((sum, scope) => sum + scope[field], 0)) : "-";
  return <Card className="wb-history-card" title="История сопоставления номенклатуры" extra={journal.actions}>
    {response?.error && <Alert type="error" title={userText(response.error)} />}
    <Table<Run> className="matching-table" size="small" rowKey="id" loading={!response}
      scroll={{ x: 1160 }} dataSource={rows} locale={{ emptyText: "Запусков пока нет" }}
      pagination={{ current: page, pageSize: 25, total: response?.data?.total ?? 0, onChange: setPage, showSizeChanger: false }}
      columns={[
        { title: "Дата", render: (_, row) => dateValue(row.started_at ?? row.created_at ?? row.finished_at) },
        { title: "Тип запуска", render: (_, row) => row.trigger === "manual" ? "Ручной" : row.trigger === "automatic" ? "Автоматический" : "-" },
        { title: "Длительность", render: (_, row) => runTime(row.started_at, row.finished_at) },
        { title: "Обработано", render: (_, row) => row.variants == null ? "-" : number(row.variants) },
        { title: "Сопоставлено", render: (_, row) => total(row, "matched") },
        { title: "Не сопоставлено", render: (_, row) => total(row, "unmatched") },
        { title: "Конфликты", render: (_, row) => total(row, "conflicts") },
        { title: "Результат", render: (_, row) => row.outcome === "partial" ? "С ограничениями" :
          row.status === "completed" ? "Выполнено" : row.status === "failed" ? "Ошибка" :
          row.status === "queued" ? "В очереди" : "Выполняется" },
        journal.column(rows),
      ]} />
  </Card>;
}

function Summary({ view, reload }: { view?: Overview; reload: () => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  async function start() {
    setNotice(""); setError(""); setBusy(true);
    try {
      const response = await api<{ state: string }>(root + "/run", { method: "POST" });
      if (response.state === "busy") setNotice("Сопоставление уже выполняется.");
      reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const sourceLabels = new Set(view?.sources.map(scopeLabel));
  return (
    <Space orientation="vertical" className="matching-stack" size="middle">
      <Card>
        <Space orientation="vertical">
          <Typography.Text>Статус: <em>{view ? overviewStates[view.state] : "-"}</em></Typography.Text>
          <Typography.Text>Последнее сопоставление: <em>{dateValue(view?.last)}</em></Typography.Text>
          <Typography.Text>Справочник 1С: <em>{view?.master ? "активная версия от " + dateValue(view.master.formed_at) : view ? "активная версия отсутствует" : "-"}</em></Typography.Text>
          <Typography.Text>Автопроверка: <em>{checkInterval(view)}</em></Typography.Text>
          <Typography.Text>Последняя проверка: <em>{dateValue(view?.last_check_at)}</em></Typography.Text>
          <Typography.Text>Следующая проверка: <em>{dateValue(view?.next_check_at)}</em></Typography.Text>
          <Typography.Text>Источники каталогов: <em>{view ? marketOptions.map(({ label }) => label).filter((label) => sourceLabels.has(label)).join(", ") || "нет полных каталогов" : "-"}</em></Typography.Text>
          <Button type="primary" loading={busy} disabled={!view || !!view.operation} onClick={() => void start()}>
            Проверить обновления
          </Button>
        </Space>
      </Card>
      {error && <Alert type="error" title={userText(error)} />}
      {view?.error && view.error !== error && <Alert type={view.state === "failed" ? "error" : "warning"} title={userText(view.error)} />}
      {notice && <Alert type="info" title={notice} />}
      {view?.operation && <OperationStatusBar timeZone="Europe/Moscow" job={view.operation} formatMessage={userText} />}
      {view?.summary.length ? (
        <Table<Stats> className="matching-table" size="small" rowKey="scope" dataSource={view.summary}
          pagination={false} scroll={{ x: 1150 }} columns={[
            { title: "Маркетплейс", render: (_, row) => row.source_unavailable
              ? <>{scopeLabel(row)}<div>Каталог недоступен</div></>
              : scopeLabel(row) },
            { title: "Товарных вариантов", width: 125, render: (_, row) => number(row.total) },
            { title: "Сопоставлено автоматически", width: 150, render: (_, row) => number(row.counts.automatic || 0) },
            { title: "Сопоставлено вручную", width: 135, render: (_, row) => number(row.counts.manual || 0) },
            { title: "Требуется проверка", render: (_, row) => number(Object.entries(row.counts)
              .filter(([state]) => !["automatic", "manual", "not_found"].includes(state))
              .reduce((total, [, count]) => total + count, 0)) },
            { title: "Не сопоставлено", render: (_, row) => number(row.counts.not_found || 0) },
            { title: "Предупреждения", render: (_, row) => number(row.warnings) },
            { title: "Покрытие, %", render: (_, row) => row.coverage === null ? "-" : number(row.coverage) },
            { title: "Дата каталога", render: (_, row) => dateValue(row.received) },
          ]} />
      ) : <Empty description="Результатов сопоставления пока нет" />}
    </Space>
  );
}

function Products({ issues, view, refresh, open }: {
  issues: boolean; view?: Overview; refresh: string; open: (id: string) => void;
}) {
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const [selection, setSelection] = useState<string>();
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [sort, setSort] = useState("name:asc");
  const [sortKey, direction] = sort.split(":");
  const params = new URLSearchParams({
    q: search, offset: String((page - 1) * 25), sort: sortKey, descending: String(direction === "desc"), ...filters,
  });
  if (selection) {
    const [market, model] = selection.split(":");
    params.set("market", market);
    if (model) params.set("model", model);
  }
  if (issues && !params.has("problem")) params.set("problem", "all");
  const viewPage = useResource<Page<Entry>>(root + "/items?" + params, refresh);
  const labels = view?.labels ?? noLabels;
  const issueCounts = new Map<string, number>();
  for (const stats of view?.summary ?? []) {
    for (const [state, count] of Object.entries(stats.counts)) {
      if (state !== "automatic" && state !== "manual") {
        issueCounts.set(state, (issueCounts.get(state) ?? 0) + count);
      }
    }
  }
  function filter(key: string, value?: string) {
    setFilters((old) => {
      const next = { ...old };
      if (value) next[key] = value;
      else delete next[key];
      return next;
    });
    setPage(1);
  }
  const columns: ColumnsType<Entry> = [
    { title: "Маркетплейс", width: 125, render: (_, row) => scopeLabel(row.product.scope) },
    { title: "Внешний артикул", width: 135, render: (_, row) => (
      <Button type="link" onClick={() => open(row.id)}>{valueText(row.product.article || row.product.external_key)}</Button>
    ) },
    { title: "Наименование", width: 210, render: (_, row) => valueText(row.product.name) },
    { title: "Размер", width: 85, render: (_, row) => valueText(row.product.sizes) },
    ...(issues ? [
      { title: "Проблема", width: 200, render: (_: unknown, row: Entry) =>
        row.available && row.decision.warnings.length ? row.decision.warnings.map((code) => labels.warnings[code]).filter(Boolean).join(", ") : statusLabel(row, labels) },
      { title: "Кандидатов", width: 95, render: (_: unknown, row: Entry) => number(row.decision.candidates.length) },
    ] : [
      { title: "Код 1С", width: 90, render: (_: unknown, row: Entry) => valueText(row.decision.target?.code) },
      { title: "Артикул 1С", width: 120, render: (_: unknown, row: Entry) => valueText(row.decision.target?.article) },
      { title: "Характеристика 1С", width: 135, render: (_: unknown, row: Entry) => valueText(row.decision.target?.size) },
      { title: "Способ", width: 125, render: (_: unknown, row: Entry) => labels.methods[row.decision.method] || "-" },
    ]),
    { title: "Статус", width: 160, render: (_, row) => statusLabel(row, labels) },
  ];
  return (
    <Space orientation="vertical" className="matching-stack" size="middle">
      <Space wrap>
        <Input.Search className="matching-select" aria-label="Поиск товара" placeholder="Поиск товара" title={searchHelp}
          aria-describedby={issues ? "matching-issues-search" : "matching-items-search"}
          allowClear onSearch={(value) => { setSearch(value); setPage(1); }} />
        <span hidden id={issues ? "matching-issues-search" : "matching-items-search"}>{searchHelp}</span>
        <Select className="matching-select" aria-label="Маркетплейс" placeholder="Маркетплейс" allowClear options={marketOptions}
          onChange={(value) => { setSelection(value); setPage(1); }} />
        <Select className="matching-select" aria-label="Статус соответствия" placeholder="Статус" allowClear
          options={setOptions(labels.statuses).map((option) => issues && issueCounts.has(option.value)
            ? { ...option, label: option.label + " (" + number(issueCounts.get(option.value) ?? 0) + ")" }
            : option)}
          onChange={(value) => filter("state", value)} />
        {issues ? (
          <Select className="matching-select" aria-label="Категория проблемы" value={filters.problem ?? "all"}
            options={[
              { value: "all", label: "Блокирующие проблемы" },
              { value: "warnings", label: "Предупреждения" },
              { value: "missing", label: "Отсутствуют в каталоге" },
            ]} onChange={(value) => filter("problem", value)} />
        ) : (
          <Select className="matching-select" aria-label="Способ сопоставления" placeholder="Способ сопоставления" allowClear
            options={setOptions(labels.methods)} onChange={(value) => filter("method", value)} />
        )}
        <Select className="matching-select" aria-label="Сортировка соответствий" value={sort}
          options={Object.entries({ name: "наименования", article: "артикула", updated: "даты решения" })
            .flatMap(([key, label]) => [
              { value: key + ":asc", label: "По возрастанию " + label },
              { value: key + ":desc", label: "По убыванию " + label },
            ])} onChange={(value) => { setSort(value); setPage(1); }} />
      </Space>
      {viewPage?.error && <Alert title={userText(viewPage.error)} type="error" />}
      <Table<Entry> className="matching-table" size="small" rowKey="id" columns={columns}
        scroll={{ x: issues ? 1000 : 1200 }} loading={!viewPage} dataSource={viewPage?.data?.items ?? []}
        pagination={{ current: page, total: viewPage?.data?.total ?? 0, pageSize: 25, onChange: setPage, showSizeChanger: false }} />
    </Space>
  );
}

function targetTitle(value: Target) {
  if (value.missing) return "Вариант отсутствует в справочнике 1С";
  return [value.code, value.article, value.name, value.size || "Без характеристики"].map(valueText).join(" - ");
}

function MappingDetail({ id, labels, sourceRevision, close, reload }: {
  id: string; labels: Labels; sourceRevision: string; close: () => void; reload: () => void;
}) {
  const [version, refresh] = useState(0);
  const [historyPage, setHistoryPage] = useState(1);
  const [chosen, setChosen] = useState<Target>();
  const [card, setCard] = useState<string>();
  const [confirm, setConfirm] = useState(false);
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [revoke, setRevoke] = useState(false);
  const journal = useJournal<History>(root + "/items/" + id + "/history", "решений по товару", () => {
    setHistoryPage(1);
    refresh(value => value + 1);
  });
  const detailRevision = sourceRevision + ":" + version;
  const data = useResource<Entry>(root + "/items/" + id, detailRevision);
  const history = useResource<{ items: History[] }>(root + "/items/" + id + "/history?limit=26&offset=" + (historyPage - 1) * 25, detailRevision);
  const events = history?.data?.items ?? [];
  const record = data?.data;
  const decision = record?.decision;
  const target = decision?.target;
  const confirmed = decision?.status === "automatic" || decision?.status === "manual";
  const catalogUnavailable = decision?.warnings.includes("catalog_unavailable");
  async function save() {
    if (!record || (revoke ? !reason.trim() : !chosen)) return;
    setBusy(true);
    setError("");
    try {
      await api(root + "/items/" + id + "/decision", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          mode: revoke ? "revoke" : target && (target.item !== chosen?.item || target.characteristic !== chosen?.characteristic) ? "replace" : "confirm",
          revision: record.revision, item: revoke ? null : chosen?.item, characteristic: revoke ? null : chosen?.characteristic || null,
          confirmed: true, ...(reason.trim() ? { reason: reason.trim() } : {}),
        }),
      });
      setConfirm(false); setReason(""); setChosen(undefined); setHistoryPage(1); refresh((n) => n + 1); reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function selectTarget(value: Target) {
    setChosen(value); setRevoke(false); setConfirm(true); setError(""); setReason("");
  }
  return (
    <>
      <Modal open title="Сведения о соответствии" width={1050} footer={null} onCancel={close}
        classNames={{ header: "matching-detail-header" }}>
        {data?.error && <Alert type="error" title={userText(data.error)} />}
        {record && decision && (
          <div className="matching-detail">
            <Descriptions title="Товар маркетплейса" bordered size="small" column={{ xs: 1, md: 2 }} items={[
              { label: "Маркетплейс", children: scopeLabel(record.product.scope) },
              { label: "Кабинет", children: cabinetLabel(record.product.scope) },
              { label: "Наименование", children: valueText(record.product.name) },
              { label: "Артикул", children: valueText(record.product.article) },
              { label: "Бренд", children: valueText(record.product.brand) },
              { label: "Размер", children: valueText(record.product.sizes) },
              { label: "Штрихкоды", children: valueText(record.product.barcodes) },
              ...Object.entries(record.product.identifiers).flatMap(([key, value]) =>
                identifierLabels[key] && valueText(value) !== "-" ? [{ label: identifierLabels[key], children: valueText(value) }] : []),
            ]} />
            <Descriptions title="Решение" bordered size="small" column={{ xs: 1, md: 2 }} items={[
              { label: "Статус", children: statusLabel(record, labels) },
              { label: "Способ", children: labels.methods[decision.method] || "-" },
              { label: "Товар 1С", children: target ? targetTitle(target) : "-" },
              { label: "Бренд и коллекция", children: valueText([target?.brand, target?.collection]) },
              { label: "Штрихкоды 1С", children: valueText(target?.barcodes) },
              { label: "Упаковка", children: valueText(target?.package_labels) },
              { label: "Пометка удаления", children: target ? yesNo(!!(target.deleted || target.characteristic_deleted)) : "-" },
              { label: "Идентификация", children: yesNo(decision.identifiable) },
              { label: "Пересчет количества", children: yesNo(decision.quantity_valid) },
              { label: "Обновлено", children: dateValue(record.updated) },
            ]} />
            {target && <Button onClick={() => setCard(target.item)}>Открыть карточку 1С</Button>}
            {decision.warnings.length > 0 && (
              <Alert title="Предупреждения" type="warning" description={
                <ul>{decision.warnings.map((code) => <li key={code}>{labels.warnings[code] || "Требуется проверка данных"}</li>)}</ul>
              } />
            )}
            {!!record.product.signals?.attribute_8292?.length && <Typography.Text>Альтернативный артикул Ozon {valueText(record.product.signals.attribute_8292)}</Typography.Text>}
            {record.available !== 0 && !confirmed && (
              decision.candidates.length ? (
                <div className="matching-detail-section">
                  <Typography.Title level={5} className="matching-detail-title">Кандидаты 1С</Typography.Title>
                  <div className="matching-candidates">
                  {decision.candidates.map((candidate) => (
                    <div className="matching-candidate" key={candidate.item + ":" + candidate.characteristic}>
                      <Typography.Text>{targetTitle(candidate)}</Typography.Text>
                      {!candidate.missing && <>
                        <Button type="link" onClick={() => setCard(candidate.item)}>Карточка 1С</Button>
                        <Button disabled={catalogUnavailable} onClick={() => selectTarget(candidate)}>Выбрать</Button>
                      </>}
                    </div>
                  ))}
                  </div>
                </div>
              ) : <Typography.Text type="secondary">Кандидаты 1С не найдены.</Typography.Text>
            )}
            {decision.method === "manual" && <Button onClick={() => { setRevoke(true); setConfirm(true); setChosen(undefined); setError(""); setReason(""); }}>
              Снять ручное подтверждение
            </Button>}
            <div className="matching-detail-section">
            <Typography.Title level={5} className="matching-detail-title">История решений</Typography.Title>
            {journal.actions}
            <Table<History> className="matching-table" size="small" rowKey="revision" pagination={false}
              scroll={{ x: 760 }} dataSource={events.slice(0, 25)} loading={!history}
              locale={{ emptyText: "История решений пока пуста" }} columns={[
                { title: "Дата и время", width: 135, render: (_, event) => dateValue(event.created) },
                { title: "Способ", width: 115, render: (_, event) => event.source === "manual" ? "Вручную" : "Автоматически" },
                { title: "Решение", width: 160, render: (_, event) => (
                  <>
                    {event.available === 0 ? "Отсутствует в актуальном каталоге"
                      : event.source === "manual" && !event.decision.target ? "Ручное подтверждение снято"
                      : event.source === "manual" && event.previous_target
                        && (event.previous_target.item !== event.decision.target?.item
                          || event.previous_target.characteristic !== event.decision.target?.characteristic)
                        ? "Соответствие изменено"
                        : labels.statuses[event.decision.status] || "-"}
                    {(event.valid_from || event.valid_until) && (
                      <div>Период применимости {dateValue(event.valid_from)} - {dateValue(event.valid_until)}</div>
                    )}
                  </>
                ) },
                { title: "Товар 1С", render: (_, event) => {
                  const value = event.decision.target || event.previous_target;
                  if (!value) return "-";
                  return event.decision.target ? targetTitle(value) : "Предыдущий вариант - " + targetTitle(value);
                } },
                { title: "Комментарий", width: 190, render: (_, event) => displaySeparators(valueText(event.reason)) },
                journal.column(events.slice(0, 25)),
              ]} />
            {history?.error && <Alert title={userText(history.error)} type="error" />}
            {(historyPage > 1 || events.length > 25) && (
              <Space>
                <Button disabled={historyPage === 1} onClick={() => setHistoryPage((value) => value - 1)}>Ранее открытая страница</Button>
                <Button disabled={events.length <= 25} onClick={() => setHistoryPage((value) => value + 1)}>Более ранние решения</Button>
              </Space>
            )}
            </div>
          </div>
        )}
      </Modal>
      <Modal title="Карточка товара 1С" open={!!card} footer={null} width={1100} onCancel={() => setCard(undefined)}>
        {card && <MasterDetails key={card} id={card} version={record?.master || ""} />}
      </Modal>
      <Modal title={revoke ? "Снять подтверждение?" : "Подтвердить выбранную связь?"} open={confirm} onCancel={() => setConfirm(false)}
        onOk={() => void save()} okText="Подтвердить" cancelText="Отмена" confirmLoading={busy}
        okButtonProps={{ disabled: revoke ? !reason.trim() : !chosen }}>
        <Space orientation="vertical" className="matching-stack">
          {chosen && <Typography.Text>{targetTitle(chosen)}</Typography.Text>}
          <Input.TextArea aria-label={revoke ? "Причина решения" : "Комментарий (необязательно)"}
            placeholder={revoke ? "Причина решения" : "Комментарий (необязательно)"} value={reason}
            maxLength={500} onChange={(e) => setReason(e.target.value)} />
          {error && <Alert title={userText(error)} type="error" />}
        </Space>
      </Modal>
    </>
  );
}

export default function ProductMatchingPage() {
  const [refresh, setRefresh] = useState(0);
  const [record, setRecord] = useState<string>();
  const [tab, setTab] = useState("overview");
  const status = useResource<Overview>(root + "/status", refresh, true);
  const view = status?.data;
  const reload = () => setRefresh((value) => value + 1);
  const sourceRevision = JSON.stringify([
    view?.last, view?.master?.formed_at, view?.summary.filter((row) => row.source_unavailable).map((row) => row.scope),
  ]);
  const tableRevision = sourceRevision + ":" + refresh;
  return (
    <div className="matching-stack">
      <PageHeader title={matchingTitle} description="Сопоставление товаров маркетплейсов со справочником номенклатуры 1С." />
      {status?.error && <Alert title={userText(status.error)} type="error" />}
      <Tabs activeKey={tab} onChange={setTab} items={[
        { key: "overview", label: "Обзор", children: <Summary view={view} reload={reload} /> },
        { key: "mappings", label: "Соответствия", children: tab === "mappings" ? <Products issues={false} view={view} refresh={tableRevision} open={setRecord} /> : null },
        { key: "issues", label: "Проблемы", children: tab === "issues" ? <Products issues view={view} refresh={tableRevision} open={setRecord} /> : null },
        { key: "history", label: "История", children: tab === "history" && (
          <MatchingHistory revision={[view?.last, view?.operation?.id, view?.last_check_at, view?.state].join(":")} />
        ) },
      ]} />
      {record && <MappingDetail key={record} id={record} labels={view?.labels ?? noLabels} sourceRevision={sourceRevision}
        close={() => setRecord(undefined)} reload={reload} />}
    </div>
  );
}
