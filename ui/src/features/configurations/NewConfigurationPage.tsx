import { FormEvent, useEffect, useMemo, useState } from "react";
import { Link, navigate, paths } from "../../app/router";
import { api } from "../../shared/api/client";
import { CONNECTOR_KEYS, CONNECTOR_META } from "../../shared/api/connectors";
import { ApiError, ConnectionCheck, Configuration, ConnectorKey } from "../../shared/api/types";
import { useAsync } from "../../shared/hooks/useAsync";
import { timeAgo } from "../../shared/lib/format";
import { Button, ErrorMessage, Field, Spinner, useToast } from "../../shared/ui";
import { useSession } from "../auth/AuthContext";
import { CheckView, ConnectorPanel } from "./connectors/ConnectorPanel";
import { ConnectorStepper, StepInfo } from "./connectors/ConnectorStepper";
import { CONNECTOR_DEFS } from "./connectors/definitions";
import { useConfigurationList } from "./ConfigurationsContext";
import { addableConnectors, connectorPayload, connectorState, emptyForm, FormState, formFromConfiguration, toPayload, validateForm } from "./formModel";
import { StatusBadge } from "./StatusBadge";
import { useConfiguration } from "./hooks";

/** Shown on a connector tab with no saved connection of its type, until its form is opened. */
function NoConnectorPrompt({ onAdd }: { onAdd: () => void }) {
  return (
    <div className="connector-empty">
      <p>No connector configured.</p>
      <Button variant="primary" onClick={onAdd}>Add new</Button>
    </div>
  );
}

/** The saved connections of one connector type, shown above the form on its tab. Edit reopens the form filled in from a
 * connection; Refetch reads this connector again now (only for a connection that is ready). */
