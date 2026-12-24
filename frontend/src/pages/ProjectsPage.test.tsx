import { afterEach, expect, it } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { departments, entryModules, modules } from "../config/modules";
import {
  projects,
  projectPriorities,
  projectStatuses,
} from "../config/projectRoadmap";
import { ProjectsPage } from "./ProjectsPage";
import { projectRowSizes } from "./projectLayout";
import index from "../../index.html?raw";
import favicon from "../assets/favicon-32.png?url";

afterEach(cleanup);

it("сохраняет 29 записей, семь полностью работающих проектов и доступную часть MUP/ROS", () => {
  expect(modules.map((module) => module.id)).toEqual([
    "marketplace_analytics",
    "merchandise",
    "tnved",
    "certificates",
    "shipment_schedule",
    "shipment_documents",
    "order_invoice_reconciliation",
    "delivery_gmroi",
    "seasonal_gmroi",
    "corporate_gmroi",
    "inventory_months",
    "aged_stock",
  ]);
  expect(new Set(modules.map((module) => module.route)).size).toBe(12);
  expect(projects).toHaveLength(29);
  expect(new Set(projects.map((project) => project.id)).size).toBe(29);
  expect(projects.every((project) => project.description.trim())).toBe(true);
  for (const module of entryModules) {
    expect(
      projects.find((project) => project.moduleId === module.id)?.description,
    ).toBe(module.description);
  }
  expect(
    projects.find((project) => project.id === "order-invoices")?.priority,
  ).toBe("Высокий");
  expect(
    projects
      .filter(
        (project) => project.projectType === "1/2. Экономика + оптимизация",
      )
      .map((project) => project.id),
  ).toEqual(["seller-plans", "model-launch"]);
  expect(new Set(projects.map((project) => project.department))).toEqual(
    new Set(departments),
  );
  expect(
    projects
      .filter((project) => project.status === "Работает")
      .map((project) => project.id),
  ).toEqual([
    "certificates",
    "tariffs",
    "shipping-docs",
    "shipping-calendar",
    "order-invoices",
    "sales-analysis",
    "stock-kpi",
  ]);
  expect(
    projects.filter((project) => project.status === "Планируется"),
  ).toHaveLength(21);
  expect(new Set(projects.map((project) => project.status))).toEqual(
    new Set(projectStatuses),
  );
  expect(projects.find((project) => project.id === "mup-ros")?.status).toBe("Частично реализован");
  expect(
    projectPriorities.map(
      (priority) => projects.filter((p) => p.priority === priority).length,
    ),
  ).toEqual([11, 11, 6, 1]);
  expect(
    projects.filter((project) => project.department === "ВЭД"),
  ).toHaveLength(5);
  expect(
    projects
      .filter((project) => project.department === "Коммерческий отдел")
      .map(({ name, status }) => [name, status]),
  ).toEqual([
    ["Анализ продаж", "Работает"],
    ["KPI запаса", "Работает"],
    ["запуск новой модели", "Планируется"],
    ["сигналы для действий", "Планируется"],
    ["отчетность", "Планируется"],
    ["управление ценой", "Планируется"],
  ]);
  expect(
    new Set(
      projects.flatMap((project) =>
        project.moduleId ? [project.moduleId] : [],
      ),
    ),
  ).toEqual(new Set(entryModules.map((module) => module.id)));
  expect(projects.find((project) => project.id === "ads")?.priority).toBe(
    "Высокий",
  );
  expect(
    projects.find((project) => project.id === "recruiting")?.priority,
  ).toBe("Очень высокий");
  expect(
    projects.find((project) => project.id === "competitors")?.priority,
  ).toBe("Средний");
});

