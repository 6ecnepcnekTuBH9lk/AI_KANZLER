import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { CorporateGmroiPage } from "./CorporateGmroiPage";
import {
  gmroi,
  preservePeriod,
  type Analysis,
  type Period,
  type Point,
  type Source,
} from "./corporateGmroi";

vi.mock("recharts", () => ({
  ResponsiveContainer: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  LineChart: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  CartesianGrid: () => null,
  Tooltip: () => null,
  XAxis: () => null,
  YAxis: () => null,
  ReferenceLine: ({ y }: { y: number }) => (
    <span data-testid="goal-line">{y}</span>
  ),
  Line: ({ name, hide }: { name: string; hide?: boolean }) =>
    hide ? null : <span data-testid={"line-" + name} />,
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const endpoint = "/api/stock-kpi/corporate-gmroi";
const dates = ["2030-01-01", "2030-02-01", "2030-03-01"];
const source: Source = {
  available: true,
  dates,
  first: dates[0],
  last: dates[2],
  exported: "2030-03-09T12:17:30",
  version: "version",
  target: 2.8,
  schema_version: 1,
};
const sales = {
  quantity: -2.5,
  revenue: 4400000,
  net_revenue: 3900000,
  cost: 1601000,
  returns: -15000,
  profit: 2799000,
  margin: 2799 / 4400,
};
const company = {
  ...sales,
  gmroi: 2.799,
  average_inventory: 1000000,
  inventory: 1340000,
};
const stock = {
  warehouse_quantity: 43.5,
  warehouse_cost: 1000,
  consignment_quantity: -0.5,
  consignment_cost: 60,
  quantity: 43,
  cost: 1060,
  missing_positions: 1,
  warehouse_missing: -1,
  consignment_missing: 0,
};
const point: Point = {
  date: dates[2],
  start: "2029-03-01",
  company,
  groups: [
    {
      ...company,
      name: "Аксессуары",
      gmroi: null,
      profit_share: 1,
      inventory_share: 1,
    },
  ],
  goal: {
    achieved: false,
    deviation: -0.001,
    execution: 2.799 / 2.8,
    required_profit: 2800000,
    profit_shortfall: 1000,
    profit_growth: 1000 / 2799000,
    allowed_inventory: 2799000 / 2.8,
    inventory_excess: 1000000 - 2799000 / 2.8,
    inventory_reduction: 0.00036,
  },
  months: [{ ...sales, date: "2029-03-01" }],
  stocks: [
    {
      ...stock,
      date: "2029-03-01",
      groups: [{ ...stock, name: "Аксессуары" }],
    },
  ],
  channels: [
    { ...sales, name: "Неопределённый канал", code: 9, revenue_share: 1 },
  ],
};
const changes = { absolute: null, relative: null };
const period = { first: source.first, last: source.last };
const warning = "Предупреждения качества источников: тестовые данные.";

function report(
  value: Period,
  current = source,
  conclusion = "Учебный вывод",
): Analysis {
  return {
    source: current,
    period: value,
    points: current.dates
      .filter((d) => value.first <= d && d <= value.last)
      .map((date) => ({ ...point, date })),
    changes: {
      gmroi: changes,
      profit: changes,
      revenue: changes,
      margin: changes,
      average_inventory: changes,
    },
    factors:
      value.first === value.last
        ? null
        : {
            profit: 0.1,
            inventory: -0.07,
            total: 0.03,
            profit_share: null,
            inventory_share: null,
          },
    pace: {
      monthly: 0.015,
      intervals: 2,
      months_to_target: 1,
      estimated_date: "2030-04-01",
    },
    conclusions: [conclusion, warning],
    sensitivities: ["Условный сценарий"],
    method: ["Расчёт за 12 месяцев."],
    limits: [],
  };
}

async function choose(label: string, month: string) {
  const select = screen.getByRole("combobox", { name: label });
  fireEvent.mouseDown(select);
  fireEvent.click(
    await screen.findByText(month, {
      selector: ".ant-select-item-option-content",
    }),
  );
  fireEvent.keyDown(select, { key: "Escape" });
}

it(
  "форматирует значения и синхронизирует графики, таблицы, вкладки и калькулятор",
  { timeout: 20000 },
  async () => {
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url, options) => {
        if (String(url) === endpoint + "/source") return Response.json(source);
        return Response.json(report(JSON.parse(String(options?.body))));
      });
    render(<CorporateGmroiPage jobId={null} />);
    expect(
      await screen.findByText("Актуальность данных: 09.03.2030, 12:17"),
    ).toBeVisible();
    expect(await screen.findByText("2,799 · Ниже цели")).toBeVisible();
    expect(screen.getByTestId("goal-line")).toHaveTextContent("2.8");
    const dynamics = within(
      screen
        .getByText("Динамика корпоративного GMROI", { exact: true })
        .closest<HTMLElement>(".ant-card")!,
    );
    expect(
      dynamics.getByRole("columnheader", { name: "01.01.2030" }),
    ).toBeVisible();
    expect(dynamics.getByText("Отклонение итога от цели")).toBeVisible();
    fireEvent.click(dynamics.getByRole("button", { name: "Аксессуары" }));
    expect(dynamics.queryByTestId("line-Аксессуары")).not.toBeInTheDocument();
    fireEvent.click(dynamics.getByRole("radio", { name: "Валовая прибыль" }));
    expect(dynamics.queryByTestId("goal-line")).not.toBeInTheDocument();
    expect(
      dynamics.queryByText("Отклонение итога от цели"),
    ).not.toBeInTheDocument();
    expect(screen.getByText("Увеличение валовой прибыли")).toBeVisible();
    expect(screen.getByText("Снижение среднего запаса")).toBeVisible();
    expect(screen.getByText("Вклад изменения прибыли")).toBeVisible();
    fireEvent.click(screen.getByRole("tab", { name: "По каналам" }));
    expect(await screen.findByText("Неопределённый канал")).toBeVisible();
    fireEvent.click(screen.getByRole("tab", { name: "По месяцам" }));
    expect(
      await screen.findByRole("columnheader", { name: "Месяц продаж" }),
    ).toBeVisible();
    fireEvent.click(screen.getByRole("tab", { name: "Запасы" }));
    expect(
      await screen.findByRole("combobox", { name: "Группа запасов" }),
    ).toBeVisible();
    const findings = within(
      screen
        .getByText("Аналитические выводы")
        .closest<HTMLElement>(".ant-card")!,
    );
    expect(findings.getAllByRole("listitem").at(-1)).toHaveTextContent(warning);
    expect(
      screen.queryByText("Качество данных", { exact: true }),
    ).not.toBeInTheDocument();
    const control = screen.getByRole("slider", {
      name: "Снижение среднего запаса, %",
    });
    fireEvent.keyDown(control, { key: "End", keyCode: 35 });
    expect(control).toHaveAttribute("aria-valuenow", "20");
    expect(screen.getByText("Цель достигнута", { exact: true })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Сбросить параметры" }));
    expect(control).toHaveAttribute("aria-valuenow", "0");
    expect(
      fetcher.mock.calls.filter(([url]) => String(url).endsWith("/analysis")),
    ).toHaveLength(1);
    expect(
      fetcher.mock.calls.some(([url]) => String(url).endsWith("/runs")),
    ).toBe(false);
  },
);

it(
  "игнорирует устаревший анализ и сохраняет явно выбранную дату при обновлении",
  { timeout: 20000 },
  async () => {
    let catalog = source;
    let finishOld: ((response: Response) => void) | undefined;
    const requests: Period[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, options) => {
      if (String(url).endsWith("/source")) return Response.json(catalog);
      const selection = JSON.parse(String(options?.body));
      requests.push(selection);
      if (requests.length === 1)
        return new Promise((resolve) => {
          finishOld = resolve;
        });
      return Response.json(report(selection, catalog, "Актуальный результат"));
    });
    render(<CorporateGmroiPage jobId={null} />);
    await screen.findByText("Актуальность данных: 09.03.2030, 12:17");
    await waitFor(() => expect(requests).toEqual([period]));
    await choose("Начало периода", "03.2030");
    expect(await screen.findByText("Актуальный результат")).toBeVisible();
    expect(
      screen.getByText("Для разложения нужны две даты с определённым GMROI."),
    ).toBeVisible();
    finishOld?.(Response.json(report(period, source, "Устаревший результат")));
    expect(screen.queryByText("Устаревший результат")).not.toBeInTheDocument();
    catalog = {
      ...source,
      dates: [...dates, "2030-04-01"],
      last: "2030-04-01",
      version: "next",
    };
    fireEvent.click(screen.getByRole("button", { name: "Обновить данные" }));
    await waitFor(() =>
      expect(requests.at(-1)).toEqual({ first: dates[2], last: dates[2] }),
    );
    await choose("Конец периода", "04.2030");
    await waitFor(() =>
      expect(requests.at(-1)).toEqual({ first: dates[2], last: "2030-04-01" }),
    );
  },
);

it(
  "скачивает оба формата из одного комплекта и показывает сохранённую операцию",
  { timeout: 20000 },
  async () => {
    const payloads: unknown[] = [];
    const received: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      received.push(this.pathname);
    });
    const job = {
      module: "corporate_gmroi",
      id: "saved",
      status: "completed",
      progress: 100,
      created_at: "2030-01-01T00:00:00Z",
      result: { reports: { xlsx: "a.xlsx", docx: "a.docx" } },
    };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, options) => {
      const path = String(url);
      if (path.endsWith("/source")) return Response.json(source);
      if (path.endsWith("/analysis") || path.endsWith("/runs/saved"))
        return Response.json(report(period));
      if (path.endsWith("/runs")) {
        payloads.push(JSON.parse(String(options?.body)));
        return Response.json({ id: "saved" }, { status: 202 });
      }
      return Response.json(job);
    });
    const view = render(<CorporateGmroiPage jobId={null} />);
    expect(await screen.findByText("Учебный вывод")).toBeVisible();
    fireEvent.keyDown(
      screen.getByRole("slider", { name: "Снижение среднего запаса, %" }),
      { key: "End", keyCode: 35 },
    );
    fireEvent.click(screen.getByRole("button", { name: "Скачать Excel" }));
    fireEvent.click(screen.getByRole("button", { name: "Скачать Word" }));
    await waitFor(() =>
      expect(received.sort()).toEqual([
        endpoint + "/runs/saved/export/docx",
        endpoint + "/runs/saved/export/xlsx",
      ]),
    );
    expect(payloads).toEqual([
      { ...period, version: source.version, format: "xlsx" },
      { ...period, version: source.version, format: "docx" },
    ]);
    view.rerender(<CorporateGmroiPage jobId="saved" />);
    expect(
      await screen.findByRole("link", { name: "Скачать Excel" }),
    ).toHaveAttribute("href", endpoint + "/runs/saved/export/xlsx");
    expect(await screen.findByText("Учебный вывод")).toBeVisible();
  },
);

