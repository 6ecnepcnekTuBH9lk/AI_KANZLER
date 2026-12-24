import { describe, it, expect, vi, afterEach } from "vitest";
import {
  act,
  render,
  screen,
  fireEvent,
  cleanup,
  within,
  waitFor,
} from "@testing-library/react";
import { ConfigProvider, App as AntApp } from "antd";
import App, { Details, Summary } from "./App";
import { format, isRunning } from "./api";
import { Operations } from "./pages/Operations";
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
  window.localStorage.clear();
});

it("показывает одинаковые иконки модулей на главной, в меню и каталоге проектов", async () => {
  const moduleIcons = {
    "Аналитика маркетплейсов": "pie-chart",
    "Анализ продаж": "bar-chart",
    "Подбор кодов ТН ВЭД": "tags",
    "Сопоставление сертификатов": "audit",
    "График отгрузок": "calendar",
    "Проверка отгрузочных документов": "file-search",
    "Сверка заказов и инвойсов": "swap",
    "KPI запаса": "dashboard",
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
    Response.json({ items: [], total: 0 }),
  );
  render(<App />);
  const navigation = within(screen.getByRole("navigation", { name: "Основная навигация" }));
  for (const [title, icon] of Object.entries(moduleIcons)) {
    const card = screen.getByRole("heading", { name: title, level: 3 }).closest(".module-card");
    expect(card?.querySelector("[data-icon]")).toHaveAttribute("data-icon", icon);
    expect(navigation.getByRole("link", { name: title }).querySelector("[data-icon]")).toHaveAttribute("data-icon", icon);
  }

  fireEvent.click(navigation.getByRole("link", { name: "Каталог проектов" }));
  await screen.findByRole("heading", { name: "Каталог проектов", level: 1 });
  for (const [title, icon] of Object.entries(moduleIcons)) {
    const link = screen.getByRole("link", { name: `Открыть «${title}»` });
    expect(link.querySelector("[data-icon]")).toHaveAttribute("data-icon", icon);
  }
});

it("убирает индикатор настроек при ошибке запроса", async () => {
  window.history.replaceState(null, "", "/#/settings");
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    String(url).endsWith("/settings")
      ? Response.json({ message: "Настройки недоступны." }, { status: 503 })
      : Response.json({ items: [], total: 0 }),
  );
  const { container } = render(<App />);
  expect(await screen.findByText("Настройки недоступны.")).toBeVisible();
  expect(container.querySelector(".ant-spin")).toBeNull();
});

it("показывает фактический прогресс анализа продаж общим компонентом ВЭД", async () => {
  window.history.replaceState(null, "", "/#/modules/merchandise?job=active");
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    Response.json(
      String(url) === "/api/jobs/active"
        ? {
            id: "active",
            module: "merchandise",
            status: "running",
            progress: 42,
            message: "Читаем источники",
            files: [],
          }
        : { files: {} },
    ),
  );
  render(<App />);
  const progress = await screen.findByRole("progressbar", {
    name: "Прогресс задания",
  });
  expect(progress).toHaveAttribute("aria-valuenow", "42");
  expect(progress).toHaveClass("ved-operation-progress");
  expect(screen.getByLabelText("Прогресс 42 %")).toBeVisible();
  expect(screen.getByText("Читаем источники")).toBeVisible();
  expect(screen.getByRole("status")).not.toHaveTextContent("Этап:");
  expect(screen.queryByText("Анализ коллекции")).not.toBeInTheDocument();
});

it("загружает справочник по роли и показывает замену сразу после сохранения", async () => {
  window.history.replaceState(null, "", "/#/modules/merchandise");
  const saved = {
    version: "partial",
    files: { report: { name: "Эталон.xlsx", updated_at: "2026-11-23" } },
  };
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(
      async (_, options) =>
        new Response(
          JSON.stringify(
            options?.method === "PUT" ? saved : { version: null, files: {} },
          ),
        ),
    );
  const { container } = render(<App />);
  await screen.findByText("Не загружены", { exact: true });
  expect(
    screen.getByRole("button", { name: "Актуальный анализ продаж" }),
  ).toBeVisible();
  expect(screen.getAllByRole("button", { name: /^Загрузить / })).toHaveLength(
    5,
  );
  expect(
    screen.queryByRole("button", { name: /справочники ZIP/ }),
  ).not.toBeInTheDocument();
  fireEvent.change(
    container.querySelector('.merchandise-references input[type="file"]')!,
    {
      target: { files: [new File(["book"], "Эталон.xlsx")] },
    },
  );
  expect(
    await screen.findByRole("button", { name: "Заменить Эталон отчета" }),
  ).toBeVisible();
  expect(screen.getByText("Сохранено 1 из 5")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Запустить анализ" }),
  ).toBeDisabled();
  expect(fetcher).toHaveBeenCalledWith(
    "/api/merchandise/references/report",
    expect.objectContaining({ method: "PUT" }),
  );
});

