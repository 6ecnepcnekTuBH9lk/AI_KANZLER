import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import MasterDataPage from "./MasterDataPage";

beforeAll(() => {
  window.matchMedia = vi.fn().mockImplementation((query) => ({
    matches: false,
    media: query,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const version = {
  id: "v1",
  export_id: "1914e68c-55e8-11e4-a9c6-20cf3064894d",
  formed_at: "2026-11-01T00:00:00",
  completed_at: "2026-11-01T01:00:00",
  imported_at: "2026-11-01T01:01:00",
  bytes: 2048,
  sqlite_bytes: 4096,
  status: "verified",
  summary: {
    counts: {
      items: 10000,
      characteristics: 3,
      barcodes: 4,
      packages: 5,
      properties: 6,
      costs: 7,
    },
    variants: 1,
    quarantine: 1,
    issues: {
      "local:missing_characteristic:barcodes": 1,
      "local:invalid_record:items": 2,
      "warning:invalid_gtin:barcodes": 4,
      "critical:diagnostic:items": 2,
    },
    timings: { before_activation: 289.3 },
  },
  comparison: { issues: {} },
};
const base = {
  automatic: true,
  interval_seconds: 900,
  source: "Номенклатура / Номенклатура.json",
  source_status: "available",
  protected: [],
};
const technicalId = version.export_id;
const brandRef = {
  Идентификатор: technicalId,
  Представление: "INSTITUTE OF FORM KANZLER",
  Тип: "Справочник.Марки",
};
const fixtureChildren = {
  characteristics: [
    {
      id: technicalId,
      name: "S",
      source: {
        Наименование: "S",
        НаименованиеПолное: "Малый размер",
        ПометкаУдаления: false,
      },
    },
  ],
  barcodes: [
    {
      id: "bar1",
      code: "001234",
      characteristic_label: "S",
      package_label: "штука",
      source: {
        Штрихкод: "001234",
        ИдентификаторХарактеристики: technicalId,
        ЭтоGTIN: false,
      },
    },
    {
      id: "bar2",
      code: "000019",
      characteristic_label: "Характеристика не найдена",
      package_label: "Упаковка не найдена",
    },
  ],
  packages: [
    {
      id: technicalId,
      name: "штука",
      numerator: "0",
      denominator: "0",
      source: {
        ЕдиницаИзмерения: { Представление: "шт." },
        Вес: "0.025",
        ПометкаУдаления: true,
      },
    },
  ],
  properties: [
    {
      id: "color",
      name: "Цвет",
      value_type: "Дополнительное значение",
      source: {
        Значение: { Представление: "Синий", Идентификатор: technicalId },
      },
    },
    {
      id: "description",
      name: "Состав",
      value_type: "Строка",
      source: { Значение: "Текст {с фигурными скобками}" },
    },
    {
      id: "flag",
      name: "Признак",
      value_type: "Булево",
      source: { Значение: false },
    },
    {
      id: "number",
      name: "Плотность",
      value_type: "Число",
      source: { Значение: "1.000000001" },
    },
  ],
  costs: [
    {
      id: "cost1",
      period: "2026-09-04T13:47:58",
      full_cost: "3559.67000000000001",
      quantity: "1",
      characteristic_label: "S",
      source: {
        ЦенаПолнаяРегл: "3559.67000000000001",
        ИдентификаторДокументаПоставки: technicalId,
      },
      cost_reference_labels: { ДокументПоставки: "Поставка 458" },
    },
  ],
  issues: [
    {
      id: 2,
      item: "item1",
      item_label: "271881",
      severity: "warning",
      code: "variant_without_cost",
      message: "Отсутствует себестоимость",
      characteristic_label: "S",
      barcode: "001234",
      usage: "no_cost",
    },
  ],
};

function routeFixture(status: unknown, failedHistory = false) {
  return vi.fn<(input: string, options?: RequestInit) => Promise<Response>>(
    async (input) => {
      const path = String(input);
      if (path.endsWith("/status")) return Response.json(status);
      if (path.endsWith("/check")) return Response.json({ state: "queued" });
      const section = path.match(/\/items\/item1\/(\w+)\?/)?.[1] as
        keyof typeof fixtureChildren | undefined;
      if (section && Object.hasOwn(fixtureChildren, section)) {
        const items = fixtureChildren[section];
        return Response.json({ items, total: items.length });
      }
      if (path.endsWith("/filters"))
        return Response.json({
          brand: [{ value: technicalId, label: brandRef.Представление }],
          category: [{ value: "jackets", label: "Пиджаки" }],
        });
      if (path.includes("/items?"))
        return Response.json({
          items: [
            {
              id: "item1",
              code: "271881",
              article: "A",
              name: "Изделие",
              brand_label: brandRef.Представление,
              collection_label: "Весна-Лето 2027",
              deletion: false,
            },
          ],
          total: 30,
        });
      if (path.endsWith("/items/item1"))
        return Response.json({
          item: {
            id: "item1",
            source: {
              Наименование: "Контрольное изделие",
              Марка: brandRef,
              ТоварнаяКатегория: { Представление: "Пиджаки" },
              ИдентификаторНоменклатуры: technicalId,
              ПометкаУдаления: false,
            },
          },
        });
      if (path.includes("/issues?"))
        return Response.json({
          items: [
            {
              id: 1,
              severity: "local",
              message: "Нет характеристики",
              barcode: "001",
              usage: "quarantine",
              item: "item1",
              item_label: "271881",
              section: "barcodes",
              characteristic_label: "Характеристика не найдена",
            },
          ],
          labels: { missing_characteristic: "Характеристика отсутствует" },
          total: 1,
        });
      if (path.includes("/history?"))
        return Response.json({
          items: [
            {
              id: "job",
              status: failedHistory ? "failed" : "completed",
              message: failedHistory
                ? "Импорт прерван"
                : "Справочник номенклатуры обновлен.",
              error: failedHistory
                ? { message: "Недостаточно свободного места" }
                : undefined,
              created_at: "2026-11-01",
              version: failedHistory ? undefined : version,
            },
          ],
          total: 1,
        });
      return Response.json({ items: [], total: 0 });
    },
  );
}

describe("master data administration", () => {
  it("opens on the overview without credentials when the source is unavailable", async () => {
    const mock = routeFixture({
      ...base,
      source_status: "unavailable",
      check_status: "unavailable",
      check_message: "Нет доступа к SMB",
    });
    vi.stubGlobal("fetch", mock);
    render(<MasterDataPage />);
    expect(mock).toHaveBeenCalledWith(
      "/api/master-data/status",
      expect.anything(),
    );
    expect(
      screen.getByRole("heading", { name: "Справочник номенклатуры 1С" }),
    ).toBeVisible();
    expect(
      within(screen.getByRole("navigation")).getByText(
        "Справочник номенклатуры 1С",
      ),
    ).toBeVisible();
    expect(
      screen.getByText(
        "Номенклатура, характеристики и история плановой себестоимости.",
      ),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Открыть справочник" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByLabelText("Токен администратора"),
    ).not.toBeInTheDocument();
    await screen.findByText("Активная версия отсутствует");
    expect(screen.getByText("источник недоступен")).toBeVisible();
    expect(screen.getByRole("tab", { name: "Обзор" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByText("Нет доступа к SMB")).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Проверить обновления" }),
    );
    await waitFor(() =>
      expect(mock).toHaveBeenCalledWith(
        "/api/master-data/check",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    for (const [, options] of mock.mock.calls) {
      expect(new Headers(options?.headers).has("Authorization")).toBe(false);
    }
  });
  it("supports the four views and the detail drawer", async () => {
    const mock = routeFixture({
      ...base,
      active: version,
      check_status: "active",
    });
    vi.stubGlobal("fetch", mock);
    render(<MasterDataPage />);
    await screen.findByRole("tab", { name: "Каталог" });
    fireEvent.click(screen.getByRole("tab", { name: "Каталог" }));
    fireEvent.click(await screen.findByRole("button", { name: "271881" }));
    await screen.findByText("Контрольное изделие");
    fireEvent.click(
      screen.getByRole("tab", { name: "История плановой себестоимости" }),
    );
    await screen.findByText(/3\s559,67000000000001/);
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(screen.getByRole("tab", { name: "Диагностика" }));
    await screen.findByText("Нет характеристики");
    expect(
      screen.queryByRole("button", { name: "Скачать CSV" }),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "История" }));
    await screen.findByRole("button", { name: "Открыть" });
    for (const [, options] of mock.mock.calls) {
      expect(new Headers(options?.headers).has("Authorization")).toBe(false);
    }
  });
  it("blocks a duplicate request during an import", async () => {
    vi.stubGlobal(
      "fetch",
      routeFixture({
        ...base,
        active: version,
        check_status: "importing",
        operation: {
          id: "one",
          created_at: "2026-11-01T01:02:00",
          progress: 25,
          status: "running",
          message: "Чтение файла",
        },
      }),
    );
    render(<MasterDataPage />);
    await screen.findByText("Чтение файла");
    expect(screen.getByText("выполняется импорт...")).toBeVisible();
    expect(
      screen.getByRole("table", { name: "Сведения об активной версии" }),
    ).toBeVisible();
    const progress = screen.getByRole("progressbar", {
      name: "Прогресс задания",
    });
    expect(progress).toHaveClass("ved-operation-progress");
    expect(progress).toHaveAttribute("data-active", "true");
    expect(progress).toHaveAttribute("aria-valuenow", "25");
    expect(progress.querySelector(".ved-operation-progress-fill")).toHaveStyle({
      width: "25%",
    });
    expect(screen.getByLabelText("Прогресс 25 %")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Проверить обновления" }),
    ).toBeDisabled();
  });
});

describe("catalogue and product presentation", () => {
  it.each([false, true])(
    "shows useful operation details when failed=%s",
    async (failed) => {
      vi.stubGlobal(
        "fetch",
        routeFixture(
          {
            ...base,
            active: version,
            previous: version,
            protected: ["protected"],
          },
          failed,
        ),
      );
      render(<MasterDataPage />);
      fireEvent.click(await screen.findByRole("tab", { name: "История" }));
      const open = await screen.findByRole("button", { name: "Открыть" });
      expect(
        screen.queryByRole("button", { name: "Вернуть предыдущую версию" }),
      ).not.toBeInTheDocument();
      expect(screen.queryByText(/Защищенные версии/)).not.toBeInTheDocument();
      if (!failed) expect(screen.getByText("Активная")).toBeVisible();
      fireEvent.click(open);
      const title = await screen.findByText(
        "Операция справочника номенклатуры",
      );
      expect(title.closest(".ant-modal")).not.toHaveTextContent(technicalId);
      const modal = title.closest(".ant-modal");
      expect(modal).not.toHaveTextContent("ID версии");
      expect(modal).not.toHaveTextContent("Справочник номенклатуры обновлен.");
      if (failed)
        expect(modal).toHaveTextContent("Недостаточно свободного места");
      else expect(modal).toHaveTextContent("Начало выгрузки 1С");
    },
  );

  it("lays out both diagnostic tables and keeps the server filters", async () => {
    const fetcher = routeFixture({ ...base, active: version });
    vi.stubGlobal("fetch", fetcher);
    render(<MasterDataPage />);
    fireEvent.click(await screen.findByRole("tab", { name: "Диагностика" }));
    await screen.findByText("Нет характеристики");
    expect(screen.getByText("Карантин: 1")).toHaveClass("master-quarantine");
    const columns = (header: string) =>
      screen
        .getByRole("columnheader", { name: header })
        .closest("table")
        ?.querySelectorAll("col");
    const proportions = (header: string) =>
      Array.from(columns(header) ?? [])
        .map((col) => col.style.width)
        .filter((width) => width.endsWith("%"));
    expect(proportions("Изменение")).toEqual([
      "18%",
      "23%",
      "14%",
      "8%",
      "9%",
      "13%",
      "15%",
    ]);
    expect(proportions("Товар")).toEqual([
      "17%",
      "20%",
      "17%",
      "12%",
      "15%",
      "11%",
      "8%",
    ]);
    const level = screen.getByRole("combobox", { name: "Уровень" });
    expect(level.closest(".master-diagnostics-filters")).toContainElement(
      screen.getByRole("combobox", { name: "Тип проблемы" }),
    );
    fireEvent.mouseDown(level);
    const warning = await screen.findByText("Предупреждение", {
      selector: ".ant-select-item-option-content",
    });
    fireEvent.click(warning);
    await waitFor(() =>
      expect(fetcher).toHaveBeenCalledWith(
        expect.stringContaining("/issues?severity=warning&offset=0"),
        expect.anything(),
      ),
    );
  });

  it("keeps the column order and resets server paging when sort or filter changes", async () => {
    const fetcher = routeFixture({ ...base, active: version });
    vi.stubGlobal("fetch", fetcher);
    render(<MasterDataPage />);
    fireEvent.click(await screen.findByRole("tab", { name: "Каталог" }));
    await screen.findByRole("button", { name: "271881" });
    const request = (query: string) =>
      expect(
        fetcher.mock.calls.some(
          ([path]) =>
            path.startsWith("/api/master-data/items?") && path.includes(query),
        ),
      ).toBe(true);
    request("sort=code&descending=true&offset=0");
    const filters = screen
      .getByRole("searchbox", { name: "Поиск в каталоге" })
      .closest(".master-catalog-filters") as HTMLElement;
    expect(
      Array.from(filters.querySelectorAll("input"), (input) =>
        input.getAttribute("aria-label"),
      ),
    ).toEqual([
      "Поиск в каталоге",
      "Сортировка",
      "Вид номенклатуры",
      "Коллекция",
      "Бренд",
      "Качество",
      "Пометка удаления",
    ]);
    expect(
      screen.getAllByRole("columnheader").map((node) => node.textContent),
    ).toEqual([
      "Код",
      "Артикул",
      "Наименование",
      "Бренд",
      "Коллекция",
      "Удаление",
    ]);
    expect(
      Array.from(
        screen.getByRole("table").querySelectorAll("col"),
        (col) => col.style.width,
      ),
    ).toEqual(["9%", "18%", "21%", "21%", "18%", "13%"]);
    expect(
      screen
        .getByRole("combobox", { name: "Сортировка" })
        .closest(".master-select-sort"),
    ).toBeInTheDocument();
    expect(screen.getByText(brandRef.Представление)).toBeVisible();
    expect(screen.getByText("Весна-Лето 2027")).toBeVisible();
    expect(screen.getByText("Нет")).toBeVisible();
    fireEvent.click(screen.getByTitle("2"));
    await waitFor(() => request("sort=code&descending=true&offset=25"));
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "Сортировка" }));
    fireEvent.click(await screen.findByText("По возрастанию бренда"));
    await waitFor(() => request("sort=brand&descending=false&offset=0"));
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "Бренд" }));
    const options = await screen.findAllByText(brandRef.Представление);
    fireEvent.click(
      options.find((node) =>
        node.classList.contains("ant-select-item-option-content"),
      )!,
    );
    await waitFor(() =>
      request("sort=brand&descending=false&offset=0&brand=" + technicalId),
    );
    const catalogRequests = fetcher.mock.calls
      .map(([path]) => new URL(path, "http://localhost"))
      .filter((url) => url.pathname === "/api/master-data/items");
    expect(
      catalogRequests.every((url) => !url.searchParams.has("category")),
    ).toBe(true);
    expect(
      fetcher.mock.calls.some(([path]) => path.endsWith("/items/item1")),
    ).toBe(false);
  });

  it("shows readable values in each product tab and expands rows without exposing identifiers", async () => {
    vi.stubGlobal("fetch", routeFixture({ ...base, active: version }));
    render(<MasterDataPage />);
    fireEvent.click(await screen.findByRole("tab", { name: "Каталог" }));
    fireEvent.click(await screen.findByRole("button", { name: "271881" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText("Карточка товара")).toBeInTheDocument();
    expect(await dialog.findByText(brandRef.Представление)).toBeInTheDocument();
    expect(dialog.getByText("Товарная категория")).toBeInTheDocument();
    expect(dialog.getByText("Пиджаки")).toBeInTheDocument();
    expect(dialog.getByText("Нет")).toBeInTheDocument();

    fireEvent.click(dialog.getByRole("tab", { name: "Характеристики" }));
    expect(await dialog.findByText("S")).toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: /развернуть|expand/i }));
    expect(dialog.getByText("Малый размер")).toBeInTheDocument();

    fireEvent.click(dialog.getByRole("tab", { name: "Штрихкоды" }));
    expect(await dialog.findByText("001234")).toBeInTheDocument();
    expect(dialog.getByText("штука")).toBeInTheDocument();
    expect(dialog.getByText("Упаковка не найдена")).toBeInTheDocument();
    expect(dialog.getByText("Характеристика не найдена")).toBeInTheDocument();

    fireEvent.click(dialog.getByRole("tab", { name: "Упаковки" }));
    expect(await dialog.findByText("шт.")).toBeInTheDocument();
    expect(dialog.getAllByText("0")).toHaveLength(2);
    fireEvent.click(dialog.getByRole("button", { name: /развернуть|expand/i }));
    expect(dialog.getByText("0,025")).toBeInTheDocument();

    fireEvent.click(
      dialog.getByRole("tab", { name: "Дополнительные реквизиты" }),
    );
    expect(await dialog.findByText("Синий")).toBeInTheDocument();
    expect(
      dialog.getByText("Текст {с фигурными скобками}"),
    ).toBeInTheDocument();
    expect(dialog.getByText("Логическое")).toBeInTheDocument();
    expect(dialog.getByText("1,000000001")).toBeInTheDocument();

    fireEvent.click(
      dialog.getByRole("tab", { name: "История плановой себестоимости" }),
    );
    expect(
      await dialog.findByText(/3\s559,67000000000001/),
    ).toBeInTheDocument();
    expect(dialog.getByText("04.09.2026, 13:47:58")).toBeInTheDocument();
    expect(dialog.getByText("1", { selector: "td" })).toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: /развернуть|expand/i }));
    expect(dialog.getByText("Поставка 458")).toBeInTheDocument();

    fireEvent.click(dialog.getByRole("tab", { name: "Проблемы" }));
    expect(
      await dialog.findByText("Себестоимость недоступна"),
    ).toBeInTheDocument();
    expect(dialog.getByText("Отсутствует себестоимость")).toBeInTheDocument();
    const content = screen.getByRole("dialog").textContent;
    for (const hidden of [
      technicalId,
      "variant_without_cost",
      "Справочник.Марки",
      "GUID",
      "Пригодна",
    ]) {
      expect(content).not.toContain(hidden);
    }
  });
});

