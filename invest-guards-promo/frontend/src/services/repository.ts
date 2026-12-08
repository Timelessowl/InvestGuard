import { z } from "zod";
import {
  candidateSchema, chatReplySchema, collectResultSchema, constructionProjectDetailSchema, constructionProjectPageSchema,
  documentSchema, eventDetailSchema, organizationDetailSchema, organizationPageSchema, eventPageSchema, eventSchema, eventTypeSchema, importBatchDetailSchema,
  importBatchSchema, importTemplatesSchema, landLotDetailSchema, landLotPageSchema, landReferenceSchema, newSignalSchema,
  processResultSchema, projectHistorySchema, relatedProjectsSchema, sourceCheckSchema, sourceRunSchema, splitResultSchema,
  stateSchema, watchlistImportReportSchema, watchlistOverviewSchema,
  type Candidate, type ChatMessage, type ChatReply, type CollectResult, type CollectedDocument, type ConstructionFilters,
  type ConstructionProjectDetail, type ConstructionProjectPage, type DocumentStage, type EventFilters, type EventPage,
  type EventType, type ImportBatch, type ImportBatchDetail, type ImportTemplates, type LandLotDetail, type LandLotFilters,
  type LandLotPage, type LandReference, type NewSignal, type OrganizationDetail, type OrganizationFilters,
  type OrganizationPage, type ProcessResult, type ProjectHistory, type ProjectPatch,
  type RelatedProjects, type SourceCheck, type SourceEvent, type SourceEventDetail, type SourceRun, type SplitRequest,
  type WatchlistImportReport, type WatchlistOverview, type WorkspaceState,
} from "../domain/models";
import type { RowFilter } from "../domain/imports";

export type CandidatePatch = Partial<Pick<Candidate, "status" | "owner" | "nextAction">>;
export interface InvestmentRepository {
  load(): Promise<WorkspaceState>;
  create(input: NewSignal): Promise<Candidate>;
  update(id: string, patch: CandidatePatch): Promise<Candidate>;
  exportApproved(): Promise<{ csv: string; count: number; exportId: string }>;
  /** News feeds are collected at once; event sources answer queued: true and the worker collects them. */
  collectSource(id: string): Promise<CollectResult>;
  checkSource(id: string): Promise<SourceCheck>;
  sourceRuns(id: string): Promise<SourceRun[]>;
  events(filters?: EventFilters): Promise<EventPage>;
  event(id: number): Promise<SourceEventDetail>;
  candidateEvents(id: string): Promise<SourceEvent[]>;
  eventTypes(): Promise<EventType[]>;
  processPending(limit: number): Promise<ProcessResult>;
  documents(stage?: DocumentStage): Promise<CollectedDocument[]>;
  chat(messages: ChatMessage[]): Promise<ChatReply>;
  riskCheck(id: string, inn?: string, force?: boolean): Promise<Candidate>;
  /** Important organisations from the ministry list with what is known about each. */
  watchlist(): Promise<WatchlistOverview>;
  /** Replaces the whole list with the CSV text; the report names rejected lines, never their content. */
  importWatchlist(text: string): Promise<WatchlistImportReport>;
  clearWatchlist(): Promise<{ removed: number }>;
  /** Investment project: history, related projects and events, and the analyst's decisions. */
  projectHistory(id: string): Promise<ProjectHistory>;
  related(id: string): Promise<RelatedProjects>;
  updateProject(id: string, patch: ProjectPatch): Promise<Candidate>;
  mergeInto(id: string, otherId: string, reason?: string): Promise<Candidate>;
  split(id: string, request: SplitRequest): Promise<{ source: Candidate; target: Candidate }>;
  linkEvent(eventId: number, candidateId: string, options?: { reason?: string; sameOrganization?: boolean }): Promise<Candidate>;
  unlinkEvent(eventId: number, candidateId: string, reason?: string): Promise<Candidate>;
  /** Companies (legal entities by INN) with the number of projects and events. */
  organizations(filters?: OrganizationFilters): Promise<OrganizationPage>;
  organization(id: number): Promise<OrganizationDetail>;
  /** Without vacancies (vacancies: false): only the signals, the single vacancies are counted in the hiring signals. */
  organizationEvents(id: number, offset?: number, vacancies?: boolean): Promise<EventPage>;

  /** Import templates with required fields by event type, and the file limits. */
  importTemplates(): Promise<ImportTemplates>;
  imports(): Promise<ImportBatch[]>;
  importBatch(id: string, rows?: RowFilter, offset?: number): Promise<ImportBatchDetail>;
  /** Sends the file as is; the server checks it and keeps the rows aside until confirmImport. */
  uploadImport(sourceId: string, template: string, file: Blob, filename: string): Promise<ImportBatchDetail>;
  confirmImport(id: string): Promise<ImportBatchDetail>;
  cancelImport(id: string): Promise<ImportBatchDetail>;
  /** Auction lots (ГИС Торги) with their current status; residential lots only on request (scored: false). */
  landLots(filters?: LandLotFilters): Promise<LandLotPage>;
  landLot(id: number): Promise<LandLotDetail>;
  landReference(): Promise<LandReference>;
  /** Objects of the expertise register (ЕГРЗ) with their latest conclusion; housing only on request (scored: false). */
  constructionProjects(filters?: ConstructionFilters): Promise<ConstructionProjectPage>;
  constructionProject(id: number): Promise<ConstructionProjectDetail>;
  subscribe(listener: () => void): () => void;
}

