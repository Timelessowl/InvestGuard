import { useEffect, useMemo, useRef, useState } from "react";
import { CircleAlert, Download, Eye, FileUp, History, ShieldCheck, X } from "lucide-react";
import { useApp } from "../app/AppProvider";
import type { ImportBatch, ImportBatchDetail, ImportTemplate, ImportTemplates } from "../domain/models";
import {
  batchResult,
  canConfirm,
  formatSize,
  importSources,
  importStatusBadge,
  importStatusLabels,
  requirementText,
  rowCount,
  rowFacts,
  rowFilters,
  rowStatusBadge,
  rowStatusLabels,
  templatesForSource,
  type RowFilter,
} from "../domain/imports";
import { track } from "../services/analytics";
import { Spinner } from "./ui";

const when = (iso: string) =>
  new Date(iso).toLocaleString("ru", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

/** Block «Импорт внешних данных»: templates, upload with preview, confirmation and the latest imports. */
export default function ImportPanel({ requestedSource }: { requestedSource: { id: string } | null }) {
  const { sources, api, mutate, busy, notify } = useApp();
  const [catalog, setCatalog] = useState<ImportTemplates | null>(null);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [history, setHistory] = useState<ImportBatch[] | null>(null);
  const [version, setVersion] = useState(0);
  const [sourceId, setSourceId] = useState("");
  const [template, setTemplate] = useState("");
  const [batch, setBatch] = useState<ImportBatchDetail | null>(null);
  const [filter, setFilter] = useState<RowFilter>("all");
  const [allowed, setAllowed] = useState(false);
  const [working, setWorking] = useState<"upload" | "confirm" | "cancel" | "rows" | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    let current = true;
    api
      .importTemplates()
      .then((result) => {
        if (!current) return;
        setCatalog(result);
        setCatalogError(null);
      })
      .catch((error: unknown) => {
        if (current) setCatalogError(error instanceof Error ? error.message : "Не удалось загрузить шаблоны импорта.");
      });
    return () => {
      current = false;
    };
  }, [api]);
  useEffect(() => {
    let current = true;
    api
      .imports()
      .then((result) => {
        if (current) setHistory(result);
      })
      .catch(() => {
        if (current) setHistory([]);
      });
    return () => {
      current = false;
    };
  }, [api, version]);
  useEffect(() => {
    if (!requestedSource) return;
    setSourceId(requestedSource.id);
    panel.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [requestedSource]);
  const fileSources = useMemo(() => importSources(sources, catalog?.templates ?? []), [sources, catalog]);
  useEffect(() => {
    // The default waits for the templates: they set the order of the list.
    if (!sourceId && catalog && fileSources.length) setSourceId(fileSources[0].id);
  }, [sourceId, catalog, fileSources]);
  const available = useMemo(() => (catalog ? templatesForSource(catalog.templates, sourceId) : []), [catalog, sourceId]);
  useEffect(() => {
    if (!available.some((item) => item.code === template)) setTemplate(available[0]?.code ?? "");
  }, [available, template]);
  const typeTitles = useMemo(
    () => Object.fromEntries((catalog?.templates ?? []).flatMap((item) => item.eventTypes.map((type) => [type.code, type.title]))),
    [catalog],
  );
  const selectedSource = fileSources.find((source) => source.id === sourceId);
  const registerExport = available.find((item) => item.code === template)?.format === "egrz";

  async function upload(file: File) {
    if (catalog && file.size > catalog.maxBytes) {
      notify(`Файл больше ${formatSize(catalog.maxBytes)}: разделите выгрузку на части.`, "error");
      return;
    }
    setWorking("upload");
    try {
      const result = await mutate(() => api.uploadImport(sourceId, template, file, file.name));
      setBatch(result);
      setFilter("all");
      setAllowed(false);
      // Counters only: the rows themselves never go to analytics.
      track("import_upload", {
        template: result.template, rows: result.totalRows, valid: result.validRows, errors: result.errorRows,
        duplicates: result.duplicateRows, reused: result.reused,
      });
      notify(result.reused ? "Этот файл уже ждёт подтверждения: проверка обновлена" : `Файл проверен. ${batchResult(result)}`);
    } catch {
      track("import_upload_failed", { template });
    } finally {
      setWorking(null);
      setVersion((value) => value + 1);
      if (fileInput.current) fileInput.current.value = "";
    }
  }
  async function showRows(next: RowFilter, append = false) {
    if (!batch) return;
    setWorking("rows");
    try {
      const result = await api.importBatch(batch.id, next, append ? batch.rows.length : 0);
      setBatch(append ? { ...result, rows: [...batch.rows, ...result.rows] } : result);
      setFilter(next);
    } catch (error) {
      notify(error instanceof Error ? error.message : "Не удалось загрузить строки.", "error");
    } finally {
      setWorking(null);
    }
  }
  async function open(id: string) {
    setWorking("rows");
    try {
      setBatch(await api.importBatch(id));
      setFilter("all");
      setAllowed(false);
    } catch (error) {
      notify(error instanceof Error ? error.message : "Не удалось открыть импорт.", "error");
    } finally {
      setWorking(null);
    }
  }
  async function decide(action: "confirm" | "cancel") {
    if (!batch) return;
    setWorking(action);
    try {
      const result = await mutate(() => (action === "confirm" ? api.confirmImport(batch.id) : api.cancelImport(batch.id)));
      setBatch(result);
      setFilter("all");
      track(action === "confirm" ? "import_confirm" : "import_cancel", {
        template: result.template, inserted: result.inserted, updated: result.updated,
      });
      notify(action === "confirm" ? `${result.sourceName}: ${batchResult(result).toLowerCase()}` : "Импорт отменён, строки удалены");
    } catch {
      /* Error is announced by provider. */
    } finally {
      setWorking(null);
      setVersion((value) => value + 1);
    }
  }

  return (
    <section className="panel import-panel" id="external-import" ref={panel} aria-labelledby="import-title">
      <div className="panel-heading">
        <div>
          <h2 id="import-title">Импорт внешних данных</h2>
          <p>
            Выгрузки ресурсоснабжающих организаций, муниципалитетов и ведомств в CSV. Строки проверяются и ждут подтверждения: в события
            они попадают только после него и дальше связываются с карточками по общим правилам.
          </p>
        </div>
      </div>
      <div className="import-body">
        {catalogError ? (
          <p className="inline-error" role="alert">
            {catalogError}
          </p>
        ) : !catalog ? (
          <div className="loading-state" role="status">
            <Spinner /> Загружаем шаблоны…
          </div>
        ) : (
          <>
            <div className="import-form">
              <div className="field">
                <label htmlFor="import-source">Источник</label>
                <select id="import-source" value={sourceId} disabled={busy} onChange={(event) => setSourceId(event.target.value)}>
                  {fileSources.map((source) => (
                    <option key={source.id} value={source.id}>
                      {source.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor="import-template">Шаблон</label>
                <select id="import-template" value={template} disabled={busy || available.length < 2} onChange={(event) => setTemplate(event.target.value)}>
                  {available.map((item) => (
                    <option key={item.code} value={item.code}>
                      {item.title}
                    </option>
                  ))}
                </select>
              </div>
              <div className="import-form-actions">
                <input
                  ref={fileInput}
                  id="import-file"
                  className="sr-only"
                  type="file"
                  accept=".csv,.txt,.tsv,text/csv"
                  disabled={busy}
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) void upload(file);
                  }}
                />
                <button className="button button-primary" disabled={busy || !sourceId || !template} onClick={() => fileInput.current?.click()}>
                  {working === "upload" ? <Spinner /> : <FileUp size={17} aria-hidden="true" />}
                  Проверить CSV
                </button>
              </div>
            </div>
            {registerExport ? (
              <p className="helper import-hint">
                Файл выгрузки ЕГРЗ без изменений, до {formatSize(catalog.maxBytes)} и {rowCount(catalog.maxRows)}. Ненужные колонки не
                читаются, у ИП и физлиц сохраняется только вид лица, их ФИО в наименовании объекта и исправлении ошибки заменяются.
                {selectedSource?.access && ` ${selectedSource.access}`}
              </p>
            ) : (
              <p className="helper import-hint">
                CSV по шаблону: UTF-8 или Windows-1251, разделитель «;», «,» или табуляция, до {formatSize(catalog.maxBytes)} и{" "}
                {rowCount(catalog.maxRows)}. Персональные данные (ФИО, телефоны, e-mail) не загружайте: такие колонки отклоняются.
                {selectedSource?.access && ` ${selectedSource.access}`}
              </p>
            )}
            {batch && (
              <ImportPreview
                batch={batch}
                typeTitles={typeTitles}
                filter={filter}
                busy={busy || working !== null}
                working={working}
                allowed={allowed}
                onAllowed={setAllowed}
                onFilter={(next) => void showRows(next)}
                onMore={() => void showRows(filter, true)}
                onConfirm={() => void decide("confirm")}
                onCancel={() => void decide("cancel")}
                onClose={() => setBatch(null)}
              />
            )}
            <div className="import-columns">
              <TemplateList templates={catalog.templates} />
              <ImportHistory items={history} openId={batch?.id ?? null} busy={working !== null} onOpen={(id) => void open(id)} />
            </div>
          </>
        )}
      </div>
    </section>
  );
}

interface PreviewProps {
  batch: ImportBatchDetail;
  typeTitles: Record<string, string>;
  filter: RowFilter;
  busy: boolean;
  working: string | null;
  allowed: boolean;
  onAllowed: (value: boolean) => void;
  onFilter: (filter: RowFilter) => void;
  onMore: () => void;
  onConfirm: () => void;
  onCancel: () => void;
  onClose: () => void;
}

/** Checked file: counters, rows with errors and warnings, confirmation. */
export function ImportPreview(props: PreviewProps) {
  const { batch, typeTitles, filter, busy, working, allowed } = props;
  const counters = [
    { label: "Строк в файле", value: batch.totalRows },
    {
      label: batch.status === "confirmed" ? "Принято" : "К загрузке",
      value: batch.validRows,
      note: batch.updateRows ? `новых ${batch.validRows - batch.updateRows}, обновят ${batch.updateRows}` : undefined,
      tone: "good",
    },
    { label: "Ошибок", value: batch.errorRows, tone: batch.errorRows ? "bad" : undefined },
    { label: "Дублей", value: batch.duplicateRows },
    { label: "С предупреждениями", value: batch.warningRows, tone: batch.warningRows ? "warn" : undefined },
  ];
  const hasRows = batch.status !== "failed" && batch.status !== "cancelled";
  return (
    <section className="import-preview" aria-labelledby="import-preview-title">
      <div className="import-preview-heading">
        <div>
          <h3 id="import-preview-title">
            {batch.sourceName} · {batch.templateTitle}
          </h3>
          <p className="helper">
            {batch.filename ?? "Файл без имени"} · {formatSize(batch.sizeBytes)} · проверен {when(batch.uploadedAt)}
            {batch.encoding && ` · ${batch.encoding}`}
          </p>
        </div>
        <span className={`badge ${importStatusBadge[batch.status]}`}>{importStatusLabels[batch.status]}</span>
        <button className="icon-button" aria-label="Закрыть предпросмотр" onClick={props.onClose}>
          <X size={18} aria-hidden="true" />
        </button>
      </div>
      {batch.reused && (
        <p className="import-note">
          Этот файл уже проверен и ждёт подтверждения: показана та же партия, проверка обновлена по загруженным с тех пор событиям.
        </p>
      )}
      {batch.status === "failed" ? (
        <p className="inline-error" role="alert">
          <CircleAlert size={18} aria-hidden="true" /> {batch.error ?? "Файл не принят"}
        </p>
      ) : (
        <>
          <dl className="import-counters">
            {counters.map((item) => (
              <div key={item.label} className={item.tone ? `import-counter-${item.tone}` : undefined}>
                <dt>{item.label}</dt>
                <dd>{item.value}</dd>
                {item.note && <dd className="helper">{item.note}</dd>}
              </div>
            ))}
          </dl>
          <p className="import-result" role="status">
            {batchResult(batch)}
          </p>
          {batch.missingColumns.length > 0 && (
            <p className="helper">Нет колонок: {batch.missingColumns.join(", ")}. Значения в них считаются пустыми.</p>
          )}
        </>
      )}
      {hasRows && (
        <>
          <div className="import-filters" role="group" aria-label="Какие строки показать">
            {rowFilters.map((item) => (
              <button
                key={item.id}
                className="button button-small"
                aria-pressed={filter === item.id}
                disabled={busy}
                onClick={() => props.onFilter(item.id)}
              >
                {item.label}
              </button>
            ))}
          </div>
          {batch.rows.length ? (
            <div className="table-scroll">
              <table className="import-table">
                <caption className="sr-only">Строки файла и результат проверки</caption>
                <thead>
                  <tr>
                    <th scope="col">Строка</th>
                    <th scope="col">Проверка и замечания</th>
                    <th scope="col">Событие</th>
                    <th scope="col">Компания</th>
                    <th scope="col">Место, дата, значение</th>
                  </tr>
                </thead>
                <tbody>
                  {batch.rows.map((row) => {
                    const facts = rowFacts(row, typeTitles);
                    return (
                      <tr key={row.row}>
                        <td className="numeric-cell">{row.row}</td>
                        <td>
                          <span className={`badge ${rowStatusBadge[row.status]}`}>{rowStatusLabels[row.status]}</span>
                          {row.action === "update" && <span className="table-secondary">обновит загруженное ранее событие</span>}
                          {(row.errors.length > 0 || row.warnings.length > 0) && (
                            <ul className="import-notes">
                              {row.errors.map((text) => (
                                <li key={text} className="import-note-error">
                                  {text}
                                </li>
                              ))}
                              {row.warnings.map((text) => (
                                <li key={text}>{text}</li>
                              ))}
                            </ul>
                          )}
                        </td>
                        <td>
                          {facts.type}
                          {facts.status && <span className="table-secondary">{facts.status}</span>}
                        </td>
                        <td>
                          {facts.company}
                          {facts.ids && <span className="table-secondary">{facts.ids}</span>}
                        </td>
                        <td>
                          {facts.place || "—"}
                          {(facts.date || facts.value) && (
                            <span className="table-secondary">{[facts.date, facts.value].filter(Boolean).join(" · ")}</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="helper">Таких строк нет.</p>
          )}
          {batch.rows.length < batch.rowsTotal && (
            <button className="text-button" disabled={busy} onClick={props.onMore}>
              {working === "rows" && <Spinner />}
              Показать ещё ({batch.rowsTotal - batch.rows.length})
            </button>
          )}
        </>
      )}
      {batch.status === "validated" && (
        <div className="import-actions">
          <p className="helper import-consent-note">
            Загруженные события станут доказательствами в карточках, а карточки видит ИИ-ассистент — GigaChat, внешний сервис.
            Если соглашение запрещает передавать сведения третьим лицам или внешним сервисам, не загружайте файл.
          </p>
          <label className="import-consent">
            <input type="checkbox" checked={allowed} disabled={busy || !canConfirm(batch)} onChange={(event) => props.onAllowed(event.target.checked)} />
            <span>
              Организация разрешила передавать и использовать эти сведения, в том числе во внешнем ИИ-сервисе (соглашение об обмене данными
              или открытый источник)
            </span>
          </label>
          <div className="inline-actions">
            <button className="button button-primary" disabled={busy || !allowed || !canConfirm(batch)} onClick={props.onConfirm}>
              {working === "confirm" ? <Spinner /> : <ShieldCheck size={17} aria-hidden="true" />}
              Загрузить в события ({batch.validRows})
            </button>
            <button className="button" disabled={busy} onClick={props.onCancel}>
              {working === "cancel" ? <Spinner /> : <X size={16} aria-hidden="true" />}
              Отменить импорт
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

/** Templates with a synthetic example to download, the event types and their required fields. */
export function TemplateList({ templates }: { templates: ImportTemplate[] }) {
  return (
    <div className="import-templates">
      <h3>Шаблоны</h3>
      <ul>
        {templates.map((template) => (
          <li key={template.code}>
            <div className="import-template-heading">
              <div>
                <strong>{template.title}</strong>
                <span className="table-secondary">
                  {template.organisations}
                  {template.units.length > 0 && ` · единицы: ${template.units.join(", ")}`}
                </span>
              </div>
              <a className="button button-small" href={template.downloadUrl} download>
                <Download size={15} aria-hidden="true" />
                CSV
              </a>
            </div>
            <details>
              <summary>Типы событий и обязательные поля</summary>
              <ul className="import-types">
                {template.eventTypes.map((type) => (
                  <li key={type.code}>
                    <code>{type.code}</code> {type.title}
                    {type.polarity === "negative" && <span className="badge status-rejected">препятствие</span>}
                    {type.requires.length > 0 && <span className="table-secondary">Нужно: {requirementText(template, type.requires)}</span>}
                    {type.units.length > 0 && type.units.join() !== template.units.join() && (
                      <span className="table-secondary">Единицы: {type.units.join(", ")}</span>
                    )}
                  </li>
                ))}
              </ul>
              {template.requireExternalId && <p className="helper">Номер записи (external_id) обязателен: по нему повторная загрузка обновляет событие.</p>}
              {template.format === "egrz" && (
                <p className="helper">
                  Файл загружается как есть, тип события определяется по результату, застройщику и назначению объекта. Повторная загрузка
                  обновляет заключение по его номеру.
                </p>
              )}
            </details>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Latest imports with counters and the result; a row opens the batch in the preview. */
export function ImportHistory(props: { items: ImportBatch[] | null; openId: string | null; busy: boolean; onOpen: (id: string) => void }) {
  const { items } = props;
  return (
    <div className="import-history">
      <h3>
        <History size={16} aria-hidden="true" /> Последние импорты
      </h3>
      {!items ? (
        <div className="loading-state" role="status">
          <Spinner /> Загружаем…
        </div>
      ) : !items.length ? (
        <p className="helper">Файлов ещё не загружали.</p>
      ) : (
        <ul>
          {items.map((item) => (
            <li key={item.id} className={item.id === props.openId ? "import-history-open" : undefined}>
              <div>
                <strong>{item.sourceName}</strong>
                <span className="table-secondary">
                  {when(item.uploadedAt)} · {item.templateTitle}
                  {item.filename && ` · ${item.filename}`}
                </span>
                <span className="import-history-counts">
                  {item.status === "failed"
                    ? batchResult(item)
                    : `${rowCount(item.totalRows)}: к загрузке ${item.validRows}, ошибок ${item.errorRows}, дублей ${item.duplicateRows}`}
                </span>
                {item.status === "confirmed" && <span className="table-secondary">{batchResult(item)}</span>}
              </div>
              <div className="import-history-side">
                <span className={`badge ${importStatusBadge[item.status]}`}>{importStatusLabels[item.status]}</span>
                <button className="text-button" disabled={props.busy} onClick={() => props.onOpen(item.id)}>
                  <Eye size={14} aria-hidden="true" /> Открыть
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