it("показывает статичные группы качества и ищет по русифицированным значениям", async () => {
  window.history.replaceState(null, "", "/#/modules/merchandise?job=done");
  let qualityRequests = 0;
  let resumeQuality: (() => void) | undefined;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const path = String(url);
    if (path.includes("/data-quality") && ++qualityRequests === 2) {
      await new Promise<void>((resolve) => {
        resumeQuality = resolve;
      });
    }
    return new Response(
      JSON.stringify(
        path.includes("/api/jobs/")
          ? {
              id: "done",
              module: "merchandise",
              status: "completed",
              title: "ОЗ26 · 30.08.2026",
              files: [{ name: "Прежний источник.xlsx" }],
              result: {
                summary: { count: 1 },
                counts: {},
                display_summary: {},
                schemas: {
                  "data-quality": [["message", "Проблема FACT"]],
                  articles: [["article", "Артикул"]],
                },
                quality_summary: [
                  { message: "Проверка Target ST — WB", affected_articles: 1 },
                ],
              },
            }
          : path.includes("/data-quality")
            ? {
                total: 1,
                items: [{ message: "Нет FACT за неделю" }],
              }
            : path.includes("/articles")
              ? { total: 1, items: [{ article: "6A-RESULT" }] }
              : { files: {}, version: null },
      ),
    );
  });
  render(<App />);
  await screen.findByText("Готово");
  expect(screen.queryByText("ОЗ26 - 30.08.2026")).not.toBeInTheDocument();
  expect(
    screen.queryByText("Источники открытого задания"),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "Качество данных" }));
  const group = screen.getByRole("region", { name: "Группы проблем - 1" });
  expect(group.querySelector("details")).toBeNull();
  expect(
    within(group).getByText(
      "Проверка целевого процента реализации - Аутлеты и маркетплейсы",
    ),
  ).toBeVisible();
  expect(
    await screen.findByText("Нет данных о продажах за неделю"),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Обновить" }),
  ).not.toBeInTheDocument();
  const search = screen.getByLabelText("Поиск по результатам");
  fireEvent.change(search, { target: { value: "продажах за неделю" } });
  expect(screen.getByText("Найдено: 1")).toBeVisible();
  fireEvent.change(search, { target: { value: "нет совпадений" } });
  expect(screen.getByText("Найдено: 0")).toBeVisible();
  fireEvent.click(screen.getByRole("tab", { name: "Артикулы" }));
  await screen.findByText("6A-RESULT");
  fireEvent.click(screen.getByRole("tab", { name: "Качество данных" }));
  await waitFor(() => expect(resumeQuality).toBeTypeOf("function"));
  fireEvent.click(screen.getByRole("tab", { name: "Артикулы" }));
  await screen.findByText("6A-RESULT");
  await act(async () => resumeQuality?.());
  expect(screen.getByText("6A-RESULT")).toBeVisible();
});

it("показывает в настройках четыре параметра из API", async () => {
  window.history.replaceState(null, "", "/#/settings");
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    Response.json(String(url).endsWith("/connections")
      ? { smb_username: true, smb_password: true, wb_token: true, ozon_client_id: true, ozon_api_key: true, yandex_market_api_key: true }
      : {
          version: "qa-1.3",
          storage: "Тестовое хранилище",
          max_upload_mb: 123,
          workers: 7,
          alta_source: "https://www.alta.ru/",
        }),
  );
  const { container } = render(<App />);
  expect(await screen.findByText("qa-1.3")).toBeVisible();
  expect(fetcher).toHaveBeenCalledWith(
    "/api/settings",
    expect.objectContaining({ signal: expect.any(AbortSignal) }),
  );
  expect(
    Array.from(
      screen
        .getByText("Параметры локальной платформы")
        .closest(".ant-card")!
        .querySelectorAll(".ant-descriptions-item-label"),
      (label) => label.textContent,
    ),
  ).toEqual([
    "Версия",
    "Хранилище",
    "Максимальный размер файла",
    "Одновременные задания",
  ]);
  expect(screen.getByText("Тестовое хранилище")).toBeVisible();
  expect(screen.getByText("123 МБ")).toBeVisible();
  expect(screen.getByText("7")).toBeVisible();
  expect(screen.queryByText("Правила обработки")).not.toBeInTheDocument();
  expect(container.querySelectorAll("main .ant-card")).toHaveLength(4);
  expect(screen.getByText("Обновление приложения")).toBeVisible();
  expect(screen.getByText("Версия qa-1.3")).toBeVisible();
  expect(screen.getByText("Пути к файлам")).toBeVisible();
  expect(screen.getByText("Настройки подключения")).toBeVisible();
  expect(screen.queryByText("Подключение к 1С")).not.toBeInTheDocument();
});

