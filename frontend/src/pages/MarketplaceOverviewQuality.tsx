import { Card, Table, Tag, type TableColumnsType } from "antd";
import { displayMessage } from "../app/displayText";
import {
  costMetrics, definitions, excluded, incompleteCost, marketNames, metrics, metricTitles, names, number, operational,
  percent, qualityRows, type Metric, type MetricStatus, type OverviewSnapshot, type QualityRow, type Values,
} from "./marketplaceOverviewModel";

const periods = ["current", "previous"] as const;
const captions = { current: "Текущий", previous: "Предыдущий" };
const statuses = {
  confirmed: ["Подтвержденные", "success"],
  operational: ["Оперативные", "processing"],
  partial: ["Частичные", "warning"],
  unavailable: ["Недоступные", "default"],
} as const;

function status(info?: MetricStatus) {
  const flags: (keyof typeof statuses)[] = [];
  if (!info) return flags;
  if (!info.included.length) return ["unavailable"] as const;
  const pending = operational(info);
  if (pending.length || info.quality?.includes("operational")) flags.push("operational");
  if (info.quality?.includes("partial") || excluded(info) || incompleteCost(info) ||
    info.included.some(area => !info.complete.includes(area) && !pending.includes(area))) flags.push("partial");
  if (!flags.length && (info.quality?.includes("confirmed") || info.complete.length === info.included.length)) flags.push("confirmed");
  return flags;
}

function StatusCell({ row }: { row: QualityRow }) {
  const states = periods.map(period => ({ flags: status(row[period]), missing: excluded(row[period]) }));
  const different = JSON.stringify(states[0]) !== JSON.stringify(states[1]);
  return states.map(({ flags, missing }, index) => !index || different ?
    <div key={index} className="marketplace-quality-status">
      {different && <span className="muted">{captions[periods[index]]}</span>}
      {flags.length ? flags.map(key => <Tag key={key} color={statuses[key][1]}>{statuses[key][0]}</Tag>) : "-"}
      {missing && <span>Без учета {missing}</span>}
    </div> : null);
}

function coverage(title: string, field: "line_coverage" | "amount_coverage") {
  return { title, children: periods.map(period => ({
    title: captions[period], align: "right" as const, width: 116,
    render: (_: unknown, row: QualityRow) => costMetrics.has(row.metrics[0])
      ? percent(row[period]?.cost_coverage?.[field]) : "-",
  })) };
}

const columns: TableColumnsType<QualityRow> = [
  { title: "Показатель", render: (_, row) => metricTitles(row.metrics) },
  { title: "Статус данных", render: (_, row) => <StatusCell row={row} /> },
  coverage("Покрытие операций", "line_coverage"),
  coverage("Покрытие оборота", "amount_coverage"),
];

function fraction(count?: number, total?: number, share?: number | string | null) {
  if (count == null || total == null) return "-";
  const rate = total ? share ?? count * 100 / total : null;
  return `${number.format(count)} из ${number.format(total)}${rate == null ? "" : " (" + percent(rate) + ")"}`;
}

function costLines(values: Values | undefined, metric: Metric) {
  const c = values?.metric_status?.[metric]?.cost_coverage;
  return fraction(c?.lines, c?.total_lines, c?.line_coverage);
}

function completeness(data: OverviewSnapshot, product: boolean) {
  const rows = [
    { title: product ? "Источники заказов площадок (дни по каждому источнику)" : "Покрытие источников заказов (дни по каждому источнику)", value: (v?: Values) => fraction(v?.coverage, v?.expected) },
    { title: "Сопоставление товарных позиций с 1С", value: (v?: Values) => fraction(v?.mapped, v?.lines) },
  ];
  for (const [value, ratio, title] of [["cost", "mup", "MUP"], ["profit", "ros", "прибыли и ROS"]] as const) {
    const shared = periods.every(period => {
      const info = data[period]?.metric_status;
      return JSON.stringify(info?.[value]?.included) === JSON.stringify(info?.[ratio]?.included)
        && costLines(data[period], value) === costLines(data[period], ratio);
    });
    for (const metric of shared ? [ratio] : [value, ratio]) {
      rows.push({ title: shared ? `Операции с подтвержденной себестоимостью для ${title}`
        : `${definitions[metric].title} - операции с подтвержденной себестоимостью`,
        value: v => costLines(v, metric) });
    }
  }
  return rows.map(({ title, value }) => ({ title, current: value(data.current), previous: value(data.previous) }));
}

