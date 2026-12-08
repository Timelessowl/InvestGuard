import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, Building2, FolderOpen, Radio, Search } from "lucide-react";
import { useApp } from "../app/AppProvider";
import { Spinner, StatCard, StatusBadge } from "../components/ui";
import { asStatus, eventPlacement, projectsLabel, signalsLabel } from "../domain/companies";
import { plural } from "../domain/imports";
import type { OrganizationDetail, OrganizationSummary, SourceEvent } from "../domain/models";
import { dayLabel } from "../domain/projects";

const PAGE = 50;

/** How a company, its projects and its signals fit together: shown on both views of the page. */
function HowItFits() {
  return (
    <ol className="company-model" aria-label="Как устроены компании и проекты">
      <li>
        <Building2 size={18} aria-hidden="true" />
        <div>
          <strong>Компания</strong>
          <span>Юрлицо по ИНН. Одна на все источники.</span>
        </div>
      </li>
      <li>
        <FolderOpen size={18} aria-hidden="true" />
        <div>
          <strong>Проекты</strong>
          <span>Карточки в очереди, по одной на площадку: завод в Ревде и склад в Тагиле — два проекта.</span>
        </div>
      </li>
      <li>
        <Radio size={18} aria-hidden="true" />
        <div>
          <strong>Сигналы</strong>
          <span>Вакансии, торги, экспертиза, новости. Попадают в проект своей площадки или ждут второго признака.</span>
        </div>
      </li>
    </ol>
  );
}

export default function CompaniesPage() {
  const { id } = useParams();
  return id ? <CompanyView id={Number(id)} /> : <CompanyList />;
}

