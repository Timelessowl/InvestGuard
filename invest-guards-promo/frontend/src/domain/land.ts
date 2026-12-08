// Auction lots of land and real estate (ГИС Торги): pure helpers for the block on the sources page.
import { plural } from "./imports";
import type { LandLot, LandLotFilters, LandStats } from "./models";

export const landStatusBadge: Record<string, string> = {
  published: "status-new",
  cancelled: "status-exported",
  finished: "status-exported",
  awarded: "status-approved",
  contract: "status-approved",
};
export const landStatusOptions = [
  { id: "", label: "Любой статус" },
  { id: "published", label: "Опубликован" },
  { id: "awarded", label: "Определён победитель" },
  { id: "contract", label: "Заключён договор" },
  { id: "finished", label: "Торги не состоялись" },
  { id: "cancelled", label: "Отменён" },
] as const;
// The default view leaves residential lots out: they are context, not investment signals.
export const SCORED = "scored";
export const RESIDENTIAL = "residential";

const number = (value: number, digits = 0) =>
  value.toLocaleString("ru", { maximumFractionDigits: digits, minimumFractionDigits: 0 }).replace(/ /g, " ");

/** Square metres below a hectare, hectares from one. */
export function formatArea(m2: number | null) {
  if (m2 === null || !Number.isFinite(m2) || m2 <= 0) return null;
  return m2 >= 10000 ? `${number(m2 / 10000, 2)} га` : `${number(m2, 1)} м²`;
}

export function formatPrice(value: number | null, unit: string | null = "₽") {
  if (value === null || !Number.isFinite(value)) return null;
  return `${number(value, 2)} ${unit || "₽"}`;
}

export function formatDay(iso: string | null) {
  if (!iso) return null;
  const day = new Date(iso);
  return Number.isNaN(day.getTime()) ? null : day.toLocaleDateString("ru", { day: "numeric", month: "short", year: "numeric" });
}

/** Who won or signed: a legal entity by name and INN, anyone else only by kind. */
export function winnerText(lot: Pick<LandLot, "winnerKind" | "winnerName" | "winnerInn" | "status">) {
  switch (lot.winnerKind) {
    case "legal":
      return `${lot.winnerName ?? "Юрлицо"}${lot.winnerInn ? `, ИНН ${lot.winnerInn}` : ""}`;
    case "entrepreneur":
    case "person":
      return "Физлицо или ИП: сведения не сохраняются";
    case "unknown":
      return "Юрлицо с ИНН не указано";
    case "none":
      return "Торги не состоялись";
    default:
      return null;
  }
}

export function yearsText(years: number) {
  const rounded = Math.round(years * 10) / 10;
  return Number.isInteger(rounded) ? plural(rounded, ["год", "года", "лет"]) : `${number(rounded, 1)} года`;
}

/** Short facts of a lot for the table: what, how, where, how much. */
export function lotFacts(lot: LandLot) {
  return {
    what: `${lot.propertyTitle} · ${lot.dealTitle.toLowerCase()}`,
    use: [lot.landUseTitle, lot.vriCode || lot.vriText ? `ВРИ ${[lot.vriCode, lot.vriText].filter(Boolean).join(" ")}` : null]
      .filter(Boolean)
      .join(" · "),
    place: lot.municipality ?? "Муниципалитет не определён",
    where: [lot.cadastralNumber, lot.address].filter(Boolean).join(" · "),
    size: formatArea(lot.areaM2),
    price: formatPrice(lot.finalPrice ?? lot.startPrice, lot.priceUnit),
    priceLabel: lot.finalPrice !== null ? "итоговая цена" : "начальная цена",
    term: lot.leaseYears ? yearsText(lot.leaseYears) : null,
    until: lot.status === "published" && lot.bidEndAt ? `заявки до ${formatDay(lot.bidEndAt)}` : null,
    auction: lot.auctionEndAt
      ? `торги прошли ${formatDay(lot.auctionEndAt)}`
      : lot.status === "published" && lot.auctionAt
        ? `торги ${formatDay(lot.auctionAt)}`
        : null,
  };
}

/** Lines for the source card: lots, their use and outcomes. */
export function landSummary(stats: LandStats) {
  const lines = [
    `${plural(stats.lots, ["лот", "лота", "лотов"])}, открыто ${stats.open}`,
    `Производство ${stats.industrial}, коммерция ${stats.commercial}, жилая застройка ${stats.residential} (не в сигналах)`,
    `Победителей-юрлиц ${stats.withInn}, договоров ${stats.contracts}`,
  ];
  if (stats.cancelled) lines.push(`Отменено ${stats.cancelled}`);
  return lines;
}

/** Filters of the block: the use select holds a class code, "scored" (all but residential) or "" (everything). */
export function lotFilters(use: string, status: string, property: string, q: string, offset = 0, limit = 20): LandLotFilters {
  return {
    ...(use === SCORED ? { scored: true } : use ? { landClass: use } : {}),
    ...(status ? { status } : {}),
    ...(property ? { property } : {}),
    ...(q.trim() ? { q: q.trim() } : {}),
    limit,
    offset,
  };
}
