import { ModuleNavigationCard } from "../app/ModuleNavigationCard";
import { PageHeader } from "../app/PageHeader";
import { marketplaceApiModules, marketplaceApiTitle } from "../config/modules";
import { MarketplaceControlCycle } from "./MarketplaceControlCycle";

export default function MarketplaceApiPage() {
  return <>
    <PageHeader title={marketplaceApiTitle} department="Администрирование" />
    <div className="module-stack">
      <div className="module-grid marketplace-api-grid">
        {Object.values(marketplaceApiModules).map(({ cardTitle, route, description, logo }) => (
          <ModuleNavigationCard key={route} title={cardTitle} description={description} href={`#${route}`} icon={<img src={logo} alt="" />} />
        ))}
      </div>
      <MarketplaceControlCycle />
    </div>
  </>;
}
