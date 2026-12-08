import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ConstructionHistory, ConstructionTable } from "../components/ConstructionPanel";
import { constructionQuery } from "../services/repository";
import { constructionFilters, constructionSummary, contextReason, developerText, projectFacts } from "./construction";
import { rowFacts } from "./imports";
import { constructionProjectDetailSchema, constructionProjectSchema, eventDetailSchema, importTemplateSchema, sourceSchema } from "./models";

// Synthetic objects only: organisations and INNs with region code 00.
const project = constructionProjectSchema.parse({
  id: 3,
  sourceId: "egrz",
  objectName: "Производственный корпус № 2",
  address: "Свердловская область, г. Ревда, ул. Заводская, 5",
  municipality: "Ревда",
  functionalPurpose: "Здание производственное",
  objectClass: "industrial",
  objectClassTitle: "Производство и склады",
  scored: true,
  workType: "Строительство",
  developerKind: "legal",
  developerKindTitle: "Юрлицо",
  developerName: "ООО «Тестовый завод»",
  developerInn: "0000003019",
  developerOgrn: "1020000003011",
  conclusionCount: 2,
  firstConclusionOn: "2026-10-29",
  lastConclusionOn: "2026-11-28",
  latestNumber: "66-2-1-3-000121-2026",
  latestResult: "positive",
  latestResultTitle: "Положительное",
  firstSeenAt: "2026-12-08T10:00:00+00:00",
  updatedAt: "2026-12-08T10:00:00+00:00",
});

const detail = constructionProjectDetailSchema.parse({
  ...project,
  registryUrl: "https://egrz.ru/organisation/reestr/latest",
  conclusions: [
    { id: 1, number: "66-2-2-3-000120-2026", issuedOn: "2026-10-29", result: "negative", resultTitle: "Отрицательное",
      expertiseFormTitle: "Негосударственная", expertiseObjectTitle: "Проектная документация", objectName: "Производственный корпус № 2",
      objectClass: "industrial", objectClassTitle: "Производство и склады", developerKind: "legal", isRepeat: false },
    { id: 2, number: "66-2-1-3-000121-2026", issuedOn: "2026-11-28", result: "positive", resultTitle: "Положительное",
      objectName: "Производственный корпус № 2", objectClass: "industrial", objectClassTitle: "Производство и склады",
      developerKind: "legal", expertName: "ООО «Пример-Экспертиза»", isRepeat: true,
      url: "https://egrz.ru/organisation/reestr/detail/66-2-1-3-000121-2026" },
  ],
  events: [
    { id: 11, type: "construction_project_registered", typeTitle: "Новый объект в реестре экспертизы", stage: "registered", title: "x",
      eventDate: "2026-10-29", status: "Новый объект", companyName: null, inn: null, processingStatus: "context",
      conclusionNumber: "66-2-2-3-000120-2026" },
    { id: 12, type: "project_expertise_repeat", typeTitle: "Повторная экспертиза объекта", stage: "repeat", title: "y",
      eventDate: "2026-11-28", status: null, companyName: null, inn: null, processingStatus: "bogus", conclusionNumber: null },
  ],
});

