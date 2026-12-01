import { useEffect, useRef, useState, type RefObject } from "react";
import { Briefcase, CircleAlert, FileUp, Lock, Search, Star, Trash, Users, FolderOpen } from "lucide-react";
import { useApp } from "../app/AppProvider";
import { StatCard, Spinner } from "../components/ui";
import { WatchlistTable } from "../components/WatchlistTable";
import type { WatchlistImportReport, WatchlistOverview } from "../domain/models";
import { WATCHLIST_MAX_BYTES, countOrganisations, decodeCsv, filterWatchlist, organisationCount } from "../domain/watchlist";
import { track } from "../services/analytics";

const sourceLabels: Record<string, string> = {
  file: "из файла на сервере",
  upload: "через интерфейс",
  clear: "перечень очищен",
};
const delimiterLabels: Record<string, string> = { semicolon: "«;»", comma: "«,»", tab: "табуляция" };

function lastImportNote(data: WatchlistOverview) {
  const last = data.lastImport;
  if (!last) return "Перечень ещё не загружали";
  const when = new Date(last.importedAt).toLocaleString("ru", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  if (last.source === "clear") return `Очищен ${when}`;
  // A row per INN: an organisation with two INNs counts once.
  const inns = data.items.length !== data.summary.total ? ` · ИНН: ${data.items.length}` : "";
  return `Загружен ${when}, ${sourceLabels[last.source] ?? last.source}${inns}`;
}

export function FormatHelp() {
  return (
    <div className="watchlist-format">
      <p>
        Файл CSV с заголовком <code>№;Раздел;Наименование организации;ИНН</code>: колонки ищутся по названиям, порядок не важен. Обязательны
        «ИНН» и наименование («Наименование организации», «Наименование» или «Организация»), «Раздел» и «№» — по желанию.
      </p>
      <ul>
        <li>Кодировка UTF-8 (в том числе с BOM) или Windows-1251, разделитель «;», «,» или табуляция — подходит файл, пересохранённый в Excel.</li>
        <li>ИНН из 10 или 12 цифр с верной контрольной суммой. Если у организации несколько ИНН, каждый — отдельной строкой.</li>
        <li>Загрузка заменяет перечень целиком. Строки с ошибками не принимаются, в отчёте видны их номера (как в Excel) и причины.</li>
        <li>Перечень не для распространения: он хранится только в базе сервиса и не передаётся ассистенту, GigaChat и в выгрузку CSV.</li>
      </ul>
    </div>
  );
}

export default function WatchlistPage() {
  const { api, mutate, busy, notify } = useApp();
  const [data, setData] = useState<WatchlistOverview | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [query, setQuery] = useState("");
  const [section, setSection] = useState("all");
  const [uploading, setUploading] = useState(false);
  const [report, setReport] = useState<{ result: WatchlistImportReport; encoding: string } | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const confirmButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    let current = true;
    api
      .watchlist()
      .then((result) => {
        if (!current) return;
        setData(result);
        setLoadError(null);
      })
      .catch((error: unknown) => {
        if (current) setLoadError(error instanceof Error ? error.message : "Не удалось загрузить перечень.");
      });
    return () => {
      current = false;
    };
  }, [api, version]);
  useEffect(() => {
    if (confirmClear) confirmButton.current?.focus();
  }, [confirmClear]);
  async function upload(file: File) {
    if (file.size > WATCHLIST_MAX_BYTES) {
      notify("Файл больше 2 МБ: перечень на несколько сотен организаций занимает десятки килобайт.", "error");
      return;
    }
    setUploading(true);
    try {
      const { text, encoding } = decodeCsv(await file.arrayBuffer());
      const result = await mutate(() => api.importWatchlist(text));
      setReport({ result, encoding });
      // Counters only: names and INNs of the list never go to analytics.
      const organisations = result.organisations ?? result.rowsAccepted;
      track("watchlist_import", { accepted: result.rowsAccepted, rejected: result.rowsRejected, total: result.rowsTotal, organisations });
      notify(
        `Перечень загружен: ${organisationCount(organisations)}` +
          (result.rowsRejected ? `, строк с ошибками: ${result.rowsRejected}` : ""),
      );
      setVersion((value) => value + 1);
    } catch {
      track("watchlist_import_failed");
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  }
  async function clear() {
    try {
      const result = await mutate(() => api.clearWatchlist());
      track("watchlist_clear", { removed: result.removed });
      notify(`Перечень очищен, удалено ИНН: ${result.removed}`);
      setReport(null);
      setVersion((value) => value + 1);
    } catch {
      /* Error is announced by provider. */
    } finally {
      setConfirmClear(false);
    }
  }
  const items = data ? filterWatchlist(data.items, { query, section }) : [];
  const shown = countOrganisations(items);
  const total = data?.summary.total ?? 0;
  return (
    <>
      <div className="page-intro">
        <div>
          <span className="eyebrow">Перечень министерства</span>
          <h1>Важные организации</h1>
          <p>Организации из перечня министерства и всё, что о них известно: вакансии, кадровые сигналы, события и карточки.</p>
        </div>
        <span className="context-tag">
          <Lock size={16} aria-hidden="true" />
          Не для распространения
        </span>
      </div>
      {loadError ? (
        <div className="inline-error" role="alert">
          {loadError}
          <button className="text-button" onClick={() => setVersion((value) => value + 1)}>
            Повторить
          </button>
        </div>
      ) : !data ? (
        <div className="loading-state" role="status">
          <Spinner /> Загружаем перечень…
        </div>
      ) : (
        <>
          <div className="stats-grid">
            <StatCard
              label="Организаций в перечне"
              value={total}
              note={lastImportNote(data)}
              icon={<Star size={20} aria-hidden="true" />}
              accent
            />
            <StatCard
              label="С вакансиями"
              value={data.summary.withVacancies}
              note="Актуальные вакансии по ИНН"
              icon={<Users size={20} aria-hidden="true" />}
            />
            <StatCard
              label="С кадровыми сигналами"
              value={data.summary.withSignals}
              note="Действующие сигналы найма"
              icon={<Briefcase size={20} aria-hidden="true" />}
            />
            <StatCard
              label="С карточками"
              value={data.summary.withCards}
              note="По ИНН или названию компании"
              icon={<FolderOpen size={20} aria-hidden="true" />}
            />
          </div>
          {total > 0 ? (
            <section className="panel queue-panel" aria-labelledby="watchlist-title">
              <div className="panel-heading">
                <div>
                  <h2 id="watchlist-title">
                    Перечень <span className="count-pill">{total}</span>
                  </h2>
                  <p>Вакансии, сигналы и карточки — по ИНН; карточка без ИНН сопоставляется по точному названию.</p>
                </div>
              </div>
              <div className="filters watchlist-filters">
                <div className="field search-field">
                  <label htmlFor="watchlist-search">Поиск</label>
                  <div className="input-with-icon">
                    <Search size={18} aria-hidden="true" />
                    <input
                      id="watchlist-search"
                      type="search"
                      value={query}
                      onChange={(event) => setQuery(event.target.value)}
                      placeholder="Название или ИНН"
                    />
                  </div>
                </div>
                <div className="field">
                  <label htmlFor="watchlist-section">Раздел</label>
                  <select id="watchlist-section" value={section} onChange={(event) => setSection(event.target.value)}>
                    <option value="all">Все разделы</option>
                    {data.sections.map((value) => (
                      <option key={value}>{value}</option>
                    ))}
                  </select>
                </div>
              </div>
              <div className="results-strip">
                <span aria-live="polite" role="status">
                  {organisationCount(shown)}
                  {shown !== total ? ` из ${total}` : ""}
                </span>
                {(query || section !== "all") && (
                  <button
                    className="text-button"
                    onClick={() => {
                      setQuery("");
                      setSection("all");
                    }}
                  >
                    Сбросить фильтры
                  </button>
                )}
              </div>
              {items.length ? (
                <WatchlistTable items={items} eventDays={data.eventDays} />
              ) : (
                <div className="empty-state">
                  <Search size={30} aria-hidden="true" />
                  <h3>Подходящих организаций нет</h3>
                  <p>Попробуйте другой запрос или раздел.</p>
                </div>
              )}
            </section>
          ) : (
            <section className="panel empty-state watchlist-empty" aria-labelledby="watchlist-empty-title">
              <Star size={30} aria-hidden="true" />
              <h2 id="watchlist-empty-title">Перечень пока пуст</h2>
              <p>Загрузите файл министерства ниже. После загрузки сервис отметит эти организации в очереди и карточках.</p>
              <FormatHelp />
            </section>
          )}
        </>
      )}
      {(data || loadError) && (
        <UploadPanel
          busy={busy}
          uploading={uploading}
          canClear={total > 0 || loadError !== null}
          confirmClear={confirmClear}
          report={report}
          fileInput={fileInput}
          confirmButton={confirmButton}
          onFile={(file) => void upload(file)}
          onAskClear={() => setConfirmClear(true)}
          onClear={() => void clear()}
          onCancelClear={() => setConfirmClear(false)}
        />
      )}
    </>
  );
}

