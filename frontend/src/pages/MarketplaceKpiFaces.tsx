import { useId, useRef, useState, type ReactNode } from "react";
import { QuestionCircleOutlined, RollbackOutlined } from "@ant-design/icons";
import {
  definitions, excluded, incompleteCost, missingLamodaExpenses, names, operational,
  type Metric, type MetricStatus,
} from "./marketplaceOverviewModel";

const explanations: Record<Metric, string> = {
  gross_sales: "Стоимость продаж до вычета возвратов.",
  refunds: "Сумма принятых возвратов.",
  gross_profit: "Из чистых продаж вычитаем историческую себестоимость тех же операций. Расходы площадок еще не вычтены.",
  expenses: "Сумма комиссий и услуг по данным площадок. Общие расходы не распределяем по отдельным товарам.",
  compensation: "Учитываем возмещения и корректировки с их знаками.",
  payout: "Сумма к перечислению по отчету.",
  order_amount: "Умножаем цену на количество и складываем суммы заказов, включая отмены и невыкуп.",
  order_units: "Спрос на всех выбранных площадках. Суммируем единицы в заказах любой валюты, включая отмены и невыкуп.",
  net_sales: "Сумма продаж за вычетом возвратов.",
  net_units: "Проданные единицы, включая выкупы, минус возвраты.",
  cost: "Из исторической себестоимости продаж по данным 1С вычитаем себестоимость возвратов по исходной продаже.",
  mup: "Чистые продажи делим на себестоимость тех же операций с учетом возвратов. При MUP 2,07 на 1 ₽ себестоимости приходится 2,07 ₽ продаж.",
  profit: "Чистые продажи минус себестоимость и расходы площадки плюс компенсации. Общие расходы компании не вычитаем.",
  ros: "Прибыль после расходов площадки делим на чистые продажи тех же площадок и операций и умножаем на 100%.",
};

function helpNote(metric: Metric, info?: MetricStatus, product = false) {
  if (!info) return "";
  const profit = metric === "profit" || metric === "ros";
  const excludedLamoda = profit && missingLamodaExpenses(info);
  const omitted = excluded(info);
  const notes: string[] = [];
  if (metric === "compensation" && info.included.includes("ozon")) notes.push("У Ozon включены баллы и софинансирование оцененных строк.");
  if (excludedLamoda) notes.push("У Lamoda не подтверждены расходы.");
  if (!info.included.length) {
    if (product && profit) return "Нет подтвержденных расходов по товару. Общие расходы площадки не распределяем.";
    if (excludedLamoda) return notes.join(" ");
    if (info.reasons.some(reason => reason.includes("Знаменатель"))) {
      return metric === "mup" ? "Нужна положительная себестоимость." : "Нужны положительные чистые продажи.";
    }
    if (profit && info.reasons.some(reason => /расход/i.test(reason))) return "Расходы не прошли сверку.";
    return "Для расчета недостаточно данных.";
  }
  const other = excludedLamoda ? names(info.areas.filter(key => !key.startsWith("lamoda") && !info.included.includes(key))) : omitted;
  if (other) notes.push(`Без учета ${other}.`);
  if (metric === "order_amount" && info.operations?.excluded) {
    notes.push(info.reasons.some(text => text.includes("в других валютах"))
      ? "Исключены заказы в других валютах." : "Заказы без рублевой цены исключены.");
  }
  if (metric === "order_units" && info.operations?.excluded) notes.push("Учтены только известные количества.");
  const sources = operational(info);
  if (metric === "net_sales" || metric === "net_units") {
    const reports = info.included.filter(area => info.basis?.[area] === "realization");
    if (reports.length) notes.push(sources.length ? `${names(reports)} - отчеты.` : "По финансовым отчетам.");
  }
  if (sources.length) notes.push(`${names(sources, true)} - оперативные данные.`);
  if (incompleteCost(info)) notes.push("Только операции с оценкой 1С.");
  return notes.join(" ");
}

export function KpiFaces({ metric, info, children, product, comparison }: { metric: Metric; comparison?: string; product?: boolean; info?: MetricStatus; children: ReactNode }) {
  const explanation = product && metric === "order_units"
    ? "Количество заказанных единиц. Динамика сравнивает спрос за два периода. Продажи и возвраты могут относиться к более ранним заказам."
    : explanations[metric];
  return <KpiFlip title={definitions[metric].title} explanation={explanation}
    note={[helpNote(metric, info, product), comparison].filter(Boolean).join(" ")}>{children}</KpiFlip>;
}

export function KpiFlip({ title, explanation, note, children }: {
  title: string; explanation: string; note?: string; children: ReactNode;
}) {
  const [face, setFace] = useState<"front" | "back" | "closing">("front");
  const open = face === "back";
  const id = useId();
  const button = useRef<HTMLButtonElement>(null);
  return <div className="marketplace-kpi-faces" data-open={open} onKeyDown={event => {
    if (open && event.key === "Escape") {
      setFace("closing");
      button.current?.focus();
    }
  }}>
    <div className="marketplace-kpi-front" inert={open} aria-hidden={open}>{children}</div>
    <div className="marketplace-kpi-back" role="region" aria-label={title} id={id} inert={!open} aria-hidden={!open}
      onTransitionEnd={() => { if (!open) setFace("front"); }}>
      {face !== "front" && <>
        <strong>{title}</strong>
        <div>{explanation}</div>
        <div className="marketplace-kpi-note">{note}</div>
      </>}
    </div>
    <button ref={button} type="button" className="marketplace-kpi-toggle" aria-expanded={open}
      aria-controls={id} aria-describedby={open ? id : undefined}
      aria-label={`${open ? "Вернуться к показателю" : "Справка"} - ${title}`} onClick={() => setFace(open ? "closing" : "back")}>
      {open ? <RollbackOutlined /> : <QuestionCircleOutlined />}
    </button>
  </div>;
}
