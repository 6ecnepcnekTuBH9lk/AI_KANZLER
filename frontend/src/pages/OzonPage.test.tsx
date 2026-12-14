import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp } from "antd";
import { afterEach, expect, it, vi } from "vitest";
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
  expect(screen.getByRole("button", { name: "Получить данные" })).toBeDisabled();
  expect(await screen.findByText("Сохраненных операций пока нет")).toBeVisible();
  expect(fetcher.mock.calls.every(([url]) => String(url).startsWith(prefix))).toBe(true);
});

it("передает календарный период Ozon и показывает обе строки состояния", async () => {
  const payloads: unknown[] = [];
  const details = {
    status: "completed", created_at: "2026-12-10T07:00:00Z",
    finished_at: "2026-12-10T07:00:03Z", progress: 100, message: "Готово",
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, options) => {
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
  const group = within(document.querySelector(".wb-source-options") as HTMLElement);
  expect(group.getAllByRole("checkbox")).toHaveLength(10);
  const from = screen.getByLabelText("Начало периода:");
  expect(from).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Проверить подключение" }));
  expect(await screen.findByText(/скоро истекает/)).toBeVisible();
  fireEvent.click(group.getByRole("checkbox", { name: "Финансовые начисления" }));
  expect(from).toBeEnabled();
  fireEvent.click(screen.getByRole("radio", { name: "Полное получение" }));
  fireEvent.click(screen.getByRole("button", { name: "Получить данные" }));
  await waitFor(() => expect(payloads).toEqual([
    { sources: ["products", "finance"], mode: "full", start: "2026-11-01", end: "2026-11-30" },
  ]));
  expect(await screen.findByText("Данные Ozon получены частично.")).toBeVisible();
  expect(document.querySelectorAll(".ved-operation-status")).toHaveLength(2);
});
