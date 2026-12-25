import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { displayMessage } from "../app/displayText";
import { clearAnalyticsSession } from "./analyticsSession";
import MarketplaceAnalyticsPage from "./MarketplaceAnalyticsPage";
import { Overview, ProductOverview } from "./MarketplaceOverview";

const root = "/api/marketplace-analytics";
const publication = { published_at: "2026-12-17T00:50:00Z",
  current: { start: "2026-12-10", end: "2026-12-16" }, previous: { start: "2026-12-03", end: "2026-12-09" } };

afterEach(() => {
  cleanup();
  clearAnalyticsSession();
  vi.unstubAllGlobals();
});

it("выводит рассчитанный MUP с покрытием по операциям и обороту", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => Response.json(url.includes("/overview") ? {
    publication, period: publication.current, comparison: publication.previous,
    previous: { mup: "2.16" }, changes: { mup: "-0.060465" },
    current: { mup: "2.099726", metric_status: { mup: { areas: ["yandex"], included: ["yandex"], complete: [],
      reasons: [], basis: { yandex: "operational" }, cost_coverage: { line_coverage: "75", amount_coverage: "95" } } } },
    series: [], markets: [],
  } : { publication, options: {} })));
  render(<MarketplaceAnalyticsPage />);
  const card = (await screen.findByText("Покрытие операций: 75,00%")).closest(".ant-card") as HTMLElement;
  expect(within(card).getByText("2,10")).toBeInTheDocument();
  expect(within(card).getByText("-0,06")).toHaveClass("marketplace-change-negative");
  expect(card).toHaveTextContent("Предыдущий период: 2,16");
  expect(card).toHaveTextContent("Покрытие оборота: 95,00%");
  expect(card).not.toHaveTextContent(/×|Яндекс|оперативные|\*/i);
  expect(screen.getByText("Оперативные")).toBeInTheDocument();
  expect(screen.getByText("Яндекс Маркет", { selector: ".marketplace-quality-notes strong" })).toBeInTheDocument();
});

it("показывает коэффициенты в сравнении, в карточке товара и в предыдущем периоде", () => {
  const current = { mup: "2.1" };
  const previous = { mup: "2" };
  const changes = { mup: "0.1" };
  const data = { current, previous, changes, markets: [{ market: "wb", title: "Wildberries", current, previous, changes }] };
  const { rerender } = render(<Overview data={data} />);
  const comparison = screen.getByText("Сравнение площадок").closest(".ant-card") as HTMLElement;
  fireEvent.click(within(comparison).getByText("Экономика"));
  for (const value of ["2,10", "2,00", "+0,10"]) expect(within(comparison).getAllByText(value)).toHaveLength(2);
  expect(document.body).not.toHaveTextContent(/[×*]/);
  rerender(<ProductOverview data={data} />);
  const card = screen.getByText("MUP", { selector: ".ant-statistic-title" }).closest(".ant-card") as HTMLElement;
  expect(card).toHaveTextContent("2,10+0,10Предыдущий период: 2,00");
  expect(document.body).not.toHaveTextContent(/[×*]/);
});

