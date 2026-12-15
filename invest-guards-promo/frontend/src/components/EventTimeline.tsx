import { Link } from "react-router-dom";
import { Link2, Unlink } from "lucide-react";
import { confidenceLabels, type Assessment, type Confidence, type TimelineItem } from "../domain/models";
import { eventMarks, signed } from "../domain/assessment";
import { selectionKey } from "../domain/projects";
import { Spinner } from "./ui";

export function ConfidenceBadge({ value }: { value: Confidence | null }) {
  if (!value) return null;
  return <span className={`confidence-badge confidence-${value}`}>{confidenceLabels[value]}</span>;
}

/** Events, publications and notes of the project in time order, with what each event adds to the score. */
export function EventTimeline({
  timeline,
  loaded,
  assessment,
  selected,
  busy,
  pending,
  onToggle,
  onConfirm,
  onUnlink,
}: {
  timeline: TimelineItem[];
  loaded: boolean;
  assessment: Assessment | null;
  selected: Set<string>;
  busy: boolean;
  pending: string | null;
  onToggle: (item: TimelineItem) => void;
  onConfirm: (eventId: number) => void;
  onUnlink: (eventId: number) => void;
}) {
  const marks = eventMarks(assessment);
  return (
    <>
      <h4 id="timeline-title">
        История инвестиционной активности <span className="count-pill">{timeline.length}</span>
      </h4>
      {timeline.length === 0 ? (
        <p className="helper">{loaded ? "У проекта пока нет событий и публикаций." : "Загружаем…"}</p>
      ) : (
        <ul className="project-list" aria-labelledby="timeline-title">
          {timeline.map((item, index) => {
            const key = selectionKey(item);
            const mark = item.eventId !== null ? marks.get(item.eventId) : undefined;
            return (
              <li key={key ?? `note-${index}`} className="project-item">
                <div className="project-item-head">
                  {key ? (
                    <input type="checkbox" aria-label={`Отметить для отдельного проекта: ${item.title}`} checked={selected.has(key)}
                      disabled={busy} onChange={() => onToggle(item)} />
                  ) : (
                    <span className="project-item-spacer" aria-hidden="true" />
                  )}
                  <div>
                    <strong>{item.typeTitle ?? (item.kind === "manual" ? "Заметка" : "Публикация")}</strong>
                    <span className="table-secondary">
                      {item.displayDate} · {item.url ? <a href={item.url} target="_blank" rel="noreferrer noopener">{item.source}</a> : item.source}
                      {item.municipality ? ` · ${item.municipality}` : ""}
                      {item.eventId !== null && (
                        <> · <Link to={`/events?event=${item.eventId}`}>событие #{item.eventId}</Link></>
                      )}
                    </span>
                    <p>{item.title}</p>
                  </div>
                  <span className="timeline-badges">
                    <ConfidenceBadge value={item.confidence} />
                    {mark && mark.contribution > 0 && (
                      <span className="contribution-chip" title="Вклад в инвестиционный потенциал">
                        {signed(mark.contribution)}
                      </span>
                    )}
                    {mark?.barrier && (
                      <span className={`barrier-chip ${mark.resolved ? "barrier-resolved" : ""}`}
                        title={mark.resolved ? "Препятствие снято более поздним событием" : "Препятствие реализации"}>
                        {mark.barrier}
                        {mark.resolved ? " · снято" : ""}
                      </span>
                    )}
                  </span>
                </div>
                {item.eventId !== null && item.confidence && (
                  <div className="inline-actions project-item-actions">
                    {item.confidence !== "confirmed" && (
                      <button className="text-button" disabled={busy} onClick={() => onConfirm(item.eventId!)}>
                        {pending === `link:${item.eventId}` ? <Spinner /> : <Link2 size={14} aria-hidden="true" />} Подтвердить
                      </button>
                    )}
                    <button className="text-button" disabled={busy} onClick={() => onUnlink(item.eventId!)}>
                      {pending === `unlink:${item.eventId}` ? <Spinner /> : <Unlink size={14} aria-hidden="true" />} Не относится к проекту
                    </button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}
