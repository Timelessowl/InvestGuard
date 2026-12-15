import { useEffect, useState } from "react";
import { useApp } from "../app/AppProvider";
import type { SourceEvent } from "../domain/models";
import { formatDay } from "../domain/land";

type Notice = Pick<SourceEvent, "id" | "externalId" | "title" | "companyName" | "eventDate" | "url">;

export function EisNotices({ items }: { items: Notice[] }) {
  if (!items.length) return <p className="helper">Подходящих извещений пока нет.</p>;
  return (
    <ul className="document-list">
      {items.map((item) => {
        const match = /^(44|223):notice:(\d+)$/.exec(item.externalId ?? "");
        return (
          <li key={item.id}>
            <div>
              {item.url ? <a href={item.url} target="_blank" rel="noopener noreferrer">{item.title}</a> : item.title}
              <span className="table-secondary">
                {[item.companyName, formatDay(item.eventDate), match && `${match[1]}-ФЗ № ${match[2]}`].filter(Boolean).join(" · ")}
              </span>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

export default function EisPanel() {
  const { api, sources } = useApp();
  const source = sources.find((row) => row.id === "eis_rss");
  const [items, setItems] = useState<Notice[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let current = true;
    setFailed(false);
    api.events({ source: "eis_rss", limit: 10 })
      .then((page) => { if (current) setItems(page.items); })
      .catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [api, source?.events, source?.lastRun, retry]);

  return (
    <section className="panel documents-panel" aria-labelledby="eis-title">
      <div className="panel-heading">
        <div>
          <h2 id="eis-title">ЕИС Закупки</h2>
          <p>Последние 10 извещений по 44-ФЗ и 223-ФЗ от заказчиков Свердловской области. Место работ уточняйте в извещении. Карточки автоматически не создаются.</p>
        </div>
      </div>
      {failed ? (
        <p className="inline-error" role="alert">
          Не удалось загрузить извещения. <button type="button" onClick={() => setRetry(retry + 1)}>Повторить</button>
        </p>
      ) : items ? <EisNotices items={items} /> : <p role="status">Загружаем извещения…</p>}
    </section>
  );
}
