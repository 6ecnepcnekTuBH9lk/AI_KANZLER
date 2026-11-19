import { Card, Empty } from "antd";

export const vedEmptyMessage = "Выберите файлы для начала работы";

export function ModuleEmptyState({ description }: { description: string }) {
  return (
    <Card>
      <Empty description={description} />
    </Card>
  );
}
