import { useEffect, useState } from "react";
import { api } from "../../shared/api/client";
import { CONNECTOR_KEYS, CONNECTOR_META } from "../../shared/api/connectors";
import { AuditPage, AuditQuery, AuditRow, StatusOption } from "../../shared/api/types";
import { useAsync } from "../../shared/hooks/useAsync";
import { useDebounced } from "../../shared/hooks/useDebounced";
import { formatDateTime } from "../../shared/lib/format";
import { Button, Card, EmptyState, ErrorMessage, Spinner } from "../../shared/ui";
import { useSession } from "../auth/AuthContext";

export const PAGE_SIZE = 25;

const when = (iso: string | null) => (iso ? formatDateTime(iso) : "—");

export function formatBytes(n: number | null): string {
  if (n === null) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** The label for a stored status, from the status table (names by code, compared without case). */
export function statusLabel(status: string | null, names: Record<string, string> = {}): string {
  if (!status) return "—";
  const code = status.trim().toUpperCase();
  if (names[code]) return names[code];
  const words = code.replace(/[\s_-]+/g, " ").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The event's own fields as "name: value" pairs, cut short so a long event stays on one line. */
export function summarizeDetails(details: Record<string, unknown> | null): string {
  if (!details) return "—";
  const parts = Object.entries(details).map(([k, v]) => `${k}: ${typeof v === "object" && v !== null ? JSON.stringify(v) : String(v)}`);
  if (parts.length === 0) return "—";
  const text = parts.join(" · ");
  return text.length > 160 ? `${text.slice(0, 157)}…` : text;
}

const connectorLabel = (type: string | null) => {
  if (!type) return "—";
  const key = CONNECTOR_KEYS.find((k) => k.toUpperCase() === type.toUpperCase());
  return key ? CONNECTOR_META[key].label : type;
};

type SortKey = NonNullable<AuditQuery["sort"]>;
type Sort = { key: SortKey; descending: boolean };

/** The text and date filters, one per column. The connector filter is the Connector column's select. */
interface Filters {
  whenFrom: string;
  whenTo: string;
  event: string;
  connector: string;
  status: string;
  createdBy: string;
  details: string;
}
const NO_FILTERS: Filters = { whenFrom: "", whenTo: "", event: "", connector: "", status: "", createdBy: "", details: "" };
const hasFilters = (f: Filters) => Object.values(f).some((v) => v !== "");

/** A tab's fixed filter: everything, the sign-in events, or one connector's events. */
type Tab = { id: string; label: string; filter: { connector?: string; authentication?: boolean } };
const TABS: Tab[] = [
  { id: "all", label: "All", filter: {} },
  { id: "authentication", label: "Authentication", filter: { authentication: true } },
  ...CONNECTOR_KEYS.map((k) => ({ id: k, label: CONNECTOR_META[k].label, filter: { connector: k } })),
];

function SortHeader({ label, column, sort, onSort }: { label: string; column: SortKey; sort: Sort; onSort: (c: SortKey) => void }) {
  const active = sort.key === column;
  return (
    <th aria-sort={active ? (sort.descending ? "descending" : "ascending") : "none"}>
      <button type="button" className="sort-btn" onClick={() => onSort(column)}>
        {label}{active ? (sort.descending ? " ▼" : " ▲") : ""}
      </button>
    </th>
  );
}

function Logs({ rows, sort, onSort, filters, setFilter, connectorLocked, statuses, statusNames }: {
  rows: AuditRow[]; sort: Sort; onSort: (c: SortKey) => void; filters: Filters;
  setFilter: <K extends keyof Filters>(key: K, value: Filters[K]) => void; connectorLocked: boolean;
  statuses: StatusOption[]; statusNames: Record<string, string>;
}) {
  return (
    <table className="data-table">
      <thead>
        <tr>
          <SortHeader label="When" column="when" sort={sort} onSort={onSort} />
          <SortHeader label="Event" column="event" sort={sort} onSort={onSort} />
          <SortHeader label="Connector" column="connector" sort={sort} onSort={onSort} />
          <SortHeader label="Status" column="status" sort={sort} onSort={onSort} />
          <SortHeader label="Created by" column="created_by" sort={sort} onSort={onSort} />
          <SortHeader label="Details" column="details" sort={sort} onSort={onSort} />
        </tr>
        <tr className="filter-row">
          <th>
            <div className="filter-dates">
              <input type="date" aria-label="From date" value={filters.whenFrom} onChange={(e) => setFilter("whenFrom", e.target.value)} />
              <input type="date" aria-label="To date" value={filters.whenTo} onChange={(e) => setFilter("whenTo", e.target.value)} />
            </div>
          </th>
          <th><input aria-label="Filter by event" placeholder="Contains…" value={filters.event} onChange={(e) => setFilter("event", e.target.value)} /></th>
          <th>
            <select aria-label="Filter by connector" value={connectorLocked ? "" : filters.connector} disabled={connectorLocked} onChange={(e) => setFilter("connector", e.target.value)}>
              <option value="">{connectorLocked ? "This tab" : "Any"}</option>
              {CONNECTOR_KEYS.map((k) => <option key={k} value={k}>{CONNECTOR_META[k].label}</option>)}
            </select>
          </th>
          <th>
            <select aria-label="Filter by status" value={filters.status} onChange={(e) => setFilter("status", e.target.value)}>
              <option value="">Any</option>
              {statuses.map((st) => <option key={st.type} value={st.type}>{st.name}</option>)}
            </select>
          </th>
          <th><input aria-label="Filter by created by" placeholder="Contains…" value={filters.createdBy} onChange={(e) => setFilter("createdBy", e.target.value)} /></th>
          <th><input aria-label="Filter by details" placeholder="Contains…" value={filters.details} onChange={(e) => setFilter("details", e.target.value)} /></th>
        </tr>
      </thead>
      <tbody>
        {rows.map((a) => (
          <tr key={a.id}>
            <td>{when(a.created_at)}</td>
            <td className="mono">{a.action}{a.source && <span className="muted small"> · {a.source}</span>}</td>
            <td>{connectorLabel(a.connector_type)}</td>
            <td>{statusLabel(a.status, statusNames)}</td>
            <td>{a.created_by}</td>
            <td className="wrap">{summarizeDetails(a.details)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Logs: the audit trail as one table. Every column sorts and filters on the server, across the whole log; 25 rows a page. */
export function ActivityPage() {
  const { session, guard } = useSession();
  const [tabId, setTabId] = useState("all");
  const [page, setPage] = useState(1);
  const [sort, setSort] = useState<Sort>({ key: "when", descending: true });
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const tab = TABS.find((t) => t.id === tabId) ?? TABS[0];
  const connectorLocked = !!tab.filter.connector;
  // Text and date filters wait for a pause in typing before the server is asked again.
  const debounced = useDebounced(filters, 300);
  const connector = tab.filter.connector ?? (debounced.connector || undefined);

  useEffect(() => setPage(1), [tabId, sort, debounced]);

  const loaded = useAsync<AuditPage>(
    () => guard(api.listAudit(session.token, {
      page,
      pageSize: PAGE_SIZE,
      sort: sort.key,
      descending: sort.descending,
      connector,
      authentication: tab.filter.authentication,
      whenFrom: debounced.whenFrom || undefined,
      whenTo: debounced.whenTo || undefined,
      event: debounced.event || undefined,
      status: debounced.status || undefined,
      createdBy: debounced.createdBy || undefined,
      details: debounced.details || undefined,
    })),
    [session.token, page, tabId, sort, connector, debounced],
  );
  const statusList = useAsync(() => guard(api.listStatuses(session.token)), [session.token]);
  const statuses = statusList.data ?? [];
  const statusNames = Object.fromEntries(statuses.map((st) => [st.type.toUpperCase(), st.name]));
  const data = loaded.data;
  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;
  const first = data && data.total > 0 ? (page - 1) * PAGE_SIZE + 1 : 0;
  const last = data ? Math.min(page * PAGE_SIZE, data.total) : 0;

  const onSort = (column: SortKey) =>
    setSort((s) => (s.key === column ? { key: column, descending: !s.descending } : { key: column, descending: column === "when" }));
  const setFilter = <K extends keyof Filters>(key: K, value: Filters[K]) => setFilters((f) => ({ ...f, [key]: value }));

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Logs</h1>
          <p className="muted">Sign-ins, configuration changes, organization changes and connector activity, as recorded in the audit trail.</p>
        </div>
        <Button onClick={loaded.reload} loading={loaded.loading && !!data}>Reload</Button>
      </div>

      <div className="tabs" role="tablist" aria-label="Log filters">
        {TABS.map((t) => (
          <button key={t.id} role="tab" aria-selected={tabId === t.id} className={tabId === t.id ? "tab active" : "tab"} onClick={() => setTabId(t.id)}>
            {t.label}
          </button>
        ))}
      </div>

      {loaded.loading && !data && <Spinner label="Loading logs" />}
      {loaded.error && <ErrorMessage onRetry={loaded.reload}>{loaded.error.message}</ErrorMessage>}
      {data && data.total === 0 && !hasFilters(filters) && (
        <EmptyState title="Nothing recorded here yet">Events appear as they happen. Records are kept only when the server uses Postgres.</EmptyState>
      )}
      {data && (data.total > 0 || hasFilters(filters)) && (
        <Card>
          {data.total === 0 && (
            <div className="pager" aria-live="polite">
              <span className="muted small">No logs match these filters.</span>
              <Button onClick={() => setFilters(NO_FILTERS)}>Clear filters</Button>
            </div>
          )}
          {data.total > 0 && <Logs rows={data.items} sort={sort} onSort={onSort} filters={filters} setFilter={setFilter} connectorLocked={connectorLocked} statuses={statuses} statusNames={statusNames} />}
          {data.total > 0 && (
            <div className="pager" aria-label="Pages">
              <span className="muted small">Showing {first}–{last} of {data.total}</span>
              <div className="pager-buttons">
                <Button onClick={() => setPage((p) => Math.max(1, p - 1))} disabled={page <= 1 || loaded.loading}>Previous</Button>
                <span className="small">Page {page} of {pages}</span>
                <Button onClick={() => setPage((p) => Math.min(pages, p + 1))} disabled={page >= pages || loaded.loading}>Next</Button>
              </div>
            </div>
          )}
        </Card>
      )}
    </>
  );
}
