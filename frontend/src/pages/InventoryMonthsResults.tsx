import { displayMessage } from "../app/displayText";
import { StockSeriesLegend } from "../app/StockSeriesLegend";
import { stockSeriesColors as colors } from "../config/stockSeries";
import {
  Button,
  Card,
  Checkbox,
  Descriptions,
  Input,
  Segmented,
  Select,
  Slider,
  Table,
  Tabs,
} from "antd";
import type { TableColumnsType } from "antd";
import { useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  day,
  millions,
  month,
  number,
  pct,
  signed,
  units,
} from "./corporateGmroi";
import {
  modeledGoal,
  total,
  windows,
  type Analysis,
  type Change,
  type Channel,
  type Goal,
  type Group,
  type Kind,
  type Point,
  type Value,
  type Window,
} from "./inventoryMonths";


const money = (value: Value) =>
  millions(value) + (value == null ? "" : " млн руб.");
const months = (value: Value) => number(value) + (value == null ? "" : " мес.");
const monthPlural = new Intl.PluralRules("ru-RU", { maximumFractionDigits: 2 });
const fullMonths = (value: Value) => {
  if (value == null || !Number.isFinite(value)) return number(value);
  const form = monthPlural.select(value);
  const word =
    form === "one" ? "месяц" : form === "many" ? "месяцев" : "месяца";
  return number(value) + " " + word;
};
const ratio = (a: Value, b: Value) =>
  a != null && b != null && b > 0 ? a / b : null;
const range = (a: Value, b: Value, format = number) =>
  a == null || b == null ? "-" : format(a) + " - " + format(b);
const interval = (value: [number, number] | null, format = millions) =>
  value ? range(...value, format) : "-";

function Status({ status }: { status: string }) {
  return (
    <span className="tim-status" data-status={status}>
      {status}
    </span>
  );
}

function Summary({ point }: { point: Point }) {
  const g = point.groups.at(-1)!;
  return (
    <Card title="Итоговые показатели">
      <div className="tim-summary">
        <div className="tim-summary-windows">
          {windows.map((w) => {
            const goal = g.goals[w];
            return (
              <div key={w}>
                <h3>TIM{w}</h3>
                <strong className="tim-summary-value">
                  {fullMonths(g[`tim${w}`])}
                </strong>
                <p>
                  База: {fullMonths(goal.base)} - Изменение: {pct(goal.change)}
                </p>
                <p>
                  Цель, месяцев: {range(goal.low, goal.high)} -{" "}
                  <Status status={goal.status} />
                </p>
              </div>
            );
          })}
        </div>
        <Descriptions
          className="tim-summary-details"
          size="small"
          column={1}
          items={[
            {
              key: "stock",
              label: "Стоимость запаса",
              children: money(g.stock),
            },
            {
              key: "qty",
              label: "Количество запаса, шт.",
              children: units(g.quantity),
            },
            {
              key: "warehouse",
              label: "Запас на складах",
              children: money(g.warehouse_cost),
            },
            {
              key: "commission",
              label: "Запас у комиссионеров",
              children: money(g.commission_cost),
            },
            {
              key: "share",
              label: "Доля комиссионного запаса",
              children: pct(ratio(g.commission_cost, g.stock)),
            },
            ...windows.map((w) => ({
              key: w,
              label: "Среднемесячные продажи за " + fullMonths(w),
              children: money(g[`monthly${w}`]),
            })),
          ]}
        />
      </div>
    </Card>
  );
}

