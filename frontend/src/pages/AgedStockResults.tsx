import {
  Button,
  Card,
  Checkbox,
  Descriptions,
  Input,
  Modal,
  Select,
  Table,
  Tabs,
} from "antd";
import type { TableColumnsType } from "antd";
import { useContext, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { StockSeriesLegend } from "../app/StockSeriesLegend";
import { stockSeriesColors } from "../config/stockSeries";
import { day, month } from "./corporateGmroi";
import {
  amount,
  ClassificationEditor,
  percent,
  pp,
  quantity,
  stockGroups,
  total,
  type Analysis,
  type Breakdown,
  type Collection,
  type Factor,
  type Group,
  type Point,
} from "./agedStock";

const options = (values: string[]) =>
  values.map((value) => ({ value, label: value }));
const company = (point: Point) => point.groups[point.groups.length - 1];
const scroll = { x: "max-content" } as const;
const compact = { size: "small", scroll, pagination: false } as const;
const balance = (n: number) => amount(n) + " млн руб.";
const classification = (old: boolean) => (old ? "Старый" : "Новый");
const numeric = <T,>(
  key: string,
  title: string,
  value: (row: T) => number | null,
  render: (value: number) => string = amount,
): TableColumnsType<T>[number] => ({
  key,
  title,
  align: "right",
  sorter: (a, b, order) => {
    const left = value(a);
    const right = value(b);
    if (left === null || right === null) {
      return (
        (left === right ? 0 : left === null ? 1 : -1) *
        (order === "descend" ? -1 : 1)
      );
    }
    return left - right;
  },
  render: (_unused, row) => {
    const n = value(row);
    return n === null ? "-" : render(n);
  },
});

function DatePicker({
  data,
  date,
  set,
  label,
}: {
  data: Analysis;
  date: string;
  set: (value: string) => void;
  label: string;
}) {
  return (
    <label className="aged-date">
      <span>{label}</span>
      <Select
        aria-label={label}
        value={date}
        onChange={set}
        options={data.points.map((point) => ({
          value: point.date,
          label: day(point.date),
        }))}
      />
    </label>
  );
}

function Classification({ data }: { data: Analysis }) {
  const edit = useContext(ClassificationEditor);
  const [date, setDate] = useState("");
  const [draft, setDraft] = useState<{ date: string; names: string[] }>();
  const point = data.points.find((p) => p.date === date) ?? data.points.at(-1)!;
  const editing = draft && data.points.some((p) => p.date === draft.date);
  return (
    <Card title="Новые коллекции">
      <div className="aged-controls">
        <DatePicker
          data={data}
          date={point.date}
          set={setDate}
          label="Дата классификации"
        />
        {edit && (
          <Button
            onClick={() =>
              setDraft({ date: point.date, names: point.classification.names })
            }
          >
            Изменить перечень
          </Button>
        )}
        {edit && point.classification.manual && (
          <Button onClick={() => edit(point.date)}>
            Вернуть календарный перечень
          </Button>
        )}
      </div>
      <div className="aged-classification">
        <strong>
          {point.classification.manual
            ? "Пользовательская настройка"
            : "Календарное правило"}
        </strong>
        {point.classification.names.length ? (
          <ul>
            {point.classification.names.map((name) => (
              <li key={name}>{name}</li>
            ))}
          </ul>
        ) : (
          <p>Перечень пуст.</p>
        )}
        {point.classification.manual && (
          <p>Календарный перечень: {point.proposed.join(", ")}.</p>
        )}
        <div className="muted">
          NOS всегда относится к новому запасу по обоим способам.
        </div>
      </div>
      {edit && draft && editing && (
        <Modal
          title={"Новые коллекции на " + day(draft.date)}
          open={Boolean(editing)}
          okText="Применить"
          cancelText="Отмена"
          onCancel={() => setDraft(undefined)}
          onOk={() => {
            edit(draft.date, draft.names);
            setDraft(undefined);
          }}
        >
          <Select
            mode="multiple"
            showSearch
            allowClear
            aria-label="Коллекции нового запаса"
            className="aged-collection-select"
            placeholder="Выберите коллекции"
            value={draft.names}
            onChange={(names) => setDraft({ ...draft, names })}
            options={options(
              [
                ...new Set([
                  ...data.source.calendar[draft.date],
                  ...data.source.collections[draft.date],
                ]),
              ].sort((a, b) => a.localeCompare(b, "ru")),
            )}
            optionFilterProp="label"
          />
        </Modal>
      )}
    </Card>
  );
}

function Summary({ data }: { data: Analysis }) {
  const first = company(data.points[0]);
  const last = company(data.points.at(-1)!);
  const fields = [
    ["Стоимость запаса", balance(last.cost)],
    ["Количество запаса, шт.", quantity(last.quantity)],
    ["Запас на складах", balance(last.warehouse_cost)],
    ["Запас у комиссионеров", balance(last.consignment_cost)],
    ["Доля комиссионного запаса", percent(last.consignment_share)],
    ["Стоимость NOS", balance(last.nos)],
    ["Доля NOS", percent(last.nos_share)],
    [
      "Расхождение способов",
      balance(last.difference) + " / " + pp(last.difference_share),
    ],
  ];
  const metrics = [
    [
      "По коллекции",
      last.share_collection,
      last.old_collection,
      first.share_collection,
    ],
    [
      "По последнему поступлению",
      last.share_arrival,
      last.old_arrival,
      first.share_arrival,
    ],
  ] as const;
  return (
    <Card title="Итоговые показатели">
      <div className="tim-summary">
        <div className="tim-summary-windows">
          {metrics.map(([label, value, cost, start]) => (
            <div key={label}>
              <h3>{label}</h3>
              <div className="tim-summary-value">{percent(value)}</div>
              <p>Стоимость старого запаса: {balance(cost)}</p>
              <p>
                Изменение доли за период:{" "}
                {pp(
                  data.factors && value !== null && start !== null
                    ? value - start
                    : null,
                )}
              </p>
            </div>
          ))}
        </div>
        <Descriptions
          column={1}
          className="tim-summary-details"
          items={fields.map(([label, children]) => ({
            key: label,
            label,
            children,
          }))}
        />
      </div>
    </Card>
  );
}

const metricLabels = {
  share_collection: "Доля старого запаса по коллекции",
  share_arrival: "Доля старого запаса по поступлению",
  old_collection: "Стоимость старого запаса по коллекции",
  old_arrival: "Стоимость старого запаса по поступлению",
  cost: "Общая стоимость запаса",
};
type Metric = keyof typeof metricLabels;

function Dynamics({ data }: { data: Analysis }) {
  const [metric, setMetric] = useState<Metric>("share_collection");
  const [hidden, setHidden] = useState<string[]>([]);
  const shares = metric.startsWith("share");
  const unit = shares ? "%" : "млн руб.";
  const render = shares ? percent : amount;
  const visible = stockGroups.filter((group) => !hidden.includes(group));
  const rows = data.points.map((point) => ({
    date: month(point.date),
    ...Object.fromEntries(
      point.groups.map((g) => [
        g.name,
        g[metric] === null ? null : g[metric] * (shares ? 100 : 1e-6),
      ]),
    ),
  }));
  const display = (n: number) => (shares ? percent(n / 100) : amount(n * 1e6));
  return (
    <Card title="Динамика старого запаса">
      <Select
        aria-label="Показатель динамики"
        className="aged-metric"
        value={metric}
        onChange={setMetric}
        options={Object.entries(metricLabels).map(([value, label]) => ({
          value,
          label,
        }))}
      />
      <StockSeriesLegend
        groups={stockGroups}
        colors={stockSeriesColors}
        hidden={hidden}
        setHidden={setHidden}
      />
      <div className="tim-chart">
        <ResponsiveContainer width="100%" height={290}>
          <LineChart data={rows}>
            <CartesianGrid strokeDasharray="3 3" vertical={false} />
            <XAxis dataKey="date" minTickGap={16} />
            <YAxis
              width={68}
              domain={["auto", "auto"]}
              unit={shares ? "%" : ""}
            />
            <Tooltip
              formatter={(value) =>
                typeof value === "number" ? display(value) : "-"
              }
            />
            {stockGroups.map(
              (name, i) =>
                visible.includes(name) && (
                  <Line
                    key={name}
                    name={name}
                    dataKey={name}
                    stroke={stockSeriesColors[i]}
                    strokeWidth={name === total ? 3 : 2}
                    connectNulls={false}
                    isAnimationActive={false}
                  />
                ),
            )}
          </LineChart>
        </ResponsiveContainer>
      </div>
      <Table
        {...compact}
        rowKey={(name) => name}
        dataSource={stockGroups}
        columns={[
          {
            title: "Товарная группа",
            key: "group",
            fixed: "left",
            width: 200,
            render: (_value, name) => name,
          },
          ...data.points.map((point) => ({
            title: month(point.date) + ", " + unit,
            key: point.date,
            align: "right" as const,
            render: (_value: unknown, name: string) =>
              render(
                point.groups.find((g) => g.name === name)?.[metric] ?? null,
              ),
          })),
        ]}
      />
    </Card>
  );
}

function Ages({ group }: { group: Group }) {
  const chart = group.ages.map((row) => ({
    ...row,
    all: row.cost / 1e6,
    old: row.old_arrival / 1e6,
  }));
  return (
    <Card title="Возрастная структура запаса">
      <div className="tim-chart">
        <ResponsiveContainer width="100%" height={270}>
          <BarChart layout="vertical" data={chart}>
            <CartesianGrid strokeDasharray="3 3" horizontal={false} />
            <XAxis type="number" domain={["auto", "auto"]} />
            <YAxis type="category" dataKey="age" width={130} />
            <Tooltip
              formatter={(value) =>
                typeof value === "number" ? balance(value * 1e6) : "-"
              }
            />
            <ReferenceLine x={0} stroke="#787878" />
            <Bar
              name="Весь запас, млн руб."
              dataKey="all"
              fill={stockSeriesColors[0]}
              isAnimationActive={false}
            />
            <Bar
              name="Старый по поступлению без NOS, млн руб."
              dataKey="old"
              fill={stockSeriesColors[1]}
              isAnimationActive={false}
            />
          </BarChart>
        </ResponsiveContainer>
      </div>
      <Table
        {...compact}
        rowKey="age"
        dataSource={group.ages}
        columns={[
          { title: "Возрастная категория", dataIndex: "age" },
          numeric<Group["ages"][number]>(
            "positions",
            "Позиций",
            (r) => r.positions,
            quantity,
          ),
          numeric<Group["ages"][number]>(
            "quantity",
            "Количество, шт.",
            (r) => r.quantity,
            quantity,
          ),
          numeric<Group["ages"][number]>(
            "cost",
            "Запас, млн руб.",
            (r) => r.cost,
          ),
          numeric<Group["ages"][number]>(
            "share",
            "Доля запаса",
            (r) => r.share,
            percent,
          ),
          numeric<Group["ages"][number]>(
            "old",
            "Старый без NOS, млн руб.",
            (r) => r.old_arrival,
          ),
          numeric<Group["ages"][number]>("nos", "NOS, млн руб.", (r) => r.nos),
        ]}
      />
      <p>
        NOS с поступлением более шести месяцев назад: {balance(group.nos_older)}
        . NOS без найденного поступления: {balance(group.nos_unknown)}.
      </p>
    </Card>
  );
}

function Comparison({ point }: { point: Point }) {
  const group = company(point);
  const rows = [0, 2].map((index) => ({
    index,
    name: classification(Boolean(index)) + " по коллекции",
    recent: group.matrix[index],
    old: group.matrix[index + 1],
  }));
  const cell = (value: Group["matrix"][number]) => (
    <>
      {balance(value.cost)}
      <br />
      {percent(value.share)}
    </>
  );
  return (
    <Card title="Сравнение способов">
      <Table
        {...compact}
        rowKey="index"
        dataSource={rows}
        columns={[
          { title: "По коллекции", dataIndex: "name" },
          { title: "Новый по поступлению", dataIndex: "recent", render: cell },
          { title: "Старый по поступлению", dataIndex: "old", render: cell },
        ]}
      />
      <p>
        По поступлению минус по коллекции: {balance(group.difference)},{" "}
        {pp(group.difference_share)}.
      </p>
      {[false, true].map((old) => (
        <div key={String(old)}>
          <h3>
            {old
              ? "Старый запас только по коллекции"
              : "Старый запас только по поступлению"}
          </h3>
          <p>
            {old
              ? "Коллекция вне перечня новых, последнее поступление было менее шести месяцев назад."
              : "Коллекция в перечне новых, последнее поступление было ранее или отсутствует."}
          </p>
          <ul>
            {point.breakdown
              .filter(
                (row) => row.old_collection === old && row.old_arrival !== old,
              )
              .sort((a, b) => Math.abs(b.cost) - Math.abs(a.cost))
              .slice(0, 3)
              .map((row) => (
                <li key={breakdownKey(row)}>
                  {row.group}, {row.collection}, {row.age} - {balance(row.cost)}
                </li>
              ))}
          </ul>
        </div>
      ))}
    </Card>
  );
}

function Factors({ data }: { data: Analysis }) {
  const factor = data.factors;
  if (!factor)
    return (
      <Card title="Факторный анализ">
        <p>Для сравнения нужны две расчётные даты.</p>
      </Card>
    );
  const summary = [
    ["Доля на первую дату", percent(factor.initial)],
    ["Изменение структуры и оценки запасов", pp(factor.stock)],
    ["Изменение классификации", pp(factor.classification)],
    ["Итоговое изменение", pp(factor.delta)],
    ["Доля на последнюю дату", percent(factor.final)],
    ["Изменение стоимости старого запаса", balance(factor.money_delta)],
    ["Вклад запасов в стоимость", balance(factor.money_stock)],
    ["Вклад классификации в стоимость", balance(factor.money_classification)],
  ];
  return (
    <Card title="Факторный анализ">
      <Descriptions
        column={1}
        items={summary.map(([label, children]) => ({
          key: label,
          label,
          children,
        }))}
      />
      <Table
        {...compact}
        rowKey="last"
        dataSource={data.monthly}
        columns={[
          { title: "Начальная дата", dataIndex: "first", render: day },
          { title: "Конечная дата", dataIndex: "last", render: day },
          numeric<Factor>("delta", "Изменение доли", (r) => r.delta, pp),
          numeric<Factor>("stock", "Вклад запасов", (r) => r.stock, pp),
          numeric<Factor>(
            "class",
            "Вклад классификации",
            (r) => r.classification,
            pp,
          ),
          {
            title: "Причина",
            render: (_value, row) =>
              row.manual
                ? "Пользовательская настройка"
                : row.changed
                  ? "Календарная смена сезона"
                  : "Перечень прежний",
          },
        ]}
      />
    </Card>
  );
}

const groupColumns: TableColumnsType<Group> = [
  { title: "Товарная группа", dataIndex: "name" },
  numeric("cost", "Общий запас, млн руб.", (r) => r.cost),
  numeric("old-c", "Старый по коллекции, млн руб.", (r) => r.old_collection),
  numeric("pc", "Доля по коллекции", (r) => r.share_collection, percent),
  numeric("old-a", "Старый по поступлению, млн руб.", (r) => r.old_arrival),
  numeric("pa", "Доля по поступлению", (r) => r.share_arrival, percent),
  numeric("diff", "Разница, п. п.", (r) => r.difference_share, pp),
];
const collectionColumns: TableColumnsType<Collection> = [
  { title: "Коллекция", dataIndex: "collection" },
  { title: "Классификация", dataIndex: "old", render: classification },
  {
    ...numeric<Collection>("cost", "Общий запас, млн руб.", (r) => r.cost),
    defaultSortOrder: "descend",
  },
  numeric("old-c", "Старый по коллекции, млн руб.", (r) => r.old_collection),
  numeric("old-a", "Старый по поступлению, млн руб.", (r) => r.old_arrival),
  numeric("share", "Доля по поступлению", (r) => r.share_arrival, percent),
  numeric("qty", "Количество, шт.", (r) => r.quantity, quantity),
];
const breakdownKey = (row: Breakdown) =>
  JSON.stringify([row.group, row.collection, row.age]);
const breakdownColumns: TableColumnsType<Breakdown> = [
  { title: "Товарная группа", dataIndex: "group" },
  { title: "Коллекция", dataIndex: "collection" },
  { title: "Возрастная категория", dataIndex: "age" },
  numeric("wh-cost", "На складах, млн руб.", (r) => r.warehouse_cost),
  numeric("wh-qty", "На складах, шт.", (r) => r.warehouse_quantity, quantity),
  numeric("co-cost", "У комиссионеров, млн руб.", (r) => r.consignment_cost),
  numeric(
    "co-qty",
    "У комиссионеров, шт.",
    (r) => r.consignment_quantity,
    quantity,
  ),
  numeric("cost", "Итого, млн руб.", (r) => r.cost),
  numeric("qty", "Итого, шт.", (r) => r.quantity, quantity),
  numeric(
    "missing",
    "Позиций без себестоимости",
    (r) => r.missing_positions,
    quantity,
  ),
  numeric(
    "wh-missing",
    "На складах без себестоимости, шт.",
    (r) => r.warehouse_missing,
    quantity,
  ),
  numeric(
    "co-missing",
    "У комиссионеров без себестоимости, шт.",
    (r) => r.consignment_missing,
    quantity,
  ),
  {
    title: "Проблемные данные",
    dataIndex: "problem",
    render: (value: boolean) => (value ? "Да" : "-"),
  },
];

function Collections({ point }: { point: Point }) {
  const [group, setGroup] = useState(total);
  const [name, setName] = useState("");
  const [old, setOld] = useState<string>();
  const rows = point.collections.filter(
    (r) =>
      r.group === group &&
      r.collection
        .toLocaleLowerCase()
        .includes(name.trim().toLocaleLowerCase()) &&
      (!old || classification(r.old) === old),
  );
  return (
    <>
      <div className="aged-controls aged-filters">
        <Select
          aria-label="Товарная группа"
          value={group}
          onChange={setGroup}
          options={options(stockGroups)}
        />
        <Input
          aria-label="Поиск коллекции"
          placeholder="Поиск коллекции"
          allowClear
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <Select
          aria-label="Классификация"
          placeholder="Все классификации"
          value={old}
          onChange={setOld}
          allowClear
          options={options(["Новый", "Старый"])}
        />
      </div>
      <Table
        size="small"
        scroll={scroll}
        rowKey="collection"
        dataSource={rows}
        columns={collectionColumns}
      />
    </>
  );
}

function Arrivals({ point }: { point: Point }) {
  const [group, setGroup] = useState<string>();
  const [age, setAge] = useState<string>();
  const [name, setName] = useState<string>();
  const [problem, setProblem] = useState(false);
  const allNames = [
    ...new Set(point.breakdown.map((row) => row.collection)),
  ].sort((a, b) => a.localeCompare(b, "ru"));
  const rows = point.breakdown.filter(
    (r) =>
      (!group || r.group === group) &&
      (!age || r.age === age) &&
      (!name || !allNames.includes(name) || r.collection === name) &&
      (!problem || r.problem),
  );
  return (
    <>
      <div className="aged-controls aged-filters">
        <Select
          aria-label="Товарная группа"
          placeholder="Все товарные группы"
          value={group}
          onChange={setGroup}
          allowClear
          options={options(stockGroups.slice(0, -1))}
        />
        <Select
          aria-label="Возрастная категория"
          placeholder="Все возрастные категории"
          value={age}
          onChange={setAge}
          allowClear
          options={options(company(point).ages.map((r) => r.age))}
        />
        <Select
          aria-label="Коллекция"
          placeholder="Все коллекции"
          value={name && allNames.includes(name) ? name : undefined}
          onChange={setName}
          allowClear
          showSearch
          options={options(allNames)}
        />
        <Checkbox
          checked={problem}
          onChange={(e) => setProblem(e.target.checked)}
        >
          Только проблемные данные
        </Checkbox>
      </div>
      <Table
        size="small"
        scroll={scroll}
        rowKey={breakdownKey}
        dataSource={rows}
        columns={breakdownColumns}
      />
    </>
  );
}

function Details({ data }: { data: Analysis }) {
  const [date, setDate] = useState("");
  const point = data.points.find((p) => p.date === date) ?? data.points.at(-1)!;
  return (
    <Card title="Детализация показателей">
      <DatePicker
        data={data}
        date={point.date}
        set={setDate}
        label="Дата детализации"
      />
      <Tabs
        items={[
          {
            key: "groups",
            label: "По товарным группам",
            children: (
              <Table
                {...compact}
                rowKey="name"
                dataSource={point.groups}
                columns={groupColumns}
              />
            ),
          },
          {
            key: "collections",
            label: "По коллекциям",
            children: <Collections point={point} />,
          },
          {
            key: "arrival",
            label: "По срокам поступления",
            children: <Arrivals point={point} />,
          },
        ]}
      />
      {data.seasons.length > 0 && (
        <div>
          <h3>Вклад сезонов в старый запас на конец периода</h3>
          <Table
            {...compact}
            rowKey="name"
            dataSource={data.seasons.slice(0, 5)}
            columns={[
              { title: "Сезон / коллекция", dataIndex: "name" },
              numeric<Analysis["seasons"][number]>(
                "cost",
                "Стоимость, млн руб.",
                (r) => r.cost,
              ),
              numeric<Analysis["seasons"][number]>(
                "share",
                "Доля",
                (r) => r.share,
                percent,
              ),
            ]}
          />
        </div>
      )}
      {data.season_changes.some((r) => r.change !== 0) && (
        <div>
          <h3>Наибольшие изменения старого запаса по коллекциям</h3>
          <Table
            {...compact}
            rowKey="collection"
            dataSource={data.season_changes
              .filter((r) => r.change !== 0)
              .slice(0, 5)}
            columns={[
              { title: "Коллекция", dataIndex: "collection" },
              numeric<Analysis["season_changes"][number]>(
                "first",
                "Начало периода, млн руб.",
                (r) => r.first,
              ),
              numeric<Analysis["season_changes"][number]>(
                "last",
                "Конец периода, млн руб.",
                (r) => r.last,
              ),
              numeric<Analysis["season_changes"][number]>(
                "change",
                "Изменение, млн руб.",
                (r) => r.change,
              ),
            ]}
          />
        </div>
      )}
    </Card>
  );
}

export function AgedStockResults({ data }: { data: Analysis }) {
  const last = data.points.at(-1)!;
  return (
    <div className="aged-results module-stack">
      <Classification data={data} />
      <Summary data={data} />
      <Dynamics data={data} />
      <Ages group={company(last)} />
      <Comparison point={last} />
      <Factors data={data} />
      <Details data={data} />
      <Card title="Аналитические выводы">
        <ol>
          {data.conclusions.map((value) => (
            <li key={value}>{value}</li>
          ))}
        </ol>
      </Card>
      <Card title="Методика расчёта">
        <ul>
          {data.method.map((value) => (
            <li key={value}>{value}</li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
