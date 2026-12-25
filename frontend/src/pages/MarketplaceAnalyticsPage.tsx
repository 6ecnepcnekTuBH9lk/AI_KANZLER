import { acceptPublication, cachedView, clearAnalyticsSession, currentPublication, rememberView, updateAttempt } from "./analyticsSession";
import { useEffect, useLayoutEffect, useState } from "react";
import { Alert, Button, Collapse, Drawer, Empty, Input, Select, Space, Spin, Tabs } from "antd";
import { api, isRunning, type Job } from "../api";
import { displayMessage } from "../app/displayText";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { PageHeader } from "../app/PageHeader";
import { marketplaceAnalyticsDescription, marketplaceAnalyticsTitle } from "../config/modules";
import { Overview, ProductOverview, type OverviewSnapshot } from "./MarketplaceOverview";

import { Assortment, initialOrder, type Product, type Order } from "./MarketplaceAssortment";
import { Finance, type FinanceTotals } from "./MarketplaceFinance";
import { Extended, type ExtendedSnapshot } from "./MarketplaceExtended";
import type { Comparison } from "./marketplaceOverviewModel";

const root = "/api/marketplace-analytics";
const markets: Record<string, string> = {
  wb: "Wildberries", ozon: "Ozon", yandex: "Яндекс Маркет", lamoda: "Lamoda",
  "lamoda-fbo": "Lamoda FBO", "lamoda-fbs": "Lamoda FBS",
};
const tabs = [["overview", "Обзор"], ["assortment", "Ассортимент"], ["finance", "Финансы"],
  ["extended", "Расширенная аналитика"]] as const;
const facets = [["shop", "Магазин"], ["category", "Категория"], ["brand", "Бренд"],
  ["collection", "Коллекция"], ["size", "Размер"]] as const;
type Period = { start: string; end: string };
export type Snapshot = OverviewSnapshot & ExtendedSnapshot & {
  publication: { published_at: string; current: Period; previous: Period; source_failures?: string[]; ozon_order_method?: string } | null;
  update_attempt?: { day: string; missing_sources: Record<string, string[]> };
  source_labels?: Record<string, string>;
  period?: Period; comparison?: Period;
  items?: Product[]; total?: number; options?: Record<string, string[]>;
  financial?: { market?: string; kind: string; currency: string; operations: number; mapped: number; valued: number; amount: string | null }[];
  components?: { market: string; label: string; currency: string; operations: number; amount: string | null }[];
  finance_areas?: { market: string; title: string; current: FinanceTotals; previous: FinanceTotals; comparison_details?: Comparison }[];
  currencies?: { currency: string; operations: number; amount: string | null }[];
};
const stamp = new Intl.DateTimeFormat("ru-RU", {
  day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Europe/Moscow",
});
const shortDate = (value: string) => value.split("-").reverse().join(".");
const range = (period?: Period) => period ? `${shortDate(period.start)} - ${shortDate(period.end)}` : "-";

function analyticsMessage(value: string) {
  return displayMessage(value)
    .replace(/в финансовой витрине/gi, "на вкладке «Финансы»")
    .replace(/(?:Аналитическая )?витрина не обновлена/gi, "Данные не обновлены")
    .replace(/(?:Аналитическая )?витрина обновлена/gi, "Данные обновлены")
    .replace(/сборку витрины/gi, "обновление данных")
    .replace(/итоги витрины/gi, "итоги")
    .replace(/витрин[а-я]*/gi, "аналитических данных");
}

