import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import type { Job } from "../api";
import { OperationStatusBar } from "./OperationStatusBar";

afterEach(cleanup);

const job: Job = {
  id: "test",
  module: "certificates",
  title: "Проверка",
  status: "queued",
  message: "В очереди",
  created_at: "2026-11-19T09:41:00Z",
  progress: 0,
  files: [],
};

it("показывает очередь и реальные данные этапа", () => {
  const view = render(<OperationStatusBar job={job} />);
  expect(screen.getByRole("status")).toHaveTextContent("В очереди");
  expect(screen.getByRole("progressbar")).not.toHaveAttribute("aria-valuenow");
  expect(screen.getByRole("progressbar")).toHaveAttribute(
    "data-active",
    "false",
  );
  expect(screen.getByRole("status")).not.toHaveTextContent("Этап:");
  view.rerender(
    <OperationStatusBar
      job={{
        ...job,
        status: "running",
        progress: 42,
        message: "Проверка реестра",
      }}
    />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("Проверка реестра");
  expect(screen.getByRole("status")).not.toHaveTextContent("Этап:");
  expect(screen.getByLabelText("Прогресс 42 %")).toBeVisible();
  expect(screen.getByRole("progressbar")).toHaveAttribute(
    "aria-valuenow",
    "42",
  );
  expect(screen.getByRole("progressbar")).toHaveAttribute(
    "data-active",
    "true",
  );
  const separators = screen
    .getByRole("status")
    .querySelectorAll(".ved-operation-separator");
  expect(separators).toHaveLength(3);
  for (const separator of separators) {
    expect(separator.textContent).toBe("-");
    expect(separator).toHaveAttribute("aria-hidden", "true");
  }
  view.rerender(<OperationStatusBar job={null} submitting />);
  expect(screen.getByRole("progressbar")).not.toHaveAttribute("aria-valuenow");
  view.rerender(<OperationStatusBar job={{ ...job, status: "completed" }} />);
  expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
});

it("сохраняет анимируемый элемент при опросе и отражает только реальный процент", () => {
  const running = { ...job, status: "running" as const, message: "Обработка" };
  const view = render(<OperationStatusBar job={running} />);
  const bar = screen.getByRole("progressbar");
  const fill = bar.firstElementChild;
  expect(bar).toHaveAttribute("data-active", "true");
  expect(bar).not.toHaveAttribute("aria-valuenow");
  view.rerender(<OperationStatusBar job={{ ...running, progress: 65 }} />);
  expect(bar).toHaveAttribute("aria-valuenow", "65");
  expect(fill).toHaveStyle({ width: "65%" });
  view.rerender(
    <OperationStatusBar
      job={{ ...running, progress: 80, message: "Сохраняем" }}
    />,
  );
  expect(screen.getByRole("progressbar").firstElementChild).toBe(fill);
  expect(bar).toHaveAttribute("aria-valuenow", "80");
  expect(fill).toHaveStyle({ width: "80%" });
  view.rerender(
    <OperationStatusBar job={{ ...running, status: "awaiting_review" }} />,
  );
  expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
});

it("форматирует время в зоне браузера и пропускает некорректные даты", () => {
  const finished = "2026-11-19T09:43:00+00:00";
  const view = render(
    <OperationStatusBar
      job={{ ...job, status: "completed", finished_at: finished }}
    />,
  );
  const local = new Intl.DateTimeFormat("ru-RU", {
    dateStyle: "short",
    timeStyle: "short",
  });
  expect(screen.getByRole("status")).toHaveTextContent(
    local.format(new Date(job.created_at)),
  );
  expect(
    view.container.querySelector(`time[datetime="${finished}"]`),
  ).toBeInTheDocument();
  expect(screen.getByRole("status")).not.toHaveTextContent(
    /Запущено|Длительность/,
  );
  view.rerender(
    <OperationStatusBar
      job={{ ...job, status: "completed", created_at: "invalid" }}
    />,
  );
  expect(view.container.querySelector("time")).toBeNull();
});

it("показывает исходную ошибку в раскрываемой строке", () => {
  const message = "Не удалось прочитать заголовки. ".repeat(10).trim();
  render(
    <OperationStatusBar
      job={{ ...job, status: "failed", error: { message } }}
    />,
  );
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent("Ошибка");
  expect(alert.querySelector("details summary")).toHaveTextContent(message);
  expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
});
