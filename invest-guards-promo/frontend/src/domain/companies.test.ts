import { describe, expect, it } from "vitest";
import { asStatus, companyLink, eventPlacement, projectsByInn, projectsLabel, signalsLabel } from "./companies";
import { organizationQuery } from "../services/repository";

describe("companies", () => {
  it("groups the queue cards of one legal entity by INN", () => {
    const groups = projectsByInn([
      { id: "INV-0001", inn: "0000001011" },
      { id: "INV-0002", inn: null },
      { id: "INV-0003", inn: "0000001011" },
      { id: "INV-0004", inn: "0000002029" },
    ]);
    expect(groups.get("0000001011")).toEqual(["INV-0001", "INV-0003"]);
    expect(groups.get("0000002029")).toEqual(["INV-0004"]);
    expect(groups.size).toBe(2);
  });

  it("says where a company's signal stands", () => {
    const base = { processingStatus: "linked" as const, processingReason: null };
    expect(eventPlacement({ ...base, candidates: [{ id: "INV-0001", confidence: "confirmed" }, { id: "INV-0002", confidence: "manual_review" }] }))
      .toEqual({ tone: "project", label: "В проекте", cards: [{ id: "INV-0001", note: "Подтверждено" }], reason: null });
    const offered = eventPlacement({ processingStatus: "review", processingReason: "Проверьте площадку", candidates: [{ id: "INV-0002", confidence: "manual_review" }] });
    expect([offered.tone, offered.cards.map((card) => card.id), offered.reason]).toEqual(["suggested", ["INV-0002"], "Проверьте площадку"]);
    expect(eventPlacement({ processingStatus: "waiting", processingReason: "категорий 1 из 2", candidates: [] }).label).toBe("Ждёт второго признака");
    expect(eventPlacement({ processingStatus: "context", processingReason: null, candidates: [] })).toMatchObject({ tone: "other", label: "Контекст" });
  });

  it("builds links, labels and queries", () => {
    expect(companyLink("0000001011")).toBe("/companies?inn=0000001011");
    expect([projectsLabel(1), projectsLabel(2), projectsLabel(5), signalsLabel(21)]).toEqual(["1 проект", "2 проекта", "5 проектов", "21 сигнал"]);
    expect(asStatus("approved")).toBe("approved");
    expect(asStatus("merged")).toBe("new");
    expect(organizationQuery({ q: "  завод ", withProjects: true, limit: 50 })).toBe("?q=%D0%B7%D0%B0%D0%B2%D0%BE%D0%B4&withProjects=true&limit=50");
    expect(organizationQuery({ withProjects: false })).toBe("");
  });
});
