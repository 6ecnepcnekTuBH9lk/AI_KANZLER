import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api";
import { ProjectsPage } from "./ProjectsPage";
import { chooseFullDownload, openSource, sourceFixture } from "./marketplaceTestFixtures";
import WildberriesPage from "./WildberriesPage";

vi.mock("../api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../api")>(),
  api: vi.fn(),
}));

const prefix = "/api/wildberries";
const config = { configured: true, start: "2026-11-05", end: "2026-11-11", last_connection: null };
const metadata = { id: "operation", created_at: "2026-11-12T10:15:00Z", progress: 100, message: "Готово" };
const row = {
  source: "products", status: "ok", records: 2, pages: 1, download: true,
  completeness: "trial", received_at: "2026-11-12T10:15:00Z", period: null,
};

function respond(configured: boolean, overrides: Record<string, unknown> = {}, enabled = true) {
  vi.mocked(api).mockImplementation(async (url: string) => {
    if (url.startsWith("/api/catalog-automation/connectors/wb/download/preview?")) return { notices: [] } as never;
    if (url === "/api/catalog-automation/connectors/wb") return [
      sourceFixture("wb", "products", "Каталог товаров", { available: configured }),
      sourceFixture("wb-finance", "finance", "Финансовые отчеты", { available: configured }),
      sourceFixture("wb-orders", "orders", "Заказы", { available: configured }),
      sourceFixture("wb-settlement", "settlement", "Сводки реализации и суммы к оплате", { available: configured }),
    ] as never;
    const path = url.slice(prefix.length);
    const fixtures: Record<string, unknown> = {
      "/availability": { enabled },
      "/status": { ...config, configured },
      "/history?offset=0&limit=10": { total: 0, items: [] },
      ...overrides,
    };
    const response = fixtures[path];
    if (response instanceof Error) throw response;
    if (response === undefined) throw new Error(`Unexpected route ${url}`);
    return response as never;
  });
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  window.history.replaceState(null, "", "/");
});

it("показывает отсутствие токена и блокирует внешние запросы", async () => {
  respond(false);
  render(<WildberriesPage jobId={null} />);
  expect(await screen.findByText("Токен не обнаружен")).toBeVisible();
  expect(screen.getByRole("heading", { name: "API Wildberries" })).toBeVisible();
  expect(screen.getByText("Подключение, ручное получение данных и регламентные задания Wildberries.")).toBeVisible();
  const check = screen.getByRole("button", { name: "Проверить подключение" });
  expect(check).toBeDisabled();
  expect(check).toHaveClass("ant-btn-default");
  expect(screen.getByRole("button", { name: "Получить все доступные данные" })).toBeDisabled();
  const clear = screen.getByRole("button", { name: "Очистить историю" });
  expect(clear).toBeDisabled();
  expect(clear).toHaveClass("ant-btn-default");
  expect(clear.querySelector(".anticon-delete")).toBeInTheDocument();
  expect(clear.closest(".ant-card-head")).toHaveTextContent("История технических операций");
  expect(screen.queryByLabelText("Начало периода:")).not.toBeInTheDocument();
  expect(screen.queryByRole("tab")).not.toBeInTheDocument();
  expect(api).not.toHaveBeenCalledWith(expect.stringMatching(/\/(connection|downloads)$/), expect.anything());
  expect(document.querySelector(".ved-operation-status")).toBeNull();
});

it("открывает аналитику из каталога проектов отдельно от диагностики WB", () => {
  render(<ProjectsPage />);
  const project = screen.getByRole("heading", { name: "Аналитика маркетплейсов" }).closest(".project-card") as HTMLElement;
  expect(project).toHaveTextContent("Частично реализован");
  expect(within(project).getByRole("link")).toHaveAttribute("href", "#/modules/marketplace_analytics");
});

it("в отключенной среде не загружает статус и операции даже по прямой ссылке", async () => {
  respond(false, {}, false);
  render(<WildberriesPage jobId="operation" />);
  expect(await screen.findByText("Диагностика Wildberries недоступна в этой среде.")).toBeVisible();
  expect(vi.mocked(api).mock.calls.map(([url]) => url)).toEqual([`${prefix}/availability`]);
});

