import type { ReactNode } from "react";
import { stateNames, type Job } from "../api";
import { Status } from "./Status";

const localDateTime = new Intl.DateTimeFormat("ru-RU", {
  dateStyle: "short",
  timeStyle: "short",
});
const localTime = new Intl.DateTimeFormat("ru-RU", { timeStyle: "short" });

function timestamp(value?: string | null) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date : null;
}

function OperationMeta({
  children,
  label,
}: {
  children: ReactNode;
  label?: string;
}) {
  return (
    <span className="ved-operation-meta">
      <span className="ved-operation-separator" aria-hidden="true">
        -
      </span>
      <span aria-label={label}>{children}</span>
    </span>
  );
}

export function OperationStatusBar({
  job,
  error,
  submitting,
  loading,
  startedAt,
  timeZone,
  formatMessage = (value) => value,
}: {
  job: Pick<Job, "status" | "created_at" | "finished_at" | "message" | "progress" | "error"> | null;
  error?: string;
  submitting?: boolean;
  loading?: boolean;
  startedAt?: string;
  timeZone?: string;
  formatMessage?: (value: string) => string;
}) {
  const dateTime = timeZone
    ? new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short", timeZone })
    : localDateTime;
  const failed = !submitting && (Boolean(error) || job?.status === "failed");
  const state = submitting
    ? "Запуск"
    : failed
      ? "failed"
      : (job?.status ?? (loading ? "Загрузка задания" : null));
  if (!state) return null;
  const failure = failed ? error || job?.error?.message || job?.message : null;
  // The executor records creation (before queuing) and completion, but no start time.
  const created = submitting ? null : timestamp(job?.created_at);
  const started = submitting ? null : timestamp(startedAt);
  const finished = state === "completed" || (timeZone && failed) ? timestamp(job?.finished_at) : null;
  const seconds =
    started && finished
      ? Math.floor((finished.getTime() - started.getTime()) / 1000)
      : -1;
  const duration =
    seconds < 0
      ? null
      : seconds >= 3600
        ? `${Math.floor(seconds / 3600)} ч ${Math.floor((seconds % 3600) / 60)} мин`
        : seconds >= 60
          ? `${Math.floor(seconds / 60)} мин ${seconds % 60} сек`
          : `${seconds} сек`;
  const stage =
    state === "running" && job?.message !== stateNames.queued
      ? job?.message
      : null;
  const showProgress =
    !failed &&
    (submitting ||
      state === "queued" ||
      state === "running" ||
      (loading && !job));
  const percent =
    !submitting &&
    state === "running" &&
    job &&
    job.progress > 0 &&
    job.progress <= 100
      ? job.progress
      : undefined;
  return (
    <div className="ved-operation-status" role={failed ? "alert" : "status"}>
      <span className="muted">Статус</span>
      <Status value={state} />
      {failure ? (
        <>
          <details className="ved-operation-error">
            <summary>{formatMessage(failure)}</summary>
          </details>
          {timeZone && created && <OperationMeta>Создано: <time dateTime={job?.created_at}>{dateTime.format(created)}</time></OperationMeta>}
          {timeZone && finished && <OperationMeta>Завершено: <time dateTime={job?.finished_at ?? undefined}>{dateTime.format(finished)}</time></OperationMeta>}
        </>
      ) : (
        <>
          {started && (
            <OperationMeta>
              Запущено:{" "}
              <time dateTime={startedAt}>{dateTime.format(started)}</time>
            </OperationMeta>
          )}
          {created && !started && (
            <OperationMeta>
              Создано:{" "}
              <time dateTime={job?.created_at}>
                {dateTime.format(created)}
              </time>
            </OperationMeta>
          )}
          {finished && (
            <OperationMeta>
              Завершено:{" "}
              <time dateTime={job?.finished_at ?? undefined}>
                {(!timeZone && created?.toDateString() === finished.toDateString()
                  ? localTime
                  : dateTime
                ).format(finished)}
              </time>
            </OperationMeta>
          )}
          {duration && <OperationMeta>Длительность: {duration}</OperationMeta>}
          {stage && <OperationMeta>{formatMessage(stage)}</OperationMeta>}
          {percent !== undefined && (
            <OperationMeta label={`Прогресс ${percent} %`}>
              {percent} %
            </OperationMeta>
          )}
        </>
      )}
      {showProgress && (
        <div
          className="ved-operation-progress"
          role="progressbar"
          aria-label="Прогресс задания"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent}
          data-active={state === "running"}
        >
          <span
            className="ved-operation-progress-fill"
            style={percent === undefined ? undefined : { width: `${percent}%` }}
          />
        </div>
      )}
    </div>
  );
}
