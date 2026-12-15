import { useEffect, useState } from "react";
import { ArrowUpRight, Timer, TrendingUp, CircleCheck, Activity, Building2, Layers, Construction } from "lucide-react";
import { Link } from "react-router-dom";
import { useApp } from "../app/AppProvider";
import type { LiveAnalytics } from "../domain/models";
import { sourceGroupTitles } from "../domain/assessment";
import { queueMetrics } from "../domain/selectors";
import { Panel, BarChart, StatCard, Spinner } from "../components/ui";

function Breakdown({ title, subtitle, rows, empty }: { title: string; subtitle: string; rows: LiveAnalytics["byStage"]; empty: string }) {
  return (
    <Panel title={title} subtitle={subtitle}>
      {rows.length ? (
        <BarChart rows={rows} suffix="" max={Math.max(...rows.map((row) => row.value))} />
      ) : (
        <p className="helper">{empty}</p>
      )}
    </Panel>
  );
}

/** Counted in the database right now; zeros when there is nothing yet, never sample values. */
function LiveSection() {
  const { api, candidates } = useApp();
  const [live, setLive] = useState<LiveAnalytics | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let current = true;
    api
      .liveAnalytics()
      .then((result) => {
        if (!current) return;
        setLive(result);
        setError(null);
      })
      .catch((reason: unknown) => {
        if (current) setError(reason instanceof Error ? reason.message : "Не удалось загрузить показатели.");
      });
    return () => {
      current = false;
    };
  }, [api, candidates.length]);
  if (error) return <div className="error-summary" role="alert">{error}</div>;
  if (!live) return <p className="helper" role="status"><Spinner /> Считаем показатели…</p>;
  const { events, projects } = live;
  return (
    <>
      <div className="stats-grid">
        <StatCard label="Событий в базе" value={events.total.toLocaleString("ru")}
          note={`за 30 дней ${events.last30Days} · связано ${events.linked} · на проверке ${events.review}`}
          icon={<Activity size={21} aria-hidden="true" />} accent />
        <StatCard label="Компаний с сигналами" value={live.companiesWithSignals.toLocaleString("ru")}
          note="По ИНН событий и карточкам проектов" icon={<Building2 size={21} aria-hidden="true" />} />
        <StatCard label="Подтверждено несколькими источниками" value={projects.confirmedBySeveral}
          note={`из ${projects.total} проектов · оценено ${projects.assessed}`} icon={<Layers size={21} aria-hidden="true" />} />
        <StatCard label="Проектов с препятствиями" value={projects.withBarriers}
          note={`событий-препятствий ${events.barriers}`} icon={<Construction size={21} aria-hidden="true" />} />
      </div>
      <div className="analytics-grid">
        <Breakdown title="По муниципалитетам" subtitle="Проекты в очереди и архиве" rows={live.byMunicipality} empty="Проектов пока нет." />
        <Breakdown title="По отраслям" subtitle="Проекты по отрасли карточки" rows={live.bySector} empty="Проектов пока нет." />
        <Breakdown title="По стадиям" subtitle="Стадия по фактам, иначе по карточке" rows={live.byStage} empty="Проектов пока нет." />
        <Breakdown title="Препятствия" subtitle="Неснятые препятствия по видам" rows={live.byBarrier} empty="Препятствий в данных нет." />
        <Breakdown title="Категории лидов" subtitle="По оценке инвестиционных намерений" rows={live.byLeadCategory}
          empty="Оценённых проектов с категориями пока нет." />
        <Breakdown title="События по группам признаков" subtitle="Все события базы" rows={live.byEventCategory} empty="Событий пока нет." />
      </div>
      <section className="panel" aria-labelledby="source-yield-title">
        <div className="panel-heading">
          <div>
            <h2 id="source-yield-title">Результативность источников</h2>
            <p>Сколько событий и документов дал источник и в скольких проектах они стали доказательствами.</p>
          </div>
        </div>
        <div className="table-scroll events-body">
          <table className="yield-table">
            <caption className="sr-only">Результативность источников</caption>
            <thead>
              <tr>
                <th scope="col">Источник</th>
                <th scope="col">Событий</th>
                <th scope="col">Связано</th>
                <th scope="col">Документов</th>
                <th scope="col">Проектов</th>
                <th scope="col">Одобрено</th>
              </tr>
            </thead>
            <tbody>
              {live.sources.map((source) => (
                <tr key={source.id}>
                  <td>
                    {source.name}
                    <span className="table-secondary">{sourceGroupTitles[source.group] ?? source.group}</span>
                  </td>
                  <td>{source.events}</td>
                  <td>{source.linkedEvents}</td>
                  <td>{source.documents}</td>
                  <td>{source.cards}</td>
                  <td>{source.approvedCards}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}

export default function AnalyticsPage() {
  const { candidates, pilotAnalytics } = useApp();
  const metrics = queueMetrics(candidates);
  const resolved = metrics.approved + metrics.exported + metrics.rejected;
  const confirmed = metrics.approved + metrics.exported;
  return (
    <>
      <div className="page-intro">
        <div>
          <span className="eyebrow">Качество и результат</span>
          <h1>Аналитика контура</h1>
          <p>
            Показатели по данным системы и, отдельно, пример показателей демонстрационного пилота.
          </p>
        </div>
        <span className="context-tag">По данным базы</span>
      </div>
      <div className="section-label">
        <span>Данные системы</span>
        <span className="small-label">Считается по базе при открытии</span>
      </div>
      <LiveSection />
      {pilotAnalytics && (
        <>
      <div className="section-label">
        <span>Показатели пилота</span>
        <span className="small-label">Пример · фиксированные значения · демо-пилот, сентябрь 2026</span>
      </div>
      <div className="stats-grid three-stats">
        <StatCard
          label="Подтверждение сигналов"
          value={pilotAnalytics.confirmationRate}
          note="Подтверждено экспертами в примере"
          icon={<CircleCheck size={21} aria-hidden="true" />}
          accent
        />
        <StatCard
          label="Время до решения"
          value={pilotAnalytics.medianReview}
          note="Медиана · цель менее 12 часов"
          icon={<Timer size={21} aria-hidden="true" />}
        />
        <StatCard
          label="Преимущество во времени"
          value={pilotAnalytics.leadTime}
          note="Среднее опережение в примере"
          icon={<TrendingUp size={21} aria-hidden="true" />}
        />
      </div>
      <div className="analytics-grid">
        <Panel
          title="Подтверждение по типам"
          subtitle="Исторический пример, доля одобренных сигналов"
        >
          <BarChart rows={pilotAnalytics.signals} />
          <p className="chart-caption">
            Расширение производства чаще всего подтверждается экспертами в этом
            примере.
          </p>
        </Panel>
        <Panel
          title="Воронка текущей очереди"
          subtitle="Обновляется после ваших решений"
          aside={
            <Link
              className="icon-link"
              to="/queue"
              aria-label="Перейти к очереди"
            >
              <ArrowUpRight size={20} aria-hidden="true" />
            </Link>
          }
        >
          <BarChart
            max={candidates.length}
            suffix=""
            rows={[
              { label: "Всего обнаружено", value: candidates.length },
              { label: "Ожидают решения", value: metrics.open },
              { label: "Подтверждено всего", value: confirmed },
              { label: "Из них экспортировано", value: metrics.exported },
              { label: "Отклонено", value: metrics.rejected },
            ]}
          />
          <div className="analytics-summary">
            <strong>
              {resolved ? Math.round((confirmed / resolved) * 100) : 0}%
            </strong>
            <p>
              {resolved
                ? `подтверждено среди ${resolved} карточек с решением`
                : "Пока нет карточек с решением"}
            </p>
          </div>
        </Panel>
      </div>
        </>
      )}
    </>
  );
}
