import type { Candidate, CandidateStatus, DataSource } from "./models";
import { activeBarriers, isConfirmed, ratingOf, type RatingBucket } from "./assessment";
import { projectTypeOf } from "./geography";

export type SortOrder = "score-desc" | "score-asc" | "company" | "potential-desc";
export interface QueueFilters {
  query: string;
  status: CandidateStatus | "all" | "pending";
  sector: string;
  sort: SortOrder;
  urgent?: boolean;
  /** Only companies from the ministry list of important organisations. */
  watchlist?: boolean;
  /** Project type set by the analyst, otherwise the signal type of the card; "all" or absent — any. */
  projectType?: string;
  stage?: string;
  city?: string;
  origin?: string;
  /** Bucket of the investment potential from the lead score. */
  rating?: RatingBucket | "all";
  /** Only cards with an unresolved barrier. */
  barriers?: boolean;
  /** Only cards whose facts come from at least two independent sources. */
  confirmed?: boolean;
}
const any = (value: string | undefined) => !value || value === "all";
const potential = (candidate: Candidate) => candidate.assessment?.scores.potential ?? -1;
export function filterCandidates(
  candidates: Candidate[],
  filters: QueueFilters,
) {
  const query = filters.query.trim().toLocaleLowerCase("ru");
  return candidates
    .filter(
      (c) =>
        (!query ||
          [
            c.id,
            c.company,
            c.signal,
            c.signalType,
            c.city,
            c.sector,
            c.source,
          ].some((value) => value.toLocaleLowerCase("ru").includes(query))) &&
        (filters.status === "all" ||
          (filters.status === "pending"
            ? c.status === "new" || c.status === "review"
            : c.status === filters.status)) &&
        (!filters.urgent || c.urgency === "high") &&
        (!filters.watchlist || c.watchlist !== null) &&
        (filters.sector === "all" || c.sector === filters.sector) &&
        (any(filters.projectType) || projectTypeOf(c) === filters.projectType) &&
        (any(filters.stage) || c.stage === filters.stage) &&
        (any(filters.city) || c.city === filters.city) &&
        (any(filters.origin) || c.origin === filters.origin) &&
        (any(filters.rating) || ratingOf(c) === filters.rating) &&
        (!filters.barriers || activeBarriers(c.assessment).length > 0) &&
        (!filters.confirmed || isConfirmed(c)),
    )
    .sort((a, b) =>
      filters.sort === "company"
        ? a.company.localeCompare(b.company, "ru")
        : filters.sort === "score-asc"
          ? a.score - b.score
          : filters.sort === "potential-desc"
            ? potential(b) - potential(a) || b.score - a.score
            : b.score - a.score,
    );
}
export function queueMetrics(candidates: Candidate[]) {
  return {
    open: candidates.filter((c) => c.status === "new" || c.status === "review")
      .length,
    urgent: candidates.filter(
      (c) =>
        c.urgency === "high" && (c.status === "new" || c.status === "review"),
    ).length,
    approved: candidates.filter((c) => c.status === "approved").length,
    exported: candidates.filter((c) => c.status === "exported").length,
    rejected: candidates.filter((c) => c.status === "rejected").length,
  };
}
export function projectCount(count: number) {
  const mod100 = count % 100;
  const mod10 = count % 10;
  const word =
    mod100 >= 11 && mod100 <= 14
      ? "проектов"
      : mod10 === 1
        ? "проект"
        : mod10 >= 2 && mod10 <= 4
          ? "проекта"
          : "проектов";
  return `${count} ${word}`;
}

/** A source counts as working only when it is active and actually connected. */
export function isWorkingSource(source: Pick<DataSource, "status" | "connection">) {
  return source.status === "active" && source.connection === "ready";
}