it.each([{ limit: 6 }, { limit: undefined }])(
  "показывает четыре колонки и рабочие действия в истории с limit=$limit",
  async ({ limit }) => {
    vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(
          JSON.stringify({
            total: 2,
            items: [
              {
                id: "saved",
                module: "tnved",
                status: "completed",
                title: "Задание ВЭД",
                created_at: "2026-11-19T10:00:00Z",
                output_name: "result.xlsx",
                files: [{ name: "Номенклатура.xlsx" }],
              },
              {
                id: "documents",
                module: "shipment_documents",
                status: "completed",
                title: "Отгрузочные документы",
                created_at: "2026-11-19T11:00:00Z",
                result: { reports: { ru: "ru.xlsx", en: "en.xlsx" } },
                files: [],
              },
            ],
          }),
        ),
    );
    render(<Operations limit={limit} />);
    expect(
      await screen.findByRole("link", { name: "Открыть: Задание ВЭД" }),
    ).toHaveAttribute("href", "#/modules/tnved?job=saved");
    expect(
      screen.getByRole("link", {
        name: limit ? "Скачать: Задание ВЭД" : "Excel",
      }),
    ).toHaveAttribute("href", "/api/tnved/runs/saved/export");
    const documentActions = screen
      .getByRole("link", { name: "Открыть: Отгрузочные документы" })
      .closest(".operation-actions");
    for (const language of ["ru", "en"]) {
      const link = screen.getByRole("link", {
        name: `${limit ? "Скачать" : "Excel"} ${language.toUpperCase()}`,
      });
      expect(documentActions).toContainElement(link);
      expect(link.querySelector('[data-icon="download"]')).toBeInTheDocument();
      expect(link).toHaveAttribute(
        "href",
        `/api/shipment-documents/runs/documents/export/${language}`,
      );
    }
    expect(
      screen.getAllByRole("columnheader").map((header) => header.textContent),
    ).toEqual(["Дата", "Модуль", "Статус", "Действия"]);
    expect(screen.queryByText("Номенклатура.xlsx")).not.toBeInTheDocument();
  },
);

