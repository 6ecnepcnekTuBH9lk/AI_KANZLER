import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { modules } from "../config/modules";
import { OrderInvoicePage } from "./OrderInvoicePage";

const definition = modules.find(
  (module) => module.id === "order_invoice_reconciliation",
)!;
const endpoint = "/api/order-invoice-reconciliation/runs";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("отправляет один или несколько файлов из каждой группы", async () => {
  const created = vi.fn();
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockResolvedValue(Response.json({ id: "fixture" }));
  const { container } = render(
    <OrderInvoicePage
      definition={definition}
      jobId={null}
      onCreated={created}
    />,
  );
  const check = screen.getByRole("button", { name: "Проверить данные" });
  expect(check).toBeDisabled();
  expect(screen.getAllByText("Файл не выбран")).toHaveLength(2);
  const inputs = container.querySelectorAll('input[type="file"]');
  fireEvent.change(inputs[0], {
    target: { files: [new File(["a"], "orders.xlsx")] },
  });
  fireEvent.change(inputs[1], {
    target: {
      files: [
        new File(["a"], "invoice1.xlsx"),
        new File(["b"], "invoice2.xlsx"),
      ],
    },
  });
  expect(screen.getByText("orders.xlsx")).toBeVisible();
  expect(screen.getByText("Выбрано файлов: 2")).toBeVisible();
  expect(screen.queryByText("invoice1.xlsx")).not.toBeInTheDocument();
  fireEvent.click(check);
  await waitFor(() => expect(created).toHaveBeenCalledWith("fixture"));
  const body = fetcher.mock.calls.find(([url]) => url === endpoint)?.[1]
    ?.body as FormData;
  expect(body.getAll("orders")).toHaveLength(1);
  expect(body.getAll("invoices")).toHaveLength(2);
});

it(
  "блокирует формирование до сохранения явного решения по партии",
  { timeout: 15000 },
  async () => {
    const primary = {
      file: "Invoice - имя — поставщика.xlsx",
      sheet: "Invoice",
      coordinates: "Invoice!E18 / F18",
      article: "SKU-001",
      quantity: 32,
    };
    const supporting = {
      ...primary,
      sheet: "Packing List",
      coordinates: "Packing List!D19",
      article: "SKU-002",
    };
    const comparison = {
      conflict: true,
      invoice_position: 2,
      primary,
      supporting: [supporting],
      candidates: {
        first: { target: primary, basis: "invoice_sku" },
        second: { target: supporting, basis: "model_packing" },
      },
    };
    const prompt = {
      id: "match",
      title: "Конфликт идентификаторов",
      options: {
        first: "Сопоставить по SKU",
        second: "По модели",
        defer: "Отложить партию",
      },
      evidence: ["Invoice!E18 / F18", "Packing List!D19"],
      comparison,
      multiple: false,
    };
    const plan = {
      revision: 0,
      ready: false,
      prompts: [prompt],
      questions: [prompt],
      rows: [
        {
          id: "item",
          article: "SKU-001",
          qty_order: 100,
          qty_invoice: 84,
          qty_delta: -16,
          qty_pct: -0.16,
          price_delta: 3,
          price_pct: 0.12,
          ship_delta: 2,
          ready_delta: -1,
          status_label: "Изменено количество",
        },
      ],
      issues: [
        {
          code: "aux_sku",
          label: "Технический текст",
          source: "audit",
          details: "",
          display: { comparison },
        },
        {
          code: "aux_qty",
          label: "Технический текст",
          source: "audit",
          details: "",
          display: { sources: [primary, supporting], quantities: [14, 15] },
        },
      ],
      decisions: {},
      sources: [],
      summary: { order_lines: 9, invoice_lines: 3, matched: 2 },
      started_at: "2026-11-20T10:00:00Z",
    };
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (request) =>
        String(request).endsWith("/review")
          ? Response.json({
              ...plan,
              revision: 1,
              ready: true,
              questions: [],
              decisions: { match: "defer" },
            })
          : Response.json({
              id: "fixture",
              status: "awaiting_review",
              module: definition.id,
              files: [],
              result: plan,
            }),
      );
    render(
      <OrderInvoicePage
        definition={definition}
        jobId="fixture"
        onCreated={vi.fn()}
      />,
    );
    const summary = await screen.findByRole("region", {
      name: "Краткая сводка",
    });
    expect(within(summary).getByText("Позиций заказа: 9")).toBeVisible();
    expect(within(summary).getByText("Вопросов: 1")).toBeVisible();
    const fieldset = screen.getByRole("group", {
      name: "Конфликт идентификаторов",
    });
    expect(
      screen.queryByText("Подробности источников"),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/Packing List!D19/)).not.toBeInTheDocument();
    expect(
      within(fieldset).getByText("Уточните, к какому артикулу отнести 32 шт."),
    ).toBeVisible();
    expect(within(fieldset).getAllByRole("radio")).toHaveLength(3);
    for (const radio of within(fieldset).getAllByRole("radio"))
      expect(radio).not.toBeChecked();
    expect(
      screen.getAllByText(
        "Invoice - имя — поставщика.xlsx - Invoice и Packing List",
      ),
    ).toHaveLength(2);
    expect(
      screen.getByText(
        /Основной инвойс указывает SKU-001, а модель товара и упаковочный лист соответствуют SKU-002/,
      ),
    ).toBeVisible();
    expect(
      screen.getByText(
        /Основной инвойс: 14 шт. - вспомогательный лист: 15 шт./,
      ),
    ).toBeVisible();
    const quantity = screen.getByRole("columnheader", { name: "Разница, шт." });
    const table = quantity.closest("table")!;
    expect(within(table).getByRole("cell", { name: "-16" })).toBeVisible();
    fireEvent.click(table.querySelector(".ant-table-row-expand-icon")!);
    for (const [label, value] of [
      ["Разница, %", "-16 %"],
      ["Разница цены", "3"],
      ["Разница цены, %", "12 %"],
      ["Разница дат отгрузки, дней", "2"],
      ["Разница дат готовности, дней", "-1"],
    ]) {
      expect(
        within(table).getByText(label).nextElementSibling,
      ).toHaveTextContent(value);
    }
    expect(screen.queryByText(/Δ/)).not.toBeInTheDocument();
    const confirm = screen.getByRole("button", { name: "Сформировать сверку" });
    const save = screen.getByRole("button", { name: "Сохранить уточнения" });
    expect(confirm).toBeDisabled();
    expect(save).toBeDisabled();
    fireEvent.click(
      screen.getByRole("radio", { name: /Отложить партию на проверку/ }),
    );
    expect(save).toBeEnabled();
    expect(confirm).toBeDisabled();
    fireEvent.click(save);
    await waitFor(() => expect(confirm).toBeEnabled());
    expect(save).toBeDisabled();
    expect(fetcher).toHaveBeenCalledWith(
      `${endpoint}/fixture/review`,
      expect.objectContaining({
        body: '{"revision":0,"answers":{"match":"defer"}}',
      }),
    );
  },
);

