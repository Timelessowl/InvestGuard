import { describe, expect, it } from "vitest";
import { assessmentSchema, candidateSchema, liveAnalyticsSchema, sourceSchema } from "./models";
import {
  activeBarriers, eventMarks, explanationIsStale, factorFormula, groupSources, isConfirmed, needsAccess, ratingOf, scoreText, signed,
} from "./assessment";
import { filterCandidates } from "./selectors";
import { eventFilters, eventValue, hasEventFilters, pageCount } from "./eventFeed";
import { projectsOnMap, projectTypeOf } from "./geography";

const factor = (ref: string, eventId: number | null, contribution: number, extra: Record<string, unknown> = {}) => ({
  ref, eventId, code: "land_lot_awarded", title: "Участок под новый цех", typeTitle: "Победа в торгах", category: "site",
  weight: 30, reliability: 0.95, confidence: 1, decay: 0.8, repeat: 1, contribution, ...extra,
});
const barrier = (ref: string, eventId: number | null, resolved = false) => ({
  ref, eventId, code: "engineering_refusal", title: "Отказ в присоединении", kind: "power", kindTitle: "Электрическая мощность",
  baseSeverity: 70, severity: 63, resolved,
});
const assessment = (fields: Record<string, unknown> = {}) =>
  assessmentSchema.parse({
    scores: { potential: 72, evidence: 80, stage: 40, regionalEffect: null, urgency: 55, barriers: null },
    stage: "Подготовка",
    factors: [factor("E1", 11, 22.8), factor("E2", 11, 3), factor("bonus:sources", null, 5, { category: "bonus", note: "2 источника" })],
    barriers: [],
    facts: { unique: 2, independentSources: 2 },
    computedAt: "2026-12-13T10:00:00+05:00",
    configVersion: "2026-12-13.1",
    factsHash: "abc",
    ...fields,
  });
const base = {
  initials: "ТЗ", sector: "Машиностроение", signalType: "Расширение", source: "События", sourceDate: "1 дек", urgency: "medium",
  urgencyLabel: "Средняя", owner: "Не назначен", amount: "Не указано", stage: "Подготовка", summary: "", factors: {},
  recommendation: "", rationale: "", evidence: [], signal: "Новый цех", status: "new",
};
const make = (fields: Record<string, unknown>) =>
  candidateSchema.parse({ ...base, company: "ООО «Тестовый завод»", ...fields });

describe("assessment schema", () => {
  it("keeps missing estimates as null and drops a malformed explanation", () => {
    const parsed = assessment({ scores: { potential: 10 }, explanation: { facts: "сломано" } });
    expect(parsed.scores.regionalEffect).toBeNull();
    expect(parsed.scores.barriers).toBeNull();
    expect(parsed.explanation).toBeNull();
    expect(scoreText(parsed.scores.urgency)).toBe("нет данных");
  });
  it("does not break the card when the assessment is absent or malformed", () => {
    expect(make({ id: "INV-1", city: "Тестовск", score: 50 }).assessment).toBeNull();
    expect(make({ id: "INV-2", city: "Тестовск", score: 50, assessment: { scores: 5 } }).assessment).toBeNull();
  });
  it("parses live analytics with empty breakdowns", () => {
    const live = liveAnalyticsSchema.parse({
      generatedAt: "2026-12-13T10:00:00Z",
      events: { total: 0, last30Days: 0, linked: 0, review: 0, barriers: 0 },
      companiesWithSignals: 0,
      projects: { total: 0, confirmedBySeveral: 0, withBarriers: 0, assessed: 0 },
    });
    expect(live.byBarrier).toEqual([]);
    expect(live.sources).toEqual([]);
  });
});

describe("assessment helpers", () => {
  it("explains a factor and sums contributions per event", () => {
    const value = assessment({ barriers: [barrier("E3", 12), barrier("E4", 13, true)] });
    expect(factorFormula(value.factors[0])).toBe("вес 30 × надёжность источника 0,95 × давность 0,8");
    expect(factorFormula(value.factors[2])).toBe("2 источника");
    expect(signed(22.84)).toBe("+22,8");
    const marks = eventMarks(value);
    expect(marks.get(11)?.contribution).toBeCloseTo(25.8);
    expect(marks.get(12)).toMatchObject({ barrier: "Электрическая мощность", resolved: false });
    expect(marks.get(13)?.resolved).toBe(true);
    expect(activeBarriers(value).map((b) => b.ref)).toEqual(["E3"]);
    expect(eventMarks(null).size).toBe(0);
  });
  it("marks an explanation written for other facts as stale", () => {
    const explanation = { facts: [], stage: "Подготовка", barriers: [], ministryHelp: [], dropped: [], createdAt: "2026-12-13", factsHash: "abc" };
    expect(explanationIsStale(assessment({ explanation }))).toBe(false);
    expect(explanationIsStale(assessment({ explanation: { ...explanation, factsHash: "old" } }))).toBe(true);
    expect(explanationIsStale(assessment())).toBe(false);
  });
  it("rates the potential and leaves a card without facts unrated", () => {
    expect(ratingOf({ assessment: assessment() })).toBe("high");
    expect(ratingOf({ assessment: assessment({ scores: { potential: 45 } }) })).toBe("medium");
    expect(ratingOf({ assessment: assessment({ scores: { potential: 0 } }) })).toBe("low");
    expect(ratingOf({ assessment: assessment({ scores: { potential: null } }) })).toBe("none");
    expect(ratingOf({ assessment: null })).toBe("none");
  });
  it("groups sources and marks those that need a key or access", () => {
    const source = (id: string, group: string, connection = "ready") =>
      sourceSchema.parse({ id, name: id, category: "", schedule: "", documents: 0, lastRun: "", status: "active", share: 0, group, connection });
    const groups = groupSources([source("rss", "news"), source("eis", "procurement"), source("grid", "infrastructure", "manual_only"),
      source("x", "custom")]);
    expect(groups.map((g) => g.group)).toEqual(["infrastructure", "procurement", "news", "custom"]);
    expect(groups[0].title).toBe("Ресурсоснабжающие организации");
    expect(groups[1].title).toBe("Закупки");
    expect(needsAccess(source("hh", "hiring", "not_configured"))).toBe(true);
    expect(needsAccess(source("grid", "infrastructure", "manual_only"))).toBe(false);
  });
});

