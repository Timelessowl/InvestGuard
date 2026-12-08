import { Fragment, useEffect, useState, type FormEvent } from "react";
import { ChevronDown, ChevronUp, ExternalLink, Search } from "lucide-react";
import { useApp } from "../app/AppProvider";
import type { ConstructionProject, ConstructionProjectDetail, ConstructionProjectPage, LandReference } from "../domain/models";
import { processingLabels } from "../domain/models";
import { RESIDENTIAL, SCORED, conclusionLine, constructionFilters, projectFacts, resultBadge, resultOptions } from "../domain/construction";
import { formatDay } from "../domain/land";
import { Spinner } from "./ui";

const PAGE = 20;

/** Block «Экспертиза проектов (ЕГРЗ)»: objects of the register with their developer, conclusions and history. */
export default function ConstructionPanel() {
  const { api, sources } = useApp();
  const [reference, setReference] = useState<LandReference | null>(null);
  const [use, setUse] = useState<string>(SCORED);
  const [result, setResult] = useState("");
  const [repeat, setRepeat] = useState(false);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState<ConstructionProjectPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState<ConstructionProjectDetail | null>(null);
  const [opening, setOpening] = useState<number | null>(null);
  const conclusions = sources.reduce((total, source) => total + (source.construction?.conclusions ?? 0), 0);
  useEffect(() => {
    let current = true;
    api
      .landReference()
      .then((value) => current && setReference(value))
      .catch(() => current && setReference(null));
    return () => {
      current = false;
    };
  }, [api]);
  useEffect(() => {
    let current = true;
    setLoading(true);
    api
      .constructionProjects(constructionFilters(use, result, repeat, search, 0, PAGE))
      .then((value) => {
        if (!current) return;
        setPage(value);
        setError(null);
      })
      .catch((failure: unknown) => {
        if (current) setError(failure instanceof Error ? failure.message : "Не удалось загрузить объекты.");
      })
      .finally(() => current && setLoading(false));
    return () => {
      current = false;
    };
  }, [api, use, result, repeat, search, conclusions]);
  async function more() {
    if (!page) return;
    setLoading(true);
    try {
      const next = await api.constructionProjects(constructionFilters(use, result, repeat, search, page.items.length, PAGE));
      setPage({ ...next, items: [...page.items, ...next.items] });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Не удалось загрузить объекты.");
    } finally {
      setLoading(false);
    }
  }
  async function toggle(id: number) {
    if (open?.id === id) {
      setOpen(null);
      return;
    }
    setOpening(id);
    try {
      setOpen(await api.constructionProject(id));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Не удалось открыть объект.");
    } finally {
      setOpening(null);
    }
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    setSearch(query);
  }
  const classes = (reference?.classes ?? []).filter((item) => item.code !== RESIDENTIAL);
  return (
    <section className="panel land-panel" aria-labelledby="construction-title">
      <div className="panel-heading">
        <div>
          <h2 id="construction-title">Экспертиза проектов (ЕГРЗ)</h2>
          <p>
            Заключения государственной и негосударственной экспертизы по объектам Свердловской области из выгрузки ЕГРЗ в формате открытых
            данных: загрузите её через импорт в источник «ЕГРЗ». С компанией заключение связывается только по ИНН застройщика-юрлица;
            жильё, объекты органов власти и учреждений, ИП и физлиц — контекст. У ИП и физлиц не хранится ни имя, ни ИНН, их ФИО в
            наименовании объекта и в исправлении технической ошибки заменяются.
          </p>
        </div>
      </div>
      <form className="filters land-filters" onSubmit={submit}>
        <div className="field">
          <label htmlFor="construction-use">Назначение</label>
          <select id="construction-use" value={use} onChange={(event) => setUse(event.target.value)}>
            <option value={SCORED}>Все, кроме жилья</option>
            {classes.map((item) => (
              <option key={item.code} value={item.code}>
                {item.title}
              </option>
            ))}
            <option value={RESIDENTIAL}>Жильё (контекст)</option>
            <option value="">Все объекты</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="construction-result">Последнее заключение</label>
          <select id="construction-result" value={result} onChange={(event) => setResult(event.target.value)}>
            {resultOptions.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="construction-repeat">Экспертиза</label>
          <select id="construction-repeat" value={repeat ? "repeat" : ""} onChange={(event) => setRepeat(event.target.value === "repeat")}>
            <option value="">Любая</option>
            <option value="repeat">Только повторная</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="construction-query">Поиск</label>
          <div className="land-search">
            <input
              id="construction-query"
              type="search"
              value={query}
              placeholder="Объект, адрес, застройщик, ИНН, номер заключения"
              onChange={(event) => setQuery(event.target.value)}
            />
            <button className="button button-small" type="submit" aria-label="Найти">
              <Search size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
      </form>
      <div className="land-body">
        {error ? (
          <p className="inline-error" role="alert">
            {error}
          </p>
        ) : !page ? (
          <div className="loading-state" role="status">
            <Spinner /> Загружаем объекты…
          </div>
        ) : !page.items.length ? (
          <p className="helper">
            {conclusions
              ? "Под фильтр объектов нет."
              : "Объектов пока нет: скачайте на egrz.ru выгрузку «в формате открытых данных» по Свердловской области и загрузите её в блоке импорта выше."}
          </p>
        ) : (
          <ConstructionTable projects={page.items} open={open} opening={opening} onToggle={(id) => void toggle(id)} />
        )}
        {page && page.items.length < page.total && (
          <button className="text-button" disabled={loading} onClick={() => void more()}>
            {loading && <Spinner />}
            Показать ещё ({page.total - page.items.length})
          </button>
        )}
      </div>
    </section>
  );
}

interface TableProps {
  projects: ConstructionProject[];
  open: ConstructionProjectDetail | null;
  opening: number | null;
  onToggle: (id: number) => void;
}

export function ConstructionTable({ projects, open, opening, onToggle }: TableProps) {
  return (
    <div className="table-scroll">
      <table className="land-table">
        <caption className="sr-only">Объекты экспертизы: объект, место, застройщик, заключения</caption>
        <thead>
          <tr>
            <th scope="col">Объект</th>
            <th scope="col">Назначение</th>
            <th scope="col">Место</th>
            <th scope="col">Застройщик</th>
            <th scope="col">Заключение</th>
          </tr>
        </thead>
        <tbody>
          {projects.map((project) => {
            const facts = projectFacts(project);
            const expanded = open?.id === project.id;
            return (
              <Fragment key={project.id}>
                <tr className={facts.context ? "land-context" : undefined}>
                  <td>
                    <span className="land-title">{project.objectName}</span>
                    {project.workType && <span className="table-secondary">{project.workType}</span>}
                    <button className="text-button" aria-expanded={expanded} onClick={() => onToggle(project.id)}>
                      {opening === project.id ? (
                        <Spinner />
                      ) : expanded ? (
                        <ChevronUp size={14} aria-hidden="true" />
                      ) : (
                        <ChevronDown size={14} aria-hidden="true" />
                      )}
                      История объекта
                    </button>
                  </td>
                  <td>
                    {facts.use || "Назначение не указано"}
                    {facts.context && <span className="badge status-exported">{facts.context}</span>}
                  </td>
                  <td>
                    {facts.place}
                    {facts.address && <span className="table-secondary">{facts.address}</span>}
                  </td>
                  <td>{facts.developer}</td>
                  <td>
                    {project.latestResultTitle && (
                      <span className={`badge ${resultBadge[project.latestResult ?? ""] ?? "status-review"}`}>{project.latestResultTitle}</span>
                    )}
                    {project.latestNumber && <span className="table-secondary">№ {project.latestNumber}</span>}
                    {facts.dates && <span className="table-secondary">{facts.dates}</span>}
                    <span className="table-secondary">{facts.conclusions}</span>
                  </td>
                </tr>
                {expanded && open && (
                  <tr className="land-history-row">
                    <td colSpan={5}>
                      <ConstructionHistory project={open} />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Conclusions of an object in order and its events with how each was linked. */
export function ConstructionHistory({ project }: { project: ConstructionProjectDetail }) {
  return (
    <div className="land-history">
      <p className="helper">
        Карточка заключения открывается по ссылке у номера, остальные ищутся в{" "}
        <a href={project.registryUrl} target="_blank" rel="noreferrer noopener">
          реестре ЕГРЗ <ExternalLink size={12} aria-hidden="true" />
        </a>
      </p>
      <ol>
        {project.conclusions.map((conclusion) => (
          <li key={`c-${conclusion.id}`}>
            <span className="land-history-date">{formatDay(conclusion.issuedOn) ?? "—"}</span>
            <div>
              {conclusion.url ? (
                <a href={conclusion.url} target="_blank" rel="noreferrer noopener">
                  <strong>№ {conclusion.number}</strong> <ExternalLink size={12} aria-hidden="true" />
                </a>
              ) : (
                <strong>№ {conclusion.number}</strong>
              )}
              <span className="table-secondary">{conclusionLine(conclusion)}</span>
              {conclusion.expertName && <span className="table-secondary">Экспертиза: {conclusion.expertName}</span>}
              {conclusion.technicalError && <span className="table-secondary">Исправление: {conclusion.technicalError}</span>}
            </div>
          </li>
        ))}
      </ol>
      <ol>
        {project.events.map((event) => (
          <li key={event.id}>
            <span className="land-history-date">{formatDay(event.eventDate) ?? "—"}</span>
            <div>
              <strong>{event.typeTitle}</strong>
              {event.conclusionNumber && <span className="table-secondary">№ {event.conclusionNumber}</span>}
              <span className="table-secondary">{processingLabels[event.processingStatus]}</span>
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