function CompanyList() {
  const { api } = useApp();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const inn = params.get("inn") ?? undefined;
  const [query, setQuery] = useState(params.get("q") ?? "");
  const [withProjects, setWithProjects] = useState(params.get("projects") === "1");
  const [items, setItems] = useState<OrganizationSummary[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const page = await api.organizations({ q: query || undefined, inn, withProjects, limit: PAGE });
        if (cancelled) return;
        // A link by INN opens the company itself.
        if (inn && page.items.length === 1) {
          navigate(`/companies/${page.items[0].id}`, { replace: true });
          return;
        }
        setItems(page.items);
        setTotal(page.total);
        setError(null);
      } catch (reason) {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "Не удалось загрузить компании.");
      }
    }, query ? 300 : 0);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [api, navigate, query, inn, withProjects]);

  function remember(next: { q?: string; projects?: boolean }) {
    const values = new URLSearchParams();
    const q = next.q ?? query;
    if (q) values.set("q", q);
    if (next.projects ?? withProjects) values.set("projects", "1");
    setParams(values, { replace: true });
  }

  async function more() {
    if (!items) return;
    setLoadingMore(true);
    try {
      const page = await api.organizations({ q: query || undefined, inn, withProjects, limit: PAGE, offset: items.length });
      setItems([...items, ...page.items]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Не удалось загрузить компании.");
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <>
      <div className="page-intro">
        <div>
          <span className="eyebrow">Компании и их проекты</span>
          <h1>Компании</h1>
          <p>Все компании, о которых что-то нашли источники, с их проектами в очереди и сигналами.</p>
        </div>
      </div>
      <HowItFits />
      <section className="panel queue-panel" aria-labelledby="companies-title">
        <div className="panel-heading">
          <div>
            <h2 id="companies-title">
              Компании <span className="count-pill">{total}</span>
            </h2>
            <p>Сверху компании с проектами, дальше — с большим числом сигналов.</p>
          </div>
        </div>
        <div className="filters companies-filters">
          <div className="field search-field">
            <label htmlFor="companies-search">Поиск</label>
            <div className="input-with-icon">
              <Search size={18} aria-hidden="true" />
              <input
                id="companies-search"
                type="search"
                value={query}
                placeholder="Название или ИНН"
                onChange={(event) => {
                  setQuery(event.target.value);
                  remember({ q: event.target.value });
                }}
              />
            </div>
          </div>
          <label className="check-field">
            <input
              type="checkbox"
              checked={withProjects}
              onChange={(event) => {
                setWithProjects(event.target.checked);
                remember({ projects: event.target.checked });
              }}
            />
            Только с проектами
          </label>
        </div>
        {inn && (
          <div className="results-strip">
            <span>ИНН {inn}</span>
            <Link className="text-button" to="/companies">Все компании</Link>
          </div>
        )}
        {error ? (
          <div className="inline-error" role="alert">{error}</div>
        ) : !items ? (
          <div className="loading-state" role="status">
            <Spinner /> Загружаем компании…
          </div>
        ) : items.length ? (
          <>
            <div className="table-scroll">
              <table className="companies-table">
                <caption className="sr-only">Компании из источников</caption>
                <thead>
                  <tr>
                    <th scope="col">Компания</th>
                    <th scope="col">Проекты</th>
                    <th scope="col">Сигналы</th>
                    <th scope="col">Последний сигнал</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((item) => (
                    <tr key={item.id} onClick={() => navigate(`/companies/${item.id}`)}>
                      <td>
                        <Link className="company-link" to={`/companies/${item.id}`} onClick={(event) => event.stopPropagation()}>
                          {item.name}
                          <ArrowRight size={14} aria-hidden="true" />
                        </Link>
                        <span className="table-secondary">ИНН {item.inn ?? "не известен"}</span>
                      </td>
                      <td>
                        {item.projects ? <span className="project-count">{projectsLabel(item.projects)}</span> : <span className="table-secondary">нет</span>}
                      </td>
                      <td className="numeric-cell">{item.events || "—"}</td>
                      <td className="table-secondary-cell">{item.lastEventDate ? dayLabel(item.lastEventDate) : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {items.length < total && (
              <div className="load-more">
                <button className="button" disabled={loadingMore} onClick={() => void more()}>
                  {loadingMore && <Spinner />}Показать ещё
                </button>
                <span className="table-secondary">Показано {items.length} из {total}</span>
              </div>
            )}
          </>
        ) : (
          <div className="empty-state">
            <Search size={30} aria-hidden="true" />
            <h3>Компаний не нашлось</h3>
            <p>{inn ? "Компании с таким ИНН в источниках ещё нет." : "Попробуйте другое название или ИНН."}</p>
          </div>
        )}
      </section>
    </>
  );
}

function CompanyView({ id }: { id: number }) {
  const { api, sources } = useApp();
  const [company, setCompany] = useState<OrganizationDetail | null>(null);
  const [events, setEvents] = useState<SourceEvent[]>([]);
  const [eventTotal, setEventTotal] = useState(0);
  const [signalTotal, setSignalTotal] = useState(0);
  // Single vacancies are already counted in the hiring signals: hidden unless asked for.
  const [vacancies, setVacancies] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const sourceNames = Object.fromEntries(sources.map((source) => [source.id, source.name]));

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.organization(id), api.organizationEvents(id, 0, vacancies)])
      .then(([detail, page]) => {
        if (cancelled) return;
        setCompany(detail);
        setEvents(page.items);
        setEventTotal(page.total);
        if (!vacancies) setSignalTotal(page.total);
        setError(null);
      })
      .catch((reason) => !cancelled && setError(reason instanceof Error ? reason.message : "Не удалось загрузить компанию."));
    return () => {
      cancelled = true;
    };
  }, [api, id, vacancies]);
  useEffect(() => {
    setCompany(null);
    setVacancies(false);
  }, [id]);

  async function more() {
    setLoadingMore(true);
    try {
      const page = await api.organizationEvents(id, events.length, vacancies);
      setEvents([...events, ...page.items]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Не удалось загрузить сигналы.");
    } finally {
      setLoadingMore(false);
    }
  }

  if (error) {
    return (
      <>
        <Link className="back-link" to="/companies"><ArrowLeft size={16} aria-hidden="true" /> Все компании</Link>
        <div className="inline-error" role="alert">{error}</div>
      </>
    );
  }
  if (!company) {
    return (
      <div className="loading-state" role="status">
        <Spinner /> Загружаем компанию…
      </div>
    );
  }
  const otherNames = company.names.filter((name) => name !== company.name).slice(0, 4);
  const vacancyCount = Math.max(company.events - signalTotal, 0);
  const waiting = events.filter((event) => eventPlacement(event).tone === "waiting").length;
  return (
    <>
      <Link className="back-link" to="/companies"><ArrowLeft size={16} aria-hidden="true" /> Все компании</Link>
      <div className="page-intro">
        <div>
          <span className="eyebrow">
            Компания · ИНН {company.inn ?? "не известен"}
            {company.ogrn ? ` · ОГРН ${company.ogrn}` : ""}
          </span>
          <h1>{company.name}</h1>
          {otherNames.length > 0 && <p>В источниках также: {otherNames.join(", ")}</p>}
        </div>
      </div>
      <div className="stats-grid company-stats">
        <StatCard
          label="Проекты"
          value={company.projects.length}
          note={company.projects.length ? "Карточки в очереди, по одной на площадку" : "Пока ни одной карточки"}
          icon={<FolderOpen size={20} aria-hidden="true" />}
          accent
        />
        <StatCard
          label="Сигналы"
          value={signalTotal}
          note={[
            company.lastEventDate ? `Последний ${dayLabel(company.lastEventDate)}` : "Сигналов нет",
            vacancyCount ? `ещё ${plural(vacancyCount, ["вакансия", "вакансии", "вакансий"])} ${vacancyCount % 10 === 1 && vacancyCount % 100 !== 11 ? "учтена" : "учтены"} в сигналах найма` : "",
          ].filter(Boolean).join(", ")}
          icon={<Radio size={20} aria-hidden="true" />}
        />
        <StatCard
          label="Ждут второго признака"
          value={waiting}
          note={events.length < eventTotal ? `Среди ${events.length} последних сигналов` : "Сами по себе карточку не создают"}
          icon={<Building2 size={20} aria-hidden="true" />}
        />
      </div>

      <section className="panel" aria-labelledby="company-projects-title">
        <div className="panel-heading">
          <div>
            <h2 id="company-projects-title">
              Проекты компании <span className="count-pill">{company.projects.length}</span>
            </h2>
            <p>Каждый проект — отдельная карточка в очереди со своей площадкой, стадией и решением.</p>
          </div>
        </div>
        {company.projects.length ? (
          <ul className="company-projects">
            {company.projects.map((project) => (
              <li key={project.id}>
                <Link to={`/queue?case=${encodeURIComponent(project.id)}`} className="company-project">
                  <span className="company-project-place">{project.city || "Площадка не указана"}</span>
                  <span className="company-project-type">{project.projectType || project.signal || "О чём проект, пока не указано"}</span>
                  <span className="company-project-meta">
                    <StatusBadge status={asStatus(project.status)} />
                    <span className="table-secondary">{project.stage} · {signalsLabel(project.events)}</span>
                  </span>
                  <span className="case-id">{project.id} <ArrowRight size={14} aria-hidden="true" /></span>
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <p className="helper company-empty">
            Проектов пока нет. Карточка появится, когда в одном муниципалитете сойдутся сигналы двух разных видов, например
            вакансии и заключение экспертизы. Если о компании уже есть карточка из новостей без ИНН, откройте её и выберите
            эту компанию — сигналы подтянутся.
          </p>
        )}
        {company.relations.length > 0 && (
          <>
            <h3 className="company-subtitle">Связанные организации</h3>
            <ul className="company-relations">
              {company.relations.map((relation) => (
                <li key={relation.id}>
                  <Link to={`/companies/${relation.organization.id}`}>{relation.organization.name}</Link>
                  <span className="table-secondary">{relation.label}</span>
                </li>
              ))}
            </ul>
          </>
        )}
      </section>

      <section className="panel" aria-labelledby="company-events-title">
        <div className="panel-heading">
          <div>
            <h2 id="company-events-title">
              Сигналы компании <span className="count-pill">{eventTotal}</span>
            </h2>
            <p>Всё, что источники нашли по этой компании, и где каждый сигнал сейчас: в проекте или ждёт.</p>
          </div>
          {vacancyCount > 0 && (
            <label className="check-field">
              <input type="checkbox" checked={vacancies} onChange={(event) => setVacancies(event.target.checked)} />
              Показать отдельные вакансии ({vacancyCount})
            </label>
          )}
        </div>
        {events.length ? (
          <>
            <div className="table-scroll">
              <table className="company-events">
                <caption className="sr-only">Сигналы компании</caption>
                <thead>
                  <tr>
                    <th scope="col">Дата</th>
                    <th scope="col">Сигнал</th>
                    <th scope="col">Где</th>
                    <th scope="col">Куда попал</th>
                  </tr>
                </thead>
                <tbody>
                  {events.map((event) => {
                    const placement = eventPlacement(event);
                    return (
                      <tr key={event.id}>
                        <td className="table-secondary-cell">{dayLabel(event.eventDate)}</td>
                        <td>
                          <strong className="company-event-type">{event.typeTitle}</strong>
                          {event.url ? (
                            <a href={event.url} target="_blank" rel="noreferrer noopener">{event.title}</a>
                          ) : (
                            <span>{event.title}</span>
                          )}
                          <span className="table-secondary">{sourceNames[event.sourceId] ?? event.sourceId}</span>
                        </td>
                        <td className="table-secondary-cell">{event.municipality ?? "не указано"}</td>
                        <td>
                          <span className={`placement placement-${placement.tone}`}>{placement.label}</span>
                          {placement.cards.map((card) => (
                            <Link key={card.id} className="placement-card" to={`/queue?case=${encodeURIComponent(card.id)}`}>
                              {card.id} · {card.note}
                            </Link>
                          ))}
                          {placement.reason && <span className="table-secondary">{placement.reason}</span>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {events.length < eventTotal && (
              <div className="load-more">
                <button className="button" disabled={loadingMore} onClick={() => void more()}>
                  {loadingMore && <Spinner />}Показать ещё
                </button>
                <span className="table-secondary">Показано {events.length} из {eventTotal}</span>
              </div>
            )}
          </>
        ) : (
          <p className="helper company-empty">Сигналов по этой компании пока нет.</p>
        )}
      </section>
    </>
  );
}
