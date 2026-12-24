import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { App as AntApp } from "antd";
import { afterEach, expect, it, vi } from "vitest";
import { openSource, sourceFixture } from "./marketplaceTestFixtures";
import YandexMarketPage from "./YandexMarketPage";

const endpoint = "/api/yandex-market";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it("передает отдельные даты снимка и реализации для доступного магазина", async () => {
  vi.setSystemTime(new Date("2026-12-01T08:00:00Z"));
  const sent: unknown[] = [];
  const check = { kind: "connection", outcome: "complete", categories: {}, shops: [
    { campaign_id: 21, business_id: 100, name: "Магазин Ёлка", model: "FBY", availability: "AVAILABLE" },
  ] };
  const completed = { status: "completed", progress: 100, message: "Готово",
    created_at: "2026-12-10T00:00:00Z", finished_at: "2026-12-10T00:00:10Z" };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, options) => {
    if (url === "/api/catalog-automation/connectors/yandex") return Response.json([
      sourceFixture("yandex-stocks_market", "stocks_market", "Остатки на складах Маркета"),
      sourceFixture("yandex-realization", "realization", "Отчет по реализации"),
    ]);
    if (url === endpoint + "/availability") return Response.json({ enabled: true });
    if (url === endpoint + "/status") return Response.json({
      configured: true, start: "2026-11-01", end: "2026-11-30",
      stocks_date: "2026-11-30", turnover_date: "2026-11-30", report_month: "2026-11",
      last_connection: check,
    });
    if (url === endpoint + "/connection") return Response.json({ id: "check" });
    if (url === endpoint + "/jobs/check") return Response.json({ ...completed, id: "check", result: check });
    if (url === endpoint + "/downloads") {
      sent.push(JSON.parse(String(options?.body)));
      return Response.json({ id: "export" });
    }
    if (url === endpoint + "/jobs/export") return Response.json({
      ...completed, id: "export",
      result: { kind: "download", outcome: "partial", message: "Получен отчёт по части источников.",
        sources: [{
          source: "stocks_market", status: "failed", completeness: "incomplete", records: 0,
          period: null, campaign_ids: [21], pages: 0, bytes: 0, http_responses: 1, download: false,
          received_at: completed.finished_at,
          diagnostic: { code: "bad_request", message: "Яндекс Маркет вернул HTTP 400.", http_status: 400 },
        }],
      },
    });
    return Response.json({ items: [], total: 0 });
  });
  render(<AntApp><YandexMarketPage jobId={null} /></AntApp>);
  expect(await screen.findByText("Ключ настроен")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Проверить подключение" }));
  await waitFor(() => expect(document.querySelectorAll(".ved-operation-status")).toHaveLength(1));
  const stocks = await openSource("Остатки на складах Маркета");
  const realization = await openSource("Отчет по реализации");
  expect(stocks.getByLabelText("Дата снимка остатков Маркета")).toHaveValue("2026-11-30");
  expect(realization.getByLabelText("Отчетный месяц")).toHaveValue("2026-11");
  expect(stocks.queryByLabelText("Начало периода:")).not.toBeInTheDocument();
  expect(realization.queryByLabelText("Дата расчета оборачиваемости")).not.toBeInTheDocument();
  fireEvent.click(stocks.getByRole("button", { name: "Получить данные" }));
  await waitFor(() => expect(sent).toEqual([{
    sources: ["stocks_market"], mode: "trial", stocks_date: "2026-11-30",
  }]));
  await screen.findByText("Результаты получения");
  expect(screen.getByText("Яндекс Маркет вернул HTTP 400.", { exact: true })).toBeVisible();
  expect(screen.getByText("Получен отчет по части источников.")).toBeVisible();
  expect(screen.getByRole("cell", { name: "Магазин Ёлка" })).toBeVisible();
  expect(document.querySelectorAll(".ved-operation-status")).toHaveLength(2);
});


it.each(["AVAILABLE", "MANUALLY_DISABLED", "UNKNOWN"])("сверяет модели и доступность в смешанном кабинете (%s)", async (availability) => {
  const shops = Array.from({ length: 5 }, (_, index) => ({
    campaign_id: index + 1, business_id: 100, name: "Демо FBS " + (index + 1), model: "FBS", availability: "AVAILABLE",
  })).concat([
    { campaign_id: 21, business_id: 100, name: "Демо FBY", model: "FBY", availability },
    { campaign_id: 22, business_id: 100, name: "Другая модель", model: "UNRECOGNIZED", availability: "AVAILABLE" },
    ...(availability === "AVAILABLE" ? [
      { campaign_id: 23, business_id: 100, name: "Демо LaaS", model: "LAAS", availability: "AVAILABLE" },
    ] : []),
  ]);
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    if (url === "/api/catalog-automation/connectors/yandex") return Response.json([
      sourceFixture("yandex-stocks_market", "stocks_market", "Остатки на складах Маркета", { available: availability === "AVAILABLE" }),
      sourceFixture("yandex-stocks_seller", "stocks_seller", "Остатки на складах продавца"),
      sourceFixture("yandex-turnover", "turnover", "Оборачиваемость", { available: availability === "AVAILABLE" }),
    ]);
    if (url === endpoint + "/availability") return Response.json({ enabled: true });
    if (url === endpoint + "/status") return Response.json({
      configured: true, start: "2026-11-01", end: "2026-11-30",
      stocks_date: "2026-11-30", turnover_date: "2026-11-30",
      last_connection: { kind: "connection", outcome: "complete", categories: {}, shops },
    });
    return Response.json({ items: [], total: 0 });
  });
  render(<AntApp><YandexMarketPage jobId={null} /></AntApp>);
  await screen.findByText("Ключ настроен");
  const market = await openSource("Остатки на складах Маркета");
  const seller = await openSource("Остатки на складах продавца");
  expect(seller.getByRole("button", { name: "Получить данные" })).toBeEnabled();
  if (availability !== "AVAILABLE") {
    expect(market.getByRole("button", { name: "Получить данные" })).toBeDisabled();
    expect(screen.getByText(availability === "MANUALLY_DISABLED" ? "Отключен вручную" : "Неизвестный статус (UNKNOWN)")).toBeVisible();
    return;
  }
  expect(market.getByRole("button", { name: "Получить данные" })).toBeEnabled();
  fireEvent.mouseDown(market.getByRole("combobox", { name: "Магазины" }));
  expect(await screen.findByText("Демо FBY - FBY - 21", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
  expect(screen.getByText("Демо LaaS - LAAS - 23", { selector: ".ant-select-item-option-content" })).toBeInTheDocument();
  expect(screen.queryByText("Демо FBS 1 - FBS - 1", { selector: ".ant-select-item-option-content" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("Демо FBY - FBY - 21", { selector: ".ant-select-item-option-content" }));
  expect(seller.getByText("Все доступные магазины")).toBeInTheDocument();
});
