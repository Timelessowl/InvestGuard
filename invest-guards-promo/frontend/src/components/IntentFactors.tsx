import { useState } from "react";
import { Link } from "react-router-dom";
import { Sparkles, Target } from "lucide-react";
import { assessmentScoreKeys, assessmentScoreLabels, type Assessment, type ExplanationItem } from "../domain/models";
import { explanationIsStale, factorFormula, scoreText, signed } from "../domain/assessment";
import { Spinner } from "./ui";

const FACTORS_PREVIEW = 6;

function Refs({ item, assessment }: { item: ExplanationItem; assessment: Assessment }) {
  // References are checked on the server: each one names a fact of this card.
  const byRef = new Map([...assessment.factors, ...assessment.barriers].map((fact) => [fact.ref, fact]));
  return (
    <span className="explanation-refs">
      {item.refs.map((ref) => {
        const fact = byRef.get(ref);
        const label = `[${ref}]`;
        if (fact?.eventId) return <Link key={ref} to={`/events?event=${fact.eventId}`} title={fact.title}>{label}</Link>;
        if (fact?.url) return <a key={ref} href={fact.url} target="_blank" rel="noreferrer noopener" title={fact.title}>{label}</a>;
        return <span key={ref} title={fact?.title}>{label}</span>;
      })}
    </span>
  );
}

/** Explained lead score: six estimates, stage, lead categories and every factor with its source; the AI only explains. */
export function IntentFactors({
  assessment,
  loading,
  error,
  aiConfigured,
  explaining,
  onExplain,
}: {
  assessment: Assessment | null;
  loading: boolean;
  error: string | null;
  aiConfigured: boolean;
  explaining: boolean;
  onExplain: () => void;
}) {
  const [allFactors, setAllFactors] = useState(false);
  const factors = assessment?.factors ?? [];
  const shown = allFactors ? factors : factors.slice(0, FACTORS_PREVIEW);
  const explanation = assessment?.explanation ?? null;
  return (
    <section className="detail-section intent-panel" aria-labelledby="intent-title">
      <h3 id="intent-title">
        <Target size={18} aria-hidden="true" />
        Признаки инвестиционного намерения
      </h3>
      {error && <div className="error-summary" role="alert">{error}</div>}
      {!assessment ? (
        <p className="helper">{loading ? "Считаем оценку…" : "Оценки пока нет: она появится после фонового пересчёта."}</p>
      ) : (
        <>
          <dl className="score-grid">
            {assessmentScoreKeys.map((key) => {
              const value = assessment.scores[key];
              return (
                <div key={key} className={value === null ? "score-empty" : key === "barriers" ? "score-barrier" : ""}>
                  <dt>{assessmentScoreLabels[key]}</dt>
                  <dd>
                    {scoreText(value)}
                    {value !== null && <small> / 100</small>}
                  </dd>
                </div>
              );
            })}
          </dl>
          <p className="helper">
            Стадия по фактам: <strong>{assessment.stage}</strong>. Предварительные оценки по правилам, не вероятность. Фактов:{" "}
            {assessment.facts.unique}, независимых источников: {assessment.facts.independentSources}. Зона Контур.Фокуса на оценку
            не влияет.
          </p>
          {assessment.leadCategories.length > 0 && (
            <ul className="lead-categories" aria-label="Категории лида">
              {assessment.leadCategories.map((category) => (
                <li key={category.code} title={category.reason}>
                  <strong>{category.title}</strong>
                  {category.reason && <span>{category.reason}</span>}
                </li>
              ))}
            </ul>
          )}
          {factors.length === 0 ? (
            <p className="helper">Признаков инвестиционного намерения в связанных событиях и публикациях нет.</p>
          ) : (
            <table className="factor-table">
              <caption className="sr-only">Факторы оценки инвестиционного потенциала</caption>
              <thead>
                <tr>
                  <th scope="col">Признак</th>
                  <th scope="col">Как посчитан</th>
                  <th scope="col">Вклад</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((factor) => (
                  <tr key={factor.ref}>
                    <td>
                      <strong>{factor.typeTitle || factor.categoryTitle}</strong>
                      <span className="table-secondary">
                        {factor.eventId ? <Link to={`/events?event=${factor.eventId}`}>{factor.title}</Link>
                          : factor.url ? <a href={factor.url} target="_blank" rel="noreferrer noopener">{factor.title}</a>
                            : factor.title}
                      </span>
                      {(factor.date || factor.source) && (
                        <span className="table-secondary">{[factor.date, factor.source].filter(Boolean).join(" · ")}</span>
                      )}
                    </td>
                    <td className="table-secondary">{factorFormula(factor)}</td>
                    <td><span className="contribution-chip">{signed(factor.contribution)}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {(factors.length > FACTORS_PREVIEW || assessment.factorsOmitted > 0) && (
            <p className="helper">
              {factors.length > FACTORS_PREVIEW && (
                <button className="text-button" onClick={() => setAllFactors(!allFactors)}>
                  {allFactors ? "Свернуть" : `Показать все факторы (${factors.length})`}
                </button>
              )}
              {assessment.factorsOmitted > 0 && ` Ещё ${assessment.factorsOmitted} малозначимых не сохранено.`}
            </p>
          )}
          {assessment.measures.length > 0 && (
            <p className="helper">Масштаб: {assessment.measures.map((measure) => measure.label).join("; ")}.</p>
          )}

          <div className="explanation">
            <div className="explanation-head">
              <strong>Пояснение ИИ</strong>
              <button className="button button-small" disabled={!aiConfigured || explaining} onClick={onExplain}
                title={aiConfigured ? "Тратит бюджет ИИ" : "ИИ не настроен на сервере"}>
                {explaining ? <Spinner /> : <Sparkles size={15} aria-hidden="true" />}
                {explanation ? "Обновить пояснение" : "Пояснить с ИИ"}
              </button>
            </div>
            {!explanation ? (
              <p className="helper">
                {aiConfigured
                  ? "ИИ кратко перескажет факты со ссылками на них. Оценку он не меняет; утверждения без ссылки отбрасываются."
                  : "ИИ не настроен на сервере: оценка и факторы выше считаются без него."}
              </p>
            ) : (
              <>
                {explanationIsStale(assessment) && (
                  <p className="helper explanation-stale" role="status">
                    С момента пояснения у карточки изменились факты — обновите пояснение.
                  </p>
                )}
                <ul className="explanation-list">
                  {explanation.facts.map((item, index) => (
                    <li key={`f${index}`}>{item.text} <Refs item={item} assessment={assessment} /></li>
                  ))}
                </ul>
                {explanation.barriers.length > 0 && (
                  <>
                    <span className="eyebrow">Препятствия</span>
                    <ul className="explanation-list">
                      {explanation.barriers.map((item, index) => (
                        <li key={`b${index}`}>{item.text} <Refs item={item} assessment={assessment} /></li>
                      ))}
                    </ul>
                  </>
                )}
                {explanation.ministryHelp.length > 0 && (
                  <>
                    <span className="eyebrow">Чем может помочь министерство</span>
                    <ul className="explanation-list">
                      {explanation.ministryHelp.map((text, index) => <li key={`m${index}`}>{text}</li>)}
                    </ul>
                  </>
                )}
                <p className="helper">
                  {explanation.model ? `${explanation.model} · ` : ""}
                  {new Date(explanation.createdAt).toLocaleString("ru", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}
                  {explanation.dropped.length > 0 &&
                    ` · отброшено утверждений без подтверждения фактами: ${explanation.dropped.length}`}
                </p>
              </>
            )}
          </div>
        </>
      )}
    </section>
  );
}
