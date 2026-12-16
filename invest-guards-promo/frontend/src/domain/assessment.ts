// Lead scoring in the interface: pure helpers for the card, the timeline, the queue filters and the sources page.
import type { Assessment, AssessmentFactor, Candidate, DataSource } from "./models";

export const NO_DATA = "нет данных";
export const ratingBuckets = ["high", "medium", "low", "none"] as const;
export type RatingBucket = (typeof ratingBuckets)[number];
export const ratingLabels: Record<RatingBucket, string> = {
  high: "Высокий потенциал (60+)",
  medium: "Средний потенциал (30–59)",
  low: "Низкий потенциал (до 30)",
  none: "Без оценки",
};

/** Bucket of the investment potential; a card without assessment or without facts has no rating, not a low one. */
export function ratingOf(candidate: Pick<Candidate, "assessment">): RatingBucket {
  const value = candidate.assessment?.scores.potential ?? null;
  if (value === null) return "none";
  return value >= 60 ? "high" : value >= 30 ? "medium" : "low";
}

export function scoreText(value: number | null) {
  return value === null ? NO_DATA : String(Math.round(value));
}

const decimal = (value: number) => value.toLocaleString("ru", { maximumFractionDigits: 2 });

/** How the contribution was computed: weight × reliability × link × decay × repeat. */
export function factorFormula(factor: AssessmentFactor) {
  if (factor.category === "bonus") return factor.note ?? "Согласованность признаков";
  const parts = [
    factor.weight !== null && `вес ${decimal(factor.weight)}`,
    factor.reliability !== null && `надёжность источника ${decimal(factor.reliability)}`,
    factor.confidence !== null && factor.confidence !== 1 && `связь ${decimal(factor.confidence)}`,
    factor.decay !== null && factor.decay < 1 && `давность ${decimal(factor.decay)}`,
    factor.repeat !== null && factor.repeat < 1 && `повтор ${decimal(factor.repeat)}`,
  ].filter(Boolean);
  return parts.join(" × ") + (factor.note ? ` · ${factor.note}` : "");
}

export function signed(value: number) {
  const rounded = Math.round(value * 10) / 10;
  return `${rounded > 0 ? "+" : ""}${rounded.toLocaleString("ru")}`;
}

/** Contribution of each linked event to the potential and the barrier it shows, for the timeline badges. */
export function eventMarks(assessment: Assessment | null) {
  const marks = new Map<number, { contribution: number; barrier: string | null; resolved: boolean }>();
  if (!assessment) return marks;
  for (const factor of assessment.factors) {
    if (factor.eventId === null) continue;
    const mark = marks.get(factor.eventId) ?? { contribution: 0, barrier: null, resolved: false };
    mark.contribution += factor.contribution;
    marks.set(factor.eventId, mark);
  }
  for (const barrier of assessment.barriers) {
    if (barrier.eventId === null) continue;
    const mark = marks.get(barrier.eventId) ?? { contribution: 0, barrier: null, resolved: false };
    mark.barrier = barrier.kindTitle || barrier.title;
    mark.resolved = barrier.resolved;
    marks.set(barrier.eventId, mark);
  }
  return marks;
}

/** The explanation was written for other facts: the card got new events since. */
export function explanationIsStale(assessment: Assessment) {
  return Boolean(assessment.explanation && assessment.explanation.factsHash !== assessment.factsHash);
}

export function activeBarriers(assessment: Assessment | null) {
  return (assessment?.barriers ?? []).filter((barrier) => !barrier.resolved);
}

/** Confirmed by several independent sources: the same fact from two places counts once on the server. */
export function isConfirmed(candidate: Pick<Candidate, "assessment">) {
  return (candidate.assessment?.facts.independentSources ?? 0) >= 2;
}

export const sourceGroupTitles: Record<string, string> = {
  news: "Новости и публикации",
  hiring: "Кадровые сигналы",
  land: "Земля и торги",
  construction: "Строительство и экспертиза",
  procurement: "Закупки",
  infrastructure: "Ресурсоснабжающие организации",
  regional: "Региональные и муниципальные данные",
};
const groupOrder = ["infrastructure", "land", "construction", "procurement", "hiring", "regional", "news"];

/** Sources by group in a stable order; unknown groups go last under their own code. */
export function groupSources(sources: DataSource[]) {
  const groups = new Map<string, DataSource[]>();
  for (const source of sources) groups.set(source.group, [...(groups.get(source.group) ?? []), source]);
  const rank = (group: string) => (groupOrder.includes(group) ? groupOrder.indexOf(group) : groupOrder.length);
  return [...groups.entries()]
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
    .map(([group, items]) => ({ group, title: sourceGroupTitles[group] ?? group, sources: items }));
}

/** The source cannot work until someone gets a key or access: shown instead of a fake "working" state. */
export function needsAccess(source: Pick<DataSource, "connection">) {
  return source.connection === "not_configured" || source.connection === "no_access";
}