it("запускает проверку подключения и показывает разные ответы категорий", async () => {
  const ok = { code: "connected", message: "Подключение подтверждено.", http_status: 200, checked_at: metadata.created_at };
  const categories = Object.fromEntries(
    ["common", "content", "prices", "statistics", "analytics", "finance"]
      .map((category) => [category, category === "finance" ? { ...ok, code: "forbidden", message: "Нет доступа", http_status: 403 } : ok]),
  );
  respond(true, {
    "/connection": { id: metadata.id },
    "/jobs/operation": { ...metadata, status: "completed", result: { kind: "connection", outcome: "partial", categories } },
  });
  render(<WildberriesPage jobId={null} />);
  fireEvent.click(await screen.findByRole("button", { name: "Проверить подключение" }));
  expect(await screen.findByText("Нет доступа")).toBeVisible();
  expect(api).toHaveBeenCalledWith(`${prefix}/connection`, { method: "POST" });
  expect(screen.getByText("403")).toBeVisible();
  const finance = await openSource("Финансовые отчеты");
  expect(finance.queryByRole("button", { name: "Проверить подключение" })).not.toBeInTheDocument();
  expect(finance.getByRole("button", { name: "Получить данные" })).toBeDisabled();
  expect(vi.mocked(api).mock.calls.filter(([url]) => url === `${prefix}/connection`)).toHaveLength(1);
});

it("передает выбранный режим и даты только для источников с периодом", async () => {
  respond(true, { "/downloads": { id: metadata.id } });
  render(<WildberriesPage jobId={null} />);
  expect(await screen.findByText("Токен настроен")).toBeVisible();
  expect(screen.queryByRole("radio")).not.toBeInTheDocument();
  const products = await openSource("Каталог товаров");
  expect(products.queryByLabelText("Начало периода:")).not.toBeInTheDocument();
  const finance = await openSource("Финансовые отчеты");
  await waitFor(() => expect(products.getByRole("button", { name: "Получить данные" })).toBeVisible());
  const start = (finance.getByLabelText("Начало периода:") as HTMLInputElement).value;
  const end = (finance.getByLabelText("Конец периода:") as HTMLInputElement).value;
  await chooseFullDownload(finance);
  fireEvent.click(finance.getByRole("button", { name: "Получить данные" }));
  await waitFor(() => {
    const entry = vi.mocked(api).mock.calls.find(([url]) => url === `${prefix}/downloads`);
    expect(JSON.parse(String(entry?.[1]?.body))).toEqual({
      sources: ["finance"], mode: "full", start, end, finance_period: "weekly",
    });
  });
  expect(products.getByTitle("Пробное получение")).toBeVisible();
});

it("показывает прогресс задания", async () => {
  respond(true, {
    "/downloads": { id: metadata.id },
    "/jobs/operation": { ...metadata, status: "running", progress: 30, message: "Ожидание лимита API" },
  });
  render(<WildberriesPage jobId={null} />);
  fireEvent.click((await openSource("Каталог товаров")).getByRole("button", { name: "Получить данные" }));
  expect(await screen.findByText("Ожидание лимита API")).toBeVisible();
  expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "30");
});

it("показывает фактический прогресс финансового отчета без процента", async () => {
  const message = "Финансовые отчеты (1/1). Страниц: 12. Записей: 60000. Сохранено: 120 МиБ. Ожидание лимита API.";
  respond(true, {
    "/status": { ...config, end: "2026-12-06" },
    "/downloads": { id: metadata.id },
    "/jobs/operation": { ...metadata, status: "running", progress: 0, message },
  });
  render(<WildberriesPage jobId={null} />);
  await screen.findByText("Токен настроен");
  await chooseFullDownload(await openSource("Финансовые отчеты"));
  fireEvent.change(screen.getByLabelText("Начало периода:"), { target: { value: "2026-11-01" } });
  fireEvent.change(screen.getByLabelText("Конец периода:"), { target: { value: "2026-11-30" } });
  fireEvent.click(screen.getByRole("button", { name: "Получить данные" }));
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.getByRole("progressbar")).not.toHaveAttribute("aria-valuenow");
  expect(api).toHaveBeenCalledWith(`${prefix}/downloads`, expect.objectContaining({
    body: JSON.stringify({ sources: ["finance"], mode: "full", start: "2026-11-01", end: "2026-11-30", finance_period: "weekly" }),
  }));
});

