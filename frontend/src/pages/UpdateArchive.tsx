import { useRef, useState } from "react";
import { OperationProgress } from "../app/OperationProgress";
import { Alert, Button, Card, Space, Typography } from "antd";

const failure = "Не удалось сформировать архив обновления. Повторите попытку.";

export function UpdateArchive({ version }: { version?: string }) {
  const active = useRef(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  async function download() {
    if (active.current) return;
    active.current = true;
    setLoading(true);
    setError("");
    try {
      const response = await fetch("/api/settings/update-archive", {
        method: "POST",
        signal: AbortSignal.timeout(60000),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        setError(typeof data?.detail === "string" ? data.detail : failure);
        return;
      }
      const name = response.headers.get("Content-Disposition")
        ?.match(/filename="(KANZLER_AI_update_[\d.a-f_-]+\.zip)"/)?.[1];
      const blob = await response.blob();
      if (!name || !blob.size || blob.type !== "application/zip") throw new Error();
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = name;
      document.body.append(link);
      try {
        link.click();
      } finally {
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      }
    } catch {
      setError(failure);
    } finally {
      active.current = false;
      setLoading(false);
    }
  }

  return (
    <Card title="Обновление приложения">
      <Space orientation="vertical" size="middle">
        {version && <Typography.Text>Версия {version}</Typography.Text>}
        <Button type="primary" loading={loading} disabled={loading} onClick={download}>
          Сформировать архив для обновления
        </Button>
        {loading && <OperationProgress active />}
        {error && <Alert title={error} type="error" showIcon />}
      </Space>
    </Card>
  );
}
