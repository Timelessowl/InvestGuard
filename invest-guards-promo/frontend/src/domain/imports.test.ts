import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ImportHistory, ImportPreview, TemplateList } from "../components/ImportPanel";
import { HttpInvestmentRepository } from "../services/repository";
import {
  batchResult,
  canConfirm,
  formatSize,
  importSources,
  requirementText,
  rowCount,
  rowFacts,
  templatesForSource,
} from "./imports";
import { importBatchDetailSchema, importBatchSchema, importTemplatesSchema, sourceSchema } from "./models";

// Synthetic organisations only: INNs with region code 00.
const template = {
  code: "rosseti",
  title: "Электроснабжение",
  organisations: "Сетевые организации",
  resource: "electricity",
  resourceTitle: "электроснабжение",
  units: ["кВт", "МВт"],
  requireExternalId: true,
  columns: [
    { name: "inn", title: "ИНН", help: "" },
    { name: "ogrn", title: "ОГРН", help: "" },
    { name: "event_date", title: "Дата события", help: "" },
  ],
  eventTypes: [
    { code: "engineering_refusal", title: "Отказ в присоединении", polarity: "negative", requires: [["inn", "ogrn"], ["event_date"]] },
    { code: "land_application", title: "Заявка на земельный участок", polarity: "positive", requires: [], units: ["га", "м²"] },
  ],
  sources: [{ id: "rosseti-ural", name: "Россети Урал" }],
  downloadUrl: "/api/imports/templates/rosseti.csv",
};
const batch = {
  id: "b1", sourceId: "rosseti-ural", sourceName: "Россети Урал", template: "rosseti", templateTitle: "Электроснабжение",
  filename: "заявки.csv", sizeBytes: 2048, sha256: "0".repeat(64), uploadedAt: "2026-12-01T10:00:00+00:00", status: "validated",
  totalRows: 4, validRows: 2, errorRows: 1, duplicateRows: 1, updateRows: 1, warningRows: 1,
};
const rows = [
  { row: 2, status: "valid", action: "insert", errors: [], warnings: [], data: { event_type: "engineering_refusal", company_name: "ООО «Тестовый завод»", inn: "0000001011", municipality: "Ревда", event_date: "01.12.2026", requested_value: "1500", value_unit: "кВт" } },
  { row: 3, status: "error", action: null, errors: ["не сходится контрольная сумма ИНН"], warnings: [], data: { event_type: "engineering_refusal", inn: "0000001012" } },
  { row: 4, status: "duplicate", action: null, errors: [], warnings: ["повторяет строку 2"], data: { event_type: "Новый тип" } },
];

