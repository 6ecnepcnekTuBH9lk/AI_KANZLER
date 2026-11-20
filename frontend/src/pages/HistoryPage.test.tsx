import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import { HistoryPage } from "./HistoryPage";

const operation = {
  id: "saved",
  title: "Сохранённый график",
  module: "shipment_schedule",
  status: "awaiting_review",
  created_at: "2026-11-20T08:00:00Z",
  files: [],
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

async function openHistory(
  onCleared = vi.fn<(deletedIds: string[]) => void>(),
) {
  render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <AntApp>
        <HistoryPage onCleared={onCleared} />
      </AntApp>
    </ConfigProvider>,
  );
  await screen.findByRole("link", { name: "Открыть: Сохранённый график" });
  fireEvent.click(screen.getByRole("button", { name: "Очистить историю" }));
  return screen.findByRole("dialog", { name: "Очистить историю операций?" });
}

it(
  "отмена и ошибка очистки сохраняют строки истории",
  { timeout: 15000 },
  async () => {
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (_, options) =>
        options?.method === "DELETE"
          ? Response.json(
              { message: "База временно недоступна." },
              { status: 500 },
            )
          : Response.json({ items: [operation], total: 1 }),
      );
    const dialog = await openHistory();
    fireEvent.click(within(dialog).getByRole("button", { name: "Отмена" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(
      fetcher.mock.calls.some(([, options]) => options?.method === "DELETE"),
    ).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Очистить историю" }));
    fireEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Очистить историю",
      }),
    );
    expect(
      await screen.findByText(
        "Не удалось очистить историю. База временно недоступна.",
      ),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Открыть: Сохранённый график" }),
    ).toBeVisible();
    expect(screen.getByRole("dialog")).toBeVisible();
  },
);

it(
  "очищает историю после подтверждения и сохраняет активное задание",
  { timeout: 15000 },
  async () => {
    const active = {
      ...operation,
      id: "active",
      status: "running",
      title: "Активный график",
    };
    let items = [operation, active];
    const fetcher = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (_, options) => {
        if (options?.method === "DELETE") {
          items = [active];
          return Response.json({
            deleted: 1,
            deleted_ids: ["saved"],
            active: 1,
          });
        }
        return Response.json({ items, total: items.length });
      });
    const onCleared = vi.fn<(deletedIds: string[]) => void>();
    const dialog = await openHistory(onCleared);
    expect(
      within(dialog).getByText(
        "Все сохранённые операции будут удалены из истории. Отменить это действие нельзя.",
      ),
    ).toBeInTheDocument();
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Очистить историю" }),
    );
    expect(
      await screen.findByText(
        "Удалено операций: 1. Активные задания (1) остались в истории.",
      ),
    ).toBeVisible();
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(
      await screen.findByRole("link", { name: "Открыть: Активный график" }),
    ).toBeVisible();
    expect(
      screen.queryByRole("link", { name: "Открыть: Сохранённый график" }),
    ).not.toBeInTheDocument();
    expect(fetcher).toHaveBeenCalledWith("/api/history", { method: "DELETE" });
    expect(onCleared).toHaveBeenCalledWith(["saved"]);
  },
);
