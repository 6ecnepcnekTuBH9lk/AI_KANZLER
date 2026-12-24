import { Breadcrumb } from "antd";
import type { ReactNode } from "react";

export function PageHeader({
  title,
  department,
  description,
  action,
  parents = [],
}: {
  title: string;
  department?: string;
  description?: string;
  action?: ReactNode;
  parents?: { title: string; href: string }[];
}) {
  return (
    <header className="page-heading">
      {title !== "Рабочее пространство" && (
        <Breadcrumb
          items={[
            { title: <a href="#/">Главная</a> },
            ...(department ? [{ title: department }] : []),
            ...parents.map(({ title, href }) => ({ key: href, title: <a href={href}>{title}</a> })),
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