it("отключает отчёты при недоступной или изменившейся выгрузке", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
    Response.json({
      available: false,
      code: "missing_file",
      message: "Нет GMROI.json",
    }),
  );
  render(<CorporateGmroiPage jobId={null} />);
  expect(await screen.findByText("Нет GMROI.json")).toBeVisible();
  expect(screen.getByRole("button", { name: "Скачать Excel" })).toBeDisabled();
  fetcher.mockImplementation(async (url) =>
    Response.json(
      String(url).endsWith("/source")
        ? source
        : report(period, { ...source, version: "other" }),
    ),
  );
  fireEvent.click(screen.getByRole("button", { name: "Обновить данные" }));
  expect(await screen.findByText(/Выгрузка изменилась/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Скачать Word" })).toBeDisabled();
});

it("ограничивает выбор доступными датами и не маскирует близость к цели округлением", () => {
  const narrower = { ...source, first: dates[1], dates: dates.slice(1) };
  expect(
    preservePeriod({ first: dates[0], last: dates[0] }, source, narrower),
  ).toEqual({ first: dates[1], last: dates[1] });
  expect(preservePeriod(period, source, narrower)).toEqual({
    first: dates[1],
    last: dates[2],
  });
  expect(gmroi(2.799, 2.8)).toBe("2,799");
  expect(gmroi(null, 2.8)).toBe("-");
});
