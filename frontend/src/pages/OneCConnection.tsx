import { useEffect, useState } from "react";
import { Alert, Button, Card, Descriptions, Space, Spin } from "antd";
import { api } from "../api";

type Connection = {
  status: "not_configured" | "not_checked" | "connected" | "unavailable";
  database: string | null;
  method: "MCP:RSV Data";
  last_successful_check: string | null;
  error: string | null;
};

const labels = {
  not_configured: "Не настроено",
  not_checked: "Не проверено",
  connected: "Подключено",
  unavailable: "Недоступно",
};
const endpoint = "/api/integrations/1c";
const requestError = "Не удалось получить результат проверки подключения к 1С.";

export function OneCConnection() {
  const [connection, setConnection] = useState<Connection>();
  const [loading, setLoading] = useState(true);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    api<Connection>(endpoint + "/status", { signal: controller.signal })
      .then(setConnection)
      .catch(() => {
        if (!controller.signal.aborted) setError(requestError);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, []);

  async function check() {
    setChecking(true);
    setError("");
    try {
      setConnection(
        await api<Connection>(endpoint + "/check", { method: "POST" }),
      );
    } catch {
      setError(requestError);
    } finally {
      setChecking(false);
    }
  }

  const successTime = connection?.last_successful_check;
  return (
    <Card title="Подключение к 1С">
      <Space orientation="vertical" size="middle" style={{ width: "100%" }}>
        {loading ? (
          <Spin />
        ) : (
          <Descriptions
            column={1}
            size="small"
            items={[
              {
                key: "status",
                label: "Состояние",
                children: connection ? labels[connection.status] : "Недоступно",
              },
              {
                key: "database",
                label: "Информационная база",
                children: connection?.database || "-",
              },
              {
                key: "method",
                label: "Способ соединения",
                children: connection?.method || "MCP:RSV Data",
              },
              {
                key: "time",
                label: "Последняя успешная проверка",
                children: successTime ? (
                  <time dateTime={successTime}>
                    {new Date(successTime).toLocaleString("ru-RU")}
                  </time>
                ) : (
                  "-"
                ),
              },
            ]}
          />
        )}
        {(error || connection?.error) && (
          <Alert
            type={
              error || connection?.status === "unavailable" ? "warning" : "info"
            }
            title={error || connection?.error}
            showIcon
          />
        )}
        <Button
          disabled={loading || checking}
          loading={checking}
          onClick={() => void check()}
        >
          Проверить подключение
        </Button>
      </Space>
    </Card>
  );
}
