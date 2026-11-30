import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DeliveryGmroiPage, StockKpiPage } from "./DeliveryGmroiPage";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it.each([["Поставки"], ["Поставщики"]])(
  "изменяет фактическое число строк и сохраняет размер страницы: %s",
  { timeout: 15000 },
  async (tab) => {
    const season = {
      id: "sample",
      season: "Сезон",
      exported: "2026-11-25T14:00:00",
    };
    const data = Array.from({ length: 62 }, (_, index) => ({
      id: index,
      kind: "seasonal",
      number: `DOC-${String(index).padStart(2, "0")}`,
      name: `Поставщик ${index}`,
      supplier: `Поставщик ${index}`,
      supplier_code: String(index),
      code: String(index),
      first_receipt: "2026-11-01",
      delivery_ids: [index],
      profit: index,
    }));
    const source = { status: "available", items: [season], issues: [] };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (String(url).endsWith("/seasons")) return Response.json(source);
      const rows = String(url).includes("kind=nos") ? data.slice(0, 53) : data;
      return Response.json({
        source,
        season,
        summaries: {},
        choices: [],
        deliveries: rows,
        suppliers: rows,
        conclusions: [],
        dynamics: [],
      });
    });
    render(<DeliveryGmroiPage jobId={null} />);
    const selectedTab = await screen.findByRole("tab", { name: tab });
    fireEvent.click(selectedTab);
    const activePanel = () => screen.getByRole("tabpanel", { name: tab });
    const actualRows = () =>
      activePanel().querySelectorAll("tbody tr[data-row-key]");
    await waitFor(() => expect(actualRows()).toHaveLength(20));
    const sizePicker = () => within(activePanel()).getByRole("combobox");
    fireEvent.mouseDown(sizePicker());
    fireEvent.click(
      await screen.findByText("50 / page", {
        selector: ".ant-select-item-option-content",
      }),
    );
    await waitFor(() => expect(actualRows()).toHaveLength(50));
    expect(activePanel().querySelector(".ant-pagination-item-3")).toBeNull();
    fireEvent.click(activePanel().querySelector(".ant-pagination-item-2")!);
    await waitFor(() => expect(actualRows()).toHaveLength(12));
    fireEvent.click(screen.getByRole("radio", { name: "NOS" }));
    fireEvent.click(await screen.findByRole("tab", { name: tab }));
    await waitFor(() => expect(actualRows()).toHaveLength(50));
    const profit = within(activePanel()).getByRole("columnheader", {
      name: /Валовая прибыль|^ВП/,
    });
    fireEvent.click(profit);
    fireEvent.click(profit);
    const firstRow = actualRows()[0];
    expect(firstRow.getAttribute("data-row-key")).toMatch(/52$/);
  },
);

it("открывает пять инструментов KPI запаса", () => {
  render(<StockKpiPage />);
  expect(screen.queryByText("Частично реализован")).not.toBeInTheDocument();
  const [open, seasonal, corporate, tim, aged] = screen.getAllByRole("link", {
    name: "Открыть",
  });
  expect(open).toHaveAttribute("href", "#/modules/stock_kpi/delivery_gmroi");
  const arrow = open.querySelector(".anticon-arrow-right");
  expect(arrow?.previousSibling?.textContent?.trim()).toBe("Открыть");
  expect(seasonal).toHaveAttribute(
    "href",
    "#/modules/stock_kpi/seasonal_gmroi",
  );
  expect(corporate).toHaveAttribute(
    "href",
    "#/modules/stock_kpi/corporate_gmroi",
  );
  expect(tim).toHaveAttribute("href", "#/modules/stock_kpi/inventory_months");
  expect(aged).toHaveAttribute("href", "#/modules/stock_kpi/aged_stock");
  expect(
    screen.getByRole("heading", { name: "Доля старого запаса" }),
  ).toBeInTheDocument();
});

it("показывает недоступный источник и оставляет отчёты отключёнными", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    Response.json({
      status: "not_configured",
      message: "Каталог обмена не настроен.",
      items: [],
      issues: [],
    }),
  );
  render(<DeliveryGmroiPage jobId={null} />);
  await waitFor(() =>
    expect(
      screen.getAllByText("Каталог обмена не настроен.").length,
    ).toBeGreaterThan(0),
  );
  expect(screen.getByRole("button", { name: "Скачать Excel" })).toBeDisabled();
});

