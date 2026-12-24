import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp } from "antd";
import { afterEach, expect, it, vi } from "vitest";
import { chooseFullDownload, openSource, sourceFixture } from "./marketplaceTestFixtures";
import OzonPage from "./OzonPage";

const prefix = "/api/ozon";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function page() {
  render(<AntApp><OzonPage jobId={null} /></AntApp>);
}

it("показывает отсутствующий API-ключ и сохраняет доступ к технической истории", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    if (url === "/api/catalog-automation/connectors/ozon") return Response.json([
      sourceFixture("ozon", "products", "Каталог товаров", { available: false }),
    ]);
    if (url === prefix + "/availability") return Response.json({ enabled: true });
    if (url === prefix + "/status") return Response.json({
      configured: false, client_id_configured: true, api_key_configured: false,
      start: "2026-12-03", end: "2026-12-09", last_connection: null,
    });
    return Response.json({ items: [], total: 0 });
  });
  page();
  expect(await screen.findByText("Реквизиты не обнаружены")).toBeVisible();
  expect(screen.getByText("API-ключ Ozon", { exact: true })).toBeVisible();
  expect(screen.getByRole("button", { name: "Проверить подключение" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Получить все доступные данные" })).toBeDisabled();
  expect(await screen.findByText("Сохраненных операций пока нет")).toBeVisible();
  expect(fetcher.mock.calls.every(([url]) => String(url).startsWith(prefix) || url === "/api/catalog-automation/connectors/ozon")).toBe(true);
});

it("передает календарный период Ozon и показывает обе строки состояния", async () => {
  const payloads: unknown[] = [];
  const details = {
    status: "completed", created_at: "2026-12-10T07:00:00Z",
    finished_at: "2026-12-10T07:00:03Z", progress: 100, message: "Готово",
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, options) => {
    if (url === "/api/catalog-automation/connectors/ozon") return Response.json([
      sourceFixture("ozon", "products", "Каталог товаров"),
      sourceFixture("ozon-finance", "finance", "Финансовые начисления"),
      sourceFixture("ozon-stocks_ozon", "stocks_ozon", "Остатки на складах Ozon"),
      sourceFixture("ozon-stocks", "stocks", "Остатки товаров"),
      sourceFixture("ozon-stocks_seller", "stocks_seller", "Остатки на складах продавца"),
      sourceFixture("ozon-postings", "realization_postings", "Позаказный отчет о реализации", { schedule: null }),
    ]);
    if (url === prefix + "/availability") return Response.json({ enabled: true });
    if (url === prefix + "/status") return Response.json({
      configured: true, start: "2026-11-01", end: "2026-11-30", last_connection: null,
    });
    if (url === prefix + "/connection") return Response.json({ id: "check" });
    if (url === prefix + "/downloads") {
      payloads.push(JSON.parse(String(options?.body)));
      return Response.json({ id: "export" });
    }
    if (url === prefix + "/jobs/check") return Response.json({
      ...details, id: "check", result: {
        kind: "connection", outcome: "complete", roles: ["Read only"], key_state: "expiring",
        expires_at: "2026-12-14T10:00:00Z", categories: {
          authorization: { code: "connected", message: "Реквизиты подтверждены.", http_status: 200,
            checked_at: "2026-12-10T07:00:03Z" },
        },
      },
    });
    if (url === prefix + "/jobs/export") return Response.json({
      ...details, id: "export", result: { kind: "download", outcome: "partial", sources: [],
        message: "Данные Ozon получены частично." },
    });
    return Response.json({ items: [], total: 0 });
  });
  page();
  await screen.findByText("Реквизиты настроены");
  const postings = await screen.findByRole("button", { name: "Позаказный отчет о реализации" });
  expect(screen.queryByRole("button", { name: "Остатки на складах Ozon" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Остатки товаров" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Остатки на складах продавца" })).toBeVisible();
  expect(postings).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByLabelText("Начало периода:")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Проверить подключение" }));
  const warning = await screen.findByText(/скоро истекает/);
  expect(warning).toBeVisible();
  const authorization = screen.getByRole("cell", { name: "Общая авторизация" }).closest("tr")!;
  const state = within(authorization).getByRole("cell", { name: /Реквизиты подтверждены/ });
  expect(state).toHaveTextContent("Роли: Read only");
  expect(state).toContainElement(warning);
  expect(screen.getAllByText("Роли: Read only")).toHaveLength(1);
  const finance = await openSource("Финансовые начисления");
  fireEvent.change(finance.getByLabelText("Начало периода:"), { target: { value: "2026-11-01" } });
  fireEvent.change(finance.getByLabelText("Конец периода:"), { target: { value: "2026-11-30" } });
  await chooseFullDownload(finance);
  fireEvent.click(finance.getByRole("button", { name: "Получить данные" }));
  await waitFor(() => expect(payloads).toEqual([
    { sources: ["finance"], mode: "full", start: "2026-11-01", end: "2026-11-30" },
  ]));
  expect(await screen.findByText("Данные Ozon получены частично.")).toBeVisible();
  expect(document.querySelectorAll(".ved-operation-status")).toHaveLength(2);
});