function ConnectionsTable({ rows, connector }: { rows: Configuration[]; connector: ConnectorKey }) {
  const { session, guard } = useSession();
  const { refresh } = useConfigurationList();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");

  async function refetch(id: string) {
    setBusy(id);
    setError("");
    try {
      await guard(api.refetchConnector(session.token, id, connector));
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not start the refetch");
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <table className="data-table connections-table">
        <thead><tr><th>Name</th><th>Status</th><th>Created</th><th><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>
          {rows.map((c) => (
            <tr key={c.id}>
              <td><Link to={paths.configuration(c.id)}>{c.name}</Link></td>
              <td><StatusBadge status={c.status} /></td>
              <td className="muted small">{timeAgo(c.created_at)} by {c.created_by}</td>
              <td className="connection-actions">
                <Button onClick={() => navigate(paths.newConfiguration(c.id, connector))}>Edit</Button>
                <Button onClick={() => void refetch(c.id)} disabled={c.status !== "ready" || busy !== null} loading={busy === c.id} aria-label={`Refetch ${c.name}`}>Refetch</Button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {error && <ErrorMessage>{error}</ErrorMessage>}
    </>
  );
}

const hasErrorsFor = (errors: Record<string, string>, key: string) => Object.keys(errors).some((k) => k.startsWith(`${key}.`));
const withoutPrefix = (errors: Record<string, string>, key: string) => Object.fromEntries(Object.entries(errors).filter(([k]) => !k.startsWith(`${key}.`)));
const onlyPrefix = (errors: Record<string, string>, key: string) => Object.fromEntries(Object.entries(errors).filter(([k]) => k.startsWith(`${key}.`)));

/**
 * Choose the connectors you have and fill each in, in any order: there are no steps. One button does the rest: it checks
 * every connection by itself, creates the configuration, and opens the processing page. None is mandatory.
 * `templateId` pre-fills from an existing one (tokens start empty).
 */
export function NewConfigurationPage({ templateId, initialTab }: { templateId?: string; initialTab?: string }) {
  return <ConfigurationForm templateId={templateId} initialTab={initialTab} />;
}

/** The same form, to add connectors to a configuration that is ready. Only the new ones are read; the graph is rebuilt with everything. */
export function AddConnectorPage({ id }: { id: string }) {
  const { config, error, refresh } = useConfiguration(id);
  if (error && !config) return <ErrorMessage onRetry={() => void refresh()}>{error.message}</ErrorMessage>;
  if (!config) return <Spinner label="Loading configuration" />;
  return <ConfigurationForm addTo={config} />;
}

/**
 * `inline`: shown without the breadcrumb and title (the Connectors page). Closing a connector's form drops its typed tokens.
 */
export function ConfigurationForm({ templateId, addTo, inline, initialTab }: { templateId?: string; addTo?: Configuration; inline?: boolean; initialTab?: string }) {
  const { session, guard } = useSession();
  const { items, add, refresh: refreshList } = useConfigurationList();
  const toast = useToast();
  const defaults = useAsync(() => guard(api.connectorDefaults(session.token)), [session.token]);
  const template = useMemo<Configuration | undefined>(() => items?.find((c) => c.id === templateId), [items, templateId]);
  // Starts filled in immediately except when copying a template: that has to wait for the list to load.
  const [form, setForm] = useState<FormState | null>(() => (addTo ? { ...emptyForm(), name: addTo.name } : templateId ? null : emptyForm()));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [checks, setChecks] = useState<Partial<Record<ConnectorKey, CheckView>>>({});
  const [formError, setFormError] = useState("");
  const [phase, setPhase] = useState<"idle" | "checking" | "creating">("idle");
  // When adding, only the connectors the configuration does not use yet are offered.
  const offered = addTo ? addableConnectors(addTo) : CONNECTOR_KEYS;
  const tabs = CONNECTOR_DEFS.filter((d) => offered.includes(d.key));
  // Opens on the connector the user came from (Edit on a row), otherwise on the first tab.
  const startKey = tabs.find((d) => d.key === initialTab)?.key ?? tabs[0]?.key ?? CONNECTOR_DEFS[0].key;
  const [activeKey, setActiveKey] = useState<ConnectorKey>(startKey);
  // Each connector tab starts as a prompt (or a table of saved connections); its form opens when the user asks for it.
  const [openTabs, setOpenTabs] = useState<Partial<Record<ConnectorKey, boolean>>>({});

  // Once the template's own configuration has loaded, start the form from it (tokens stay empty).
  useEffect(() => {
    if (!templateId || form || !items) return;
    setForm(template ? formFromConfiguration(template) : emptyForm());
  }, [templateId, items, template, form]);

  if (defaults.loading && !defaults.data) return <Spinner label="Loading" />;
  if (!form) return <Spinner label="Loading configuration" />;
  const current = form;
  const defs = defaults.data ?? {};
  const active = tabs.find((d) => d.key === activeKey) ?? tabs[0] ?? CONNECTOR_DEFS[0];
  const busy = phase !== "idle";
  // Saved connections of the active tab's type. In create mode a tab shows them as a table, or a prompt when there are none.
  const savedHere = (items ?? []).filter((c) => c.connectors[active.key]?.enabled);
  const formOpen = !!addTo || !!openTabs[active.key] || current.connectors[active.key].enabled;
  const showPrompt = !addTo && !formOpen && savedHere.length === 0;
  const showTable = !addTo && savedHere.length > 0;
  const nameField = (wide: boolean) => (
    <Field label="Connector name" required wide={wide} value={current.name} maxLength={80} placeholder="Payments platform" autoComplete="off" error={errors.name} disabled={busy}
      onChange={(e) => { setForm({ ...current, name: e.target.value }); setErrors(({ name: _n, ...rest }) => rest); }} />
  );

  const steps: StepInfo[] = tabs.map((d) => {
    const check = checks[d.key];
    const base = connectorState(d.key, current.connectors[d.key], defs);
    const state = base === "off" ? "off" : check?.state === "checking" ? "checking" : check?.state === "bad" ? "failed" : check?.state === "ok" ? "connected" : base;
    return { key: d.key, label: CONNECTOR_META[d.key].label, state, hasError: hasErrorsFor(errors, d.key) };
  });

  const changeConnector = (key: ConnectorKey, next: FormState["connectors"][ConnectorKey]) => {
    setForm({ ...current, connectors: { ...current.connectors, [key]: next } });
    setErrors((prev) => withoutPrefix(prev, key)); // the old messages no longer describe what is typed
    setChecks((prev) => ({ ...prev, [key]: undefined })); // and a result for different values is out of date
    setFormError("");
  };

  /** Show errors for the first connector that has them and open its tab. Returns true when there were any. */
  function showErrors(all: Record<string, string>): boolean {
    const keys = Object.keys(all);
    if (!keys.length) return false;
    setErrors(all);
    const firstBad = tabs.find((d) => hasErrorsFor(all, d.key));
    if (firstBad) setActiveKey(firstBad.key);
    const names = tabs.filter((d) => hasErrorsFor(all, d.key)).map((d) => CONNECTOR_META[d.key].label);
    setFormError(all.connectors ?? (names.length ? `Needs attention: ${names.join(", ")}.` : "Check the highlighted field."));
    return true;
  }

  /** Check every switched-on connection at once, without the admin pressing anything. */
  async function checkConnections(f: FormState): Promise<boolean> {
    const keys = CONNECTOR_KEYS.filter((k) => f.connectors[k].enabled);
    setChecks(Object.fromEntries(keys.map((k) => [k, { state: "checking", message: "" } as CheckView])));
    const results = await Promise.all(keys.map(async (k): Promise<[ConnectorKey, ConnectionCheck]> => {
      try {
        return [k, await guard(api.testConnector(session.token, k, connectorPayload(k, f.connectors[k])))];
      } catch (e) {
        if (e instanceof ApiError && e.fields) setErrors((prev) => ({ ...prev, ...e.fields }));
        return [k, { ok: false, message: e instanceof Error ? e.message : "The check could not run" }];
      }
    }));
    setChecks(Object.fromEntries(results.map(([k, r]) => [k, { state: r.ok ? "ok" : "bad", message: r.message } as CheckView])));
    const failed = results.filter(([, r]) => !r.ok).map(([k]) => k);
    if (failed.length) {
      setActiveKey(failed[0]);
      setFormError(`Could not connect to ${failed.map((k) => CONNECTOR_META[k].label).join(", ")}. Fix it and try again.`);
    }
    return failed.length === 0;
  }

  /** Opens a tab's form (create mode). */
  const openTab = (key: ConnectorKey) => setOpenTabs((prev) => ({ ...prev, [key]: true }));

  /** Closes a tab's form and drops what was typed in it, the name included. */
  function closeTab(key: ConnectorKey) {
    setOpenTabs((prev) => ({ ...prev, [key]: false }));
    setForm({ ...current, name: "", connectors: { ...current.connectors, [key]: emptyForm().connectors[key] } });
    setErrors((prev) => withoutPrefix(prev, key));
    setChecks((prev) => ({ ...prev, [key]: undefined }));
    setFormError("");
  }

  /** The form as it is sent for one tab: only that tab's connector is switched on. */
  function onlyTab(f: FormState, key: ConnectorKey): FormState {
    const connectors = Object.fromEntries(CONNECTOR_KEYS.map((k) => [k, { ...f.connectors[k], enabled: k === key }])) as FormState["connectors"];
    return { ...f, connectors };
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setFormError("");
    const target = addTo ? current! : onlyTab(current!, active.key);
    if (showErrors(validateForm(target, defs))) return;
    setPhase("checking");
    try {
      if (!(await checkConnections(target))) return;
      setPhase("creating");
      if (addTo) {
        const added = Object.fromEntries(Object.entries(toPayload(current!).connectors).filter(([, c]) => c?.enabled));
        await guard(api.addConnectors(session.token, addTo.id, added));
        setForm(emptyForm()); // drops every typed token from memory
        await refreshList();
        toast.show(`Adding to “${addTo.name}”`, "success");
        navigate(paths.processing(addTo.id));
      } else if (templateId) {
        // Edit: the saved connector is updated in place. No new configuration or connector is created.
        const section = toPayload(target).connectors[active.key];
        const updated = await guard(api.updateConnector(session.token, templateId, active.key, section!));
        await refreshList();
        closeTab(active.key);
        toast.show(`“${updated.name}” updated`, "success");
      } else {
        const created = await guard(api.createConfiguration(session.token, toPayload(target)));
        add(created);
        closeTab(active.key); // closes the form and drops every typed token; the new row is already in the table
        toast.show(`“${created.name}” submitted for processing`, "success");
      }
    } catch (err) {
      if (err instanceof ApiError && err.fields) showErrors(err.fields);
      else setFormError(err instanceof Error ? err.message : "Could not submit");
    } finally {
      setPhase("idle");
    }
  }

  if (addTo && tabs.length === 0) {
    return (
      <>
        <nav aria-label="Breadcrumb" className="crumbs"><Link to={paths.configurations()}>Connectors</Link> / <Link to={paths.configuration(addTo.id)}>{addTo.name}</Link> / <span>Add a connector</span></nav>
        <ErrorMessage>Every connector is already part of this configuration.</ErrorMessage>
      </>
    );
  }
  return (
    <>
      {!inline && (<>
      {addTo ? (
        <nav aria-label="Breadcrumb" className="crumbs"><Link to={paths.configurations()}>Connectors</Link> / <Link to={paths.configuration(addTo.id)}>{addTo.name}</Link> / <span>Add a connector</span></nav>
      ) : (
        <nav aria-label="Breadcrumb" className="crumbs"><Link to={paths.configurations()}>Connectors</Link> / <span>New</span></nav>
      )}
      {addTo && (
      <div className="page-head">
        <div>
          <h1>{addTo ? `Add a connector to “${addTo.name}”` : templateId ? "Edit and resubmit" : "New Connection"}</h1>
          <p className="muted">
            {addTo
              ? "The connectors already in this configuration are kept and are not read again, so you do not need their tokens. Only what you add now is read, and the knowledge graph is rebuilt with everything. Tokens go to the server, are never shown again, and are kept only if the secrets vault is on."
              : "Switch on the connectors you have, in any order. None is mandatory, but one you switch on must be filled in. Connections are checked for you when you create the configuration. Tokens go to the server, are never shown again, and are kept only if the secrets vault is on."}
          </p>
        </div>
      </div>
      )}
      </>)}
      {templateId && items && !template && <ErrorMessage>That configuration was not found, so the form starts empty.</ErrorMessage>}
      {defaults.error && <ErrorMessage onRetry={defaults.reload}>{defaults.error.message}</ErrorMessage>}

      <form onSubmit={submit} noValidate className="new-config">

        <div className="card wizard">
          <ConnectorStepper steps={steps} activeKey={active.key} onSelect={(key) => setActiveKey(key as ConnectorKey)} />
          <fieldset className="panel-fieldset" disabled={busy}>
            {showTable && <ConnectionsTable rows={savedHere} connector={active.key} />}
            {showTable && !formOpen && (
              <div className="connector-actions"><Button variant="primary" onClick={() => openTab(active.key)}>Add new</Button></div>
            )}
            {showPrompt && <NoConnectorPrompt onAdd={() => openTab(active.key)} />}
            {formOpen && (
              <ConnectorPanel
                key={active.key} def={active} value={current.connectors[active.key]} serverDefault={defs[active.key]} check={checks[active.key]}
                errors={Object.fromEntries(Object.entries(onlyPrefix(errors, active.key)).map(([k, v]) => [k.slice(active.key.length + 1), v]))}
                onChange={(v) => changeConnector(active.key, v)}
                leading={addTo ? undefined : nameField(true)}
              />
            )}
          </fieldset>
          {formOpen && (
          <div className="wizard-foot">
            {formError && <span role="alert" className="field-error">{formError}</span>}
            <span className="spacer" />
            <Button onClick={() => (addTo ? navigate(paths.configuration(addTo.id)) : closeTab(active.key))} disabled={busy}>Cancel</Button>
            <Button variant="primary" type="submit" loading={busy}>
              {phase === "checking" ? "Checking connections" : phase === "creating" ? (addTo ? "Adding" : templateId ? "Saving" : "Creating") : addTo ? "Add" : templateId ? "Save" : "Create"}
            </Button>
          </div>
          )}
        </div>
      </form>
    </>
  );
}
