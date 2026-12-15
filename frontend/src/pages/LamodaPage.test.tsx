import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "../App";

const endpoint = "/api/lamoda";
const configuration = {
  configured: true, models: { fbo: true, fbs: true }, start: "2026-11-01", end: "2026-11-30",
  last_connection: {
    kind: "connection", outcome: "partial", categories: {},
    checks: [
      { model: "FBO", configured: true, seller_id: "00077", auth: "ok", data: "ok", http_status: 200 },
      { model: "FBS", configured: true, seller_id: "00088", auth: "ok", data: "failed", http_status: 403 },
    ],
  },
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

it("показывает проверки моделей, пересчитывает источники и отправляет календарный месяц", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const path = String(url);
    if (path === endpoint + "/status") return Response.json(configuration);
    if (path === endpoint + "/availability") return Response.json({ enabled: true });
    if (path === endpoint + "/downloads") return Response.json({ id: "fixture-job" });
    if (path === endpoint + "/jobs/fixture-job") return Response.json({
      id: "fixture-job", status: "completed", progress: 100, message: "Данные Lamoda получены частично.",
      created_at: "2026-12-14T06:00:00Z", finished_at: "2026-12-14T06:00:05Z",
      result: { kind: "download", outcome: "partial", message: "Данные Lamoda получены частично.", sources: [
        { source: "fbo_shipments", records: 1, pages: 1, http_responses: 2, status: "partial",
          received_at: "2026-12-14T06:00:05Z", completeness: "incomplete", download: true,
          period: { start: "2026-11-01", end: "2026-11-30" } },
      ] },
    });
    if (path.startsWith(endpoint + "/history?")) {
      const items = [
        { id: "check", kind: "connection", outcome: "complete", summary: { categories: 2 } },
        { id: "partial", kind: "download", outcome: "partial", summary: { shops: ["FBS"], sources: ["fbs_shipments"] } },
        { id: "both", kind: "download", outcome: "complete", summary: { shops: ["FBO", "FBS"] } },
        { id: "fbo", kind: "download", outcome: "complete", summary: { shops: ["FBO"] } },
      ].map((row) => ({ ...row, status: "completed", created_at: "2026-12-14T06:00:00Z" }));
      return Response.json({ items, total: items.length });
    }
    return Response.json({ items: [], total: 0 });
  });
  render(<App />);
  fireEvent.click(await screen.findByRole("link", { name: "API Lamoda" }));
  expect(await screen.findByRole("heading", { name: "API Lamoda" })).toBeVisible();
  expect(screen.getByText("Получение данных Lamoda для последующего анализа продаж.")).toBeVisible();
  expect(await screen.findByText("Подключение подтверждено")).toBeVisible();
  expect(screen.getByText("Частично")).toBeVisible();
  expect(screen.getByRole("cell", { name: "FBO и FBS" })).toBeVisible();
  expect(screen.getByRole("row", { name: /Отгрузки FBS.*FBS.*Частично/ })).toBeVisible();
  expect(screen.getByRole("checkbox", { name: "Отгрузки FBS" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "Справочники и характеристики товаров" })).toBeDisabled();
  const fbs = (await screen.findByText("00088")).closest("tr")!;
  expect(within(fbs).getByText("403")).toBeVisible();
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Модель реализации" }));
  fireEvent.click(await screen.findByText("FBO", { selector: ".ant-select-item-option-content" }));
  expect(screen.getByRole("checkbox", { name: "Возвраты FBS" })).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: "Карточки товаров" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Поставки FBO" }));
  fireEvent.click(screen.getByRole("radio", { name: "Полное получение" }));
  fireEvent.click(screen.getByRole("button", { name: "Получить данные" }));
  expect(await screen.findByText("Неполная")).toBeVisible();
  expect(fetcher).toHaveBeenCalledWith(endpoint + "/downloads", expect.objectContaining({
    body: JSON.stringify({ sources: ["fbo_shipments"], mode: "full", start: "2026-11-01", end: "2026-11-30", models: ["fbo"] }),
  }));
}, 10000);

