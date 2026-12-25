import { useState } from "react";
import { Card, Empty, Segmented, Space, Table, Tag } from "antd";
import { displayMessage } from "../app/displayText";
import { Change, ComparisonChart, DeferredBlock, formatMup, KpiCards } from "./MarketplaceOverview";
import {
  definitions, financeMetrics, kinds, marketNames as markets, number, percent,
  type Metric, type Value, type Values,
} from "./marketplaceOverviewModel";
import type { Snapshot } from "./MarketplaceAnalyticsPage";

type Step = { label: string; start: string; end: string; amount: string };
type Expense = { label: string; amount: string; share: string | null };
type Area = NonNullable<Snapshot["finance_areas"]>[number];
export type FinanceTotals = {
  display?: Values;
  waterfall?: Step[];
  expense_parts?: Expense[] | null;
  expense_days?: number;
  evaluated?: { lines: number; total_lines: number; net_sales: Value; line_coverage: Value; amount_coverage: Value } | null;
  gross_sales: string | null; refunds: string | null; net_sales: string | null; cost: string | null;
  mup: string | null; gross_profit: string | null; expenses: string | null; compensation: string | null;
  profit: string | null; ros: string | null; payout: string | null; state: string;
  required_days: number; covered_days: number; goods_lines: number; valued_lines: number; reasons: string[];
  subset?: { lines: number; total_lines: number; sales_lines: number; return_lines: number; net_sales: string; cost: string; mup: string | null;
    profit?: string | null; ros?: string | null; gross_profit?: string | null; line_coverage?: string | null; amount_coverage?: string | null } | null;
  basis?: "operational" | "realization";
  ozon_reconciliation?: { complete: boolean; difference?: Value; accrual_total: string; expected_total: string; seller_basis_difference: string; report_total: string;
    seller_amount: string; buyer_amount: string; bonus: string; coinvestment: string; fee: string;
    expenses?: Value; buyer_with_credits?: string; evaluated_credits?: string | null; compensation?: string } | null;
  yandex_closure_checks?: { day: string; kind: string; units_difference: number; amount_difference: string }[];
  reconciliation?: { summary_reports: number; column_matches: number; payout_matches: number; seller_balance_matches?: boolean } | null;
  wb_withholdings?: { day: string; operation: string; label: string; amount: string; currency: string }[];
  cost_coverage?: { kind: string; currency: string; lines: number; valued_lines: number; units: number | null;
    valued_units: number | null; known_unit_lines: number; priced_lines: number; amount: string | null; valued_amount: string | null }[];
};

const asDisplay = (value: Value | undefined, unit = "") =>
  value == null ? "-" : `${number.format(Number(value))}${unit ? " " + unit : ""}`;
const money = (value: Value | undefined) => asDisplay(value, "₽");
function coverageShare(covered: number | string | null, total: number | string | null) {
  const denominator = Number(total);
  return denominator > 0 ? asDisplay(Number(covered) * 100 / denominator, "%") : "-";
}


const chartMetrics: Metric[] = ["gross_sales", "net_sales", "refunds", "cost", "gross_profit", "mup",
  "expenses", "compensation", "profit", "ros"];
const tableMetrics: Metric[] = [...chartMetrics, "payout"];

function financialValue(report: FinanceTotals, key: Metric) {
  if (report.display) return report.display[key];
  const raw = report as Values;
  const subset = report.subset as Values | undefined;
  return raw[key] ?? (["cost", "mup", "gross_profit", "profit", "ros"].includes(key) ? subset?.[key] : null);
}

function MetricsTable({ area }: { area: Area }) {
  const shown = (value: FinanceTotals, key: Metric) => {
    const amount = financialValue(value, key);
    if (amount == null && area.market.startsWith("lamoda-") && (key === "profit" || key === "ros")) return "Недоступно";
    return key === "mup" ? formatMup(amount) : asDisplay(amount, definitions[key].unit);
  };
  return <Table size="small" rowKey="key" pagination={false} scroll={{ x: 690 }}
    dataSource={tableMetrics.map(key => ({ key, title: key === "expenses" ? "Расходы площадки" : definitions[key].title }))}
    columns={[
      { title: "Показатель", dataIndex: "title" },
      { title: "Текущий период", align: "right", render: (_, row) => shown(area.current, row.key) },
      { title: "Предыдущий период", align: "right", render: (_, row) => shown(area.previous, row.key) },
      { title: "Изменение", align: "right", render: (_, { key }) => {
        const detail = area.comparison_details?.[key];
        return <Change metric={key} detail={detail} value={key === "mup" || key === "ros" ? detail?.absolute : detail?.relative} />;
      } },
    ]} />;
}

