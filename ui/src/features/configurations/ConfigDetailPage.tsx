import { useState } from "react";
import { Link, navigate, paths } from "../../app/router";
import { api } from "../../shared/api/client";
import { ApiError, ConnectorKey, ConnectorSummary } from "../../shared/api/types";
import { formatDateTime, oldestLastRead, sourceLabel, timeAgo } from "../../shared/lib/format";
import { Badge, Button, Card, ErrorMessage, Spinner } from "../../shared/ui";
import { useSession } from "../auth/AuthContext";
import { useSchedulerEnabled } from "../settings/useSchedulerEnabled";
import { ConnectorLogo } from "./connectors/ConnectorLogo";
import { useConfiguration, isPending } from "./hooks";
import { SourceStatusList } from "./SourceStatusList";
import { StatusBadge } from "./StatusBadge";

const CREDENTIALS: Record<ConnectorSummary["credentials"], string> = {
  provided: "Token entered in the form",
  server: "Server credentials",
  none: "No credentials",
};

export function ConfigDetailPage({ id }: { id: string }) {
  const { config, error, refresh } = useConfiguration(id);
  const { session, guard } = useSession();
  const schedulerEnabled = useSchedulerEnabled();
  const [starting, setStarting] = useState<string | null>(null);
  const [refetchError, setRefetchError] = useState<string | null>(null);

  const refetchConnector = async (key: ConnectorKey) => {
    setStarting(key);
    setRefetchError(null);
    try {
      await guard(api.refetchConnector(session.token, id, key));
      await refresh(); // the configuration is now "processing", so the page keeps polling until it is ready again
    } catch (e) {
      setRefetchError(e instanceof Error ? e.message : "Could not start the refetch");
    } finally {
      setStarting(null);
    }
  };

  if (error && !config) {
    const gone = error instanceof ApiError && error.status === 404; // trying again cannot bring it back
    return (
      <>
        <ErrorMessage onRetry={gone ? undefined : () => void refresh()}>
          {gone ? "This configuration was not found. It was removed, or it belongs to a different tenant than the one this server runs with." : error.message}
        </ErrorMessage>
        <p><Link to={paths.configurations()}>Back to configurations</Link></p>
      </>
    );
  }
  if (!config) return <Spinner label="Loading configuration" />;

  const enabled = Object.entries(config.connectors).filter(([, s]) => s.enabled);
  const oldestRead = oldestLastRead(config.connectors);

  return (
    <>
      <nav aria-label="Breadcrumb" className="crumbs"><Link to={paths.configurations()}>Configurations</Link> / <span>{config.name}</span></nav>
      <div className="page-head">
        <div>
          <h1>{config.name} <span><StatusBadge status={config.status} /></span></h1>
          <p className="muted">Created {formatDateTime(config.created_at)} by {config.created_by}</p>
        </div>
        <div className="row-gap">
          <Button onClick={() => navigate(paths.addConnectors(config.id))} disabled={config.status !== "ready"} title={config.status === "ready" ? undefined : "A connector can be added once the configuration is ready"}>Add a connector</Button>
          <Button onClick={() => navigate(paths.newConfiguration(config.id))}>Edit and resubmit</Button>
          <Button variant="primary" onClick={() => navigate(paths.graph(config.id))} disabled={config.status !== "ready"}>View knowledge graph</Button>
        </div>
      </div>

      {refetchError && <ErrorMessage>{refetchError}</ErrorMessage>}
      {isPending(config) && <div className="alert alert-info" role="status"><span className="spinner" aria-hidden="true" /> Reading sources. This page updates by itself.</div>}
      {config.status === "failed" && <ErrorMessage>{config.status_detail ?? "Processing failed."}</ErrorMessage>}
      {config.status === "ready" && config.status_detail && <div className="alert alert-warning" role="status">{config.status_detail}</div>}
      {config.status === "ready" && schedulerEnabled === false && (
        <div className="alert alert-warning" role="status">
          <span>
            Automatic updates are off — {oldestRead ? `data here was last read ${timeAgo(oldestRead)}` : "when this was last read is not recorded"}.
            Turn it on in <Link to={paths.settings()}>Settings</Link>, or use Refetch below.
          </span>
        </div>
      )}

      {config.ontology && (
        <div className="alert alert-info" role="status">
          Graph checked against ontology {config.ontology.version} (digest <code>{config.ontology.digest.slice(0, 12)}</code>{config.ontology.reference_only ? ", placeholder packs" : ""}).{" "}
          <Link to={paths.ontology(config.id)}>View the ontology</Link>
        </div>
      )}

      <div className="grid-2">
        <Card title="Sources"><SourceStatusList sources={config.sources ?? []} /><p className="muted small">Only the connectors you switched on are read.</p></Card>
        <Card title="Connectors">
          <ul className="source-list">
            {enabled.map(([key, s]) => (
              <li key={key} className="source-row">
                <div className="source-name"><ConnectorLogo connector={key} size={26} /><strong>{sourceLabel(key)}</strong><Badge>{CREDENTIALS[s.credentials]}</Badge>
                  <Button

                    loading={starting === key}
                    disabled={config.status !== "ready"}
                    onClick={() => void refetchConnector(key as ConnectorKey)}
                    title={config.status === "ready" ? "Read this connector again now" : "Available once the configuration is ready"}
                    aria-label={`Refetch ${sourceLabel(key)}`}
                    style={{ marginLeft: "auto" }}
                  >Refetch</Button></div>
                <div className="muted small read-times">
                  First read {s.first_read_at ? formatDateTime(s.first_read_at) : "not recorded"}
                  {" · "}Last read {s.last_read_at ? `${formatDateTime(s.last_read_at)} (${timeAgo(s.last_read_at)})` : "not recorded"}
                </div>
                {s.base_url && <div className="mono">{s.base_url}</div>}
                {s.email && <div className="muted small">{s.email}</div>}
                <div className="chips">
                  {s.targets.map((t) => <span key={t} className="tag tag-static">{t}</span>)}
                  {s.all_member_projects && <span className="tag tag-static">every repository you are a member of</span>}
                </div>
                {(s.jql_queries ?? []).length > 0 && <ul className="jql-list">{s.jql_queries.map((q) => <li key={q} className="mono small">{q}</li>)}</ul>}
              </li>
            ))}
          </ul>
          <p className="muted small">Refetch reads one connector again now. A token typed into the form is not kept after a run (unless the vault is on), so refetch works for connectors that use server credentials; otherwise use Edit and resubmit.</p>
        </Card>
      </div>
    </>
  );
}
