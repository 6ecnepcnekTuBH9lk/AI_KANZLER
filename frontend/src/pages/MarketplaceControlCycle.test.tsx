import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MarketplaceControlCycle } from "./MarketplaceControlCycle";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

it("не запускает контрольный цикл до явного подтверждения и показывает прогресс", async () => {
  const base = { enabled_sources: 49, ordinary_pending: [], active_jobs: 0, can_start: true,
    deadline: "2026-12-21T21:00:00Z", next_regular: "2026-12-22T02:00:00Z" };
  let started = false;
  const cycle = { id: "control-fixture", day: "2026-12-21", state: "running", deadline: base.deadline,
    sources: { "wb-orders": { state: "running", attempts: [] } } };
  const fetch = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.includes("/control/history?")) return Response.json({ items: [], total: 0 });
    if (options?.method === "POST") { started = true; return Response.json(cycle); }
    return Response.json({ ...base, cycle: started ? cycle : null, can_start: !started, source_info: { "wb-orders": { marketplace: "wb", label: "Заказы", model: "" } }, current_source: started ? { key: "wb-orders" } : undefined });
  });
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceControlCycle />);
  const button = () => screen.getByRole("button", { name: "Запустить внеочередной цикл" });
  await waitFor(() => expect(button()).toBeEnabled());
  expect(fetch.mock.calls.every(([, options]) => options?.method !== "POST")).toBe(true);
  fireEvent.click(button());
  expect(fetch.mock.calls.every(([, options]) => options?.method !== "POST")).toBe(true);
  fireEvent.click(await screen.findByRole("button", { name: "Запустить" }));
  expect(await screen.findByText("Wildberries - Заказы")).toBeInTheDocument();
  expect(screen.queryByText(/control-fixture/)).not.toBeInTheDocument();
  expect(fetch.mock.calls.filter(([, options]) => options?.method === "POST")).toHaveLength(1);
});