it("ищет инициативы по названию и не дает запустить будущие инструменты", () => {
  render(<ProjectsPage />);
  expect(screen.getByText("Найдено 29 из 29")).toBeVisible();
  expect(
    screen
      .getAllByRole("link", { name: /Открыть/ })
      .map((link) => link.getAttribute("href")),
  ).toEqual([
    "#/modules/marketplace_analytics",
    "#/modules/certificates",
    "#/modules/tnved",
    "#/modules/shipment_documents",
    "#/modules/shipment_schedule",
    "#/modules/order_invoice_reconciliation",
    "#/modules/merchandise",
    "#/modules/stock_kpi",
  ]);
  const card = screen
    .getByRole("heading", { name: "Подбор кодов ТН ВЭД" })
    .closest(".project-card") as HTMLElement;
  expect(
    Array.from(
      card.querySelectorAll(".project-card-tags .ant-tag"),
      (tag) => tag.textContent,
    ),
  ).toEqual(["Высокий", "Работает"]);
  expect(within(card).getByText("Существенная оптимизация")).toBeVisible();
  expect(
    within(card).getByRole("link", { name: "Открыть «Подбор кодов ТН ВЭД»" }),
  ).toHaveAttribute("href", "#/modules/tnved");
  expect(
    within(card).getByText(
      modules.find(({ id }) => id === "tnved")!.description,
    ),
  ).toBeVisible();
  expect(
    within(card).queryByText(/Действующий инструмент/),
  ).not.toBeInTheDocument();
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Поиск по названию" }),
    { target: { value: "ПРОВЕРКА ОТГРУЗОЧНЫХ" } },
  );
  expect(screen.getByText("Найдено 1 из 29")).toBeVisible();
  expect(
    screen.getByRole("heading", { name: "Проверка отгрузочных документов" }),
  ).toBeVisible();
  expect(
    screen.getByRole("link", {
      name: /Открыть.*Проверка отгрузочных документов/,
    }),
  ).toHaveAttribute("href", "#/modules/shipment_documents");
  expect(
    screen.queryByRole("button", { name: /Запустить/ }),
  ).not.toBeInTheDocument();
});

it("форматирует все названия и типы только в представлении карточек", () => {
  const { container } = render(<ProjectsPage />);
  for (const module of entryModules) {
    const heading = screen.getByRole("heading", { name: module.title });
    const card = heading.closest<HTMLElement>(".project-card")!;
    expect(within(card).getByText(module.description)).toBeVisible();
    if (module.id === "order_invoice_reconciliation")
      expect(within(card).getByText("Высокий")).toBeVisible();
  }
  const titles = Array.from(
    container.querySelectorAll(".project-card h3"),
    (title) => title.textContent,
  );
  expect(titles).toHaveLength(29);
  expect(titles.every((title) => /^\p{Lu}/u.test(title ?? ""))).toBe(true);
  expect(titles).toEqual(
    expect.arrayContaining([
      "Ответы на отзывы",
      "Расчет ЗП",
      "KPI запаса",
      "Аналитика маркетплейсов",
      "RocketData",
    ]),
  );
  expect(
    new Set(
      Array.from(
        container.querySelectorAll(".project-type"),
        (type) => type.textContent,
      ),
    ),
  ).toEqual(
    new Set([
      "Прямой экономический эффект",
      "Существенная оптимизация",
      "Поддерживающая автоматизация",
      "Экономика + оптимизация",
    ]),
  );
  expect(projects.find((project) => project.id === "tariffs")?.name).toBe(
    "подбор ТН ВЭД",
  );
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Поиск по названию" }),
    { target: { value: "Подбор кодов ТН ВЭД" } },
  );
  expect(
    screen.getByRole("heading", { name: "Подбор кодов ТН ВЭД" }),
  ).toBeVisible();
});

it("раскладывает группы и перераспределяет одиночный остаток", () => {
  const cases = [
    [],
    [1],
    [2],
    [3],
    [2, 2],
    [3, 2],
    [3, 3],
    [3, 2, 2],
    [3, 3, 2],
    [3, 3, 3],
    [3, 3, 2, 2],
    [3, 3, 3, 2],
    [3, 3, 3, 3],
  ];
  expect(cases.map((_, count) => projectRowSizes(count))).toEqual(cases);
  const { container } = render(<ProjectsPage />);
  expect(
    container.querySelectorAll('section[aria-label="ВЭД"] .project-row-of-2'),
  ).toHaveLength(2);
  expect(
    container.querySelectorAll(
      'section[aria-label="Коммерческий отдел"] .project-row-of-3',
    ),
  ).toHaveLength(6);
});

it("использует бренд в title и ссылку на PNG favicon", () => {
  const doc = new DOMParser().parseFromString(index, "text/html");
  expect(doc.title).toBe("KANZLER AI - Бизнес-платформа");
  expect(doc.querySelector('link[rel="icon"]')?.getAttribute("href")).toBe(
    favicon,
  );
});
