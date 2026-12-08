import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Building2, GitMerge, History, Link2, Pencil, Scissors, Search, Unlink } from "lucide-react";
import { useApp } from "../app/AppProvider";
import {
  actorLabels,
  confidenceLabels,
  projectStages,
  type Candidate,
  type Confidence,
  type OrganizationSummary,
  type ProjectHistory,
  type RelatedEvent,
  type RelatedProjects,
  type TimelineItem,
} from "../domain/models";
import {
  dayLabel,
  historyLine,
  mergeOptions,
  normalizeCardId,
  projectForm,
  projectPatch,
  selectionKey,
  splitPlan,
  stageReason,
  type ProjectForm,
} from "../domain/projects";
import { projectsLabel, signalsLabel } from "../domain/companies";
import { track } from "../services/analytics";
import { Spinner } from "./ui";

const HISTORY_PREVIEW = 8;
const matchLabels: Record<RelatedEvent["match"], string> = {
  suggested: "Предложено правилами",
  organization: "Событие организации",
  name: "Совпало только название",
};

function ConfidenceBadge({ value }: { value: Confidence | null }) {
  if (!value) return null;
  return <span className={`confidence-badge confidence-${value}`}>{confidenceLabels[value]}</span>;
}

function when(iso: string) {
  const moment = new Date(iso);
  return Number.isNaN(moment.getTime())
    ? iso
    : moment.toLocaleString("ru", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

function companyFacts(company: OrganizationSummary) {
  const parts = [`ИНН ${company.inn}`, signalsLabel(company.events)];
  if (company.lastEventDate) parts.push(`последний ${dayLabel(company.lastEventDate)}`);
  if (company.projects) parts.push(`уже ${projectsLabel(company.projects)} в очереди`);
  return parts.join(" · ");
}

/** A card without an INN is not tied to a company: same-name companies from the sources are offered, and any can be
 * found by name or INN. The analyst's pick sets the INN; the rules then check the company's waiting signals. */
function CompanyPicker({ matches, busy, picking, onPick }: {
  matches: OrganizationSummary[];
  busy: boolean;
  picking: boolean;
  onPick: (company: OrganizationSummary, reason: string) => void;
}) {
  const { api } = useApp();
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<OrganizationSummary[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function search(event: FormEvent) {
    event.preventDefault();
    if (!query.trim()) return;
    setSearching(true);
    setError(null);
    try {
      const page = await api.organizations({ q: query, limit: 6 });
      setFound(page.items.filter((item) => item.inn));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Поиск не удался. Повторите попытку.");
    } finally {
      setSearching(false);
    }
  }

  const option = (company: OrganizationSummary, reason: string) => (
    <li key={company.id} className="company-option">
      <div>
        <strong>{company.name}</strong>
        <span className="table-secondary">{companyFacts(company)}</span>
      </div>
      <button className="button button-primary" disabled={busy} onClick={() => onPick(company, reason)}>
        {picking && <Spinner />}Это она
      </button>
    </li>
  );

  return (
    <div className="company-picker" role="region" aria-labelledby="company-picker-title">
      <strong id="company-picker-title">
        <Building2 size={16} aria-hidden="true" /> Проект не связан с компанией
      </strong>
      <p>
        Без ИНН к проекту не подтягиваются вакансии, торги и заключения экспертизы этой компании. Выберите компанию: её сигналы
        проверятся правилами и попадут в проект, если совпадает площадка.
      </p>
      {matches.length > 0 && (
        <>
          <span className="company-picker-label">Похоже на компанию из источников. Проверьте, что это она:</span>
          <ul className="company-options">{matches.map((company) => option(company, "Выбрана аналитиком: совпало название"))}</ul>
        </>
      )}
      <form className="company-search" onSubmit={(event) => void search(event)}>
        <label htmlFor="company-search-input" className="sr-only">Найти компанию по названию или ИНН</label>
        <input id="company-search-input" type="search" value={query} maxLength={200} placeholder="Найти по названию или ИНН"
          onChange={(event) => setQuery(event.target.value)} />
        <button className="button" type="submit" disabled={!query.trim() || searching}>
          {searching ? <Spinner /> : <Search size={16} aria-hidden="true" />}Найти
        </button>
      </form>
      {error && <p className="inline-error" role="alert">{error}</p>}
      {found &&
        (found.length ? (
          <ul className="company-options">{found.map((company) => option(company, "Выбрана аналитиком через поиск"))}</ul>
        ) : (
          <p className="helper">В источниках такой компании нет. ИНН можно указать вручную в «Изменить сведения о проекте».</p>
        ))}
    </div>
  );
}

/** The card as an investment project: organisation, site, events with confidence, the analyst's decisions, history. */
export function ProjectPanel({ candidate }: { candidate: Candidate }) {
  const { api, mutate, busy, notify } = useApp();
  const [history, setHistory] = useState<ProjectHistory | null>(null);
  const [related, setRelated] = useState<RelatedProjects | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [reason, setReason] = useState("");
  const [splitTarget, setSplitTarget] = useState("");
  const [splitCity, setSplitCity] = useState("");
  const [form, setForm] = useState<ProjectForm | null>(null);
  const [mergeId, setMergeId] = useState("");
  const [confirmMerge, setConfirmMerge] = useState<string | null>(null);
  const [allChanges, setAllChanges] = useState(false);
  const confirmButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (confirmMerge) confirmButton.current?.focus();
  }, [confirmMerge]);

  const projectKey = JSON.stringify(candidate.project);
  const load = useCallback(async () => {
    try {
      const [project, links] = await Promise.all([api.projectHistory(candidate.id), api.related(candidate.id)]);
      setHistory(project);
      setRelated(links);
      setLoadError(null);
    } catch (reason) {
      setLoadError(reason instanceof Error ? reason.message : "Не удалось загрузить сведения о проекте.");
    }
  }, [api, candidate.id]);
  // The shared state refreshes every 15 s; reload only when the card itself changed.
  useEffect(() => {
    void load();
  }, [load, candidate.evidence.length, candidate.stage, candidate.inn, candidate.city, projectKey]);

  async function run(key: string, operation: () => Promise<unknown>, success: string | (() => string)) {
    setPending(key);
    setError(null);
    try {
      await mutate(operation);
      track(`project_${key.split(":")[0]}`, { card: candidate.id });
      notify(typeof success === "string" ? success : success());
      await load();
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Действие не выполнено. Повторите попытку.");
      return false;
    } finally {
      setPending(null);
    }
  }

  const note = reason.trim() || undefined;
  const timeline = history?.timeline ?? [];
  const plan = splitPlan(timeline, selected, reason, splitTarget || undefined, splitCity);
  const options = mergeOptions(candidate, related);
  const organization = history?.organization ?? related?.organization ?? null;
  const project = candidate.project;
  const whyStage = stageReason(history);

  function toggle(item: TimelineItem) {
    const key = selectionKey(item);
    if (!key) return;
    const next = new Set(selected);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    setSelected(next);
  }

  async function saveProject(event: FormEvent) {
    event.preventDefault();
    if (!form) return;
    const { patch, problem } = projectPatch(candidate, form);
    if (!patch) {
      setError(problem);
      return;
    }
    if (await run("edit", () => api.updateProject(candidate.id, patch), "Сведения о проекте сохранены")) setForm(null);
  }

  async function pickCompany(company: OrganizationSummary, why: string) {
    if (!company.inn) return;
    const inn = company.inn;
    await run("inn", () => api.updateProject(candidate.id, { inn, reason: why }),
      `Проект связан с компанией ${company.name}. Её сигналы проверятся правилами в течение пары минут.`);
  }

  async function split() {
    if (!plan.request) return;
    const request = plan.request;
    let target = "";
    const done = await run("split", async () => {
      const result = await api.split(candidate.id, request);
      target = result.target.id;
      return result;
    }, () => `События перенесены в ${target}`);
    if (done) {
      setSelected(new Set());
      setReason("");
      setSplitCity("");
    }
  }

  async function merge(otherId: string) {
    const done = await run("merge", () => api.mergeInto(candidate.id, otherId, note), `${otherId} присоединена к этой карточке`);
    if (done) {
      setConfirmMerge(null);
      setMergeId("");
    }
  }

  const changes = history?.changes ?? [];
  const shownChanges = allChanges ? changes : changes.slice(0, HISTORY_PREVIEW);
  const typedMerge = normalizeCardId(mergeId);

  return (
    <section className="detail-section project-panel" aria-labelledby="project-title">
      <h3 id="project-title">
        <Building2 size={18} aria-hidden="true" />
        Инвестиционный проект
      </h3>
      {(error || loadError) && (
        <div className="error-summary" role="alert">
          {error ?? loadError}
        </div>
      )}
      {!candidate.inn && related && (
        <CompanyPicker matches={related.organizationMatches} busy={busy} picking={pending === "inn"}
          onPick={(company, why) => void pickCompany(company, why)} />
      )}
      <dl className="project-facts">
        <div>
          <dt>Организация</dt>
          <dd>
            {organization ? (
              <>
                <Link to={`/companies/${organization.id}`}>{organization.name}</Link>
                <span className="table-secondary">
                  ИНН {organization.inn ?? "—"}
                  {organization.ogrn ? ` · ОГРН ${organization.ogrn}` : ""}
                </span>
                <Link className="company-more" to={`/companies/${organization.id}`}>
                  Все проекты и сигналы компании <ArrowRight size={14} aria-hidden="true" />
                </Link>
              </>
            ) : candidate.inn ? (
              <>ИНН {candidate.inn}</>
            ) : (
              <span className="table-secondary">ИНН не указан: проект не связан с юрлицом, события по ИНН не подтянутся.</span>
            )}
          </dd>
        </div>
        <div>
          <dt>Площадка</dt>
          <dd>
            {candidate.city}
            {project?.addresses.map((address) => <span key={address} className="table-secondary">{address}</span>)}
            {project && project.cadastralNumbers.length > 0 && (
              <span className="table-secondary">Участки: {project.cadastralNumbers.join(", ")}</span>
            )}
          </dd>
        </div>
        <div>
          <dt>Тип проекта и объект</dt>
          <dd>
            {project?.projectType || candidate.signalType}
            {project?.objectName && <span className="table-secondary">{project.objectName}</span>}
          </dd>
        </div>
        <div>
          <dt>Стадия</dt>
          <dd>
            {candidate.stage}
            {whyStage && <span className="table-secondary">{whyStage}</span>}
          </dd>
        </div>
        <div>
          <dt>Первое событие</dt>
          <dd>
            {history?.firstEvent ? (
              <>
                {history.firstEvent.displayDate} · {history.firstEvent.typeTitle ?? "Публикация"}
                <span className="table-secondary">{history.firstEvent.title}</span>
              </>
            ) : (
              <span className="table-secondary">{history ? "Нет событий" : "Загружаем…"}</span>
            )}
          </dd>
        </div>
        <div>
          <dt>Источники доказательств</dt>
          <dd>
            {history?.sources.length
              ? history.sources.map((source) => (
                  <span key={source.source} className="table-secondary">
                    {source.source} · {source.count}
                  </span>
                ))
              : "—"}
          </dd>
        </div>
      </dl>
      {history && history.mergedFrom.length > 0 && (
        <p className="helper">Присоединены карточки: {history.mergedFrom.join(", ")}.</p>
      )}
      {form ? (
        <form className="project-form" onSubmit={(event) => void saveProject(event)}>
          <div className="field">
            <label htmlFor="project-city">Муниципалитет <span>из справочника области; по нему правила связывают события</span></label>
            <input id="project-city" maxLength={100} value={form.city} disabled={busy} placeholder="Ревда"
              onChange={(event) => setForm({ ...form, city: event.target.value })} />
          </div>
          <div className="field-row">
            <div className="field">
              <label htmlFor="project-inn">ИНН организации <span>без проверки в Контур.Фокусе</span></label>
              <input id="project-inn" inputMode="numeric" maxLength={12} value={form.inn} disabled={busy}
                onChange={(event) => setForm({ ...form, inn: event.target.value.replace(/\D/g, "") })} />
            </div>
            <div className="field">
              <label htmlFor="project-stage">Стадия</label>
              <select id="project-stage" value={form.stage} disabled={busy} onChange={(event) => setForm({ ...form, stage: event.target.value })}>
                {[...new Set([candidate.stage, ...projectStages])].map((stage) => <option key={stage}>{stage}</option>)}
              </select>
            </div>
          </div>
          <div className="field-row">
            <div className="field">
              <label htmlFor="project-type">Тип проекта</label>
              <input id="project-type" maxLength={120} value={form.projectType} disabled={busy} placeholder="Новый объект, расширение…"
                onChange={(event) => setForm({ ...form, projectType: event.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="project-object">Объект</label>
              <input id="project-object" maxLength={300} value={form.objectName} disabled={busy} placeholder="Цех, склад, завод…"
                onChange={(event) => setForm({ ...form, objectName: event.target.value })} />
            </div>
          </div>
          <div className="field-row">
            <div className="field">
              <label htmlFor="project-addresses">Адреса <span>по одному в строке</span></label>
              <textarea id="project-addresses" rows={2} value={form.addresses} disabled={busy}
                onChange={(event) => setForm({ ...form, addresses: event.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="project-cadastral">Кадастровые номера <span>по одному в строке</span></label>
              <textarea id="project-cadastral" rows={2} value={form.cadastralNumbers} disabled={busy} placeholder="66:41:0000000:1"
                onChange={(event) => setForm({ ...form, cadastralNumbers: event.target.value })} />
            </div>
          </div>
          <div className="field">
            <label htmlFor="project-reason">Причина изменения <span>попадёт в историю</span></label>
            <input id="project-reason" maxLength={500} value={form.reason} disabled={busy}
              onChange={(event) => setForm({ ...form, reason: event.target.value })} />
          </div>
          <div className="inline-actions">
            <button className="button button-primary" type="submit" disabled={busy}>
              {pending === "edit" && <Spinner />}Сохранить
            </button>
            <button className="button" type="button" disabled={busy} onClick={() => setForm(null)}>Отмена</button>
          </div>
        </form>
      ) : (
        <button className="text-button" disabled={busy} onClick={() => setForm(projectForm(candidate))}>
          <Pencil size={14} aria-hidden="true" /> Изменить сведения о проекте
        </button>
      )}

      <h4>
        События и публикации проекта <span className="count-pill">{timeline.length}</span>
      </h4>
      {timeline.length === 0 ? (
        <p className="helper">{history ? "У проекта пока нет событий." : "Загружаем…"}</p>
      ) : (
        <ul className="project-list">
          {timeline.map((item, index) => {
            const key = selectionKey(item);
            return (
              <li key={key ?? `note-${index}`} className="project-item">
                <div className="project-item-head">
                  {key ? (
                    <input type="checkbox" aria-label={`Отметить для отдельного проекта: ${item.title}`} checked={selected.has(key)}
                      disabled={busy} onChange={() => toggle(item)} />
                  ) : (
                    <span className="project-item-spacer" aria-hidden="true" />
                  )}
                  <div>
                    <strong>{item.typeTitle ?? (item.kind === "manual" ? "Заметка" : "Публикация")}</strong>
                    <span className="table-secondary">
                      {item.displayDate} · {item.url ? <a href={item.url} target="_blank" rel="noreferrer noopener">{item.source}</a> : item.source}
                      {item.municipality ? ` · ${item.municipality}` : ""}
                    </span>
                    <p>{item.title}</p>
                  </div>
                  <ConfidenceBadge value={item.confidence} />
                </div>
                {item.eventId !== null && item.confidence && (
                  <div className="inline-actions project-item-actions">
                    {item.confidence !== "confirmed" && (
                      <button className="text-button" disabled={busy}
                        onClick={() => void run(`link:${item.eventId}`, () => api.linkEvent(item.eventId!, candidate.id, { reason: note }), "Связь подтверждена")}>
                        {pending === `link:${item.eventId}` ? <Spinner /> : <Link2 size={14} aria-hidden="true" />} Подтвердить
                      </button>
                    )}
                    <button className="text-button" disabled={busy}
                      onClick={() => void run(`unlink:${item.eventId}`, () => api.unlinkEvent(item.eventId!, candidate.id, note), "Событие отделено от проекта")}>
                      {pending === `unlink:${item.eventId}` ? <Spinner /> : <Unlink size={14} aria-hidden="true" />} Не относится к проекту
                    </button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <div className="project-split">
        <div className="field">
          <label htmlFor="project-decision-reason">Причина решения <span>для разделения, отделения и связи — попадёт в историю</span></label>
          <input id="project-decision-reason" maxLength={500} value={reason} disabled={busy} onChange={(event) => setReason(event.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="project-split-target">Куда перенести отмеченное</label>
          <select id="project-split-target" value={splitTarget} disabled={busy} onChange={(event) => setSplitTarget(event.target.value)}>
            <option value="">В новую карточку проекта</option>
            {(related?.projects ?? []).filter((p) => p.inn && p.inn === candidate.inn).map((p) => (
              <option key={p.id} value={p.id}>{`${p.id} · ${p.city}`}</option>
            ))}
          </select>
        </div>
        {!splitTarget && (
          <div className="field">
            <label htmlFor="project-split-city">Муниципалитет новой карточки <span>если пусто — по перенесённым событиям и публикациям</span></label>
            <input id="project-split-city" maxLength={100} value={splitCity} disabled={busy} placeholder={candidate.city}
              onChange={(event) => setSplitCity(event.target.value)} />
          </div>
        )}
        <button className="button" disabled={busy || !plan.request} onClick={() => void split()}
          title={plan.problem ?? undefined}>
          {pending === "split" ? <Spinner /> : <Scissors size={16} aria-hidden="true" />}
          Выделить в отдельный проект{selected.size ? ` (${selected.size})` : ""}
        </button>
        {selected.size > 0 && plan.problem && <p className="helper" role="status">{plan.problem}</p>}
      </div>

      {related && related.events.length > 0 && (
        <>
          <h4>
            Можно связать с проектом <span className="count-pill">{related.events.length}</span>
          </h4>
          <ul className="project-list">
            {related.events.map(({ event, match, reason: why }) => (
              <li key={event.id} className="project-item">
                <div className="project-item-head">
                  <span className="project-item-spacer" aria-hidden="true" />
                  <div>
                    <strong>{event.typeTitle}</strong>
                    <span className="table-secondary">
                      {dayLabel(event.eventDate)} · {event.sourceId}
                      {event.municipality ? ` · ${event.municipality}` : ""}
                      {event.companyName ? ` · ${event.companyName}` : ""}
                    </span>
                    <p>{event.title}</p>
                    <span className="table-secondary">{why}</span>
                  </div>
                  <span className={`match-chip match-${match}`}>{matchLabels[match]}</span>
                </div>
                <div className="inline-actions project-item-actions">
                  <button className="text-button" disabled={busy}
                    onClick={() => void run(`link:${event.id}`, () => api.linkEvent(event.id, candidate.id, { reason: note }), "Событие связано с проектом")}>
                    {pending === `link:${event.id}` ? <Spinner /> : <Link2 size={14} aria-hidden="true" />} Связать
                  </button>
                  {match === "name" && candidate.inn && (
                    <button className="text-button" disabled={busy}
                      onClick={() => void run(`link:${event.id}`, () => api.linkEvent(event.id, candidate.id, { reason: note, sameOrganization: true }),
                        "Событие связано, идентификатор организации запомнен")}>
                      Связать: это та же организация
                    </button>
                  )}
                  {match === "suggested" && (
                    <button className="text-button" disabled={busy}
                      onClick={() => void run(`unlink:${event.id}`, () => api.unlinkEvent(event.id, candidate.id, note), "Предложение отклонено")}>
                      <Unlink size={14} aria-hidden="true" /> Не относится
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}

      <h4>
        <GitMerge size={16} aria-hidden="true" /> Другие проекты и возможные дубли
      </h4>
      {related && related.projects.length + related.nameMatches.length > 0 ? (
        <ul className="project-list">
          {[...related.projects, ...related.nameMatches].map((other) => (
            <li key={other.id} className="project-item">
              <div className="project-item-head">
                <span className="project-item-spacer" aria-hidden="true" />
                <div>
                  <Link to={`/queue?case=${encodeURIComponent(other.id)}`}>{other.id} · {other.company}</Link>
                  <span className="table-secondary">
                    {other.city} · {other.stage} · событий {other.events}
                  </span>
                  <span className="table-secondary">{other.reason}</span>
                </div>
              </div>
              {options.some((option) => option.id === other.id) && (
                <div className="inline-actions project-item-actions">
                  <button className="text-button" disabled={busy} onClick={() => setConfirmMerge(other.id)}>
                    <GitMerge size={14} aria-hidden="true" /> Присоединить к этой карточке
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="helper">{related ? "Других проектов этой организации и карточек с тем же названием нет." : "Загружаем…"}</p>
      )}
      <div className="project-merge">
        <div className="field">
          <label htmlFor="project-merge-id">Присоединить карточку по номеру</label>
          <input id="project-merge-id" placeholder="INV-0000" maxLength={24} value={mergeId} disabled={busy}
            onChange={(event) => setMergeId(event.target.value)} />
        </div>
        <button className="button" disabled={busy || !typedMerge || typedMerge === candidate.id} onClick={() => typedMerge && setConfirmMerge(typedMerge)}>
          <GitMerge size={16} aria-hidden="true" /> Присоединить
        </button>
      </div>
      {confirmMerge && (
        <div className="rejection-confirm project-confirm" role="alert">
          <GitMerge size={20} aria-hidden="true" />
          <div>
            <strong>Присоединить {confirmMerge} к {candidate.id}?</strong>
            <p>
              События, доказательства и публикации перейдут в эту карточку, а {confirmMerge} уйдёт из очереди и экспорта с сохранением истории.
              Карточки с разными ИНН не объединяются. Позже события можно снова выделить в отдельный проект.
            </p>
            <div className="inline-actions">
              <button ref={confirmButton} className="button button-primary" disabled={busy} onClick={() => void merge(confirmMerge)}>
                {pending === "merge" && <Spinner />}Присоединить
              </button>
              <button className="button" disabled={busy} onClick={() => setConfirmMerge(null)}>Отмена</button>
            </div>
          </div>
        </div>
      )}

      <h4>
        <History size={16} aria-hidden="true" /> История изменений <span className="count-pill">{changes.length}</span>
      </h4>
      {changes.length === 0 ? (
        <p className="helper">
          {history ? `Карточка появилась ${when(history.firstSeenAt)}; изменений с тех пор не было.` : "Загружаем…"}
        </p>
      ) : (
        <ol className="history-list">
          {shownChanges.map((entry) => (
            <li key={entry.id}>
              <span className="table-secondary">
                {when(entry.at)} · {actorLabels[entry.actor] ?? entry.actor}
                {entry.cardId !== candidate.id ? ` · ${entry.cardId}` : ""}
              </span>
              <strong>{historyLine(entry)}</strong>
              {entry.reason && <span className="table-secondary">{entry.reason}</span>}
            </li>
          ))}
        </ol>
      )}
      {changes.length > HISTORY_PREVIEW && (
        <button className="text-button" onClick={() => setAllChanges(!allChanges)}>
          {allChanges ? "Свернуть" : `Показать всю историю (${changes.length})`}
        </button>
      )}
    </section>
  );
}