it("разделяет охват двух периодов, состав площадок и причины несопоставимости", () => {
  const status = { areas: ["wb", "lamoda-fbo", "lamoda-fbs"], included: ["wb"], complete: [], quality: ["partial"],
    reasons: ["Не подтверждены расходы Lamoda."],
    cost_coverage: { lines: 8, total_lines: 10, line_coverage: "80", amount_coverage: "92.579" } };
  const current = { cost: "750", profit: "-50", ros: "-5", metric_status: { profit: status, ros: status } };
  const previous = { cost: "625", profit: "100", ros: "2", metric_status: { profit: { ...status,
    cost_coverage: { lines: 9, total_lines: 10, line_coverage: "90", amount_coverage: "96" } }, ros: status } };
  const comparison_details = { profit: { absolute: "-150", relative: null, reason: "" },
    ros: { absolute: null, relative: null, reason: "Недостаточное покрытие операций или оборота." } };
  const { rerender } = render(<Overview data={{ current, previous, comparison_details, changes: { cost: "20" } }} />);
  const cards = document.querySelector(".marketplace-overview-cards") as HTMLElement;
  expect(cards.querySelectorAll(".marketplace-kpi")).toHaveLength(8);
  expect(within(cards).getByText("+20 %")).toHaveClass("muted");
  expect(within(cards).getByText("-150 ₽")).toHaveClass("marketplace-change-negative");
  expect(within(cards).getAllByText("Без учета Lamoda")).toHaveLength(2);
  expect(cards).toHaveTextContent("Покрытие оборота: 92,58%");
  expect(cards).not.toHaveTextContent(/90,00%|96,00%|Недостаточное|Wildberries|[×*]/);
  const quality = screen.getByText("Качество данных").closest(".ant-card") as HTMLElement;
  expect(quality).toHaveTextContent("90,00%");
  expect(quality).toHaveTextContent("96,00%");
  expect(quality).toHaveTextContent("Недостаточное покрытие операций или оборота.");
  expect(quality).toHaveTextContent("Не подтверждены расходы Lamoda.");
  expect(document.querySelector(".ant-tooltip-trigger")).toBeNull();
  const onlyWb = { ...status, areas: ["wb"], reasons: [] };
  rerender(<Overview data={{ current: { profit: "60", metric_status: { profit: onlyWb } },
    previous: { profit: "-10" }, comparison_details: { profit: { absolute: "70", relative: null, reason: "" } } }} />);
  expect(cards).not.toHaveTextContent("Lamoda");
  expect(within(cards).getByText("+70 ₽")).toHaveClass("marketplace-change-positive");
  const lamoda = { areas: ["lamoda-fbo"], included: [], complete: [], quality: ["unavailable"],
    reasons: ["Расходы площадки не подтверждены."] };
  rerender(<Overview data={{ current: { profit: null, ros: null, metric_status: { profit: lamoda, ros: lamoda } } }} />);
  expect(within(cards).getAllByText("Недоступно")).toHaveLength(2);
  expect(cards).not.toHaveTextContent(/Без учета|Покрытие/);
  expect(document.body).toHaveTextContent("Расходы площадки не подтверждены.");
  fireEvent.click(within(cards).getByRole("button", { name: "Справка - ROS" }));
  expect(within(cards).getByRole("region", { name: "ROS" })).toHaveTextContent("У Lamoda не подтверждены расходы.");
  rerender(<Overview data={{ current: { ros: "12", metric_status: { ros: onlyWb } } }} />);
  expect(within(cards).getByRole("region", { name: "ROS" })).not.toHaveTextContent("Lamoda");
});

it("отделяет базу сверки Ozon от продаж и показывает ограничение прибыли Lamoda", async () => {
  const common = { state: "preliminary", covered_days: 7, required_days: 7, reasons: [], mup: "2" };
  const lamoda = { ...common, basis: "operational", net_sales: "350", cost: "175", gross_profit: "175", profit: null, ros: null };
  const ozon = { ...common, net_sales: "100", ozon_reconciliation: { complete: true, buyer_amount: "100",
    buyer_with_credits: "115", bonus: "10", coinvestment: "5", evaluated_credits: "15", compensation: "-2" } };
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({
    publication, period: publication.current, comparison: publication.previous, options: {}, current: {}, markets: [], series: [],
    finance_areas: [{ market: "lamoda-fbo", title: "Lamoda FBO", current: lamoda, previous: lamoda },
      { market: "ozon", title: "Ozon", current: ozon, previous: ozon }], financial: [], components: [], currencies: [],
  })));
  render(<MarketplaceAnalyticsPage />);
  fireEvent.click(await screen.findByRole("tab", { name: "Финансы" }));
  const check = (await screen.findByText("Сверка начислений Ozon")).closest("section")!;
  expect(within(check).getAllByText("115 ₽")).toHaveLength(2);
  expect(within(check).getAllByText("15 ₽")).toHaveLength(2);
  expect(within(check).getAllByText("-2 ₽")).toHaveLength(2);
  expect(within(check).getAllByText("100 ₽")).toHaveLength(2);
  expect(screen.getByText("Lamoda FBO", { selector: ".ant-card-head-title" }).closest(".ant-card")).toHaveTextContent("Недоступно");
  expect(document.body).not.toHaveTextContent(/Предварительные показатели|Расчет по оцененной выборке|Сверка WB за/);
  expect(screen.getAllByText("2,00")).toHaveLength(4);
  expect(document.body).not.toHaveTextContent("×");
});

it("показывает сохраненный период и причину заблокированного обновления", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => Response.json(url.includes("/overview") ? {
    publication, period: publication.current, comparison: publication.previous,
    update_attempt: { day: "2026-12-18", missing_sources: { "ozon-analytics": ["2026-12-17"] } },
    source_labels: { "ozon-analytics": "Заказы Ozon" },
    current: { order_units: 1, lines: 1, mapped: 1, coverage: 7, expected: 35 }, series: [], markets: [],
  } : { publication, options: {} })));
  render(<MarketplaceAnalyticsPage />);
  expect(await screen.findByText("Обновление данных отложено")).toBeInTheDocument();
  expect(screen.getByText(/Заказы Ozon.*Действующая публикация сохранена/)).toBeInTheDocument();
});

