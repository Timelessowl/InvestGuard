import { describe, expect, it } from "vitest";
import {
  eventDetailSchema, eventPageSchema, projectHistorySchema, relatedProjectsSchema, stateSchema, watchlistImportReportSchema,
  watchlistOverviewSchema,
} from "./models";
import { isWorkingSource } from "./selectors";
import { eventQuery } from "../services/repository";

const card = {
  id: "INV-0254",
  company: "Ревдинские приводы",
  initials: "РП",
  sector: "Машиностроение",
  city: "Ревда",
  signalType: "Модернизация",
  signal: "Новый цех",
  source: "СМИ",
  sourceDate: "29 окт, 10:00",
  score: 80,
  urgency: "high",
  urgencyLabel: "Высокая",
  status: "new",
  owner: "Не назначен",
  amount: "Не указано",
  stage: "Анонс",
  summary: "",
  factors: {},
  recommendation: "",
  rationale: "",
  evidence: [{ source: "СМИ", date: "29 окт", excerpt: "Текст" }],
};
const oldSource = {
  id: "oblgazeta",
  name: "Областная газета",
  category: "Региональные СМИ",
  url: "https://www.oblgazeta.ru/rss/",
  kind: "rss",
  schedule: "Каждый час",
  documents: 3,
  signals: 1,
  lastRun: "24 ноя, 10:00",
  lastError: null,
  status: "active",
  share: 100,
};
const pilot = { confirmationRate: "41%", medianReview: "1 день", leadTime: "2 мес", signals: [], sourceSignals: 0 };
const pipeline = {
  stages: {},
  usage: { spentUsd: 0, todayUsd: 0, budgetUsd: 45, dailyBudgetUsd: 3, calls: 0, byPurpose: {}, configured: false },
};