export class HttpInvestmentRepository implements InvestmentRepository {
  constructor(
    private readonly baseUrl = "/api",
    private readonly fetcher: typeof fetch = (...args) => fetch(...args),
  ) {}
  private async request<T>(
    path: string, schema: z.ZodType<T>, method = "GET", body?: unknown, timeout = 15000, contentType = "application/json",
  ): Promise<T> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    const json = contentType === "application/json";
    try {
      const response = await this.fetcher(`${this.baseUrl}${path}`, {
        method, signal: controller.signal, cache: "no-store",
        headers: body === undefined ? undefined : { "Content-Type": contentType },
        body: body === undefined ? undefined : json ? JSON.stringify(body) : body instanceof Blob ? body : String(body),
      });
      if (!response.ok) {
        const error = await response.json().catch(() => null);
        throw new Error(typeof error?.detail === "string" ? error.detail : "Сервер временно недоступен. Повторите попытку.");
      }
      const result = schema.safeParse(await response.json());
      if (!result.success) throw new Error("Сервер вернул некорректные данные. Повторите загрузку.");
      return result.data;
    } catch (error) {
      if (error instanceof TypeError || controller.signal.aborted) {
        throw new Error("Нет связи с сервером. Проверьте подключение и повторите попытку. Изменения могли не сохраниться.");
      }
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }
  load() { return this.request("/state", stateSchema); }
  async create(input: NewSignal) {
    return this.request("/candidates", candidateSchema, "POST", newSignalSchema.parse(input));
  }
  update(id: string, patch: CandidatePatch) {
    return this.request(`/candidates/${encodeURIComponent(id)}`, candidateSchema, "PATCH", patch);
  }
  exportApproved() {
    return this.request("/exports", z.object({ csv: z.string(), count: z.number().int().positive(), exportId: z.string() }), "POST");
  }
  collectSource(id: string) {
    return this.request(`/sources/${encodeURIComponent(id)}/collect`, collectResultSchema, "POST", undefined, 30000);
  }
  checkSource(id: string) {
    return this.request(`/sources/${encodeURIComponent(id)}/check`, sourceCheckSchema, "POST", undefined, 20000);
  }
  sourceRuns(id: string) {
    return this.request(`/sources/${encodeURIComponent(id)}/runs`, sourceRunSchema.array());
  }
  events(filters: EventFilters = {}) {
    return this.request(`/events${eventQuery(filters)}`, eventPageSchema);
  }
  event(id: number) {
    return this.request(`/events/${encodeURIComponent(String(id))}`, eventDetailSchema);
  }
  candidateEvents(id: string) {
    return this.request(`/candidates/${encodeURIComponent(id)}/events`, eventSchema.array());
  }
  eventTypes() {
    return this.request("/event-types", eventTypeSchema.array());
  }
  processPending(limit: number) {
    return this.request("/pipeline/process", processResultSchema, "POST", { limit }, 120000);
  }
  documents(stage?: DocumentStage) {
    return this.request(`/documents?limit=40${stage ? `&stage=${stage}` : ""}`, documentSchema.array());
  }
  chat(messages: ChatMessage[]) {
    return this.request("/chat", chatReplySchema, "POST", { messages }, 120000);
  }
  riskCheck(id: string, inn?: string, force = false) {
    return this.request(`/candidates/${encodeURIComponent(id)}/risk-check`, candidateSchema, "POST", { ...(inn ? { inn } : {}), force }, 90000);
  }
  watchlist() {
    return this.request("/watchlist", watchlistOverviewSchema, "GET", undefined, 30000);
  }
  importWatchlist(text: string) {
    return this.request("/watchlist/import", watchlistImportReportSchema, "POST", text, 60000, "text/csv; charset=utf-8");
  }
  clearWatchlist() {
    return this.request("/watchlist", z.object({ removed: z.number() }), "DELETE");
  }
  projectHistory(id: string) {
    return this.request(`/candidates/${encodeURIComponent(id)}/history`, projectHistorySchema);
  }
  related(id: string) {
    return this.request(`/candidates/${encodeURIComponent(id)}/related`, relatedProjectsSchema);
  }
  organizations(filters: OrganizationFilters = {}) {
    return this.request(`/organizations${organizationQuery(filters)}`, organizationPageSchema);
  }
  organization(id: number) {
    return this.request(`/organizations/${encodeURIComponent(String(id))}`, organizationDetailSchema);
  }
  organizationEvents(id: number, offset = 0, vacancies = true) {
    return this.request(`/organizations/${encodeURIComponent(String(id))}/events?limit=50&offset=${offset}&vacancies=${vacancies}`, eventPageSchema);
  }
  updateProject(id: string, patch: ProjectPatch) {
    return this.request(`/candidates/${encodeURIComponent(id)}/project`, candidateSchema, "PATCH", patch);
  }
  mergeInto(id: string, otherId: string, reason?: string) {
    return this.request(`/candidates/${encodeURIComponent(id)}/merge`, candidateSchema, "POST", { otherId, ...(reason ? { reason } : {}) });
  }
  split(id: string, request: SplitRequest) {
    return this.request(`/candidates/${encodeURIComponent(id)}/split`, splitResultSchema, "POST", request);
  }
  linkEvent(eventId: number, candidateId: string, options: { reason?: string; sameOrganization?: boolean } = {}) {
    return this.request(`/events/${encodeURIComponent(String(eventId))}/link`, candidateSchema, "POST", { candidateId, ...options });
  }
  unlinkEvent(eventId: number, candidateId: string, reason?: string) {
    const query = reason ? `?reason=${encodeURIComponent(reason)}` : "";
    return this.request(`/events/${encodeURIComponent(String(eventId))}/link/${encodeURIComponent(candidateId)}${query}`, candidateSchema, "DELETE");
  }

