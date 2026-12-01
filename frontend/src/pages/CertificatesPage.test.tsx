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
  localStorage.clear();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

it.each([0, 1])(
  "сохраняет порядок действий, когда первым выбран файл %s",
  async (first) => {
    window.history.replaceState(null, "", "/#/modules/certificates");
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(
        new Response(JSON.stringify({ id: "fixture" }), { status: 202 }),
      );
    const view = render(<App />);
    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Сопоставление сертификатов",
      }),
    ).toBeVisible();
    expect(
      screen
        .getByRole("navigation", { name: "Основная навигация" })
        .querySelector('a[href="#/modules/certificates"]'),
    ).toBeTruthy();
    const submit = screen.getByRole("button", {
      name: "Сопоставить сертификаты",
    });
    const actions = screen.getByRole("group", { name: "Действия с файлами" });
    const download = within(actions).getByRole("button", {
      name: "Скачать Excel",
    });
    expect(screen.getByText("Выберите файлы для начала работы")).toBeVisible();
    const names = ["orders.xlsx", "registry.xlsx"];
    function choose(index: number) {
      const input =
        view.container.querySelectorAll('input[type="file"]')[index];
      fireEvent.change(input, {
        target: { files: [new File(["file"], names[index])] },
      });
    }
    expect(submit).toBeDisabled();
    expect(download).toBeDisabled();
    expect(within(actions).getAllByRole("button")).toHaveLength(4);
    choose(first);
    expect(await within(actions).findByText(names[first])).toBeVisible();
    expect(submit).toBeDisabled();
    expect(download).toBeDisabled();
    choose(1 - first);
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(
      within(actions).getByRole("button", {
        name: `Убрать файл «${names[first]}»`,
      }),
    );
    expect(submit).toBeDisabled();
    choose(first);
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.click(submit);
    await waitFor(() =>
      expect(fetcher).toHaveBeenCalledWith(
        "/api/certificates/runs",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    const form = fetcher.mock.calls.find(
      ([, options]) => options?.method === "POST",
    )?.[1]?.body as FormData;
    expect((form.get("orders") as File).name).toBe("orders.xlsx");
    expect((form.get("registry") as File).name).toBe("registry.xlsx");
  },
);

it("открывает сохранённое задание, фильтрует артикулы и раскрывает основания", async () => {
  window.history.replaceState(null, "", "/#/modules/certificates?job=existing");
  const row = {
    sheet: "SS",
    row: 3,
    article: "SKU-01",
    supplier: "Длинное наименование поставщика",
    reason:
      "Не совпадает код. " +
      "Подробности расхождения с записью реестра. ".repeat(8),
    status: "Конфликт",
    action: "Сохранено исходное значение",
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    const value = url.includes("/items/3?")
      ? {
          ...row,
          registry_rows: [],
          alternatives: [],
          candidates: [],
          missing: [],
          conflicts: ["ТН ВЭД"],
        }
      : url.includes("/items?")
        ? { items: [row], total: 1 }
        : {
            id: "existing",
            module: "certificates",
            status: "completed",
            output_name: "result.xlsx",
            created_at: "2026-11-19T09:41:00Z",
            finished_at: "2026-11-19T09:43:00Z",
            result: { counts: { total: 1, conflict: 1 } },
          };
    return new Response(JSON.stringify(value));
  });
  const view = render(<App />);
  await screen.findByRole("button", { name: "SKU-01" });
  expect(screen.getByRole("columnheader", { name: "Поставщик" })).toHaveClass(
    "certificate-supplier",
  );
  expect(screen.getByText(row.supplier)).toHaveClass(
    "certificate-supplier-code",
  );
  expect(screen.getByRole("status")).toHaveTextContent("Готово");
  expect(screen.getByRole("status")).toHaveTextContent("Создано:");
  expect(screen.getByRole("status")).toHaveTextContent("Завершено:");
  expect(screen.getByRole("status")).not.toHaveTextContent("Обработано");
  expect(
    screen.queryByText(
      "Подтверждения с ограничениями входят в счётчики действий.",
    ),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("separator", { name: /Ширина колонки/ }),
  ).not.toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "Полное основание для SKU-01 - SS!3" }),
  );
  const dialog = await screen.findByRole("dialog");
  expect(
    within(dialog).getByText("Основание - SKU-01 - SS!3"),
  ).toBeInTheDocument();
  expect(within(dialog).getByText(row.reason.trim())).toBeInTheDocument();
  view.unmount();
  render(<App />);
  const reopenedRow = await screen.findByRole("button", { name: "SKU-01" });
  const filter = screen.getByRole("textbox", { name: "Артикул" });
  fireEvent.change(filter, { target: { value: "other" } });
  expect(reopenedRow).not.toBeInTheDocument();
  fireEvent.change(filter, { target: { value: "SKU-01" } });
  fireEvent.click(screen.getByRole("button", { name: "SKU-01" }));
  expect(
    await screen.findByRole("heading", { name: "Проверенные записи реестра" }),
  ).toBeVisible();
  const downloads = screen.getAllByRole("link", { name: "Скачать Excel" });
  expect(downloads).toHaveLength(1);
  for (const link of downloads) {
    expect(link).toHaveAttribute(
      "href",
      "/api/certificates/runs/existing/export",
    );
  }
});

