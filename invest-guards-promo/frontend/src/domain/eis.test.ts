import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { EisNotices } from "../components/EisPanel";

it.each(["44", "223"])("shows the buyer and notice link for %s-ФЗ", (law) => {
  const url = "https://zakupki.gov.ru/notice?regNumber=00000000001";
  const item = { id: 1, title: "Строительство цеха", companyName: "ООО «Тестовый завод»",
    eventDate: "2026-12-15", externalId: `${law}:notice:00000000001`, url };
  const html = renderToStaticMarkup(createElement(EisNotices, { items: [item] }));
  for (const value of [item.title, item.companyName, "2026", `${law}-ФЗ № 00000000001`, `href="${url}"`]) {
    expect(html).toContain(value);
  }
});

it("shows an empty state without inventing notices", () => {
  expect(renderToStaticMarkup(createElement(EisNotices, { items: [] }))).toContain("Подходящих извещений пока нет");
});