const reconciliationFields = [
  ["seller_amount", "Реализация по цене продавца"], ["buyer_amount", "Реализация по цене покупателя"],
  ["bonus", "Баллы"], ["coinvestment", "Софинансирование"],
  ["buyer_with_credits", "Реализация с баллами и софинансированием"],
  ["fee", "Комиссия"], ["report_total", "Итог отчета о реализации"],
  ["expenses", "Расходы с учетом комиссии"],
  ["evaluated_credits", "Возмещения по оцененным строкам"], ["compensation", "Отдельные компенсации"],
  ["accrual_total", "Начислено по данным Ozon"], ["expected_total", "Расчетный итог начислений"],
  ["difference", "Расхождение начислений"], ["seller_basis_difference", "Разница цены продавца и финансовой базы"],
] as const;

function OzonTable({ area }: { area: Area }) {
  if (!area.current.ozon_reconciliation && !area.previous.ozon_reconciliation) return null;
  return <section>
    <h3>Сверка начислений Ozon</h3>
    <Table size="small" pagination={false} scroll={{ x: 680 }} rowKey="key"
      dataSource={reconciliationFields.map(([key, label]) => ({ key, label }))}
      columns={[
        { title: "Показатель", dataIndex: "label" },
        { title: "Текущий период", align: "right", render: (_, { key }) => money(area.current.ozon_reconciliation?.[key]) },
        { title: "Предыдущий период", align: "right", render: (_, { key }) => money(area.previous.ozon_reconciliation?.[key]) },
      ]} />
  </section>;
}

// The server supplies exact endpoints. The client only projects them onto the chart scale.
function Waterfall({ steps }: { steps: Step[] }) {
  const points = steps.flatMap(step => [Number(step.start), Number(step.end)]);
  const low = Math.min(0, ...points);
  const span = Math.max(0, ...points) - low || 1;
  const position = (value: Value) => (Number(value) - low) * 100 / span;
  return <section>
    <h3>{steps.length > 3 ? "Формирование прибыли" : "Формирование валовой прибыли"}</h3>
    <div className="marketplace-metric-note">По операциям с подтвержденной себестоимостью</div>
    <div className="finance-flow">
      {steps.map((step, index) => {
        const a = position(step.start), b = position(step.end);
        const total = [0, 2, 5].includes(index);
        const tone = Number(step.amount) < 0 ? "negative" : total ? "total" : "positive";
        return <div key={step.label} className={total ? "finance-step subtotal" : "finance-step"}>
          <span>{step.label}</span>
          <div className="finance-track" aria-hidden="true">
            <i className="finance-zero" style={{ left: position(0) + "%" }} />
            <i className={tone} style={{ left: Math.min(a, b) + "%", width: Math.abs(a - b) + "%" }} />
            {index < steps.length - 1 && <i className="finance-connector" style={{ left: b + "%" }} />}
          </div>
          <span>{!total && Number(step.amount) > 0 ? "+" : ""}{money(step.amount)}</span>
        </div>;
      })}
    </div>
  </section>;
}

function Expenses({ parts, total }: { parts: Expense[]; total: Value }) {
  const ordered = [...parts].sort((a, b) => Math.abs(Number(b.amount)) - Math.abs(Number(a.amount)));
  const max = Math.max(1, ...parts.map(p => Math.abs(Number(p.amount))));
  return <section>
    <h3>Структура расходов</h3>
    <div className="marketplace-metric-note">Всего {money(total)}</div>
    <div className="finance-parts">{ordered.map(p => <div key={p.label} className="finance-part">
      <span>{p.label}</span><div className="finance-track" aria-hidden="true">
        <i className={Number(p.amount) < 0 ? "positive" : "total"} style={{ width: Math.abs(Number(p.amount)) * 100 / max + "%" }} />
      </div><span>{money(p.amount)}</span><span>{percent(p.share)}</span>
    </div>)}</div>
  </section>;
}