it("сортирует все столбцы и весь отфильтрованный набор до пагинации", async () => {
  window.history.replaceState(null, "", "/#/modules/certificates?job=sorted");
  const rows = Array.from({ length: 27 }, (_, i) => {
    const row = 35 - i;
    const text = `А${String(row).padStart(2, "0")}`;
    return {
      sheet: "SS",
      row,
      article: `Тест-${row}`,
      supplier: row < 11 ? null : "AMF",
      final: row === 9 ? null : text,
      status: row < 11 ? "Конфликт" : "Требует проверки",
      action: text,
      reason: `Причина ${text}`,
    };
  });
  vi.spyOn(globalThis, "fetch").mockImplementation(
    async (input) =>
      new Response(
        JSON.stringify(
          String(input).includes("/items?")
            ? { items: rows, total: rows.length }
            : {
                id: "sorted",
                module: "certificates",
                status: "completed",
                result: {},
              },
        ),
      ),
  );
  render(<App />);
  await screen.findByRole("button", { name: "Тест-35" });
  const visibleArticle = (row: number) =>
    screen.queryByRole("button", { name: `Тест-${row}` });
  const firstArticle = () =>
    within(screen.getAllByRole("row")[1]).getByRole("button", {
      name: /^Тест-/,
    });
  expect(visibleArticle(9)).not.toBeInTheDocument();
  for (const [label, first, last] of [
    ["Артикул", 10, 9],
    ["Лист и строка", 9, 35],
    ["Поставщик", 10, 35],
    ["Итоговое значение", 9, 35],
    ["Статус", 10, 35],
    ["Действие", 9, 35],
    ["Основание", 9, 35],
  ] as const) {
    const column = screen.getByRole("columnheader", { name: label });
    fireEvent.click(column);
    expect(column).toHaveAttribute("aria-sort", "ascending");
    expect(firstArticle()).toHaveTextContent(`Тест-${first}`);
    fireEvent.click(column);
    expect(column).toHaveAttribute("aria-sort", "descending");
    expect(firstArticle()).toHaveTextContent(`Тест-${last}`);
    fireEvent.click(column);
    expect(column).not.toHaveAttribute("aria-sort");
    expect(firstArticle()).toHaveTextContent("Тест-35");
  }
  fireEvent.click(screen.getByRole("columnheader", { name: "Лист и строка" }));
  expect(firstArticle()).toHaveTextContent("Тест-9");
  expect(screen.getAllByRole("row")[2]).toHaveTextContent("SS!10");
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Поиск по результатам" }),
    { target: { value: "Причина А1" } },
  );
  expect(firstArticle()).toHaveTextContent("Тест-10");
  fireEvent.change(screen.getByRole("textbox", { name: "Артикул" }), {
    target: { value: "Тест-1" },
  });
  expect(firstArticle()).toHaveTextContent("Тест-10");
  expect(visibleArticle(35)).not.toBeInTheDocument();
}, 12000);
