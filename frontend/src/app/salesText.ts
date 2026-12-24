import { format } from "../api";

const terms: Record<string, string> = {
  "CATEGORY PLAN": "категорийный план",
  "ARTICLE PLAN": "поартикульный план",
  "WB PLAN": "план аутлетов и маркетплейсов",
  "Target ST": "целевой процент реализации",
  "Forecast ST": "прогнозный процент реализации",
  "Stock Cover": "запас в неделях продаж",
  "Required pace": "требуемый темп",
  "W/W": "изменение за неделю",
  "pre-season": "предсезон",
  "Sell-through": "процент реализации",
  WNN: "контрольная неделя",
  Regular: "Основной ассортимент",
  WB: "Аутлеты и маркетплейсы",
  PLAN: "план",
  FACT: "факт",
  Forecast: "прогноз",
  ST: "процент реализации",
  SKU: "артикул",
  pace: "темп",
  gate: "порог",
  fallback: "по категории",
  Markup: "коэффициент наценки",
  Gap: "отклонение",
  Avg: "среднее",
};
const term = new RegExp(`\\b(?:${Object.keys(terms).join("|")})\\b`, "gi");
const translations = Object.fromEntries(
  Object.entries(terms).map(([key, value]) => [key.toLowerCase(), value]),
);

export function salesText(value = "") {
  return value
    .replace(
      /порог min\(70%,\s*Target ST\)/gi,
      "порог, равный меньшему из 70% и целевого процента реализации",
    )
    .replace(/(\s|^)([Вв]) FACT\b/g, "$1$2 выгрузке продаж")
    .replace(/Нет FACT\b/g, "Нет данных о продажах")
    .replace(/снимка FACT\b/gi, "выгрузки продаж")
    .replace(/База FACT\b/g, "Начальный остаток")
    .replace(/проверка Target ST\b/gi, "Проверка целевого процента реализации")
    .replace(/ниже Target ST\b/gi, "ниже целевого процента реализации")
    .replace(
      /корректный индивидуальный Target ST\b/gi,
      "корректный целевой процент реализации",
    )
    .replace(term, (word: string, offset: number) => {
      const translated = translations[word.toLowerCase()];
      return offset === 0 && /^[A-Z]/.test(word)
        ? translated.charAt(0).toUpperCase() + translated.slice(1)
        : translated;
    })
    .replace(/\s*[\u2014\u00b7]\s*/g, " - ")
    .replace(/\u2013/g, "-")
    .trim();
}

export function salesValue(value: unknown, key?: string) {
  return salesText(format(value, key));
}