it.each([
  ["xlsx", "Скачать Excel", false, false],
  ["docx", "Скачать Word", false, false],
  ["xlsx", "Скачать Excel", true, false],
  ["xlsx", "Скачать Excel", false, true],
] as const)(
  "обрабатывает %s через кнопку «%s», ошибка задачи: %s, оба скачивания: %s",
  async (format, button, failed, both) => {
    const season = {
      id: "synthetic",
      version: "fixture-sha",
      season: "Учебный сезон",
      file: "Учебный сезон.json",
      calculated: "2026-09-01",
      exported: "2026-09-01T13:00:00",
      base: "2026-06-01",
      rows: 1,
      schema: 1,
    };
    const source = {
      status: "available",
      message: "Выгрузки доступны.",
      items: [season],
      issues: [
        {
          file: "draft.json",
          code: "invalid_json",
          message: "Повреждённый файл.",
        },
      ],
    };
    const summary = {
      gmroi: null,
      received: 123456,
      sold: 0,
      sell_through: 0.123456,
      revenue: 987654.3,
      cost: 0,
      profit: 0,
      margin: null,
      average_inventory: 234567.891,
      units: 1,
      inventory: 0,
      deliveries: 1,
      suppliers: 1,
    };
    const downloads: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      downloads.push(this.getAttribute("href")!);
    });
    let polls = 0;
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (url, options) => {
        if (options?.method === "POST") return Response.json({ id: "report" });
        if (url === "/api/jobs/report") {
          if (failed)
            return Response.json({
              status: "failed",
              error: { message: "Не удалось создать отчёт." },
            });
          return Response.json(
            ++polls === 1
              ? { status: "running" }
              : {
                  status: "completed",
                  result: {
                    reports: { xlsx: "report.xlsx", docx: "report.docx" },
                  },
                },
          );
        }
        if (String(url).endsWith("/seasons")) return Response.json(source);
        return Response.json({
          source,
          season,
          choices: [{ code: "001", name: "Поставщик" }],
          summaries: String(url).includes("kind=all")
            ? { seasonal: summary, nos: summary }
            : { seasonal: summary },
          total: summary,
          deliveries: [],
          suppliers: [],
          dynamics: [],
          warnings: [],
          conclusions: [
            "Зафиксировано предупреждений качества данных - 1. Источник draft.json: Повреждённый файл.",
          ],
          method: [],
          limits: [],
        });
      });
    const hash = window.location.hash;
    const { container } = render(<DeliveryGmroiPage jobId={null} />);
    expect(await screen.findAllByText("GMROI", { exact: true })).toHaveLength(
      2,
    );
    expect(screen.getAllByText("-").length).toBeGreaterThan(0);
    for (const pattern of [
      /234\s567,89/,
      /123\s456/,
      /987\s654,3$/,
      /12,35\s%/,
    ]) {
      expect(screen.getAllByText(pattern).length).toBeGreaterThan(0);
    }
    expect(
      screen.getByText(
        "Результаты сезонных поставок и партий NOS по выгрузкам 1С.",
      ),
    ).toBeVisible();
    expect(screen.getByText("01.09.2026, 13:00")).toHaveAttribute(
      "datetime",
      season.exported,
    );
    expect(screen.queryByText("Выгрузки доступны.")).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Сформировать комплект|Расчёт на/),
    ).not.toBeInTheDocument();
    expect(container.querySelector(".gmroi-summaries")).toHaveClass(
      "gmroi-summaries-paired",
    );
    expect(screen.getByText(/Источник draft\.json/)).toBeVisible();
    expect(
      screen.queryByRole("tab", { name: "Методика и качество данных" }),
    ).not.toBeInTheDocument();
    const back = screen.getByRole("link", { name: "Вернуться к KPI запаса" });
    expect(back).toHaveAttribute("href", "#/modules/stock_kpi");
    expect(back.querySelector("svg[data-icon='arrow-right']")).not.toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: "Сезонные" }));
    await waitFor(() =>
      expect(
        fetcher.mock.calls.some(([url]) =>
          String(url).includes("kind=seasonal"),
        ),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: button })).toBeEnabled(),
    );
    const download = screen.getByRole("button", { name: button });
    expect(container.querySelector(".gmroi-summaries")).not.toHaveClass(
      "gmroi-summaries-paired",
    );
    fireEvent.click(download);
    fireEvent.click(download);
    if (both)
      fireEvent.click(screen.getByRole("button", { name: "Скачать Word" }));
    expect(downloads).toEqual([]);
    if (failed) {
      expect(
        await screen.findByText("Не удалось создать отчёт."),
      ).toBeVisible();
      expect(downloads).toHaveLength(0);
    } else {
      const formats = both ? ["docx", "xlsx"] : [format];
      await waitFor(
        () =>
          expect([...downloads].sort()).toEqual(
            formats.map(
              (value) =>
                `/api/stock-kpi/delivery-gmroi/runs/report/export/${value}`,
            ),
          ),
        { timeout: 2500 },
      );
    }
    await waitFor(() => expect(download).toBeEnabled());
    expect(window.location.hash).toBe(hash);
    expect(
      fetcher.mock.calls.filter(([, options]) => options?.method === "POST"),
    ).toHaveLength(both ? 2 : 1);
    expect(fetcher).toHaveBeenCalledWith(
      "/api/stock-kpi/delivery-gmroi/runs",
      expect.objectContaining({
        body: JSON.stringify({
          season_id: "synthetic",
          version: "fixture-sha",
          suppliers: [],
          kind: "seasonal",
          format,
        }),
      }),
    );
  },
);
