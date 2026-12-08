import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { LandLotHistory, LandLotTable } from "../components/LandLotsPanel";
import { landLotQuery } from "../services/repository";
import { formatArea, formatPrice, landStatusOptions, landSummary, lotFacts, lotFilters, winnerText, yearsText } from "./land";
import { eventDetailSchema, landLotDetailSchema, landLotSchema, sourceSchema } from "./models";

// Synthetic lots only: organisations and INNs with region code 00.
const lot = landLotSchema.parse({
  id: 7,
  sourceId: "torgi",
  noticeNumber: "21000000010000000001",
  lotNumber: 1,
  noticeVersion: 2,
  title: "Земельный участок под склад",
  biddingType: "Аренда и продажа земельных участков",
  biddingForm: "Электронный аукцион",
  dealType: "lease",
  dealTitle: "Аренда",
  propertyType: "land",
  propertyTitle: "Земельный участок",
  vriCode: "6.9",
  vriText: "Склады",
  landUseClass: "industrial",
  landUseTitle: "Производство и склады",
  scored: true,
  municipality: "Первоуральск",
  address: "обл. Свердловская, г. Первоуральск, ул. Тестовая, з/у 1",
  cadastralNumber: "66:58:0000000:101",
  areaM2: 42000,
  startPrice: 1250000,
  priceUnit: "₽/год",
  leaseYears: 10,
  publishedAt: "2026-12-05T05:00:00+00:00",
  bidEndAt: "2027-01-20T10:00:00+00:00",
  status: "awarded",
  statusTitle: "Определён победитель",
  winnerKind: "legal",
  winnerName: "ООО «Тестовый завод»",
  winnerInn: "0000001011",
  finalPrice: 1900000,
  url: "https://torgi.gov.ru/new/public/notices/view/21000000010000000001",
  firstSeenAt: "2026-12-08T06:00:00+00:00",
  updatedAt: "2026-12-08T06:00:00+00:00",
});

