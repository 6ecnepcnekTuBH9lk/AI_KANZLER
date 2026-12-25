import { useEffect, useState } from "react";
import { Card, Empty, Segmented, Select, Spin, Statistic, Table } from "antd";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api";
import { displayMessage } from "../app/displayText";
import { KpiFlip } from "./MarketplaceKpiFaces";
import { colors, DeferredBlock } from "./MarketplaceOverview";
import { kinds, marketNames, number, percent, type Value } from "./marketplaceOverviewModel";

type Report = Record<string, Value>;
type Engagement = { funnel?: Report | null; wb_funnel?: Report | null; boost?: Report | null };
type Reach = { day: string; value: number | null; positions: number; mapped: number; known: number;
  sources: number; expected: number; complete: boolean };
type Coverage = { stock?: Reach; price?: Reach };
type Stock = { market: string; source: string; title: string; label: string; observed_at: string;
  day: string; units: number | null; known: number; positions: number };
type Price = { source: string; market: string; model: string; shop: string; currency: string; positions: number;
  minimum: string; maximum: string; discount: Value; paired_positions: number; observed_at: string;
  bands?: { limits: number[]; counts: number[] } };
type Operation = { market: string; model: string; operations: number; units: number | null };
export type ExtendedSnapshot = Engagement & {
  selected_market?: string; periods_comparable?: boolean; previous_engagement?: Engagement;
  period?: { start: string; end: string }; comparison?: { start: string; end: string };
  reach?: Coverage; previous_reach?: Coverage; observation_days?: string[];
  operational?: (Operation & { kind: string; shop: string })[];
  stocks?: Stock[]; stock_history?: Stock[]; listed_prices?: Price[];
  sizes?: { size: string; units: number }[];
  collections?: { collection: string; units: number }[];
  return_reasons?: (Operation & { reason: string })[];
};

const date = (value: string) => value.split("-").reverse().join(".");
const stamp = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short", timeZone: "Europe/Moscow" });
const observed = (value: string) => stamp.format(new Date(value));
const text = (value?: Value) => value == null ? "-" : number.format(Number(value));
const compare = (a: string, b: string) => a.localeCompare(b, "ru", { numeric: true });
const byValue = (a?: Value, b?: Value) => a == null ? (b == null ? 0 : 1) : b == null ? -1 : Number(a) - Number(b);
const platform = (row: { market: string; model: string }) => [marketNames[row.market], row.model].filter(Boolean).join(" ");
const pagination = { defaultPageSize: 5, showSizeChanger: true, pageSizeOptions: [5, 10, 20, 30], hideOnSinglePage: true, size: "small" as const };
const hasValues = (report?: Report | null) => !!report && Object.values(report).some(v => v != null);

function Delta({ now, before, points = false, inverse = false }: {
  now?: Value; before?: Value; points?: boolean; inverse?: boolean;
}) {
  if (now == null || before == null || (!points && !Number(before))) return <span className="muted">-</span>;
  const diff = Number(now) - Number(before);
  const value = points ? diff : diff * 100 / Math.abs(Number(before));
  return <span className={!diff ? "muted" : (diff > 0) !== inverse ? "marketplace-change-positive" : "marketplace-change-negative"}>
    {value > 0 ? "+" : ""}{text(value)} {points ? "п.п." : "%"}
  </span>;
}

function reachLimitation(data: ExtendedSnapshot, key: keyof Coverage) {
  const now = data.reach?.[key], prev = data.previous_reach?.[key];
  if (!now || !prev) return "Для сравнения нужны снимки за оба периода.";
  if (now.day !== data.period?.end || prev.day !== data.comparison?.end)
    return "Нет снимков на обе даты окончания периодов.";
  if (!now.complete || !prev.complete) return "Неполное покрытие источников, количества или сопоставлений.";
  if (!data.periods_comparable) return "Нужны равные непересекающиеся периоды.";
  if (!prev.value) return "Предыдущее значение равно нулю.";
}