it("показывает четыре вкладки и отличает отсутствие финансовых данных от нуля", async () => {
  const fetch = vi.fn(async (url: string) => Response.json(url.includes("/overview") ? {
    publication, period: publication.current, comparison: publication.previous,
    current: { order_amount: "0", order_units: 0, net_sales: null, net_units: null, cost: null, mup: null, profit: null,
      ros: null, lines: 0, mapped: 0, coverage: 7, expected: 35 }, series: [], markets: [],
  } : { publication, options: {}, financial: [], currencies: [] }));
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceAnalyticsPage />);
  expect(await screen.findByText("Динамика заказов")).toBeInTheDocument();
  expect(screen.queryByText("Оперативные показатели предварительные")).not.toBeInTheDocument();
  expect(screen.getAllByRole("tab").map(element => element.textContent)).toEqual([
    "Обзор", "Ассортимент", "Финансы", "Расширенная аналитика",
  ]);
  expect(screen.getAllByText("0 ₽").some(element => element.closest(".ant-statistic"))).toBe(true);
  expect(screen.getAllByText("ROS").find(element => element.closest(".ant-statistic"))?.closest(".ant-statistic")).toHaveTextContent("-");
  fireEvent.click(screen.getByRole("tab", { name: "Финансы" }));
  expect(await screen.findByText("Финансовые данные недоступны")).toBeInTheDocument();
  expect(fetch.mock.calls.some(([url]) => url.startsWith(`${root}/snapshot/finance`))).toBe(true);
});

it("показывает сопоставимые изменения, частичные продажи и представления обзора из одного снимка", async () => {
  const current = { order_amount: "200", order_units: 10, net_sales: "80", net_units: 3, cost: null, mup: null, profit: null, ros: null,
    metric_status: { net_sales: { areas: ["wb", "lamoda-fbo", "lamoda-fbs"], included: ["wb"], complete: ["wb"], reasons: ["У Lamoda нет отчета реализации"] } } };
  const previous = { ...current, order_amount: "100", order_units: 8, net_sales: "50", net_units: 2 };
  const changes = { order_amount: 100, order_units: 25, net_sales: 60, net_units: 50, cost: null, mup: null, profit: null, ros: null };
  const wb = { ...current, order_amount: "120", order_units: 6 };
  const lamoda = { order_amount: "80", order_units: 4, net_sales: null, net_units: null };
  const markets = [
    { market: "wb", title: "Wildberries", current: wb, previous, changes },
    { market: "lamoda", title: "Lamoda", current: lamoda, previous: lamoda, changes: {} },
    { market: "lamoda-fbo", title: "Lamoda FBO", current: { order_amount: "30", order_units: 2 }, previous: {}, changes: {} },
    { market: "lamoda-fbs", title: "Lamoda FBS", current: { order_amount: "50", order_units: 2 }, previous: {}, changes: {} },
  ];
  const fetch = vi.fn(async (url: string) => Response.json(url.includes("/filters") ? { publication, options: {} } : {
    publication, period: publication.current, comparison: publication.previous, current, previous, changes, markets,
    series: [{ day: "2026-12-10", ...current, markets: { wb, lamoda } }],
    categories: [{ category: "Без категории", has_orders: true, ...current, markets: { wb, lamoda } }],
  }));
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceAnalyticsPage />);
  expect(await screen.findByText("Топ-10 категорий по продажам")).toBeInTheDocument();
  const kpis = document.querySelector(".marketplace-overview-cards") as HTMLElement;
  expect(within(kpis).getByText("+100 %")).toHaveClass("marketplace-change-positive");
  expect(within(kpis).getByText("Без учета Lamoda")).toBeInTheDocument();
  expect(within(kpis).queryByText(/Wildberries/)).not.toBeInTheDocument();
  const quality = screen.getByText("Качество данных").closest(".ant-card") as HTMLElement;
  expect(quality).toHaveTextContent("У Lamoda нет отчета реализации");
  expect(quality).toHaveTextContent("Статус данных");
  expect(quality).not.toHaveTextContent("Участвующие маркетплейсы");
  expect(quality).toHaveTextContent("Ограничения расчета");
  expect(within(kpis).getByText("80 ₽")).toBeInTheDocument();
  expect(screen.getByText("Без категории")).toBeInTheDocument();
  expect(screen.queryByText("Покрытие двух периодов")).not.toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "Площадки на графике заказов" })).toBeInTheDocument();
  const comparison = screen.getByText("Сравнение площадок").closest(".ant-card") as HTMLElement;
  expect(within(comparison).getByText("Итого")).toBeInTheDocument();
  const calls = fetch.mock.calls.length;
  fireEvent.click(within(comparison).getByText("Продажи"));
  expect(within(comparison).getByText("Чистые продажи")).toBeInTheDocument();
  fireEvent.click(within(comparison).getByText("Экономика"));
  expect(within(comparison).getByText("MUP")).toBeInTheDocument();
  expect(fetch.mock.calls.length).toBe(calls);
});