it("показывает причину неполной выгрузки и скачивает JSON штатной ссылкой", async () => {
  const message = "HTTP-ответ превысил лимит 32 МиБ. Запрошено до 100 строк. Достигнут минимальный размер страницы (100 строк).";
  respond(true, {
    "/downloads": { id: metadata.id },
    "/jobs/operation": { ...metadata, status: "completed", result: {
      kind: "download", outcome: "partial", message: "Данные Wildberries получены частично.",
      sources: [{ ...row, source: "finance", status: "partial", completeness: "incomplete",
        diagnostic: { code: "page_resize_limit", message, http_status: 200 } }],
    } },
  });
  render(<WildberriesPage jobId={null} />);
  fireEvent.click((await openSource("Финансовые отчеты")).getByRole("button", { name: "Получить данные" }));
  expect(await screen.findByText(`${message} (HTTP 200)`)).toBeVisible();
  expect(screen.getByText("Скачать JSON").closest("a")).toHaveAttribute("href", `${prefix}/jobs/operation/data/finance`);
  expect(screen.getByText("Скачать манифест").closest("a")).toHaveAttribute("href", `${prefix}/jobs/operation/data/manifest`);
  expect(api).not.toHaveBeenCalledWith(`${prefix}/jobs/operation/data/finance`, expect.anything());
});

it.each([
  ["complete", "ok", "Получено"],
  ["complete", "empty", "Нет записей"],
  ["trial", "ok", "Получено"],
  ["partial", "partial", "Запрос прерван"],
  ["failed", "failed", "Запрос прерван"],
])("открывает исторический результат без токена (%s, %s)", async (outcome, status, label) => {
  const operation = {
    ...metadata, title: "Получение данных Wildberries", status: outcome === "failed" ? "failed" : "completed",
    result: {
      kind: "download", outcome, message: "Загрузка завершена",
      sources: [{
        ...row, status, download: status !== "failed",
        ...(status === "partial" || status === "failed" ? {
          diagnostic: { message: "Запрос прерван", http_status: null },
        } : {}),
      }],
    },
  };
  respond(false, {
    "/jobs/operation": operation,
    "/history?offset=0&limit=10": { total: 1, items: [{ ...operation, kind: "download", outcome }] },
    "/jobs/operation/data/products?preview=true": ['{"rrdId":9007199254740999}'],
  });
  render(<WildberriesPage jobId={null} />);
  const expand = await screen.findByRole("button", { name: "Раскрыть детали операции" });
  expect(api).not.toHaveBeenCalledWith(`${prefix}/jobs/operation`, expect.anything());
  fireEvent.click(expand);
  const successful = outcome === "complete" || outcome === "trial";
  const details = await screen.findByText(successful ? "Скачать манифест" : "Загрузка завершена");
  const detailsRow = details.closest("tr.ant-table-expanded-row") as HTMLElement;
  const manifest = within(detailsRow).getByText("Скачать манифест").closest("a");
  expect(manifest).toHaveAttribute("href", `${prefix}/jobs/operation/data/manifest`);
  expect(manifest).toHaveClass("ant-btn-default");
  expect(manifest?.parentElement).toHaveClass("wb-history-downloads");
  expect(manifest?.querySelector(".anticon-download")).toBeInTheDocument();
  if (successful) expect(within(detailsRow).queryByText("Загрузка завершена")).not.toBeInTheDocument();
  expect([...detailsRow.querySelectorAll("td")].some((cell) => cell.textContent === label)).toBe(true);
  expect(screen.queryByText("Результаты получения")).not.toBeInTheDocument();
  expect(expand).toHaveAttribute("aria-expanded", "true");
  const statusText = outcome === "trial" ? "Пробное получение" : outcome === "complete" ? "Полное получение" : "Ошибка";
  expect(screen.getAllByText(statusText).some((node) => !!node.closest("td"))).toBe(true);
  if (status !== "failed") {
    const link = within(detailsRow).getByText("Скачать JSON").closest("a");
    expect(link).toHaveAttribute("href", `${prefix}/jobs/operation/data/products`);
    expect(link).not.toHaveClass("ant-btn-primary");
    expect(link?.querySelector(".anticon-download")).toBeInTheDocument();
    fireEvent.click(within(detailsRow).getByText("Просмотр"));
    expect(await screen.findByText(/9007199254740999/)).toBeInTheDocument();
    expect(screen.queryByText(/До пяти записей/)).not.toBeInTheDocument();
    expect(api).toHaveBeenCalledWith(`${prefix}/jobs/operation/data/products?preview=true`);
  }
});