const metricLabels = {
  tim3: "TIM за 3 месяца",
  tim6: "TIM за 6 месяцев",
  stock: "Стоимость товарного запаса",
  monthly3: "Среднемесячные продажи за 3 месяца",
  monthly6: "Среднемесячные продажи за 6 месяцев",
};
type Metric = keyof typeof metricLabels;
function Dynamics({ points, base }: { points: Point[]; base?: string }) {
  const [metric, setMetric] = useState<Metric>("tim3");
  const [hidden, setHidden] = useState<string[]>([]);
  const w = metric === "tim3" ? 3 : metric === "tim6" ? 6 : null;
  const unit = w ? "мес." : "млн руб.";
  const format = w ? number : millions;
  const groups = points[0].groups.map((g) => g.name);
  const visible = groups.filter((name) => !hidden.includes(name));
  const bandGroup = visible.includes(total)
    ? total
    : visible.length === 1
      ? visible[0]
      : null;
  const band =
    w && points.at(-1)?.groups.find((g) => g.name === bandGroup)?.goals[w];
  const marker =
    base && points.some((p) => p.date === base) ? month(base) : undefined;
  const chart = points.map((pt) => ({
    date: month(pt.date),
    ...Object.fromEntries(
      pt.groups.map((g) => [
        g.name,
        g[metric] == null ? null : g[metric] / (w ? 1 : 1_000_000),
      ]),
    ),
  }));
  const names = w
    ? [...groups, "Изменение к базе", "Целевой диапазон, мес.", "Статус к цели"]
    : groups;
  return (
    <Card title="Динамика TIM">
      <div className="corporate-section tim-section">
        <Select<Metric>
          aria-label="Показатель динамики"
          className="tim-filter"
          value={metric}
          onChange={setMetric}
          options={Object.entries(metricLabels).map(([value, label]) => ({
            value: value as Metric,
            label,
          }))}
        />
        <StockSeriesLegend groups={groups} colors={colors} hidden={hidden} setHidden={setHidden}/>
        <div className="tim-chart">
          <ResponsiveContainer width="100%" height={290}>
            <LineChart data={chart}>
              <CartesianGrid strokeDasharray="3 3" vertical={false} />
              <XAxis dataKey="date" minTickGap={20} />
              <YAxis width={64} tickFormatter={number} />
              <Tooltip
                formatter={(value) => number(Number(value)) + " " + unit}
              />
              {band && band.low != null && band.high != null && (
                <ReferenceArea
                  x1={marker}
                  y1={band.low}
                  y2={band.high}
                  fill="#c5d4c2"
                  fillOpacity={0.38}
                  ifOverflow="extendDomain"
                />
              )}
              {w && marker && (
                <ReferenceLine
                  x={marker}
                  stroke="#85847d"
                  strokeDasharray="4 4"
                />
              )}
              {groups.map(
                (name, i) =>
                  !hidden.includes(name) && (
                    <Line
                      key={name}
                      type="linear"
                      dataKey={name}
                      stroke={colors[i]}
                      strokeWidth={name === total ? 3 : 2}
                      dot={{ r: 3 }}
                      connectNulls={false}
                      isAnimationActive={false}
                    />
                  ),
              )}
            </LineChart>
          </ResponsiveContainer>
        </div>
        <Table
          size="small"
          rowKey="name"
          pagination={false}
          scroll={{ x: "max-content" }}
          dataSource={names.map((name, index) => ({ name, index }))}
          columns={[
            {
              title: metricLabels[metric] + ", " + unit,
              dataIndex: "name",
              fixed: "start",
              width: 215,
            },
            ...points.map((point) => ({
              title: day(point.date),
              key: point.date,
              width: 135,
              render: (_: unknown, row: { index: number }) => {
                const g = point.groups[row.index];
                if (g)
                  return w ? (
                    <span
                      className="tim-status"
                      data-status={g.goals[w].status}
                    >
                      {format(g[metric])}
                    </span>
                  ) : (
                    format(g[metric])
                  );
                if (!w) return "-";
                const goal = point.groups.at(-1)!.goals[w];
                if (row.index === groups.length) return pct(goal.change);
                if (row.index === groups.length + 1)
                  return range(goal.low, goal.high);
                return <Status status={goal.status} />;
              },
            })),
          ]}
        />
      </div>
    </Card>
  );
}

function WindowSwitch({
  value,
  onChange,
  label,
}: {
  value: Window;
  onChange: (value: Window) => void;
  label: string;
}) {
  return (
    <Segmented<Window>
      aria-label={label}
      value={value}
      onChange={onChange}
      options={windows.map((w) => ({ label: "TIM" + w, value: w }))}
    />
  );
}