type Notes = Map<string, Set<string>>;

function add(notes: Notes, group: string, reason: string) {
  if (!notes.has(group)) notes.set(group, new Set());
  notes.get(group)!.add(reason);
}

// The snapshot includes both combined and single-market reasons. Keep unknown business reasons visible.
function periodNotes(values?: Values) {
  const notes: Notes = new Map();
  const states = values?.metric_status;
  if (!states) return notes;
  const pending = new Set(Object.values(states).flatMap(operational));
  if (pending.has("yandex")) {
    const expenses = operational(states.profit).includes("yandex");
    add(notes, "Яндекс Маркет", `Продажи по доставкам и финансовым возвратам${expenses ? " и расходы по дате услуги" : ""} требуют сверки после закрытия месяца.`);
  }
  const lamoda = [...pending].filter(key => key.startsWith("lamoda"));
  if (lamoda.length) add(notes, names(lamoda, true), "Выкупы и принятые возвраты учитываются оперативно.");
  const incomplete = Object.values(states).some(incompleteCost);
  if (incomplete) {
    add(notes, "Себестоимость", "Операции без исторической оценки 1С исключены из показателей, требующих себестоимости. Для возврата нужна исходная продажа.");
    add(notes, "Себестоимость", "Покрытие операций считается по товарным строкам, оборота - по сумме продаж и возвратов без учета знака.");
  }
  for (const metric of metrics) {
    const info = states[metric];
    if (!info) continue;
    for (const raw of info.reasons) {
      const label = Object.values(marketNames).find(name => raw.startsWith(name + ": "));
      const reason = displayMessage(label ? raw.slice(label.length + 2) : raw);
      const scope = label ?? (info.areas.length === 1 ? names(info.areas) : "Исходные данные");
      if (reason.startsWith("Оперативно по выкупам")) {
        const group = names(info.areas.filter(key => key.startsWith("lamoda")), true) || scope;
        if (reason.includes("История ранних заказов неполная")) add(notes, group, "История ранних заказов неполная.");
        if (reason.includes("Расходы площадки не подтверждены") && !states.profit?.included.some(key => key.startsWith("lamoda"))) {
          add(notes, group, "Прибыль и ROS недоступны без подтвержденных расходов площадки.");
        }
      } else if (reason.startsWith("Оперативная реализация") || reason.startsWith("Расходы по дате услуги")) {
        // Current basis, not a historical warning, determines whether reconciliation is pending.
        if (pending.has("yandex") && reason.startsWith("Расходы по дате услуги")) add(notes, scope, "В расходах учтен зачет баллов.");
      } else if (reason.startsWith("Себестоимость есть у")) {
        if (!incomplete && !info.included.length) add(notes, scope, "Не для всех операций известна историческая себестоимость.");
      } else if (reason.startsWith("Оцененная реализация")) {
        add(notes, "Себестоимость", "Сверенные расходы площадок учтены полностью, без распределения по товарам.");
      } else if (reason.startsWith("Рублевая цена подтверждена")) {
        if (!info.reasons.some(r => r.startsWith((label ? label + ": " : "") + "Заказы в других валютах"))) add(notes, scope, "Для части заказов не подтверждена рублевая цена.");
      } else if (reason.startsWith("Заказы в других валютах")) {
        add(notes, scope, "Заказы в других валютах исключены из рублевой суммы и ее динамики.");
      } else if (reason.startsWith("Обнаружены строки в других валютах")) {
        add(notes, scope, "В рублевые продажи не входят операции в других валютах.");
      } else if (reason.startsWith("Знаменатель")) {
        add(notes, scope, metric === "ros" ? "Для ROS нужны положительные чистые продажи." : "Для MUP нужна положительная себестоимость.");
      } else if (reason.startsWith("Итог расходов")) {
        add(notes, scope, "Для прибыли и ROS не подтверждены сумма расходов или состав услуг и НДС.");
      } else {
        add(notes, scope, reason.replace(/У (\d+) строк возврата дата доставки позже даты финансового возврата\..*/,
          "Дата доставки позже даты возврата. Число операций для проверки - $1."));
      }
    }
  }
  return notes;
}