describe("land lots", () => {
  it("formats area, price and term", () => {
    expect(formatArea(42000)).toBe("4,2 га");
    expect(formatArea(120.5)).toBe("120,5 м²");
    expect(formatArea(null)).toBeNull();
    expect(formatPrice(45000, "₽/мес")).toBe("45 000 ₽/мес");
    expect(formatPrice(null)).toBeNull();
    expect(yearsText(10)).toBe("10 лет");
    expect(yearsText(2)).toBe("2 года");
    expect(yearsText(5.5)).toBe("5,5 года");
  });

  it("names only a legal winner", () => {
    expect(winnerText(lot)).toBe("ООО «Тестовый завод», ИНН 0000001011");
    expect(winnerText({ ...lot, winnerKind: "person", winnerName: null, winnerInn: null })).toBe("Физлицо или ИП: сведения не сохраняются");
    expect(winnerText({ ...lot, winnerKind: "none" })).toBe("Торги не состоялись");
    expect(winnerText({ ...lot, winnerKind: null })).toBeNull();
  });

  it("builds facts, summary and filters", () => {
    const facts = lotFacts(lot);
    expect(facts.what).toBe("Земельный участок · аренда");
    expect(facts.use).toBe("Производство и склады · ВРИ 6.9 Склады");
    expect(facts.price).toBe("1 900 000 ₽/год");
    expect(facts.priceLabel).toBe("итоговая цена");
    expect(facts.until).toBeNull();
    expect(facts.auction).toBeNull();
    expect(lotFacts({ ...lot, status: "published", finalPrice: null }).until).toMatch(/^заявки до /);
    expect(lotFacts({ ...lot, status: "published", auctionAt: "2027-01-21T04:00:00+00:00" }).auction).toMatch(/^торги 21 янв/);
    expect(lotFacts({ ...lot, auctionAt: "2027-01-21T04:00:00+00:00", auctionEndAt: "2027-01-21T06:30:00+00:00" }).auction).toMatch(
      /^торги прошли 21 янв/,
    );
    expect(landStatusOptions.find((option) => option.id === "finished")?.label).toBe("Торги не состоялись");
    expect(landSummary({ lots: 21, open: 5, industrial: 3, commercial: 4, residential: 9, awarded: 6, withInn: 2, contracts: 1, cancelled: 0 })).toEqual([
      "21 лот, открыто 5",
      "Производство 3, коммерция 4, жилая застройка 9 (не в сигналах)",
      "Победителей-юрлиц 2, договоров 1",
    ]);
    expect(lotFilters("scored", "", "", " ")).toEqual({ scored: true, limit: 20, offset: 0 });
    expect(lotFilters("residential", "awarded", "land", "66:41", 20)).toEqual({
      landClass: "residential", status: "awarded", property: "land", q: "66:41", limit: 20, offset: 20,
    });
    expect(landLotQuery({ scored: true, q: " 66:41 ", limit: 20, offset: 0 })).toBe("?q=66%3A41&scored=true&limit=20&offset=0");
    expect(landLotQuery({})).toBe("");
  });

  it("accepts new statuses, older backends and the lot of an event", () => {
    expect(landLotSchema.parse({ ...lot, status: "suspended", statusTitle: "Приостановлен" }).status).toBe("suspended");
    expect(lot.auctionAt).toBeNull();
    expect(landLotSchema.parse({ ...lot, regionCode: "66" }).regionCode).toBe("66");
    const source = { id: "torgi", name: "ГИС Торги", category: "Земля", schedule: "Каждые 6 часов", documents: 0, lastRun: "—", status: "active", share: 0 };
    expect(sourceSchema.parse(source).land).toBeNull();
    expect(sourceSchema.parse({ ...source, land: { lots: 3 } }).land?.lots).toBe(3);
    const event = {
      id: 1, sourceId: "torgi", externalId: "x", type: "land_lot_awarded", typeTitle: "Определён победитель торгов", category: "site",
      title: "t", companyName: null, inn: null, ogrn: null, municipality: null, address: null, cadastralNumber: null, latitude: null,
      longitude: null, locationPrecision: null, eventDate: null, status: null, value: null, valueUnit: null, url: null, collectedAt: "",
      updatedAt: "", lastSeenAt: "", processingStatus: "linked", processingReason: null, sourceCompanyId: null, raw: {}, duplicateOf: null,
      links: [], versions: [],
    };
    expect(eventDetailSchema.parse(event).lot).toBeNull();
    expect(eventDetailSchema.parse({ ...event, lot }).lot?.winnerInn).toBe("0000001011");
  });

  it("renders the table and the history of a lot", () => {
    const detail = landLotDetailSchema.parse({
      ...lot,
      events: [
        { id: 1, type: "land_lot_published", typeTitle: "Опубликован лот торгов", stage: "published", title: "t", eventDate: "2026-12-05",
          status: "Опубликован", companyName: null, inn: null, processingStatus: "context", url: null },
        { id: 2, type: "land_lot_awarded", typeTitle: "Определён победитель торгов", stage: "result", title: "t", eventDate: "2026-12-07",
          status: "Определён победитель", companyName: "ООО «Тестовый завод»", inn: "0000001011", processingStatus: "linked", url: null },
      ],
    });
    const table = renderToStaticMarkup(createElement(LandLotTable, { lots: [lot, { ...lot, id: 8, scored: false }], open: detail, opening: null, onToggle: () => {} }));
    expect(table).toContain("Земельный участок под склад");
    expect(table).toContain("4,2 га");
    expect(table).toContain("Извещение 21000000010000000001, лот 1");
    expect(table).toContain("не в сигналах");
    expect(table).toContain('aria-expanded="true"');
    const history = renderToStaticMarkup(createElement(LandLotHistory, { lot: detail }));
    expect(history).toContain("Связано с карточкой");
    expect(history).toContain("Контекст");
    expect(history).toContain("ООО «Тестовый завод», ИНН 0000001011");
  });
});
