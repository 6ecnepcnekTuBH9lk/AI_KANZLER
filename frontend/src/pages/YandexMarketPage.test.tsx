import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp } from "antd";
import { afterEach, expect, it, vi } from "vitest";
import YandexMarketPage from "./YandexMarketPage";

const endpoint = "/api/yandex-market";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("передает отдельные даты снимка и реализации для доступного магазина", async () => {
  const sent: unknown[] = [];
  const check = { kind: "connection", outcome: "complete", categories: {}, shops: [
    { campaign_id: 21, business_id: 100, name: "Магазин Ёлка", model: "FBY", availability: "AVAILABLE" },
  ] };
  const completed = { status: "completed", progress: 100, message: "Готово",
    created_at: "2026-12-10T00:00:00Z", finished_at: "2026-12-10T00:00:10Z" };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, options) => {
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
  const groups = within(document.querySelector(".wb-source-options") as HTMLElement);
  expect(groups.getAllByRole("checkbox")).toHaveLength(14);
  expect(groups.getByRole("checkbox", { name: "Остатки на складах продавца" })).toBeDisabled();
  expect(screen.getByLabelText("Начало периода:")).toBeDisabled();
  fireEvent.click(groups.getByRole("checkbox", { name: "Остатки на складах Маркета" }));
  fireEvent.click(groups.getByRole("checkbox", { name: "Отчет по реализации" }));
  expect(screen.getByLabelText("Дата снимка остатков Маркета")).toHaveValue("2026-11-30");
  expect(screen.getByLabelText("Отчетный месяц")).toHaveValue("2026-11");
  expect(screen.queryByLabelText("Дата расчета оборачиваемости")).toBeNull();
  await waitFor(() => expect(screen.getByRole("button", { name: "Получить данные" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Получить данные" }));
  await waitFor(() => expect(sent).toEqual([{
    sources: ["products", "stocks_market", "realization"],
    mode: "trial", stocks_date: "2026-11-30", report_month: "2026-11",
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
  const control = (name: string) => within(document.querySelector(".wb-source-options") as HTMLElement)
    .getByRole("checkbox", { name });
  const market = control("Остатки на складах Маркета");
  const movement = control("Движение товаров");
  const turnover = control("Оборачиваемость");
  const seller = control("Остатки на складах продавца");
  expect(seller).toBeEnabled();
  if (availability !== "AVAILABLE") {
    expect(market).toBeDisabled();
    expect(movement).toBeDisabled();
    expect(turnover).toBeDisabled();
    expect(screen.getByText(availability === "MANUALLY_DISABLED" ? "Отключен вручную" : "Неизвестный статус (UNKNOWN)")).toBeVisible();
    return;
  }
  expect(market).toBeEnabled();
  expect(movement).toBeEnabled();
  expect(turnover).toBeEnabled();
  fireEvent.click(market);
  fireEvent.click(turnover);
  expect(screen.getByLabelText("Дата снимка остатков Маркета")).toHaveValue("2026-11-30");
  expect(screen.getByLabelText("Дата расчета оборачиваемости")).toHaveValue("2026-11-30");

  const select = (name: string) => {
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "Магазины" }));
    fireEvent.click(screen.getByText(name, { selector: ".ant-select-item-option-content" }));
  };
  select("Демо FBS 1 · FBS · 1");
  expect(market).toBeDisabled();
  expect(turnover).toBeDisabled();
  expect(seller).toBeEnabled();
  expect(screen.queryByLabelText("Дата снимка остатков Маркета")).toBeNull();
  select("Демо FBY · FBY · 21");
  expect(market).toBeEnabled();
  expect(market).not.toBeChecked();
  expect(turnover).not.toBeChecked();
  expect(seller).toBeDisabled();
  select("Демо LaaS · LAAS · 23");
  expect(market).toBeEnabled();
  expect(movement).toBeEnabled();
  expect(turnover).toBeDisabled();
  select("Другая модель · UNRECOGNIZED · 22");
  expect(market).toBeDisabled();
  expect(seller).toBeDisabled();
});

