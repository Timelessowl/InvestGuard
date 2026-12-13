import { Link } from "react-router-dom";
import { Construction } from "lucide-react";
import type { Assessment } from "../domain/models";
import { scoreText } from "../domain/assessment";

/** Barriers found in events and texts; resolved ones stay visible with the fact that resolved them. */
export function BarriersPanel({ assessment }: { assessment: Assessment | null }) {
  const barriers = assessment?.barriers ?? [];
  const active = barriers.filter((barrier) => !barrier.resolved).length;
  return (
    <section className="detail-section barriers-panel" aria-labelledby="barriers-title">
      <h3 id="barriers-title">
        <Construction size={18} aria-hidden="true" />
        Препятствия реализации проекта <span className="count-pill">{active}</span>
      </h3>
      {barriers.length === 0 ? (
        <p className="helper">
          {assessment
            ? "Препятствий в событиях и публикациях не найдено. Отсутствие событий препятствием не считается."
            : "Оценки пока нет."}
        </p>
      ) : (
        <>
          <p className="helper">Серьёзность препятствий: {scoreText(assessment?.scores.barriers ?? null)} из 100.</p>
          <ul className="project-list">
            {barriers.map((barrier) => (
              <li key={barrier.ref} className={`project-item barrier-item ${barrier.resolved ? "barrier-item-resolved" : ""}`}>
                <div className="project-item-head">
                  <span className="project-item-spacer" aria-hidden="true" />
                  <div>
                    <strong>{barrier.kindTitle || barrier.title}</strong>
                    <span className="table-secondary">
                      {[barrier.date, barrier.source, barrier.basis === "text" ? "найдено в тексте" : barrier.title].filter(Boolean).join(" · ")}
                      {barrier.eventId !== null && (
                        <> · <Link to={`/events?event=${barrier.eventId}`}>событие #{barrier.eventId}</Link></>
                      )}
                      {barrier.eventId === null && barrier.url && (
                        <> · <a href={barrier.url} target="_blank" rel="noreferrer noopener">источник</a></>
                      )}
                    </span>
                    {(barrier.quote || barrier.detail) && <p>{barrier.quote ?? barrier.detail}</p>}
                    {barrier.resolved && barrier.resolvedBy && <span className="table-secondary">Снято: {barrier.resolvedBy}</span>}
                  </div>
                  <span className={`barrier-chip ${barrier.resolved ? "barrier-resolved" : ""}`}>
                    {barrier.resolved ? "Снято" : `Серьёзность ${Math.round(barrier.severity)}`}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
