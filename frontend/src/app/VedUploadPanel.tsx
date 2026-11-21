import type { ReactNode } from "react";
import { Button, Card, Tooltip, Upload, type UploadProps } from "antd";
import {
  CloseOutlined,
  DownloadOutlined,
  PaperClipOutlined,
  UploadOutlined,
} from "@ant-design/icons";

export function VedFilePicker({
  label,
  placeholder,
  name,
  disabled,
  onRemove,
  upload,
  actions,
}: {
  label: string;
  placeholder: string;
  name?: string;
  disabled: boolean;
  onRemove: () => void;
  upload: Pick<UploadProps, "beforeUpload" | "fileList" | "onChange">;
  actions?: ReactNode;
}) {
  return (
    <div className="ved-file-picker">
      <Upload
        {...upload}
        accept=".xlsx"
        maxCount={1}
        disabled={disabled}
        showUploadList={false}
      >
        <Button
          disabled={disabled}
          icon={<UploadOutlined aria-hidden="true" />}
        >
          {label}
        </Button>
      </Upload>
      <div className="ved-file-field">
        <PaperClipOutlined aria-hidden="true" />
        {name ? (
          <Tooltip title={name} trigger={["hover", "focus", "click"]}>
            <span className="ved-file-name" tabIndex={0}>
              {name}
            </span>
          </Tooltip>
        ) : (
          <span className="ved-file-name">{placeholder}</span>
        )}
        {name && (
          <Button
            type="text"
            size="small"
            icon={<CloseOutlined aria-hidden="true" />}
            aria-label={`Убрать файл «${name}»`}
            disabled={disabled}
            onClick={onRemove}
          />
        )}
      </div>
      {actions}
    </div>
  );
}

export function VedUploadPanel({
  description,
  downloadHref,
  downloadActions,
  children,
  additional,
  className,
}: {
  description: string;
  downloadHref?: string;
  downloadActions?: ReactNode;
  children: ReactNode;
  additional?: ReactNode;
  className?: string;
}) {
  return (
    <Card
      title="Исходные файлы"
      className={className ? `ved-upload-card ${className}` : "ved-upload-card"}
    >
      <p className="muted ved-upload-description">{description}</p>
      <div className="ved-toolbar" role="group" aria-label="Действия с файлами">
        <div className="ved-toolbar-main">{children}</div>
        <div className="ved-toolbar-download">
          {downloadActions ?? (
            <Button
              type="primary"
              href={downloadHref}
              disabled={!downloadHref}
              icon={<DownloadOutlined aria-hidden="true" />}
            >
              Скачать Excel
            </Button>
          )}
        </div>
      </div>
      {additional}
    </Card>
  );
}
