import {
  Button,
  Card,
  Descriptions,
  Segmented,
  Select,
  Slider,
  Table,
  Tabs,
  type TableColumnsType,
} from "antd";
import { useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  day,
  gmroi,
  millions,
  month,
  number,
  pct,
  signed,
  units,
  type Analysis,
  type Group,
  type Point,
  type Sales,
  type Stock,
} from "./corporateGmroi";

type Field =
  "gmroi" | "profit" | "average_inventory" | "inventory" | "revenue" | "margin";
const fields: Record<Field, [string, typeof number]> = {
  gmroi: ["GMROI", number],
  profit: ["Валовая прибыль", millions],
  average_inventory: ["Средний запас", millions],
  inventory: ["Товарный запас", millions],
  revenue: ["Выручка", millions],
  margin: ["Маржинальность", pct],
};
const colors = ["#252320", "#305496", "#9e6838", "#62774c"];
const targetColor = "#914d68";
const dashboardMetrics = (Object.keys(fields) as Field[]).map((value) => ({
  value,
  label: fields[value][0],
}));
const goalText = (achieved: boolean | null) =>
  achieved === null ? "-" : achieved ? "Цель достигнута" : "Ниже цели";

function legendColor(color: string) {
  return (
    <span className="seasonal-line-color" style={{ backgroundColor: color }} />
  );
}

function numberColumn<T>(
  title: string,
  read: (row: T) => number | null,
  display = number,
): TableColumnsType<T>[number] {
  return {
    title,
    key: title,
    align: "right",
    width: 144,
    render: (_, row) => display(read(row)),
  };
}

function labelColumn<T>(
  title: string,
  read: (row: T) => string,
  width = 165,
): TableColumnsType<T>[number] {
  return {
    title,
    key: title,
    fixed: "left",
    width,
    render: (_, row) => read(row),
  };
}

function Summary({ data, last }: { data: Analysis; last: Point }) {
  const company = last.company,
    gap = last.goal,
    target = data.source.target;
  const values = [
    ["Расчётная дата", day(last.date)],
    ["Целевой GMROI", number(target)],
    ["Отклонение от цели", signed(gap.deviation)],
    ["Выполнение цели", pct(gap.execution)],
    ["Изменение GMROI", signed(data.changes.gmroi.absolute)],
    ["Относительное изменение", pct(data.changes.gmroi.relative)],
    ["Маржинальность за 12 месяцев", pct(company.margin)],
    ["Выручка с НДС, млн руб.", millions(company.revenue)],
    ["Плановая себестоимость, млн руб.", millions(company.cost)],
    ["Валовая прибыль, млн руб.", millions(company.profit)],
    ["Средний запас, млн руб.", millions(company.average_inventory)],
    ["Фактический запас, млн руб.", millions(company.inventory)],
    ["Расчётных точек", units(data.points.length)],
  ];
  return (
    <Card title="Итоговые показатели">
      <Descriptions
        size="small"
        column={{ xs: 1, sm: 2, xl: 3 }}
        items={[
          {
            key: "gmroi",
            label: "Корпоративный GMROI",
            children: (
              <strong
                className={
                  gap.achieved === null
                    ? undefined
                    : gap.achieved
                      ? "corporate-goal-met"
                      : "corporate-goal-missed"
                }
              >
                {gmroi(company.gmroi, target)}
                {gap.achieved !== null && " · " + goalText(gap.achieved)}
              </strong>
            ),
          },
          ...values.map(([label, children]) => ({
            key: label,
            label,
            children,
          })),
        ]}
      />
    </Card>
  );
}

