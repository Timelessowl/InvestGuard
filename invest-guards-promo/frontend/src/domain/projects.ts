// Investment project block of the card: pure helpers, no React.
import {
  confidenceLabels,
  statusLabels,
  type Candidate,
  type CandidateStatus,
  type Confidence,
  type HistoryEntry,
  type ProjectHistory,
  type ProjectInfo,
  type ProjectPatch,
  type RelatedProjects,
  type SplitRequest,
  type TimelineItem,
} from "./models";

export const INN_RE = /^(\d{10}|\d{12})$/;
export const CADASTRAL_RE = /^\d{2}:\d{2}:\d{6,7}:\d+$/;

/** Lines of a textarea as a list: trimmed, without empty lines and repeats. */
export function parseLines(text: string): string[] {
  return [...new Set(text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean))];
}

export function invalidCadastral(values: string[]): string[] {
  return values.filter((value) => !CADASTRAL_RE.test(value));
}

/** Key of a timeline item for the split selection: events by id, news by URL; manual notes cannot move. */
export function selectionKey(item: Pick<TimelineItem, "eventId" | "url">): string | null {
  if (item.eventId !== null) return `event:${item.eventId}`;
  return item.url ? `url:${item.url}` : null;
}

/**
 * Split request for the selected items, or a reason why it cannot be sent: nothing selected, or nothing would stay
 * in the card (that is a merge, not a split).
 */
export function splitPlan(
  timeline: Pick<TimelineItem, "eventId" | "url">[],
  selected: Set<string>,
  reason = "",
  targetId?: string,
  city = "",
): { request: SplitRequest | null; problem: string | null } {
  const chosen = timeline.filter((item) => {
    const key = selectionKey(item);
    return key !== null && selected.has(key);
  });
  if (!chosen.length) return { request: null, problem: "Отметьте события или публикации другого проекта." };
  if (chosen.length === timeline.length) {
    return { request: null, problem: "В карточке ничего не останется: чтобы соединить карточки, используйте объединение." };
  }
  const request: SplitRequest = {
    eventIds: chosen.flatMap((item) => (item.eventId !== null ? [item.eventId] : [])),
    evidenceUrls: chosen.flatMap((item) => (item.eventId === null && item.url ? [item.url] : [])),
  };
  if (reason.trim()) request.reason = reason.trim();
  if (targetId) request.targetId = targetId;
  else if (city.trim()) request.city = city.trim();
  return { request, problem: null };
}

export interface ProjectForm {
  city: string;
  inn: string;
  projectType: string;
  objectName: string;
  addresses: string;
  cadastralNumbers: string;
  stage: string;
  reason: string;
}

/** Placeholder the backend stores when the municipality is not known. */
export const UNKNOWN_CITY = "Не указан";

export function projectForm(candidate: Pick<Candidate, "city" | "inn" | "stage" | "project">): ProjectForm {
  const project: ProjectInfo = candidate.project ?? { projectType: null, objectName: null, addresses: [], cadastralNumbers: [] };
  return {
    city: candidate.city === UNKNOWN_CITY ? "" : candidate.city,
    inn: candidate.inn ?? "",
    projectType: project.projectType ?? "",
    objectName: project.objectName ?? "",
    addresses: project.addresses.join("\n"),
    cadastralNumbers: project.cadastralNumbers.join("\n"),
    stage: candidate.stage,
    reason: "",
  };
}

const sameList = (a: string[], b: string[]) => a.length === b.length && a.every((value, index) => value === b[index]);