function Summary({ data }: { data: ExtendedSnapshot }) {
  const cards = [];
  for (const key of ["stock", "price"] as const) {
    const now = data.reach?.[key], prev = data.previous_reach?.[key];
    if (!now && !prev) continue;
    const saleable = key === "stock";
    const comparable = data.periods_comparable && now?.complete && prev?.complete &&
      now.day === data.period?.end && prev.day === data.comparison?.end;
    cards.push({
      title: saleable ? "Товары в наличии" : "Товары с ценой",
      explanation: saleable ? "Уникальная номенклатура 1С с положительным остатком хотя бы в одном канале. Резерв отдельно не прибавляем."
        : "Уникальная номенклатура 1С с опубликованной ценой. Один товар учитываем один раз независимо от размеров, валют и площадок.",
      note: reachLimitation(data, key), value: now?.value, previous: prev?.value, comparable, previousDay: prev?.day,
      details: now && <>На {date(now.day)} - источников {now.sources} из {now.expected}<br />
        Сопоставлено строк {text(now.mapped)} из {text(now.positions)}
        {now.known < now.positions && <div>Количество известно для {text(now.known)} строк</div>}</>,
    });
  }
  for (const [report, field, title, explanation] of [
    ["wb_funnel", "opens", "Открытия карточек WB", "Открытия карточек Wildberries за выбранный период. Повторные открытия входят в показатель."],
    ["boost", "clicks", "Клики с бустом Яндекс Маркета", "Клики по предложениям с бустом продаж за выбранный период. Это часть трафика Яндекс Маркета."],
  ] as const) {
    const value = data[report]?.[field], previous = data.previous_engagement?.[report]?.[field];
    if (value == null && previous == null) continue;
    const note = value == null || previous == null ? "Нет полного отчета за точные границы одного из периодов."
      : !data.periods_comparable ? "Нужны равные непересекающиеся периоды."
      : !Number(previous) ? "Предыдущее значение равно нулю." : undefined;
    cards.push({ title, explanation, value, previous, note, comparable: data.periods_comparable });
  }
  return !cards.length ? null : <div className="marketplace-overview-cards" data-count={cards.length}>
    {cards.map(card => <Card className="marketplace-kpi" key={card.title}>
      <KpiFlip title={card.title} explanation={card.explanation} note={card.note}>
        <Statistic title={card.title} value={text(card.value)} />
        <div className="marketplace-kpi-change"><Delta now={card.value} before={card.comparable ? card.previous : null} /></div>
        <div className="marketplace-kpi-previous">{card.previousDay ? "На " + date(card.previousDay) : "Предыдущий период"}: {text(card.previous)}</div>
        {card.details && <div className="marketplace-kpi-details">{card.details}</div>}
      </KpiFlip>
    </Card>)}
  </div>;
}

const availableUnits = (row: Stock) => row.known === row.positions ? row.units : null;
const stockId = (row: Stock) => row.source + "|" + row.label;
function channel(row: Stock) {
  if (row.market === "lamoda") return row.title.replace(/^Остатки /, "");
  if (row.market === "wb") return row.source === "wb-stocks_wb" ? "Склады WB" : "Продавец WB";
  return displayMessage(marketNames[row.market] + " - " + row.label);
}