interface UploadPanelProps {
  busy: boolean;
  uploading: boolean;
  /** The list has rows, or its overview failed to load: clearing is the way out of a list that breaks the page. */
  canClear: boolean;
  confirmClear: boolean;
  report: { result: WatchlistImportReport; encoding: string } | null;
  fileInput: RefObject<HTMLInputElement | null>;
  confirmButton: RefObject<HTMLButtonElement | null>;
  onFile: (file: File) => void;
  onAskClear: () => void;
  onClear: () => void;
  onCancelClear: () => void;
}

export function UploadPanel(props: UploadPanelProps) {
  const { busy, uploading, canClear, confirmClear, report, fileInput, confirmButton } = props;
  return (
    <section className="panel watchlist-upload" aria-labelledby="watchlist-upload-title">
      <div className="panel-heading">
        <div>
          <h2 id="watchlist-upload-title">Загрузка перечня</h2>
          <p>Новый файл заменяет перечень целиком. Если на сервере задан WATCHLIST_PATH, файл оттуда перечитывается при изменении.</p>
        </div>
        <div className="inline-actions">
          <input
            ref={fileInput}
            id="watchlist-file"
            className="sr-only"
            type="file"
            accept=".csv,.txt,.tsv,text/csv,text/plain"
            disabled={busy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) props.onFile(file);
            }}
          />
          <button className="button button-primary" disabled={busy} onClick={() => fileInput.current?.click()}>
            {uploading ? <Spinner /> : <FileUp size={17} aria-hidden="true" />}
            Выбрать CSV
          </button>
          {canClear && (
            <button className="button button-danger" disabled={busy || confirmClear} onClick={props.onAskClear}>
              <Trash size={16} aria-hidden="true" />
              Очистить перечень
            </button>
          )}
        </div>
      </div>
      <div className="watchlist-upload-body">
        {confirmClear && (
          <div className="rejection-confirm" role="alert">
            <CircleAlert size={20} aria-hidden="true" />
            <div>
              <strong>Очистить перечень важных организаций?</strong>
              <p>Метки пропадут из очереди и карточек. Вернуть перечень можно повторной загрузкой файла.</p>
              <div className="inline-actions">
                <button ref={confirmButton} className="button button-danger" disabled={busy} onClick={props.onClear}>
                  Очистить
                </button>
                <button className="button" disabled={busy} onClick={props.onCancelClear}>
                  Отмена
                </button>
              </div>
            </div>
          </div>
        )}
        {report && <ImportReport result={report.result} encoding={report.encoding} />}
        {canClear && <FormatHelp />}
      </div>
    </section>
  );
}

export function ImportReport({ result, encoding }: { result: WatchlistImportReport; encoding: string }) {
  const hidden = result.rowsRejected - result.rejected.length;
  // A row per INN: an organisation with two INNs takes two rows and counts once.
  const organisations = result.organisations ?? result.rowsAccepted;
  return (
    <div className="watchlist-report" role="status">
      <strong>
        Принято {organisationCount(organisations)}
        {organisations !== result.rowsAccepted ? ` (ИНН: ${result.rowsAccepted})` : ""} из {result.rowsTotal} строк
        {result.rowsRejected ? `, отклонено строк: ${result.rowsRejected}` : ""}
      </strong>
      <p className="helper">
        Разделов: {result.sections} · ИНН в перечне до загрузки: {result.previous} · кодировка {encoding} · разделитель{" "}
        {delimiterLabels[result.delimiter] ?? result.delimiter}
      </p>
      {result.rejected.length > 0 && (
        <ul className="watchlist-rejected">
          {result.rejected.map((row) => (
            <li key={row.line}>
              <span>Строка {row.line}</span> {row.reason}
            </li>
          ))}
          {hidden > 0 && <li>…и ещё {hidden}</li>}
        </ul>
      )}
    </div>
  );
}