function Goals({ data, point }: { data: Analysis; point: Point }) {
  const [w, setWindow] = useState<Window>(3);
  const [factorWindow, setFactorWindow] = useState<Window>(3);
  const g = point.groups.at(-1)!;
  const factor = data.factors[factorWindow];
  return (
    <Card title="Выполнение цели">
      <div className="corporate-section tim-section">
        <WindowSwitch value={w} onChange={setWindow} label="Окно цели" />
        <Table<Group>
          size="small"
          pagination={false}
          rowKey="name"
          dataSource={point.groups}
          scroll={{ x: "max-content" }}
          columns={[
            { title: "Товарная группа", dataIndex: "name" },
            { title: "База, мес.", render: (_, r) => number(r.goals[w].base) },
            {
              title: "Нижняя граница",
              render: (_, r) => number(r.goals[w].low),
            },
            {
              title: "Верхняя граница",
              render: (_, r) => number(r.goals[w].high),
            },
            { title: "Факт, мес.", render: (_, r) => number(r[`tim${w}`]) },
            {
              title: "Изменение к базе",
              render: (_, r) => pct(r.goals[w].change),
            },
            {
              title: "Статус",
              render: (_, r) => <Status status={r.goals[w].status} />,
            },
          ]}
        />
        <h3>Сценарии достижения цели</h3>
        <p className="muted">
          Два альтернативных сценария: изменить запас при неизменных продажах
          или продажи при неизменном запасе.
        </p>
        {windows.map((win) => {
          const s = data.scenarios[win];
          return (
            <div key={win} className="tim-scenario">
              <h4>TIM{win}</h4>
              <p>
                Запас: {money(g.stock)}. Целевой диапазон, млн руб.:{" "}
                {interval(s.stock_range)}.
              </p>
              <p>
                Необходимое снижение запаса, млн руб.:{" "}
                {interval(s.stock_change)} ({interval(s.stock_rate, pct)}).
              </p>
              <p>
                Среднемесячные продажи: {money(g[`monthly${win}`])}. Целевой
                диапазон, млн руб.: {interval(s.sales_range)}.
              </p>
              <p>
                Необходимый рост продаж, млн руб.: {interval(s.sales_change)} (
                {interval(s.sales_rate, pct)}).
              </p>
              {s.message && <p className="muted">{displayMessage(s.message)}</p>}
            </div>
          );
        })}
        <h3>Факторный анализ</h3>
        <WindowSwitch
          value={factorWindow}
          onChange={setFactorWindow}
          label="Окно факторного анализа"
        />
        {factor ? (
          <div className="tim-scenario">
            <p>Общее изменение TIM, мес.: {signed(factor.total)}</p>
            <p>Вклад изменения запаса, мес.: {signed(factor.stock)}</p>
            <p>
              Вклад изменения среднемесячных продаж, мес.:{" "}
              {signed(factor.sales)}
            </p>
            <p>
              Изменение стоимости запаса: {money(factor.stock_change)} (
              {pct(factor.stock_rate)})
            </p>
            <p>
              Изменение среднемесячных продаж: {money(factor.sales_change)} (
              {pct(factor.sales_rate)})
            </p>
            <p className="muted">
              Сначала оценено изменение запаса при продажах первой даты, затем
              изменение продаж при запасе последней даты.
            </p>
          </div>
        ) : (
          <p className="muted">
            Для факторного анализа нужны две разные даты с определенным TIM.
          </p>
        )}
        <Modeling key={data.source.version + point.date} group={g} />
      </div>
    </Card>
  );
}

function ModeledIndicator({
  w,
  value,
  goal,
}: {
  w: Window;
  value: Value;
  goal: Goal;
}) {
  const result = modeledGoal(value, goal);
  return (
    <>
      <p>
        Моделируемый TIM{w}: {months(value)}
      </p>
      <p>
        Изменение TIM{w} к базе: {pct(result.change)}
      </p>
      <p>
        Статус TIM{w}: <Status status={result.status} />
      </p>
    </>
  );
}

