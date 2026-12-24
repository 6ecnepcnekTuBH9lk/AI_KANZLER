import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import { HistoryPage } from "./HistoryPage";

const operation = {
  id: "saved",
  title: "Сохранённый график",
  module: "shipment_schedule",
  status: "awaiting_review",
  created_at: "2026-11-20T08:00:00Z",
  files: [],
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it(
  "называет отчеты по расширению и языку и сохраняет действия старых операций",
  { timeout: 15000 },
  async () => {
    const completed = { ...operation, status: "completed" };
    const fixtures = [
      {
        job: { ...completed, output_name: "график.XLSM" },
        downloads: { Excel: "/api/shipment-schedule/runs/saved/export" },
      },
      {
        job: {
          ...completed,
          id: "old-word",
          title: "Старый GMROI",
          module: "delivery_gmroi",
          result: { reports: { docx: "отчёт.docx" } },
        },
        downloads: {
          Word: "/api/stock-kpi/delivery-gmroi/runs/old-word/export/docx",
        },
      },
      {
        job: {
          ...completed,
          id: "pair",
          title: "Комплект GMROI",
          module: "delivery_gmroi",
          result: { reports: { xlsx: "отчёт.xlsx", docx: "отчёт.docx" } },
        },
        downloads: {
          Excel: "/api/stock-kpi/delivery-gmroi/runs/pair/export/xlsx",
          Word: "/api/stock-kpi/delivery-gmroi/runs/pair/export/docx",
        },
      },
      {
        job: {
          ...completed,
          id: "languages",
          title: "Два языка",
          module: "order_invoice_reconciliation",
          result: { reports: { ru: "отчёт.xlsx", en: "report.xlsx" } },
        },
        downloads: {
          "Excel RU":
            "/api/order-invoice-reconciliation/runs/languages/export/ru",
          "Excel EN":
            "/api/order-invoice-reconciliation/runs/languages/export/en",
        },
      },
      {
        job: {
          ...completed,
          id: "word-ru",
          title: "Только русский",
          module: "shipment_documents",
          result: { reports: { ru: "отчёт.docx" } },
        },
        downloads: {
          "Word RU": "/api/shipment-documents/runs/word-ru/export/ru",
        },
      },
      {
        job: {
          ...completed,
          id: "pdf",
          title: "Другой формат",
          output_name: "report.pdf",
        },
        downloads: { PDF: "/api/shipment-schedule/runs/pdf/export" },
      },
      {
        job: {
          ...completed,
          id: "failed",
          title: "Ошибка",
          status: "failed",
          output_name: "report.xlsx",
        },
        downloads: {},
      },
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      Response.json({
        items: fixtures.map(({ job }) => job),
        total: fixtures.length,
      }),
    );
    const { container } = render(
      <ConfigProvider theme={{ token: { motion: false } }}>
        <AntApp>
          <HistoryPage onCleared={vi.fn()} />
        </AntApp>
      </ConfigProvider>,
    );
    const openLinks = await waitFor(() => {
      const links = [
        ...container.querySelectorAll(".operation-actions a[aria-label]"),
      ];
      expect(links).toHaveLength(fixtures.length);
      return links;
    });
    for (const { job, downloads } of fixtures) {
      const open = openLinks.find(
        (link) => link.getAttribute("aria-label") === `Открыть: ${job.title.replaceAll("ё", "е").replaceAll("Ё", "Е")}`,
      );
      expect(open).toBeDefined();
      const links = [
        ...open!.closest(".operation-actions")!.querySelectorAll("a"),
      ].filter((link) => link !== open);
      expect(
        Object.fromEntries(
          links.map((link) => [link.textContent, link.getAttribute("href")]),
        ),
      ).toEqual(downloads);
      for (const link of links) {
        expect(
          link.querySelector('svg[data-icon="download"]'),
        ).toBeInTheDocument();
      }
    }
  },
);

async function openHistory(
  onCleared = vi.fn<(deletedIds: string[]) => void>(),
) {
  render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <AntApp>
        <HistoryPage onCleared={onCleared} />
      </AntApp>
    </ConfigProvider>,
  );
  await screen.findAllByRole("link", { name: "Открыть: Сохраненный график" });
  fireEvent.click(screen.getByRole("button", { name: "Очистить историю" }));
  return screen.findByRole("dialog", { name: "Очистить всю историю операций и удалить связанные результаты?" });
}