it("использует общий индикатор при загрузке каждой вкладки и сохраняет дату публикации при ошибке", async () => {
  const pending = new Map<string, (response: Response) => void>();
  const published = { ...publication, ozon_order_method: "postings_v1" };
  const fetch = vi.fn(async (url: string) => {
    if (url.includes("/filters")) return Response.json({ publication: published, options: {} });
    const tab = url.split("/snapshot/")[1].split("?")[0];
    return new Promise<Response>(resolve => pending.set(tab, resolve));
  });
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceAnalyticsPage />);

  const date = "Данные обновлены 17.12.2026, 03:50";
  const placeholder = screen.getByText("Дата и время обновления данных");
  const refresh = screen.getByRole("button", { name: "Обновить данные" });
  expect(placeholder.closest(".ant-space")).toContainElement(refresh);
  expect(refresh.closest(".page-heading")).toBeNull();
  const loader = () => screen.getByRole("status", { name: "Загрузка аналитики" });
  expect(loader()).toHaveClass("gmroi-loading");
  expect(loader()).toHaveTextContent(/^$/);
  pending.get("overview")!(Response.json({ publication: published, period: published.current, comparison: published.previous }));
  expect(await screen.findByText(date)).toBeInTheDocument();
  expect(screen.queryByRole("status", { name: "Загрузка аналитики" })).not.toBeInTheDocument();
  expect(screen.queryByText(/Заказы Ozon рассчитаны/)).not.toBeInTheDocument();
  expect(screen.queryByText("История сборки витрины")).not.toBeInTheDocument();
  const periods = screen.getByText(/^Периоды - /).closest(".ant-collapse");
  expect(periods).toHaveClass("marketplace-analytics-periods");
  fireEvent.click(screen.getByText(/^Периоды - /));
  expect(await screen.findByLabelText("Текущий с")).toBeInTheDocument();

  for (const [key, title] of [["assortment", "Ассортимент"], ["finance", "Финансы"],
    ["extended", "Расширенная аналитика"]]) {
    fireEvent.click(screen.getByRole("tab", { name: title }));
    expect(loader().closest("[role=tabpanel]")).toBeInTheDocument();
    expect(screen.getByText(date)).toBeInTheDocument();
    await waitFor(() => expect(pending.has(key)).toBe(true));
    pending.get(key)!(key === "extended"
      ? Response.json({ message: "Ошибка загрузки" }, { status: 500 })
      : Response.json({ publication: published, period: published.current, comparison: published.previous }));
    await waitFor(() => expect(screen.queryByRole("status", { name: "Загрузка аналитики" })).not.toBeInTheDocument());
  }
  expect(screen.getByText("Ошибка загрузки")).toBeInTheDocument();
  expect(screen.getByText(date)).toBeInTheDocument();
  expect(fetch.mock.calls.some(([url]) => url.startsWith(`${root}/operations`))).toBe(false);
});

it("запускает локальную сборку и показывает обновленный снимок после завершения", async () => {
  let built = false;
  const fetch = vi.fn(async (url: string, options?: RequestInit) => {
    if (url === `${root}/build` && options?.method === "POST") return Response.json({ id: "local-build" });
    if (url === `${root}/operations/local-build`) {
      built = true;
      return Response.json({ id: "local-build", status: "completed", progress: 100,
        message: "Аналитическая витрина обновлена.", created_at: publication.published_at, finished_at: publication.published_at });
    }
    return Response.json({ publication: built ? publication : null });
  });
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceAnalyticsPage />);
  expect(await screen.findByText(/Нет опубликованной аналитики/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Обновить данные" }));
  expect(await screen.findByText(/Данные обновлены/)).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByText(/Нет опубликованной аналитики/)).not.toBeInTheDocument());
  expect(fetch).toHaveBeenCalledWith(`${root}/build`, { method: "POST" });
});