function Modeling({ group }: { group: Group }) {
  const [stockRate, setStock] = useState(0);
  const [salesRate, setSales] = useState(0);
  const stock =
    group.stock == null ? null : group.stock * (1 + stockRate / 100);
  const sales = (w: Window) => group[`monthly${w}`] * (1 + salesRate / 100);
  return (
    <section
      className="corporate-section tim-section"
      aria-label="Интерактивное моделирование"
    >
      <h3>Интерактивное моделирование</h3>
      <p className="muted">
        Условный математический сценарий без прогнозирования будущих периодов.
      </p>
      <div className="corporate-model-controls">
        <div>
          Изменение стоимости запаса, %: {signed(stockRate)}
          <Slider
            ariaLabelForHandle="Изменение стоимости запаса, %"
            min={-25}
            max={10}
            step={0.5}
            value={stockRate}
            onChange={setStock}
          />
        </div>
        <div>
          Изменение среднемесячных продаж, %: {signed(salesRate)}
          <Slider
            ariaLabelForHandle="Изменение среднемесячных продаж, %"
            min={-10}
            max={25}
            step={0.5}
            value={salesRate}
            onChange={setSales}
          />
        </div>
        <Button
          onClick={() => {
            setStock(0);
            setSales(0);
          }}
        >
          Сбросить параметры
        </Button>
      </div>
      <div className="tim-scenario">
        <p>Моделируемый запас: {money(stock)}</p>
        {windows.map((w) => (
          <p key={w}>
            Моделируемые среднемесячные продажи за {w} мес.: {money(sales(w))}
          </p>
        ))}
        {windows.map((w) => (
          <ModeledIndicator
            key={w}
            w={w}
            value={stock != null && stock >= 0 ? ratio(stock, sales(w)) : null}
            goal={group.goals[w]}
          />
        ))}
        {(stock == null || stock < 0 || windows.some((w) => sales(w) <= 0)) && (
          <p className="muted">
            Для расчета TIM нужны неотрицательный запас и положительные продажи
            за соответствующее окно.
          </p>
        )}
      </div>
    </section>
  );
}

function numeric<T>(
  title: string,
  key: keyof T,
  get: (record: T) => Value,
  format = number,
): TableColumnsType<T>[number] {
  return {
    title,
    key: String(key),
    align: "right",
    render: (_, row) => format(get(row)),
  };
}

const groupColumns: TableColumnsType<Group> = [
  { title: "Товарная группа", dataIndex: "name", fixed: "start" },
  numeric<Group>(
    "На складах, шт.",
    "warehouse_quantity",
    (g) => g.warehouse_quantity,
    units,
  ),
  numeric<Group>(
    "На складах, млн руб.",
    "warehouse_cost",
    (g) => g.warehouse_cost,
    millions,
  ),
  numeric<Group>(
    "У комиссионеров, шт.",
    "commission_quantity",
    (g) => g.commission_quantity,
    units,
  ),
  numeric<Group>(
    "У комиссионеров, млн руб.",
    "commission_cost",
    (g) => g.commission_cost,
    millions,
  ),
  numeric<Group>("Общий запас, шт.", "quantity", (g) => g.quantity, units),
  numeric<Group>("Общий запас, млн руб.", "stock", (g) => g.stock, millions),
  numeric<Group>("Доля в запасе", "share", (g) => g.share, pct),
  ...windows.flatMap((w) => [
    numeric<Group>(
      "Продажи за " + w + " мес., шт.",
      `sold${w}`,
      (g) => g[`sold${w}`],
      units,
    ),
    numeric<Group>(
      "Продажи за " + w + " мес., млн руб.",
      `sales${w}`,
      (g) => g[`sales${w}`],
      millions,
    ),
    numeric<Group>(
      "В месяц (" + w + "), млн руб.",
      `monthly${w}`,
      (g) => g[`monthly${w}`],
      millions,
    ),
    numeric<Group>("TIM" + w, `tim${w}`, (g) => g[`tim${w}`]),
  ]),
  {
    title: "Диагностика",
    key: "quality",
    render: (_, g) =>
      [
        g.missing_stock_count &&
          "Запас без себестоимости: " + g.missing_stock_count,
        g.missing_sales_count3 &&
          "Продажи за 3 мес. без себестоимости: " + g.missing_sales_count3,
        g.missing_sales_count6 &&
          "Продажи за 6 мес. без себестоимости: " + g.missing_sales_count6,
        (g.unknown_count3 || g.unknown_count6) && "Неопределенный канал",
      ]
        .filter(Boolean)
        .join("; ") || "-",
  },
];