export default function MarketplaceAnalyticsPage() {
  const [selectedTab, setTab] = useState("overview");
  const tab = tabs.find(([key]) => key === selectedTab)?.[0] ?? "overview";
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState("");
  const searching = search !== (filters.q ?? "");
  useEffect(() => {
    if (!searching) return;
    const timer = setTimeout(() => {
      setFilters(previous => ({ ...previous, q: search }));
      setPage(1);
    }, 300);
    return () => clearTimeout(timer);
  }, [search, searching]);

  const [view, setView] = useState<{ tab: string; data: Snapshot }>();
  const [options, setOptions] = useState<Snapshot["options"]>();
  const [loaded, setLoaded] = useState<{ key: string; error?: string }>();
  const [busy, setBusy] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const [jobError, setJobError] = useState("");
  const [revision, setRevision] = useState(0);
  const [order, setOrder] = useState<Order>(initialOrder);
  const [detailError, setDetailError] = useState("");
  const [detail, setDetail] = useState<Product>();
  const [detailView, setDetailView] = useState<Snapshot>();
  const activeJob = job && isRunning(job) ? job.id : null;
  const args = new URLSearchParams(Object.entries({ ...filters, ...(tab === "assortment" ? order : { sort: "units" }), offset: String((page - 1) * 30) }).filter(([, val]) => val));
  const request = `${root}/snapshot/${tab}?${args}`;
  const requestKey = `${revision}:${request}`;
  const loading = searching || loaded?.key !== requestKey;
  const error = !loading ? loaded.error : undefined;
  const snapshot = view?.data;

  function refresh() {
    clearAnalyticsSession();
    setRevision(value => value + 1);
  }

  function update(name: string, value?: string) {
    setFilters(previous => ({ ...previous, [name]: value ?? "" }));
    setPage(1);
  }

  useLayoutEffect(() => {
    if (searching) return;
    const controller = new AbortController();
    const show = (data: Snapshot) => {
      setView({ tab, data });
      setLoaded({ key: requestKey });
    };
    const cached = cachedView(request);
    if (cached) {
      show(cached);
      return;
    }
    const requestedVersion = currentPublication();
    void api<Snapshot>(request, { signal: controller.signal })
      .then(data => {
        if (controller.signal.aborted) return;
        const changed = acceptPublication(data, requestedVersion === currentPublication());
        if (data.publication && !rememberView(request, data)) {
          setRevision(value => value + 1);
          return;
        }
        updateAttempt(data);
        show(data);
        if (changed) setRevision(value => value + 1);
      })
      .catch(e => { if (!controller.signal.aborted) setLoaded({ key: requestKey, error: (e as Error).message }); });
    return () => controller.abort();
  }, [request, requestKey, tab, searching]);

  useEffect(() => {
    let controller: AbortController | undefined;
    async function verify() {
      if (document.hidden) return;
      controller?.abort();
      controller = new AbortController();
      const { signal } = controller;
      const requestedVersion = currentPublication();
      try {
        const data = await api<Snapshot>(`${root}/snapshot/filters`, { signal });
        if (signal.aborted) return;
        const changed = acceptPublication(data, requestedVersion === currentPublication());
        if ((data.publication?.published_at ?? "") !== currentPublication()) return;
        setOptions(data.options);
        if (changed) {
          setDetail(undefined);
          setRevision(value => value + 1);
        } else if (data.update_attempt) {
          updateAttempt(data);
          setView(old => old && old.data.publication?.published_at === data.publication?.published_at
            && JSON.stringify(old.data.update_attempt) !== JSON.stringify(data.update_attempt)
            ? { tab: old.tab, data: { ...old.data, update_attempt: data.update_attempt, source_labels: data.source_labels } }
            : old);
        }
      } catch { /* Keep the last verified options on a transient polling failure. */ }
    }
    void verify();
    const timer = window.setInterval(verify, 60000);
    window.addEventListener("focus", verify);
    return () => {
      controller?.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", verify);
    };
  }, [revision]);

  useEffect(() => {
    if (!detail) return;
    const controller = new AbortController();
    const args = new URLSearchParams(Object.entries(filters).filter(([, value]) => value));
    args.set("product", detail.product);
    args.set("size", detail.size);
    args.set("exact_size", "true");
    const key = `${root}/snapshot/overview?${args}`;
    const cached = cachedView(key);
    if (cached) {
      setDetailView(cached);
      return;
    }
    void api<Snapshot>(key, { signal: controller.signal })
      .then(data => {
        if (controller.signal.aborted) return;
        if (acceptPublication(data) || !rememberView(key, data)) {
          setDetail(undefined);
          setRevision(value => value + 1);
        } else setDetailView(data);
      })
      .catch(error => { if (!controller.signal.aborted) setDetailError(analyticsMessage(error.message)); });
    return () => controller.abort();
  }, [detail, filters, revision]);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll(id: string) {
      try {
        const current = await api<Job>(`${root}/operations/${id}`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setJob(current);
        if (isRunning(current)) timer = setTimeout(() => void poll(id), 1200);
        else refresh();
      } catch (e) {
        if (!controller.signal.aborted) setJobError((e as Error).message);
      }
    }
    if (activeJob) void poll(activeJob);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [activeJob]);

  async function rebuild() {
    setBusy(true);
    setJobError("");
    try {
      const { id } = await api<{ id: string }>(`${root}/build`, { method: "POST" });
      const current = await api<Job>(`${root}/operations/${id}`);
      setJob(current);
      if (!isRunning(current)) refresh();
    } catch (e) { setJobError((e as Error).message); }
    finally { setBusy(false); }
  }

  const data = view?.tab === tab ? snapshot : undefined;
  const content = !data ? null :
    !data.publication ? <Empty description="Нет опубликованной аналитики. Проверьте получение данных в разделе администрирования и нажмите «Обновить данные»." /> :
    tab === "overview" ? <Overview data={data} /> : tab === "finance" ? <Finance data={data} /> :
    tab === "extended" ? <Extended data={data} priceParams={{ ...filters, published_at: data.publication.published_at }} /> : <Assortment items={data.items ?? []} total={data.total ?? 0} order={order} page={page}
      onOrder={next => { setOrder(next); setPage(1); }} onPage={setPage}
      open={row => { setDetailView(undefined); setDetailError(""); setDetail(row); }} />;

  return <div className="marketplace-analytics module-stack">
    <PageHeader title={marketplaceAnalyticsTitle} department="Маркетплейсы" description={marketplaceAnalyticsDescription} />
    <Space wrap align="center">
      <span className="muted">{snapshot?.publication ? `Данные обновлены ${stamp.format(new Date(snapshot.publication.published_at))}` : "Дата и время обновления данных"}</span>
      <Button onClick={() => void rebuild()} loading={busy} disabled={Boolean(activeJob)}>Обновить данные</Button>
    </Space>
    {snapshot?.update_attempt && <Alert type="warning" showIcon message="Обновление данных отложено"
      description={`Цикл ${snapshot.update_attempt.day}: отсутствуют обязательные источники - ${Object.keys(snapshot.update_attempt.missing_sources).map(key => snapshot.source_labels?.[key] ?? key).join(", ")}. ${snapshot.publication ? `Действующая публикация сохранена. Периоды - ${range(snapshot.publication.previous)} / ${range(snapshot.publication.current)}.` : "Пригодная публикация пока отсутствует."}`} />}
    {!!snapshot?.publication?.source_failures?.length && <Alert type="warning" showIcon message="Ограниченная полнота данных"
      description={`Недоступные источники - ${snapshot.publication.source_failures.map(key => snapshot.source_labels?.[key] ?? key).join(", ")}.`} />}
    {(job || jobError || busy) && <OperationStatusBar job={job} error={jobError} submitting={busy} timeZone="Europe/Moscow"
      formatMessage={value => job?.status === "running" && !jobError ? analyticsMessage(value).replace(/\.+$/, "") : analyticsMessage(value)} />}
    <Space wrap className="marketplace-analytics-filters" align="end">
      <Select aria-label="Маркетплейс" allowClear placeholder="Все площадки" value={filters.market || undefined}
        onChange={value => update("market", value)} options={Object.entries(markets).map(([value, label]) => ({ value, label }))} />
      {facets.map(([key, title]) => <Select key={key} aria-label={title} value={filters[key] || undefined}
        placeholder={title} allowClear showSearch onChange={value => update(key, value)}
        options={(options?.[key] ?? []).map(value => ({ value, label: key === "category" && value === "<>" ? "Без категории" : value }))} />)}
      <Input aria-label="Поиск по товарам" placeholder="Наименование, код или артикул" value={search}
        onChange={event => setSearch(event.target.value)} allowClear />
      <Button onClick={() => { setSearch(""); setFilters({}); setPage(1); }}>Сбросить</Button>
    </Space>
    {snapshot?.publication && <Collapse size="small" className="marketplace-analytics-periods" items={[{ key: "periods", label: `Периоды - ${range(snapshot.period)} / ${range(snapshot.comparison)}`,
      children: <Space wrap className="marketplace-analytics-filters">{([
        ["start", "Текущий с", snapshot.publication.current.start], ["end", "Текущий по", snapshot.publication.current.end],
        ["compare_start", "Сравнение с", snapshot.publication.previous.start], ["compare_end", "Сравнение по", snapshot.publication.previous.end],
      ] as const).map(([key, title, fallback]) => <label key={key}>{title}
        <Input type="date" value={filters[key] || fallback} onChange={event => update(key, event.target.value)}
          min={snapshot.publication?.previous.start} max={snapshot.publication?.current.end} /></label>)}</Space>,
    }]} />}
    <Tabs activeKey={tab} className={loading ? "marketplace-analytics-loading" : undefined}
      onChange={key => { setTab(key); setPage(1); }} items={tabs.map(([key, label]) => ({
      key, label, children: tab === key ? <>
        {loading && <div className="gmroi-loading" role="status" aria-label="Загрузка аналитики"><Spin /></div>}
        {error && <Alert type="error" title={analyticsMessage(error)} />}
        {!loading && !error && content && <div>{content}</div>}
      </> : null,
    }))} />
    <Drawer open={Boolean(detail)} onClose={() => setDetail(undefined)} size="var(--product-panel-width)" rootClassName="marketplace-product-panel" title={detail?.name || detail?.article || "Карточка товара"}>
      {detail && <>
        <div className="marketplace-product-context">
          <div>{[detail.code, detail.article, detail.item_type, detail.brand, detail.collection, detail.color,
            detail.size ? `Размер ${detail.size}` : "Без размера"].filter(Boolean).join(" - ")}</div>
          {detailView && <div>Текущий период - {range(detailView.period)}. Предыдущий - {range(detailView.comparison)}</div>}
        </div>
        {detailError ? <Alert type="error" title={detailError} /> : detailView ? <ProductOverview data={detailView} />
          : <div className="gmroi-loading" role="status" aria-label="Загрузка товара"><Spin /></div>}
      </>}
    </Drawer>
  </div>;
}