it("сохраняет время предыдущей публикации в ходе сборки и при ее неудаче", async () => {
  let finish: ((response: Response) => void) | undefined;
  let polled = false;
  const fetch = vi.fn(async (url: string) => {
    if (url === `${root}/build`) return Response.json({ id: "local-build" });
    if (url === `${root}/operations/local-build`) {
      if (polled) return new Promise<Response>(resolve => { finish = resolve; });
      polled = true;
      return Response.json({ id: "local-build", status: "running", progress: 40,
        message: "Нормализуем операции маркетплейсов.", created_at: publication.published_at });
    }
    return Response.json({ publication });
  });
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceAnalyticsPage />);
  const date = "Данные обновлены 17.12.2026, 03:50";
  expect(await screen.findByText(date)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Обновить данные" }));
  expect(await screen.findByText("Нормализуем операции маркетплейсов")).toBeInTheDocument();
  expect(screen.queryByText("Нормализуем операции маркетплейсов.")).not.toBeInTheDocument();
  expect(screen.getByRole("progressbar", { name: "Прогресс задания" })).toBeInTheDocument();
  expect(screen.queryByRole("status", { name: "Загрузка аналитики" })).not.toBeInTheDocument();
  expect(screen.getByText(date)).toBeInTheDocument();
  await waitFor(() => expect(finish).toBeDefined());
  finish!(Response.json({ id: "local-build", status: "failed", message: "Ошибка сборки", progress: 40,
    created_at: publication.published_at }));
  expect(await screen.findByText(/Ошибка сборки/)).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByRole("status", { name: "Загрузка аналитики" })).not.toBeInTheDocument());
  expect(screen.getByText(date)).toBeInTheDocument();
});

it("открывает справку только выбранного KPI и сохраняет доступный возврат с клавиатуры", () => {
  render(<Overview data={{ current: { mup: "2.1" } }} />);
  const buttons = screen.getAllByRole("button", { name: /^Справка - / });
  const facts = ["цен", "Спрос", "возврат", "возврат", "исходной продаже", "тех же операций", "компенсации", "100%"];
  expect(buttons).toHaveLength(8);
  buttons.forEach((button, index) => {
    button.focus();
    fireEvent.click(button);
    const back = document.getElementById(button.getAttribute("aria-controls")!)!;
    expect(back).toHaveTextContent(facts[index]);
    expect(back).toHaveAttribute("aria-hidden", "false");
    expect(button).toHaveAccessibleName(/^Вернуться к показателю/);
    expect(buttons.filter(item => item.getAttribute("aria-expanded") === "true")).toEqual([button]);
    if (index % 2 === 0) fireEvent.keyDown(button, { key: "Escape" });
    else fireEvent.click(button);
    expect(button).toHaveFocus();
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(back).toHaveAttribute("inert");
  });
  expect(screen.getByText("2,10")).toBeInTheDocument();
});

it("обновляет справку и качество при сверке, смене состава и восстановлении покрытия", () => {
  const partial = { areas: ["yandex"], included: ["yandex"], complete: [], reasons: [], basis: { yandex: "operational" },
    quality: ["operational", "partial"], cost_coverage: { lines: 3, total_lines: 4, line_coverage: 75, amount_coverage: 80 } };
  const previous = { mup: "2", metric_status: { mup: partial }, mapped: 1, lines: 2, coverage: 4, expected: 6 };
  const current = { ...previous, coverage: 6, mapped: 2 };
  const { rerender } = render(<Overview data={{ current, previous }} />);
  fireEvent.click(screen.getByRole("button", { name: "Справка - MUP" }));
  const help = screen.getByRole("region", { name: "MUP" });
  expect(help).toHaveTextContent("Яндекс Маркет");
  expect(help).toHaveTextContent("оценкой 1С");
  const quality = screen.getByText("Качество данных").closest(".ant-card") as HTMLElement;
  expect(quality.querySelectorAll("table")).toHaveLength(2);
  expect(quality).toHaveTextContent("6 из 6 (100,00%)");
  expect(quality).toHaveTextContent("1 из 2 (50,00%)");
  expect(quality).toHaveTextContent("3 из 4 (75,00%)");
  expect(quality).toHaveTextContent("MUP - 1 / 1");
  const complete = { ...partial, basis: { yandex: "realization" }, complete: ["yandex"], quality: ["confirmed"],
    cost_coverage: { lines: 4, total_lines: 4, line_coverage: 100, amount_coverage: 100 } };
  const next = { ...current, metric_status: { mup: complete } };
  rerender(<Overview data={{ current: next, previous }} />);
  expect(help).not.toHaveTextContent(/оперативные|оценкой 1С|Lamoda/);
  expect(quality).toHaveTextContent("Предыдущий период - Продажи");
  expect(quality).toHaveTextContent("MUP - 0 / 1");
  rerender(<Overview data={{ current: next, previous: next }} />);
  expect(quality).not.toHaveTextContent(/сверки|Исключено операций|исторической оценки/);
});

