import { Fragment, useEffect, useState, type FormEvent } from "react";
import { ChevronDown, ChevronUp, ExternalLink, Search } from "lucide-react";
import { useApp } from "../app/AppProvider";
import type { LandLot, LandLotDetail, LandLotPage, LandReference } from "../domain/models";
import { processingLabels } from "../domain/models";
import {
  RESIDENTIAL,
  SCORED,
  formatDay,
  landStatusBadge,
  landStatusOptions,
  lotFacts,
  lotFilters,
  winnerText,
} from "../domain/land";
import { Spinner } from "./ui";

const PAGE = 20;

/** Block «Торги: земля и недвижимость»: lots of ГИС Торги with filters, status, winner and the history of each lot. */
export default function LandLotsPanel() {
  const { api, sources } = useApp();
  const [reference, setReference] = useState<LandReference | null>(null);
  const [use, setUse] = useState<string>(SCORED);
  const [status, setStatus] = useState("");
  const [property, setProperty] = useState("");
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState<LandLotPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState<LandLotDetail | null>(null);
  const [opening, setOpening] = useState<number | null>(null);
  const lots = sources.find((source) => source.kind === "torgi")?.land?.lots ?? 0;
  useEffect(() => {
    let current = true;
    api
      .landReference()
      .then((result) => current && setReference(result))
      .catch(() => current && setReference(null));
    return () => {
      current = false;
    };
  }, [api]);
  useEffect(() => {
    let current = true;
    setLoading(true);
    api
      .landLots(lotFilters(use, status, property, search, 0, PAGE))
      .then((result) => {
        if (!current) return;
        setPage(result);
        setError(null);
      })
      .catch((failure: unknown) => {
        if (current) setError(failure instanceof Error ? failure.message : "Не удалось загрузить лоты.");
      })
      .finally(() => current && setLoading(false));
    return () => {
      current = false;
    };
  }, [api, use, status, property, search, lots]);
  async function more() {
    if (!page) return;
    setLoading(true);
    try {
      const next = await api.landLots(lotFilters(use, status, property, search, page.items.length, PAGE));
      setPage({ ...next, items: [...page.items, ...next.items] });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Не удалось загрузить лоты.");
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
      setOpen(await api.landLot(id));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Не удалось открыть лот.");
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
    <section className="panel land-panel" aria-labelledby="land-title">
      <div className="panel-heading">
        <div>
          <h2 id="land-title">Торги: земля и недвижимость</h2>
          <p>
            Открытые данные ГИС Торги по Свердловской области: участки, производственная и коммерческая недвижимость. Публикация лота
            — только контекст. С компанией событие связывается, когда победитель или сторона договора — юрлицо с ИНН. Жилая застройка
            показывается отдельно и в инвестиционные сигналы не идёт.
          </p>
        </div>
      </div>
      <form className="filters land-filters" onSubmit={submit}>
        <div className="field">
          <label htmlFor="land-use">Назначение</label>
          <select id="land-use" value={use} onChange={(event) => setUse(event.target.value)}>
            <option value={SCORED}>Все, кроме жилой застройки</option>
            {classes.map((item) => (
              <option key={item.code} value={item.code}>
                {item.title}
              </option>
            ))}
            <option value={RESIDENTIAL}>Жилая застройка (контекст)</option>
            <option value="">Все лоты</option>
          </select>
        </div>
        <div className="field">
          <label htmlFor="land-status">Статус</label>
          <select id="land-status" value={status} onChange={(event) => setStatus(event.target.value)}>
            {landStatusOptions.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="land-property">Объект</label>
          <select id="land-property" value={property} onChange={(event) => setProperty(event.target.value)}>
            <option value="">Любой</option>
            {(reference?.propertyTypes ?? []).map((item) => (
              <option key={item.code} value={item.code}>
                {item.title}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="land-query">Поиск</label>
          <div className="land-search">
            <input
              id="land-query"
              type="search"
              value={query}
              placeholder="Кадастровый номер, адрес, победитель"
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
            <Spinner /> Загружаем лоты…
          </div>
        ) : !page.items.length ? (
          <p className="helper">
            {lots
              ? "Под фильтр лотов нет."
              : "Лотов пока нет: источник «ГИС Торги» собирает открытые данные по расписанию в сервисе collector."}
          </p>
        ) : (
          <LandLotTable lots={page.items} open={open} opening={opening} onToggle={(id) => void toggle(id)} />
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
  lots: LandLot[];
  open: LandLotDetail | null;
  opening: number | null;
  onToggle: (id: number) => void;
}

export function LandLotTable({ lots, open, opening, onToggle }: TableProps) {
  return (
    <div className="table-scroll">
      <table className="land-table">
        <caption className="sr-only">Лоты торгов: объект, место, параметры, статус</caption>
        <thead>
          <tr>
            <th scope="col">Лот</th>
            <th scope="col">Объект и назначение</th>
            <th scope="col">Место</th>
            <th scope="col">Площадь и цена</th>
            <th scope="col">Статус</th>
          </tr>
        </thead>
        <tbody>
          {lots.map((lot) => {
            const facts = lotFacts(lot);
            const expanded = open?.id === lot.id;
            const winner = winnerText(lot);
            return (
              <Fragment key={lot.id}>
                <tr className={lot.scored ? undefined : "land-context"}>
                  <td>
                    <span className="land-title">{lot.title}</span>
                    <span className="table-secondary">
                      {lot.url ? (
                        <a href={lot.url} target="_blank" rel="noreferrer noopener">
                          Извещение {lot.noticeNumber}, лот {lot.lotNumber} <ExternalLink size={12} aria-hidden="true" />
                        </a>
                      ) : (
                        `Извещение ${lot.noticeNumber}, лот ${lot.lotNumber}`
                      )}
                    </span>
                    <button className="text-button" aria-expanded={expanded} onClick={() => onToggle(lot.id)}>
                      {opening === lot.id ? <Spinner /> : expanded ? <ChevronUp size={14} aria-hidden="true" /> : <ChevronDown size={14} aria-hidden="true" />}
                      История лота
                    </button>
                  </td>
                  <td>
                    {facts.what}
                    <span className="table-secondary">{facts.use}</span>
                    {!lot.scored && <span className="badge status-exported">не в сигналах</span>}
                  </td>
                  <td>
                    {facts.place}
                    {facts.where && <span className="table-secondary">{facts.where}</span>}
                  </td>
                  <td className="numeric-cell">
                    {facts.size ?? "—"}
                    {facts.price && (
                      <span className="table-secondary">
                        {facts.priceLabel}: <span className="land-nowrap">{facts.price}</span>
                      </span>
                    )}
                    {facts.term && <span className="table-secondary">срок {facts.term}</span>}
                  </td>
                  <td>
                    <span className={`badge ${landStatusBadge[lot.status] ?? "status-review"}`}>{lot.statusTitle}</span>
                    {facts.until && <span className="table-secondary">{facts.until}</span>}
                    {facts.auction && <span className="table-secondary">{facts.auction}</span>}
                    {winner && <span className="table-secondary">{winner}</span>}
                  </td>
                </tr>
                {expanded && open && (
                  <tr className="land-history-row">
                    <td colSpan={5}>
                      <LandLotHistory lot={open} />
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

/** Events of a lot from publication to the contract, with how each was linked. */
export function LandLotHistory({ lot }: { lot: LandLotDetail }) {
  return (
    <div className="land-history">
      <p className="helper">
        {lot.biddingType ?? "Торги"}
        {lot.biddingForm && ` · ${lot.biddingForm}`}
        {lot.organizerName && ` · организатор: ${lot.organizerName}`}
        {lot.landCategory && ` · ${lot.landCategory}`}
      </p>
      <ol>
        {lot.events.map((event) => (
          <li key={event.id}>
            <span className="land-history-date">{formatDay(event.eventDate) ?? "—"}</span>
            <div>
              <strong>{event.typeTitle}</strong>
              {event.status && <span className="table-secondary">{event.status}</span>}
              {event.inn && (
                <span className="table-secondary">
                  {event.companyName}, ИНН {event.inn}
                </span>
              )}
              <span className="table-secondary">{processingLabels[event.processingStatus]}</span>
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
