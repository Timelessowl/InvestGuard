import { describe, expect, it } from "vitest";
import {
  dayLabel, historyLine, invalidCadastral, mergeOptions, normalizeCardId, parseLines, projectForm, projectPatch, selectionKey, splitPlan,
  stageReason,
} from "./projects";
import type { RelatedProjects } from "./models";

const card = { id: "INV-0300", city: "Ревда", inn: null, stage: "Анонс", project: null };
const item = (eventId: number | null, url: string | null = null) => ({ eventId, url });

describe("project helpers", () => {
  it("reads textarea lines and checks cadastral numbers", () => {
    expect(parseLines(" а \n\nб\r\nа ")).toEqual(["а", "б"]);
    expect(invalidCadastral(["66:41:0204016:15", "66:41:1:1", "не номер"])).toEqual(["66:41:1:1", "не номер"]);
  });
  it("selects events by id and news by URL; notes cannot move", () => {
    expect(selectionKey(item(5))).toBe("event:5");
    expect(selectionKey(item(null, "https://e1.ru/1"))).toBe("url:https://e1.ru/1");
    expect(selectionKey(item(null))).toBeNull();
  });
  it("plans a split and refuses an empty or a total one", () => {
    const timeline = [item(1), item(2), item(null, "https://e1.ru/1"), item(null)];
    expect(splitPlan(timeline, new Set()).problem).toMatch(/Отметьте/);
    const plan = splitPlan(timeline, new Set(["event:2", "url:https://e1.ru/1"]), "  Склад  ", "INV-0301");
    expect(plan.request).toEqual({ eventIds: [2], evidenceUrls: ["https://e1.ru/1"], reason: "Склад", targetId: "INV-0301" });
    // The municipality is for a new card only; an existing card keeps its own.
    expect(splitPlan(timeline, new Set(["event:2"]), "", undefined, " Серов ").request).toEqual({ eventIds: [2], evidenceUrls: [], city: "Серов" });
    expect(splitPlan(timeline, new Set(["event:2"]), "", "INV-0301", "Серов").request?.city).toBeUndefined();
    const everything = splitPlan([item(1), item(2)], new Set(["event:1", "event:2"]));
    expect(everything.request).toBeNull();
    expect(everything.problem).toMatch(/ничего не останется/);
  });
  it("sends only changed project fields and refuses bad values", () => {
    const form = projectForm(card);
    expect(projectPatch(card, form)).toEqual({ patch: null, problem: "Изменений нет." });
    expect(projectPatch(card, { ...form, inn: "123" }).problem).toMatch(/10 или 12 цифр/);
    expect(projectPatch(card, { ...form, cadastralNumbers: "66:41:1" }).problem).toMatch(/66:41:1/);
    const changed = projectPatch(card, { ...form, inn: "0000001011", objectName: " Цех ", cadastralNumbers: "66:41:0204016:15\n",
      stage: "Строительство", reason: "Из выписки" });
    expect(changed.patch).toEqual({ inn: "0000001011", objectName: "Цех", cadastralNumbers: ["66:41:0204016:15"],
      stage: "Строительство", reason: "Из выписки" });
    const withProject = { ...card, project: { projectType: "Новый объект", objectName: null, addresses: ["г. Ревда, ул. Тестовая, 1"],
      cadastralNumbers: [] } };
    expect(projectForm(withProject).addresses).toBe("г. Ревда, ул. Тестовая, 1");
    expect(projectPatch(withProject, { ...projectForm(withProject), projectType: "" }).patch).toEqual({ projectType: "" });
    expect(projectPatch(card, { ...form, city: " Серов " }).patch).toEqual({ city: "Серов" });
    const unknown = { ...card, city: "Не указан" };
    expect(projectForm(unknown).city).toBe("");
    expect(projectPatch(unknown, projectForm(unknown)).problem).toBe("Изменений нет.");
  });
  it("offers merge candidates without the card itself, exported ones and other legal entities", () => {
    const project = (id: string, status = "new", inn: string | null = null) => ({ id, company: "Тест", city: "Ревда", stage: "Анонс", status,
      inn, projectType: null, events: 0, reason: "Тот же ИНН", signal: "" });
    const related: RelatedProjects = { organization: null, projects: [project("INV-0301"), project("INV-0302", "exported")],
      nameMatches: [project("INV-0301"), project("INV-0300"), project("INV-0303")], events: [], organizationMatches: [] };
    expect(mergeOptions(card, related).map((option) => option.id)).toEqual(["INV-0301", "INV-0303"]);
    expect(mergeOptions(card, null)).toEqual([]);
    // Same name, another INN: the API refuses the merge, so the button is not offered; a card without an INN still is.
    const withInn = { ...card, inn: "0000001011" };
    const names: RelatedProjects = { organization: null, projects: [project("INV-0301", "new", "0000001011")],
      nameMatches: [project("INV-0304", "new", "0000002029"), project("INV-0305")], events: [], organizationMatches: [] };
    expect(mergeOptions(withInn, names).map((option) => option.id)).toEqual(["INV-0301", "INV-0305"]);
  });
  it("normalises typed card numbers", () => {
    expect(normalizeCardId(" inv-0254 ")).toBe("INV-0254");
    expect(normalizeCardId("254")).toBe("INV-0254");
    expect(normalizeCardId("карточка")).toBeNull();
  });
  it("writes readable history lines and stage reasons", () => {
    expect(historyLine({ action: "status", title: "Статус", fromValue: "new", toValue: "review" })).toBe("Статус: Новый → На проверке");
    expect(historyLine({ action: "event_linked", title: "Связано событие", fromValue: null, toValue: "probable" }))
      .toBe("Связано событие: Вероятно");
    expect(historyLine({ action: "event_unlinked", title: "Событие отделено", fromValue: "confirmed", toValue: null }))
      .toBe("Событие отделено (было: Подтверждено)");
    expect(historyLine({ action: "merged", title: "Присоединена карточка", fromValue: null, toValue: null })).toBe("Присоединена карточка");
    expect(historyLine({ action: "created", title: "Карточка создана", fromValue: null, toValue: "events" }))
      .toBe("Карточка создана: из событий источников");
    expect(historyLine({ action: "event_linked", title: "Связано событие", fromValue: null, toValue: "confirmed", eventTitle: "Заявка" }))
      .toBe("Связано событие «Заявка»: Подтверждено");
    expect(dayLabel(null)).toBe("дата не указана");
    expect(dayLabel("2026-12-05")).toMatch(/2026/);
    expect(dayLabel("вчера")).toBe("вчера");
    expect(stageReason(null)).toBeNull();
    const entry = { id: 1, cardId: "INV-0300", at: "", actor: "system", action: "stage", title: "Стадия", eventId: null, otherId: null,
      eventTitle: null };
    const own = { id: "INV-0300", stage: "Подготовка" };
    expect(stageReason({ ...own, stageChanges: [{ ...entry, fromValue: "Анонс", toValue: "Подготовка", reason: "Событие «Участок»" }] }))
      .toBe("Событие «Участок»");
    expect(stageReason({ ...own, stageChanges: [{ ...entry, fromValue: "Анонс", toValue: "Подготовка", reason: null }] })).toBe("Анонс → Подготовка");
    // A merged card's later move is its own story: the reason is the move of this card to its current stage.
    const merged = { ...entry, cardId: "INV-0301", fromValue: "Анонс", toValue: "Проектирование", reason: "Участок в Серове" };
    expect(stageReason({ ...own, stageChanges: [{ ...entry, fromValue: "Анонс", toValue: "Подготовка", reason: "Своё" }, merged] }))
      .toBe("Своё");
    expect(stageReason({ ...own, stageChanges: [merged] })).toBeNull();
  });
});