function Stocks({ rows, history, days }: { rows: Stock[]; history: Stock[]; days: string[] }) {
  const [selected, setSelected] = useState("");
  const [mode, setMode] = useState("channels");
  const options = [...new Map(history.map(r => [stockId(r), r])).values()];
  const active = options.find(row => stockId(row) === selected) ?? options[0];
  const series = history.filter(row => active && stockId(row) === stockId(active));
  const trend = series.length ? days.filter(day => day >= series[0].day && day <= series[series.length - 1].day)
    .map(day => {
      const row = series.find(item => item.day === day);
      return { day: date(day).slice(0, 5), units: row ? availableUnits(row) : null };
    }) : [];
  const last = rows.filter(row => !/резерв/i.test(row.label) && availableUnits(row) != null);
  const max = Math.max(1, ...last.map(row => Number(row.units)));
  return <Card title="Снимки опубликованных остатков">
    <Segmented aria-label="Представление остатков" value={mode} onChange={setMode}
      options={[{ label: "По каналам", value: "channels" }, { label: "По датам", value: "dates", disabled: !history.length }]} />
    <div className="extended-chart">
      {mode === "channels" ? last.length ? last.map(row => <div className="extended-stock" key={stockId(row)}>
        <span>{channel(row)}</span><Meter value={Number(row.units)} max={max} color={colors[row.market]} /><strong>{text(row.units)}</strong>
      </div>) : <Empty description="Нет подтвержденных остатков" /> : <>
        <Select aria-label="Канал остатков" value={active && stockId(active)} onChange={setSelected}
          options={options.map(row => ({ label: channel(row), value: stockId(row) }))} />
        {trend.filter(r => r.units != null).length < 2 ? <Empty description="Для динамики нужны два наблюдения" /> :
          <ResponsiveContainer width="100%" height={228}>
            <LineChart data={trend} margin={{ top: 20, right: 24, bottom: 5 }}>
              <CartesianGrid stroke="#ebebeb" vertical={false} /><XAxis dataKey="day" /><YAxis width={70} tickFormatter={text} allowDecimals={false} />
              <Tooltip formatter={v => text(Number(v))} />
              <Line type="linear" dataKey="units" name="Остаток, шт." stroke={colors[active.market]} strokeWidth={2} connectNulls={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>}
      </>}
    </div>
    <Table size="small" rowKey={stockId} dataSource={rows} scroll={{ x: 620 }} pagination={pagination} columns={[
      { title: "Источник", dataIndex: "title", sorter: (a, b) => compare(a.title, b.title) },
      { title: "Вид остатка", dataIndex: "label", render: displayMessage, sorter: (a, b) => compare(a.label, b.label) },
      { title: "Дата и время наблюдения", dataIndex: "observed_at", render: observed, sorter: (a, b) => compare(a.observed_at, b.observed_at) },
      { title: "Единицы", align: "right", render: (_, row) => text(availableUnits(row)), sorter: (a, b) => byValue(availableUnits(a), availableUnits(b)) },
    ]} />
  </Card>;
}

function Meter({ value, max, color = "#315e78" }: { value: number; max: number; color?: string }) {
  return <span className="extended-meter" aria-hidden="true"><span style={{ background: color, width: (max ? 100 * value / max : 0) + "%" }} /></span>;
}

type PriceHistory = {
  days: string[];
  brands: { brand: string; up: number; down: number; same: number }[];
  offers: { label: string; prices: Record<string, string> }[];
  narrow?: boolean;
};

function PriceChanges({ query, mode, currency }: { query: string; mode: string; currency: string }) {
  const [history, setHistory] = useState<PriceHistory>();
  const [error, setError] = useState("");
  const [index, setIndex] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void api<PriceHistory>("/api/marketplace-analytics/price-history?" + query, { signal: controller.signal })
      .then(result => { if (!controller.signal.aborted) setHistory(result); })
      .catch(() => { if (!controller.signal.aborted) setError("Не удалось получить историю цен"); });
    return () => controller.abort();
  }, [query]);
  if (error) return <Empty description={error} />;
  if (!history) return <div className="gmroi-loading" role="status" aria-label="Загрузка цен"><Spin /></div>;
  if (!history.days || history.days.length < 2) return <Empty description="Для динамики нужны два наблюдения" />;
  const { days, brands, offers } = history;
  if (mode === "item") {
    if (!offers.length) return <Empty description={history.narrow ? "Уточните код или артикул в поиске по товарам" : "Нет повторных наблюдений одной позиции"} />;
    const offer = offers[index];
    const chart = days.map(day => ({ day: date(day).slice(0, 5), value: offer.prices[day] == null ? null : Number(offer.prices[day]) }));
    return <>
      <Select aria-label="Позиция для динамики цен" value={index} onChange={setIndex} showSearch={{ optionFilterProp: "label" }}
        options={offers.map((o, i) => ({ value: i, label: o.label }))} />
      <ResponsiveContainer width="100%" height={200}>
        <LineChart data={chart} margin={{ top: 18, right: 24 }}>
          <CartesianGrid vertical={false} stroke="#ebebeb" /><XAxis dataKey="day" /><YAxis tickFormatter={text} width={78} />
          <Tooltip formatter={v => text(Number(v))} />
          <Line type="linear" dataKey="value" name={"Цена, " + currency} connectNulls={false} stroke="#315e78" strokeWidth={2} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </>;
  }
  if (!brands.length) return <Empty description="Нет сопоставимых позиций" />;
  const max = Math.max(...brands.flatMap(b => [b.up, b.down]));
  return <>
    <div className="marketplace-metric-note">Одинаковые предложения и размеры на {date(days[0])} и {date(days[days.length - 1])}</div>
    <Table rowKey="brand" size="small" pagination={{ ...pagination, showSizeChanger: false }} scroll={{ x: 470 }} dataSource={brands}
      columns={[
        { title: "Бренд", dataIndex: "brand", sorter: (a, b) => compare(a.brand, b.brand) },
        { title: "Подорожало", align: "right", sorter: (a, b) => a.up - b.up,
          render: (_, r) => <>{text(r.up)}<Meter value={r.up} max={max} /></> },
        { title: "Подешевело", align: "right", sorter: (a, b) => a.down - b.down,
          render: (_, r) => <>{text(r.down)}<Meter value={r.down} max={max} color="#aea79e" /></> },
        { title: "Без изменений", dataIndex: "same", align: "right", render: text, sorter: (a, b) => a.same - b.same },
      ]} />
  </>;
}