it("открывает сохраненную проверку и сохраняет текущие результаты при раскрытии", async () => {
  const verdict = { code: "connected", message: "Историческое подключение", http_status: 200, checked_at: metadata.created_at };
  const categories = Object.fromEntries(["common", "content", "prices", "statistics", "analytics", "finance"]
    .map((category) => [category, verdict]));
  respond(true, {
    "/downloads": { id: metadata.id },
    "/jobs/operation": { ...metadata, status: "completed", result: { kind: "download", outcome: "trial", message: "Сохранены текущие данные", sources: [row] } },
    "/jobs/check": { ...metadata, id: "check", status: "completed", result: { kind: "connection", outcome: "complete", categories } },
    "/history?offset=0&limit=10": { total: 1, items: [{ ...metadata, id: "check", status: "completed", kind: "connection", outcome: "complete" }] },
  });
  render(<WildberriesPage jobId={null} />);
  fireEvent.click((await openSource("Каталог товаров")).getByRole("button", { name: "Получить данные" }));
  const currentResult = await screen.findByText("Результаты получения");
  expect(screen.queryByText("Сохранены текущие данные")).not.toBeInTheDocument();
  const expand = await screen.findByRole("button", { name: "Раскрыть детали операции" });
  fireEvent.click(expand);
  expect(await screen.findAllByText("Историческое подключение")).toHaveLength(6);
  expect(currentResult).toBeInTheDocument();
  fireEvent.click(expand);
  expect(screen.queryByText("Историческое подключение")).not.toBeInTheDocument();
  expect(currentResult).toBeInTheDocument();
});

it("раздельно отображает проверку, получение и повторную неудачную проверку", async () => {
  const firstTime = "2026-11-12T10:00:00Z";
  const downloadTime = "2026-11-12T10:05:00Z";
  const retryTime = "2026-11-12T10:10:00Z";
  const verdict = { code: "connected", message: "Проверка выполнена", http_status: 200, checked_at: firstTime };
  const categories = Object.fromEntries(["common", "content", "prices", "statistics", "analytics", "finance"]
    .map((category) => [category, verdict]));
  const sources = ["products", "prices", "orders", "sales", "stocks_wb", "stocks_seller", "finance", "sales_funnel"];
  respond(true, {
    "/connection": { id: "check" },
    "/downloads": { id: "download" },
    "/jobs/check": { ...metadata, id: "check", status: "completed", created_at: firstTime, finished_at: firstTime,
      result: { kind: "connection", outcome: "complete", categories } },
    "/jobs/download": { ...metadata, id: "download", status: "completed", created_at: downloadTime, finished_at: downloadTime,
      result: { kind: "download", outcome: "complete", message: "Получение данных завершено.",
        sources: sources.map((source) => ({ ...row, source, completeness: "complete" })) } },
    "/jobs/retry": { ...metadata, id: "retry", status: "failed", created_at: retryTime, finished_at: retryTime,
      error: { message: "Проверка подключения недоступна." } },
  });
  render(<WildberriesPage jobId={null} />);
  const check = await screen.findByRole("button", { name: "Проверить подключение" });
  const get = (await openSource("Каталог товаров")).getByRole("button", { name: "Получить данные" });
  expect(get).toHaveClass("ant-btn-primary");
  const statusAfter = (button: HTMLElement) => button.closest(".marketplace-source-card")?.querySelector(".ved-operation-status") ??
    button.closest(".ant-card")?.querySelector(".ved-operation-status");
  fireEvent.click(check);
  await screen.findAllByText("Проверка выполнена");
  const initialCheck = statusAfter(check);
  expect(initialCheck?.querySelector("time")).toHaveAttribute("datetime", firstTime);
  expect(statusAfter(get)).toBeFalsy();
  fireEvent.click(get);
  const manifest = (await screen.findByText("Скачать манифест")).closest("a");
  expect(screen.getAllByText("Скачать манифест")).toHaveLength(1);
  expect(manifest).toHaveAttribute("href", `${prefix}/jobs/download/data/manifest`);
  expect(manifest).toHaveClass("ant-btn-default");
  expect(manifest?.querySelector(".anticon-download")).toBeInTheDocument();
  expect(screen.getAllByText("Скачать JSON").map((link) => link.closest("a")?.getAttribute("href")))
    .toEqual(sources.map((source) => `${prefix}/jobs/download/data/${source}`));
  expect(screen.queryByText("Получение данных завершено.")).not.toBeInTheDocument();
  expect(statusAfter(check)).toHaveTextContent(initialCheck?.textContent ?? "");
  expect(statusAfter(get)?.querySelector("time")).toHaveAttribute("datetime", downloadTime);

  const routes = vi.mocked(api).getMockImplementation()!;
  vi.mocked(api).mockImplementation((...args) => args[0] === `${prefix}/connection`
    ? Promise.resolve({ id: "retry" } as never) : routes(...args));
  fireEvent.click(check);
  await screen.findByText("Проверка подключения недоступна.");
  const errorLine = statusAfter(check);
  expect(errorLine?.querySelectorAll("time")).toHaveLength(2);
  expect(errorLine?.querySelector("details")?.nextElementSibling?.querySelector("time"))
    .toHaveAttribute("datetime", retryTime);
  expect(statusAfter(get)?.querySelector("time")).toHaveAttribute("datetime", downloadTime);
  expect(manifest).toBeInTheDocument();
});

