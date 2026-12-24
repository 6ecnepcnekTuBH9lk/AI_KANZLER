import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp } from "antd";
import { afterEach, expect, it, vi } from "vitest";
import LamodaPage from "./LamodaPage";
import OzonPage from "./OzonPage";
import WildberriesPage from "./WildberriesPage";
import YandexMarketPage from "./YandexMarketPage";
import { openSource, sourceFixture } from "./marketplaceTestFixtures";
import { completedDays, useMoscowDay } from "./marketplaceDates";

const management = "/api/catalog-automation/connectors/lamoda";
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

it("сохраняет независимое раскрытие и регламентные задания, меняет общее время и отправляет выбранный период", async () => {
  vi.setSystemTime(new Date("2026-12-17T20:00:00Z"));
  const fbo = sourceFixture("lamoda-fbo", "products", "Каталог товаров", { model: "fbo" });
  const fbs = sourceFixture("lamoda-fbs", "products", "Каталог товаров", { model: "fbs" });
  const unavailable = sourceFixture("lamoda-fbs-returns", "returns", "Возвраты FBS", { model: "fbs", available: false });
  const rows = [fbo, fbs, unavailable];
  const fetch = vi.fn(async (url: string, options?: RequestInit) => {
    if (url === management && options?.method === "POST") {
      const { enabled } = JSON.parse(String(options.body));
      for (const row of rows.filter((row) => row.available)) row.schedule!.enabled = enabled;
      return Response.json(rows);
    }
    if (url === "/api/catalog-automation/lamoda-fbo") {
      Object.assign(fbo.schedule!, { enabled: true, state: "waiting", next_at: "2026-12-16T00:30:00Z" });
      return Response.json(fbo.schedule);
    }
    if (url === management) return Response.json(rows);
    if (url.startsWith(`${management}/download/preview?`)) return Response.json({ notices: [] });
    if (url === `${management}/time` && options?.method === "PUT") {
      const { time } = JSON.parse(String(options.body));
      for (const row of rows) row.schedule!.window = time;
      return Response.json(rows);
    }
    if (url === `${management}/download`) return Response.json({ id: "batch" });
    if (url.endsWith("/availability")) return Response.json({ enabled: true });
    if (url.endsWith("/status")) return Response.json({ configured: true, models: { fbo: true, fbs: true },
      start: "2026-12-03", end: "2026-12-09" });
    if (url.endsWith("/jobs/batch")) return Response.json({ id: "batch", status: "completed", created_at: "2026-12-16T00:30:00Z",
      finished_at: "2026-12-16T00:35:00Z", progress: 100, message: "Готово" });
    if (url.includes("/history?")) return Response.json({ total: 0, items: [] });
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal("fetch", fetch);
  render(<AntApp><LamodaPage jobId={null} /></AntApp>);
  const fboHeader = await screen.findByRole("button", { name: "Каталог товаров - FBO" });
  expect(fboHeader).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("tab")).not.toBeInTheDocument();
  expect(screen.queryByRole("switch", { name: "Автоматическое получение - Каталог товаров - FBO" })).not.toBeInTheDocument();
  expect(fetch.mock.calls.every(([, request]) => !request?.method)).toBe(true);
  const controlFbo = await openSource("Каталог товаров - FBO");
  const controlFbs = await openSource("Каталог товаров - FBS");
  expect(controlFbo.queryByText("Модель реализации:", { exact: false })).not.toBeInTheDocument();
  expect(controlFbs.queryByText("Модель реализации:", { exact: false })).not.toBeInTheDocument();
  const individual = controlFbo.getByRole("switch");
  await waitFor(() => expect(individual).toBeVisible());
  await waitFor(() => expect(controlFbs.getByRole("switch")).toBeVisible());
  fireEvent.click(individual);
  expect(await screen.findByText("Часть регламентных заданий включена")).toBeInTheDocument();
  expect(individual).toBeChecked();
  expect(controlFbs.getByRole("switch")).not.toBeChecked();
  expect(controlFbo.getByText("Следующий запуск:")).toHaveTextContent("03:30");
  expect(controlFbo.getByText("Ожидается плановый запуск").tagName).toBe("EM");
  expect(fboHeader).toHaveAttribute("aria-expanded", "true");
  fireEvent.change(screen.getByLabelText("Начало получения:"), { target: { value: "05:45" } });
  fireEvent.click(screen.getByRole("button", { name: "Сохранить время" }));
  expect(await controlFbo.findByText("05:45")).toHaveProperty("tagName", "EM");
  expect(controlFbs.getByText("05:45")).toHaveProperty("tagName", "EM");
  expect(individual).toBeChecked();
  expect(controlFbs.getByRole("switch")).not.toBeChecked();
  expect(fetch).toHaveBeenCalledWith(`${management}/time`, expect.objectContaining({ method: "PUT", body: '{"time":"05:45"}' }));
  fireEvent.click(screen.getByRole("switch", { name: "Автоматическое получение всех доступных источников" }));
  expect(await screen.findByText("Все доступные регламентные задания включены")).toBeInTheDocument();
  expect(controlFbs.getByRole("switch")).toBeChecked();
  const blocked = await openSource("Возвраты FBS");
  expect(blocked.getByRole("switch")).toBeDisabled();
  expect(blocked.getByRole("switch")).not.toBeChecked();
  expect(screen.getByLabelText("Начало периода")).toHaveValue("2026-12-03");
  expect(screen.getByLabelText("Конец периода")).toHaveValue("2026-12-16");
  fireEvent.change(screen.getByLabelText("Начало периода"), { target: { value: "2026-11-01" } });
  vi.setSystemTime(new Date("2026-12-17T21:01:00Z"));
  fireEvent(window, new Event("focus"));
  expect(screen.getByLabelText("Начало периода")).toHaveValue("2026-11-01");
  expect(screen.getByLabelText("Конец периода")).toHaveValue("2026-12-16");
  const download = screen.getByRole("button", { name: "Получить все доступные данные" });
  await waitFor(() => expect(download).toBeEnabled());
  fireEvent.click(download);
  await waitFor(() => expect(fetch).toHaveBeenCalledWith(`${management}/download`, expect.objectContaining({
    method: "POST", body: '{"mode":"full","start":"2026-11-01","end":"2026-12-16"}',
  })));
  expect(screen.getAllByText("История технических операций")).toHaveLength(1);
  expect(within(fboHeader.closest<HTMLElement>(".marketplace-source-card")!).queryByText("История технических операций")).not.toBeInTheDocument();
});

it("передвигает 14-дневный период в московскую полночь на границе года", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-31T20:59:59Z"));
  const { result } = renderHook(() => completedDays(useMoscowDay()));
  expect(result.current).toEqual({ start: "2026-12-17", end: "2026-12-30" });
  act(() => vi.advanceTimersByTime(1000));
  expect(result.current).toEqual({ start: "2026-12-18", end: "2026-12-31" });
});