const priceId = (row: Price) => JSON.stringify([row.source, row.shop, row.currency, row.model]);
function Prices({ rows, params }: { rows: Price[]; params: Record<string, string> }) {
  const [mode, setMode] = useState("bands");
  const [selected, setSelected] = useState("");
  const item = rows.find(row => priceId(row) === selected) ?? rows.find(row => row.currency === "RUB") ?? rows[0];
  const query = new URLSearchParams(Object.entries({ ...params, price_source: item.source, price_currency: item.currency,
    price_shop: item.shop }).filter(([, v]) => !!v)).toString();
  const bands = item.bands;
  const chart = bands?.counts.map((count, i) => ({
    band: !i ? "До " + text(bands.limits[0]) : i === bands.limits.length ? "От " + text(bands.limits[i - 1]) :
      text(bands.limits[i - 1]) + " - " + text(bands.limits[i]), count,
  }));
  return <Card title="Снимки опубликованных цен">
    <Select aria-label="Площадка и валюта цен" value={priceId(item)} onChange={setSelected}
      options={rows.map(row => ({ value: priceId(row), label: [platform(row), row.shop, row.currency].filter(Boolean).join(" - ") }))} />
    <div className="extended-chart">
      <Segmented aria-label="Представление цен" value={mode} onChange={setMode}
        options={[{ label: "Диапазоны", value: "bands" }, { label: "По брендам", value: "brands" }, { label: "Цена товара", value: "item" }]} />
      {mode !== "bands" ? <PriceChanges key={query} mode={mode} query={query} currency={item.currency} /> : <>
      <div className="marketplace-metric-note">Позиций по диапазонам цен, {item.currency} - {observed(item.observed_at)}</div>
      {chart && <ResponsiveContainer width="100%" height={245}>
        <BarChart layout="vertical" data={chart} margin={{ right: 20 }}>
          <CartesianGrid horizontal={false} stroke="#ebebeb" /><XAxis type="number" tickFormatter={text} allowDecimals={false} />
          <YAxis type="category" dataKey="band" width={132} interval={0} fontSize={12} />
          <Tooltip formatter={v => text(Number(v))} /><Bar dataKey="count" name="Позиций" fill={colors[item.market]} maxBarSize={24} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>}
      </>}
    </div>
    <Table size="small" rowKey={priceId} dataSource={rows} scroll={{ x: 850 }} pagination={pagination} columns={[
      { title: "Площадка", render: (_, r) => platform(r), sorter: (a, b) => compare(platform(a), platform(b)) },
      { title: "Магазин или страна", render: (_, r) => r.shop || "-", sorter: (a, b) => compare(a.shop, b.shop) },
      { title: "Дата и время наблюдения", dataIndex: "observed_at", render: observed, sorter: (a, b) => compare(a.observed_at, b.observed_at) },
      { title: "Позиций", align: "right", dataIndex: "positions", render: text, sorter: (a, b) => a.positions - b.positions },
      { title: "Валюта", dataIndex: "currency", sorter: (a, b) => compare(a.currency, b.currency) },
      { title: "Минимум", align: "right", dataIndex: "minimum", render: text, sorter: (a, b) => byValue(a.minimum, b.minimum) },
      { title: "Максимум", align: "right", dataIndex: "maximum", render: text, sorter: (a, b) => byValue(a.maximum, b.maximum) },
      { title: "Скидка по парам цен", align: "right", render: (_, r) => r.paired_positions ? percent(r.discount) : "-", sorter: (a, b) => byValue(a.discount, b.discount) },
    ]} />
  </Card>;
}