it.each([
  ["merchandise", "Загрузите четыре актуальных файла, чтобы начать анализ"],
  ["tnved", "Выберите файлы для начала работы"],
  ["certificates", "Выберите файлы для начала работы"],
])("использует общую иллюстрацию заглушки для %s", async (module, message) => {
  window.history.replaceState(null, "", `/#/modules/${module}`);
  render(<App />);
  const empty = (await screen.findByText(message)).closest(".ant-empty");
  expect(empty?.querySelector(".ant-empty-image svg")).toBeInTheDocument();
  expect(empty?.closest(".ant-card")).toBeInTheDocument();
});
describe("Русский интерфейс", () => {
  it("разделяет коммерческий результат, операции и доказательства, поддерживает старые строки", () => {
    const view = render(
      <ConfigProvider>
        <Details
          onClose={() => {}}
          row={{
            article: "6A-TEST",
            status: "ХИТ",
            preliminary_band: "ХИТ",
            operational_state: "ТРЕБУЕТ ПРОВЕРКИ",
            operational_signal: "Проверить размеры",
            season_observation_days: 34,
            forecast: 2.5,
            weekly_actual: [],
            diagnosis: { evidence: [] },
          }}
        />
      </ConfigProvider>,
    );
    for (const heading of [
      "Коммерческий результат",
      "Операционная диагностика",
      "Прогноз",
      "Вторая волна",
      "Доказательства и качество данных",
    ])
      expect(
        screen.getByRole("heading", { name: heading }),
      ).toBeInTheDocument();
    expect(screen.getByText("Проверить размеры")).toBeInTheDocument();
    view.rerender(
      <ConfigProvider>
        <Details
          onClose={() => {}}
          row={{ article: "OLD", status: "РИСК", weekly_actual: [] }}
        />
      </ConfigProvider>,
    );
    expect(
      screen.getByText("Нет отдельной оценки в старом запуске"),
    ).toBeInTheDocument();
  });
  it("показывает известный итог, покрытие и управленческий смысл", () => {
    render(
      <ConfigProvider>
        <Summary
          result={{
            summary: {
              count: 37,
              planned_count: 23,
              plan_units: 123.45,
              coverage: {
                plan_units: { known_sum: 123.45, known_count: 23 },
              },
            },
            counts: {},
            display_summary: {},
            summary_rows: [
              {
                label: "Известный план",
                value: 123.45,
                format: "units",
                coverage: "23 / 37 артикулов",
                meaning: "Пропуски не заменены нулем",
              },
            ],
          }}
        />
      </ConfigProvider>,
    );
    expect(screen.getByText("23 / 37 артикулов")).toBeInTheDocument();
    expect(screen.getByText("Пропуски не заменены нулем")).toBeInTheDocument();
    expect(screen.queryByText(/123,4/)).not.toBeInTheDocument();
  });
  it("открывает оба реальных модуля без будущих заглушек", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ items: [], total: 0 })),
    );
    render(
      <ConfigProvider>
        <AntApp>
          <App />
        </AntApp>
      </ConfigProvider>,
    );
    expect(
      screen.getByRole("link", { name: "Открыть: Анализ продаж" }),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("link", { name: "Открыть: Подбор кодов ТН ВЭД" }),
    );
    expect(
      await screen.findByRole("heading", {
        name: "Подбор кодов ТН ВЭД",
        level: 1,
      }),
    ).toBeInTheDocument();
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    expect(
      screen.getByRole("button", { name: /Запустить классификацию/ }),
    ).toBeDisabled();
    expect(
      screen.queryByText("Мониторинг конкурентов"),
    ).not.toBeInTheDocument();
  });
  it("сохраняет различие нуля и отсутствующих показателей", () => {
    expect(format(null)).toBe("-");
    expect(format(0)).toBe("0");
    expect(format(0.85, "execution")).toMatch(/85/);
    expect(isRunning(null)).toBe(false);
  });
  it("показывает причины и verdict кандидатов без финального кода", () => {
    render(
      <ConfigProvider>
        <Details
          onClose={() => {}}
          row={{
            article: "TEST",
            name: "Джемпер",
            code: null,
            status: "Требуется уточнение",
            comment: "Не указана плотность вязки.",
            features: {
              kind: "джемпер",
              gender: "мужской",
              age: "взрослый",
              knit: true,
              material: "хлопок",
              main_text: "100% хлопок",
              details: {},
            },
            missing_input: ["12 петель по горизонтали"],
            missing_rule: [],
            candidates: [
              {
                code: "6110201000",
                verdict: "unresolved",
                description: "Легкий тонкий джемпер",
                missing_input: ["Плотность вязки"],
                conditions: [
                  { verdict: "unresolved", condition: "Измерение плотности" },
                ],
              },
            ],
          }}
        />
      </ConfigProvider>,
    );
    expect(screen.getByText("6110201000 - UNRESOLVED")).toBeInTheDocument();
    expect(screen.getByText("12 петель по горизонтали")).toBeInTheDocument();
    expect(screen.getByText("Код не подтвержден")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "6110201000" })).toHaveAttribute(
      "href",
      "https://www.alta.ru/tnved/code/6110201000/",
    );
  });
});

it("открывает сохраненную операцию по адресу с job и после повторного входа", async () => {
  const job = {
    id: "saved-job",
    module: "tnved",
    title: "Проверка номенклатуры",
    status: "completed",
    progress: 100,
    created_at: "2026-09-08T10:00:00Z",
    finished_at: "2026-09-08T10:02:00Z",
    message: "Готово",
    files: [],
    output_name: "result.xlsx",
    result: { total: 1, counts: {} },
  };
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(
    async (url) =>
      new Response(
        JSON.stringify(
          String(url).includes("/api/jobs/")
            ? job
            : {
                items: String(url).includes("/api/history") ? [job] : [],
                total: String(url).includes("/api/history") ? 1 : 0,
              },
        ),
      ),
  );
  window.history.replaceState(null, "", "/#/history");
  const renderApp = () =>
    render(
      <ConfigProvider>
        <AntApp>
          <App />
        </AntApp>
      </ConfigProvider>,
    );
  const view = renderApp();
  const link = await screen.findByRole("link", {
    name: "Открыть: Проверка номенклатуры",
  });
  expect(link).toHaveAttribute("href", "#/modules/tnved?job=saved-job");
  fireEvent.click(link);
  await waitFor(() =>
    expect(window.location.hash).toBe("#/modules/tnved?job=saved-job"),
  );
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith("/api/jobs/saved-job", undefined),
  );
  expect(
    await screen.findByRole("link", { name: /Скачать Excel/ }),
  ).toHaveAttribute("href", "/api/tnved/runs/saved-job/export");
  expect(screen.getByText("Результаты классификации")).toBeVisible();
  expect(
    screen.getByRole("searchbox", { name: "Поиск по результатам" }),
  ).toBeVisible();
  expect(
    screen.getByRole("combobox", { name: "Фильтр статуса" }),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Обновить" }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText(/^Найдено:/)).not.toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledWith(
    "/api/tnved/runs/saved-job/items?limit=1000&offset=0",
    undefined,
  );
  view.unmount();
  renderApp();
  expect(await screen.findByText("Готово")).toBeVisible();
  expect(screen.getByRole("status")).toHaveTextContent("Создано:");
  expect(screen.getByRole("status")).toHaveTextContent("Завершено:");
  expect(
    screen.queryByText("Выберите файлы для начала работы"),
  ).not.toBeInTheDocument();
  expect(
    fetcher.mock.calls.filter(([url]) => url === "/api/jobs/saved-job"),
  ).toHaveLength(2);
});

