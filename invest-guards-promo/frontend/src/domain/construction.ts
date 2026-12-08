// Objects of the expertise register (ЕГРЗ): pure helpers for the block on the sources page.
import { plural } from "./imports";
import { formatDay } from "./land";
import type { ConstructionConclusion, ConstructionFilters, ConstructionProject, ConstructionStats } from "./models";

export const resultBadge: Record<string, string> = { positive: "status-approved", negative: "status-rejected" };
export const resultOptions = [
  { id: "", label: "Любой результат" },
  { id: "positive", label: "Положительное" },
  { id: "negative", label: "Отрицательное" },
] as const;
// The default view leaves housing out: it is context, not an investment signal.
export const SCORED = "scored";
export const RESIDENTIAL = "residential";
export const REPEAT = "repeat";

/** Who builds: an organisation by name and INN, an entrepreneur or a person only by kind. */
export function developerText(project: Pick<ConstructionProject, "developerKind" | "developerKindTitle" | "developerName" | "developerInn">) {
  if (project.developerKind === "legal" || project.developerKind === "public") {
    const name = project.developerName ?? project.developerKindTitle;
    return project.developerInn ? `${name}, ИНН ${project.developerInn}` : `${name} (ИНН не указан)`;
  }
  return project.developerKindTitle;
}

/** Why the object gives no company signal, null when it may. */
export function contextReason(project: Pick<ConstructionProject, "scored" | "developerKind" | "developerInn">) {
  if (!project.scored) return "жильё: не в сигналах";
  if (project.developerKind === "public") return "застройщик — орган власти или учреждение";
  if (project.developerKind === "entrepreneur" || project.developerKind === "person") return "застройщик — ИП или физлицо";
  if (!project.developerInn) return "нет ИНН застройщика";
  return null;
}

/** Short facts of an object for the table. */
export function projectFacts(project: ConstructionProject) {
  const first = formatDay(project.firstConclusionOn);
  const last = formatDay(project.lastConclusionOn);
  return {
    use: [project.objectClassTitle, project.functionalPurpose].filter(Boolean).join(" · "),
    place: project.municipality ?? "Муниципалитет не определён",
    address: project.address,
    developer: developerText(project),
    conclusions:
      project.conclusionCount > 1
        ? `${plural(project.conclusionCount, ["заключение", "заключения", "заключений"])}, повторная экспертиза`
        : "Одно заключение",
    dates: first && last && first !== last ? `${first} — ${last}` : (last ?? first),
    context: contextReason(project),
  };
}

/** One line of a conclusion in the object's history. */
export function conclusionLine(conclusion: ConstructionConclusion) {
  return [
    `${conclusion.resultTitle} заключение`,
    conclusion.expertiseFormTitle?.toLowerCase(),
    conclusion.expertiseObjectTitle?.toLowerCase(),
    conclusion.isRepeat ? "повторно" : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** Lines for the source card: objects, conclusions and their results. */
export function constructionSummary(stats: ConstructionStats) {
  const lines = [
    `${plural(stats.projects, ["объект", "объекта", "объектов"])}, ${plural(stats.conclusions, ["заключение", "заключения", "заключений"])}`,
    `Положительных ${stats.positive}, отрицательных ${stats.negative}, с повторной экспертизой ${stats.repeats}`,
    `С ИНН застройщика ${stats.withInn}, жильё ${stats.residential} (не в сигналах)`,
  ];
  return lines;
}

/** Filters of the block: the use select holds a class code, "scored" (all but housing) or "" (everything). */
export function constructionFilters(use: string, result: string, repeat: boolean, q: string, offset = 0, limit = 20): ConstructionFilters {
  return {
    ...(use === SCORED ? { scored: true } : use ? { objectClass: use } : {}),
    ...(result === "positive" || result === "negative" ? { result } : {}),
    ...(repeat ? { repeat: true } : {}),
    ...(q.trim() ? { q: q.trim() } : {}),
    limit,
    offset,
  };
}
