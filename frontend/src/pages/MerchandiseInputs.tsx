import { useEffect, useState, type ReactNode } from "react";
import { Alert, Button, Space, Upload, type UploadFile } from "antd";
import { DownloadOutlined } from "@ant-design/icons";
import { VedFilePicker, VedUploadPanel } from "../app/VedUploadPanel";
import { OperationStatusBar } from "../app/OperationStatusBar";
import { api, format, type Job } from "../api";
import { salesText } from "../app/salesText";

const base = "/api/merchandise";
const inputs = [
  "Актуальный анализ продаж",
  "Поартикульный план",
  "План аутлетов и маркетплейсов",
  "Категорийный план",
];
const references = [
  ["report", "Эталон отчёта", ".xlsx"],
  ["rules", "Правила управления ассортиментом", ".docx"],
  ["category_history", "История по группам и видам", ".xlsx"],
  ["article_history", "История по артикулам", ".xlsx"],
  ["final_history", "Итоговый исторический анализ", ".xlsx"],
];
type ReferenceSet = {
  version: string | null;
  error?: string;
  files: Record<string, { name: string; updated_at: string }>;
};

export function MerchandiseInputs({
  job,
  disabled,
  overrides,
  clarification,
  onCreated,
  loadingJob,
  operationError,
}: {
  job: Job | null;
  disabled: boolean;
  overrides: Record<string, string>;
  clarification: ReactNode;
  onCreated: (id: string) => void;
  loadingJob?: boolean;
  operationError?: string;
}) {
  const [selected, setSelected] = useState<(UploadFile | undefined)[]>([]);
  const [reference, setReference] = useState<ReferenceSet>();
  const [pending, setPending] = useState("");
  const busy = pending !== "";
  const [error, setError] = useState("");
  const [runError, setRunError] = useState("");
  useEffect(() => {
    let active = true;
    api<ReferenceSet>(base + "/references")
      .then((data) => {
        if (active) setReference(data);
      })
      .catch((err: Error) => {
        if (active) {
          setReference({ version: null, files: {} });
          setError(err.message);
        }
      });
    return () => {
      active = false;
    };
  }, []);

  async function saveReference(file: File, role: string) {
    setPending(role);
    setError("");
    try {
      const body = new FormData();
      body.append("file", file);
      setReference(
        await api<ReferenceSet>(base + "/references/" + role, {
          method: "PUT",
          body,
        }),
      );
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setPending("");
    }
  }

  async function start() {
    setPending("run");
    setRunError("");
    try {
      const body = new FormData();
      for (const file of selected) {
        if (file?.originFileObj) body.append("files", file.originFileObj);
      }
      body.append("options", JSON.stringify(overrides));
      const result = await api<{ id: string }>(base + "/runs", {
        method: "POST",
        body,
      });
      setSelected([]);
      onCreated(result.id);
    } catch (err) {
      setRunError((err as Error).message);
    } finally {
      setPending("");
    }
  }

  const ready = inputs.every((_, index) => !!selected[index]?.originFileObj);
  const referencesReady = references.every(
    ([role]) => reference?.files?.[role],
  );
  const exportHref =
    job?.status === "completed" && job.output_name
      ? base + "/runs/" + job.id + "/export"
      : undefined;
  return (
    <>
      <VedUploadPanel
        className="merchandise-upload"
        description="Сохраните справочники один раз. Для каждого анализа выберите четыре актуальных файла Excel."
        downloadActions={
          <div className="merchandise-upload-actions">
            <Button
              type="primary"
              disabled={disabled || busy || !referencesReady || !ready}
              loading={pending === "run"}
              onClick={() => void start()}
            >
              Запустить анализ
            </Button>
            <Button
              type="primary"
              href={exportHref}
              disabled={!exportHref}
              icon={<DownloadOutlined aria-hidden="true" />}
            >
              Скачать Excel
            </Button>
          </div>
        }
        additional={
          <>
            {clarification}
            <section
              className="merchandise-references"
              aria-label="Справочная информация"
            >
              <Space wrap>
                <strong>Справочная информация</strong>
                <span>
                  {referencesReady
                    ? "Справочники сохранены"
                    : reference
                      ? Object.keys(reference.files || {}).length
                        ? `Сохранено ${Object.keys(reference.files).length} из ${references.length}`
                        : "Не загружены"
                      : "Загрузка"}
                </span>
              </Space>
              <ul>
                {references.map(([role, label, extension]) => {
                  const item = reference?.files?.[role];
                  return (
                    <li key={role}>
                      <span>
                        {label} - {item ? "Сохранён" : "Не загружен"}
                        {item && (
                          <small title={item.name}>
                            {item.name} - {format(item.updated_at.slice(0, 10))}
                          </small>
                        )}
                      </span>
                      <Upload
                        accept={extension}
                        showUploadList={false}
                        disabled={!reference || busy}
                        beforeUpload={(file) => {
                          void saveReference(file, role);
                          return false;
                        }}
                      >
                        <Button
                          size="small"
                          disabled={!reference || busy}
                          loading={pending === role}
                          aria-label={
                            (item ? "Заменить " : "Загрузить ") + label
                          }
                        >
                          {item ? "Заменить" : "Загрузить"}
                        </Button>
                      </Upload>
                    </li>
                  );
                })}
              </ul>
            </section>
            {(error || reference?.error) && (
              <Alert
                type="error"
                showIcon
                title={salesText(error || reference?.error || "")}
              />
            )}
          </>
        }
      >
        {inputs.map((label, index) => (
          <VedFilePicker
            key={label}
            label={label}
            placeholder="Файл не выбран"
            name={selected[index]?.name}
            disabled={disabled || busy}
            onRemove={() =>
              setSelected((current) =>
                inputs.map((_, i) => (i === index ? undefined : current[i])),
              )
            }
            upload={{
              beforeUpload: () => false,
              fileList: selected[index] ? [selected[index]!] : [],
              onChange: ({ fileList }) =>
                setSelected((current) =>
                  inputs.map((_, i) =>
                    i === index ? fileList[0] : current[i],
                  ),
                ),
            }}
          />
        ))}
      </VedUploadPanel>
      <OperationStatusBar
        job={job && { ...job, message: salesText(job.message) }}
        error={salesText(
          runError || operationError || job?.error?.message || "",
        )}
        submitting={pending === "run"}
        loading={loadingJob}
      />
    </>
  );
}
