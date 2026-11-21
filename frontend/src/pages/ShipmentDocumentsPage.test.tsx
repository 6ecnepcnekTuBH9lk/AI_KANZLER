import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { modules } from "../config/modules";
import { ShipmentDocumentsPage } from "./ShipmentDocumentsPage";

const definition = modules.find(
  (module) => module.id === "shipment_documents",
)!;
const endpoint = "/api/shipment-documents/runs";
const job = {
  id: "fixture",
  module: "shipment_documents",
  title: definition.title,
  files: [],
  created_at: "2026-11-20T08:00:00Z",
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("принимает три XLSX и сохраняет запуск в общем маршруте задания", async () => {
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockResolvedValue(Response.json({ id: "new-job" }));
  const onCreated = vi.fn();
  const { container } = render(
    <ShipmentDocumentsPage
      definition={definition}
      jobId={null}
      onCreated={onCreated}
    />,
  );
  expect(screen.getByText("Выберите файлы для начала работы")).toBeVisible();
  const check = screen.getByRole("button", { name: "Проверить документы" });
  expect(
    screen
      .getByRole("button", { name: "Выбрать инвойс" })
      .closest(".ved-file-picker"),
  ).toContainElement(check);
  expect(check).toBeDisabled();
  expect(screen.getByRole("button", { name: "Скачать EN" })).toBeDisabled();
  const roles = ["items", "invoice", "packing"];
  container.querySelectorAll('input[type="file"]').forEach((input, i) => {
    fireEvent.change(input, {
      target: { files: [new File(["xlsx"], `${roles[i]}.xlsx`)] },
    });
  });
  fireEvent.click(check);
  const body = fetcher.mock.calls.find(([url]) => url === endpoint)?.[1]
    ?.body as FormData;
  expect(roles.map((role) => (body.get(role) as File).name)).toEqual(
    roles.map((role) => `${role}.xlsx`),
  );
  await vi.waitFor(() => expect(onCreated).toHaveBeenCalledWith("new-job"));
});

it(
  "восстанавливает вопросы и продолжает только после выбора колонки",
  { timeout: 15000 },
  async () => {
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (request) =>
        String(request).endsWith("/review")
          ? Response.json({ id: job.id })
          : Response.json({
              ...job,
              status: "awaiting_review",
              result: {
                revision: 2,
                questions: [
                  {
                    id: "pack",
                    file: "packing.xlsx",
                    sheet: "Cartons",
                    field: "Артикул",
                    reason: "Укажите колонку.",
                    multiple: false,
                    options: { B: "B — Style", C: "C — Kanzler" },
                  },
                ],
              },
            }),
      );
    render(
      <ShipmentDocumentsPage
        definition={definition}
        jobId={job.id}
        onCreated={vi.fn()}
      />,
    );
    const choice = await screen.findByRole("combobox", { name: "Артикул" });
    const cont = screen.getByRole("button", { name: "Продолжить проверку" });
    expect(cont).toBeDisabled();
    fireEvent.mouseDown(choice);
    fireEvent.click(
      await screen.findByText("C - Kanzler", {
        selector: ".ant-select-item-option-content",
      }),
    );
    fireEvent.click(cont);
    expect(fetcher).toHaveBeenCalledWith(
      `${endpoint}/fixture/review`,
      expect.objectContaining({
        body: '{"revision":2,"answers":{"pack":"C"}}',
      }),
    );
  },
);

it.each([
  {
    verdict: "match",
    message:
      "Количество товара во всех трёх документах совпадает, расхождений не обнаружено.",
  },
  {
    verdict: "mismatch",
    message: "Обнаружены расхождения в количестве товаров.",
  },
])(
  "показывает сводку $verdict и два отдельных отчёта",
  async ({ verdict, message }) => {
    const hasDeviations = verdict === "mismatch";
    vi.spyOn(globalThis, "fetch").mockImplementation(async (request) => {
      if (String(request).startsWith("/api/jobs")) {
        return Response.json({
          ...job,
          status: "completed",
          result: {
            verdict,
            message,
            totals: {
              items: 120,
              invoice: hasDeviations ? 121 : 120,
              packing: 120,
            },
            articles: 3,
            article_differences: hasDeviations ? 1 : 0,
            size_differences: 0,
            packing_errors: 0,
            size_pairs: 12,
            packing_rows: 15,
            boxes: 10,
            reports: { ru: "ru.xlsx", en: "en.xlsx" },
          },
        });
      }
      const items =
        hasDeviations && String(request).includes("/deviations?")
          ? [{ message: "Количество отличается." }]
          : [];
      return Response.json({ items, total: items.length });
    });
    render(
      <ShipmentDocumentsPage
        definition={definition}
        jobId={job.id}
        onCreated={vi.fn()}
      />,
    );
    expect(await screen.findByText(message)).toBeVisible();
    const pairTile = screen
      .getByText("Проверено пар «артикул + размер»")
      .closest<HTMLElement>(".ant-card")!;
    expect(within(pairTile).getByText("12")).toBeVisible();
    const packingTile = screen
      .getByText("Товарных строк / коробок")
      .closest<HTMLElement>(".ant-card")!;
    expect(within(packingTile).getByText("15 / 10")).toBeVisible();
    expect(
      [...pairTile.parentElement!.querySelectorAll(".ant-statistic-title")].map(
        (title) => title.textContent,
      ),
    ).toEqual([
      "Проверено артикулов",
      "Количество в перечне товара",
      "Количество в инвойсе",
      "Количество в упаковочном листе",
      "Проверено пар «артикул + размер»",
      "Товарных строк / коробок",
      "Внутренние ошибки упаковочного листа",
      "Артикулы с расхождениями",
      "Расхождения по размерам",
    ]);
    expect(screen.getByText("Готово")).toBeVisible();
    for (const lang of ["ru", "en"]) {
      expect(
        screen.getByRole("link", { name: `Скачать ${lang.toUpperCase()}` }),
      ).toHaveAttribute("href", `${endpoint}/fixture/export/${lang}`);
    }
    expect(await screen.findByText("Сверка по размерам")).toBeVisible();
    expect(
      screen.queryByText("Расхождений не обнаружено.", { exact: true }),
    ).not.toBeInTheDocument();
    if (hasDeviations) {
      expect(screen.getByText("Отклонения")).toBeVisible();
      expect(screen.getByText("Количество отличается.")).toBeVisible();
    } else {
      expect(screen.queryByText("Отклонения")).not.toBeInTheDocument();
    }
  },
);