type Stage = [string, string, string?, string?];
const stages: Record<keyof Engagement, Stage[]> = {
  wb_funnel: [["opens", "Открытия карточек"], ["carts", "В корзину", "cart_rate", "Доля от открытий"],
    ["orders", "Заказано, ед."], ["buyouts", "Выкуплено, ед."], ["cancellations", "Отменено, ед."]],
  funnel: [["impressions", "Показы"], ["clicks", "Клики", "ctr", "CTR"], ["carts", "В корзину", "cart_rate", "Доля от кликов"],
    ["orders", "Заказано, ед."], ["delivered_from_orders", "Доставлено из заказанных", "fulfillment_rate", "Доля доставленных"]],
  boost: [["impressions", "Показы с бустом"], ["clicks", "Клики с бустом"], ["orders", "Заказано с бустом, ед."],
    ["cost_share", "Доля расходов от выручки с бустом"]],
};
const titles = { wb_funnel: "Воронка Wildberries", funnel: "Воронка Яндекс Маркета", boost: "Буст продаж Яндекс Маркета" };

function Stages({ data, report }: { data: ExtendedSnapshot; report: keyof Engagement }) {
  const now = data[report], prev = data.previous_engagement?.[report];
  const points = stages[report].map(([key, name, rate, label]) => ({
    key, name, rate, label, current: now?.[key], previous: prev?.[key],
  }));
  const max = Math.max(1, ...points.filter(p => p.key !== "cost_share").flatMap(p => [Number(p.current ?? 0), Number(p.previous ?? 0)]));
  const color = report === "wb_funnel" ? colors.wb : colors.yandex;
  const show = (v: Value | undefined, key: string, tint: string) => key === "cost_share" ? percent(v) : <>
    {text(v)}{v != null && <Meter value={Number(v)} max={max} color={tint} />}
  </>;
  return <Card title={titles[report]}>
    <Table size="small" rowKey="key" dataSource={points} scroll={{ x: 510 }} pagination={false} columns={[
      { title: "Показатель", render: (_, r) => <>{r.name}{r.rate && <div className="marketplace-metric-note">{r.label}</div>}</> },
      { title: "Текущий", align: "right", width: "22%", render: (_, r) => <>{show(r.current, r.key, color)}
        {r.rate && <div className="marketplace-metric-note">{percent(now?.[r.rate])}</div>}</> },
      { title: "Предыдущий", align: "right", width: "22%", render: (_, r) => <>{show(r.previous, r.key, "#aea79e")}
        {r.rate && <div className="marketplace-metric-note">{percent(prev?.[r.rate])}</div>}</> },
      { title: "Изменение", align: "right", render: (_, r) => <>
        <Delta now={r.current} before={data.periods_comparable ? r.previous : null} points={r.key === "cost_share"} inverse={r.key === "cancellations" || r.key === "cost_share"} />
        {r.rate && <div className="marketplace-metric-note"><Delta points now={now?.[r.rate]} before={data.periods_comparable ? prev?.[r.rate] : null} /></div>}
      </> },
    ]} />
  </Card>;
}

