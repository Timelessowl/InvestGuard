import { plural } from "./imports";
import {
  confidenceLabels,
  processingLabels,
  statusSchema,
  type Candidate,
  type CandidateStatus,
  type Confidence,
  type SourceEvent,
} from "./models";

export const projectsLabel = (count: number) => plural(count, ["проект", "проекта", "проектов"]);
export const signalsLabel = (count: number) => plural(count, ["сигнал", "сигнала", "сигналов"]);

/** Company page by INN: the page opens the company when exactly one has it. */
export function companyLink(inn: string) {
  return `/companies?inn=${encodeURIComponent(inn)}`;
}

/** Cards of one legal entity in the queue, by INN: the company's projects. */
export function projectsByInn(candidates: Pick<Candidate, "id" | "inn">[]): Map<string, string[]> {
  const result = new Map<string, string[]>();
  for (const candidate of candidates) {
    if (candidate.inn) result.set(candidate.inn, [...(result.get(candidate.inn) ?? []), candidate.id]);
  }
  return result;
}

export function asStatus(value: string): CandidateStatus {
  const parsed = statusSchema.safeParse(value);
  return parsed.success ? parsed.data : "new";
}

export interface Placement {
  tone: "project" | "suggested" | "waiting" | "other";
  label: string;
  cards: { id: string; note: string }[];
  reason: string | null;
}

/** Where a company's event stands: in which project, offered to one, or why it is not in a project yet. */
export function eventPlacement(event: Pick<SourceEvent, "candidates" | "processingStatus" | "processingReason">): Placement {
  const strong = event.candidates.filter((link) => link.confidence !== "manual_review");
  const offered = event.candidates.filter((link) => link.confidence === "manual_review");
  const note = (confidence: string) => confidenceLabels[confidence as Confidence] ?? confidence;
  if (strong.length) {
    return { tone: "project", label: "В проекте", cards: strong.map((link) => ({ id: link.id, note: note(link.confidence) })), reason: null };
  }
  if (offered.length) {
    return { tone: "suggested", label: "Предложено к проекту", cards: offered.map((link) => ({ id: link.id, note: "ждёт решения аналитика" })), reason: event.processingReason };
  }
  if (event.processingStatus === "waiting") {
    return { tone: "waiting", label: "Ждёт второго признака", cards: [], reason: event.processingReason };
  }
  return { tone: "other", label: processingLabels[event.processingStatus], cards: [], reason: event.processingReason };
}