it.each([
  { connector: "wb", Page: WildberriesPage, sources: ["orders", "sales"] },
  { connector: "ozon", Page: OzonPage, sources: ["fbo", "fbs"], monthSource: "realization_postings",
    trialMonth: "Для позаказного отчета Ozon в пробном режиме запрашивается один готовый отчет за последний закрытый календарный месяц.",
    fullMonth: "Позаказный отчет о реализации будет получен за последний закрытый календарный месяц." },
  { connector: "yandex", Page: YandexMarketPage, sources: ["orders", "returns"], monthSource: "realization",
    trialMonth: "Отчет по реализации Яндекс Маркета будет получен за последний закрытый календарный месяц.",
    fullMonth: "Отчет по реализации Яндекс Маркета будет получен за последний закрытый календарный месяц." },
  { connector: "lamoda", Page: LamodaPage, sources: ["orders", "returns"] },
])("показывает компактные подсказки в пробном и полном режиме ($connector)", async ({ connector, Page, sources, monthSource, trialMonth, fullMonth }) => {
  vi.setSystemTime(new Date("2026-12-17T20:00:00Z"));
  const url = `/api/catalog-automation/connectors/${connector}`;
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const request = new URL(input, "http://localhost");
    if (request.pathname === url) return Response.json(sources.map((source) => sourceFixture(source, source, source)));
    if (request.pathname === `${url}/download/preview`) {
      const end = request.searchParams.get("end");
      const notices = request.searchParams.get("mode") === "trial"
        ? sources.map((source) => ({ source, period: { start: end, end }, reason: "Один день в пробном режиме." }))
        : [];
      if (monthSource) notices.push({ source: monthSource,
        period: { start: "2026-11-01", end: "2026-11-30" }, reason: "Последний закрытый календарный месяц." });
      return Response.json({ notices });
    }
    if (request.pathname.endsWith("/availability")) return Response.json({ enabled: true });
    if (request.pathname.endsWith("/status")) return Response.json({ configured: true });
    return Response.json({ items: [], total: 0 });
  }));
  render(<AntApp><Page jobId={null} /></AntApp>);
  fireEvent.mouseDown(await screen.findByRole("combobox", { name: "Режим получения всех источников" }));
  fireEvent.click(await screen.findByText("Пробное получение", { selector: ".ant-select-item-option-content" }));
  const initial = await screen.findByText("В пробном режиме будет получен один день: 16.12.2026.");
  expect(initial).toHaveClass("ant-typography-secondary");
  expect(initial.closest("li")).toBeNull();
  if (trialMonth) expect(screen.getByText(trialMonth).closest("li")).toBeNull();
  const hints = initial.closest(".marketplace-download-hints");
  expect(hints).not.toHaveTextContent("01.11.2026");
  expect(hints?.querySelector("ul")).toBeNull();

  fireEvent.change(screen.getByLabelText("Конец периода"), { target: { value: "2026-12-12" } });
  expect(await screen.findByText("В пробном режиме будет получен один день: 12.12.2026.")).toBeVisible();
  expect(initial).not.toBeInTheDocument();
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Режим получения всех источников" }));
  fireEvent.click(await screen.findByText("Полное получение", { selector: ".ant-select-item-option-content" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Получить все доступные данные" })).toBeEnabled());
  expect(screen.queryByText(/В пробном режиме будет получен один день/)).toBeNull();
  if (fullMonth) expect(screen.getByText(fullMonth).closest("li")).toBeNull();
  else expect(document.querySelector(".marketplace-download-hints")).toBeNull();
});