it("отправляет полный календарный месяц и показывает прогресс по дням", async () => {
  respond(true, {
    "/status": { ...config, end: "2026-12-06" },
    "/downloads": { id: "month" },
    "/jobs/month": {
      ...metadata, id: "month", status: "running", progress: 46,
      message: "Заказы (1/1). Обработано 14 из 30 дней. Записей: 25. Ожидание лимита API.",
    },
  });
  render(<WildberriesPage jobId={null} />);
  await screen.findByText("Токен настроен");
  await chooseFullDownload(await openSource("Заказы"));
  fireEvent.change(screen.getByLabelText("Начало периода:"), { target: { value: "2026-11-01" } });
  fireEvent.change(screen.getByLabelText("Конец периода:"), { target: { value: "2026-11-30" } });
  fireEvent.click(screen.getByRole("button", { name: "Получить данные" }));
  expect(await screen.findByText(/Обработано 14 из 30 дней.*Ожидание лимита API/)).toBeVisible();
  expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "46");
  const submission = vi.mocked(api).mock.calls.find(([url]) => url === `${prefix}/downloads`);
  expect(JSON.parse(String(submission?.[1]?.body))).toEqual({
    sources: ["orders"], mode: "full", start: "2026-11-01", end: "2026-11-30",
  });
});

it("показывает раскрываемую ошибку для недоступного периода", async () => {
  const message = "Заказы: минимальная дата 2026-09-07. " + "Уточните границы московского периода. ".repeat(10);
  respond(true, { "/downloads": new Error(message) });
  render(<WildberriesPage jobId={null} />);
  await screen.findByText("Токен настроен");
  await chooseFullDownload(await openSource("Заказы"));
  fireEvent.change(screen.getByLabelText("Начало периода:"), { target: { value: "2026-09-01" } });
  fireEvent.click(screen.getByRole("button", { name: "Получить данные" }));
  const summary = await screen.findByText(/Заказы: минимальная дата/);
  expect(summary).toHaveTextContent(message.trim());
  expect(summary.parentElement).toHaveClass("ved-operation-error");
  expect(summary.closest(".ved-operation-status")).toHaveAttribute("role", "alert");
});

it("сохраняет сведения о неудачной выгрузке и отсутствующих файлах", async () => {
  respond(true, {
    "/downloads": { id: metadata.id },
    "/jobs/operation": { ...metadata, status: "failed", finished_at: metadata.created_at,
      error: { message: "Ошибка получения данных." }, missing_files: ["manifest.json", "products.json"],
      result: { kind: "download", outcome: "partial", message: "Некоторые источники недоступны.",
        sources: [{ ...row, completeness: "incomplete", days: { total: 30, processed: ["2026-11-01"] },
          diagnostic: { message: "Превышен лимит запросов.", http_status: 429 } }] } },
  });
  render(<WildberriesPage jobId={null} />);
  const get = (await openSource("Каталог товаров")).getByRole("button", { name: "Получить данные" });
  fireEvent.click(get);
  expect(await screen.findByText("Некоторые источники недоступны.")).toBeInTheDocument();
  expect(get.closest(".marketplace-source-card")?.querySelector(".ved-operation-status")).toHaveTextContent("Ошибка получения данных.");
  expect(screen.getByText("Превышен лимит запросов. (HTTP 429)")).toBeInTheDocument();
  expect(screen.getByText("Дней: 1 из 30")).toBeInTheDocument();
  expect(screen.getByText("Часть файлов операции отсутствует в хранилище.")).toBeInTheDocument();
  expect(screen.queryByText("Скачать манифест")).not.toBeInTheDocument();
  expect(screen.queryByText("Скачать JSON")).not.toBeInTheDocument();
  expect(screen.getByText("Просмотр")).toBeInTheDocument();
});

