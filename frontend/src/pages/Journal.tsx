import { useState } from "react";
import { Button, Checkbox, Modal, message as notices } from "antd";
import type { ColumnType } from "antd/es/table";
import { DeleteOutlined } from "@ant-design/icons";
import { api } from "../api";

type Removal = { deleted: number; deleted_ids?: string[]; active?: number; warning?: string };
type RecordKey = { id?: string; revision?: number; status?: string };
const key = (row: RecordKey) => String(row.id ?? row.revision);
const selectable = (row: RecordKey) => !row.status || ["completed", "failed"].includes(row.status);

export function runTime(start?: string, finish?: string) {
  if (!start || !finish) return "-";
  const ms = Date.parse(finish) - Date.parse(start);
  if (!Number.isFinite(ms) || ms < 0) return "-";
  if (ms < 1000) return ms + " мс";
  const seconds = Math.floor(ms / 1000);
  return [seconds >= 3600 && Math.floor(seconds / 3600) + " ч", seconds >= 60 && Math.floor(seconds / 60) % 60 + " мин", seconds % 60 + " с"].filter(Boolean).join(" ");
}

export function useJournal<T extends RecordKey>(url: string, title: string, refresh: (result: Removal) => void) {
  const [selected, setSelected] = useState<string[]>([]);
  const [confirm, setConfirm] = useState<"all" | "selected">();
  const [saving, setSaving] = useState(false);
  const [message, context] = notices.useMessage();
  const all = confirm === "all";
  const update = (keys: string[], checked: boolean) => setSelected(previous => checked
    ? [...new Set([...previous, ...keys])]
    : previous.filter(id => !keys.includes(id)));

  async function remove() {
    if (saving || !confirm) return;
    setSaving(true);
    try {
      const result = await api<Removal>(url, {
        method: "DELETE", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(all ? { all: true } : { ids: selected }),
      });
      setSelected([]);
      setConfirm(undefined);
      refresh(result);
      if (result.warning) void message.warning(`Удалено операций: ${result.deleted}. ${result.warning}`, 10);
      else if (result.active) void message.info(`Удалено операций: ${result.deleted}. Активные задания (${result.active}) остались в истории.`, 6);
      else void message.success("Удалено записей истории: " + result.deleted);
    } catch (error) {
      void message.error((all ? "Не удалось очистить историю. " : "Не удалось удалить записи. ") + (error as Error).message);
    } finally {
      setSaving(false);
    }
  }

  function column(rows: T[]): ColumnType<T> {
    const page = rows.filter(selectable).map(key);
    const checked = page.filter(id => selected.includes(id)).length;
    return {
      width: 44, align: "center", fixed: "end",
      title: <Checkbox aria-label="Выбрать все операции текущей страницы" disabled={!page.length || saving}
        checked={!!page.length && checked === page.length} indeterminate={checked > 0 && checked < page.length}
        onChange={e => update(page, e.target.checked)} />,
      render: (_, row, index) => <Checkbox aria-label={"Выбрать запись " + (index + 1)}
        checked={selected.includes(key(row))} disabled={!selectable(row) || saving}
        onChange={e => update([key(row)], e.target.checked)} />,
    };
  }

  const actions = <div className="wb-history-actions">
    {context}
    <Button icon={<DeleteOutlined aria-hidden />} disabled={saving || !selected.length} onClick={() => setConfirm("selected")}>
      Удалить выбранные{selected.length ? " (" + selected.length + ")" : ""}
    </Button>
    <Button icon={<DeleteOutlined aria-hidden />} disabled={saving} onClick={() => setConfirm("all")}>Очистить историю</Button>
    <Modal open={!!confirm} title={all ? "Очистить всю историю " + title + " и удалить связанные результаты?" : "Удалить выбранные операции и их результаты (" + selected.length + ")?"}
      okText={all ? "Очистить историю" : "Удалить"} cancelText="Отмена" okButtonProps={{ danger: true }}
      confirmLoading={saving} cancelButtonProps={{ disabled: saving }} closable={!saving}
      onCancel={() => { if (!saving) setConfirm(undefined); }} onOk={() => void remove()}>
      {all && <p>Очистка затронет завершенные операции на всех страницах, включая ранее скрытые.</p>}
      {url.endsWith("/cycles") && <p>Удалятся также дочерние операции и их выгрузки. Повторно использованные выгрузки других операций сохранятся.</p>}
      {url.endsWith("/master") && <p>При удалении предыдущей версии справочника возврат к ней станет недоступен.</p>}
      Действие необратимо.
    </Modal>
  </div>;
  return { column, actions, reset: () => setSelected([]) };
}