it("показывает две модели Lamoda на одном уровне и использует итоговые коэффициенты снимка", () => {
  const current = { mup: "2.15", ros: "7.5", order_units: 25 };
  const previous = { mup: "1.88", ros: "5.21", order_units: 19 };
  const markets = ["wb", "ozon", "yandex", "lamoda", "lamoda-fbo", "lamoda-fbs"].map(market => ({
    market, title: market, current: { order_units: market === "lamoda" ? 10 : 5, mup: "2.7", ros: null,
      operational_lamoda: [{ kind: "lamoda_buyout", currency: "RUB" }] }, previous: {},
  }));
  render(<Overview data={{ current, previous, markets }} />);
  const comparison = screen.getByText("Сравнение площадок").closest(".ant-card") as HTMLElement;
  expect(document.body).not.toHaveTextContent("Lamoda - оперативные выкупы и возвраты");
  expect(comparison.querySelector("tfoot")).toHaveTextContent("25 шт.");
  for (const view of ["Заказы", "Продажи", "Экономика"]) {
    fireEvent.click(within(comparison).getByText(view));
    expect(Array.from(comparison.querySelectorAll("tbody tr[data-row-key]"), row => row.getAttribute("data-row-key")))
      .toEqual(["wb", "ozon", "yandex", "lamoda-fbo", "lamoda-fbs"]);
    expect(comparison.querySelector(".ant-table-row-expand-icon")).toBeNull();
  }
  for (const value of ["2,15", "1,88", "7,5 %", "5,21 %"]) expect(comparison.querySelector("tfoot")).toHaveTextContent(value);
  expect(comparison).not.toHaveTextContent("×");
});

it("сортирует ассортимент через запрос и открывает товар в выбранном размере и фильтрах", async () => {
  const item = { product: "x", name: "Пиджак", article: "101", size: "L", code: "001", market: "wb",
    platform: "Wildberries", brand: "Марка", collection: "Зима", item_type: "Костюмы", color: "Синий", amount: "100" };
  const fetch = vi.fn(async (url: string) => Response.json({
    publication, period: publication.current, comparison: publication.previous, options: {}, current: { order_units: 1 },
    items: [item], total: 70, markets: [], series: [], requested: url,
  }));
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceAnalyticsPage />);
  fireEvent.change(await screen.findByLabelText("Поиск по товарам"), { target: { value: "101" } });
  fireEvent.click(screen.getByRole("tab", { name: "Ассортимент" }));
  expect(await screen.findByText("Костюмы")).toBeInTheDocument();
  expect(screen.queryByLabelText("Сортировка")).toBeNull();
  expect(screen.getByText("Состав колонок:")).toBeInTheDocument();
  expect(document.body).not.toHaveTextContent(/Позиций -|Динамика сравнивает/);
  fireEvent.click(screen.getByText("Сумма заказов", { selector: ".marketplace-assortment th .ant-table-column-title" }));
  await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.includes("sort=amount&direction=asc"))).toBe(true));
  fireEvent.click(await screen.findByRole("button", { name: "Пиджак" }));
  await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.includes("overview?q=101&product=x&size=L&exact_size=true"))).toBe(true));
  const drawer = await screen.findByRole("dialog");
  expect(await within(drawer).findByText("Сравнение площадок")).toBeInTheDocument();
  expect(within(drawer).getAllByRole("button", { name: /^Справка - / })).toHaveLength(8);
  expect(drawer).not.toHaveTextContent(/Все площадки|Все магазины/);
  expect(drawer).toHaveTextContent("Размер L");
  expect(drawer).toHaveTextContent("Текущий период");
  expect(drawer).not.toHaveTextContent(/Топ-10|Покрытие двух периодов/);
  fireEvent.click(drawer.querySelector(".ant-drawer-close")!);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("показывает оцененную базу, убыток и смену периода без нового запроса", async () => {
  const report = { covered_days: 7, required_days: 7, reasons: [], display: { profit: "-20", expenses: "80" },
    waterfall: [{ label: "Чистые продажи", start: "0", end: "90", amount: "90" },
      { label: "Прибыль", start: "0", end: "-20", amount: "-20" }],
    expense_parts: [{ label: "Логистика", amount: "80", share: "100" }], expenses: "80" };
  const fetch = vi.fn(async () => Response.json({ publication, current: { profit: "-20" }, options: {},
    finance_areas: [{ title: "Wildberries", market: "wb", current: report, previous: { ...report,
      display: { profit: "10" }, waterfall: [{ label: "Чистые продажи", start: "0", end: "110", amount: "110" }] },
      comparison_details: { profit: { absolute: "-30", relative: null, reason: "" },
        expenses: { absolute: "20", relative: "10", reason: "" } } }] }));
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceAnalyticsPage />);
  fireEvent.click(await screen.findByRole("tab", { name: "Финансы" }));
  expect(await screen.findByText("-30 ₽")).toHaveClass("marketplace-change-negative");
  expect(screen.getByText("+10 %")).toHaveClass("marketplace-change-negative");
  expect(document.querySelector(".finance-flow")).toHaveTextContent("90 ₽");
  const calls = fetch.mock.calls.length;
  fireEvent.click(screen.getByText("Предыдущий", { selector: ".ant-segmented-item-label" }));
  expect(document.querySelector(".finance-flow")).toHaveTextContent("110 ₽");
  expect(fetch.mock.calls).toHaveLength(calls);
});