  importTemplates() {
    return this.request("/imports/templates", importTemplatesSchema);
  }
  imports() {
    return this.request("/imports?limit=20", importBatchSchema.array());
  }
  importBatch(id: string, rows: RowFilter = "all", offset = 0) {
    return this.request(`/imports/${encodeURIComponent(id)}?rows=${rows}&limit=100&offset=${offset}`, importBatchDetailSchema);
  }
  uploadImport(sourceId: string, template: string, file: Blob, filename: string) {
    const params = new URLSearchParams({ sourceId, template, filename });
    // A large register takes seconds to check: up to 5 MB and 20 000 rows.
    return this.request(`/imports?${params}`, importBatchDetailSchema, "POST", file, 120000, "text/csv");
  }
  confirmImport(id: string) {
    return this.request(`/imports/${encodeURIComponent(id)}/confirm`, importBatchDetailSchema, "POST", { dataAllowed: true }, 120000);
  }
  cancelImport(id: string) {
    return this.request(`/imports/${encodeURIComponent(id)}/cancel`, importBatchDetailSchema, "POST");
  }
  landLots(filters: LandLotFilters = {}) {
    return this.request(`/land-lots${landLotQuery(filters)}`, landLotPageSchema);
  }
  landLot(id: number) {
    return this.request(`/land-lots/${encodeURIComponent(String(id))}`, landLotDetailSchema);
  }
  landReference() {
    return this.request("/land-lots/reference", landReferenceSchema);
  }
  constructionProjects(filters: ConstructionFilters = {}) {
    return this.request(`/construction-projects${constructionQuery(filters)}`, constructionProjectPageSchema);
  }
  constructionProject(id: number) {
    return this.request(`/construction-projects/${encodeURIComponent(String(id))}`, constructionProjectDetailSchema);
  }
  subscribe(listener: () => void) {
    // Shared state refreshes without requiring a WebSocket or extra container.
    const refresh = () => { if (document.visibilityState === "visible") listener(); };
    const timer = window.setInterval(refresh, 15000);
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }
}

export function eventQuery(filters: EventFilters) {
  const params = new URLSearchParams();
  for (const type of filters.type ?? []) params.append("type", type);
  const single: Record<string, string | number | undefined> = {
    inn: filters.inn, company: filters.company, municipality: filters.municipality, source: filters.source,
    processing: filters.processing, candidate: filters.candidate, date_from: filters.dateFrom, date_to: filters.dateTo,
    watchlist: filters.watchlist === undefined ? undefined : String(filters.watchlist), limit: filters.limit, offset: filters.offset,
  };
  for (const [key, value] of Object.entries(single)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

export function landLotQuery(filters: LandLotFilters) {
  const params = new URLSearchParams();
  const values: Record<string, string | number | boolean | undefined> = {
    class: filters.landClass, status: filters.status, property: filters.property, deal: filters.deal,
    municipality: filters.municipality, q: filters.q?.trim(), scored: filters.scored, winner: filters.winner,
    limit: filters.limit, offset: filters.offset,
  };
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

export function constructionQuery(filters: ConstructionFilters) {
  const params = new URLSearchParams();
  const values: Record<string, string | number | boolean | undefined> = {
    class: filters.objectClass, result: filters.result, municipality: filters.municipality, q: filters.q?.trim(),
    scored: filters.scored, inn: filters.inn, repeat: filters.repeat, limit: filters.limit, offset: filters.offset,
  };
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

export function organizationQuery(filters: OrganizationFilters) {
  const params = new URLSearchParams();
  const values: Record<string, string | number | boolean | undefined> = {
    q: filters.q?.trim(), inn: filters.inn, withProjects: filters.withProjects || undefined, limit: filters.limit, offset: filters.offset,
  };
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

export const repository: InvestmentRepository = new HttpInvestmentRepository();
