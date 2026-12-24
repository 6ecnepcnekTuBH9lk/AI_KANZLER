import { Card } from "antd";
import type { ReactNode } from "react";
import { OpenModuleButton } from "./OpenModuleButton";

export function ModuleNavigationCard({ title, description, href, icon }: {
  title: string;
  description: string;
  href: string;
  icon?: ReactNode;
}) {
  return <Card className="module-card">
    <h3 className={icon ? "module-navigation-heading" : undefined}>
      {icon && <span aria-hidden="true" className="module-navigation-icon">{icon}</span>}
      <span>{title}</span>
    </h3>
    <p>{description}</p>
    <OpenModuleButton href={href} />
  </Card>;
}
