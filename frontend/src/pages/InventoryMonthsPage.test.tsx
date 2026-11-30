import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { InventoryMonthsPage } from "./InventoryMonthsPage";
import {
  modeledGoal,
  total,
  type Analysis,
  type Group,
  type Source,
} from "./inventoryMonths";

vi.mock("recharts", () => ({
  ResponsiveContainer: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  LineChart: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  CartesianGrid: () => null,
  XAxis: () => null,
  YAxis: () => null,
  Tooltip: () => null,
  ReferenceArea: ({ y1, y2, x1 }: { y1: number; y2: number; x1?: string }) => (
    <span data-testid="target-band" data-start={x1}>
      {y1}-{y2}
    </span>
  ),
  ReferenceLine: ({ x }: { x: string }) => (
    <span data-testid="base-marker">{x}</span>
  ),
  Line: ({ dataKey, stroke }: { dataKey: string; stroke: string }) => (
    <span data-testid={"line-" + dataKey} style={{ color: stroke }} />
  ),
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const endpoint = "/api/stock-kpi/inventory-months";
const source: Source = {
  available: true,
  first: "2031-01-01",
  last: "2031-02-01",
  dates: ["2031-01-01", "2031-02-01"],
  exported: "2031-02-08T11:17:00",
  version: "sample",
  schema_version: 2,
  min_reduction: 15,
  max_reduction: 20,
};
const goal = { base: 10, low: 8, high: 8.5, status: "В цели", change: -0.18 };
const group: Group = {
  name: total,
  stock: 8200000,
  quantity: 1000,
  share: 1,
  tim3: 8.2,
  tim6: 8.2,
  monthly3: 1000000,
  monthly6: 1000000,
  sales3: 3000000,
  sales6: 6000000,
  sold3: 100,
  sold6: 200,
  warehouse_cost: 8000000,
  warehouse_quantity: 900,
  commission_cost: 200000,
  commission_quantity: 100,
  missing_stock_count: 0,
  missing_sales_count3: 0,
  missing_sales_count6: 0,
  unknown_count3: 0,
  unknown_count6: 0,
  goals: { 3: goal, 6: goal },
  channels: [],
};
const scenario = {
  stock_range: [8000000, 8500000] as [number, number],
  sales_range: null,
  stock_change: null,
  sales_change: null,
  stock_rate: null,
  sales_rate: null,
  message: "Достаточный запас",
};
const data: Analysis = {
  source: { ...source, base: source.first },
  period: { first: source.first, last: source.last },
  points: source.dates.map((date) => ({
    date,
    groups: ["Аксессуары", "Обувь и аксессуары для обуви", "Одежда", total].map(
      (name) => ({ ...group, name }),
    ),
    types: [
      {
        ...group,
        name: "Проверочный вид",
        id: "synthetic",
        group: "Аксессуары",
        tim3: null,
        issues: ["Диагностика"],
        absent_first: false,
        change: 0,
      },
    ],
  })),
  scenarios: { 3: scenario, 6: scenario },
  factors: {
    3: {
      stock: -0.5,
      sales: 0.2,
      total: -0.3,
      stock_change: -5000,
      sales_change: 4000,
      stock_rate: -0.1,
      sales_rate: 0.1,
    },
    6: null,
  },
  structure: { up: [], down: [] },
  conclusions: [
    "Типовой вывод",
    "Предупреждения качества источников: типовая проверка.",
  ],
  method: ["Методика"],
  limits: ["Ограничение"],
};

async function choose(label: string, value: string) {
  const select = screen.getByRole("combobox", { name: label });
  fireEvent.focus(select);
  fireEvent.mouseDown(select);
  const dropdown = await waitFor(() => {
    expect(select).toHaveAttribute("aria-expanded", "true");
    const listbox = document.getElementById(
      select.getAttribute("aria-controls")!,
    );
    const popup = listbox?.closest<HTMLElement>(".ant-select-dropdown");
    expect(popup).toBeTruthy();
    return popup!;
  });
  fireEvent.click(
    await within(dropdown).findByText(value, {
      selector: ".ant-select-item-option-content",
    }),
  );
  fireEvent.keyDown(select, { key: "Escape" });
}

it("сохраняет базу при смене периода и обновлении и предупреждает о её исчезновении", async () => {
  let catalog = source;
  type Dates = Analysis["period"] & { base: string };
  const requests: Dates[] = [];
  let finishOld: ((response: Response) => void) | undefined;
  const response = ({ first, last, base }: Dates) =>
    Response.json({
      ...data,
      period: { first, last },
      source: { ...catalog, base },
      points: catalog.dates
        .filter((date) => date >= first && date <= last)
        .map((date) => ({ ...data.points[0], date })),
    });
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    if (url === endpoint + "/source") return Response.json(catalog);
    const dates: Dates = JSON.parse(String(init?.body));
    requests.push(dates);
    if (requests.length === 1)
      return new Promise((resolve) => {
        finishOld = resolve;
      });
    return response(dates);
  });
  render(<InventoryMonthsPage jobId={null} />);
  const loader = screen.getByRole("status", { name: "Загрузка аналитики" });
  expect(loader).toHaveClass("gmroi-loading");
  expect(loader.closest(".ant-card")).toBeNull();
  await waitFor(() => expect(requests).toHaveLength(1));
  await choose("Базовая дата", "02.2031");
  expect(await screen.findByTestId("base-marker")).toHaveTextContent("02.2031");
  expect(screen.getByTestId("target-band")).toHaveAttribute(
    "data-start",
    "02.2031",
  );
  await act(async () => finishOld?.(response(requests[0])));
  expect(screen.getByTestId("base-marker")).toHaveTextContent("02.2031");

  await choose("Начало периода", "02.2031");
  await waitFor(() => expect(requests.at(-1)?.first).toBe(source.last));
  await choose("Базовая дата", "01.2031");
  await waitFor(() =>
    expect(requests.at(-1)).toEqual({
      first: source.last,
      last: source.last,
      base: source.first,
    }),
  );
  catalog = {
    ...source,
    dates: [...source.dates, "2031-03-01"],
    last: "2031-03-01",
    version: "next",
  };
  fireEvent.click(screen.getByRole("button", { name: "Обновить данные" }));
  await waitFor(() => expect(requests).toHaveLength(5));
  expect(requests.at(-1)).toEqual({
    first: source.last,
    last: source.last,
    base: source.first,
  });

  catalog = {
    ...catalog,
    first: source.last,
    dates: catalog.dates.slice(1),
    version: "moved",
  };
  fireEvent.click(screen.getByRole("button", { name: "Обновить данные" }));
  expect(
    await screen.findByText(
      "Базовая дата 01.2031 отсутствует в новой выгрузке. Теперь выбрана 02.2031.",
    ),
  ).toBeVisible();
  await waitFor(() =>
    expect(requests.at(-1)).toEqual({
      first: source.last,
      last: source.last,
      base: source.last,
    }),
  );
});

it("показывает полный период и независимую базу, переключает целевой диапазон через легенду", async () => {
  const fetch = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async (url) => {
      if (url === endpoint + "/source") return Response.json(source);
      if (url === endpoint + "/analysis") return Response.json(data);
      throw Error(String(url));
    });
  render(<InventoryMonthsPage jobId={null} />);
  expect(
    screen.getByRole("link", { name: "Вернуться к KPI запаса" }),
  ).toHaveAttribute("href", "#/modules/stock_kpi");
  expect(
    await screen.findByText("Доступный период: 01.2031 - 02.2031"),
  ).toBeInTheDocument();
  await screen.findByRole("columnheader", { name: "01.01.2031" });
  expect(
    screen.getByRole("combobox", { name: "Базовая дата" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("columnheader", { name: "01.02.2031" }),
  ).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith(
    endpoint + "/analysis",
    expect.objectContaining({
      body: JSON.stringify({
        first: source.first,
        last: source.last,
        base: source.first,
      }),
    }),
  );
  expect(screen.getByTestId("target-band")).toHaveTextContent("8-8.5");
  const legend = within(screen.getByRole("group", { name: "Линии графика" }));
  for (const name of [
    "Аксессуары",
    "Обувь и аксессуары для обуви",
    "Одежда",
    total,
  ]) {
    const checkbox = legend.getByRole("checkbox", { name });
    const label = checkbox.closest("label")!;
    const swatch = label.querySelector(".tim-legend-swatch");
    expect(swatch).toHaveStyle({
      backgroundColor: screen.getByTestId("line-" + name).style.color,
    });
    expect(label.querySelector(".tim-legend-key")).toHaveTextContent("-");
  }
  expect(screen.queryByText(/· Целевой диапазон:/)).toBeNull();
  fireEvent.click(legend.getByRole("checkbox", { name: total }));
  expect(screen.queryByTestId("target-band")).toBeNull();
  expect(screen.queryByTestId("line-" + total)).toBeNull();
  fireEvent.click(legend.getByRole("checkbox", { name: "Одежда" }));
  fireEvent.click(legend.getByRole("checkbox", { name: "Аксессуары" }));
  expect(screen.getByTestId("target-band")).toBeInTheDocument();
  expect(screen.getByText("Динамика TIM")).toBeInTheDocument();
  expect(screen.getByText(/Вклад изменения запаса/)).toBeInTheDocument();
  const warning = screen.getByText(/Предупреждения качества источников/);
  expect(warning).toBe(warning.parentElement?.lastElementChild);
});

it("показывает одинаковые блоки TIM в одной колонке и семь остальных показателей в другой", async () => {
  const result = {
    ...data,
    points: data.points.map((point) => ({
      ...point,
      groups: point.groups.map((item) => ({ ...item, tim3: 1, tim6: 8.42 })),
    })),
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    Response.json(url === endpoint + "/source" ? source : result),
  );
  render(<InventoryMonthsPage jobId={null} />);
  const heading = await screen.findByText("Итоговые показатели");
  const card = heading.closest<HTMLElement>(".ant-card")!;
  const summary = within(card);
  expect(summary.queryByText(/Расчётных точек|На 01\./)).toBeNull();
  expect(card).not.toHaveTextContent("мес.");
  const windows = card.querySelector(".tim-summary-windows")!;
  expect(
    within(windows as HTMLElement)
      .getAllByRole("heading")
      .map((node) => node.textContent),
  ).toEqual(["TIM3", "TIM6"]);
  expect(
    [...windows.querySelectorAll(".tim-summary-value")].map(
      (node) => node.textContent,
    ),
  ).toEqual(["1 месяц", "8,42 месяца"]);
  expect(summary.getAllByText(/База: 10 месяцев/)).toHaveLength(2);
  expect(
    [...card.querySelectorAll(".ant-descriptions-item-label")].map((node) =>
      node.textContent?.replace(/:$/, ""),
    ),
  ).toEqual([
    "Стоимость запаса",
    "Количество запаса, шт.",
    "Запас на складах",
    "Запас у комиссионеров",
    "Доля комиссионного запаса",
    "Среднемесячные продажи за 3 месяца",
    "Среднемесячные продажи за 6 месяцев",
  ]);
});

it("открывает анализ по видам, применяет локальный поиск и показывает сценарии", async () => {
  const fetch = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async (url) =>
      Response.json(url === endpoint + "/source" ? source : data),
    );
  render(<InventoryMonthsPage jobId={null} />);
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Скачать Excel" })).toBeEnabled(),
  );
  expect(screen.getByRole("button", { name: "Скачать Word" })).toBeEnabled();
  fireEvent.click(screen.getByRole("tab", { name: "По каналам продаж" }));
  expect(
    screen.getByRole("columnheader", { name: "Канал продаж" }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "По видам номенклатуры" }));
  expect(screen.getByText("Проверочный вид")).toBeInTheDocument();
  fireEvent.change(
    screen.getByRole("textbox", { name: "Поиск по виду номенклатуры" }),
    { target: { value: "другое" } },
  );
  expect(screen.queryByText("Проверочный вид")).toBeNull();
  expect(screen.getByText("Изменение товарного запаса")).toBeInTheDocument();
  expect(screen.getByText("Сценарии достижения цели")).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("классифицирует моделируемый TIM на числовых границах даже на базовую дату", () => {
  const base = { ...goal, status: "База" };
  expect(modeledGoal(8, base).status).toBe("В цели");
  expect(modeledGoal(8.5, base).status).toBe("В цели");
  expect(modeledGoal(8.51, base).status).toBe("Не достигнута");
  expect(modeledGoal(7.99, base).status).toBe("Сильнее цели");
  expect(modeledGoal(null, base).status).toBe("Не определён");
});