describe("queue and map filters by the lead score", () => {
  const cards = [
    make({ id: "INV-1", city: "Тестовск", score: 90, assessment: assessment({ scores: { potential: 20 } }) }),
    make({ id: "INV-2", city: "Примерный", score: 60, origin: "events", assessment: assessment({ barriers: [barrier("E3", 12)] }),
      location: { latitude: 56.8, longitude: 60.6, precision: "municipality" } }),
    make({ id: "INV-3", city: "Тестовск", score: 70, stage: "Анонс", signalType: "Новый объект", project: { projectType: "Новый завод" } }),
  ];
  const all = { query: "", status: "all" as const, sector: "all", sort: "score-desc" as const };
  it("keeps the old filters working without the new ones", () => {
    expect(filterCandidates(cards, all).map((c) => c.id)).toEqual(["INV-1", "INV-3", "INV-2"]);
  });
  it("filters by rating, barriers, confirmation, type, stage, city and origin", () => {
    const ids = (extra: Record<string, unknown>) => filterCandidates(cards, { ...all, ...extra }).map((c) => c.id);
    expect(ids({ rating: "high" })).toEqual(["INV-2"]);
    expect(ids({ rating: "none" })).toEqual(["INV-3"]);
    expect(ids({ barriers: true })).toEqual(["INV-2"]);
    expect(ids({ confirmed: true })).toEqual(["INV-1", "INV-2"]);
    expect(ids({ projectType: "Новый завод" })).toEqual(["INV-3"]);
    expect(ids({ projectType: "Расширение" })).toEqual(["INV-1", "INV-2"]);
    expect(ids({ stage: "Анонс" })).toEqual(["INV-3"]);
    expect(ids({ city: "Тестовск" })).toEqual(["INV-1", "INV-3"]);
    expect(ids({ origin: "events" })).toEqual(["INV-2"]);
    expect(ids({ sort: "potential-desc" })).toEqual(["INV-2", "INV-1", "INV-3"]);
    expect(isConfirmed(cards[2])).toBe(false);
  });
  it("filters the map by project type and barriers", () => {
    expect(projectTypeOf(cards[2])).toBe("Новый завод");
    expect(projectsOnMap(cards, "all", { barriers: true }).map((p) => p.candidate.id)).toEqual(["INV-2"]);
    expect(projectsOnMap(cards, "all", { type: "Новый завод" })).toHaveLength(0);
  });
});

describe("event feed filters", () => {
  it("reads filters from the address and drops invalid values", () => {
    const { filters, page } = eventFilters(new URLSearchParams("type=land_lot_awarded&inn=123&processing=review&watchlist=0&page=3&from=2026-01-01&to=bad"));
    expect(page).toBe(3);
    expect(filters).toMatchObject({ type: ["land_lot_awarded"], processing: "review", watchlist: false, offset: 100, dateFrom: "2026-01-01" });
    expect(filters.inn).toBeUndefined();
    expect(filters.dateTo).toBeUndefined();
    expect(eventFilters(new URLSearchParams("processing=everything&page=-2")).filters).toMatchObject({ processing: undefined, offset: 0 });
    expect(hasEventFilters(eventFilters(new URLSearchParams("")).filters)).toBe(false);
    expect(hasEventFilters(eventFilters(new URLSearchParams("watchlist=1")).filters)).toBe(true);
  });
  it("counts pages and formats values", () => {
    expect([pageCount(0), pageCount(50), pageCount(51)]).toEqual([1, 1, 2]);
    expect(eventValue(5000, "кВт")?.replace(/\s/gu, " ")).toBe("5 000 кВт");
    expect(eventValue(null, "кВт")).toBeNull();
  });
});
