// Synthetic data only: test company names and INNs with region code 00.
import type { Page, Route } from "@playwright/test";

export const INN = "0000007013";
const assessment = {
  scores: { potential: 57, evidence: 100, stage: 40, regionalEffect: 70, urgency: 67, barriers: 62 },
  stage: "Подготовка",
  leadCategories: [{ code: "infrastructure_barriers", title: "Инфраструктурные препятствия", reason: "препятствие: отказ в присоединении" }],
  factors: [
    { ref: "E1", eventId: 1, url: null, code: "land_lot_awarded", title: "Участок под производственный корпус", typeTitle: "Определён победитель торгов",
      category: "site", categoryTitle: "Площадка", date: "2026-10-15", source: "ГИС Торги", weight: 25, reliability: 0.95, confidence: 1,
      decay: 0.89, repeat: 1, contribution: 21.2, sources: 1, note: null },
    { ref: "bonus:sources", eventId: null, url: null, code: "bonus_sources", title: "Независимых источников: 2", typeTitle: "Бонус",
      category: "bonus", categoryTitle: "Согласованность признаков", date: null, source: "", weight: null, reliability: null,
      confidence: null, decay: null, repeat: null, contribution: 5, sources: null, note: null },
  ],
  factorsOmitted: 0,
  barriers: [
    { ref: "E2", eventId: 2, url: null, code: "engineering_refusal", title: "Отказ в присоединении", detail: "Отказ в присоединении 5 МВт",
      kind: "power", kindTitle: "Электрическая мощность", baseSeverity: 70, severity: 62, date: "2026-12-08", source: "Сетевая компания (тест)",
      resolved: false, resolvedBy: null, basis: "event", quote: null },
  ],
  measures: [],
  facts: { total: 3, unique: 3, events: 3, documents: 0, notes: 0, independentSources: 2, categories: ["site"], municipalities: ["Тестовск"],
    placeConflict: false, onlyProbable: false },
  computedAt: "2026-12-13T10:00:00+05:00",
  configVersion: "2026-12-13.1",
  factsHash: "abc",
  explanation: null,
};
export const card = {
  id: "INV-1000", company: "ООО «Тестовый завод»", initials: "ТЗ", sector: "Машиностроение", city: "Тестовск",
  location: { latitude: 56.9, longitude: 59.9, precision: "municipality" }, signalType: "Расширение", signal: "Новый цех",
  source: "События", sourceDate: "8 дек", score: 57, urgency: "medium", urgencyLabel: "Средняя", status: "new", owner: "Не назначен",
  nextAction: "Связаться с компанией", amount: "Не указано", stage: "Подготовка", summary: "Карточка собрана из событий.",
  factors: { "Срочность": 55 }, recommendation: "Связаться", rationale: "Есть препятствие", evidence: [], origin: "events", inn: INN,
  assessment,
};
const source = (id: string, name: string, group: string, extra: Record<string, unknown> = {}) => ({
  id, name, category: name, url: "", kind: "rss", group, produces: "documents", schedule: "Каждый час", documents: 0, signals: 0,
  connection: "ready", lastRun: "Ещё не запускался", status: "active", share: 0, ...extra,
});
export const state = {
  candidates: [card],
  sources: [
    source("news-test", "Новости (тест)", "news"),
    source("grid-test", "Сетевая компания (тест)", "infrastructure", { kind: "import", produces: "events", connection: "manual_only",
      access: "Нужно соглашение с организацией о передаче данных." }),
    source("jobs-test", "Вакансии (тест)", "hiring", { kind: "hh", produces: "events", connection: "not_configured", status: "not_configured",
      docsUrl: "https://example.test/docs" }),
  ],
  pilotAnalytics: { confirmationRate: "64%", medianReview: "9 ч", leadTime: "21 день", signals: [{ label: "Расширение", value: 70 }], sourceSignals: 3 },
  pipeline: { stages: { new: 0 }, usage: { spentUsd: 0, todayUsd: 0, budgetUsd: 5, dailyBudgetUsd: 1, calls: 0, byPurpose: {}, configured: false }, focus: null },
};
const event = (id: number, type: string, typeTitle: string, title: string, extra: Record<string, unknown> = {}) => ({
  id, sourceId: "grid-test", externalId: `t${id}`, type, typeTitle, category: "infrastructure", title, companyName: "ООО «Тестовый завод»",
  inn: INN, ogrn: null, municipality: "Тестовск", address: null, cadastralNumber: null, latitude: null, longitude: null,
  locationPrecision: null, eventDate: "2026-12-08", status: null, value: null, valueUnit: null, metrics: [], url: null,
  collectedAt: "2026-12-13T10:00:00+05:00", updatedAt: "2026-12-13T10:00:00+05:00", lastSeenAt: "2026-12-13T10:00:00+05:00",
  processingStatus: "linked", processingReason: null, candidates: [{ id: "INV-1000", confidence: "confirmed" }], watchlist: false, ...extra,
});
export const events = [
  event(2, "engineering_refusal", "Отказ в присоединении", "Отказ в присоединении 5 МВт"),
  event(3, "engineering_capacity_increase", "Запрос на увеличение мощности", "Техусловия на газ", { processingStatus: "review", candidates: [] }),
];
export const live = {
  generatedAt: "2026-12-13T10:00:00Z",
  events: { total: 2, last30Days: 2, linked: 1, review: 1, barriers: 1 },
  companiesWithSignals: 1,
  projects: { total: 1, confirmedBySeveral: 1, withBarriers: 1, assessed: 1 },
  byMunicipality: [{ label: "Тестовск", value: 1 }], bySector: [], byStage: [{ label: "Подготовка", value: 1 }],
  byBarrier: [{ label: "Электрическая мощность", value: 1 }], byLeadCategory: [], byEventCategory: [],
  sources: [{ id: "grid-test", name: "Сетевая компания (тест)", group: "infrastructure", events: 2, linkedEvents: 1, documents: 0, cards: 1, approvedCards: 0 }],
};

