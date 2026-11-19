import { Breadcrumb } from "antd";
import type { ReactNode } from "react";

export function PageHeader({
  title,
  department,
  description,
  action,
}: {
  title: string;
  department?: string;
  description?: string;
  action?: ReactNode;
}) {
  return (
    <header className="page-heading">
      {title !== "Рабочее пространство" && (
        <Breadcrumb
          items={[
            { title: <a href="#/">Главная</a> },
            ...(department ? [{ title: department }] : []),
            { title },
          ]}
        />
      )}
      <div className="page-title">
        <div>
          <h1>{title}</h1>
          {description && <p>{description}</p>}
        </div>
        {action}
      </div>
    </header>
  );
}