function Demand({ label, rows }: { label: string; rows: { name: string; units: number }[] }) {
  const max = Math.max(1, ...rows.map(r => r.units));
  return <Card title={label === "Размер" ? "Спрос по размерам" : "Спрос по коллекциям"}>
    <Table rowKey="name" size="small" pagination={pagination} dataSource={rows} columns={[
      { title: label, dataIndex: "name", render: displayMessage, sorter: (a, b) => compare(a.name, b.name) },
      { title: "Заказано, ед.", align: "right", width: "45%", sorter: (a, b) => a.units - b.units,
        render: (_, r) => <>{text(r.units)}<Meter value={r.units} max={max} /></> },
    ]} />
  </Card>;
}

function Operations({ data }: { data: ExtendedSnapshot }) {
  const name = (row: Operation & { shop?: string }) => [platform(row), row.shop].filter(Boolean).join(" - ");
  return <>
    {!!data.operational?.length && <Card title="Оперативные продажи, возвраты и отправления">
      <Table rowKey={r => JSON.stringify([r.market, r.model, r.kind, r.shop])} size="small" dataSource={data.operational}
        scroll={{ x: 510 }} pagination={pagination} columns={[
          { title: "Площадка", render: (_, r) => name(r), sorter: (a, b) => compare(name(a), name(b)) },
          { title: "Операция", render: (_, r) => kinds[r.kind], sorter: (a, b) => compare(kinds[a.kind], kinds[b.kind]) },
          { title: "Строки", align: "right", dataIndex: "operations", render: text, sorter: (a, b) => a.operations - b.operations },
          { title: "Единицы", align: "right", dataIndex: "units", render: text, sorter: (a, b) => byValue(a.units, b.units) },
        ]} />
    </Card>}
    {!!data.return_reasons?.length && <Card title="Операционные возвраты по причинам и типам">
      <Table rowKey={r => JSON.stringify([r.market, r.model, r.reason])} size="small" dataSource={data.return_reasons}
        scroll={{ x: 510 }} pagination={pagination} columns={[
          { title: "Площадка", render: (_, r) => name(r), sorter: (a, b) => compare(name(a), name(b)) },
          { title: "Причина или тип", dataIndex: "reason", render: displayMessage, sorter: (a, b) => compare(a.reason, b.reason) },
          { title: "Операции", align: "right", sorter: (a, b) => a.operations - b.operations,
            render: (_, r) => <>{text(r.operations)}<Meter value={r.operations} max={data.return_reasons![0].operations} /></> },
          { title: "Единицы", align: "right", dataIndex: "units", render: text, sorter: (a, b) => byValue(a.units, b.units) },
        ]} />
    </Card>}
  </>;
}

