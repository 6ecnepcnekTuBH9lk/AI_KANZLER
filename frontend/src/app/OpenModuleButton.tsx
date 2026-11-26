import { ArrowRightOutlined } from "@ant-design/icons";
import { Button } from "antd";

export function OpenModuleButton({
  href,
  label,
}: {
  href: string;
  label?: string;
}) {
  return (
    <Button type="primary" href={href} aria-label={label}>
      Открыть <ArrowRightOutlined aria-hidden="true" />
    </Button>
  );
}