const savedJob = { ...metadata, title: "Сохраненная выгрузка", status: "completed", kind: "download", outcome: "trial",
  summary: { sources: ["products"], duration_seconds: 10 } };
const savedResult = {
  ...savedJob,
  finished_at: metadata.created_at,
  result: { kind: "download", outcome: "trial", sources: [row] },
};
const historyUrl = `${prefix}/history`;
const firstPage = "/history?offset=0&limit=10";

function renderHistory(jobId: string | null = null) {
  return render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <AntApp><WildberriesPage jobId={jobId} /></AntApp>
    </ConfigProvider>,
  );
}

async function openClearDialog() {
  const clear = screen.getByRole("button", { name: "Очистить историю" });
  await waitFor(() => expect(clear).toBeEnabled());
  fireEvent.click(clear);
  await screen.findByText("Очистить историю технических операций и удалить связанные результаты?");
  return screen.findByRole("dialog");
}

it("показывает подтверждение и сохраняет историю при отмене", async () => {
  respond(false, { [firstPage]: { total: 1, items: [savedJob] } });
  renderHistory();
  await screen.findByRole("cell", { name: "Карточки товаров" });
  const dialog = await openClearDialog();
  expect(dialog).toHaveTextContent("Все завершенные технические операции Wildberries и связанные с ними исходные выгрузки и сохраненные результаты будут удалены. Отменить это действие невозможно.");
  expect(within(dialog).getByRole("button", { name: "Очистить" })).toHaveClass("ant-btn-dangerous");
  fireEvent.click(within(dialog).getByRole("button", { name: "Отмена" }));
  await waitFor(() => expect(dialog).not.toBeVisible());
  expect(screen.getByRole("cell", { name: "Карточки товаров" })).toBeVisible();
  expect(api).not.toHaveBeenCalledWith(historyUrl, expect.anything());
});