describe("external data import", () => {
  it("parses templates and batches, tolerating unknown statuses", () => {
    const catalog = importTemplatesSchema.parse({ templates: [template], maxBytes: 5242880, maxRows: 20000 });
    expect(catalog.templates[0].eventTypes[0].recommends).toEqual([]);
    expect(catalog.templates[0].eventTypes[0].units).toEqual([]);
    expect(importBatchSchema.parse({ ...batch, status: "strange" }).status).toBe("failed");
    const detail = importBatchDetailSchema.parse({ ...batch, rows: [{ ...rows[0], status: "odd", action: "merge" }], rowsTotal: 3 });
    expect(detail.rows[0].status).toBe("error");
    expect(detail.rows[0].action).toBeNull();
    expect(detail.reused).toBe(false);
  });
  it("describes results and limits", () => {
    const parsed = importBatchSchema.parse(batch);
    expect(batchResult(parsed)).toBe("К загрузке 2 строки, из них обновят прежние события: 1");
    expect(canConfirm(parsed)).toBe(true);
    expect(batchResult({ ...parsed, validRows: 0 })).toContain("Загружать нечего");
    expect(canConfirm({ ...parsed, validRows: 0 })).toBe(false);
    expect(batchResult({ ...parsed, status: "confirmed", inserted: 1, updated: 1, unchanged: 0 })).toBe("Загружено: новых 1, обновлено 1");
    expect(batchResult({ ...parsed, status: "failed", error: "Незнакомые колонки: «power»" })).toBe("Незнакомые колонки: «power»");
    expect(canConfirm({ ...parsed, status: "confirmed" })).toBe(false);
    expect([rowCount(1), rowCount(3), rowCount(11), rowCount(20000)]).toEqual(["1 строка", "3 строки", "11 строк", "20000 строк"]);
    expect([formatSize(5 * 1024 * 1024), formatSize(2048), formatSize(10)]).toEqual(["5 МБ", "2 КБ", "1 КБ"]);
    const catalog = importTemplatesSchema.parse({ templates: [template], maxBytes: 1, maxRows: 1 });
    expect(requirementText(catalog.templates[0], [["inn", "ogrn"], ["event_date"]])).toBe("ИНН или ОГРН; Дата события");
    expect(templatesForSource(catalog.templates, "rosseti-ural")).toHaveLength(1);
    expect(templatesForSource(catalog.templates, "gas-supply")).toHaveLength(0);
    const source = { id: "x", name: "X", category: "", schedule: "", documents: 0, lastRun: "", status: "active", share: 0 };
    const list = [
      sourceSchema.parse({ ...source, kind: "import" }),
      sourceSchema.parse({ ...source, id: "rss" }),
      // A collected source that also takes its export as a file (ЕГРЗ).
      sourceSchema.parse({ ...source, id: "egrz", kind: "egrz", acceptsFiles: true }),
    ];
    expect(importSources(list).map((item) => item.id)).toEqual(["x", "egrz"]);
    expect(list[1].acceptsFiles).toBe(false);
    // Sources follow their first template: electricity before the universal template, then by name.
    const generic = { ...template, code: "generic", sources: [{ id: "agency", name: "Агентство" }, { id: "registers", name: "Другие" }] };
    const ordered = importTemplatesSchema.parse({ templates: [template, generic], maxBytes: 1, maxRows: 1 }).templates;
    const unordered = ["registers", "agency", "rosseti-ural"].map((id) =>
      sourceSchema.parse({ ...source, id, name: { registers: "Другие реестры", agency: "Агентство", "rosseti-ural": "Россети Урал" }[id], kind: "import" }),
    );
    expect(importSources(unordered, ordered).map((item) => item.id)).toEqual(["rosseti-ural", "agency", "registers"]);
  });
  it("shows facts of a staged row", () => {
    const detail = importBatchDetailSchema.parse({ ...batch, rows });
    const facts = rowFacts(detail.rows[0], { engineering_refusal: "Отказ в присоединении" });
    expect(facts).toMatchObject({ type: "Отказ в присоединении", ids: "ИНН 0000001011", place: "Ревда", date: "01.12.2026", value: "1500 кВт" });
    expect(rowFacts(detail.rows[2], {}).type).toBe("Новый тип");
    // A private person's application keeps only the row number and the reason.
    const person = importBatchDetailSchema.parse({ ...batch, rows: [{ row: 5, status: "error", action: null, errors: ["похоже на заявку физлица"], warnings: [], data: {} }] });
    expect(rowFacts(person.rows[0], {})).toMatchObject({ type: "Данные строки не сохраняются", company: "—", ids: "" });
  });
  it("renders the preview with counters, row notes and confirmation", () => {
    const detail = importBatchDetailSchema.parse({ ...batch, rows, rowsTotal: 5, reused: true });
    const props = {
      batch: detail, typeTitles: { engineering_refusal: "Отказ в присоединении" }, filter: "all" as const, busy: false, working: null,
      allowed: false, onAllowed: () => {}, onFilter: () => {}, onMore: () => {}, onConfirm: () => {}, onCancel: () => {}, onClose: () => {},
    };
    const html = renderToStaticMarkup(createElement(ImportPreview, props));
    expect(html).toContain("Россети Урал · Электроснабжение");
    expect(html).toContain("уже проверен и ждёт подтверждения");
    // Before confirming the analyst learns that the data reaches an external AI service.
    expect(html).toContain("GigaChat, внешний сервис");
    expect(html).toContain("в том числе во внешнем ИИ-сервисе");
    expect(html).toContain("не сходится контрольная сумма ИНН");
    expect(html).toContain("повторяет строку 2");
    expect(html).toContain("Показать ещё (2)");
    expect(html).toContain("Загрузить в события (2)");
    // Confirmation stays disabled until the analyst states the data may be used.
    expect(html).toMatch(/<button class="button button-primary" disabled="">/);
    const confirmed = renderToStaticMarkup(createElement(ImportPreview, { ...props, batch: { ...detail, status: "confirmed", inserted: 2 } }));
    expect(confirmed).not.toContain("Загрузить в события");
    expect(confirmed).toContain("Загружено: новых 2");
    const failed = renderToStaticMarkup(
      createElement(ImportPreview, { ...props, batch: { ...detail, status: "failed", error: "Колонки «Телефон» похожи на персональные данные", rows: [] } }),
    );
    expect(failed).toContain("персональные данные");
    expect(failed).not.toContain("Все строки");
  });
  it("renders templates and the latest imports", () => {
    const catalog = importTemplatesSchema.parse({ templates: [template], maxBytes: 1, maxRows: 1 });
    const templates = renderToStaticMarkup(createElement(TemplateList, { templates: catalog.templates }));
    expect(templates).toContain('href="/api/imports/templates/rosseti.csv"');
    expect(templates).toContain("препятствие");
    expect(templates).toContain("Нужно: ИНН или ОГРН; Дата события");
    expect(templates).toContain("Единицы: га, м²");
    const items = [importBatchSchema.parse({ ...batch, status: "confirmed", inserted: 2 }), importBatchSchema.parse({ ...batch, id: "b2", status: "failed", error: "Файл пустой" })];
    const history = renderToStaticMarkup(createElement(ImportHistory, { items, openId: "b2", busy: false, onOpen: () => {} }));
    expect(history).toContain("Загружено: новых 2");
    expect(history).toContain("4 строки: к загрузке 2, ошибок 1, дублей 1");
    expect(history).toContain("Файл пустой");
    expect(history).toContain("import-history-open");
    expect(renderToStaticMarkup(createElement(ImportHistory, { items: [], openId: null, busy: false, onOpen: () => {} }))).toContain("ещё не загружали");
  });
  it("sends the file as is with its source and template", async () => {
    const calls: Array<{ url: string; init: RequestInit }> = [];
    const fetcher = (async (url: string, init: RequestInit) => {
      calls.push({ url, init });
      return new Response(JSON.stringify({ ...batch, rows: [], rowsTotal: 0 }), { status: 201 });
    }) as unknown as typeof fetch;
    const api = new HttpInvestmentRepository("/api", fetcher);
    const file = new Blob(["external_id;event_type\r\n"], { type: "text/csv" });
    const result = await api.uploadImport("rosseti-ural", "rosseti", file, "заявки 1.csv");
    expect(result.id).toBe("b1");
    expect(calls[0].url).toBe("/api/imports?sourceId=rosseti-ural&template=rosseti&filename=%D0%B7%D0%B0%D1%8F%D0%B2%D0%BA%D0%B8+1.csv");
    expect(calls[0].init.method).toBe("POST");
    expect(calls[0].init.body).toBe(file);
    expect(calls[0].init.headers).toEqual({ "Content-Type": "text/csv" });
    await api.confirmImport("b1");
    expect(calls[1].url).toBe("/api/imports/b1/confirm");
    expect(calls[1].init.body).toBe(JSON.stringify({ dataAllowed: true }));
  });
});