describe("construction projects", () => {
  it("names only organisations and says why an object gives no signal", () => {
    expect(developerText(project)).toBe("ООО «Тестовый завод», ИНН 0000003019");
    expect(developerText({ ...project, developerInn: null })).toBe("ООО «Тестовый завод» (ИНН не указан)");
    expect(developerText({ ...project, developerKind: "entrepreneur", developerKindTitle: "ИП (имя и реквизиты не хранятся)",
      developerName: null, developerInn: null })).toBe("ИП (имя и реквизиты не хранятся)");
    expect(contextReason(project)).toBeNull();
    expect(contextReason({ ...project, scored: false })).toBe("жильё: не в сигналах");
    expect(contextReason({ ...project, developerKind: "public" })).toBe("застройщик — орган власти или учреждение");
    expect(contextReason({ ...project, developerKind: "person", developerInn: null })).toBe("застройщик — ИП или физлицо");
    expect(contextReason({ ...project, developerInn: null })).toBe("нет ИНН застройщика");
  });

  it("summarises an object, a source and the filters", () => {
    const facts = projectFacts(project);
    expect(facts.use).toBe("Производство и склады · Здание производственное");
    expect(facts.conclusions).toBe("2 заключения, повторная экспертиза");
    expect(facts.dates).toContain("—");
    expect(projectFacts({ ...project, conclusionCount: 1, lastConclusionOn: "2026-10-29" }).dates).not.toContain("—");
    expect(constructionSummary({ projects: 2, conclusions: 3, positive: 2, negative: 1, repeats: 1, residential: 0, withInn: 2 })).toEqual([
      "2 объекта, 3 заключения",
      "Положительных 2, отрицательных 1, с повторной экспертизой 1",
      "С ИНН застройщика 2, жильё 0 (не в сигналах)",
    ]);
    expect(constructionFilters("scored", "negative", true, " 0000003019 ")).toEqual({
      scored: true, result: "negative", repeat: true, q: "0000003019", limit: 20, offset: 0,
    });
    expect(constructionFilters("residential", "", false, "", 20)).toEqual({ objectClass: "residential", limit: 20, offset: 20 });
    expect(constructionQuery({ objectClass: "industrial", scored: false, inn: "0000003019", repeat: true, limit: 5 }))
      .toBe("?class=industrial&scored=false&inn=0000003019&repeat=true&limit=5");
    expect(constructionQuery({})).toBe("");
  });

  it("reads stats, event details and templates of older and newer backends", () => {
    const base = { id: "egrz", name: "ЕГРЗ", category: "Строительство", schedule: "раз в сутки", documents: 0, lastRun: "—", status: "active",
      share: 0 };
    expect(sourceSchema.parse(base).construction).toBeNull();
    expect(sourceSchema.parse({ ...base, construction: { projects: 1 } }).construction).toMatchObject({ projects: 1, conclusions: 0 });
    expect(sourceSchema.parse({ ...base, construction: "broken" }).construction).toBeNull();
    const event = { id: 1, sourceId: "egrz", externalId: null, type: "project_expertise", typeTitle: "Заключение экспертизы",
      category: "construction", title: "t", companyName: null, inn: null, ogrn: null, municipality: null, address: null,
      cadastralNumber: null, latitude: null, longitude: null, locationPrecision: null, eventDate: null, status: null, value: null,
      valueUnit: null, metrics: [], url: null, collectedAt: "2026-12-08T10:00:00+00:00", updatedAt: "2026-12-08T10:00:00+00:00",
      lastSeenAt: "2026-12-08T10:00:00+00:00", processingStatus: "new", processingReason: null, candidates: [],
      sourceCompanyId: null, raw: {}, duplicateOf: null, links: [], versions: [] };
    expect(eventDetailSchema.parse(event).project).toBeNull();
    expect(eventDetailSchema.parse({ ...event, project }).project?.id).toBe(3);
    const template = { code: "egrz", title: "ЕГРЗ", downloadUrl: "/api/imports/templates/egrz.csv", eventTypes: [], sources: [] };
    expect(importTemplateSchema.parse(template).format).toBe("events");
    expect(importTemplateSchema.parse({ ...template, format: "egrz" }).format).toBe("egrz");
    expect(importTemplateSchema.parse({ ...template, format: "xml" }).format).toBe("events");
  });

  it("shows a register row in the import preview without people", () => {
    const row = { row: 2, status: "valid" as const, action: "insert" as const, errors: [], warnings: [], data: {
      number: "66-2-1-3-000101-2026", result: "Положительное заключение", issued_on: "29.10.2026", expertise_form: "Негосударственная",
      developer: "[индивидуальный предприниматель]", object: "Склад, Почтовый адрес: 'Свердловская область, г. Ревда'" } };
    expect(rowFacts(row, {})).toEqual({ type: "Положительное заключение", company: "ИП: имя и реквизиты не сохраняются",
      ids: "№ 66-2-1-3-000101-2026", place: "Склад", date: "29.10.2026", value: "", status: "Негосударственная" });
    expect(rowFacts({ ...row, data: { ...row.data, developer: "ООО «Тестовый завод» (ИНН: 0000003019)" } }, {}).company)
      .toBe("ООО «Тестовый завод» (ИНН: 0000003019)");
  });

  it("renders the table and the history of an object", () => {
    const table = renderToStaticMarkup(createElement(ConstructionTable, { projects: [project, { ...project, id: 4, scored: false }],
      open: detail, opening: null, onToggle: () => undefined }));
    expect(table).toContain("Производственный корпус № 2");
    expect(table).toContain("ООО «Тестовый завод», ИНН 0000003019");
    expect(table).toContain("№ 66-2-1-3-000121-2026");
    expect(table).toContain("жильё: не в сигналах");
    const history = renderToStaticMarkup(createElement(ConstructionHistory, { project: detail }));
    expect(history).toContain("Отрицательное заключение · негосударственная · проектная документация");
    expect(history).toContain("повторно");
    expect(history).toContain("Новый объект в реестре экспертизы");
    expect(history).toContain("https://egrz.ru/organisation/reestr/latest");
    // The card link is shown only for the conclusion that has one; an older backend gives none.
    expect(history).toContain('href="https://egrz.ru/organisation/reestr/detail/66-2-1-3-000121-2026"');
    expect(history).not.toContain("reestr/detail/66-2-2-3-000120-2026");
    expect(detail.conclusions[0].url).toBeNull();
  });
});
