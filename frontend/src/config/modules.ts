import {
  AuditOutlined,
  BarChartOutlined,
  CalendarOutlined,
  FileSearchOutlined,
  PieChartOutlined,
  SwapOutlined,
  TagsOutlined,
  DashboardOutlined,
} from "@ant-design/icons";
import type { Job } from "../api";
import lamodaLogo from "../assets/marketplace-lamoda.ico";
import marketLogo from "../assets/marketplace-market.svg";
import ozonLogo from "../assets/marketplace-ozon.png";
import wbLogo from "../assets/marketplace-wb.ico";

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
export type ModuleId = Exclude<Job["module"], "product_matching">;
type Module = {
  id: ModuleId;
  title: string;
  department: Department;
  description: string;
  icon: typeof BarChartOutlined;
  route: `/modules/${ModuleId}` | `/modules/stock_kpi/${ModuleId}`;
  childOnly?: true;
  availability: "available";
};

export const agedStockModule = {
  id: "aged_stock",
  route: "/modules/stock_kpi/aged_stock",
  title: "Доля старого запаса",
  department: "Коммерческий отдел",
  description:
    "Анализ доли старого товарного запаса по коллекциям и последнему внешнему поступлению.",
  icon: DashboardOutlined,
  availability: "available",
  childOnly: true,
} satisfies Module;

export const marketplaceAnalyticsTitle = "Аналитика маркетплейсов";
export const marketplaceAnalyticsDescription = "Комплексный анализ продаж, ассортимента, товарных остатков, финансовой эффективности и продвижения на маркетплейсах.";

export const modules: readonly Module[] = [
  {
    id: "marketplace_analytics",
    title: marketplaceAnalyticsTitle,
    department: "Маркетплейсы",
    description: marketplaceAnalyticsDescription,
    icon: PieChartOutlined,
    route: "/modules/marketplace_analytics",
    availability: "available",
  },
  {
    id: "merchandise",
    title: "Анализ продаж",
    department: "Коммерческий отдел",
    description:
      "Сравнение плановых и фактических продаж, анализ остатков и прогнозов с рекомендациями для коммерческого отдела.",
    icon: BarChartOutlined,
    route: "/modules/merchandise",
    availability: "available",
  },
  {
    id: "tnved",
    title: "Подбор кодов ТН ВЭД",
    department: "ВЭД",
    description:
      "Автоматический подбор кодов ТН ВЭД для товаров с выделением спорных позиций для проверки специалистом.",
    icon: TagsOutlined,
    route: "/modules/tnved",
    availability: "available",
  },
  {
    id: "certificates",
    title: "Сопоставление сертификатов",
    department: "ВЭД",
    description:
      "Сопоставление товаров из заказов с сертификатами по реестру и выделение позиций для дополнительной проверки.",
    icon: AuditOutlined,
    route: "/modules/certificates",
    availability: "available",
  },
  {
    id: "shipment_schedule",
    title: "График отгрузок",
    department: "ВЭД",
    description:
      "Перенос товаров из заказов поставщиков в график отгрузок с проверкой данных перед сохранением.",
    icon: CalendarOutlined,
    route: "/modules/shipment_schedule",
    availability: "available",
  },
  {
    id: "shipment_documents",
    title: "Проверка отгрузочных документов",
    department: "ВЭД",
    description:
      "Сверка количества товаров между перечнем товара, инвойсом и упаковочным листом по артикулам и размерам.",
    icon: FileSearchOutlined,
    route: "/modules/shipment_documents",
    availability: "available",
  },
  {
    id: "order_invoice_reconciliation",
    title: "Сверка заказов и инвойсов",
    department: "ВЭД",
    description:
      "Сопоставление заказов поставщиков с инвойсами по товарам, количеству, ценам и срокам с выявлением расхождений.",
    icon: SwapOutlined,
    route: "/modules/order_invoice_reconciliation",
    availability: "available",
  },
  {
    id: "delivery_gmroi",
    route: "/modules/stock_kpi/delivery_gmroi",
    title: "KPI запаса",
    department: "Коммерческий отдел",
    description:
      "GMROI поставок, партий NOS и сезонных коллекций по выгрузкам 1С.",
    icon: DashboardOutlined,
    availability: "available",
  },
  {
    id: "seasonal_gmroi",
    route: "/modules/stock_kpi/seasonal_gmroi",
    title: "GMROI коллекций",
    department: "Коммерческий отдел",
    description: "Анализ эффективности товарного запаса сезонных коллекций.",
    icon: DashboardOutlined,
    availability: "available",
    childOnly: true,
  },
  {
    id: "corporate_gmroi",
    route: "/modules/stock_kpi/corporate_gmroi",
    title: "Корпоративный GMROI",
    department: "Коммерческий отдел",
    description:
      "Динамика эффективности запаса компании и товарных групп за скользящие 12 месяцев.",
    icon: DashboardOutlined,
    availability: "available",
    childOnly: true,
  },
  {
    id: "inventory_months",
    route: "/modules/stock_kpi/inventory_months",
    title: "Общий запас в месяцах (TIM)",
    department: "Коммерческий отдел",
    description: "Обеспеченность запасом, динамика TIM и выполнение цели по компании и товарным группам.",
    icon: DashboardOutlined,
    availability: "available",
    childOnly: true,
  },
  agedStockModule,
];

export const entryModules = modules.filter((module) => !module.childOnly);

export const stockKpiRoute = "/modules/stock_kpi";
export const wbAdministrationRoute = "/administration/api-wb";
export const ozonAdministrationRoute = "/administration/api-ozon";
export const yandexMarketAdministrationRoute = "/administration/api-yandex-market";
export const masterDataTitle = "Справочник номенклатуры 1С";
export const masterDataRoute = "/administration/master-data";
export const matchingRoute = "/administration/product-matching";
export const matchingTitle = "Сопоставление номенклатуры";
export const lamodaAdministrationRoute = "/administration/api-lamoda";
export const marketplaceApiRoute = "/administration/marketplace-api";
export const marketplaceApiTitle = "API маркетплейсов";
export const marketplaceApiModules = {
  wb: {
    cardTitle: "Wildberries",
    title: "API Wildberries",
    route: wbAdministrationRoute,
    logo: wbLogo,
    description: "Подключение, ручное получение данных и регламентные задания Wildberries.",
  },
  ozon: {
    cardTitle: "Ozon",
    title: "API Ozon",
    route: ozonAdministrationRoute,
    logo: ozonLogo,
    description: "Подключение, ручное получение данных и регламентные задания Ozon.",
  },
  yandex: {
    cardTitle: "Яндекс Маркет",
    title: "API Яндекс Маркет",
    route: yandexMarketAdministrationRoute,
    logo: marketLogo,
    description: "Подключение, ручное получение данных и регламентные задания Яндекс Маркета.",
  },
  lamoda: {
    cardTitle: "Lamoda",
    title: "API Lamoda",
    route: lamodaAdministrationRoute,
    logo: lamodaLogo,
    description: "Подключение, ручное получение данных и регламентные задания Lamoda.",
  },
};
export const marketplaceApiChildren = Object.values(marketplaceApiModules).map(({ route }) => route);
export const legacyWbRoute = "/projects/mup-ros";

export function moduleHref(module: Module, jobId?: string | null) {
  return `#${module.route}${jobId ? `?job=${encodeURIComponent(jobId)}` : ""}`;
}

export function moduleEntryHref(module: Module, jobId?: string | null) {
  return module.id === "delivery_gmroi"
    ? `#${stockKpiRoute}`
    : moduleHref(module, jobId);
}
