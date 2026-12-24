import { Radio, Table } from "antd";
import { format } from "../api";
import { displaySeparators } from "../app/displayText";

type Reference = {
  file: string;
  sheet: string;
  coordinates?: string;
  po?: string;
  invoice?: string;
  invoice_date?: string;
  article?: string;
  model?: string;
  quantity?: number | null;
};

type Candidate = {
  target: Reference;
  basis: "invoice_sku" | "model_packing" | "model" | "order";
};

type Comparison = {
  conflict: boolean;
  invoice_position: number;
  primary: Reference;
  supporting: Reference[];
  candidates: Record<string, Candidate>;
};

export type Prompt = {
  id: string;
  title: string;
  options: Record<string, string>;
  evidence: string[];
  multiple: boolean;
  comparison?: Comparison;
};

export type Issue = {
  code: string;
  label: string;
  source: string;
  details: string;
  display?: {
    comparison?: Comparison;
    sources?: Reference[];
    quantities?: [number, number];
    line_currencies?: string[];
    footer_currencies?: string[];
  };
};

const units = (quantity?: number | null) =>
  quantity == null
    ? "Количество не указано"
    : format(quantity, "quantity") + " шт.";

function invoiceContext(comparison: Comparison) {
  return comparison.invoice_position === 2
    ? "Во втором инвойсе"
    : "В инвойсе «" + comparison.primary.file + "»";
}

function candidateArticle(candidate: Candidate) {
  return (
    candidate.target.article || candidate.target.model || "позиция без артикула"
  );
}

function sourceList(sources: Reference[]) {
  const files = new Map<string, Set<string>>();
  for (const { file, sheet } of sources) {
    const sheets = files.get(file) ?? new Set<string>();
    if (sheet) sheets.add(sheet);
    files.set(file, sheets);
  }
  return [...files]
    .map(([file, sheets]) =>
      [file, [...sheets].join(" и ")].filter(Boolean).join(" - "),
    )
    .join("; ");
}

function SourceCard({
  heading,
  source,
  note,
}: {
  heading: string;
  source: Reference;
  note?: string;
}) {
  return (
    <section className="order-invoice-source-card">
      <h4>{heading}</h4>
      <dl>
        <div>
          <dt>Файл</dt>
          <dd>{source.file}</dd>
        </div>
        <div>
          <dt>Лист</dt>
          <dd>{source.sheet}</dd>
        </div>
        {source.article && (
          <div>
            <dt>Артикул</dt>
            <dd>{source.article}</dd>
          </div>
        )}
        {source.model && (
          <div>
            <dt>Модель</dt>
            <dd>{source.model}</dd>
          </div>
        )}
        <div>
          <dt>Количество</dt>
          <dd>{units(source.quantity)}</dd>
        </div>
      </dl>
      {note && <p>{note}</p>}
    </section>
  );
}

const explanations: Record<Candidate["basis"], string> = {
  invoice_sku: "Использовать артикул из основного инвойса.",
  model_packing: "Использовать соответствие по модели и упаковочному листу.",
  model: "Использовать артикул из заказа, найденный по коду модели.",
  order: "Использовать выбранную товарную позицию заказа.",
};