// Report excluded rows separately from unavailable marketplaces. The aggregate counts only contributors.
function exclusions(row: QualityRow, period: typeof periods[number]) {
  const info = row[period];
  if (!info?.included.length) return null;
  const c = info.cost_coverage;
  return c?.lines != null && c.total_lines != null ? c.total_lines - c.lines : info.operations?.excluded ?? null;
}

function limitations(data: OverviewSnapshot, rows: QualityRow[]) {
  const [now, before] = periods.map(period => periodNotes(data[period]));
  const result: Notes = new Map();
  for (const group of new Set([...now.keys(), ...before.keys()])) {
    const a = now.get(group), b = before.get(group);
    for (const text of new Set([...(a ?? []), ...(b ?? [])])) {
      const prefix = a?.has(text) && b?.has(text) ? "" : a?.has(text) ? "Текущий период - " : "Предыдущий период - ";
      add(result, group, prefix + text);
    }
  }
  const comparisons = new Map<string, Set<Metric>>();
  for (const row of rows) {
    const counts = periods.map(period => exclusions(row, period));
    if (counts.some(count => count != null && count > 0)) {
      const [a, b] = counts.map(count => count == null ? "-" : number.format(count));
      add(result, "Исключено операций", `${metricTitles(row.metrics)} - ${a} / ${b}`);
    }
    const reason = row.comparison;
    if (reason && !(reason.startsWith("Показатель недоступен") && !row.current?.included.length && !row.previous?.included.length)) {
      const affected = comparisons.get(reason) ?? new Set<Metric>();
      row.metrics.forEach(key => affected.add(key));
      comparisons.set(reason, affected);
    }
  }
  for (const [reason, keys] of comparisons) {
    const scope = keys.size === metrics.length ? "" : metricTitles([...keys]) + " - ";
    add(result, "Сравнение периодов", scope + displayMessage(reason));
  }
  for (const market of data.markets ?? []) {
    if (market.market === "lamoda") continue;
    const reasons = new Set(metrics.map(key => market.comparison_details?.[key]?.reason));
    for (const reason of reasons) {
      if (!reason || comparisons.has(reason)) continue;
      if (reason.startsWith("Показатель недоступен") && metrics.every(key =>
        market.comparison_details?.[key]?.reason !== reason || (market.current[key] == null && market.previous[key] == null))) continue;
      add(result, market.title, "Сравнение периодов - " + displayMessage(reason));
    }
  }
  return [...result];
}

export function OverviewQuality({ data, product = false }: { data: OverviewSnapshot; product?: boolean }) {
  if (!data.current?.metric_status && !data.previous?.metric_status) return null;
  const rows = qualityRows(data);
  const notes = limitations(data, rows);
  if (product && data.current?.profit == null) notes.push(["Прибыль и ROS", new Set(["Общие расходы площадки не распределяются по товарам. Расходы по этой позиции не подтверждены."])]);
  return <Card title="Качество данных" className="marketplace-quality marketplace-overview-quality">
    <Table<QualityRow> rowKey={row => row.metrics[0]} size="small" pagination={false}
      scroll={{ x: 990 }} dataSource={rows} columns={columns} />
    <h3>Полнота получения и сопоставления данных</h3>
    <Table rowKey="title" size="small" pagination={false} scroll={{ x: 730 }} dataSource={completeness(data, product)}
      columns={[
        { title: "Показатель", dataIndex: "title" },
        ...periods.map(period => ({ title: captions[period] + " период", dataIndex: period, align: "right" as const, width: 210 })),
      ]} />
    {!!notes.length && <>
      <h3>Ограничения расчета</h3>
      <div className="marketplace-quality-notes">
        {notes.map(([group, reasons]) => <section key={group}>
          <strong>{group}</strong>
          {group === "Исключено операций" && <div className="muted">Текущий / предыдущий период</div>}
          <ul>{[...reasons].map(text => <li key={text}>{text}</li>)}</ul>
        </section>)}
      </div>
    </>}
  </Card>;
}