it("показывает компактный счётчик, соблюдает лимит и позволяет управлять каждым файлом", async () => {
  const { container } = render(
    <OrderInvoicePage
      definition={definition}
      jobId={null}
      onCreated={vi.fn()}
    />,
  );
  const picker = container.querySelector(".order-invoice-file-picker")!;
  const files = Array.from(
    { length: 13 },
    (_, i) => new File(["x"], "order" + i + ".xlsx"),
  );
  const upload = (batch: File[]) =>
    fireEvent.change(picker.querySelector('input[type="file"]')!, {
      target: { files: batch },
    });

  upload(files.slice(0, 5));
  expect(await screen.findByText("Выбрано файлов: 5")).toBeVisible();
  upload(files.slice(5));
  expect(await screen.findByText("Выбрано файлов: 12")).toBeVisible();
  const summary = screen.getByRole("button", {
    name: "Список заказов поставщика: 12",
  });
  fireEvent.click(summary);
  expect(summary).toHaveAttribute("aria-expanded", "true");
  expect(await screen.findByText("order11.xlsx")).toBeInTheDocument();
  expect(screen.queryByText("order12.xlsx")).not.toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("Удалить order3.xlsx"));
  expect(screen.getByText("Выбрано файлов: 11")).toBeVisible();
  expect(screen.queryByText("order3.xlsx")).not.toBeInTheDocument();

  const fileRow = screen.getByText("order4.xlsx").closest("li")!;
  fireEvent.change(fileRow.querySelector('input[type="file"]')!, {
    target: { files: [new File(["x"], "replacement.xlsx")] },
  });
  expect(await screen.findByText("replacement.xlsx")).toBeInTheDocument();
  expect(screen.queryByText("order4.xlsx")).not.toBeInTheDocument();
  expect(screen.getByText("Выбрано файлов: 11")).toBeVisible();
});
