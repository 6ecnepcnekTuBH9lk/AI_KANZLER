import { displayMessage } from "../app/displayText";
import { marketplaceApiModules } from "../config/modules";

export function sourceTitle(source: { label: string; model: string }) {
  const model = source.model.toUpperCase();
  const label = displayMessage(source.label);
  return model && !label.endsWith(` ${model}`) ? `${label} - ${model}` : label;
}

export type MarketplaceSourceInfo = { marketplace: keyof typeof marketplaceApiModules; label: string; model: string };

export function marketplaceSourceTitle(info?: MarketplaceSourceInfo | null) {
  return info ? `${marketplaceApiModules[info.marketplace].cardTitle} - ${sourceTitle(info)}` : "Источник";
}
