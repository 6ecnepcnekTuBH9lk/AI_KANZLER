import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "../App";
import { Shell } from "../app/Shell";
import { ConnectionSettingsCard } from "./ConnectionSettings";

const location = "/api/settings/connections";
const lamodaFields = ["fbo", "fbs"].flatMap((model) => ["client_id", "client_secret", "seller_id"].map((key) => "lamoda_" + model + "_" + key));
const lamodaLabels = ["FBO", "FBS"].flatMap((model) => ["Client ID", "Client Secret", "Seller ID"].map((key) => key + " Lamoda " + model));
const absent = { smb_username: false, smb_password: false, wb_token: false, ozon_client_id: false, ozon_api_key: false, yandex_market_api_key: false, ...Object.fromEntries(lamodaFields.map((key) => [key, false])) };
const ready = { smb_username: true, smb_password: true, wb_token: true, ozon_client_id: true, ozon_api_key: true, yandex_market_api_key: true, ...Object.fromEntries(lamodaFields.map((key) => [key, true])) };

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

it("маскирует двенадцать полей и записывает только измененные реквизиты", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (_, options) =>
    Response.json(options?.method === "PATCH" ? ready : { ...ready, wb_token: false }),
  );
  render(<ConnectionSettingsCard />);
  const username = await screen.findByLabelText("Логин 1С");
  const password = screen.getByLabelText("Пароль 1С");
  const token = screen.getByLabelText("API-ключ WB");
  const ozonId = screen.getByLabelText("Client ID Ozon");
  const ozonKey = screen.getByLabelText("API-ключ Ozon");
  const marketKey = screen.getByLabelText("API-ключ Яндекс Маркета");
  for (const field of [username, password, token, ozonId, ozonKey, marketKey, ...lamodaLabels.map((label) => screen.getByLabelText(label))]) {
    expect(field).toHaveAttribute("type", "password");
    expect(field).toHaveValue("");
  }
  await waitFor(() => expect(username).toHaveAttribute("placeholder", "••••••••••"));
  expect(password).toHaveAttribute("placeholder", "••••••••••");
  expect(token).toHaveAttribute("placeholder", "Не настроено");
  fireEvent.change(token, { target: { value: "fixture-token" } });
  fireEvent.change(ozonId, { target: { value: "90001" } });
  fireEvent.change(screen.getByLabelText("Seller ID Lamoda FBS"), { target: { value: "00077" } });
  fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  expect(await screen.findByText("Настройки подключения сохранены")).toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledWith(location, expect.objectContaining({
    method: "PATCH", body: JSON.stringify({ wb_token: "fixture-token", ozon_client_id: "90001", lamoda_fbs_seller_id: "00077" }),
  }));
  expect(token).toHaveValue("");
  expect(token).toHaveAttribute("placeholder", "••••••••••");
});

it("обрабатывает ошибку записи и оставляет введенные данные для повтора", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (_, options) =>
    options?.method === "PATCH"
      ? Response.json({ message: "Не удалось сохранить настройки подключения." }, { status: 503 })
      : Response.json(absent),
  );
  render(<ConnectionSettingsCard />);
  const field = screen.getByLabelText("Логин 1С");
  await waitFor(() => expect(field).toBeEnabled());
  fireEvent.change(field, { target: { value: "fixture-user" } });
  fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  expect(await screen.findByText("Не удалось сохранить настройки подключения.")).toBeVisible();
  expect(field).toHaveValue("fixture-user");
  expect(screen.queryByText("Настройки подключения сохранены")).not.toBeInTheDocument();
});

it.each([
  [absent, "Логин 1С, Пароль 1С, API-ключ WB, Client ID Ozon, API-ключ Ozon, API-ключ Яндекс Маркета, " + lamodaLabels.join(", ") + "."],
  [{ ...ready, wb_token: false }, "API-ключ WB."],
])("показывает только отсутствующие настройки перед инструментами", async (status, missing) => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    Response.json(url === location ? status : { items: [], total: 0 }),
  );
  render(<App />);
  const label = await screen.findByText(missing);
  const tools = screen.getByRole("heading", { name: "Доступные инструменты" });
  expect(label.compareDocumentPosition(tools) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByRole("link", { name: "Администрирование → Настройки" })).toHaveAttribute("href", "#/settings");
});

