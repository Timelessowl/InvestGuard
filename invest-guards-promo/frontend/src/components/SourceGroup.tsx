import type { ReactNode } from "react";

/** Sources of one kind under a heading: news, hiring, land, construction, utilities, regional data. */
export function SourceGroup({ id, title, automatic, working, fileOnly, children }: {
  id: string;
  title: string;
  /** Collected by the service; file-only sources are filled by uploads and are neither working nor broken. */
  automatic: number;
  working: number;
  fileOnly: number;
  children: ReactNode;
}) {
  const status = [automatic > 0 && `работают ${working} из ${automatic}`, fileOnly > 0 && `загрузка файлом: ${fileOnly}`]
    .filter(Boolean)
    .join(" · ");
  return (
    <section className="source-group" aria-labelledby={`source-group-${id}`}>
      <h3 id={`source-group-${id}`} className="source-group-title">
        {title}
        <span className="small-label">{status}</span>
      </h3>
      <ul className="source-list">{children}</ul>
    </section>
  );
}
