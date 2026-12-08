import { Link } from "react-router-dom";
import type { WatchlistOrg } from "../domain/models";
import { displayDay } from "../domain/watchlist";
import { StatusBadge } from "./ui";

/** Listed organisations with what is known about each; cards open in the queue. */
export function WatchlistTable({ items, eventDays }: { items: WatchlistOrg[]; eventDays: number }) {
  return (
    <div className="table-scroll">
      <table className="watchlist-table">
        <caption className="sr-only">Важные организации из перечня министерства</caption>
        <thead>
          <tr>
            <th scope="col">Организация</th>
            <th scope="col">Раздел</th>
            <th scope="col">ИНН</th>
            <th scope="col">Вакансии</th>
            <th scope="col">Кадровые сигналы</th>
            <th scope="col">Карточки</th>
            <th scope="col">Последнее событие</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <tr key={item.inn}>
              <td>
                <strong className="watchlist-name">{item.name}</strong>
                {item.listNo && <span className="table-secondary">№ {item.listNo} в перечне</span>}
              </td>
              <td className="table-secondary-cell">{item.section ?? "—"}</td>
              <td className="numeric-cell">{item.inn}</td>
              <td className="numeric-cell">{item.activeVacancies || "—"}</td>
              <td>
                {item.signals.length ? (
                  <ul className="watchlist-facts">
                    {item.signals.map((signal) => (
                      <li key={signal.id} title={signal.title}>
                        {signal.typeTitle}
                        {signal.municipality && <span className="table-secondary">{signal.municipality}</span>}
                      </li>
                    ))}
                  </ul>
                ) : (
                  "—"
                )}
              </td>
              <td>
                {item.cards.length ? (
                  <ul className="watchlist-facts">
                    {item.cards.map((card) => (
                      <li key={card.id}>
                        <Link to={`/queue?case=${encodeURIComponent(card.id)}`}>{card.id}</Link> <StatusBadge status={card.status} />
                        {card.match === "name" && <span className="table-secondary">по названию, проверьте ИНН</span>}
                      </li>
                    ))}
                  </ul>
                ) : (
                  "—"
                )}
              </td>
              <td>
                {displayDay(item.lastEventDate)}
                {item.events90d > 0 && (
                  <span className="table-secondary" title={item.recentEvents.map((event) => event.title).join("\n")}>
                    Других событий за {eventDays} дн.: {item.events90d}
                  </span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
