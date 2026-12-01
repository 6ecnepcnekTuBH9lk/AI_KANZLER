import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { format, type DataRow } from "../api";

export default function SalesChart({
  rows,
  plan = false,
}: {
  rows: DataRow[];
  plan?: boolean;
}) {
  const percent = (value: number) => format(value, "st");
  return (
    <div className="chart">
      <ResponsiveContainer width="100%" height={plan ? 230 : 200}>
        <LineChart data={rows}>
          <CartesianGrid strokeDasharray="3 3" />
          <XAxis
            dataKey={plan ? "week_end" : "week_start"}
            tickFormatter={(value) => format(value)}
          />
          <YAxis tickFormatter={plan ? percent : undefined} />
          <Tooltip
            formatter={plan ? (value) => format(value, "st") : undefined}
          />
          <Line
            dataKey={plan ? "pct" : "quantity"}
            name={plan ? "План" : "Продажи, ед."}
            stroke={plan ? "var(--kanzler-ink)" : "var(--kanzler-focus)"}
            dot={false}
            connectNulls={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
