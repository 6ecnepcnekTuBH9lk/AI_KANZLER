import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { SeasonalGmroiPage } from "./SeasonalGmroiPage";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const endpoint = "/api/stock-kpi/seasonal-gmroi";
const active = {
  id: "a",
  name: "Учебная осенняя коллекция",
  kind: "A",
  year: 2031,
  status: "Готово",
  calculated: "2031-11-03T00:00:00",
  exported: "2031-11-03T09:10:00",
  start: "2031-09-01T00:00:00",
  finished: false,
  version: "hash-a",
  reason: null,
};
const previous = {
  ...active,
  id: "b",
  name: "Учебная летняя коллекция",
  kind: "S",
  exported: "2031-11-03T16:16:00",
  finished: true,
};
const metric = {
  units: -2.5,
  revenue: 1123456,
  cost: 700000,
  profit: 423456,
  margin: 0.25,
};
const point = {
  ...metric,
  step: 1,
  days: 30,
  duration: 30,
  date: "2031-10-01",
  partial: false,
  inventory: 924000,
  inventory_units: 102.5,
  average_inventory: 1001100,
  gmroi: 0.321234,
  realization: 0.123456,
  remaining: null,
  interval: metric,
};
const last = { ...point, step: 2, days: 33, duration: 3, partial: true };
const catalog = {
  status: "available",
  message: "",
  defaults: ["a"],
  items: [active, previous],
  issues: [],
};

function report(ids = ["a"]) {
  return {
    versions: Object.fromEntries(ids.map((id) => [id, "hash-" + id])),
    collections: ids.map((id) => ({
      metadata: id === "a" ? active : previous,
      purchase: { quantity: 125.5, cost: 5120999 },
      summary: last,
      points: [
        { ...point, step: 0, days: 0, duration: 0, gmroi: null },
        point,
        last,
      ],
      warnings: ["Есть закупки без себестоимости"],
      groups: { Одежда: [last] },
      channels: {
        total: [{ ...metric, code: 9, name: "Неопределённый канал", share: 1 }],
        steps: {},
      },
    })),
    comparison: {
      A: [{ days: 30, values: { a: point } }],
      S: [{ days: 30, values: { b: point } }],
    },
    conclusions: [
      "Сравнение по полным шагам.",
      "Предупреждения качества источников: учебная коллекция. Подробности приведены отдельно.",
    ],
    method: [],
    limits: [],
    warnings: ["Выбранные коллекции рассчитаны на разные даты."],
    source_issues: [],
  };
}

async function choosePrevious() {
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Коллекции" }));
  fireEvent.click(
    await screen.findByText(previous.name, {
      selector: ".ant-select-item-option-content",
    }),
  );
  fireEvent.keyDown(screen.getByRole("combobox", { name: "Коллекции" }), {
    key: "Escape",
  });
}

it(
  "показывает источник, форматирует показатели и сохраняет выбор при обновлении",
  { timeout: 15000 },
  async () => {
    const requested: string[][] = [];
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url, options) => {
        if (String(url).endsWith("/collections")) return Response.json(catalog);
        const { ids } = JSON.parse(String(options?.body));
        requested.push(ids);
        return Response.json(report(ids));
      });
    const { container } = render(<SeasonalGmroiPage jobId={null} />);
    const conclusions = await screen.findByText("Аналитические выводы");
    const findings = within(
      conclusions.closest<HTMLElement>(".ant-card")!,
    ).getAllByRole("listitem");
    expect(findings).toHaveLength(2);
    expect(findings.at(-1)).toHaveTextContent(
      "Предупреждения качества источников: Выбранные коллекции рассчитаны на разные даты. Учебная осенняя коллекция: Есть закупки без себестоимости.",
    );
    expect(
      screen.queryByText("Качество данных", { exact: true }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText("Актуальность данных: 03.11.2031, 09:10"),
    ).toBeVisible();
    const summary = screen
      .getByText("Итоговые показатели")
      .closest<HTMLElement>(".ant-card")!;
    expect(within(summary).getByText("0,32")).toBeVisible();
    expect(within(summary).getByText("126")).toBeVisible();
    expect(within(summary).getByText("-3")).toBeVisible();
    expect(within(summary).getByText(/12,35\s%/)).toBeVisible();
    expect(within(summary).getByText("-")).toBeVisible();
    const detail = screen
      .getByText("Детализация коллекций")
      .closest<HTMLElement>(".ant-card")!;
    expect(within(detail).getByText("2 (неполный)")).toBeVisible();
    fireEvent.click(screen.getByRole("tab", { name: "По товарным группам" }));
    expect(
      within(detail).getAllByRole("columnheader", { name: "GMROI группы" })[0],
    ).toBeVisible();
    fireEvent.click(screen.getByRole("tab", { name: "По каналам" }));
    expect(
      within(detail).getByText("Неопределённый канал (9) учтён в итогах."),
    ).toBeVisible();
    await choosePrevious();
    await waitFor(() => expect(requested).toContainEqual(["a", "b"]));
    expect(
      await screen.findByRole("combobox", { name: "Тип сезона" }),
    ).toBeVisible();
    expect(
      screen.getByText("Актуальность данных: 03.11.2031, 16:16"),
    ).toBeVisible();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "Тип сезона" }));
    fireEvent.click(
      await screen.findByText("Весна-Лето", {
        selector: ".ant-select-item-option-content",
      }),
    );
    fireEvent.mouseDown(
      screen.getByRole("combobox", { name: "Показатель графика" }),
    );
    fireEvent.click(
      await screen.findByText("Реализация закупки", {
        selector: ".ant-select-item-option-content",
      }),
    );
    expect(
      await screen.findByRole("img", { name: "Реализация закупки" }),
    ).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Обновить данные" }));
    await waitFor(() =>
      expect(requested.filter((ids) => ids.length === 2)).toHaveLength(2),
    );
    await screen.findByText("Аналитические выводы");
    fireEvent.mouseDown(
      container.querySelector(".gmroi-filters .ant-select-clear")!,
    );
    fireEvent.click(
      container.querySelector(".gmroi-filters .ant-select-clear")!,
    );
    expect(
      await screen.findByText("Выберите одну или несколько коллекций"),
    ).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Обновить данные" }));
    await waitFor(() =>
      expect(
        fetcher.mock.calls.filter(([url]) =>
          String(url).endsWith("/collections"),
        ),
      ).toHaveLength(3),
    );
    expect(
      await screen.findByText("Выберите одну или несколько коллекций"),
    ).toBeVisible();
    expect(screen.queryByText("Итоговые показатели")).not.toBeInTheDocument();
  },
);

