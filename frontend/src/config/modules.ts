import {
  AuditOutlined,
  BarChartOutlined,
  CalendarOutlined,
  TagsOutlined,
} from "@ant-design/icons";
import type { Job } from "../api";

export const departments = [
  "Интернет-магазин",
  "Маркетплейсы",
  "Маркетинг",
  "ВЭД",
  "Розница",
  "Финансы",
  "HR",
  "Коммерческий отдел",
] as const;

export type Department = (typeof departments)[number];
export type ModuleId = Job["module"];
type Module = {
  id: ModuleId;
  title: string;
  department: Department;
  description: string;
  icon: typeof BarChartOutlined;
  route: `/modules/${ModuleId}`;
  availability: "available";
};

export const modules: readonly Module[] = [
  {
    id: "merchandise",
    title: "Анализ продаж",
    department: "Коммерческий отдел",
    description:
      "План/факт коллекции, прогноз, операционные сигналы и рекомендации",
    icon: BarChartOutlined,
    route: "/modules/merchandise",
    availability: "available",
  },
  {
    id: "tnved",
    title: "Подбор кодов ТН ВЭД",
    department: "ВЭД",
    description:
      "Подбор десятизначных кодов по характеристикам с подтверждением Alta.ru",
    icon: TagsOutlined,
    route: "/modules/tnved",
    availability: "available",
  },
  {
    id: "certificates",
    title: "Сопоставление сертификатов",
    department: "ВЭД",
    description:
      "Проверка и заполнение номеров документов в заказах по актуальному реестру",
    icon: AuditOutlined,
    route: "/modules/certificates",
    availability: "available",
  },
  {
    id: "shipment_schedule",
    title: "График отгрузок",
    department: "ВЭД",
    description:
      "Перенос товарных позиций из заказов поставщика в действующий график отгрузок",
    icon: CalendarOutlined,
    route: "/modules/shipment_schedule",
    availability: "available",
  },
];

export function moduleHref(module: Module, jobId?: string | null) {
  return `#${module.route}${jobId ? `?job=${encodeURIComponent(jobId)}` : ""}`;
}