describe("overview", () => {
  it.each([
    ["active", "available", true, "актуальная версия", "файл доступен"],
    [
      "unchanged",
      "available",
      true,
      "обновление не требуется",
      "файл доступен",
    ],
    ["unavailable", "not_found", true, "файл не найден", "файл не найден"],
    [
      "unavailable",
      "dns_failure",
      true,
      "источник недоступен",
      "источник недоступен",
    ],
    ["failed", "available", true, "ошибка импорта", "файл доступен"],
    ["review", "available", true, "требуется проверка", "файл доступен"],
    [
      "rolled_back",
      "available",
      true,
      "восстановлена предыдущая версия",
      "файл доступен",
    ],
    ["detected", "available", true, "обнаружена новая версия", "файл доступен"],
    [
      undefined,
      undefined,
      false,
      "активная версия отсутствует",
      "еще не проверен",
    ],
    [
      undefined,
      undefined,
      true,
      "используется сохраненная версия",
      "еще не проверен",
    ],
  ])(
    "maps %s / %s / active=%s to the overview text",
    async (check_status, source_status, active, status, source) => {
      vi.stubGlobal(
        "fetch",
        routeFixture({
          ...base,
          check_status,
          source_status,
          active: active ? version : undefined,
        }),
      );
      render(<MasterDataPage />);
      expect((await screen.findByText(status)).tagName).toBe("EM");
      expect(screen.getByText("Номенклатура.json - " + source).tagName).toBe(
        "EM",
      );
      if (check_status === "failed" || check_status === "unavailable") {
        expect(
          screen.getByText(
            "Продолжает использоваться ранее активированная версия.",
          ),
        ).toBeVisible();
      }
    },
  );

  it("lays out five status rows with plain labels and italic values", async () => {
    const last = "2026-12-16T10:15:45";
    const next = "2026-12-16T10:30:45";
    vi.stubGlobal(
      "fetch",
      routeFixture({
        ...base,
        interval_seconds: 1800,
        last_check_at: last,
        next_check_at: next,
        active: version,
        check_status: "active",
      }),
    );
    render(<MasterDataPage />);
    await screen.findByText("актуальная версия");
    const expected = [
      ["Статус:", "актуальная версия"],
      ["Источник:", "Номенклатура.json - файл доступен"],
      ["Автопроверка:", "каждые 30 минут"],
      ["Последняя проверка:", new Date(last).toLocaleString("ru-RU")],
      ["Следующая проверка:", new Date(next).toLocaleString("ru-RU")],
    ];
    const values = expected.map(([label, value]) => {
      const row = screen.getByText(label);
      expect(row.tagName).toBe("SPAN");
      expect(row.querySelector("strong")).toBeNull();
      const emphasis = within(row).getByText(value);
      expect(emphasis.tagName).toBe("EM");
      return emphasis;
    });
    expect(Array.from(document.querySelectorAll(".ant-card em"))).toEqual(
      values,
    );
    expect(
      screen.getAllByRole("button").map((button) => button.textContent),
    ).toEqual(["Проверить обновления"]);
    expect(screen.getByRole("tab", { name: "Диагностика" })).toBeVisible();
    expect(screen.getByRole("tab", { name: "История" })).toBeVisible();
  });

  it("shows disabled automatic checks and dashes for missing dates", async () => {
    vi.stubGlobal("fetch", routeFixture({ ...base, automatic: false }));
    render(<MasterDataPage />);
    expect(await screen.findByText("отключена")).toBeVisible();
    for (const label of ["Последняя проверка:", "Следующая проверка:"]) {
      expect(within(screen.getByText(label)).getByText("—")).toBeVisible();
    }
  });

  it("shows two separate tables in the prescribed row order", async () => {
    vi.stubGlobal(
      "fetch",
      routeFixture({ ...base, active: version, check_status: "active" }),
    );
    render(<MasterDataPage />);
    const left = await screen.findByRole("table", {
      name: "Сведения об активной версии",
    });
    const right = screen.getByRole("table", {
      name: "Состав и качество данных активной версии",
    });
    expect(left.parentElement).toHaveClass("master-overview-tables");
    expect(Array.from(left.parentElement!.children)).toEqual([left, right]);
    expect(
      within(left)
        .getAllByRole("rowheader")
        .map((node) => node.textContent),
    ).toEqual([
      "Начало выгрузки 1С",
      "Окончание выгрузки 1С",
      "Импорт",
      "Время импорта",
      "Размер JSON",
      "Размер SQLite",
      "Номенклатура",
      "Дополнительные реквизиты",
    ]);
    expect(
      within(right)
        .getAllByRole("rowheader")
        .map((node) => node.textContent),
    ).toEqual([
      "Характеристики",
      "Штрихкоды",
      "История плановой себестоимости",
      "Варианты номенклатуры",
      "Локальные ошибки",
      "Предупреждения",
      "Карантин",
      "Критические ошибки",
    ]);
    expect(within(left).getByText("4 мин 49,3 с")).toBeVisible();
    expect(
      within(right)
        .getAllByRole("cell")
        .map((node) => node.textContent),
    ).toEqual(["3", "4", "7", "1", "3", "4", "1", "2"]);
  });

  it("keeps the active version visible while the status refreshes after a check", async () => {
    const initial = routeFixture({
      ...base,
      active: version,
      check_status: "active",
    });
    let respond!: (status: Response) => void;
    const next = new Promise<Response>((resolve) => {
      respond = resolve;
    });
    let checking = false;
    const mock = vi.fn((path: string, options?: RequestInit) => {
      if (checking && path.endsWith("/status")) return next;
      if (path.endsWith("/check")) checking = true;
      return initial(path, options);
    });
    vi.stubGlobal("fetch", mock);
    render(<MasterDataPage />);
    const table = await screen.findByRole("table", {
      name: "Сведения об активной версии",
    });
    const check = screen.getByRole("button", { name: "Проверить обновления" });
    fireEvent.click(check);
    await waitFor(() =>
      expect(
        mock.mock.calls.filter(([path]) => path.endsWith("/status")),
      ).toHaveLength(2),
    );
    expect(table).toBeVisible();
    expect(check).toBeDisabled();
    respond(
      Response.json({
        ...base,
        active: {
          ...version,
          summary: {
            ...version.summary,
            counts: { ...version.summary.counts, items: 42 },
          },
        },
        check_status: "active",
      }),
    );
    expect(await within(table).findByText("42")).toBeVisible();
    expect(check).toBeEnabled();
  });
});