const channelColumns: TableColumnsType<Channel> = [
  { title: "Канал продаж", dataIndex: "name", fixed: "start" },
  ...windows.flatMap((w) => [
    numeric<Channel>(
      "Продажи за " + w + " мес., шт.",
      `sold${w}`,
      (g) => g[`sold${w}`],
      units,
    ),
    numeric<Channel>(
      "Продажи за " + w + " мес., млн руб.",
      `sales${w}`,
      (g) => g[`sales${w}`],
      millions,
    ),
    numeric<Channel>(
      "В месяц (" + w + "), млн руб.",
      `monthly${w}`,
      (g) => g[`monthly${w}`],
      millions,
    ),
    numeric<Channel>(
      "Доля за " + w + " мес.",
      `share${w}`,
      (g) => g[`share${w}`],
      pct,
    ),
  ]),
];

type KindMetric = keyof Pick<
  Kind,
  | "stock"
  | "quantity"
  | "share"
  | "monthly3"
  | "monthly6"
  | "tim3"
  | "tim6"
  | "change"
>;
function kindColumn(
  title: string,
  key: KindMetric,
  format = number,
): TableColumnsType<Kind>[number] {
  return {
    ...numeric<Kind>(title, key, (row) => row[key], format),
    defaultSortOrder: key === "stock" ? "descend" : undefined,
    sorter: (a, b, direction) => {
      const x = a[key],
        y = b[key];
      if (x != null && y != null) return x - y;
      return (
        (Number(x == null) - Number(y == null)) *
        (direction === "descend" ? -1 : 1)
      );
    },
  };
}

const kindColumns: TableColumnsType<Kind> = [
  { title: "Товарная группа", dataIndex: "group", width: 110, fixed: "start" },
  { title: "Вид номенклатуры", dataIndex: "name", width: 162, fixed: "start" },
  kindColumn("Запас, шт.", "quantity", units),
  kindColumn("Запас, млн руб.", "stock", millions),
  kindColumn("Доля в запасе", "share", pct),
  kindColumn("Продажи в месяц (3), млн руб.", "monthly3", millions),
  kindColumn("TIM3", "tim3"),
  kindColumn("Продажи в месяц (6), млн руб.", "monthly6", millions),
  kindColumn("TIM6", "tim6"),
  kindColumn("Изменение запаса, млн руб.", "change", millions),
  {
    title: "Примечание",
    render: (_, r) =>
      [
        r.absent_first && "Отсутствует на первую дату",
        r.absent_current && "Отсутствует на выбранную дату",
        ...r.issues,
      ]
        .filter(Boolean)
        .join("; ") || "-",
  },
];

const changeColumns: TableColumnsType<Change> = [
  { title: "Вид номенклатуры", dataIndex: "name" },
  { title: "Товарная группа", dataIndex: "group" },
  numeric<Change>(
    "На первую дату, млн руб.",
    "first",
    (r) => r.first,
    millions,
  ),
  numeric<Change>(
    "На последнюю дату, млн руб.",
    "last",
    (r) => r.last,
    millions,
  ),
  numeric<Change>("Изменение, млн руб.", "change", (r) => r.change, millions),
  numeric<Change>("Изменение, %", "rate", (r) => r.rate, pct),
];