it("обновляет счетчики, прогноз и ожидание без дополнительных запросов, сохраняет итог исторического цикла", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-21T12:00:00Z"));
  const base = { enabled_sources: 49, ordinary_pending: [], active_jobs: 1, can_start: false,
    deadline: "2026-12-21T21:00:00Z", next_regular: "2026-12-22T02:00:00Z" };
  const sources = Object.fromEntries(Array.from({ length: 53 }, (_, i) => [`source-${i}`, { state: "complete", attempts: [] }]));
  const cycle = { id: "historical-53", state: "running", deadline: base.deadline, next_regular: base.next_regular, started_at: "2026-12-21T09:45:00Z",
    sources: { ...sources, "source-0": { state: "running", attempts: [] }, "source-1": { state: "waiting", attempts: [] } } };
  const source_info = {
    "source-0": { marketplace: "lamoda", label: "Цены и скидки", model: "fbo" },
    "source-1": { marketplace: "ozon", label: "Отчет о реализации за день", model: "" },
  };
  let response: object = { ...base, cycle, source_info,
    current_source: { key: "source-0", pages: 682, records: 17050, wait_until: "2026-12-21T12:00:43Z" },
    estimated_finish_at: "2026-12-21T12:35:00Z" };
  let history: { items: object[]; total: number } = { items: [], total: 0 };
  const fetch = vi.fn(async (url: string) => Response.json(url.includes("/control/history?") ? history : response));
  vi.stubGlobal("fetch", fetch);
  const view = render(<MarketplaceControlCycle />);
  const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
  await advance(0);
  expect(screen.getByText("Продолжительность выполнения: 2 ч 15 мин.")).toBeInTheDocument();
  expect(screen.getByText("Ориентировочное время до завершения: 35 мин.")).toBeInTheDocument();
  expect(screen.getByText("Lamoda - Цены и скидки - FBO")).toBeInTheDocument();
  expect(screen.getByText(/Получено страниц: 682. Получено записей: 17/)).toBeInTheDocument();
  expect(screen.getByText("Ожидание следующего запроса: 43 сек.")).toBeInTheDocument();
  expect(screen.getByRole("progressbar")).toHaveAttribute("data-active", "true");
  const calls = fetch.mock.calls.length;
  await advance(1000);
  expect(screen.getByText("Ожидание следующего запроса: 42 сек.")).toBeInTheDocument();
  expect(fetch.mock.calls.length).toBe(calls);
  response = { ...base, cycle, source_info, current_source: { key: "source-0", pages: 683, records: 17075 } };
  await advance(4000);
  expect(screen.getByText(/Получено страниц: 683. Получено записей: 17/)).toBeInTheDocument();
  expect(screen.queryByText(/Ожидание следующего запроса/)).not.toBeInTheDocument();
  expect(screen.getByText("Ориентировочное время до завершения: рассчитывается")).toBeInTheDocument();
  response = { ...base, cycle, source_info, current_source: { key: "source-1", records: 250 } };
  await advance(5000);
  expect(screen.getByText("Ozon - Отчет о реализации за день")).toBeInTheDocument();
  expect(screen.getByText("Получено записей: 250.")).toBeInTheDocument();
  expect(screen.queryByText(/Получено страниц/)).not.toBeInTheDocument();
  view.unmount();
  render(<MarketplaceControlCycle />);
  await advance(0);
  expect(screen.getByText("Получено записей: 250.")).toBeInTheDocument();
  response = { ...base, active_jobs: 0, cycle, source_info, retry_at: "2026-12-21T12:01:00Z" };
  await advance(5000);
  expect(screen.getByText(/Ожидание повторных попыток/)).toBeInTheDocument();
  response = { ...base, cycle: { ...cycle, state: "publishing", sources }, source_info };
  await advance(5000);
  expect(screen.getByText("Подготовка и публикация аналитической витрины.")).toBeInTheDocument();
  expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "100");
  const saved = { id: cycle.id, state: "partial", started_at: cycle.started_at, finished_at: "2026-12-21T12:20:00Z",
    total_sources: 53, processed: 53, successful: 52, problematic_sources: [{ key: "source-0", info: source_info["source-0"] }] };
  history = { items: [saved], total: 1 };
  response = { ...base, active_jobs: 0, can_start: true, can_rebuild: true, cycle: { ...cycle, state: "partial",
    finished_at: "2026-12-21T12:20:00Z", sources: { ...sources, "source-0": { state: "excluded", attempts: [] } },
    publication_outcome: "complete" } };
  await advance(5000);
  const controls = within(screen.getByText("Получение данных маркетплейсов").closest<HTMLElement>(".ant-card")!);
  expect(controls.queryByText(/Продолжительность выполнения/)).not.toBeInTheDocument();
  expect(controls.queryByText(/Обработано/)).not.toBeInTheDocument();
  expect(controls.queryByText(/Результат:/)).not.toBeInTheDocument();
  expect(controls.queryByText(/Проблемные источники/)).not.toBeInTheDocument();
  expect(controls.queryByText(/Исключено из дальнейшего/)).not.toBeInTheDocument();
  expect(controls.queryByText(/Витрина: обновлена/)).not.toBeInTheDocument();
  expect(controls.queryByText(/Ориентировочное время/)).not.toBeInTheDocument();
  expect(controls.queryByRole("progressbar")).not.toBeInTheDocument();
  expect(controls.getByRole("button", { name: "Запустить внеочередной цикл" })).toBeEnabled();
  expect(controls.queryByRole("button", { name: "Собрать витрину из сохраненных данных" })).not.toBeInTheDocument();
  expect(controls.getAllByRole("button")).toHaveLength(1);
  const table = within(screen.getByText("История циклов получения данных").closest<HTMLElement>(".ant-card")!);
  expect(table.getByText("2 ч 35 мин.")).toBeInTheDocument();
  expect(table.getByText("53 из 53")).toBeInTheDocument();
  expect(table.getByText("52")).toBeInTheDocument();
  expect(table.getByText("Lamoda - Цены и скидки - FBO")).toBeInTheDocument();
  expect(table.getByText("Завершен с ограничениями")).toHaveClass("ant-tag-warning");
  expect(table.queryByText(cycle.id)).not.toBeInTheDocument();

  history = { items: [{ ...saved, id: "new-49", state: "complete", started_at: "2026-12-22T09:45:00Z",
    finished_at: "2026-12-22T12:20:00Z", total_sources: 49, processed: 49, successful: 49, problematic_sources: [] }, saved], total: 2 };
  response = { ...base, active_jobs: 0, can_start: true, cycle: { ...cycle, id: "new-49", state: "complete",
    finished_at: "2026-12-22T12:20:00Z", sources: Object.fromEntries(Object.entries(sources).slice(0, 49)), publication_outcome: "complete" } };
  await advance(5000);
  expect(table.getByText("49 из 49")).toBeInTheDocument();
  expect(table.getByText("Выполнен")).toHaveClass("ant-tag-success");
  expect(table.getByText("-")).toBeInTheDocument();
  expect(table.getByText("53 из 53")).toBeInTheDocument();
  expect(table.queryByText("new-49")).not.toBeInTheDocument();
});

