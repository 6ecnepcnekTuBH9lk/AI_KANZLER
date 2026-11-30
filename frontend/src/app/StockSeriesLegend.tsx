import { Checkbox } from "antd";

export function StockSeriesLegend({
  groups,
  colors,
  hidden,
  setHidden,
}: {
  groups: string[];
  colors: readonly string[];
  hidden: string[];
  setHidden: (action: (previous: string[]) => string[]) => void;
}) {
  return (
    <div className="tim-legend" role="group" aria-label="Линии графика">
      {groups.map((name, i) => (
        <Checkbox
          key={name}
          checked={!hidden.includes(name)}
          onChange={(event) =>
            setHidden((previous) =>
              event.target.checked
                ? previous.filter((value) => value !== name)
                : [...previous, name],
            )
          }
        >
          <span className="tim-legend-label">
            <span>{name}</span>
            <span className="tim-legend-key" aria-hidden="true">
              <span>-</span>
              <span
                className="tim-legend-swatch"
                style={{ backgroundColor: colors[i] }}
              />
            </span>
          </span>
        </Checkbox>
      ))}
    </div>
  );
}
