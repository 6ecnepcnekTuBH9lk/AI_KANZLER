import { Button, Popover, Upload } from "antd";
import { CloseOutlined, DownOutlined, UploadOutlined } from "@ant-design/icons";
import { useState } from "react";

export const fileLimit = 12;

export function OrderInvoiceFilePicker({
  group,
  files,
  busy,
  edit,
  onLimit,
}: {
  group: "orders" | "invoices";
  files: File[];
  busy: boolean;
  edit: (update: (files: File[]) => File[]) => void;
  onLimit: () => void;
}) {
  const [open, setOpen] = useState(false);
  const orders = group === "orders";
  const label = orders ? "Выбрать заказы поставщика" : "Выбрать инвойсы";
  const listLabel = orders ? "Список заказов поставщика" : "Список инвойсов";
  return (
    <div className="order-invoice-file-picker">
      <Upload
        accept=".xlsx"
        multiple
        showUploadList={false}
        disabled={busy || files.length >= fileLimit}
        beforeUpload={(file, batch) => {
          if (file === batch[0] && files.length + batch.length > fileLimit)
            onLimit();
          edit((current) =>
            current.length < fileLimit ? [...current, file] : current,
          );
          return false;
        }}
      >
        <Button
          icon={<UploadOutlined aria-hidden="true" />}
          disabled={busy || files.length >= fileLimit}
        >
          {label}
        </Button>
      </Upload>
      {files.length > 0 ? (
        <Popover
          title={listLabel}
          trigger="click"
          placement="bottomLeft"
          open={open}
          onOpenChange={setOpen}
          content={
            <ul className="order-invoice-file-list">
              {files.map((file, index) => (
                <li key={index}>
                  <span>{file.name}</span>
                  <Upload
                    accept=".xlsx"
                    showUploadList={false}
                    disabled={busy}
                    beforeUpload={(replacement) => {
                      edit((current) =>
                        current.map((item, position) =>
                          position === index ? replacement : item,
                        ),
                      );
                      return false;
                    }}
                  >
                    <Button
                      type="text"
                      size="small"
                      aria-label={"Заменить " + file.name}
                      disabled={busy}
                    >
                      Заменить
                    </Button>
                  </Upload>
                  <Button
                    type="text"
                    size="small"
                    icon={<CloseOutlined />}
                    disabled={busy}
                    aria-label={"Удалить " + file.name}
                    onClick={() => {
                      if (files.length === 1) setOpen(false);
                      edit((current) =>
                        current.filter((_, position) => position !== index),
                      );
                    }}
                  />
                </li>
              ))}
            </ul>
          }
        >
          <Button
            className="order-invoice-file-summary"
            title={files.length === 1 ? files[0].name : undefined}
            aria-expanded={open}
            aria-label={
              listLabel +
              ": " +
              (files.length === 1 ? files[0].name : files.length)
            }
            icon={<DownOutlined aria-hidden="true" />}
            iconPlacement="end"
          >
            {files.length === 1
              ? files[0].name
              : "Выбрано файлов: " + files.length}
          </Button>
        </Popover>
      ) : (
        <div className="ved-file-field muted">Файл не выбран</div>
      )}
    </div>
  );
}
