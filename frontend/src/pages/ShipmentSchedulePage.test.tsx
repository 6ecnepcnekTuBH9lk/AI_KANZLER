import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import App from "../App";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

it("загружает новый справочник и требует явного выбора поставщика", async () => {
  window.history.replaceState(null, "", "/#/modules/shipment_schedule");
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async (request) => {
      if (String(request).endsWith("/suppliers"))
        return new Response(
          JSON.stringify({ id: "directory", codes: ["SHP"] }),
        );
      if (String(request).endsWith("/runs"))
        return new Response(JSON.stringify({ message: "Проверьте книгу" }), {
          status: 422,
        });
      return new Response(JSON.stringify({}));
    });
  const { container } = render(<App />);
  expect(
    await screen.findByRole("heading", { name: "График отгрузок", level: 1 }),
  ).toBeVisible();
  expect(screen.getByText("Выберите файлы для начала работы")).toBeVisible();
  const button = screen.getByRole("button", { name: "Проверить данные" });
  const upload = screen.getByRole("group", { name: "Действия с файлами" });
  const pickers = upload.querySelectorAll(".ved-file-picker");
  expect(pickers).toHaveLength(3);
  [
    "Выбрать график отгрузок",
    "Выбрать заказ поставщику",
    "Выбрать список поставщиков",
  ].forEach((name, index) => {
    const picker = within(pickers[index] as HTMLElement);
    expect(picker.getByRole("button", { name })).toBeVisible();
    expect(picker.getByText("Файл не выбран")).toBeVisible();
  });
  const supplier = screen.getByRole("combobox", { name: "Код поставщика" });
  expect(supplier).toBeDisabled();
  expect(pickers[1]).toContainElement(supplier);
  expect(pickers[1]).toContainElement(button);
  expect(pickers[1]).not.toContainElement(
    within(upload).getByRole("button", { name: "Скачать Excel" }),
  );
  expect(button).toBeDisabled();
  [...container.querySelectorAll('input[type="file"]')].forEach((field, i) => {
    fireEvent.change(field, {
      target: { files: [new File(["fixture"], `book-${i}.xlsx`)] },
    });
  });
  await waitFor(() =>
    expect(fetcher).toHaveBeenCalledWith(
      "/api/shipment-schedule/suppliers",
      expect.anything(),
    ),
  );
  await waitFor(() => expect(supplier).not.toBeDisabled());
  expect(button).toBeDisabled();
  fireEvent.mouseDown(supplier);
  fireEvent.click(
    await screen.findByText("SHP", {
      selector: ".ant-select-item-option-content",
    }),
  );
  fireEvent.click(button);
  expect(await screen.findByText("Проверьте книгу")).toBeVisible();
  const form = fetcher.mock.calls.find(([url]) =>
    String(url).endsWith("/runs"),
  )?.[1]?.body as FormData;
  expect((form.get("schedule") as File).name).toBe("book-0.xlsx");
  expect((form.get("order") as File).name).toBe("book-1.xlsx");
  expect(form.get("suppliers_id")).toBe("directory");
  expect(form.get("supplier")).toBe("SHP");
});