it("загружает историю страницами и восстанавливает сохраненные циклы после повторного открытия", async () => {
  const base = { enabled_sources: 49, ordinary_pending: [], active_jobs: 0, can_start: true,
    deadline: "2026-12-21T21:00:00Z", next_regular: "2026-12-22T02:00:00Z" };
  const row = (index: number) => ({ id: `saved-${index}`, state: "complete", started_at: "2026-12-21T08:06:07Z",
    finished_at: "2026-12-21T13:15:16Z", total_sources: 49, processed: 49, successful: 49, problematic_sources: [] });
  const fetch = vi.fn(async (url: string) => Response.json(url.includes("/control/history?") ?
    { items: url.includes("offset=10") ? [row(11)] : Array.from({length: 10}, (_, i) => row(i)), total: 11 } : base));
  vi.stubGlobal("fetch", fetch);
  const view = render(<MarketplaceControlCycle />);
  await waitFor(() => expect(screen.getAllByText("49 из 49")).toHaveLength(10));
  fireEvent.click(screen.getByTitle("2"));
  await waitFor(() => expect(screen.getAllByText("49 из 49")).toHaveLength(1));
  expect(fetch.mock.calls.some(([url]) => url.includes("offset=10&limit=10"))).toBe(true);
  view.unmount();
  render(<MarketplaceControlCycle />);
  await waitFor(() => expect(screen.getAllByText("49 из 49")).toHaveLength(10));
});

it("показывает четыре текущих источника планового цикла и состояние ожидания", async () => {
  const source_info = {
    wb: { marketplace: "wb", label: "Заказы", model: "" },
    ozon: { marketplace: "ozon", label: "Начисления", model: "" },
    yandex: { marketplace: "yandex", label: "Стоимость услуг", model: "" },
    lamoda: { marketplace: "lamoda", label: "Каталог товаров", model: "fbo" },
  };
  const sources = Object.fromEntries(Object.keys(source_info).map(key => [key, { state: "running", attempts: [] }]));
  const cycle = { id: "planned", type: "planned", state: "running", started_at: "2026-12-22T06:00:00Z", sources };
  const response = { enabled_sources: 4, active_jobs: 4, can_start: false, next_regular: "2026-12-23T02:00:00Z", cycle, source_info,
    current_sources: Object.keys(sources).map(key => ({ key, pages: key === "ozon" ? 24 : undefined })) };
  vi.stubGlobal("fetch", vi.fn(async (url: string) => Response.json(url.includes("/history?") ? { items: [], total: 0 } : response)));
  render(<MarketplaceControlCycle />);
  expect(await screen.findByText("Текущий цикл: плановый")).toBeInTheDocument();
  expect(screen.getByText("Включено источников: 4. Активных операций: 4.")).toBeInTheDocument();
  for (const title of ["Wildberries - Заказы", "Ozon - Начисления", "Яндекс Маркет - Стоимость услуг", "Lamoda - Каталог товаров - FBO"])
    expect(screen.getByText(title)).toBeInTheDocument();
  expect(screen.getByText("Получено страниц: 24.")).toBeInTheDocument();
  expect(screen.queryByText(/Предельное время/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Запустить внеочередной цикл" })).toBeDisabled();
});

it("показывает отключенные регламенты без даты и ожидание повторной попытки при нуле активных операций", async () => {
  const base = { enabled_sources: 0, active_jobs: 0, can_start: false, next_regular: null };
  vi.stubGlobal("fetch", vi.fn(async (url: string) => Response.json(url.includes("/history?") ? { items: [], total: 0 } : base)));
  const view = render(<MarketplaceControlCycle />);
  expect(await screen.findByText("Регламентные задания отключены")).toBeInTheDocument();
  expect(screen.queryByText(/Следующий регламент/)).not.toBeInTheDocument();
  view.unmount();
  const cycle = { id: "retry", type: "planned", state: "running", started_at: "2026-12-22T06:00:00Z", sources: { wb: { state: "retry", attempts: [{ id: "failed" }] }, ozon: { state: "complete", attempts: [] } } };
  vi.stubGlobal("fetch", vi.fn(async (url: string) => Response.json(url.includes("/history?") ? { items: [], total: 0 } : {
    ...base, enabled_sources: 2, next_regular: "2026-12-23T02:00:00Z", cycle, source_info: { wb: { marketplace: "wb", label: "Заказы", model: "" } },
    current_sources: [], waiting_sources: [{ key: "wb", reason: "retry", retry_at: "2026-12-22T12:00:00Z" }],
  })));
  render(<MarketplaceControlCycle />);
  expect(await screen.findByText("Включено источников: 2. Активных операций: 0.")).toBeInTheDocument();
  expect(screen.getByText(/Ожидание повторной попытки/)).toBeInTheDocument();
  expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "50");
});