it("после сохранения убирает предупреждение при возвращении на главную", async () => {
  let status = { ...ready, wb_token: false };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, options) => {
    if (options?.method === "PATCH") status = ready;
    if (url === location) return Response.json(status);
    return Response.json({ items: [], total: 0, version: "0.1", storage: "SQLite", workers: 10 });
  });
  render(<App />);
  fireEvent.click(await screen.findByRole("link", { name: "Администрирование → Настройки" }));
  const field = await screen.findByLabelText("API-ключ WB");
  await waitFor(() => expect(field).toBeEnabled());
  fireEvent.change(field, { target: { value: "fixture-token" } });
  fireEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  await screen.findByText("Настройки подключения сохранены");
  fireEvent.click(screen.getAllByRole("link", { name: "Главная" })[0]);
  await screen.findByRole("heading", { name: "Доступные инструменты" });
  expect(screen.queryByText("Не заполнены необходимые настройки подключения.")).not.toBeInTheDocument();
});

it("группирует административные пункты и выделяет API WB при переходе", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    Response.json(String(url).endsWith("/availability") ? { enabled: false } : { items: [], total: 0 }),
  );
  render(<App />);
  const group = screen.getByText("Администрирование").closest(".nav-group");
  const entries = within(group as HTMLElement);
  expect(entries.getAllByRole("link").map((link) => link.textContent?.replace(/\s+/g, " "))).toEqual(
    ["Каталог проектов", "История операций", "Настройки", "API WB", "API Ozon", "API Яндекс Маркет", "API Lamoda", "Справочник номенклатуры 1С", "Сопоставление номенклатуры"],
  );
  const separator = entries.getByRole("separator");
  expect(separator.previousElementSibling).toHaveTextContent("Настройки");
  expect(separator.nextElementSibling).toHaveTextContent("API WB");
  const link = screen.getByRole("link", { name: "API WB" });
  fireEvent.click(link);
  expect(await screen.findByRole("heading", { name: "API WB" })).toBeVisible();
  expect(link).toHaveAttribute("aria-current", "page");
});

it.each(["expanded", "compact", "mobile"])("показывает разные иконки административного меню в режиме %s", async (mode) => {
  const matchMedia = vi.mocked(window.matchMedia).getMockImplementation()!;
  vi.stubGlobal("matchMedia", (query: string) => ({
    ...matchMedia(query),
    matches: mode === "mobile" && query === "(max-width: 767px)",
  }));
  const sidebar = window.localStorage.getItem("kanzler-sidebar");
  window.localStorage.removeItem("kanzler-sidebar");
  try {
    const view = render(<Shell path="/administration/master-data" lastJobs={{}}><div /></Shell>);
    if (mode === "compact") {
      fireEvent.click(screen.getByRole("button", { name: "Свернуть меню" }));
      expect(screen.getByRole("button", { name: "Развернуть меню" })).toHaveAttribute("aria-expanded", "false");
    }
    if (mode === "mobile") fireEvent.click(screen.getByRole("button", { name: "Открыть меню" }));
    expect(await screen.findByRole("navigation", { name: "Основная навигация" })).toBeVisible();
    const icons = {
      "Каталог проектов": "folder-open",
      "История операций": "history",
      "API WB": "shopping",
      "API Ozon": "inbox",
      "API Яндекс Маркет": "shop",
      "API Lamoda": "skin",
      "Справочник номенклатуры 1С": "database",
      "Сопоставление номенклатуры": "link",
      "Настройки": "setting",
    };
    for (const [name, icon] of Object.entries(icons)) {
      const link = screen.getByRole("link", { name });
      expect(link.querySelector("[data-icon]")).toHaveAttribute("data-icon", icon);
    }
    const registry = screen.getByRole("link", { name: "Справочник номенклатуры 1С" });
    expect(registry).toHaveAttribute("aria-current", "page");
    expect(registry).toHaveAttribute("href", "#/administration/master-data");
    expect(within(registry.closest(".nav-group") as HTMLElement).getByRole("separator")).toBeInTheDocument();
    if (mode === "compact") {
      expect(registry.querySelector(".sr-only")).toHaveTextContent("Справочник номенклатуры 1С");
    } else {
      const label = registry.querySelector(".nav-title-lines");
      expect(label?.textContent).toBe("Справочник\nноменклатуры 1С");
      if (mode === "expanded") {
        view.rerender(<Shell path="/settings" lastJobs={{}}><div /></Shell>);
        expect(registry).not.toHaveAttribute("aria-current");
        expect(label?.textContent).toBe("Справочник\nноменклатуры 1С");
      }
    }
  } finally {
    vi.unstubAllGlobals();
    if (sidebar === null) window.localStorage.removeItem("kanzler-sidebar");
    else window.localStorage.setItem("kanzler-sidebar", sidebar);
  }
});