function AreaCharts({ area }: { area: Area }) {
  const [period, setPeriod] = useState<"current" | "previous">("current");
  if (![area.current, area.previous].some(v => v.waterfall?.length || v.expense_parts?.length)) return null;
  const value = area[period];
  return <>
    <Segmented aria-label={`Период графиков - ${area.title}`} value={period} onChange={setPeriod}
      options={[{ value: "current", label: "Текущий" }, { value: "previous", label: "Предыдущий" }]} />
    <div className="finance-charts">
      {!!value.waterfall?.length && <Waterfall steps={value.waterfall} />}
      {!!value.expense_parts?.length && <Expenses parts={value.expense_parts} total={value.expenses} />}
      {!value.waterfall?.length && !value.expense_parts?.length && <Empty description="Нет данных за этот период" />}
    </div>
  </>;
}

const levels = {
  ok: ["Подтверждено", "success"], pending: ["Требуется сверка", "warning"],
  partial: ["Частичные данные", "warning"], live: ["Оперативные данные", "processing"],
  missing: ["Недоступно", "default"],
} as const;
type Check = { text: string; level: keyof typeof levels };
type QualityRow = { title: string; check: string; current: Check; previous: Check };

function checks(area: Area) {
  const rows: QualityRow[] = [];
  const add = (check: string, checkValue: (v: FinanceTotals) => Check) => {
    rows.push({ title: area.title, check, current: checkValue(area.current), previous: checkValue(area.previous) });
  };
  add("Полнота реализации", v => ({
    text: `${v.covered_days} из ${v.required_days} дн.`,
    level: !v.covered_days ? "missing" : v.covered_days < v.required_days ? "partial" :
      v.net_sales == null ? "missing" : v.basis === "operational" ? "live" : "ok",
  }));
  add("Себестоимость - строки и оборот", v => {
    const subset = v.evaluated ?? v.subset;
    return subset ? {
      text: `${number.format(subset.lines)} из ${number.format(subset.total_lines)} (${percent(subset.line_coverage)}) · ${percent(subset.amount_coverage)}`,
      level: subset.lines < subset.total_lines ? "partial" : "ok",
    } : { text: v.goods_lines ? `${v.valued_lines} из ${v.goods_lines}` : "-", level: "missing" };
  });
  add("Чистые продажи оцененных строк", v => {
    const subset = v.evaluated ?? v.subset;
    return { text: money(subset?.net_sales), level: !subset ? "missing" : v.subset ? "partial" : v.basis === "operational" ? "live" : "ok" };
  });
  for (const [field, label] of [["column_matches", "Детализация и сводки"], ["payout_matches", "Итоги к перечислению"]] as const) {
    if (area.market === "wb") add(label, v => {
      const r = v.reconciliation;
      return r?.summary_reports ? { text: `${r[field]} из ${r.summary_reports}`,
        level: r[field] === r.summary_reports ? "ok" : "pending" } : { text: "-", level: "missing" };
    });
  }
  if (area.market === "ozon") add("Сверка начислений", v => {
    const r = v.ozon_reconciliation;
    return { text: r ? money(r.difference) : "-", level: !r ? "missing" : r.complete ? "ok" : "pending" };
  });
  if (area.market === "yandex") add("Сверка реализации после закрытия", v => {
    const reports = v.yandex_closure_checks ?? [];
    const issues = reports.filter(r => Number(r.units_difference) || Number(r.amount_difference));
    return reports.length ? { text: `Расхождений - ${issues.length} из ${reports.length}`, level: issues.length ? "pending" : "ok" }
      : { text: "-", level: v.basis === "operational" ? "live" : "missing" };
  });
  add("Расходы площадки", v => ({
    text: v.expenses == null ? "-" : money(v.expenses),
    level: v.reconciliation?.seller_balance_matches === false || v.ozon_reconciliation?.complete === false ? "pending"
      : v.expenses == null ? "missing" : v.compensation == null || !v.expense_parts ? "partial"
      : v.basis === "operational" ? "live" : "ok",
  }));
  return rows;
}

