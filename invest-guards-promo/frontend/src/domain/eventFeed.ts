// Event feed: filters live in the address so a filtered list can be shared and reopened.
import { processingStatuses, type EventFilters, type ProcessingStatus } from "./models";
import { INN_RE } from "./projects";

export const EVENTS_PAGE = 50;
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;

export function eventFilters(params: URLSearchParams): { filters: EventFilters; page: number } {
  const text = (key: string) => params.get(key)?.trim() || undefined;
  const processing = params.get("processing");
  const watchlist = params.get("watchlist");
  const day = (key: string) => {
    const value = params.get(key);
    return value && DAY_RE.test(value) ? value : undefined;
  };
  const inn = text("inn");
  const page = Math.max(1, Number.parseInt(params.get("page") ?? "1", 10) || 1);
  return {
    page,
    filters: {
      type: params.getAll("type").filter(Boolean).slice(0, 30),
      // An INN the server would reject is not sent: the list shows everything instead of an error.
      inn: inn && INN_RE.test(inn) ? inn : undefined,
      company: text("company"),
      municipality: text("municipality"),
      source: text("source"),
      processing: processingStatuses.includes(processing as ProcessingStatus) ? (processing as ProcessingStatus) : undefined,
      candidate: text("candidate"),
      dateFrom: day("from"),
      dateTo: day("to"),
      watchlist: watchlist === "1" ? true : watchlist === "0" ? false : undefined,
      limit: EVENTS_PAGE,
      offset: (page - 1) * EVENTS_PAGE,
    },
  };
}

export function hasEventFilters(filters: EventFilters) {
  return Boolean(
    filters.type?.length || filters.inn || filters.company || filters.municipality || filters.source || filters.processing ||
      filters.candidate || filters.dateFrom || filters.dateTo || filters.watchlist !== undefined,
  );
}

export function pageCount(total: number) {
  return Math.max(1, Math.ceil(total / EVENTS_PAGE));
}

/** Plain value of an event: «5 МВт», «120 вакансий» — or nothing when the source gave none. */
export function eventValue(value: number | null, unit: string | null) {
  if (value === null) return null;
  return `${value.toLocaleString("ru")}${unit ? ` ${unit}` : ""}`;
}
