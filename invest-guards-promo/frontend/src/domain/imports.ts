// External data import: pure helpers for the block on the sources page.
import type {
  DataSource,
  ImportBatch,
  ImportRow,
  ImportRowStatus,
  ImportStatus,
  ImportTemplate,
} from "./models";

export const importStatusLabels: Record<ImportStatus, string> = {
  validated: "Ждёт подтверждения",
  confirmed: "Загружен",
  cancelled: "Отменён",
  failed: "Не принят",
};
export const importStatusBadge: Record<ImportStatus, string> = {
  validated: "status-review",
  confirmed: "status-approved",
  cancelled: "status-exported",
  failed: "status-rejected",
};
export const rowStatusLabels: Record<ImportRowStatus, string> = {
  valid: "К загрузке",
  error: "Ошибка",
  duplicate: "Дубль",
};
export const rowStatusBadge: Record<ImportRowStatus, string> = {
  valid: "status-approved",
  error: "status-rejected",
  duplicate: "status-exported",
};
export const rowFilters = [
  { id: "all", label: "Все строки" },
  { id: "errors", label: "Ошибки" },
  { id: "valid", label: "К загрузке" },
  { id: "duplicates", label: "Дубли" },
  { id: "warnings", label: "С предупреждениями" },
] as const;
export type RowFilter = (typeof rowFilters)[number]["id"];

export function plural(count: number, forms: [string, string, string]) {
  const mod100 = count % 100;
  const mod10 = count % 10;
  const word = mod100 >= 11 && mod100 <= 14 ? forms[2] : mod10 === 1 ? forms[0] : mod10 >= 2 && mod10 <= 4 ? forms[1] : forms[2];
  return `${count} ${word}`;
}

export const rowCount = (count: number) => plural(count, ["строка", "строки", "строк"]);

/** Sources that take CSV uploads, in the order of their first template (electricity, gas, water…), then by name. */
export function importSources(sources: DataSource[], templates: ImportTemplate[] = []) {
  const position = (id: string) => {
    const index = templates.findIndex((template) => template.sources.some((source) => source.id === id));
    return index < 0 ? templates.length : index;
  };
  return sources
    .filter((source) => source.kind === "import" || source.acceptsFiles)
    .sort((a, b) => position(a.id) - position(b.id) || a.name.localeCompare(b.name, "ru"));
}

/** Templates a source accepts, in the order of the template list. */
export function templatesForSource(templates: ImportTemplate[], sourceId: string) {
  return templates.filter((template) => template.sources.some((source) => source.id === sourceId));
}

export function formatSize(bytes: number) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toLocaleString("ru", { maximumFractionDigits: 1 })} МБ`;
  return `${Math.max(1, Math.ceil(bytes / 1024))} КБ`;
}

export function canConfirm(batch: ImportBatch) {
  return batch.status === "validated" && batch.validRows > 0;
}

/** One line about what happened to the batch. */
export function batchResult(batch: ImportBatch) {
  switch (batch.status) {
    case "confirmed":
      return (
        `Загружено: новых ${batch.inserted}, обновлено ${batch.updated}` +
        (batch.unchanged ? `, без изменений ${batch.unchanged}` : "")
      );
    case "validated":
      if (!batch.validRows) return "Загружать нечего: все строки с ошибками или уже загружены";
      return (
        `К загрузке ${rowCount(batch.validRows)}` +
        (batch.updateRows ? `, из них обновят прежние события: ${batch.updateRows}` : "")
      );
    case "cancelled":
      return "Отменён, строки удалены";
    default:
      return batch.error ?? "Файл не принят";
  }
}

/** Column groups of a type rule as titles: [["inn", "ogrn"]] → "ИНН или ОГРН". */
export function requirementText(template: ImportTemplate, groups: string[][]) {
  const titles = Object.fromEntries(template.columns.map((column) => [column.name, column.title]));
  return groups.map((group) => group.map((name) => titles[name] ?? name).join(" или ")).join("; ");
}

/** Short facts of a staged row for the preview: type title, company, identifiers, place, date and value. */
export function rowFacts(row: ImportRow, typeTitles: Record<string, string>) {
  const data = row.data;
  // Nothing is kept of a private person's application but the row number and the reason.
  if (row.status === "error" && !Object.keys(data).length) {
    return { type: "Данные строки не сохраняются", company: "—", ids: "", place: "", date: "", value: "", status: "" };
  }
  if (data.number !== undefined || data.developer !== undefined) return registerFacts(data);
  const date = data.event_date || data.application_date || "";
  const value = data.requested_value ? `${data.requested_value} ${data.value_unit ?? ""}`.trim() : "";
  const type = data.event_type ? (typeTitles[data.event_type] ?? data.event_type) : "Тип не указан";
  return {
    type,
    company: data.company_name || "Компания не указана",
    ids: [data.inn && `ИНН ${data.inn}`, data.ogrn && `ОГРН ${data.ogrn}`].filter(Boolean).join(" · "),
    place: [data.municipality, data.cadastral_number].filter(Boolean).join(" · "),
    date,
    value,
    status: data.status ?? "",
  };
}

const REGISTER_PEOPLE: Record<string, string> = {
  "[индивидуальный предприниматель]": "ИП: имя и реквизиты не сохраняются",
  "[физическое лицо]": "Физлицо: данные не сохраняются",
};

/** A row of the expertise register export (ЕГРЗ): result, developer, conclusion number, object and date. */
function registerFacts(data: Record<string, string>) {
  const developer = data.developer ?? data.preparer ?? "";
  return {
    type: data.result || "Результат не указан",
    company: REGISTER_PEOPLE[developer] ?? (developer || "Застройщик не указан"),
    ids: data.number ? `№ ${data.number}` : "",
    place: (data.object ?? "").split(/,?\s*Почтовый адрес:/i)[0].trim(),
    date: data.issued_on ?? "",
    value: "",
    status: data.expertise_form ?? "",
  };
}