it("показывает сохранённый черновик, сравнивает правки и ждёт подтверждения", async () => {
  window.history.replaceState(
    null,
    "",
    "/#/modules/shipment_schedule?job=fixture",
  );
  const preview = {
    master: "График.xlsx",
    supplier_options: [],
    destination: "SS27",
    destinations: ["SS27", "AW27"],
    groups: [
      { sheet: "Pants", count: 7, collections: ["AW27"], orders: [] },
      { sheet: "Archive", count: 1, collections: ["SS22"], orders: [] },
    ],
    rows: [],
    issues: [{ message: "Уточните данные заказа." }],
    mapping: {},
    ignored_sheets: [],
    ready: false,
    revision: 2,
    decisions: { selected: ["Pants"], collections: {}, answers: {}, rows: {} },
  };
  const orderRow = {
    id: "Pants!3",
    article: "TEST-1",
    sheet: "Pants",
    row: 3,
    collection: "AW27",
    supplier: "SHP",
    included: true,
    duplicate: false,
    candidates: [],
    values: { quantity: 100 },
  };
  const job = {
    id: "fixture",
    module: "shipment_schedule",
    status: "awaiting_review",
    result: {},
    files: [
      { name: "График.xlsx" },
      { name: "Заказ.xlsx" },
      { name: "Поставщики.xlsx" },
    ],
  };
  let finished = false;
  let reviewCount = 0;
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async (request, options) => {
      const url = String(request);
      if (url.endsWith("/preview"))
        return new Response(JSON.stringify(preview));
      if (url.endsWith("/review")) {
        const { decisions } = JSON.parse(String(options?.body));
        const firstReview = ++reviewCount === 1;
        return new Response(
          JSON.stringify({
            ...preview,
            revision: preview.revision + reviewCount,
            decisions,
            ready: !firstReview,
            issues: firstReview ? preview.issues : [],
            rows: [
              {
                ...orderRow,
                warnings: firstReview ? ["Дата"] : ["Дата", "Номер", "Состав"],
              },
              {
                ...orderRow,
                id: "Archive!3",
                included: false,
                warnings: ["Цена"],
              },
            ],
          }),
        );
      }
      if (url.endsWith("/confirm")) {
        finished = true;
        return new Response(JSON.stringify({ id: "fixture" }));
      }
      if (url.includes("/items?"))
        return new Response(
          JSON.stringify({
            items: [{ ...orderRow, status: "Добавлено", warnings: [] }],
            total: 1,
          }),
        );
      return new Response(
        JSON.stringify(
          finished
            ? {
                ...job,
                status: "completed",
                output_name: "result.xlsx",
                result: { counts: {}, amounts_added: {} },
              }
            : job,
        ),
      );
    });
  render(<App />);
  expect(
    await screen.findByRole("checkbox", { name: /Pants.*AW27/ }),
  ).toBeChecked();
  const archive = screen.getByRole("checkbox", {
    name: "Archive - SS22 - 1 поз.",
  });
  expect(archive).not.toBeChecked();
  expect(screen.getByText("Заказ.xlsx")).toBeVisible();
  expect(screen.getByText("Поставщики.xlsx")).toBeVisible();
  const counter = screen.getByText("Вопросы и предупреждения").closest("td");
  expect(
    counter?.querySelector(".ant-descriptions-item-content"),
  ).toHaveTextContent(/^1$/);
  const ss27 = screen.getByRole("radio", { name: "SS27" });
  const aw27 = screen.getByRole("radio", { name: "AW27" });
  expect(ss27).toBeChecked();
  const save = screen.getByRole("button", { name: "Сохранить уточнения" });
  const confirm = screen.getByRole("button", { name: "Сформировать график" });
  expect(save).toBeDisabled();
  fireEvent.click(archive);
  expect(save).toBeEnabled();
  expect(confirm).toBeDisabled();
  fireEvent.click(archive);
  expect(save).toBeDisabled();
  expect(confirm).toBeDisabled();
  fireEvent.click(aw27);
  expect(aw27).toBeChecked();
  expect(ss27).not.toBeChecked();
  expect(save).toBeEnabled();
  fireEvent.click(ss27);
  expect(save).toBeDisabled();
  fireEvent.click(archive);
  fireEvent.click(save);
  await waitFor(() =>
    expect(
      counter?.querySelector(".ant-descriptions-item-content"),
    ).toHaveTextContent(/^2$/),
  );
  expect(save).toBeDisabled();
  expect(confirm).toBeDisabled();
  fireEvent.click(archive);
  fireEvent.click(save);
  await waitFor(() => expect(confirm).toBeEnabled());
  expect(
    counter?.querySelector(".ant-descriptions-item-content"),
  ).toHaveTextContent(/^3$/);
  expect(save).toBeDisabled();
  expect(screen.getByText("Требует уточнения")).toBeVisible();
  expect(screen.getByRole("button", { name: "Скачать Excel" })).toBeDisabled();
  expect(
    fetcher.mock.calls.some(([url]) => String(url).endsWith("/confirm")),
  ).toBe(false);
  fireEvent.click(confirm);
  expect(
    await screen.findByRole("link", { name: "Скачать Excel" }),
  ).toHaveAttribute("href", "/api/shipment-schedule/runs/fixture/export");
  expect(await screen.findByText("Результаты переноса")).toBeVisible();
  expect(await screen.findByText("TEST-1")).toBeVisible();
  expect(screen.queryByText("Контроль переноса")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: "Скачать отчёт CSV" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: "Скачать протокол решений" }),
  ).not.toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledWith(
    "/api/shipment-schedule/runs/fixture/confirm",
    expect.objectContaining({ body: '{"revision":4}' }),
  );
});