describe("/api/state compatibility", () => {
  it("accepts the state of the backend before structured events", () => {
    const state = stateSchema.parse({ candidates: [card], sources: [oldSource], pilotAnalytics: pilot, pipeline });
    expect(state.sources[0]).toMatchObject({ connection: "ready", produces: "documents", events: 0, lastRunStats: null });
    expect(isWorkingSource(state.sources[0])).toBe(true);
    expect(state.candidates[0].evidence[0].eventId).toBeUndefined();
  });
  it("accepts new source kinds, statuses, origins and event evidence", () => {
    const eventSource = {
      ...oldSource,
      id: "trudvsem",
      kind: "trudvsem",
      group: "hiring",
      produces: "events",
      connection: "not_configured",
      status: "not_configured",
      events: 0,
      lastRunStats: { status: "not_configured", startedAt: "2026-11-24T10:00:00+00:00", error: "Требуется настройка" },
    };
    const future = { ...oldSource, id: "future", kind: "satellite", produces: "pictures", connection: "quantum", status: "warming_up" };
    const eventCard = {
      ...card,
      id: "INV-1001",
      origin: "events",
      evidence: [{ source: "Россети · Заявка", date: "24 ноя 2026", excerpt: "2 МВт", url: null, kind: "event", eventId: 5,
        eventType: "engineering_connection", occurredAt: "2026-11-24" }],
    };
    const state = stateSchema.parse({ candidates: [card, eventCard], sources: [oldSource, eventSource, future], pilotAnalytics: pilot, pipeline });
    expect(state.sources[1]).toMatchObject({ kind: "trudvsem", status: "not_configured", produces: "events" });
    expect(isWorkingSource(state.sources[1])).toBe(false);
    expect(state.sources[2]).toMatchObject({ kind: "satellite", produces: "documents", connection: "error", status: "retry" });
    expect(isWorkingSource(state.sources[2])).toBe(false);
    expect(state.candidates[1].origin).toBe("events");
    expect(state.candidates[1].evidence[0].eventId).toBe(5);
  });
  it("accepts hiring stats of job sources and keeps them optional", () => {
    const jobs = {
      ...oldSource,
      id: "trudvsem",
      kind: "trudvsem",
      group: "hiring",
      produces: "events",
      hiring: { vacancies: 16431, activeVacancies: 15800, employers: 2900, signals: 12, activeSignals: 9 },
    };
    const partial = { ...oldSource, id: "hiring-signals", kind: "derived", produces: "events", hiring: { signals: 3 } };
    const state = stateSchema.parse({ candidates: [card], sources: [oldSource, jobs, partial], pilotAnalytics: pilot, pipeline });
    expect(state.sources[0].hiring).toBeNull();
    expect(state.sources[1].hiring).toEqual({ vacancies: 16431, activeVacancies: 15800, employers: 2900, signals: 12, activeSignals: 9 });
    expect(state.sources[2].hiring).toMatchObject({ signals: 3, activeSignals: 0, vacancies: 0 });
  });
  it("parses event pages and details", () => {
    const event = {
      id: 1, sourceId: "rosseti", externalId: "r-1", type: "engineering_connection", typeTitle: "Заявка на техприсоединение",
      category: "infrastructure", title: "Заявка на 2 МВт", companyName: "АО «Тест»", inn: "6661005707", ogrn: null,
      municipality: "Ревда", address: null, cadastralNumber: null, latitude: null, longitude: null, locationPrecision: "municipality",
      eventDate: "2026-11-01", status: null, value: 2000, valueUnit: "кВт", metrics: [{ name: "work_places", value: 3 }],
      url: null, collectedAt: "2026-11-24T10:00:00+00:00", updatedAt: "2026-11-24T10:00:00+00:00", lastSeenAt: "2026-11-24T10:00:00+00:00",
      processingStatus: "linked", processingReason: null, candidates: [{ id: "INV-0254", confidence: "confirmed" }],
    };
    expect(eventPageSchema.parse({ items: [event], total: 1, limit: 50, offset: 0 }).items[0].candidates[0].id).toBe("INV-0254");
    expect(eventPageSchema.parse({ items: [event], total: 1, limit: 50, offset: 0 }).items[0].watchlist).toBe(false);
    expect(eventPageSchema.parse({ items: [{ ...event, watchlist: true }], total: 1, limit: 50, offset: 0 }).items[0].watchlist).toBe(true);
    const detail = eventDetailSchema.parse({ ...event, sourceCompanyId: null, raw: { id: "r-1" }, duplicateOf: null, links: [],
      versions: [{ replacedAt: "2026-11-24T11:00:00+00:00", contentHash: "abc", status: null, fields: {}, raw: {} }] });
    expect(detail.raw).toEqual({ id: "r-1" });
  });
  it("keeps the watchlist mark optional and tolerant", () => {
    const listed = { ...card, id: "INV-0300", watchlist: { name: "ООО «Тестовый завод»", section: "Тестовый раздел", match: "inn" } };
    const byName = { ...card, id: "INV-0301", watchlist: { name: "ООО «Тестовый завод»", match: "fuzzy" } };
    const broken = { ...card, id: "INV-0302", watchlist: { section: 5 } };
    const state = stateSchema.parse({ candidates: [card, listed, byName, broken], sources: [oldSource], pilotAnalytics: pilot, pipeline });
    expect(state.candidates[0].watchlist).toBeNull();
    expect(state.candidates[1].watchlist).toEqual({ name: "ООО «Тестовый завод»", section: "Тестовый раздел", match: "inn" });
    expect(state.candidates[2].watchlist).toEqual({ name: "ООО «Тестовый завод»", section: null, match: "name" });
    expect(state.candidates[3].watchlist).toBeNull();
  });
  it("parses the watchlist overview and the import report", () => {
    const overview = watchlistOverviewSchema.parse({
      items: [
        { inn: "0000001011", name: "АО «Тестовый станкозавод»", section: "Тестовый раздел", listNo: "1", activeVacancies: 2,
          signals: [{ id: 5, type: "vacancy_mass_hiring", typeTitle: "Массовый найм", title: "Массовый найм: тест", municipality: "Ревда",
            eventDate: "2026-12-01" }],
          events90d: 1, recentEvents: [{ id: 6, type: "construction_permit", typeTitle: "Разрешение", title: "Цех", sourceId: "egrz" }],
          cards: [{ id: "INV-0254", company: "Тест", status: "approved", match: "inn" }, { id: "INV-0255", status: "archived", match: "x" }],
          lastEventDate: "2026-12-01" },
        { inn: "0000001029", name: "ООО «Пример»" },
      ],
      summary: { total: 2, withVacancies: 1 },
    });
    expect(overview.items[0].cards[1]).toEqual({ id: "INV-0255", company: "", status: "new", match: "name" });
    expect(overview.items[0].recentEvents[0]).toMatchObject({ municipality: null, eventDate: null, sourceId: "egrz" });
    expect(overview.items[1]).toMatchObject({ section: null, activeVacancies: 0, signals: [], cards: [], lastEventDate: null });
    expect(watchlistOverviewSchema.parse({ items: [{ inn: "0000001011", orgId: 3, name: "Тест" }], summary: {} }).items[0].orgId).toBe(3);
    expect(overview).toMatchObject({ sections: [], eventDays: 90, lastImport: null, summary: { withCards: 0 } });
    const report = watchlistImportReportSchema.parse({ rowsTotal: 3, rowsAccepted: 2, rowsRejected: 1,
      rejected: [{ line: 4, reason: "не сходится контрольная сумма ИНН" }], importedAt: "2026-12-08T10:00:00+00:00" });
    expect(report).toMatchObject({ sections: 0, previous: 0, encoding: "utf-8", delimiter: "semicolon" });
    expect(watchlistImportReportSchema.parse({ ...report, organisations: 1 }).organisations).toBe(1);
  });
  it("keeps project fields optional and tolerant", () => {
    const project = { ...card, id: "INV-0310", project: { projectType: "Новый объект", cadastralNumbers: ["66:41:0204016:15"] } };
    const merged = { ...card, id: "INV-0311", mergedInto: "INV-0310", project: { addresses: "не список" } };
    const state = stateSchema.parse({ candidates: [card, project, merged], sources: [oldSource], pilotAnalytics: pilot, pipeline });
    expect(state.candidates[0]).toMatchObject({ project: null, mergedInto: null });
    expect(state.candidates[1].project).toEqual({ projectType: "Новый объект", objectName: null, addresses: [],
      cadastralNumbers: ["66:41:0204016:15"] });
    expect(state.candidates[2]).toMatchObject({ project: null, mergedInto: "INV-0310" });
  });
  it("parses project history and related projects", () => {
    const history = projectHistorySchema.parse({
      id: "INV-0310", company: "ООО «Тестовый завод»", stage: "Подготовка", status: "new", firstSeenAt: "2026-12-01T10:00:00+00:00",
      organization: { id: 1, inn: "0000001011", ogrn: null, name: "ООО «Тестовый завод»" },
      firstEvent: { date: "2026-10-01", displayDate: "1 окт 2026", kind: "event", title: "Массовый найм", source: "Работа России",
        eventId: 5, confidence: "confirmed" },
      timeline: [{ date: null, displayDate: "24 сен", kind: "document", title: "Новость", source: "E1.ru", url: "https://e1.ru/1",
        confidence: "unknown" }],
      changes: [{ id: 1, cardId: "INV-0310", at: "2026-12-01T10:00:00+00:00", actor: "system", action: "created", title: "Карточка создана" }],
    });
    expect(history.timeline[0]).toMatchObject({ confidence: null, eventId: null, municipality: null });
    expect(history).toMatchObject({ mergedFrom: [], sources: [], stageChanges: [], mergedInto: null });
    expect(history.changes[0]).toMatchObject({ fromValue: null, reason: null, otherId: null });
    const event = {
      id: 7, sourceId: "rosseti", externalId: null, type: "engineering_connection", typeTitle: "Заявка", category: "infrastructure",
      title: "Заявка", companyName: null, inn: null, ogrn: null, municipality: null, address: null, cadastralNumber: null, latitude: null,
      longitude: null, locationPrecision: null, eventDate: null, status: null, value: null, valueUnit: null, url: null,
      collectedAt: "2026-12-01T10:00:00+00:00", updatedAt: "2026-12-01T10:00:00+00:00", lastSeenAt: "2026-12-01T10:00:00+00:00",
      processingStatus: "review", processingReason: null,
    };
    const related = relatedProjectsSchema.parse({ events: [{ event, match: "fuzzy", reason: "x" }],
      projects: [{ id: "INV-0311", company: "Тест", city: "Ревда", stage: "Анонс", status: "new" }] });
    expect(related.events[0].match).toBe("organization");
    expect(related).toMatchObject({ organization: null, nameMatches: [], projects: [{ events: 0, reason: "", inn: null }] });
  });
  it("builds event filter queries", () => {
    expect(eventQuery({ watchlist: true })).toBe("?watchlist=true");
    expect(eventQuery({ watchlist: false, limit: 5 })).toBe("?watchlist=false&limit=5");
    expect(eventQuery({})).toBe("");
    expect(eventQuery({ type: ["vacancy_growth", "construction_permit"], inn: "6661005707", municipality: "Ревда", limit: 20 }))
      .toBe("?type=vacancy_growth&type=construction_permit&inn=6661005707&municipality=%D0%A0%D0%B5%D0%B2%D0%B4%D0%B0&limit=20");
  });
});