function Dynamics({ data }: { data: Analysis }) {
  const [field, setField] = useState<Field>("gmroi");
  const [hidden, setHidden] = useState<string[]>([]);
  const [label, format] = fields[field];
  const target = data.source.target;
  const names = ["Итого", ...data.points[0].groups.map((group) => group.name)];
  const show =
    field === "gmroi" ? (value: number | null) => gmroi(value, target) : format;
  const unit = field === "margin" ? "%" : field === "gmroi" ? "" : "млн руб.";
  const rows = data.points.map((point) => ({
    date: point.date,
    ...Object.fromEntries(
      [point.company, ...point.groups].map((item, index) => [
        names[index],
        item[field],
      ]),
    ),
  }));
  const tableRows = names.map((name, index) => ({
    name,
    values: data.points.map(
      (point) => [point.company, ...point.groups][index][field],
    ),
  }));
  if (field === "gmroi")
    tableRows.push(
      { name: "Цель", values: data.points.map(() => target) },
      {
        name: "Отклонение итога от цели",
        values: data.points.map((point) => point.goal.deviation),
      },
    );
  return (
    <Card title="Динамика корпоративного GMROI">
      <div className="corporate-section">
        <Segmented<Field>
          aria-label="Показатель динамики"
          options={dashboardMetrics}
          value={field}
          onChange={setField}
        />
        <div className="gmroi-refresh" aria-label="Линии динамики">
          {names.map((name, i) => (
            <Button
              key={name}
              size="small"
              aria-pressed={!hidden.includes(name)}
              icon={legendColor(colors[i])}
              onClick={() =>
                setHidden((list) =>
                  list.includes(name)
                    ? list.filter((key) => key !== name)
                    : [...list, name],
                )
              }
            >
              {name}
            </Button>
          ))}
          {field === "gmroi" && (
            <span className="corporate-target-key">
              {legendColor(targetColor)} Цель {number(target)}
            </span>
          )}
        </div>
        <div
          className="gmroi-chart"
          role="img"
          aria-label={label + (unit ? ", " + unit : "")}
        >
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={rows}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="date" tickFormatter={month} minTickGap={18} />
              <YAxis
                tickFormatter={format}
                width={65}
                domain={
                  field === "gmroi"
                    ? [
                        Math.min(0, target),
                        Math.max(
                          target,
                          ...tableRows.flatMap((row) =>
                            row.name === "Отклонение итога от цели" ||
                            hidden.includes(row.name)
                              ? []
                              : row.values.filter(
                                  (v): v is number => v !== null,
                                ),
                          ),
                        ),
                      ]
                    : ["auto", "auto"]
                }
                allowDataOverflow={false}
              />
              <Tooltip
                labelFormatter={(value) => day(String(value))}
                formatter={(value, key) => [
                  show(value == null ? null : Number(value)) +
                    (unit && unit !== "%" ? " " + unit : ""),
                  key,
                ]}
              />
              {field === "gmroi" && (
                <ReferenceLine
                  y={target}
                  stroke={targetColor}
                  strokeDasharray="6 3"
                  name="Цель"
                />
              )}
              {names.map((name, i) => (
                <Line
                  key={name}
                  name={name}
                  dataKey={name}
                  stroke={colors[i]}
                  hide={hidden.includes(name)}
                  strokeWidth={i === 0 ? 3 : 1.6}
                  dot={rows.length < 18}
                  connectNulls={false}
                  isAnimationActive={false}
                />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
        <Table<(typeof tableRows)[number]>
          size="small"
          rowKey="name"
          pagination={false}
          dataSource={tableRows}
          scroll={{ x: 200 + 120 * rows.length }}
          columns={[
            labelColumn("Товарная группа", (row) => row.name, 200),
            ...rows.map(({ date }, i) =>
              numberColumn<(typeof tableRows)[number]>(
                day(date),
                (row) => row.values[i],
                (value) => show(value ?? null),
              ),
            ),
          ]}
        />
      </div>
    </Card>
  );
}

function Model({ point, target }: { point: Point; target: number }) {
  const [profitChange, setProfitChange] = useState(0);
  const [reduce, setReduce] = useState(0);
  const profit = point.company.profit,
    inventory = point.company.average_inventory;
  const enabled = inventory > 0 && profit > 0;
  const modeledProfit = enabled ? profit * (1 + profitChange / 100) : null;
  const modeledInventory = enabled ? inventory * (1 - reduce / 100) : null;
  const modeled =
    modeledInventory && modeledProfit !== null
      ? modeledProfit / modeledInventory
      : null;
  return (
    <section
      className="corporate-section corporate-model"
      aria-label="Интерактивное моделирование"
    >
      <h3>Интерактивное моделирование</h3>
      <p className="muted">
        Условный математический сценарий. Изменения действуют только в
        калькуляторе.
      </p>
      {!enabled && (
        <p>Для моделирования нужны положительные прибыль и средний запас.</p>
      )}
      <div className="corporate-model-controls">
        <div>
          <label>Изменение валовой прибыли, % · {signed(profitChange)}</label>
          <Slider
            ariaLabelForHandle="Изменение валовой прибыли, %"
            min={-10}
            max={10}
            step={0.5}
            value={profitChange}
            onChange={setProfitChange}
            disabled={!enabled}
          />
        </div>
        <div>
          <label>Снижение среднего запаса, % · {number(reduce)}</label>
          <Slider
            ariaLabelForHandle="Снижение среднего запаса, %"
            min={0}
            max={20}
            step={0.5}
            value={reduce}
            onChange={setReduce}
            disabled={!enabled}
          />
        </div>
        <Button
          size="small"
          disabled={!profitChange && !reduce}
          onClick={() => {
            setProfitChange(0);
            setReduce(0);
          }}
        >
          Сбросить параметры
        </Button>
      </div>
      <Descriptions
        size="small"
        column={1}
        items={[
          {
            key: "profit",
            label: "Моделируемая прибыль, млн руб.",
            children: millions(modeledProfit),
          },
          {
            key: "inventory",
            label: "Моделируемый средний запас, млн руб.",
            children: millions(modeledInventory),
          },
          {
            key: "gmroi",
            label: "Моделируемый GMROI",
            children: gmroi(modeled, target),
          },
          {
            key: "diff",
            label: "Отклонение от цели",
            children: signed(modeled === null ? null : modeled - target),
          },
          {
            key: "status",
            label: "Результат",
            children: goalText(modeled === null ? null : modeled >= target),
          },
        ]}
      />
    </section>
  );
}

function Goals({ data, point }: { data: Analysis; point: Point }) {
  const { goal, company } = point;
  const { factors, pace } = data;
  const lines = [
    { key: "profit_shortfall", name: "Недостаток прибыли", color: colors[1] },
    {
      key: "inventory_excess",
      name: "Избыток среднего запаса",
      color: colors[2],
    },
  ] as const;
  const rows = data.points.map((row) => ({
    date: row.date,
    gmroi: row.company.gmroi,
    ...row.goal,
  }));
  return (
    <Card title="Достижение целевого GMROI">
      <div className="corporate-section">
        <p>
          Два альтернативных сценария. В каждом изменяется только один
          показатель.
        </p>
        <div className="corporate-pair">
          <Card size="small" title="Увеличение валовой прибыли">
            <p className="muted">При неизменном среднем запасе</p>
            <Descriptions
              size="small"
              column={1}
              items={[
                {
                  key: "p",
                  label: "Фактическая прибыль, млн руб.",
                  children: millions(company.profit),
                },
                {
                  key: "target",
                  label: "Необходимая прибыль, млн руб.",
                  children: millions(goal.required_profit),
                },
                {
                  key: "gap",
                  label: "Недостаток прибыли, млн руб.",
                  children: millions(goal.profit_shortfall),
                },
                {
                  key: "pct",
                  label: "Необходимый рост",
                  children: pct(goal.profit_growth),
                },
              ]}
            />
          </Card>
          <Card size="small" title="Снижение среднего запаса">
            <p className="muted">При неизменной валовой прибыли</p>
            <Descriptions
              size="small"
              column={1}
              items={[
                {
                  key: "stock",
                  label: "Фактический средний запас, млн руб.",
                  children: millions(company.average_inventory),
                },
                {
                  key: "cap",
                  label: "Допустимый средний запас, млн руб.",
                  children: millions(goal.allowed_inventory),
                },
                {
                  key: "excess",
                  label: "Избыток среднего запаса, млн руб.",
                  children: millions(goal.inventory_excess),
                },
                {
                  key: "pct",
                  label: "Необходимое снижение",
                  children: pct(goal.inventory_reduction),
                },
              ]}
            />
            {company.profit <= 0 && (
              <p>
                При неположительной прибыли снижение запаса не обеспечивает
                достижение положительной цели.
              </p>
            )}
          </Card>
        </div>
        {goal.achieved && goal.profit_shortfall === 0 && (
          <p>Цель достигнута. Дополнительное изменение не требуется.</p>
        )}
        <h3>Расстояние до цели, млн руб.</h3>
        <div className="gmroi-refresh">
          {lines.map((line) => (
            <span key={line.key} className="corporate-target-key">
              {legendColor(line.color)} {line.name}
            </span>
          ))}
        </div>
        <div
          className="gmroi-chart"
          role="img"
          aria-label="Расстояние до цели, млн руб."
        >
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={rows}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="date" tickFormatter={month} minTickGap={18} />
              <YAxis tickFormatter={millions} width={66} />
              <Tooltip
                labelFormatter={(value) => day(String(value))}
                formatter={(value, key) => [
                  millions(value == null ? null : Number(value)) + " млн руб.",
                  key,
                ]}
              />
              {lines.map((line) => (
                <Line
                  key={line.key}
                  name={line.name}
                  dataKey={line.key}
                  stroke={line.color}
                  dot={rows.length < 18}
                  connectNulls={false}
                  isAnimationActive={false}
                />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
        <Table<(typeof rows)[number]>
          size="small"
          rowKey="date"
          dataSource={rows}
          pagination={false}
          scroll={{ x: 750 }}
          columns={[
            labelColumn("Расчётная дата", (row) => day(row.date)),
            numberColumn(
              "GMROI",
              (row) => row.gmroi,
              (value) => gmroi(value, data.source.target),
            ),
            numberColumn("Отклонение", (row) => row.deviation, signed),
            numberColumn(
              "Недостаток прибыли, млн руб.",
              (row) => row.profit_shortfall,
              millions,
            ),
            numberColumn(
              "Избыток среднего запаса, млн руб.",
              (row) => row.inventory_excess,
              millions,
            ),
          ]}
        />
        <section aria-labelledby="corporate-factor-heading">
          <h3 id="corporate-factor-heading">Факторный анализ</h3>
          {!factors && (
            <p>Для разложения нужны две даты с определённым GMROI.</p>
          )}
          <Descriptions
            size="small"
            column={1}
            items={[
              ...(factors
                ? [
                    {
                      key: "total",
                      label: "Общее изменение",
                      children: signed(factors.total),
                    },
                    {
                      key: "profit",
                      label: "Вклад изменения прибыли",
                      children: signed(factors.profit),
                    },
                    {
                      key: "stock",
                      label: "Вклад среднего запаса",
                      children: signed(factors.inventory),
                    },
                    ...(factors.profit_share === null
                      ? []
                      : [
                          {
                            key: "ps",
                            label: "Доля прибыли в приросте",
                            children: pct(factors.profit_share),
                          },
                          {
                            key: "ss",
                            label: "Доля запаса в приросте",
                            children: pct(factors.inventory_share),
                          },
                        ]),
                  ]
                : []),
              {
                key: "pace",
                label: "Средний месячный темп",
                children: signed(pace.monthly),
              },
              ...(pace.estimated_date
                ? [
                    {
                      key: "estimate",
                      label: "Условное достижение цели",
                      children:
                        month(pace.estimated_date) +
                        " при сохранении темпа (линейная экстраполяция).",
                    },
                  ]
                : []),
            ]}
          />
          {pace.monthly !== null &&
            pace.monthly <= 0 &&
            goal.achieved === false && (
              <p>При сохранении темпа цель не достигается.</p>
            )}
        </section>
        <Model point={point} target={data.source.target} key={point.date} />
        {data.sensitivities.length > 0 && (
          <section aria-label="Что влияет на достижение цели">
            <h3>Что влияет на достижение цели</h3>
            <ul className="corporate-findings">
              {data.sensitivities.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          </section>
        )}
      </div>
    </Card>
  );
}

function salesColumns<T extends Sales>(
  includeReturns: boolean,
): TableColumnsType<T> {
  return [
    numberColumn("Количество, ед.", (row) => row.quantity, units),
    numberColumn("Выручка с НДС", (row) => row.revenue, millions),
    numberColumn("Выручка без НДС", (row) => row.net_revenue, millions),
    ...(includeReturns
      ? [numberColumn<T>("Возвраты без НДС", (row) => row.returns, millions)]
      : []),
    numberColumn("Плановая себестоимость", (row) => row.cost, millions),
    numberColumn("Валовая прибыль", (row) => row.profit, millions),
    numberColumn("Маржинальность", (row) => row.margin, pct),
  ];
}

function Details({ data }: { data: Analysis }) {
  const [detail, setDetail] = useState<string>();
  const [group, setGroup] = useState("");
  const point =
    data.points.find((row) => row.date === detail) ?? data.points.at(-1)!;
  const groups: Group[] = [
    ...point.groups,
    {
      ...point.company,
      name: "Итого",
      profit_share: point.company.profit ? 1 : null,
      inventory_share: point.company.average_inventory ? 1 : null,
    },
  ];
  const stocks = group
    ? point.stocks.flatMap((row) =>
        row.groups
          .filter((item) => item.name === group)
          .map((item) => ({ ...item, date: row.date })),
      )
    : point.stocks;
  const stockColumns: TableColumnsType<Stock & { date: string }> = [
    labelColumn("Дата", (row) => day(row.date)),
    numberColumn("На складах, ед.", (row) => row.warehouse_quantity, units),
    numberColumn("На складах, млн руб.", (row) => row.warehouse_cost, millions),
    numberColumn(
      "У комиссионеров, ед.",
      (row) => row.consignment_quantity,
      units,
    ),
    numberColumn(
      "У комиссионеров, млн руб.",
      (row) => row.consignment_cost,
      millions,
    ),
    numberColumn("Общий запас, ед.", (row) => row.quantity, units),
    numberColumn("Общая стоимость, млн руб.", (row) => row.cost, millions),
    numberColumn(
      "Позиций без себестоимости",
      (row) => row.missing_positions,
      units,
    ),
    numberColumn(
      "На складах без себестоимости, ед.",
      (row) => row.warehouse_missing,
      units,
    ),
    numberColumn(
      "У комиссионеров без себестоимости, ед.",
      (row) => row.consignment_missing,
      units,
    ),
  ];
  return (
    <Card title="Детализация показателей">
      <div>
        <label className="gmroi-refresh corporate-detail-filter">
          <span>Расчётная дата:</span>{" "}
          <Select
            aria-label="Расчётная дата детализации"
            value={point.date}
            options={data.points.map((row) => ({
              value: row.date,
              label: day(row.date),
            }))}
            onChange={setDetail}
          />
        </label>
      </div>
      <p className="muted">
        Денежные показатели в млн руб. Окно {day(point.start)} -{" "}
        {day(point.date)}.
      </p>
      <Tabs
        items={[
          {
            key: "groups",
            label: "По товарным группам",
            children: (
              <Table<Group>
                size="small"
                rowKey="name"
                dataSource={groups}
                pagination={false}
                scroll={{ x: 1760 }}
                rowClassName={(row) =>
                  row.name === "Итого" ? "corporate-total" : ""
                }
                columns={[
                  labelColumn("Товарная группа", (row) => row.name, 215),
                  ...salesColumns<Group>(false),
                  numberColumn(
                    "Средний запас",
                    (row) => row.average_inventory,
                    millions,
                  ),
                  numberColumn(
                    "Фактический запас",
                    (row) => row.inventory,
                    millions,
                  ),
                  numberColumn(
                    "GMROI",
                    (row) => row.gmroi,
                    (value) => gmroi(value, data.source.target),
                  ),
                  numberColumn(
                    "Доля в прибыли",
                    (row) => row.profit_share,
                    pct,
                  ),
                  numberColumn(
                    "Доля в среднем запасе",
                    (row) => row.inventory_share,
                    pct,
                  ),
                ]}
              />
            ),
          },
          {
            key: "channels",
            label: "По каналам",
            children: (
              <Table<Point["channels"][number]>
                size="small"
                rowKey="code"
                dataSource={point.channels}
                pagination={false}
                scroll={{ x: 1390 }}
                columns={[
                  labelColumn("Канал", (row) => row.name, 215),
                  ...salesColumns<Point["channels"][number]>(true),
                  numberColumn(
                    "Доля в выручке",
                    (row) => row.revenue_share,
                    pct,
                  ),
                ]}
              />
            ),
          },
          {
            key: "months",
            label: "По месяцам",
            children: (
              <Table<Point["months"][number]>
                size="small"
                rowKey="date"
                dataSource={point.months}
                pagination={false}
                scroll={{ x: 1180 }}
                columns={[
                  labelColumn("Месяц продаж", (row) => month(row.date)),
                  ...salesColumns<Point["months"][number]>(true),
                ]}
              />
            ),
          },
          {
            key: "stock",
            label: "Запасы",
            children: (
              <>
                <div className="corporate-stock-filter">
                  <label className="gmroi-refresh corporate-detail-filter">
                    <span>Товарная группа:</span>{" "}
                    <Select
                      aria-label="Группа запасов"
                      value={group}
                      onChange={setGroup}
                      options={[
                        { value: "", label: "Компания" },
                        ...point.groups.map((row) => ({
                          value: row.name,
                          label: row.name,
                        })),
                      ]}
                    />
                  </label>
                </div>
                <Table
                  size="small"
                  rowKey="date"
                  dataSource={stocks}
                  pagination={false}
                  scroll={{ x: 1500 }}
                  columns={stockColumns}
                />
              </>
            ),
          },
        ]}
      />
    </Card>
  );
}

export function CorporateGmroiResults({ data }: { data: Analysis }) {
  const last = data.points.at(-1)!;
  return (
    <>
      <Summary data={data} last={last} />
      <Dynamics data={data} />
      <Goals data={data} point={last} />
      <Details data={data} />
      <Card title="Аналитические выводы">
        <ul className="corporate-findings">
          {data.conclusions.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </Card>
      <Card title="Методика и ограничения">
        <ul className="corporate-findings">
          {[...data.method, ...data.limits].map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </Card>
    </>
  );
}
