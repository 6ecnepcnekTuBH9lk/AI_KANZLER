import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import ProductMatchingPage from "./ProductMatchingPage";
import styles from "../style.css?inline";

const base = "/api/product-matching";
const guid = "7554bc6c-7a27-42a9-8ec1-e38bcf4f50c7";
const scope = { market: "lamoda", model: "FBS", account: "123" };
const candidate = { item: guid, characteristic: "", code: "00042", article: "A-12", name: "Куртка", size: "48" };
const labels = {
  statuses: {
    review: "Требуется проверка", automatic: "Сопоставлено автоматически", manual: "Подтверждено вручную",
    conflict: "Конфликт", ambiguous: "Неоднозначное соответствие", not_found: "Соответствие не найдено",
  },
  warnings: { size_unverified: "Сопоставимость шкал не подтверждена" },
  methods: { article_size: "По артикулу и размеру" },
};
const entry = {
  id: "external-key", product: { scope, article: "A-12", name: "Товар для проверки", brand: "Бренд",
    sizes: ["48"], barcodes: ["000123"], identifiers: { sku: "L-01" } },
  decision: { status: "review", method: "article_size", warnings: ["size_unverified"],
    candidates: [candidate], evidence: [{ code: "000123", kind: "internal" }],
    target: null as typeof candidate | null, identifiable: false, quantity_valid: false },
  available: 1, master: "catalog-version", revision: 5,
};

