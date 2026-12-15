import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { EyeOff, FilePlus2, Link2, RotateCcw, Star } from "lucide-react";
import { useApp } from "../app/AppProvider";
import { processingLabels, type Confidence, type SourceEventDetail } from "../domain/models";
import { dayLabel, normalizeCardId } from "../domain/projects";
import { eventValue } from "../domain/eventFeed";
import { WATCHLIST_LABEL } from "../domain/watchlist";
import type { EventReviewAction } from "../services/repository";
import { track } from "../services/analytics";
import { ConfidenceBadge } from "./EventTimeline";
import { CloseButton, Modal, Spinner } from "./ui";

const linkedByLabels: Record<string, string> = { rule: "правила", analyst: "аналитик", assistant: "ассистент" };
const reviewLabels: Record<EventReviewAction, string> = {
  relink: "Событие снова проверят правила связывания",
  ignore: "Событие скрыто",
  new_card: "Создана отдельная карточка проекта",
};

function Fact({ label, value }: { label: string; value: string | null | undefined }) {
  if (!value) return null;
  return (
    <div>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

/** One event with its raw data, versions, cards and the analyst's decisions on it. */
export function EventDrawer({ id, onClose, onChanged }: { id: number; onClose: () => void; onChanged: () => void }) {
  const { api, mutate, busy, notify, sources } = useApp();
  const [event, setEvent] = useState<SourceEventDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [cardId, setCardId] = useState("");
  const [reason, setReason] = useState("");
  const load = useCallback(async () => {
    try {
      setEvent(await api.event(id));
      setError(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Не удалось загрузить событие.");
    }
  }, [api, id]);
  useEffect(() => {
    void load();
  }, [load]);

  async function run(key: string, operation: () => Promise<unknown>, success: string) {
    setPending(key);
    setError(null);
    try {
      await mutate(operation);
      track(`event_${key}`, { event: id });
      notify(success);
      await load();
      onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Действие не выполнено. Повторите попытку.");
    } finally {
      setPending(null);
    }
  }
  const note = reason.trim() || undefined;
  const review = (action: EventReviewAction) => void run(action, () => api.reviewEvent(id, action, note), reviewLabels[action]);
  const target = normalizeCardId(cardId);
  const sourceName = sources.find((source) => source.id === event?.sourceId)?.name ?? event?.sourceId;

  return (
    <Modal titleId="event-title" onClose={() => !pending && onClose()} variant="drawer">
      <header className="dialog-header">
        <div>
          <span className="eyebrow">
            Событие #{id}
            {event ? ` · ${event.typeTitle}` : ""}
          </span>
          <h2 id="event-title">{event?.title ?? "Загружаем событие…"}</h2>
          {event && (
            <p>
              {dayLabel(event.eventDate)} · {sourceName}
              {event.municipality ? ` · ${event.municipality}` : ""}
            </p>
          )}
        </div>
        <CloseButton onClick={onClose} label="Закрыть событие" />
      </header>
      <div className="dialog-body candidate-body">
        {error && <div className="error-summary" role="alert">{error}</div>}
        {!event ? (
          !error && <p className="helper" role="status"><Spinner /> Загружаем…</p>
        ) : (
          <>
            <dl className="project-facts">
              <Fact label="Организация" value={event.companyName} />
              <Fact label="ИНН" value={event.inn} />
              <Fact label="ОГРН" value={event.ogrn} />
              <Fact label="Адрес" value={event.address} />
              <Fact label="Кадастровый номер" value={event.cadastralNumber} />
              <Fact label="Значение" value={eventValue(event.value, event.valueUnit)} />
              <Fact label="Статус в источнике" value={event.status} />
              <Fact label="Обработка" value={`${processingLabels[event.processingStatus]}${event.processingReason ? ` · ${event.processingReason}` : ""}`} />
              <Fact label="Собрано" value={new Date(event.collectedAt).toLocaleString("ru")} />
              <Fact label="Дубль события" value={event.duplicateOf ? `#${event.duplicateOf}` : null} />
            </dl>
            {event.watchlist && (
              <span className="watchlist-chip">
                <Star size={11} aria-hidden="true" />
                {WATCHLIST_LABEL}
              </span>
            )}
            {event.url && (
              <p className="helper">
                <a href={event.url} target="_blank" rel="noreferrer noopener">Открыть в источнике</a>
              </p>
            )}

            <section className="detail-section">
              <h3>Карточки проектов <span className="count-pill">{event.links.length}</span></h3>
              {event.links.length === 0 ? (
                <p className="helper">Событие не связано ни с одной карточкой.</p>
              ) : (
                <ul className="project-list">
                  {event.links.map((link) => (
                    <li key={link.id} className="project-item">
                      <div className="project-item-head">
                        <span className="project-item-spacer" aria-hidden="true" />
                        <div>
                          <Link to={`/queue?case=${encodeURIComponent(link.id)}`}>{link.id} · {link.company}</Link>
                          <span className="table-secondary">
                            Связал: {linkedByLabels[link.linkedBy] ?? link.linkedBy} · {new Date(link.createdAt).toLocaleDateString("ru")}
                          </span>
                          {link.reason && <span className="table-secondary">{link.reason}</span>}
                        </div>
                        <ConfidenceBadge value={link.confidence as Confidence} />
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {event.lot && (
              <section className="detail-section">
                <h3>Лот торгов</h3>
                <dl className="project-facts">
                  <Fact label="Лот" value={`${event.lot.noticeNumber} · лот ${event.lot.lotNumber}`} />
                  <Fact label="Статус" value={event.lot.statusTitle} />
                  <Fact label="Назначение" value={event.lot.landUseTitle} />
                  <Fact label="Площадь" value={event.lot.areaM2 ? `${event.lot.areaM2.toLocaleString("ru")} м²` : null} />
                  <Fact label="Победитель" value={event.lot.winnerName ? `${event.lot.winnerName}${event.lot.winnerInn ? `, ИНН ${event.lot.winnerInn}` : ""}` : null} />
                </dl>
              </section>
            )}
            {event.project && (
              <section className="detail-section">
                <h3>Объект экспертизы</h3>
                <dl className="project-facts">
                  <Fact label="Объект" value={event.project.objectName} />
                  <Fact label="Класс" value={event.project.objectClassTitle} />
                  <Fact label="Последнее заключение" value={event.project.latestResultTitle} />
                  <Fact label="Застройщик" value={event.project.developerName} />
                </dl>
              </section>
            )}

            <section className="detail-section">
              <h3>Решение по событию</h3>
              <div className="field">
                <label htmlFor="event-reason">Причина <span>попадёт в историю карточки</span></label>
                <input id="event-reason" maxLength={500} value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} />
              </div>
              <div className="project-merge">
                <div className="field">
                  <label htmlFor="event-card">Связать с карточкой</label>
                  <input id="event-card" placeholder="INV-0000" maxLength={24} value={cardId} disabled={busy}
                    onChange={(e) => setCardId(e.target.value)} />
                </div>
                <button className="button" disabled={busy || !target}
                  onClick={() => target && void run("link", () => api.linkEvent(id, target, { reason: note }), `Событие связано с ${target}`)}>
                  {pending === "link" ? <Spinner /> : <Link2 size={16} aria-hidden="true" />} Связать
                </button>
              </div>
              <div className="inline-actions event-review-actions">
                <button className="button" disabled={busy} onClick={() => review("new_card")}>
                  {pending === "new_card" ? <Spinner /> : <FilePlus2 size={16} aria-hidden="true" />} Отдельный проект
                </button>
                <button className="button" disabled={busy} onClick={() => review("relink")}>
                  {pending === "relink" ? <Spinner /> : <RotateCcw size={16} aria-hidden="true" />} Проверить правилами заново
                </button>
                <button className="button" disabled={busy || event.processingStatus === "ignored"} onClick={() => review("ignore")}>
                  {pending === "ignore" ? <Spinner /> : <EyeOff size={16} aria-hidden="true" />} Скрыть
                </button>
              </div>
              <p className="helper">
                Скрыть можно только событие без подтверждённых связей: сначала отделите его от карточек.
              </p>
            </section>

            <details className="raw-details">
              <summary>Исходные данные источника</summary>
              <pre>{JSON.stringify(event.raw, null, 2)}</pre>
            </details>
            {event.versions.length > 0 && (
              <details className="raw-details">
                <summary>Прежние версии ({event.versions.length})</summary>
                <ol className="history-list">
                  {event.versions.map((version) => (
                    <li key={version.contentHash + version.replacedAt}>
                      <span className="table-secondary">
                        Заменена {new Date(version.replacedAt).toLocaleString("ru")}
                        {version.status ? ` · статус ${version.status}` : ""}
                      </span>
                      <pre>{JSON.stringify(version.fields, null, 2)}</pre>
                    </li>
                  ))}
                </ol>
              </details>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}
