import { useEffect, useState } from "react";
import { Alert, Button, Empty, Table } from "antd";
import { DownloadOutlined } from "@ant-design/icons";
import { allRows, api, isRunning, type Job } from "../api";
import { modules, moduleHref } from "../config/modules";
import { Status } from "../app/Status";

const bilingualRoutes = {
  shipment_documents: "shipment-documents",
  order_invoice_reconciliation: "order-invoice-reconciliation",
};

export function Operations({ limit }: { limit?: number }) {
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
        pagination={limit ? false : { pageSize: 25 }}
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
                dateStyle: "short",
                timeStyle: "short",
              }),
          },
          {
            title: "Модуль",
            dataIndex: "module",
            render: (value) =>
              modules.find((module) => module.id === value)?.title ?? value,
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
              const bilingual =
                bilingualRoutes[job.module as keyof typeof bilingualRoutes];
              return (
                <div className="operation-actions">
                  {module && (
                    <Button
                      size="small"
                      href={moduleHref(module, job.id)}
                      aria-label={`Открыть: ${job.title}`}
                    >
                      Открыть
                    </Button>
                  )}
                  {job.status === "completed" &&
                    bilingual &&
                    (["ru", "en"] as const).map(
                      (language) =>
                        job.result?.reports?.[language] && (
                          <Button
                            key={language}
                            size="small"
                            icon={<DownloadOutlined aria-hidden="true" />}
                            href={`/api/${bilingual}/runs/${encodeURIComponent(job.id)}/export/${language}`}
                          >
                            Скачать {language.toUpperCase()}
                          </Button>
                        ),
                    )}
                  {job.status === "completed" &&
                    !bilingual &&
                    job.output_name && (
                      <Button
                        size="small"
                        href={`/api/${job.module}/runs/${encodeURIComponent(job.id)}/export`}
                        aria-label={`Скачать: ${job.title}`}
                        icon={<DownloadOutlined />}
                      >
                        Скачать
                      </Button>
                    )}
                </div>
              );
            },
          },
        ]}
      />
    </>
  );
}
