import { createElement, createRef } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { watchlistImportReportSchema, watchlistOrgSchema } from "../domain/models";
import { ImportReport, UploadPanel } from "../pages/WatchlistPage";
import { WatchlistTable } from "./WatchlistTable";

describe("watchlist page parts", () => {
  it("renders organisations with vacancies, signals and cards", () => {
    const items = [
      watchlistOrgSchema.parse({
        inn: "0000001011", name: "АО «Тестовый станкозавод»", section: "Тестовый раздел", listNo: "1", activeVacancies: 12,
        signals: [{ id: 1, type: "vacancy_mass_hiring", typeTitle: "Массовый найм", title: "Массовый найм: тест", municipality: "Ревда" }],
        events90d: 2, cards: [{ id: "INV-0254", company: "Тест", status: "approved", match: "inn" },
          { id: "INV-0300", company: "Тест", status: "new", match: "name" }],
        lastEventDate: "2026-12-01",
      }),
      watchlistOrgSchema.parse({ inn: "0000001029", name: "ООО «Пример-Энерго»" }),
    ];
    const html = renderToStaticMarkup(createElement(MemoryRouter, null, createElement(WatchlistTable, { items, eventDays: 90 })));
    expect(html).toContain("АО «Тестовый станкозавод»");
    expect(html).toContain("№ 1 в перечне");
    expect(html).toContain(">12<");
    expect(html).toContain("Массовый найм");
    expect(html).toContain('href="/queue?case=INV-0254"');
    expect(html).toContain("по названию, проверьте ИНН");
    expect(html).toContain("Других событий за 90 дн.: 2");
    expect(html.match(/<tr>/g)).toHaveLength(3);
  });
  it("reports rejected lines by number and reason", () => {
    const result = watchlistImportReportSchema.parse({
      rowsTotal: 250, rowsAccepted: 247, rowsRejected: 3, previous: 240, sections: 16, delimiter: "comma",
      rejected: [{ line: 7, reason: "не сходится контрольная сумма ИНН" }, { line: 9, reason: "нет ИНН" }],
      importedAt: "2026-12-08T10:00:00+00:00",
    });
    const html = renderToStaticMarkup(createElement(ImportReport, { result, encoding: "windows-1251" }));
    expect(html).toContain("Принято 247 организаций из 250 строк, отклонено строк: 3");
    expect(html).toContain("Строка 7");
    expect(html).toContain("…и ещё 1");
    expect(html).toContain("разделитель «,»");
    const twoInns = watchlistImportReportSchema.parse({ ...result, organisations: 240 });
    expect(renderToStaticMarkup(createElement(ImportReport, { result: twoInns, encoding: "utf-8" }))).toContain(
      "Принято 240 организаций (ИНН: 247) из 250 строк",
    );
  });
  it("keeps upload and clearing when the overview fails to load", () => {
    const props = {
      busy: false, uploading: false, confirmClear: false, report: null, fileInput: createRef<HTMLInputElement>(),
      confirmButton: createRef<HTMLButtonElement>(), onFile: () => {}, onAskClear: () => {}, onClear: () => {}, onCancelClear: () => {},
    };
    const broken = renderToStaticMarkup(createElement(UploadPanel, { ...props, canClear: true }));
    expect(broken).toContain("Выбрать CSV");
    expect(broken).toContain("Очистить перечень");
    expect(renderToStaticMarkup(createElement(UploadPanel, { ...props, canClear: false }))).not.toContain("Очистить перечень");
  });
});