it(
  "отбрасывает запоздалый ответ и оставляет параметры на месте при загрузке",
  { timeout: 10000 },
  async () => {
    let resolveFirst!: (value: Response) => void;
    const first = new Promise<Response>((resolve) => {
      resolveFirst = resolve;
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, options) => {
      if (String(url).endsWith("/collections")) return Response.json(catalog);
      const { ids } = JSON.parse(String(options?.body));
      return ids.length === 1
        ? first
        : Response.json({ ...report(ids), conclusions: ["Свежие результаты"] });
    });
    render(<SeasonalGmroiPage jobId={null} />);
    const source = await screen.findByText("Источник и параметры");
    expect(source).toBeVisible();
    expect(
      screen.getByRole("status", { name: "Загрузка аналитики GMROI" }),
    ).toBeVisible();
    await choosePrevious();
    expect(await screen.findByText("Свежие результаты")).toBeVisible();
    resolveFirst(
      Response.json({ ...report(), conclusions: ["Устаревшие результаты"] }),
    );
    await waitFor(() =>
      expect(
        screen.queryByText("Устаревшие результаты"),
      ).not.toBeInTheDocument(),
    );
  },
);

it("показывает проблемы каталога и отключает скачивание без данных", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
    Response.json({
      ...catalog,
      items: [],
      defaults: [],
      status: "invalid_exports",
      message: "Корректных выгрузок нет.",
      issues: [{ file: "fixture.json", message: "Некорректная схема" }],
    }),
  );
  render(<SeasonalGmroiPage jobId={null} />);
  expect(
    await screen.findByText("fixture.json: Некорректная схема"),
  ).toBeVisible();
  expect(screen.getByText("Корректных выгрузок нет.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Скачать Excel" })).toBeDisabled();
});

it(
  "скачивает каждый запрошенный формат из одной операции и открывает сохранённый снимок",
  { timeout: 12000 },
  async () => {
    const exports: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      exports.push(this.getAttribute("href")!);
    });
    const job = {
      module: "seasonal_gmroi",
      status: "completed",
      result: { reports: { xlsx: "report.xlsx", docx: "report.docx" } },
    };
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url) => {
        if (String(url).endsWith("/collections")) return Response.json(catalog);
        if (String(url).endsWith("/analysis")) return Response.json(report());
        if (String(url).endsWith("/runs"))
          return Response.json({ id: "shared" });
        if (String(url).startsWith("/api/jobs/")) return Response.json(job);
        return Response.json({
          ...report(),
          collections: report().collections.map((entry) => ({
            ...entry,
            warnings: [],
          })),
          conclusions: ["Снимок из хранилища"],
          warnings: [],
        });
      });
    const app = render(<SeasonalGmroiPage jobId={null} />);
    await screen.findByText("Аналитические выводы");
    fireEvent.click(screen.getByRole("button", { name: "Скачать Excel" }));
    fireEvent.click(screen.getByRole("button", { name: "Скачать Word" }));
    await waitFor(() =>
      expect(exports.sort()).toEqual([
        endpoint + "/runs/shared/export/docx",
        endpoint + "/runs/shared/export/xlsx",
      ]),
    );
    for (const [, request] of fetcher.mock.calls.filter(([url]) =>
      String(url).endsWith("/runs"),
    )) {
      expect(JSON.parse(String(request?.body)).versions).toEqual({
        a: "hash-a",
      });
    }
    fetcher.mockClear();
    app.rerender(<SeasonalGmroiPage jobId="shared" />);
    expect(await screen.findByText("Снимок из хранилища")).toBeVisible();
    expect(
      screen.queryByText(/^Предупреждения качества источников:/),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Скачать Word" })).toHaveAttribute(
      "href",
      endpoint + "/runs/shared/export/docx",
    );
    expect(
      fetcher.mock.calls.every(
        ([url]) => !String(url).endsWith("/collections"),
      ),
    ).toBe(true);
  },
);
