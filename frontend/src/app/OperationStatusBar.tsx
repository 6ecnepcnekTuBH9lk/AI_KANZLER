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

export function OperationStatusBar({
  job,
  error,
  submitting,
  loading,
  startedAt,
}: {
  job: Job | null;
  error?: string;
  submitting?: boolean;
  loading?: boolean;
  startedAt?: string;
}) {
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
  const finished = state === "completed" ? timestamp(job?.finished_at) : null;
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
    state === "running" && job && job.progress > 0 && job.progress <= 100;
  return (
    <div className="ved-operation-status" role={failed ? "alert" : "status"}>
      <span className="muted">Статус</span>
      <Status value={state} />
      {failure ? (
        <details className="ved-operation-error">
          <summary>{failure}</summary>
        </details>
      ) : (
        <>
          {started && (
            <span className="ved-operation-meta">
              Запущено:{" "}
              <time dateTime={startedAt}>{localDateTime.format(started)}</time>
            </span>
          )}
          {created && !started && (
            <span className="ved-operation-meta">
              Создано:{" "}
              <time dateTime={job?.created_at}>
                {localDateTime.format(created)}
              </time>
            </span>
          )}
          {finished && (
            <span className="ved-operation-meta">
              Завершено:{" "}
              <time dateTime={job?.finished_at ?? undefined}>
                {(created?.toDateString() === finished.toDateString()
                  ? localTime
                  : localDateTime
                ).format(finished)}
              </time>
            </span>
          )}
          {duration && (
            <span className="ved-operation-meta">Длительность: {duration}</span>
          )}
          {stage && <span className="ved-operation-meta">Этап: {stage}</span>}
          {showProgress && (
            <span
              className="ved-operation-meta"
              aria-label={`Прогресс ${job.progress} %`}
            >
              {job.progress} %
            </span>
          )}
        </>
      )}
    </div>
  );
}