it("очищает историю со второй страницы, сбрасывает результаты и сохраняет параметры", async () => {
  const verdict = { code: "connected", message: "Прежняя проверка", http_status: 200, checked_at: metadata.created_at };
  const categories = Object.fromEntries(["common", "content", "prices", "statistics", "analytics", "finance"]
    .map((category) => [category, verdict]));
  const last = { kind: "connection", outcome: "complete", categories };
  const list = { total: 11, items: [savedJob], offset: 10 };
  respond(true, {
    "/status": { ...config, last_connection: last },
    "/downloads": { id: savedJob.id },
    "/jobs/operation": savedResult,
    "/jobs/operation/data/products?preview=true": ['{"vendorCode":"FIXTURE"}'],
    [firstPage]: { ...list, items: [{ ...savedJob, id: "earlier" }], offset: 0 },
    [`${firstPage}&anchor=operation`]: list,
    "/history?offset=10&limit=10": list,
  });
  const routes = vi.mocked(api).getMockImplementation()!;
  let cleared = false;
  let resolveClear: (value: unknown) => void = () => undefined;
  vi.mocked(api).mockImplementation((...args) => {
    if (args[0] === historyUrl) return new Promise((resolve) => {
      resolveClear = (value) => { cleared = true; resolve(value as never); };
    });
    if (cleared && args[0] === prefix + firstPage) return Promise.resolve({ total: 0, items: [] } as never);
    return routes(...args);
  });
  renderHistory("operation");
  await screen.findByRole("cell", { name: "Карточки товаров" });
  expect(await screen.findAllByText("Прежняя проверка")).toHaveLength(6);
  const orders = await openSource("Заказы");
  await chooseFullDownload(orders);
  fireEvent.change(screen.getByLabelText("Начало периода:"), { target: { value: "2026-11-01" } });
  fireEvent.click(screen.getByRole("button", { name: "Получить данные" }));
  await screen.findByText("Результаты получения");
  fireEvent.click(await screen.findByText("2", { selector: ".ant-pagination-item a" }));
  await screen.findByRole("button", { name: "Свернуть детали операции" });
  await waitFor(() => expect(screen.getAllByText("Скачать манифест")).toHaveLength(2));
  window.history.replaceState(null, "", "/#/administration/api-wb?job=operation");
  const dialog = await openClearDialog();
  const confirm = within(dialog).getByRole("button", { name: "Очистить" });
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(vi.mocked(api).mock.calls.filter(([url]) => url === historyUrl)).toHaveLength(1);
  resolveClear({ deleted_ids: ["operation", "earlier"], failed: 0, last_connection: null });
  expect(await screen.findByText("История технических операций очищена.")).toBeVisible();
  expect(await screen.findByText("Сохраненных операций пока нет")).toBeVisible();
  expect(screen.queryByText("Результаты получения")).not.toBeInTheDocument();
  expect(screen.queryByText("Прежняя проверка")).not.toBeInTheDocument();
  expect(document.querySelector(".ved-operation-status")).toBeNull();
  expect(screen.getByRole("button", { name: "Заказы" })).toHaveAttribute("aria-expanded", "true");
  expect(orders.getByTitle("Полное получение")).toBeVisible();
  expect(screen.getByLabelText("Начало периода:")).toHaveValue("2026-11-01");
  expect(screen.getByText("Токен настроен")).toBeVisible();
  expect(screen.getByRole("button", { name: "Получить данные" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Очистить историю" })).toBeDisabled();
  expect(window.location.hash).toBe("#/administration/api-wb");
});

it.each(["partial", "conflict"])("обновляет историю при ошибке очистки (%s)", async (scenario) => {
  respond(true, { [firstPage]: { total: 2, items: [savedJob, { ...savedJob, id: "other",
    summary: { sources: ["prices"], duration_seconds: 10 } }] } });
  const routes = vi.mocked(api).getMockImplementation()!;
  let attempted = false;
  vi.mocked(api).mockImplementation((...args) => {
    if (args[0] === historyUrl) {
      attempted = true;
      return scenario === "partial"
        ? Promise.resolve({ deleted_ids: ["other"], failed: 1, last_connection: null } as never)
        : Promise.reject(new Error("Дождитесь завершения всех технических операций Wildberries."));
    }
    if (attempted && args[0] === prefix + firstPage) {
      return Promise.resolve({ total: 1, items: [savedJob], active: scenario === "conflict" ? 1 : 0 } as never);
    }
    return routes(...args);
  });
  renderHistory();
  const history = within((await screen.findByText("История технических операций")).closest(".ant-card") as HTMLElement);
  await history.findByRole("cell", { name: "Цены и скидки" });
  const dialog = await openClearDialog();
  fireEvent.click(within(dialog).getByRole("button", { name: "Очистить" }));
  expect(await screen.findByText(scenario === "partial" ? /История очищена частично/ : /Дождитесь завершения/)).toBeVisible();
  await waitFor(() => expect(history.queryByRole("cell", { name: "Цены и скидки" })).not.toBeInTheDocument());
  expect(screen.getByRole("cell", { name: "Карточки товаров" })).toBeVisible();
  const clear = screen.getByRole("button", { name: "Очистить историю" });
  if (scenario === "conflict") expect(clear).toBeDisabled();
  else expect(clear).toBeEnabled();
});

it("показывает сводку, длительность и столбец выбора в конце", { timeout: 15000 }, async () => {
  respond(true, { [firstPage]: { total: 3, items: [
    { ...savedJob, summary: { sources: ["products", "orders", "stocks_wb"], snapshot: true,
      periods: [{ start: "2026-11-01", end: "2026-11-30" }], records: 22057, duration_seconds: 72 } },
    { ...savedJob, id: "check", kind: "connection", summary: { categories: 6, duration_seconds: 8 } },
    { ...savedJob, id: "active", status: "running" },
  ] } });
  renderHistory();
  const history = (await screen.findByText("История технических операций")).closest(".ant-card") as HTMLElement;
  const scope = within(history);
  expect(scope.getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual(
    ["", "Дата", "Операция", "Источники", "Период", "Записей", "Длительность", "Статус", ""],
  );
  expect(await scope.findByRole("cell", { name: "Карточки товаров, Заказы +1" })).toBeVisible();
  expect(scope.getByRole("cell", { name: "01.11.2026 - 30.11.2026 + снимок" })).toBeVisible();
  expect(scope.getByRole("cell", { name: /22\s057/ })).toBeVisible();
  expect(scope.getByRole("cell", { name: "1 мин. 12 сек." })).toBeVisible();
  const check = scope.getByRole("row", { name: /Проверка подключения 6 категорий API/ });
  expect(within(check).getByRole("cell", { name: "8 сек." })).toBeVisible();
  expect(within(scope.getByRole("row", { name: /Выполняется/ })).getByRole("checkbox")).toBeDisabled();
  expect(scope.getByRole("button", { name: "Удалить выбранные" })).toBeDisabled();
});

it("удаляет выбор с двух страниц и оставляет невыбранные результаты", { timeout: 15000 }, async () => {
  const other = { ...savedJob, id: "other", summary: { sources: ["sales"], duration_seconds: 15 } };
  const last = { ...savedJob, id: "last", summary: { sources: ["finance"], duration_seconds: 19 } };
  const page2 = "/history?offset=10&limit=10";
  const selectionUrl = historyUrl + "/selection";
  respond(true, {
    [firstPage]: { total: 11, items: [savedJob, other] }, [page2]: { total: 11, items: [last], offset: 10 },
    "/downloads": { id: savedJob.id }, "/jobs/operation": savedResult, "/jobs/other": { ...savedResult, id: "other" },
  });
  const routes = vi.mocked(api).getMockImplementation()!;
  let removed = false;
  vi.mocked(api).mockImplementation((...args) => {
    const [url, options] = args;
    if (url === selectionUrl) {
      const { ids } = JSON.parse(String(options?.body));
      if (options?.method === "DELETE") {
        removed = true;
        return Promise.resolve({ deleted_ids: ids, failed: 0, last_connection: null } as never);
      }
      return Promise.resolve({ ids } as never);
    }
    if (removed && url === prefix + page2) return Promise.resolve({ total: 9, items: [], offset: 10 } as never);
    if (removed && url === prefix + firstPage) return Promise.resolve({ total: 9, items: [savedJob] } as never);
    return routes(...args);
  });
  renderHistory();
  const historyTitle = await screen.findByText("История технических операций", { selector: ".ant-card-head-title" });
  const history = within(historyTitle.closest<HTMLElement>(".wb-history-card")!);
  const selectPage = () => history.getByRole("checkbox", { name: "Выбрать все операции текущей страницы" });
  const deleteSelected = () => history.getByRole("button", { name: "Удалить выбранные (2)" });
  const sales = (await history.findByText("Продажи и возвраты", { selector: ".wb-history-text" })).closest("tr")!;
  const salesSelection = within(sales).getByRole("checkbox");
  fireEvent.click(salesSelection);
  expect(within(sales).getByRole("button", { name: "Раскрыть детали операции" })).toBeVisible();
  expect(selectPage()).toBePartiallyChecked();
  fireEvent.click((await openSource("Каталог товаров")).getByRole("button", { name: "Получить данные" }));
  await screen.findByText("Результаты получения");
  fireEvent.click(screen.getByText("2", { selector: ".ant-pagination-item a" }));
  await history.findByText("Финансовые отчеты", { selector: ".wb-history-text" });
  fireEvent.click(selectPage());
  fireEvent.click(deleteSelected());
  await screen.findByText("Удалить выбранные операции и их результаты (2)?");
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("(2)");
  fireEvent.click(within(dialog).getByRole("button", { name: "Отмена" }));
  await waitFor(() => expect(dialog).not.toBeVisible());
  expect(vi.mocked(api).mock.calls.some(([url, options]) => url === selectionUrl && options?.method === "DELETE")).toBe(false);
  fireEvent.click(deleteSelected());
  await screen.findByText("Удалить выбранные операции и их результаты (2)?");
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Удалить" }));
  expect(await screen.findByText("Выбранные операции удалены")).toBeVisible();
  expect(await history.findByText("Карточки товаров", { selector: ".wb-history-text" })).toBeVisible();
  expect(screen.getByText("Результаты получения")).toBeVisible();
  expect(api).toHaveBeenCalledWith(selectionUrl, expect.objectContaining({ method: "DELETE", body: '{"ids":["other","last"]}' }));
});

it("показывает контрольное получение в истории без идентификатора цикла", async () => {
  respond(true, { "/history?offset=0&limit=10": { total: 1, items: [{
    ...metadata, status: "completed", kind: "download", outcome: "complete", mode: "full",
    trigger: "control", control_cycle: "077a361f29f346fcbf5c80868767c30e",
    summary: { sources: ["products"], duration_seconds: 30, records: 2 },
  }] } });
  render(<WildberriesPage jobId={null} />);
  expect(await screen.findByText("Контрольное получение")).toBeVisible();
  expect(screen.queryByText(/077a361f/)).not.toBeInTheDocument();
});