/** Every API request answered from the fixtures; `empty` gives an installation without events. */
export async function mockApi(page: Page, { empty = false } = {}) {
  const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace(/^\/api/, "");
    const items = empty ? [] : events.filter((e) => !url.searchParams.get("processing") || e.processingStatus === url.searchParams.get("processing"));
    if (path === "/state") return json(route, empty ? { ...state, candidates: [] } : state);
    if (path === "/tracking") return json(route, { websiteId: null });
    if (path === "/events") return json(route, { items, total: items.length, limit: 50, offset: 0 });
    if (/^\/events\/\d+$/.test(path)) {
      const found = events.find((e) => `/events/${e.id}` === path);
      return found
        ? json(route, { ...found, sourceCompanyId: null, raw: { "Номер заявки": "T-1" }, duplicateOf: null, versions: [], lot: null, project: null,
          links: found.candidates.map((c) => ({ ...c, company: "ООО «Тестовый завод»", linkedBy: "rule", reason: "Совпали ИНН и муниципалитет",
            createdAt: "2026-12-13T10:00:00+05:00" })) })
        : json(route, { detail: "Событие не найдено." }, 404);
    }
    if (path === "/event-types") return json(route, [{ code: "engineering_refusal", title: "Отказ в присоединении", category: "infrastructure",
      polarity: "negative", linkPolicy: "company", stage: null, description: "", deprecated: false }]);
    if (path === "/analytics/live") return json(route, empty ? { ...live, events: { total: 0, last30Days: 0, linked: 0, review: 0, barriers: 0 },
      companiesWithSignals: 0, projects: { total: 0, confirmedBySeveral: 0, withBarriers: 0, assessed: 0 }, byMunicipality: [], byStage: [],
      byBarrier: [], sources: [] } : live);
    if (path === "/candidates/INV-1000/assessment") return json(route, card.assessment);
    if (path === "/candidates/INV-1000/history") return json(route, { id: "INV-1000", company: card.company, stage: card.stage, status: "new",
      firstSeenAt: "2026-12-13T10:00:00+05:00", timeline: [{ date: "2026-12-08", displayDate: "8 дек 2026", kind: "event",
        title: "Отказ в присоединении 5 МВт", source: "Сетевая компания (тест)", eventId: 2, eventType: "engineering_refusal",
        typeTitle: "Отказ в присоединении", confidence: "confirmed", linkedBy: "rule", municipality: "Тестовск" }] });
    if (path === "/candidates/INV-1000/related") return json(route, { organization: null, projects: [], nameMatches: [], events: [] });
    if (path === "/documents") return json(route, []);
    return json(route, { detail: `Нет подмены для ${path}` }, 404);
  });
}