function Limitations({ data }: { data: ExtendedSnapshot }) {
  const notes: string[] = [];
  const market = data.selected_market;
  for (const key of ["stock", "price"] as const) {
    const reason = reachLimitation(data, key);
    if (reason && (data.reach?.[key] || data.previous_reach?.[key]))
      notes.push((key === "stock" ? "Наличие" : "Цены") + " - " + reason);
  }
  if (hasValues(data.boost) && !hasValues(data.previous_engagement?.boost))
    notes.push("Нет отчета по бусту за точный период сравнения.");
  if (!data.stocks?.length) notes.push("Для выбранных дат и фильтров нет снимка остатков.");
  else {
    if (data.stocks.some(r => r.known < r.positions)) notes.push("Часть складских количеств неизвестна. Неполные итоги скрыты.");
    if (data.stocks.length > 1) notes.push("Каналы показаны отдельно. Один склад продавца может обслуживать несколько площадок.");
    if (new Set(data.stock_history?.map(r => r.day)).size < 2) notes.push("Одного наблюдения недостаточно для динамики остатков.");
  }
  if (!data.listed_prices?.length) notes.push("Для выбранных дат и фильтров нет опубликованных цен.");
  if (data.reach && Object.values(data.reach).some(r => !r.complete)) {
    notes.push("Карточки наличия и цен учитывают только сопоставленные товары 1С. В таблицах сохранены все позиции выбранного среза.");
  }
  if (!market || market === "wb") {
    if (!hasValues(data.wb_funnel)) notes.push("Нет отчета воронки Wildberries за выбранный период и срез.");
    else if (!hasValues(data.previous_engagement?.wb_funnel)) notes.push("Нет воронки Wildberries за точный период сравнения.");
  }
  if (!market || market === "yandex") {
    if (hasValues(data.funnel) && Object.values(data.funnel!).some(v => v == null)) notes.push("В воронке Яндекс Маркета показаны только полностью известные этапы.");
    else if (!hasValues(data.funnel)) notes.push(data.funnel ? "В воронке Яндекс Маркета есть пропуски. Полные итоги этапов недоступны." :
      "Нет данных воронки Яндекс Маркета для выбранного среза.");
    if (!hasValues(data.boost)) notes.push("Нет отчета по бусту за выбранный период и срез.");
  }
  if (!market) notes.push("Для Ozon и Lamoda сопоставимые этапы воронки недоступны.");
  if (market && !["wb", "yandex"].includes(market)) notes.push("Для этой площадки нет сопоставимых этапов воронки.");
  if (data.periods_comparable === false) notes.push("Для динамики нужны непересекающиеся периоды равной длины.");
  return notes.length ? <Card title="Качество данных"><ul className="extended-notes">
    {notes.map(note => <li key={note}>{note}</li>)}
  </ul></Card> : null;
}

export function Extended({ data, priceParams }: { data: ExtendedSnapshot; priceParams: Record<string, string> }) {
  const reports = (Object.keys(titles) as (keyof Engagement)[])
    .filter(key => hasValues(data[key]) || hasValues(data.previous_engagement?.[key]));
  return <div className="marketplace-analytics-stack marketplace-extended">
    <Summary data={data} />
    <DeferredBlock><div className="extended-pair">
      {!!data.stocks?.length && <Stocks rows={data.stocks} history={data.stock_history ?? []} days={data.observation_days ?? []} />}
      {!!data.listed_prices?.length && <Prices rows={data.listed_prices} params={priceParams} />}
    </div></DeferredBlock>
    <DeferredBlock><div className="extended-pair">{reports.map(key => <Stages key={key} data={data} report={key} />)}</div></DeferredBlock>
    <DeferredBlock><div className="extended-pair">
      {!!data.sizes?.length && <Demand label="Размер" rows={data.sizes.map(r => ({ name: r.size, units: r.units }))} />}
      {!!data.collections?.length && <Demand label="Коллекция" rows={data.collections.map(r => ({ name: r.collection, units: r.units }))} />}
    </div></DeferredBlock>
    <DeferredBlock><div className="extended-pair"><Operations data={data} /></div></DeferredBlock>
    <Limitations data={data} />
  </div>;
}
