import { describe, expect, it } from "vitest";
import { candidateSchema, watchlistOrgSchema } from "./models";
import { filterCandidates } from "./selectors";
import { countOrganisations, decodeCsv, displayDay, filterWatchlist, organisationCount, watchlistHint } from "./watchlist";
import { cardProps } from "../services/analytics";

// Synthetic organisations only: INNs with region code 00.
const header = "№;Раздел;Наименование организации;ИНН\r\n1;Тестовый раздел;ООО «Тестовый завод»;0000001011\r\n";

describe("watchlist helpers", () => {
  it("decodes CSV saved as UTF-8, UTF-8 with BOM, Windows-1251 and UTF-16", () => {
    const utf8 = new TextEncoder().encode(header);
    expect(decodeCsv(utf8)).toEqual({ text: header, encoding: "utf-8" });
    expect(decodeCsv(new Uint8Array([0xef, 0xbb, 0xbf, ...utf8])).text).toBe(header);
    // «ИНН;Тест» in Windows-1251
    const cp1251 = new Uint8Array([0xc8, 0xcd, 0xcd, 0x3b, 0xd2, 0xe5, 0xf1, 0xf2]);
    expect(decodeCsv(cp1251.buffer)).toEqual({ text: "ИНН;Тест", encoding: "windows-1251" });
    const utf16 = new Uint8Array([0xff, 0xfe, ...[..."ИНН"].flatMap((c) => [c.charCodeAt(0) & 0xff, c.charCodeAt(0) >> 8])]);
    expect(decodeCsv(utf16)).toEqual({ text: "ИНН", encoding: "utf-16" });
  });
  it("filters by name, INN and section, keeping the list order", () => {
    const items = [
      watchlistOrgSchema.parse({ inn: "0000001011", name: "АО «Тестовый станкозавод»", section: "Машины" }),
      watchlistOrgSchema.parse({ inn: "0000001029", name: "ООО «Пример-Энерго»", section: "Энергия" }),
      watchlistOrgSchema.parse({ inn: "000000010432", name: "Филиал «Тестовая ТЭЦ»", section: "Энергия" }),
    ];
    expect(filterWatchlist(items, { query: "", section: "Энергия" }).map((i) => i.inn)).toEqual(["0000001029", "000000010432"]);
    expect(filterWatchlist(items, { query: "  СТАНКО ", section: "all" }).map((i) => i.inn)).toEqual(["0000001011"]);
    expect(filterWatchlist(items, { query: "10432", section: "all" })).toHaveLength(1);
    expect(filterWatchlist(items, { query: "станко", section: "Энергия" })).toHaveLength(0);
  });
  it("counts organisations, not INNs", () => {
    const items = [
      watchlistOrgSchema.parse({ inn: "0000001011", orgId: 1, name: "АО «Тестовый станкозавод»" }),
      watchlistOrgSchema.parse({ inn: "0000001029", orgId: 2, name: "ООО «Пример-Энерго»" }),
      watchlistOrgSchema.parse({ inn: "0000001037", orgId: 2, name: "ООО «Пример-Энерго»" }),
    ];
    expect(countOrganisations(items)).toBe(2);
    expect(countOrganisations(filterWatchlist(items, { query: "пример", section: "all" }))).toBe(1);
    expect(countOrganisations(items.map(({ orgId: _, ...item }) => item))).toBe(3);
  });
  it("explains the mark and pluralises", () => {
    expect(watchlistHint({ name: "Тест", section: "Энергия", match: "inn" })).toBe("Энергия");
    expect(watchlistHint({ name: "Тест", section: null, match: "name" })).toBe("Перечень министерства · совпадение по названию, проверьте ИНН");
    expect([organisationCount(1), organisationCount(3), organisationCount(12), organisationCount(250)]).toEqual([
      "1 организация", "3 организации", "12 организаций", "250 организаций",
    ]);
    expect(displayDay(null)).toBe("—");
    expect(displayDay("2026-12-01")).toContain("2026");
  });
  it("filters the queue and sends only a flag to analytics", () => {
    const base = {
      initials: "ТЗ", sector: "Тест", city: "Ревда", signalType: "Тест", signal: "Тест", source: "Тест", sourceDate: "1 дек",
      score: 70, urgency: "medium", urgencyLabel: "Средняя", status: "new", owner: "Не назначен", amount: "—", stage: "—",
      summary: "", factors: {}, recommendation: "", rationale: "", evidence: [],
    };
    const listed = candidateSchema.parse({ ...base, id: "INV-1", company: "Тест", watchlist: { name: "ООО «Тестовый завод»", section: "Секрет", match: "inn" } });
    const plain = candidateSchema.parse({ ...base, id: "INV-2", company: "Другая" });
    const filters = { query: "", status: "all" as const, sector: "all", sort: "score-desc" as const };
    expect(filterCandidates([listed, plain], { ...filters, watchlist: true }).map((c) => c.id)).toEqual(["INV-1"]);
    expect(filterCandidates([listed, plain], filters)).toHaveLength(2);
    const props = cardProps(listed);
    expect(props.watchlist).toBe(true);
    expect(cardProps(plain).watchlist).toBe(false);
    expect(JSON.stringify(props)).not.toMatch(/Тестовый завод|Секрет/);
  });
});
