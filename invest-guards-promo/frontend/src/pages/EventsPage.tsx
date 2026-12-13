import { useEffect, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Activity, ArrowLeft, ArrowRight, Search, Star } from "lucide-react";
import { useApp } from "../app/AppProvider";
import { processingLabels, processingStatuses, type EventPage, type EventType } from "../domain/models";
import { eventFilters, eventValue, hasEventFilters, pageCount } from "../domain/eventFeed";
import { dayLabel } from "../domain/projects";
import { WATCHLIST_LABEL } from "../domain/watchlist";
import { EventDrawer } from "../components/EventDrawer";
import { Spinner } from "../components/ui";

const FREE_TEXT = ["company", "inn", "municipality", "from", "to"] as const;

export default function EventsPage() {
  const { api, sources } = useApp();
  const [params, setParams] = useSearchParams();
  const { filters, page } = eventFilters(params);
  const key = JSON.stringify(filters);
  const [data, setData] = useState<EventPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [types, setTypes] = useState<EventType[]>([]);
  const [version, setVersion] = useState(0);
  const eventSources = sources.filter((source) => source.produces === "events");
  const sourceNames = Object.fromEntries(sources.map((source) => [source.id, source.name]));
  const opened = Number.parseInt(params.get("event") ?? "", 10);

  useEffect(() => {
    api.eventTypes().then(setTypes).catch(() => setTypes([]));
  }, [api]);
  useEffect(() => {
    let current = true;
    setLoading(true);
    api
      .events(JSON.parse(key))
      .then((result) => {
        if (!current) return;
        setData(result);
        setError(null);
      })
      .catch((reason: unknown) => {
        if (current) setError(reason instanceof Error ? reason.message : "Не удалось загрузить события.");
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [api, key, version]);

  const update = (changes: Record<string, string | undefined>, keepPage = false) => {
    const next = new URLSearchParams(params);
    for (const [name, value] of Object.entries(changes)) {
      if (value) next.set(name, value);
      else next.delete(name);
    }
    if (!keepPage) next.delete("page");
    setParams(next, { replace: true });
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    update(Object.fromEntries(FREE_TEXT.map((name) => [name, String(form.get(name) ?? "").trim() || undefined])));
  };
  const open = (id: number | null) => {
    const next = new URLSearchParams(params);
    if (id) next.set("event", String(id));
    else next.delete("event");
    setParams(next, { replace: !id });
  };
  const total = data?.total ?? 0;
  const pages = pageCount(total);
  const filtered = hasEventFilters(filters);

  return (
    <>
      <div className="page-intro">
        <div>
          <span className="eyebrow">Структурированные сигналы</span>
          <h1>Лента событий</h1>
          <p>События источников: торги, экспертиза, вакансии, данные ресурсоснабжающих организаций и ведомств.</p>
        </div>
        <span className="context-tag">
          <Activity size={16} aria-hidden="true" />
          {total.toLocaleString("ru")} {filtered ? "по фильтрам" : "всего"}
        </span>
      </div>
      <section className="panel" aria-labelledby="events-title">
        <div className="panel-heading">
          <div>
            <h2 id="events-title">События</h2>
            <p>Откройте событие, чтобы увидеть исходные данные, версии и карточки, с которыми оно связано.</p>
          </div>
          <button className={`filter-chip ${filters.processing === "review" ? "filter-chip-active" : ""}`}
            aria-pressed={filters.processing === "review"}
            onClick={() => update({ processing: filters.processing === "review" ? undefined : "review" })}>
            Нужна проверка аналитика
          </button>
        </div>
        <form className="filters events-filters" onSubmit={submit} key={params.toString()}>
          <div className="field">
            <label htmlFor="events-type">Тип события</label>
            <select id="events-type" value={filters.type?.[0] ?? ""} onChange={(e) => update({ type: e.target.value || undefined })}>
              <option value="">Все типы</option>
              {types.filter((type) => !type.deprecated || filters.type?.includes(type.code))
                .sort((a, b) => a.title.localeCompare(b.title, "ru"))
                .map((type) => <option key={type.code} value={type.code}>{type.title}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="events-processing">Обработка</label>
            <select id="events-processing" value={filters.processing ?? ""} onChange={(e) => update({ processing: e.target.value || undefined })}>
              <option value="">Любая</option>
              {processingStatuses.map((status) => <option key={status} value={status}>{processingLabels[status]}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="events-source">Источник</label>
            <select id="events-source" value={filters.source ?? ""} onChange={(e) => update({ source: e.target.value || undefined })}>
              <option value="">Все источники</option>
              {[...eventSources, ...(filters.source && !eventSources.some((s) => s.id === filters.source) ? [{ id: filters.source, name: filters.source }] : [])]
                .map((source) => <option key={source.id} value={source.id}>{source.name}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="events-watchlist">Организации</label>
            <select id="events-watchlist" value={filters.watchlist === undefined ? "" : filters.watchlist ? "1" : "0"}
              onChange={(e) => update({ watchlist: e.target.value || undefined })}>
              <option value="">Все</option>
              <option value="1">Только важные</option>
              <option value="0">Кроме важных</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="events-company">Компания</label>
            <input id="events-company" name="company" maxLength={200} defaultValue={filters.company ?? ""} placeholder="Часть названия" />
          </div>
          <div className="field">
            <label htmlFor="events-inn">ИНН</label>
            <input id="events-inn" name="inn" inputMode="numeric" maxLength={12} defaultValue={params.get("inn") ?? ""} />
          </div>
          <div className="field">
            <label htmlFor="events-municipality">Муниципалитет</label>
            <input id="events-municipality" name="municipality" maxLength={120} defaultValue={filters.municipality ?? ""} />
          </div>
          <div className="field">
            <label htmlFor="events-from">С даты</label>
            <input id="events-from" name="from" type="date" defaultValue={filters.dateFrom ?? ""} />
          </div>
          <div className="field">
            <label htmlFor="events-to">По дату</label>
            <input id="events-to" name="to" type="date" defaultValue={filters.dateTo ?? ""} />
          </div>
          <div className="field events-submit">
            <button className="button button-primary" type="submit">
              <Search size={16} aria-hidden="true" /> Найти
            </button>
          </div>
        </form>
        <div className="results-strip">
          <span aria-live="polite" role="status">
            {loading ? "Загружаем…" : `Событий: ${total.toLocaleString("ru")}`}
            {params.get("inn") && !filters.inn ? " · ИНН должен содержать 10 или 12 цифр, фильтр не применён" : ""}
          </span>
          {filtered && (
            <button className="text-button" onClick={() => setParams(new URLSearchParams(), { replace: true })}>
              Сбросить фильтры
            </button>
          )}
        </div>
        {error && <div className="error-summary" role="alert">{error}</div>}
        {data && data.items.length > 0 ? (
          <div className="table-scroll events-body">
            <table className="events-table">
              <caption className="sr-only">События источников</caption>
              <thead>
                <tr>
                  <th scope="col">Дата</th>
                  <th scope="col">Событие</th>
                  <th scope="col">Организация</th>
                  <th scope="col">Источник</th>
                  <th scope="col">Обработка</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((event) => (
                  <tr key={event.id} onClick={() => open(event.id)}>
                    <td className="nowrap">{dayLabel(event.eventDate)}</td>
                    <td>
                      <button className="company-link" onClick={(e) => { e.stopPropagation(); open(event.id); }}>
                        {event.typeTitle}
                      </button>
                      <span className="table-secondary">{event.title}</span>
                      {eventValue(event.value, event.valueUnit) && <span className="case-id">{eventValue(event.value, event.valueUnit)}</span>}
                    </td>
                    <td>
                      {event.companyName ?? <span className="table-secondary">не указана</span>}
                      <span className="table-secondary">
                        {[event.inn && `ИНН ${event.inn}`, event.municipality].filter(Boolean).join(" · ")}
                      </span>
                      {event.watchlist && (
                        <span className="watchlist-chip">
                          <Star size={11} aria-hidden="true" />
                          {WATCHLIST_LABEL}
                        </span>
                      )}
                    </td>
                    <td className="table-secondary">{sourceNames[event.sourceId] ?? event.sourceId}</td>
                    <td>
                      <span className={`processing-chip processing-${event.processingStatus}`}>{processingLabels[event.processingStatus]}</span>
                      {event.candidates.map((card) => (
                        <Link key={card.id} className="case-id" to={`/queue?case=${encodeURIComponent(card.id)}`} onClick={(e) => e.stopPropagation()}>
                          {card.id}
                        </Link>
                      ))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          !loading && !error && (
            <div className="empty-state">
              <Activity size={30} aria-hidden="true" />
              <h3>{filtered ? "Под эти фильтры событий нет" : "Событий пока нет"}</h3>
              <p>
                {filtered
                  ? "Измените условия или сбросьте фильтры."
                  : "События появятся после сбора подключённых источников или загрузки CSV от организаций."}
              </p>
              {filtered ? (
                <button className="button" onClick={() => setParams(new URLSearchParams(), { replace: true })}>Показать все события</button>
              ) : (
                <Link className="button" to="/sources">Открыть источники</Link>
              )}
            </div>
          )
        )}
        {loading && !data && <p className="helper" role="status"><Spinner /> Загружаем события…</p>}
        {pages > 1 && (
          <nav className="pager" aria-label="Страницы событий">
            <button className="button button-small" disabled={page <= 1} onClick={() => update({ page: String(page - 1) }, true)}>
              <ArrowLeft size={15} aria-hidden="true" /> Назад
            </button>
            <span>Страница {page} из {pages}</span>
            <button className="button button-small" disabled={page >= pages} onClick={() => update({ page: String(page + 1) }, true)}>
              Вперёд <ArrowRight size={15} aria-hidden="true" />
            </button>
          </nav>
        )}
      </section>
      {Number.isFinite(opened) && opened > 0 && (
        <EventDrawer key={opened} id={opened} onClose={() => open(null)} onChanged={() => setVersion((v) => v + 1)} />
      )}
    </>
  );
}