beforeAll(() => {
  window.matchMedia = vi.fn().mockImplementation((query) => ({
    matches: false, media: query, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function setup({ operation, status = "completed", record = entry, error }:
  { operation?: object; status?: string; record?: typeof entry; error?: string } = {}) {
  const fetch = vi.fn(async (path: string) => {
    const data = path === base + "/status"
      ? {
        master: { formed_at: "2026-01-01" }, operation, state: status, error,
        automatic: true, interval_seconds: 900, last_check_at: "2026-12-16T10:00:00Z",
        next_check_at: "2026-12-16T10:15:00Z", last: "2026-12-16T09:59:00Z", labels,
        sources: [scope, { ...scope, model: "FBO" }, ...["yandex", "ozon", "wb"].map((market) => ({ ...scope, market, model: "" }))],
        summary: [{ ...scope, scope: "lamoda-fbs", total: 1, counts: {}, warnings: 0, coverage: 0 }],
      }
      : path === base + "/items/external-key"
        ? record
        : path.startsWith(base + "/history?")
          ? { items: [
            { id: "run", status: "completed", variants: 42, trigger: "manual" },
            { id: "run2", status: "completed", variants: 13, trigger: "automatic" },
          ], total: 26 }
        : path.includes("/history")
          ? { items: [{
            revision: 4, created: "2026-12-16T09:53:00Z", source: "manual", available: 1,
            reason: "Проверено · реквизиты", decision: { ...record.decision, status: "manual", target: candidate },
          }, {
            revision: 3, created: "2026-12-16T09:50:00Z", source: "automatic", available: 1,
            reason: "", decision: { ...record.decision, status: "automatic", target: candidate },
          }] }
          : path.startsWith(base + "/items?")
            ? { items: [record], total: 1 }
            : { state: "queued" };
    return new Response(JSON.stringify(data), { status: 200 });
  });
  vi.stubGlobal("fetch", fetch);
  render(<ProductMatchingPage />);
  return fetch;
}

it("показывает ход фоновой операции и четыре вкладки", async () => {
  setup({ status: "running", operation: { status: "running", progress: 35, message: "Поиск по штрихкодам справочника 1С" } });
  expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
    "Обзор", "Соответствия", "Проблемы", "История",
  ]);
  expect(await screen.findByText("Поиск по штрихкодам справочника 1С")).toBeVisible();
  expect(screen.getByText("выполняется сопоставление...")).toHaveProperty("tagName", "EM");
  expect(screen.getByRole("button", { name: "Проверить обновления" })).toBeDisabled();
});

it("показывает показатели и источники в заданном порядке и проверяет обновления без выбора площадки", async () => {
  const request = setup();
  expect(await screen.findByText("сопоставление выполнено")).toHaveProperty("tagName", "EM");
  expect(screen.getByText("каждые 15 минут")).toHaveProperty("tagName", "EM");
  const lines = screen.getByText("Статус:").closest(".ant-space");
  expect(Array.from(lines?.querySelectorAll("em") ?? []).map((item) => item.parentElement?.firstChild?.textContent?.trim()))
    .toEqual(["Статус:", "Последнее сопоставление:", "Справочник 1С:", "Автопроверка:",
      "Последняя проверка:", "Следующая проверка:", "Источники каталогов:"]);
  expect(screen.getByText("Wildberries, Ozon, Яндекс Маркет, Lamoda FBO, Lamoda FBS")).toHaveProperty("tagName", "EM");
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  expect(screen.getByRole("columnheader", { name: "Товарных вариантов" })).toBeInTheDocument();
  expect(screen.getByRole("columnheader", { name: "Сопоставлено автоматически" })).toBeInTheDocument();
  expect(screen.getByRole("columnheader", { name: "Сопоставлено вручную" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Проверить обновления" }));
  await waitFor(() => expect(request).toHaveBeenCalledWith(base + "/run", { method: "POST" }));
});

it("сохраняет сводку опубликованных результатов рядом с ошибкой", async () => {
  setup({ status: "failed", error: "Каталог не прошел проверку." });
  expect(await screen.findByText("ошибка сопоставления")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("Каталог не прошел проверку.");
  expect(screen.getByRole("cell", { name: "Lamoda FBS" })).toBeInTheDocument();
});

it("открывает проблему, показывает таблицу истории и подтверждает кандидата без комментария", async () => {
  const request = setup();
  fireEvent.click(screen.getByRole("tab", { name: "Проблемы" }));
  const link = await screen.findByRole("button", { name: "A-12" });
  expect(request.mock.calls.some(([url]) => url.includes("problem=all"))).toBe(true);
  fireEvent.click(link);
  const heading = await screen.findByText("Сведения о соответствии");
  const details = heading.closest<HTMLElement>('[role="dialog"]')!;
  expect(await within(details).findByText("000123")).toBeInTheDocument();
  expect(details).not.toHaveTextContent(guid);
  expect(details).not.toHaveTextContent("Найти товар 1С");
  expect(details).not.toHaveTextContent("Основания:");
  expect(within(details).getByText("Сопоставимость шкал не подтверждена")).toBeInTheDocument();
  expect(await within(details).findByText("Проверено - реквизиты")).toBeInTheDocument();
  expect(details.querySelectorAll(".ant-table-tbody > .ant-table-row")).toHaveLength(2);
  expect(within(details).getAllByText("00042 - A-12 - Куртка - 48").length).toBeGreaterThan(1);
  fireEvent.click(await within(details).findByRole("button", { name: "Выбрать" }));
  const confirmationHeading = await screen.findByText("Подтвердить выбранную связь?");
  const confirmation = confirmationHeading.closest<HTMLElement>('[role="dialog"]')!;
  const submit = within(confirmation).getByRole("button", { name: "Подтвердить" });
  expect(submit).toBeEnabled();
  expect(within(confirmation).getByRole("textbox", { name: "Комментарий (необязательно)" })).toHaveValue("");
  fireEvent.click(submit);
  await waitFor(() => expect(request).toHaveBeenCalledWith(base + "/items/external-key/decision",
    expect.objectContaining({ method: "POST", body: JSON.stringify({
      mode: "confirm", revision: 5, item: guid, characteristic: null, confirmed: true,
    }) }),
  ));
});

it("раздельно фильтрует Lamoda и скрывает основания и кандидатов у автоматической связи", async () => {
  const request = setup({ record: { ...entry, decision: { ...entry.decision, status: "automatic", target: candidate } } });
  fireEvent.click(screen.getByRole("tab", { name: "Соответствия" }));
  expect(screen.getByPlaceholderText("Поиск товара")).toHaveAccessibleDescription(/внешнему идентификатору/);
  expect(screen.queryByRole("combobox", { name: "Кабинет и модель" })).not.toBeInTheDocument();
  const select = screen.getByRole("combobox", { name: "Маркетплейс" });
  for (const model of ["FBO", "FBS"]) {
    fireEvent.mouseDown(select);
    fireEvent.click(await screen.findByText("Lamoda " + model, { selector: ".ant-select-item-option-content" }));
    await waitFor(() => expect(request.mock.calls.some(([url]) => url.includes("market=lamoda&model=" + model))).toBe(true));
  }
  fireEvent.click(await screen.findByRole("button", { name: "A-12" }));
  const details = (await screen.findByText("Сведения о соответствии")).closest<HTMLElement>('[role="dialog"]')!;
  expect(await within(details).findByText("Открыть карточку 1С")).toBeInTheDocument();
  expect(details).not.toHaveTextContent("Основания:");
  expect(details).not.toHaveTextContent("Кандидаты 1С");
  expect(within(details).queryByRole("button", { name: "Исправить соответствие" })).not.toBeInTheDocument();
  expect(details).not.toHaveTextContent("Найти товар 1С");
});

it.each(["Соответствия", "Проблемы"])("использует одинаковые колонки кандидатов при открытии из вкладки %s", async (tab) => {
  const second = {
    ...candidate, item: "8bd22c19-9511-480a-9325-66b40fc3d651",
    name: "Куртка с удлиненным названием модели для проверки переноса текста",
  };
  setup({ record: { ...entry, decision: { ...entry.decision, status: "conflict", candidates: [candidate, second] } } });
  fireEvent.click(screen.getByRole("tab", { name: tab }));
  fireEvent.click(await screen.findByRole("button", { name: "A-12" }));
  const details = (await screen.findByText("Сведения о соответствии")).closest<HTMLElement>('[role="dialog"]')!;
  const warning = await within(details).findByText("Сопоставимость шкал не подтверждена");
  const body = warning.closest(".matching-detail");
  expect(body).not.toBeNull();
  expect(details).not.toHaveTextContent("Основания:");
  expect(details).not.toHaveTextContent("Исправить соответствие");
  expect(within(details).getByText("История решений").parentElement).toHaveClass("matching-detail-section");
  const rows = [...details.querySelectorAll(".matching-candidate")];
  expect(rows).toHaveLength(2);
  for (const row of rows) {
    expect([...row.children].slice(1).map((action) => action.textContent)).toEqual(["Карточка 1С", "Выбрать"]);
  }
  const style = document.createElement("style");
  style.textContent = styles;
  document.head.append(style);
  try {
    expect(getComputedStyle(body!).display).toBe("grid");
    expect(getComputedStyle(body!).gap).toBe("var(--module-block-gap)");
    const tracks = rows.map((row) => getComputedStyle(row).gridTemplateColumns);
    expect(tracks).toEqual(Array(2).fill("minmax(0, 1fr) repeat(2, clamp(5.25rem, 18vw, 7.5rem))"));
    for (const title of details.querySelectorAll(".matching-detail-title")) {
      expect(getComputedStyle(title).margin).toBe("0px");
    }
  } finally {
    style.remove();
  }
});

it.each(["manual", "ambiguous", "not_found"])("скрывает основания в состоянии %s", async (status) => {
  setup({ record: { ...entry, decision: { ...entry.decision, status, candidates: [], target: status === "manual" ? candidate : null } } });
  fireEvent.click(screen.getByRole("tab", { name: "Соответствия" }));
  fireEvent.click(await screen.findByRole("button", { name: "A-12" }));
  const details = (await screen.findByText("Сведения о соответствии")).closest<HTMLElement>('[role="dialog"]')!;
  expect(await within(details).findByText("Сопоставимость шкал не подтверждена")).toBeInTheDocument();
  expect(details).not.toHaveTextContent("Основания:");
  expect(details).not.toHaveTextContent("Исправить соответствие");
  expect(Boolean(within(details).queryByText("Кандидаты 1С не найдены."))).toBe(status !== "manual");
});

it("загружает историю запусков только на отдельной вкладке", async () => {
  const request = setup();
  await screen.findByText("сопоставление выполнено");
  const history = () => request.mock.calls.filter(([url]) => url.startsWith(base + "/history?"));
  expect(history()).toHaveLength(0);
  expect(screen.queryByText("История сопоставления номенклатуры")).toBeNull();
  fireEvent.click(screen.getByRole("tab", { name: "История" }));
  const journal = (await screen.findByText("История сопоставления номенклатуры")).closest<HTMLElement>(".ant-card")!;
  expect(await within(journal).findByText("42")).toBeVisible();
  expect(within(journal).getByLabelText("Выбрать запись 1")).toBeEnabled();
  expect(journal.querySelector(".ant-table-row-expand-icon, .ant-table-row-expand-icon-cell")).toBeNull();
  expect(history()).toHaveLength(1);
  const remove = within(journal).getByRole("button", { name: "Удалить выбранные" });
  expect(remove).toBeDisabled();
  fireEvent.click(within(journal).getByLabelText("Выбрать запись 1"));
  expect(remove).toBeEnabled();
  fireEvent.click(within(journal).getByLabelText("Выбрать запись 2"));
  fireEvent.click(within(journal).getByText("Удалить выбранные (2)"));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Удалить" }));
  await waitFor(() => expect(request).toHaveBeenCalledWith("/api/journals/matching", expect.objectContaining({
    method: "DELETE", body: JSON.stringify({ ids: ["run", "run2"] }),
  })));
  await waitFor(() => expect(history()).toHaveLength(2));
  fireEvent.click(within(journal).getByTitle("2"));
  await waitFor(() => expect(history().at(-1)?.[0]).toContain("offset=25"));
  expect(within(journal).getByRole("button", { name: "Очистить историю" })).toBeEnabled();
  fireEvent.click(screen.getByRole("tab", { name: "Обзор" }));
  expect(screen.queryByText("История сопоставления номенклатуры")).toBeNull();
});
