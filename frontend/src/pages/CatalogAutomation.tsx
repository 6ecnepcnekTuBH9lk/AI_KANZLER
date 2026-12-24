import { useEffect, useId, useState } from "react";
import { Alert, Button, Input, Space, Switch, Typography } from "antd";
import { api, type Job } from "../api";
import { displayMessage } from "../app/displayText";
import { OperationStatusBar } from "../app/OperationStatusBar";

export type Schedule = {
  key: string;
  enabled: boolean;
  state: string;
  time_zone: string;
  window: string;
  last_success_at?: string;
  next_at?: string;
  error?: string;
  operation?: Pick<Job, "id" | "status" | "progress" | "message" | "created_at" | "finished_at">;
};

export type SourceCard = {
  source: string;
  label: string;
  model: "" | "fbo" | "fbs";
  available: boolean;
  reason: string;
  schedule: Schedule | null;
  last_received_at?: string;
};

export type AutomationView = Pick<Schedule, "window" | "next_at" | "last_success_at">;

const statuses: Record<string, string> = {
  disabled: "Автоматическое получение выключено",
  waiting: "Ожидается плановый запуск",
  running: "Выполняется получение данных",
  completed: "Данные получены",
  retry: "Ожидается повторная попытка",
  unavailable: "Источник недоступен",
  failed: "Ошибка получения данных",
  deferred: "Ожидается завершение другой операции",
};

const dateTime = new Intl.DateTimeFormat("ru-RU", {
  dateStyle: "short", timeStyle: "short", timeZone: "Europe/Moscow",
});
const formatDate = (value?: string) => value ? dateTime.format(new Date(value)) : "-";

export function AutomationFacts({ status, view, saveTime, saving }: {
  status: string; view: AutomationView; saveTime?: (value: string) => Promise<boolean>; saving?: boolean;
}) {
  const timeId = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const value = draft ?? view.window;
  return <Space orientation="vertical" size="small">
    <Typography.Text>Статус: <em>{status}</em></Typography.Text>
    <Typography.Text>Периодичность: <em>Один раз в сутки</em></Typography.Text>
    {saveTime ? <form className="marketplace-start-time" onSubmit={async (event) => {
      event.preventDefault();
      if (await saveTime(value)) setDraft(null);
    }}>
      <label htmlFor={timeId}>Начало получения:</label>
      <Input id={timeId} size="small" value={value} onChange={(event) => setDraft(event.target.value)}
        placeholder="ЧЧ:ММ" maxLength={5} pattern="(?:[01][0-9]|2[0-3]):[0-5][0-9]" required disabled={saving} />
      <Button size="small" htmlType="submit" disabled={saving || value === view.window}>Сохранить время</Button>
    </form> : <Typography.Text>Начало получения: <em>{view.window}</em></Typography.Text>}
    <Typography.Text>Последнее получение: <em>{formatDate(view.last_success_at)}</em></Typography.Text>
    <Typography.Text>Следующий запуск: <em>{formatDate(view.next_at)}</em></Typography.Text>
  </Space>;
}

export function SourceAutomation({ source, title, dailyTime, saving, toggle }: {
  source: SourceCard;
  title: string;
  dailyTime: string;
  saving: boolean;
  toggle: (key: string, enabled: boolean) => void;
}) {
  const { schedule, available, last_received_at } = source;
  if (!schedule) return <AutomationFacts status="Регламентное задание недоступно" view={{
    window: dailyTime, last_success_at: last_received_at,
  }} />;
  return <div className="module-stack">
    <AutomationFacts status={statuses[schedule.state] ?? "-"} view={{
      ...schedule, last_success_at: [last_received_at, schedule.last_success_at].filter(Boolean).sort().at(-1),
    }} />
    <Space>
      <Switch aria-label={`Автоматическое получение - ${title}`} checked={schedule.enabled}
        disabled={saving || (!available && !schedule.enabled)} onChange={(enabled) => toggle(schedule.key, enabled)} />
      <Typography.Text>Автоматическое получение</Typography.Text>
    </Space>
    {schedule.error && <Alert type={schedule.state === "failed" ? "error" : "warning"} title={displayMessage(schedule.error)} />}
    {schedule.operation && <OperationStatusBar job={schedule.operation} timeZone={schedule.time_zone} />}
  </div>;
}

export function useSourceSchedules(connector: string, version?: string | null) {
  const url = `/api/catalog-automation/connectors/${connector}`;
  const [sources, setSources] = useState<SourceCard[]>();
  const [loadError, setLoadError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (saving) return;
    const controller = new AbortController();
    let timer: number;
    async function refresh() {
      try {
        const rows = await api<SourceCard[]>(url, { signal: controller.signal });
        if (!Array.isArray(rows)) throw new Error("Не удалось загрузить список источников.");
        if (!controller.signal.aborted) { setSources(rows); setLoadError(""); }
      } catch (e) {
        if (!controller.signal.aborted) setLoadError((e as Error).message);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(() => void refresh(), 5000);
      }
    }
    void refresh();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [url, version, saving]);

  async function toggle(key: string | null, enabled: boolean) {
    setSaving(true);
    setSaveError("");
    try {
      const options = {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled }),
      };
      if (key === null) {
        setSources(await api<SourceCard[]>(url, options));
      } else {
        const schedule = await api<Schedule>(`/api/catalog-automation/${key}`, options);
        setSources((rows) => rows?.map((row) => row.schedule?.key === key ? { ...row, schedule } : row));
      }
    } catch (e) { setSaveError((e as Error).message); }
    finally { setSaving(false); }
  }

  async function saveTime(time: string) {
    setSaving(true);
    setSaveError("");
    try {
      setSources(await api<SourceCard[]>(`${url}/time`, {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ time }),
      }));
      return true;
    } catch (e) {
      setSaveError((e as Error).message);
      return false;
    } finally { setSaving(false); }
  }

  return { sources, saving, error: saveError || loadError, toggle, saveTime, url };
}
