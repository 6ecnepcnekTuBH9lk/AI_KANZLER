import { Tag } from "antd";
import { stateNames } from "../api";

const tones: Record<string, string> = {
  ХИТ: "success",
  "В ПЛАНЕ": "success",
  РИСК: "warning",
  АУТСАЙДЕР: "warning",
  "Код определен": "success",
  Подтверждено: "success",
  "Подтверждено с ограничениями": "warning",
  Конфликт: "error",
  CONFIRMED: "success",
  "Техническая ошибка": "error",
  "ТРЕБУЕТ ПРОВЕРКИ": "warning",
  "ПОДТВЕРЖДЕННАЯ ПРОБЛЕМА": "warning",
  completed: "success",
  running: "processing",
  awaiting_review: "warning",
  failed: "error",
};
export function Status({ value }: { value: string }) {
  const label = value === "Код определ\u0451н" ? "Код определен" : value;
  return (
    <Tag className="status-tag" color={tones[label] ?? "default"}>
      {stateNames[label] || label}
    </Tag>
  );
}
