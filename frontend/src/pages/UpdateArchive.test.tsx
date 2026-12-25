import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { UpdateArchive } from "./UpdateArchive";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("скачивает проверенный ZIP один раз и блокирует повторное нажатие", async () => {
  let finish!: (r: Response) => void;
  const request = vi.spyOn(globalThis, "fetch").mockReturnValue(
    new Promise<Response>((resolve) => { finish = resolve; }),
  );
  const filename = "KANZLER_AI_update_2026-12-24_0.1.0_abc123.zip";
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    expect(this.download).toBe(filename);
    expect(this.href).toMatch(/^blob:/);
  });
  render(<UpdateArchive version="0.1.0" />);
  const button = screen.getByRole("button", { name: "Сформировать архив для обновления" });
  const row = screen.getByText("Версия 0.1.0").closest(".ant-space");
  expect(row).toHaveClass("ant-space-horizontal", "ant-space-align-center");
  expect(row).toContainElement(button);
  fireEvent.click(button);
  fireEvent.click(button);
  expect(button).toBeDisabled();
  expect(request).toHaveBeenCalledTimes(1);
  finish(new Response("zip", { headers: {
    "Content-Type": "application/zip",
    "Content-Disposition": `attachment; filename="${filename}"`,
  } }));
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  expect(button).toBeEnabled();
  expect(document.querySelector("a")).toBeNull();
});

it("показывает ошибку и не скачивает HTML вместо архива при повторе", async () => {
  vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ detail: "Комплект недоступен" }, { status: 503 }))
    .mockResolvedValueOnce(new Response("<html>"));
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click");
  render(<UpdateArchive />);
  const button = screen.getByRole("button");
  fireEvent.click(button);
  expect(await screen.findByText("Комплект недоступен")).toBeVisible();
  fireEvent.click(button);
  expect(await screen.findByText(/Не удалось сформировать архив/)).toBeVisible();
  expect(click).not.toHaveBeenCalled();
});