function statusCell({ current, previous }: QualityRow) {
  const tag = (value: Check) => <Tag color={levels[value.level][1]}>{levels[value.level][0]}</Tag>;
  return current.level === previous.level ? tag(current) :
    <><div>Текущий - {tag(current)}</div><div>Предыдущий - {tag(previous)}</div></>;
}

function reasons(value: FinanceTotals) {
  const texts = new Set<string>();
  if (value.ozon_reconciliation?.evaluated_credits != null) texts.add("Покрытие в карточке компенсаций относится к начислениям Ozon по оцененным строкам.");
  if (value.expenses != null && !value.expense_parts) texts.add("Нет полной разбивки расходов по видам.");
  if (value.reconciliation?.seller_balance_matches === false) texts.add("Требуется сверка состава расходов и компенсаций.");
  for (const text of value.reasons) {
    if (text.startsWith("Себестоимость есть у")) {
      texts.add("Без подтвержденной исторической стоимости операции исключены из оценки. Для возврата нужна исходная продажа.");
    } else if (text.startsWith("Итог расходов")) {
      texts.add("Для выбранного среза не подтверждены сумма расходов или состав услуг и НДС.");
    } else if (text.startsWith("Оперативно по выкупам")) {
      texts.add("Выкупы и принятые возвраты учтены оперативно. История ранних заказов неполная. Без расходов недоступны прибыль и ROS.");
    } else texts.add(displayMessage(text).replace(/У (\d+) строк возврата дата доставки позже даты финансового возврата\./, "Дата доставки позже даты возврата. Число расхождений - $1."));
  }
  if (value.subset && value.profit == null && value.subset.profit != null) {
    texts.add("Прибыль рассчитана по оцененным строкам с полным учетом расходов площадки.");
  }
  return texts;
}

function FinancialQuality({ areas, data }: { areas: Area[]; data: Snapshot }) {
  const notes = new Map<string, Set<string>>();
  const add = (text: string, scope: string) => {
    if (!notes.has(text)) notes.set(text, new Set());
    notes.get(text)!.add(scope);
  };
  for (const key of financeMetrics) {
    const reason = data.comparison_details?.[key]?.reason;
    if (reason && !reason.startsWith("Показатель недоступен")) add(displayMessage(reason), definitions[key].title);
  }
  for (const area of areas) {
    const a = reasons(area.current), b = reasons(area.previous);
    for (const text of new Set([...a, ...b])) {
      const period = a.has(text) && b.has(text) ? "" : a.has(text) ? " (текущий период)" : " (предыдущий период)";
      add(text, area.title + period);
    }
    for (const key of tableMetrics) {
      const reason = area.comparison_details?.[key]?.reason;
      if (reason && !reason.startsWith("Показатель недоступен")) add(displayMessage(reason), area.title);
    }
  }
  return <Card title="Качество данных" className="finance-quality">
    <Table<QualityRow> size="small" pagination={false} dataSource={areas.flatMap(checks)}
      rowKey={row => row.title + row.check} scroll={{ x: 980 }} columns={[
        { title: "Площадка", dataIndex: "title", width: 140 },
        { title: "Проверяемый показатель", dataIndex: "check", width: 210 },
        { title: "Текущий период", render: (_, row) => row.current.text },
        { title: "Предыдущий период", render: (_, row) => row.previous.text },
        { title: "Статус", render: (_, row) => statusCell(row) },
      ]} />
    {!!notes.size && <ul>{[...notes].map(([text, titles]) =>
      <li key={text}><strong>{[...titles].join(", ")}</strong> - {text}</li>)}</ul>}
  </Card>;
}