/** Only what changed, as the API expects; a problem instead when a value would be refused. */
export function projectPatch(
  candidate: Pick<Candidate, "city" | "inn" | "stage" | "project">,
  form: ProjectForm,
): { patch: ProjectPatch | null; problem: string | null } {
  const before = projectForm(candidate);
  const patch: ProjectPatch = {};
  if (form.city.trim() !== before.city) patch.city = form.city.trim();
  const inn = form.inn.trim();
  if (inn !== before.inn) {
    if (!INN_RE.test(inn)) return { patch: null, problem: "ИНН — 10 или 12 цифр." };
    patch.inn = inn;
  }
  if (form.projectType.trim() !== before.projectType) patch.projectType = form.projectType.trim();
  if (form.objectName.trim() !== before.objectName) patch.objectName = form.objectName.trim();
  const addresses = parseLines(form.addresses);
  if (!sameList(addresses, parseLines(before.addresses))) {
    if (addresses.some((address) => address.length < 3)) return { patch: null, problem: "Адрес слишком короткий." };
    patch.addresses = addresses;
  }
  const numbers = parseLines(form.cadastralNumbers);
  if (!sameList(numbers, parseLines(before.cadastralNumbers))) {
    const wrong = invalidCadastral(numbers);
    if (wrong.length) return { patch: null, problem: `Кадастровый номер не в формате 66:41:0000000:1: ${wrong[0]}` };
    patch.cadastralNumbers = numbers;
  }
  if (form.stage !== before.stage) patch.stage = form.stage;
  if (!Object.keys(patch).length) return { patch: null, problem: "Изменений нет." };
  if (form.reason.trim()) patch.reason = form.reason.trim();
  return { patch, problem: null };
}

export interface MergeOption {
  id: string;
  label: string;
  reason: string;
}

/**
 * Cards that can be merged into this one: other projects of the organisation first, then same-name cards. A card with
 * another INN is another legal entity: the API refuses such a merge, so it is not offered.
 */
export function mergeOptions(candidate: Pick<Candidate, "id" | "inn">, related: RelatedProjects | null): MergeOption[] {
  if (!related) return [];
  const seen = new Set([candidate.id]);
  const result: MergeOption[] = [];
  for (const project of [...related.projects, ...related.nameMatches]) {
    if (seen.has(project.id) || project.status === "exported") continue;
    if (candidate.inn && project.inn && project.inn !== candidate.inn) continue;
    seen.add(project.id);
    result.push({ id: project.id, label: `${project.id} · ${project.company} · ${project.city}`, reason: project.reason });
  }
  return result;
}

const CARD_ID_RE = /^INV-\d{1,18}$/;

export function normalizeCardId(value: string): string | null {
  const id = value.trim().toUpperCase().replace(/^(\d+)$/, (digits) => `INV-${digits.padStart(4, "0")}`);
  return CARD_ID_RE.test(id) ? id : null;
}

const originLabels: Record<string, string> = { ai: "из публикации (ИИ)", events: "из событий источников", manual: "вручную", demo: "демо" };

function readable(action: string, value: string | null): string | null {
  if (value === null) return null;
  if (action === "created") return originLabels[value] ?? value;
  if (action === "status" && value in statusLabels) return statusLabels[value as CandidateStatus];
  if ((action === "event_linked" || action === "event_unlinked" || action === "evidence") && value in confidenceLabels) {
    return confidenceLabels[value as Confidence];
  }
  return value;
}

/** One line of the change history: «Статус: Новый → На проверке», «Связано событие «Заявка»: Подтверждено». */
export function historyLine(entry: Pick<HistoryEntry, "action" | "title" | "fromValue" | "toValue"> & { eventTitle?: string | null }): string {
  const from = readable(entry.action, entry.fromValue);
  const to = readable(entry.action, entry.toValue);
  const title = entry.eventTitle ? `${entry.title} «${entry.eventTitle}»` : entry.title;
  if (from && to) return `${title}: ${from} → ${to}`;
  if (to) return `${title}: ${to}`;
  if (from) return `${title} (было: ${from})`;
  return title;
}

/** ISO date as «5 дек. 2026 г.»; anything else as is. */
export function dayLabel(iso: string | null): string {
  if (!iso) return "дата не указана";
  const moment = new Date(`${iso.slice(0, 10)}T00:00:00`);
  return Number.isNaN(moment.getTime()) ? iso : moment.toLocaleDateString("ru", { day: "numeric", month: "short", year: "numeric" });
}

/** Why the stage is what it is: the latest move of this card to its current stage (a merged card's moves do not count). */
export function stageReason(history: Pick<ProjectHistory, "id" | "stage" | "stageChanges"> | null): string | null {
  if (!history) return null;
  const last = [...history.stageChanges].reverse().find((entry) => entry.cardId === history.id && entry.toValue === history.stage);
  return last ? last.reason ?? `${last.fromValue ?? "—"} → ${last.toValue ?? "—"}` : null;
}
