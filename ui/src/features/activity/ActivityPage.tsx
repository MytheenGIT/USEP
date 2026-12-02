import { api } from "../../shared/api/client";
import { ActivityRow, AuditRow, ConnectorRow } from "../../shared/api/types";
import { useAsync } from "../../shared/hooks/useAsync";
import { formatDateTime } from "../../shared/lib/format";
import { Badge, Button, Card, EmptyState, ErrorMessage, Spinner, Tone } from "../../shared/ui";
import { useSession } from "../auth/AuthContext";

const STATUS_TONE: Record<string, Tone> = { PASSED: "success", FAILED: "danger", IN_PROGRESS: "info" };
const INGESTION_LABEL: Record<string, string> = { FULL_DATA_INGESTION: "Full", DELTA_INGESTION: "Delta" };

const when = (iso: string | null) => (iso ? formatDateTime(iso) : "—");

export function formatBytes(n: number | null): string {
  if (n === null) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function Connectors({ rows }: { rows: ConnectorRow[] }) {
  return (
    <table className="data-table">
      <thead><tr><th>ID</th><th>Type</th><th>Address</th><th>Reads</th><th>Token</th><th>Runs</th><th>Last run</th></tr></thead>
      <tbody>
        {rows.map((c) => (
          <tr key={c.id}>
            <td className="mono">{c.id}</td>
            <td>{c.name}</td>
            <td className="wrap">{c.url || "—"}</td>
            <td className="wrap">{c.repo_list.length ? c.repo_list.join(", ") : "—"}</td>
            <td>{c.has_token ? "Stored, encrypted" : "None"}</td>
            <td className="num">{c.activities}</td>
            <td>{when(c.last_activity_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Activities({ rows }: { rows: ActivityRow[] }) {
  return (
    <table className="data-table">
      <thead><tr><th>ID</th><th>Connector</th><th>Started</th><th>Ended</th><th>Read</th><th>Status</th><th>Size</th><th>Details</th></tr></thead>
      <tbody>
        {rows.map((a) => (
          <tr key={a.id}>
            <td className="mono">{a.id}</td>
            <td>{a.connector_type} <span className="muted">#{a.connector_id}</span></td>
            <td>{when(a.started_at)}</td>
            <td>{when(a.ended_at)}</td>
            <td>{a.ingestion_type ? INGESTION_LABEL[a.ingestion_type] ?? a.ingestion_type : "—"}</td>
            <td><Badge tone={STATUS_TONE[a.status] ?? "neutral"}>{a.status}</Badge></td>
            <td className="num">{formatBytes(a.size)}</td>
            <td className="wrap">{a.details ?? "—"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Audit({ rows }: { rows: AuditRow[] }) {
  return (
    <table className="data-table">
      <thead><tr><th>ID</th><th>When</th><th>About</th><th>Details</th><th>Version</th></tr></thead>
      <tbody>
        {rows.map((a) => (
          <tr key={a.id}>
            <td className="mono">{a.id}</td>
            <td>{when(a.created_at)}</td>
            <td>{a.trace_type ?? "—"}{a.trace_id !== null && <span className="muted"> #{a.trace_id}</span>}</td>
            <td className="wrap">{a.details ?? "—"}</td>
            <td className="mono">{a.version}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** What the database holds: the connector, connector_activity and audit_log tables, newest first. */
export function ActivityPage() {
  const { session, guard } = useSession();
  const loaded = useAsync(
    () => guard(Promise.all([api.listConnectorRows(session.token), api.listActivities(session.token), api.listAudit(session.token)])),
    [session.token],
  );
  const [connectors, activities, audit] = loaded.data ?? [[], [], []];

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Activity</h1>
          <p className="muted">Every connector, each time it was read, and the audit trail, as stored in the database.</p>
        </div>
        <Button onClick={loaded.reload} loading={loaded.loading && !!loaded.data}>Reload</Button>
      </div>
      {loaded.loading && !loaded.data && <Spinner label="Loading activity" />}
      {loaded.error && <ErrorMessage onRetry={loaded.reload}>{loaded.error.message}</ErrorMessage>}
      {loaded.data && connectors.length === 0 && (
        <EmptyState title="Nothing recorded yet">Connectors appear here after their first read. Records are kept only when the server uses Postgres.</EmptyState>
      )}
      {loaded.data && connectors.length > 0 && (
        <div className="stack">
          <Card title={`Connectors (${connectors.length})`}><Connectors rows={connectors} /></Card>
          <Card title={`Connector activity (latest ${activities.length})`}><Activities rows={activities} /></Card>
          <Card title={`Audit log (latest ${audit.length})`}><Audit rows={audit} /></Card>
        </div>
      )}
    </>
  );
}
