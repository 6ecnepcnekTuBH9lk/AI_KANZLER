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

function saveButton(title = "Настройки подключения") {
  return within(screen.getByText(title).closest<HTMLElement>(".ant-card")!).getByRole("button", { name: "Сохранить" });
}

it("показывает общий сетевой путь и сохраняет только правки путей без валюты и секретов", async () => {
  const paths = { root: "\\\\server\\share", TIM: "TIM/TIM.json" };
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async url =>
    Response.json(url === location ? ready : paths));
  render(<ConnectionSettingsCard />);
  expect(screen.queryByLabelText("Валюта отчета о реализации")).toBeNull();
  expect(await screen.findByText("\\\\server\\share\\TIM\\TIM.json")).toBeVisible();
  const field = screen.getByLabelText("Общий запас в месяцах (TIM)");
  fireEvent.change(field, { target: { value: "Отчеты/Декабрь.json" } });
  expect(screen.getByText("\\\\server\\share\\Отчеты\\Декабрь.json")).toBeVisible();
  const token = screen.getByLabelText("API-ключ WB");
  fireEvent.change(token, { target: { value: "fixture-token" } });
  const save = saveButton("Пути к файлам");
  expect(save.closest(".ant-card")).not.toBe(saveButton().closest(".ant-card"));
  expect(save.closest("form")?.lastElementChild).toBe(save);
  fireEvent.click(save);
  await screen.findByText("Пути к файлам сохранены");
  expect(token).toHaveValue("fixture-token");
  expect(saveButton()).toBeEnabled();
  expect(save).toBeDisabled();
  fireEvent.change(field, { target: { value: "Еще один путь" } });
  fireEvent.click(saveButton());
  await screen.findByText("Настройки подключения сохранены");
  expect(field).toHaveValue("Еще один путь");
  expect(save).toBeEnabled();
  expect(fetcher).toHaveBeenLastCalledWith(location, expect.objectContaining({ body: JSON.stringify({ wb_token: "fixture-token" }) }));
  expect(fetcher).toHaveBeenCalledWith(location, expect.objectContaining({
    body: JSON.stringify({ paths: { TIM: "Отчеты/Декабрь.json" } }),
  }));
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
  fireEvent.click(saveButton());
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
  fireEvent.click(saveButton());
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
  fireEvent.click(saveButton());
  await screen.findByText("Настройки подключения сохранены");
  fireEvent.click(screen.getAllByRole("link", { name: "Главная" })[0]);
  await screen.findByRole("heading", { name: "Доступные инструменты" });
  expect(screen.queryByText("Не заполнены необходимые настройки подключения.")).not.toBeInTheDocument();
});

it("группирует административные пункты и выделяет API маркетплейсов на странице WB", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    Response.json(String(url).endsWith("/availability") ? { enabled: false } : { items: [], total: 0 }),
  );
  render(<App />);
  const group = screen.getByText("Администрирование").closest(".nav-group");
  const entries = within(group as HTMLElement);
  expect(entries.getAllByRole("link").map((link) => link.textContent?.replace(/\s+/g, " "))).toEqual(
    ["Каталог проектов", "История операций", "Настройки", "API маркетплейсов", "Справочник номенклатуры 1С", "Сопоставление номенклатуры"],
  );
  const separator = entries.getByRole("separator");
  expect(separator.previousElementSibling).toHaveTextContent("Настройки");
  expect(separator.nextElementSibling).toHaveTextContent("API маркетплейсов");
  const link = entries.getByRole("link", { name: "API маркетплейсов" });
  fireEvent.click(link);
  const wildberries = (await screen.findByRole("heading", { name: "Wildberries" })).closest<HTMLElement>(".module-card")!;
  fireEvent.click(within(wildberries).getByRole("link", { name: "Открыть" }));
  expect(await screen.findByRole("heading", { name: "API Wildberries" })).toBeVisible();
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
      "API маркетплейсов": "api",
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
