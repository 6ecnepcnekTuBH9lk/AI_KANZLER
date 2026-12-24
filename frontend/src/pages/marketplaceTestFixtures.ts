import { fireEvent, screen, within } from "@testing-library/react";
import type { SourceCard } from "./CatalogAutomation";

export function sourceFixture(key: string, source: string, label: string, fields: Partial<SourceCard> = {}): SourceCard {
  return {
    source, label, model: "", available: true, reason: "",
    schedule: { key, enabled: false, state: "disabled", window: "03:30", time_zone: "Europe/Moscow" }, ...fields,
  };
}

export async function openSource(title: string) {
  const header = await screen.findByRole("button", { name: title });
  const card = header.closest<HTMLElement>(".marketplace-source-card")!;
  if (header.getAttribute("aria-expanded") !== "true") fireEvent.click(header);
  return within(card);
}

export async function chooseFullDownload(scope: ReturnType<typeof within>) {
  fireEvent.mouseDown(scope.getByRole("combobox", { name: "Режим получения" }));
  fireEvent.click(await screen.findByText("Полное получение", { selector: ".ant-select-item-option-content" }));
}