it(
  "отмена и ошибка очистки сохраняют строки истории",
  { timeout: 15000 },
  async () => {
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (_, options) =>
        options?.method === "DELETE"
          ? Response.json(
              { message: "База временно недоступна." },
              { status: 500 },
            )
          : Response.json({ items: [operation], total: 1 }),
      );
    const dialog = await openHistory();
    fireEvent.click(within(dialog).getByRole("button", { name: "Отмена" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(
      fetcher.mock.calls.some(([, options]) => options?.method === "DELETE"),
    ).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Очистить историю" }));
    fireEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Очистить историю",
      }),
    );
    expect(
      await screen.findByText(
        "Не удалось очистить историю. База временно недоступна.",
      ),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Открыть: Сохраненный график" }),
    ).toBeVisible();
    await waitFor(() => expect(screen.getByRole("dialog")).toBeVisible());
  },
);

it(
  "очищает историю после подтверждения и сохраняет активное задание",
  { timeout: 15000 },
  async () => {
    const active = {
      ...operation,
      id: "active",
      status: "running",
      title: "Активный график",
    };
    let items = [operation, active];
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (_, options) => {
        if (options?.method === "DELETE") {
          items = [active];
          return Response.json({
            deleted: 1,
            deleted_ids: ["saved"],
            active: 1,
          });
        }
        return Response.json({ items, total: items.length });
      });
    const onCleared = vi.fn<(deletedIds: string[]) => void>();
    const dialog = await openHistory(onCleared);
    expect(screen.queryByText("Удалить операции и результаты")).toBeNull();
    expect(
      within(dialog).getByText(
        /включая ранее скрытые/,
      ),
    ).toBeInTheDocument();
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Очистить историю" }),
    );
    expect(
      await screen.findByText(
        "Удалено операций: 1. Активные задания (1) остались в истории.",
      ),
    ).toBeVisible();
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(
      await screen.findByRole("link", { name: "Открыть: Активный график" }),
    ).toBeVisible();
    expect(
      screen.queryByRole("link", { name: "Открыть: Сохраненный график" }),
    ).not.toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledWith("/api/journals/general", expect.objectContaining({ method: "DELETE", body: '{"all":true}' }));
    expect(onCleared).toHaveBeenCalledWith(["saved"]);
  },
);

it("сохраняет выбор на страницах и удаляет только выбранные строки журнала", async () => {
  let items = Array.from({ length: 26 }, (_, i) => ({ ...operation, status: "completed", id: String(i) }));
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (_, options) => {
    if (options?.method === "DELETE") {
      items = items.filter(row => !["0", "25"].includes(row.id));
      return Response.json({ deleted: 2 });
    }
    return Response.json({ items, total: items.length });
  });
  render(<AntApp><HistoryPage onCleared={vi.fn()} /></AntApp>);
  await screen.findByLabelText("Выбрать запись 1");
  const title = "Выбрать все операции текущей страницы";
  expect(screen.getByText("Удалить выбранные").closest("button")).toBeDisabled();
  fireEvent.click(screen.getByLabelText("Выбрать запись 1"));
  expect(within(document.querySelector("thead")!).getByLabelText(title)).toBePartiallyChecked();
  fireEvent.click(screen.getByTitle("2"));
  fireEvent.click(within(document.querySelector("thead")!).getByLabelText(title));
  fireEvent.click(screen.getByText("Удалить выбранные (2)"));
  const confirmation = await screen.findByRole("dialog", { name: "Удалить выбранные операции и их результаты (2)?" });
  fireEvent.click(within(confirmation).getByRole("button", { name: "Удалить" }));
  await screen.findByText("Удалено записей истории: 2");
  expect(fetcher).toHaveBeenCalledWith("/api/journals/general", expect.objectContaining({
    body: JSON.stringify({ ids: ["0", "25"] }),
  }));
  await waitFor(() => expect(screen.getAllByLabelText(/Выбрать запись/)).toHaveLength(24));
}, 25000);