export function Finance({ data }: { data: Snapshot }) {
  const areas = data.finance_areas ?? [];
  const main = areas.map(area => ({ market: area.market, title: area.title,
    current: area.current.display ?? area.current, previous: area.previous.display ?? area.previous }));
  if (!areas.length) return <Empty description="Финансовые данные недоступны" />;
  return <Space orientation="vertical" className="marketplace-analytics-stack marketplace-finance" size="middle">
    <KpiCards data={data} fields={financeMetrics} />
    <Card title="Финансовые результаты площадок">
      <DeferredBlock><ComparisonChart main={main} options={chartMetrics} initial="net_sales" /></DeferredBlock>
    </Card>
    {areas.map(area => <DeferredBlock key={area.market}><Card title={area.title} className="marketplace-finance-area">
      <AreaCharts area={area} />
      <MetricsTable area={area} />
      <OzonTable area={area} />
      {Boolean(area.current.wb_withholdings?.length) && <Table rowKey="operation" size="small" scroll={{ x: 600 }} pagination={false}
        dataSource={area.current.wb_withholdings} columns={[
          { title: "Дата удержания", dataIndex: "day", render: (day: string) => day.split("-").reverse().join(".") },
          { title: "Назначение удержания", render: (_, row) => displayMessage(row.label) },
          { title: "Сумма", width: 130, align: "right", render: (_, row) => asDisplay(row.amount, row.currency === "RUB" ? "₽" : row.currency) },
        ]} />}
      {Boolean(area.current.yandex_closure_checks?.length) && <Table rowKey={row => `${row.day}-${row.kind}`} size="small" scroll={{ x: 600 }} pagination={false}
        dataSource={area.current.yandex_closure_checks} columns={[
          { title: "Дата сверки", dataIndex: "day" }, { title: "Операция", render: (_, row) => kinds[row.kind] },
          { title: "Расхождение, шт.", dataIndex: "units_difference" },
          { title: "Расхождение, ₽", render: (_, row) => asDisplay(row.amount_difference, "₽") },
        ]} />}
      {Boolean(area.current.cost_coverage?.length) && <Table size="small" scroll={{ x: 600 }} pagination={false}
        rowKey={row => `${row.kind}-${row.currency}`} dataSource={area.current.cost_coverage} columns={[
          { title: "Покрытие себестоимостью", render: (_, row) => kinds[row.kind] },
          { title: "Валюта", render: (_, row) => row.currency || "-" },
          { title: "Строки", render: (_, row) => `${row.valued_lines} из ${row.lines} - ${coverageShare(row.valued_lines, row.lines)}` },
          { title: "Товарные единицы", render: (_, row) => row.known_unit_lines === row.lines ? coverageShare(row.valued_units, row.units) : "-" },
          { title: "Сумма", render: (_, row) => row.currency && row.priced_lines === row.lines ? coverageShare(row.valued_amount, row.amount) : "-" },
        ]} />}
    </Card></DeferredBlock>)}
    <DeferredBlock><Card title="Строки детализации реализации">
      <Table rowKey={row => `${row.market}-${row.kind}-${row.currency}`} dataSource={data.financial} pagination={false}
        scroll={{ x: 620 }} columns={[
          { title: "Операция", render: (_, row) => row.market ? `${markets[row.market]} - ${kinds[row.kind]}` : kinds[row.kind] }, { title: "Валюта", render: (_, row) => row.currency || "-" },
          { title: "Строки", dataIndex: "operations" }, { title: "Сопоставлены", dataIndex: "mapped" },
          { title: "Себестоимость найдена", dataIndex: "valued" },
          { title: "Сумма по отчету", render: (_, row) => row.currency ? asDisplay(row.amount) : "-" },
        ]} />
    </Card></DeferredBlock>
    <DeferredBlock><Card title="Компоненты отчетов и начисления">
      <Table rowKey={row => `${row.market}-${row.label}-${row.currency}`} dataSource={data.components} pagination={false}
        scroll={{ x: 600 }} columns={[
          { title: "Площадка", render: (_, row) => markets[row.market] }, { title: "Вид", render: (_, row) => displayMessage(row.label) },
          { title: "Валюта", render: (_, row) => row.currency || "-" }, { title: "Строки", dataIndex: "operations" },
          { title: "Сумма по источнику", render: (_, row) => row.currency ? asDisplay(row.amount) : "-" },
        ]} />
    </Card></DeferredBlock>
    <DeferredBlock><Card title="Суммы заказов по валютам">
      <Table rowKey="currency" scroll={{ x: 460 }} dataSource={data.currencies} pagination={false} columns={[
        { title: "Валюта", dataIndex: "currency" }, { title: "Строки", dataIndex: "operations" },
        { title: "Сумма", render: (_, row) => asDisplay(row.amount) },
      ]} />
    </Card></DeferredBlock>
    <DeferredBlock><FinancialQuality areas={areas} data={data} /></DeferredBlock>
  </Space>;
}