it("из общего блока ТН ВЭД отправляет файл и настройку проверки", async () => {
  window.history.replaceState(null, "", "/#/modules/tnved");
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(
    async () =>
      new Response(JSON.stringify({ detail: "Файл не прошел проверку" }), {
        status: 422,
      }),
  );
  const view = render(<App />);
  expect(screen.getByText("Исходные файлы")).toBeVisible();
  expect(screen.getByText("Выберите файлы для начала работы")).toBeVisible();
  const download = screen.getByRole("button", { name: "Скачать Excel" });
  expect(download).toBeDisabled();
  const file = new File(["test"], "номенклатура.xlsx");
  fireEvent.change(view.container.querySelector('input[type="file"]')!, {
    target: { files: [file] },
  });
  expect(await screen.findByText(file.name)).toBeVisible();
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: "Проверить и исправить уже заполненные коды",
    }),
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Запустить классификацию" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Файл не прошел проверку",
  );
  const form = fetcher.mock.calls.find(
    ([url]) => url === "/api/tnved/runs",
  )?.[1]?.body as FormData;
  expect((form.get("file") as File).name).toBe(file.name);
  expect(form.get("verify_existing")).toBe("true");
  expect(
    screen.queryByText("Выберите файлы для начала работы"),
  ).not.toBeInTheDocument();
});

it("сворачивает навигацию и сохраняет доступные имена ссылок", () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify({ items: [], total: 0 })),
  );
  render(
    <ConfigProvider>
      <AntApp>
        <App />
      </AntApp>
    </ConfigProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Свернуть меню" }));
  expect(
    screen.getByRole("button", { name: "Развернуть меню" }),
  ).toHaveAttribute("aria-expanded", "false");
  const nav = screen.getByRole("navigation", { name: "Основная навигация" });
  expect(
    within(nav).getByRole("link", { name: "Анализ продаж" }),
  ).toHaveAttribute("href", "#/modules/merchandise");
  expect(window.localStorage.getItem("kanzler-sidebar")).toBe("collapsed");
});

it("открывает мобильное меню, закрывает его по Escape и при переходе", async () => {
  const mediaDefaults = window.matchMedia("(max-width: 767px)");
  vi.spyOn(window, "matchMedia").mockImplementation((query) => ({
    ...mediaDefaults,
    media: query,
    matches: query === "(max-width: 767px)",
  }));
  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify({ items: [], total: 0 })),
  );
  render(
    <ConfigProvider>
      <AntApp>
        <App />
      </AntApp>
    </ConfigProvider>,
  );
  const button = screen.getByRole("button", { name: "Открыть меню" });
  expect(button).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(button);
  const drawer = await screen.findByRole("dialog", { name: "Навигация" });
  fireEvent.keyDown(drawer, { key: "Escape", code: "Escape", keyCode: 27 });
  await waitFor(() => expect(button).toHaveAttribute("aria-expanded", "false"));
  fireEvent.click(button);
  fireEvent.click(
    within(await screen.findByRole("dialog", { name: "Навигация" })).getByRole(
      "link",
      { name: "Каталог проектов" },
    ),
  );
  expect(
    await screen.findByRole("heading", { level: 1, name: "Каталог проектов" }),
  ).toBeVisible();
  expect(button).toHaveAttribute("aria-expanded", "false");
});
