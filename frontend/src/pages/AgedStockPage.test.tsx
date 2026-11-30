import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { AgedStockPage } from "./AgedStockPage";

vi.mock("recharts", () => {
  const chart = () => null;
  return {
    Bar: chart,
    BarChart: chart,
    CartesianGrid: chart,
    Line: chart,
    LineChart: chart,
    ReferenceLine: chart,
    ResponsiveContainer: chart,
    Tooltip: chart,
    XAxis: chart,
    YAxis: chart,
  };
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const month = "2026-09-01";
const proposed = ["Осень-Зима 2026", "Весна-Лето 2027"];
const source = {
  available: true,
  first: month,
  last: month,
  dates: [month],
  exported: "2026-09-04T09:00:00",
  version: "version",
  schema_version: 1,
  calendar: { [month]: proposed },
  collections: { [month]: ["Осень-Зима 2025"] },
};
const matrix = Array.from({ length: 4 }, (_, i) => ({
  label: String(i),
  cost: 0,
  share: null,
}));
const summary = {
  name: "Общий итог",
  cost: 0,
  quantity: 1,
  warehouse_cost: 0,
  consignment_cost: 0,
  old_collection: 0,
  old_arrival: 0,
  share_collection: null,
  share_arrival: null,
  consignment_share: null,
  nos: 0,
  nos_share: null,
  difference: 0,
  difference_share: null,
  nos_older: 0,
  nos_unknown: 0,
  matrix,
  ages: [],
};

it("редактирует перечень одной даты и возвращается к календарному правилу", async () => {
  const posted: Record<string, string[]>[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    if (String(url).endsWith("/source")) return Response.json(source);
    const body = JSON.parse(String(init?.body));
    posted.push(body.overrides);
    const names = body.overrides[month];
    return Response.json({
      source,
      period: { first: month, last: month },
      points: [
        {
          date: month,
          classification: {
            names: names ?? proposed,
            manual: names !== undefined,
          },
          proposed,
          groups: [summary],
          collections: [],
          breakdown: [],
        },
      ],
      factors: null,
      monthly: [],
      seasons: [],
      season_changes: [],
      conclusions: [],
      method: [],
    });
  });
  render(<AgedStockPage jobId={null} />);
  expect(
    screen.getByRole("heading", {
      name: "Доля старого запаса",
      level: 1,
    }),
  ).toBeInTheDocument();
  await screen.findByText("Календарное правило");
  expect(
    screen.getByText("NOS всегда относится к новому запасу по обоим способам."),
  ).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Изменить перечень" }));
  let dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText(proposed[0])).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole("button", { name: "Отмена" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(posted).toHaveLength(1);

  fireEvent.click(screen.getByRole("button", { name: "Изменить перечень" }));
  dialog = await screen.findByRole("dialog");
  const clear = dialog.querySelector<HTMLElement>(".ant-select-clear");
  expect(clear).not.toBeNull();
  fireEvent.mouseDown(clear!);
  fireEvent.click(clear!);
  fireEvent.click(within(dialog).getByRole("button", { name: "Применить" }));
  await screen.findByText("Перечень пуст.");
  expect(posted.at(-1)).toEqual({ [month]: [] });
  fireEvent.click(screen.getByRole("button", { name: "Обновить" }));
  await waitFor(() => expect(posted).toHaveLength(3));
  expect(posted.at(-1)).toEqual({ [month]: [] });
  await screen.findByRole("button", { name: "Вернуть календарный перечень" });
  fireEvent.click(
    screen.getByRole("button", { name: "Вернуть календарный перечень" }),
  );
  await screen.findByText("Календарное правило");
  expect(posted.at(-1)).toEqual({});
});

it("показывает ошибку повреждённого источника и отключает выгрузки", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(
    Response.json({
      available: false,
      code: "invalid_json",
      message: "Файл Aged_Stock.json повреждён.",
    }),
  );
  render(<AgedStockPage jobId={null} />);
  expect(
    await screen.findByText("Файл Aged_Stock.json повреждён."),
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Скачать Excel" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Скачать Word" })).toBeDisabled();
  expect(fetch).toHaveBeenCalledTimes(1);
});
