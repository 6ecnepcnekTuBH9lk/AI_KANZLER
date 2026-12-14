import { useEffect, useState, type FormEvent } from "react";
import { Alert, Button, Card, Input, message } from "antd";
import { api } from "../api";

const endpoint = "/api/settings/connections";
const labels = {
  smb_username: "Логин 1С",
  smb_password: "Пароль 1С",
  wb_token: "API-ключ WB",
  ozon_client_id: "Client ID Ozon",
  ozon_api_key: "API-ключ Ozon",
  yandex_market_api_key: "API-ключ Яндекс Маркета",
  lamoda_fbo_client_id: "Client ID Lamoda FBO",
  lamoda_fbo_client_secret: "Client Secret Lamoda FBO",
  lamoda_fbo_seller_id: "Seller ID Lamoda FBO",
  lamoda_fbs_client_id: "Client ID Lamoda FBS",
  lamoda_fbs_client_secret: "Client Secret Lamoda FBS",
  lamoda_fbs_seller_id: "Seller ID Lamoda FBS",
};
type Field = keyof typeof labels;
type Presence = Record<Field, boolean>;
const fields = Object.keys(labels) as Field[];
const groups: { title: string; keys: Field[] }[] = [
  { title: "1С", keys: ["smb_username", "smb_password"] },
  { title: "Wildberries", keys: ["wb_token"] },
  { title: "Ozon", keys: ["ozon_client_id", "ozon_api_key"] },
  { title: "Яндекс Маркет", keys: ["yandex_market_api_key"] },
  { title: "Lamoda FBO", keys: ["lamoda_fbo_client_id", "lamoda_fbo_client_secret", "lamoda_fbo_seller_id"] },
  { title: "Lamoda FBS", keys: ["lamoda_fbs_client_id", "lamoda_fbs_client_secret", "lamoda_fbs_seller_id"] },
];

function useConnectionStatus() {
  const [status, setStatus] = useState<Presence>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    void api<Presence>(endpoint, { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) setStatus(value); })
      .catch((exception: Error) => {
        if (!controller.signal.aborted) setError(exception.message);
      });
    return () => controller.abort();
  }, []);
  return { status, setStatus, error, setError };
}

export function MissingConnectionSettings() {
  const { status } = useConnectionStatus();
  const missing = status ? fields.filter((key) => !status[key]) : [];
  if (!missing.length) return null;
  return (
    <Alert
      className="home-connection-warning"
      type="warning"
      showIcon
      title="Не заполнены необходимые настройки подключения."
      description={
        <>
          <p>{missing.map((key) => labels[key]).join(", ")}.</p>
          Заполните настройки в разделе{" "}
          <a href="#/settings">Администрирование → Настройки</a>.
        </>
      }
    />
  );
}

export function ConnectionSettingsCard() {
  const { status, setStatus, error, setError } = useConnectionStatus();
  const [draft, setDraft] = useState<Partial<Record<Field, string>>>({});
  const [saving, setSaving] = useState(false);
  const [notifications, context] = message.useMessage();
  const changes = Object.fromEntries(Object.entries(draft).filter(([, value]) => value.trim()));

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!status || saving || !Object.keys(changes).length) return;
    setSaving(true);
    setError("");
    try {
      const updated = await api<Presence>(endpoint, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(changes),
      });
      setStatus(updated);
      setDraft({});
      void notifications.success("Настройки подключения сохранены");
    } catch (exception) {
      setError(exception instanceof Error ? exception.message : "Не удалось сохранить настройки подключения.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card title="Настройки подключения" className="connection-settings-card">
      {context}
      {error && <Alert type="error" showIcon title={error} />}
      <form className="connection-settings-form" onSubmit={(event) => void save(event)} autoComplete="off">
        {groups.map(({ title, keys }) => <fieldset className="connection-settings-group" key={title}>
          <legend>{title}</legend>
          {keys.map((key) => (
          <div className="connection-setting" key={key}>
            <label htmlFor={`connection-${key}`}>{labels[key]}</label>
            <Input
              id={`connection-${key}`}
              type="password"
              autoComplete="new-password"
              aria-description={status?.[key] ? "Настроено" : undefined}
              placeholder={status ? (status[key] ? "••••••••••" : "Не настроено") : "Загрузка…"}
              disabled={!status || saving}
              value={draft[key] ?? ""}
              onChange={(event) => setDraft({ ...draft, [key]: event.target.value })}
            />
          </div>
          ))}
        </fieldset>)}
        <Button type="primary" htmlType="submit" loading={saving} disabled={!Object.keys(changes).length || !status}>
          Сохранить
        </Button>
      </form>
    </Card>
  );
}
