import type { useJournal } from "./Journal";
import { useEffect, useState } from "react";
import { Alert, Button, Empty, Table } from "antd";
import { DownloadOutlined } from "@ant-design/icons";
import { allRows, api, isRunning, type Job } from "../api";
import { displayMessage } from "../app/displayText";
import { matchingRoute, matchingTitle, modules, moduleHref } from "../config/modules";
import { Status } from "../app/Status";

const bilingualRoutes = {
  shipment_documents: "shipment-documents",
  order_invoice_reconciliation: "order-invoice-reconciliation",
};
const gmroiRoutes = {
  delivery_gmroi: "delivery-gmroi",
  seasonal_gmroi: "seasonal-gmroi",
  corporate_gmroi: "corporate-gmroi",
  aged_stock: "aged-stock",
  inventory_months: "inventory-months",
};

const formatNames: Record<string, string> = {
  xls: "Excel",
  xlsx: "Excel",
  xlsm: "Excel",
  xlsb: "Excel",
  doc: "Word",
  docx: "Word",
};

function documentLabel(filename: string, language?: "ru" | "en") {
  const extension = filename.match(/\.([a-z\d]+)$/i)?.[1].toLowerCase();
  const format = extension
    ? (formatNames[extension] ?? extension.toUpperCase())
    : "Файл";
  return language ? `${format} ${language.toUpperCase()}` : format;
}

type OperationDownload = {
  href: string;
  label: string;
  recentLabel: string;
  recentAriaLabel?: string;
};

function downloads(job: Job): OperationDownload[] {
  if (job.status !== "completed") return [];
  const id = encodeURIComponent(job.id);
  const bilingual = bilingualRoutes[job.module as keyof typeof bilingualRoutes];
  if (bilingual)
    return (["ru", "en"] as const).flatMap((language) => {
      const filename = job.result?.reports?.[language];
      return typeof filename === "string" && filename
        ? [
            {
              href: `/api/${bilingual}/runs/${id}/export/${language}`,
              label: documentLabel(filename, language),
              recentLabel: `Скачать ${language.toUpperCase()}`,
            },
          ]
        : [];
    });
  const gmroi = gmroiRoutes[job.module as keyof typeof gmroiRoutes];
  if (gmroi)
    return (["xlsx", "docx"] as const).flatMap((format) => {
      const filename = job.result?.reports?.[format];
      if (typeof filename !== "string" || !filename) return [];
      const label = documentLabel(filename);
      return [
        {
          href: `/api/stock-kpi/${gmroi}/runs/${id}/export/${format}`,
          label,
          recentLabel: label,
        },
      ];
    });
  const route =
    job.module === "shipment_schedule" ? "shipment-schedule" : job.module;
  return job.output_name
    ? [
        {
          href: `/api/${route}/runs/${id}/export`,
          label: documentLabel(job.output_name),
          recentLabel: "Скачать",
          recentAriaLabel: `Скачать: ${displayMessage(job.title)}`,
        },
      ]
    : [];
}

export function Operations({ limit, journal }: { limit?: number; journal?: ReturnType<typeof useJournal<Job>> }) {
  const [page, setPage] = useState(1);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const actionWidth = jobs.some(
    (job) =>
      job.module in bilingualRoutes &&
      job.status === "completed" &&
      job.result?.reports?.ru &&
      job.result?.reports?.en,
  )
    ? 304
    : jobs.some((job) => job.module in gmroiRoutes)
      ? 304
      : 200;
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const items = limit
          ? (await api<{ items: Job[] }>(`/api/history?limit=${limit}`)).items
          : await allRows<Job>("/api/history", 500);
        if (!active) return;
        setJobs(
          [...items].sort(
            (a, b) => Date.parse(b.created_at) - Date.parse(a.created_at),
          ),
        );
        setError("");
        if (items.some(isRunning)) timer = setTimeout(load, 2500);
      } catch (err) {
        if (active) setError((err as Error).message);
      } finally {
        if (active) setLoading(false);
      }
    }
    void load();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [limit]);
  return (
    <>
      {error && (
        <Alert
          type="error"
          showIcon
          title="История недоступна"
          description={error}
        />
      )}
      <Table<Job>
        dataSource={jobs}
        loading={loading}
        size="small"
        rowKey="id"
        scroll={{ x: 400 + actionWidth }}
        pagination={limit ? false : { pageSize: 25, current: page, onChange: setPage, showSizeChanger: false }}
        locale={{
          emptyText: error ? (
            "Не удалось загрузить операции"
          ) : (
            <Empty
              description={loading ? "Загрузка операций" : "Операций пока нет"}
            >
              {limit && !loading && (
                <Button
                  href="#available-tools"
                  onClick={(e) => {
                    e.preventDefault();
                    document.getElementById("available-tools")?.focus();
                  }}
                >
                  К инструментам
                </Button>
              )}
            </Empty>
          ),
        }}
        columns={[
          {
            title: "Дата",
            dataIndex: "created_at",
            width: 160,
            render: (value) =>
              new Date(value).toLocaleString("ru-RU", {
                dateStyle: "short", timeZone: "Europe/Moscow",
                timeStyle: "short",
              }),
          },
          {
            title: "Модуль",
            dataIndex: "module",
            render: (value) =>
              value === "delivery_gmroi"
                ? "GMROI поставок и партий"
                : value === "product_matching"
                  ? matchingTitle
                  : (modules.find((module) => module.id === value)?.title ?? value),
          },
          {
            title: "Статус",
            dataIndex: "status",
            width: 120,
            render: (value) => <Status value={value} />,
          },
          {
            title: "Действия",
            width: actionWidth,
            render: (_, job) => {
              const module = modules.find((module) => module.id === job.module);
              return (
                <div className="operation-actions">
                  {job.module === "product_matching" && (
                    <Button size="small" href={`#${matchingRoute}`}>
                      Открыть
                    </Button>
                  )}
                  {module && (
                    <Button
                      size="small"
                      href={moduleHref(module, job.id)}
                      aria-label={`Открыть: ${displayMessage(job.title)}`}
                    >
                      Открыть
                    </Button>
                  )}
                  {downloads(job).map(
                    ({ href, label, recentLabel, recentAriaLabel }) => (
                      <Button
                        key={href}
                        size="small"
                        href={href}
                        aria-label={limit ? recentAriaLabel : undefined}
                        icon={<DownloadOutlined aria-hidden="true" />}
                      >
                        {limit ? recentLabel : label}
                      </Button>
                    ),
                  )}
                </div>
              );
            },
          },
          ...(journal ? [journal.column(jobs.slice((page - 1) * 25, page * 25))] : []),
        ]}
      />
    </>
  );
}