it("восстанавливает набор колонок и сохраняет его для следующего открытия", async () => {
  const key = "marketplace-analytics.assortment.columns.v1";
  localStorage.setItem(key, JSON.stringify(["name", "brand"]));
  try {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ publication, items: [], total: 0 })));
    render(<MarketplaceAnalyticsPage />);
    fireEvent.click(await screen.findByRole("tab", { name: "Ассортимент" }));
    const button = await screen.findByRole("button", { name: "Стандартный набор" });
    expect(document.querySelector(".marketplace-assortment thead")).not.toHaveTextContent("MUP");
    fireEvent.click(button);
    expect(document.querySelector(".marketplace-assortment thead")).toHaveTextContent("MUP");
    expect(JSON.parse(localStorage.getItem(key)!)).toHaveLength(19);
  } finally { localStorage.removeItem(key); }
});

it("оставляет аналитику воронки, буста, остатков и цен без старых блоков и запросов рекомендаций", async () => {
  const stock = { title: "Остатки площадки", source: "wb-stocks_wb", label: "Склад", market: "wb",
    units: 42, positions: 2, known: 2, day: "2026-12-16", observed_at: "2026-12-16T00:00:00Z" };
  const fetch = vi.fn(async (url: string) => Response.json(url.includes("/price-history") ? {
    days: ["2026-12-15", "2026-12-16"], brands: [{ brand: "Пример бренда", up: 1, down: 0, same: 0 }],
    offers: [{ label: "Код 301", prices: { "2026-12-15": "550", "2026-12-16": "590" } }],
  } : url.includes("/extended") ? {
    publication, periods_comparable: true, stocks: [stock], stock_history: [stock], observation_days: [stock.day],
    listed_prices: [{ source: "wb-prices", market: "wb", shop: "", currency: "RUB", positions: 2,
      minimum: "10", maximum: "20", observed_at: stock.observed_at, bands: { limits: [15], counts: [1, 1] } }],
    wb_funnel: { opens: 900, carts: 90, cart_rate: 10, buyouts: 12 }, boost: { clicks: 120 },
    previous_engagement: { boost: { clicks: 100 } }, funnel: { clicks: null },
    sizes: [{ size: "XL", units: 5 }], collections: [{ collection: "Зима", units: 7 }],
    operational: [{ market: "lamoda", model: "FBS", kind: "return_flow", units: 3, operations: 2 }],
    return_reasons: [{ market: "lamoda", model: "FBO", reason: "Пример", units: 4, operations: 4 }],
    cancellations: [{}], shipments: [{}], discounts: [{}], promotions: {}, abc: [{}], observation_coverage: [{}],
  } : { publication, options: {} }));
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceAnalyticsPage />);
  expect(screen.queryByText("Рекомендации")).toBeNull();
  fireEvent.click(await screen.findByRole("tab", { name: "Расширенная аналитика" }));
  expect(await screen.findByText("Снимки опубликованных цен")).toBeInTheDocument();
  expect(document.body).not.toHaveTextContent(/Полнота источников|Глубина истории|Акции Яндекс|с признаком отмены|Поставки и логистика|Скидки по позициям|ABC по заказанным/);
  expect(document.body).toHaveTextContent("Воронка Wildberries");
  expect(document.body).toHaveTextContent("Буст продаж Яндекс Маркета");
  expect(document.body).toHaveTextContent("10,00%");
  expect(document.body).toHaveTextContent("Lamoda FBS");
  expect(document.body).toHaveTextContent("Lamoda FBO");
  expect(document.body).toHaveTextContent("Спрос по размерам");
  expect(document.body).toHaveTextContent("Спрос по коллекциям");
  expect(document.body).toHaveTextContent("Полные итоги этапов недоступны");
  fireEvent.click(screen.getByText("По датам"));
  expect(await screen.findByText("Для динамики нужны два наблюдения")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Справка - Открытия карточек WB" }));
  expect(document.body).toHaveTextContent("Повторные открытия");
  expect(fetch.mock.calls.some(([url]) => url.includes("price-history"))).toBe(false);
  fireEvent.click(screen.getByText("По брендам"));
  expect(await screen.findByText("Пример бренда")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Цена товара"));
  expect(await screen.findByText("Код 301")).toBeInTheDocument();
  const requests = fetch.mock.calls.filter(([url]) => url.includes("price-history"));
  expect(requests).toHaveLength(1);
  expect(requests[0][0]).toContain("price_source=wb-prices&price_currency=RUB");
  expect(fetch.mock.calls.some(([url]) => url.includes("recommendations"))).toBe(false);
});

it("возвращает вкладку и страницу из кеша и запрашивает новую версию при фокусе", async () => {
  let version = publication;
  const fetch = vi.fn(async (url: string) => Response.json({
    publication: version, current: { mup: version === publication ? "2.11" : "2.22" },
    options: {}, items: [], total: 0, series: [], markets: [], tab: url,
  }));
  vi.stubGlobal("fetch", fetch);
  const count = () => fetch.mock.calls.filter(([url]) => url.includes("/overview")).length;
  const page = render(<MarketplaceAnalyticsPage />);
  await screen.findByText("2,11");
  fireEvent.click(screen.getByRole("tab", { name: "Ассортимент" }));
  await waitFor(() => expect(screen.queryByLabelText("Загрузка аналитики")).toBeNull());
  fireEvent.click(screen.getByRole("tab", { name: "Обзор" }));
  expect(screen.getByText("2,11")).toBeInTheDocument();
  page.unmount();
  render(<MarketplaceAnalyticsPage />);
  expect(screen.getByText("2,11")).toBeInTheDocument();
  expect(count()).toBe(1);
  version = { ...publication, published_at: "2026-12-18T05:00:00Z" };
  fireEvent.focus(window);
  await screen.findByText("2,22");
  expect(count()).toBe(2);
  expect(screen.queryByText("2,11")).toBeNull();
});

it("объединяет ввод и отменяет устаревший запрос", async () => {
  let signal: AbortSignal | null | undefined;
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.includes("q=12&")) {
      signal = init?.signal;
      return new Promise<Response>(() => {});
    }
    return Response.json({ publication, options: {}, current: { mup: url.includes("q=123") ? "2.34" : "1.23" } });
  });
  vi.stubGlobal("fetch", fetch);
  render(<MarketplaceAnalyticsPage />);
  await screen.findByText("1,23");
  const input = screen.getByLabelText("Поиск по товарам");
  for (const value of ["1", "12"]) fireEvent.change(input, { target: { value } });
  expect(screen.queryByText("1,23")).toBeNull();
  await waitFor(() => expect(signal).toBeDefined());
  fireEvent.change(input, { target: { value: "123" } });
  expect(signal?.aborted).toBe(true);
  await screen.findByText("2,34");
  expect(fetch.mock.calls.filter(([url]) => url.includes("q="))).toHaveLength(2);
});

it("скрывает пояснения времени в старых сообщениях без изменения часов", () => {
  expect(displayMessage("Наблюдение по Москве")).toBe("Дата и время наблюдения");
  for (const label of ["МСК", "(МСК)", "по Москве", "по московскому времени", "московское время"]) {
    expect(displayMessage("Снимок 06:35 " + label + ".")).toBe("Снимок 06:35.");
  }
});

it("показывает карточки раньше графиков и таблиц вне области просмотра", () => {
  const observe = vi.fn();
  vi.stubGlobal("IntersectionObserver", class {
    observe = observe;
    disconnect = vi.fn();
  });
  const { container } = render(<Overview data={{ current: { cost: "22" }, previous: { cost: "20" },
    comparison_details: { cost: { absolute: "2", relative: "10", reason: "" } } }} />);
  expect(container.querySelectorAll(".marketplace-kpi")).toHaveLength(8);
  expect(screen.getByText("+10 %")).toBeInTheDocument();
  expect(observe).toHaveBeenCalled();
  expect(container.querySelector("table")).toBeNull();
});