function Details({ data }: { data: Analysis }) {
  const [date, setDate] = useState("");
  const [channelGroup, setChannelGroup] = useState(total);
  const [kindGroup, setKindGroup] = useState("");
  const [query, setQuery] = useState("");
  const [problems, setProblems] = useState(false);
  const point = data.points.find((p) => p.date === date) ?? data.points.at(-1)!;
  const options = point.groups.map((g) => ({ value: g.name, label: g.name }));
  const kinds = point.types.filter(
    (r) =>
      (!kindGroup || r.group === kindGroup) &&
      (!problems || r.issues.length > 0) &&
      r.name
        .toLocaleLowerCase("ru-RU")
        .includes(query.trim().toLocaleLowerCase("ru-RU")),
  );
  return (
    <Card title="Детализация показателей">
      <div className="corporate-section tim-section">
        <label className="tim-caption">
          Расчетная дата
          <Select
            aria-label="Расчетная дата"
            value={point.date}
            onChange={setDate}
            options={data.points.map((p) => ({
              value: p.date,
              label: day(p.date),
            }))}
          />
        </label>
        <Tabs
          items={[
            {
              key: "groups",
              label: "По товарным группам",
              children: (
                <Table<Group>
                  size="small"
                  rowKey="name"
                  pagination={false}
                  scroll={{ x: "max-content" }}
                  columns={groupColumns}
                  dataSource={point.groups}
                />
              ),
            },
            {
              key: "channels",
              label: "По каналам продаж",
              children: (
                <>
                  <label className="tim-caption tim-detail-filter">
                    Товарная группа
                    <Select
                      aria-label="Товарная группа"
                      value={channelGroup}
                      onChange={setChannelGroup}
                      options={options}
                    />
                  </label>
                  <Table<Channel>
                    size="small"
                    rowKey="name"
                    pagination={false}
                    scroll={{ x: "max-content" }}
                    columns={channelColumns}
                    dataSource={
                      point.groups.find((g) => g.name === channelGroup)
                        ?.channels ?? []
                    }
                  />
                </>
              ),
            },
            {
              key: "types",
              label: "По видам номенклатуры",
              children: (
                <div className="corporate-section tim-section">
                  <div className="tim-detail-filter">
                    <Select
                      aria-label="Товарная группа"
                      className="tim-filter"
                      value={kindGroup}
                      onChange={setKindGroup}
                      options={[
                        { value: "", label: "Все товарные группы" },
                        ...options.filter((o) => o.value !== total),
                      ]}
                    />
                    <Input
                      aria-label="Поиск по виду номенклатуры"
                      placeholder="Вид номенклатуры"
                      allowClear
                      value={query}
                      onChange={(e) => setQuery(e.target.value)}
                    />
                    <Checkbox
                      checked={problems}
                      onChange={(e) => setProblems(e.target.checked)}
                    >
                      Проблемные строки
                    </Checkbox>
                  </div>
                  <Table<Kind>
                    size="small"
                    rowKey="id"
                    scroll={{ x: "max-content" }}
                    columns={kindColumns}
                    pagination={{ defaultPageSize: 15 }}
                    dataSource={kinds}
                  />
                  <h3>Изменение товарного запаса</h3>
                  <p className="muted">
                    Сравнение первой и последней дат периода. На стоимость также
                    влияет переоценка плановой себестоимости.
                  </p>
                  {(
                    [
                      { key: "up", title: "Наибольшие увеличения" },
                      { key: "down", title: "Наибольшие уменьшения" },
                    ] as const
                  ).map(({ key, title }) => (
                    <div key={key}>
                      <h4>{title}</h4>
                      <Table<Change>
                        size="small"
                        rowKey="id"
                        scroll={{ x: "max-content" }}
                        pagination={false}
                        columns={changeColumns}
                        dataSource={data.structure[key]}
                      />
                    </div>
                  ))}
                </div>
              ),
            },
          ]}
        />
      </div>
    </Card>
  );
}

export function InventoryMonthsResults({ data }: { data: Analysis }) {
  const point = data.points.at(-1)!;
  return (
    <div className="module-stack tim-results">
      <Summary point={point} />
      <Dynamics
        points={data.points}
        base={data.source.schema_version === 2 ? data.source.base : undefined}
      />
      <Goals data={data} point={point} />
      <Details data={data} />
      <Card title="Аналитические выводы">
        <ol className="tim-findings">
          {data.conclusions.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ol>
      </Card>
      <Card title="Методика и ограничения">
        <ul className="tim-findings">
          {[...data.method, ...data.limits].map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
