import { useState } from "react";
import { App, Button, Card, Modal } from "antd";
import { api } from "../api";
import { PageHeader } from "../app/PageHeader";
import { Operations } from "./Operations";

type ClearedHistory = {
  deleted: number;
  deleted_ids: string[];
  active: number;
};

export function HistoryPage({
  onCleared,
}: {
  onCleared: (deletedIds: string[]) => void;
}) {
  const { message } = App.useApp();
  const [open, setOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [revision, setRevision] = useState(0);

  async function clearHistory() {
    if (clearing) return;
    setClearing(true);
    try {
      const result = await api<ClearedHistory>("/api/history", {
        method: "DELETE",
      });
      onCleared(result.deleted_ids);
      setRevision((value) => value + 1);
      setOpen(false);
      if (result.active) {
        message.info(
          `Удалено операций: ${result.deleted}. Активные задания (${result.active}) остались в истории.`,
          6,
        );
      } else {
        message.success(
          result.deleted ? "История операций очищена." : "История уже пуста.",
        );
      }
    } catch (error) {
      message.error(`Не удалось очистить историю. ${(error as Error).message}`);
    } finally {
      setClearing(false);
    }
  }

  return (
    <div className="history-page">
      <PageHeader
        title="История операций"
        action={
          <Button className="history-clear" onClick={() => setOpen(true)}>
            Очистить историю
          </Button>
        }
      />
      <Card className="operations-card">
        <Operations key={revision} />
      </Card>
      <Modal
        open={open}
        title="Очистить историю операций?"
        okText="Очистить историю"
        cancelText="Отмена"
        okButtonProps={{ danger: true }}
        cancelButtonProps={{ disabled: clearing }}
        confirmLoading={clearing}
        closable={!clearing}
        keyboard={!clearing}
        mask={{ closable: !clearing }}
        onOk={clearHistory}
        onCancel={() => {
          if (!clearing) setOpen(false);
        }}
      >
        <p>
          Все сохранённые операции будут удалены из истории. Отменить это
          действие нельзя.
        </p>
      </Modal>
    </div>
  );
}
