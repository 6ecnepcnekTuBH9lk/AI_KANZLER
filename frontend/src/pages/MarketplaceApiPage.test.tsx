import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "../App";

afterEach(() => { cleanup(); vi.restoreAllMocks(); window.history.replaceState(null, "", "/"); });

it("открывает четыре API-модуля из каталога и сохраняет активную навигацию и хлебные крошки", async () => {
  const sourceLinks = [
    ["Wildberries", "API Wildberries", "api-wb"], ["Ozon", "API Ozon", "api-ozon"],
    ["Яндекс Маркет", "API Яндекс Маркет", "api-yandex-market"], ["Lamoda", "API Lamoda", "api-lamoda"],
  ];
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    if (String(url).endsWith("/availability")) return Response.json({ enabled: false });
    return Response.json({ items: [], total: 0 });
  });
  render(<App />);
  const nav = within(screen.getByRole("navigation", { name: "Основная навигация" }));
  const hub = nav.getByRole("link", { name: "API маркетплейсов" });
  expect(nav.queryByRole("link", { name: "API Wildberries" })).not.toBeInTheDocument();
  expect(nav.getByRole("link", { name: "Аналитика маркетплейсов" }).querySelector("[data-icon]")).toHaveAttribute("data-icon", "pie-chart");
  expect(nav.getByRole("link", { name: "Анализ продаж" }).querySelector("[data-icon]")).toHaveAttribute("data-icon", "bar-chart");
  fireEvent.click(hub);
  const wbCard = await screen.findByRole("heading", { name: "Wildberries" });
  const grid = wbCard.closest<HTMLElement>(".marketplace-api-grid")!;
  expect(within(grid).getAllByRole("heading").map(heading => heading.textContent)).toEqual(sourceLinks.map(([name]) => name));
  for (const [name, heading, route] of sourceLinks) {
    const card = (await screen.findByRole("heading", { name })).closest<HTMLElement>(".module-card")!;
    const open = within(card).getByRole("link", { name: "Открыть" });
    const description = card.querySelector("p")?.textContent;
    expect(description).toMatch(/\.$/);
    expect(card.querySelector("img")).toHaveAttribute("src", expect.stringMatching(/^\/(?!\/)/));
    expect(open).toHaveAttribute("href", `#/administration/${route}`);
    fireEvent.click(open);
    const page = (await screen.findByRole("heading", { name: heading })).closest<HTMLElement>(".page-heading")!;
    expect(page.querySelector("p")?.textContent).toBe(description);
    expect(hub).toHaveAttribute("aria-current", "page");
    const crumb = within(page).getByRole("link", { name: "API маркетплейсов" });
    fireEvent.click(crumb);
  }
  expect(fetch.mock.calls.every(([, init]) => !init?.method)).toBe(true);
}, 15000);
