// Important organisations list: pure helpers for the page, the queue and the card.
import type { WatchlistMark, WatchlistOrg } from "./models";

export const WATCHLIST_MAX_BYTES = 2 * 1024 * 1024;
export const WATCHLIST_LABEL = "Важная организация";

/** Hint for the mark: the list section, and a warning when only the name matched. */
export function watchlistHint(mark: WatchlistMark) {
  const parts = [mark.section ?? "Перечень министерства"];
  if (mark.match === "name") parts.push("совпадение по названию, проверьте ИНН");
  return parts.join(" · ");
}

/** CSV text from a file as Excel may have saved it: UTF-8 (with or without BOM), UTF-16 with BOM, otherwise Windows-1251. */
export function decodeCsv(buffer: ArrayBuffer | Uint8Array): { text: string; encoding: string } {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  if (bytes[0] === 0xff && bytes[1] === 0xfe) return { text: new TextDecoder("utf-16le").decode(bytes), encoding: "utf-16" };
  if (bytes[0] === 0xfe && bytes[1] === 0xff) return { text: new TextDecoder("utf-16be").decode(bytes), encoding: "utf-16" };
  try {
    return { text: new TextDecoder("utf-8", { fatal: true }).decode(bytes), encoding: "utf-8" };
  } catch {
    return { text: new TextDecoder("windows-1251").decode(bytes), encoding: "windows-1251" };
  }
}

const fold = (value: string) => value.toLocaleLowerCase("ru").replaceAll("ё", "е");

export interface WatchlistFilters {
  query: string;
  section: string;
}

/** Search by name or INN, filter by list section; the list order is kept. */
export function filterWatchlist(items: WatchlistOrg[], filters: WatchlistFilters) {
  const query = fold(filters.query.trim());
  return items.filter(
    (item) =>
      (filters.section === "all" || item.section === filters.section) &&
      (!query || fold(item.name).includes(query) || item.inn.includes(query)),
  );
}

/** Organisations among list rows: a row per INN, several INNs of one organisation share orgId. */
export function countOrganisations(items: WatchlistOrg[]) {
  return new Set(items.map((item) => item.orgId ?? item.inn)).size;
}

export function organisationCount(count: number) {
  const mod100 = count % 100;
  const mod10 = count % 10;
  const word =
    mod100 >= 11 && mod100 <= 14
      ? "организаций"
      : mod10 === 1
        ? "организация"
        : mod10 >= 2 && mod10 <= 4
          ? "организации"
          : "организаций";
  return `${count} ${word}`;
}

export function displayDay(iso: string | null) {
  if (!iso) return "—";
  const day = new Date(`${iso.slice(0, 10)}T00:00:00`);
  return Number.isNaN(day.getTime()) ? iso : day.toLocaleDateString("ru", { day: "numeric", month: "short", year: "numeric" });
}