export function MatchQuestion({
  prompt,
  value,
  disabled,
  onChange,
}: {
  prompt: Prompt;
  value?: string | string[];
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const comparison = prompt.comparison!;
  const { primary, supporting, candidates, conflict } = comparison;
  const reliesOnPacking = Object.values(candidates).some(
    ({ basis }) => basis === "model_packing",
  );
  const reliesOnModel = Object.values(candidates).some(
    ({ basis }) => basis === "model",
  );
  const knownQuantity = primary.quantity != null;
  const subject = knownQuantity ? units(primary.quantity) : "партию";
  const question =
    Object.keys(candidates).length > 0
      ? "Уточните, к какому артикулу отнести " +
        subject +
        (knownQuantity ? "" : ".")
      : "Отложите партию для проверки у поставщика.";
  return (
    <>
      <p>
        {invoiceContext(comparison)}{" "}
        {conflict
          ? reliesOnPacking
            ? "обнаружено противоречие: артикул товара не совпадает с артикулом, определенным по модели и упаковочному листу."
            : "обнаружено противоречие между данными инвойса и позициями заказа."
          : "для одной партии найдено несколько возможных позиций заказа."}
      </p>
      <p>
        <strong>{question}</strong>
      </p>
      <div className="order-invoice-source-comparison">
        <SourceCard heading="Данные основного инвойса" source={primary} />
        {supporting.map((source, index) => (
          <SourceCard
            key={index}
            heading="Данные модели и упаковочного листа"
            source={source}
          />
        ))}
      </div>
      {reliesOnPacking && (
        <p>
          Модель товара и упаковочный лист соответствуют другому артикулу из
          заказа.
        </p>
      )}
      {reliesOnModel && (
        <p>
          Артикул в варианте по модели получен из соответствующей позиции
          заказа.
        </p>
      )}
      <Radio.Group
        className="order-invoice-options"
        disabled={disabled}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        {Object.entries(prompt.options).map(([key, fallback]) => {
          const candidate = candidates[key];
          const label = candidate
            ? "Отнести " +
              subject +
              " к артикулу " +
              candidateArticle(candidate)
            : key === "defer"
              ? "Отложить партию на проверку"
              : displaySeparators(fallback);
          const note = candidate
            ? explanations[candidate.basis]
            : key === "defer"
              ? "Не распределять " +
                subject +
                " между артикулами до уточнения у поставщика."
              : "";
          const repeated =
            candidate &&
            Object.values(candidates).filter(
              (other) =>
                candidateArticle(other) === candidateArticle(candidate),
            ).length > 1;
          return (
            <div className="order-invoice-choice" key={key}>
              <Radio value={key}>
                <span>{label}</span>
                {repeated && (
                  <span className="order-invoice-choice-note">
                    {[
                      sourceList([candidate.target]),
                      candidate.target.coordinates,
                    ]
                      .filter(Boolean)
                      .join(" - ")}
                  </span>
                )}
                <span className="order-invoice-choice-note">{note}</span>
              </Radio>
            </div>
          );
        })}
      </Radio.Group>
    </>
  );
}

function issueCopy(issue: Issue) {
  const display = issue.display;
  const comparison = display?.comparison;
  const sources = comparison
    ? [comparison.primary, ...comparison.supporting]
    : (display?.sources ?? []);
  const source = sourceList(sources) || issue.source;
  if (comparison) {
    const { primary, supporting, candidates } = comparison;
    const packingArticles = [
      ...new Set(supporting.map(({ article }) => article).filter(Boolean)),
    ].join(", ");
    const orderArticles = [
      ...new Set(Object.values(candidates).map(candidateArticle)),
    ].join(", ");
    const modelArticles = [
      ...new Set(
        Object.values(candidates)
          .filter(({ basis }) => basis === "model")
          .map(candidateArticle),
      ),
    ].join(", ");
    return {
      source,
      label:
        invoiceContext(comparison) +
        (comparison.conflict
          ? " обнаружены разные артикулы для одной товарной партии."
          : " одной партии соответствуют несколько позиций заказа."),
      details: [
        primary.article &&
          "Основной инвойс указывает " +
            primary.article +
            (packingArticles
              ? ", а модель товара и упаковочный лист соответствуют " +
                packingArticles +
                "."
              : "."),
        modelArticles &&
          "По коду модели в заказе найдены артикулы: " + modelArticles + ".",
        !packingArticles &&
          !modelArticles &&
          orderArticles &&
          "Возможные позиции заказа: " + orderArticles + ".",
        primary.quantity == null
          ? "Количество не указано."
          : "Количество: " + units(primary.quantity),
      ]
        .filter(Boolean)
        .join(" "),
    };
  }
  if (display?.quantities) {
    return {
      source,
      label:
        "Количество товара на вспомогательном листе отличается от основного инвойса.",
      details:
        "Основной инвойс: " +
        units(display.quantities[0]) +
        " - вспомогательный лист: " +
        units(display.quantities[1]) +
        " Для сверки использовано количество основного инвойса.",
    };
  }
  if (issue.code === "po_missing")
    return {
      source,
      label: "В заказе отсутствует номер заказа.",
      details: "Позиции сопоставлены по доступным товарным идентификаторам.",
    };
  if (issue.code === "currency_labels" && display)
    return {
      source,
      label:
        "Валюта в итоговой подписи не совпадает с валютой товарной строки.",
      details:
        "В итоговой подписи: " +
        display.footer_currencies?.join(", ") +
        " - в товарных строках: " +
        display.line_currencies?.join(", ") +
        ". Использована валюта товарных строк.",
    };
  if (issue.code === "deferred" && display)
    return {
      source,
      label: "Партия отложена на проверку.",
      details:
        units(sources[0]?.quantity) + " оставлено без привязки к заказу.",
    };
  if (issue.code === "selected" && sources.length >= 2)
    return {
      source,
      label: "Сохранено решение пользователя.",
      details:
        "Партия отнесена к позиции " +
        (sources[1].article || sources[1].model || sources[1].coordinates) +
        ".",
    };
  return { source, label: displaySeparators(issue.label), details: displaySeparators(issue.details) };
}

export function WarningsTable({ issues }: { issues: Issue[] }) {
  return (
    <Table
      className="order-invoice-warning-table"
      size="small"
      tableLayout="fixed"
      rowKey="id"
      dataSource={issues.map((issue, id) => ({ ...issueCopy(issue), id }))}
      pagination={{ defaultPageSize: 10 }}
      columns={[
        { title: "Проверка", dataIndex: "label", width: "30%" },
        {
          title: "Источник",
          dataIndex: "source",
          width: "25%",
          render: (source: string) => (
            <>
              <span className="order-invoice-warning-label" aria-hidden="true">
                Источник
              </span>
              <span>{source}</span>
            </>
          ),
        },
        {
          title: "Подробности",
          dataIndex: "details",
          render: (details: string) => (
            <>
              <span className="order-invoice-warning-label" aria-hidden="true">
                Подробности
              </span>
              <span>{details}</span>
            </>
          ),
        },
      ]}
    />
  );
}
