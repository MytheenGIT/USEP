import { FormEvent, useEffect, useState } from "react";
import { api } from "../../shared/api/client";
import { CONNECTOR_KEYS, CONNECTOR_META } from "../../shared/api/connectors";
import { ApiError, Organization, SchedulerSettings, UserRow } from "../../shared/api/types";
import { useAsync } from "../../shared/hooks/useAsync";
import { BrandLogo, Button, Card, ErrorMessage, Field, Icon, Spinner, Switch, useToast } from "../../shared/ui";
import { useSession } from "../auth/AuthContext";

type Tab = "overview" | "organization" | "users" | "scheduler" | "datastore" | "llm";
const TABS: { id: Tab; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "organization", label: "Organization" },
  { id: "users", label: "Users" },
  { id: "scheduler", label: "Scheduler" },
  { id: "datastore", label: "Data Store" },
  { id: "llm", label: "LLM" },
];

/** A loose check (5 space-separated fields, each digits/`*`/`/`/`,`/`-`) so a typo shows up before Save; the
 * server has the real parser and is the one that decides what is valid. */
export function looksLikeCron(value: string): boolean {
  const fields = value.trim().split(/\s+/);
  return fields.length === 5 && fields.every((f) => /^[0-9*/,-]+$/.test(f));
}

const CRON_EXAMPLES = [
  { expr: "*/15 * * * *", label: "Every 15 minutes" },
  { expr: "0 * * * *", label: "Every hour, on the hour" },
  { expr: "0 */6 * * *", label: "Every 6 hours" },
  { expr: "0 2 * * *", label: "Every day at 02:00" },
  { expr: "0 0 * * 0", label: "Every Sunday at midnight" },
];

function CronGuide() {
  return (
    <Card title="Cron expressions">
      <p className="muted small">Five fields, separated by spaces, all in UTC:</p>
      <pre className="mono small cron-fields">minute hour day-of-month month day-of-week</pre>
      <p className="muted small"><code>*</code> means "every value". <code>*/15</code> means "every 15 units". A number picks one value.</p>
      <table className="cron-examples">
        <tbody>
          {CRON_EXAMPLES.map((e) => (
            <tr key={e.expr}><td className="mono">{e.expr}</td><td className="muted small">{e.label}</td></tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

const sameSettings = (a: SchedulerSettings, b: SchedulerSettings) => a.enabled === b.enabled && CONNECTOR_KEYS.every((k) => a.cron[k] === b.cron[k]);

/** Platform-wide settings for the administrator: a profile-style header for UST, then Overview and Scheduler tabs. */
export function SettingsPage() {
  const [tab, setTab] = useState<Tab>("overview");
  const { session, guard } = useSession();
  const loaded = useAsync(() => guard(api.getSchedulerSettings(session.token)), [session.token]);

  return (
    <div className="settings">
      <div className="settings-banner" aria-hidden="true" />
      <div className="settings-head">
        <span className="settings-avatar"><BrandLogo brand="ust" size={44} /></span>
        <div>
          <h1>UST</h1>
          <p className="muted">Universal Semantic Engineering Platform &bull; Platform settings</p>
        </div>
      </div>

      <div className="tabs" role="tablist" aria-label="Settings sections">
        {TABS.map((t) => (
          <button key={t.id} role="tab" id={`tab-${t.id}`} aria-selected={tab === t.id} aria-controls={`panel-${t.id}`} className={tab === t.id ? "tab active" : "tab"} onClick={() => setTab(t.id)}>
            {t.label}
          </button>
        ))}
      </div>

      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {loaded.loading && !loaded.data && <Spinner label="Loading settings" />}
        {loaded.error && <ErrorMessage onRetry={loaded.reload}>{loaded.error.message}</ErrorMessage>}
        {loaded.data && tab === "overview" && <Overview scheduler={loaded.data} onOpenScheduler={() => setTab("scheduler")} />}
        {tab === "organization" && <OrganizationPanel />}
        {tab === "users" && <UsersPanel />}
        {tab === "datastore" && <PlaceholderPanel title="Data Store" />}
        {tab === "llm" && <PlaceholderPanel title="LLM" />}
        {loaded.data && tab === "scheduler" && <SchedulerPanel initial={loaded.data} onSaved={loaded.reload} />}
      </div>
    </div>
  );
}

function Overview({ scheduler, onOpenScheduler }: { scheduler: SchedulerSettings; onOpenScheduler: () => void }) {
  const { session } = useSession();
  return (
    <div className="settings-grid">
      <Card title="About this platform">
        <dl className="profile-facts">
          <div><dt>Platform</dt><dd>Universal Semantic Engineering Platform (UST)</dd></div>
          <div><dt>Signed in as</dt><dd>{session.username}, Administrator</dd></div>
          <div><dt>Connectors available</dt><dd>{CONNECTOR_KEYS.map((k) => CONNECTOR_META[k].label).join(", ")}</dd></div>
        </dl>
      </Card>
      <Card title="Scheduler" actions={<Button variant="secondary" onClick={onOpenScheduler}>Configure</Button>}>
        <dl className="profile-facts">
          <div><dt>Automatic updates</dt><dd>{scheduler.enabled ? "On" : "Off, sources are only read when you start a run"}</dd></div>
          {scheduler.enabled && <div><dt>Sources scheduled</dt><dd>{CONNECTOR_KEYS.length}</dd></div>}
        </dl>
      </Card>
    </div>
  );
}

/** The accounts of this platform. Editing is not wired yet: the pencil is shown for the layout only. */
function UsersPanel() {
  const { session, guard } = useSession();
  const loaded = useAsync(() => guard(api.listUsers(session.token)), [session.token]);
  if (loaded.loading && !loaded.data) return <Spinner label="Loading users" />;
  if (loaded.error) return <ErrorMessage onRetry={loaded.reload}>{loaded.error.message}</ErrorMessage>;
  const users: UserRow[] = loaded.data ?? [];
  return (
    <Card title="Users">
      <table className="data-table">
        <thead><tr><th>Name</th><th>Email</th><th>Role</th><th><span className="sr-only">Edit</span></th></tr></thead>
        <tbody>
          {users.map((u) => {
            const name = [u.first_name, u.last_name].filter(Boolean).join(" ");
            return (
              <tr key={u.email}>
                <td>{name}</td>
                <td className="wrap">{u.email}</td>
                <td>{u.role === "admin" ? "Administrator" : "User"}</td>
                <td className="num"><button type="button" className="icon-btn" aria-label={`Edit ${name}`}><Icon name="pencil" size={16} /></button></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Card>
  );
}

/** A tab that is in place for details to be added later. */
function PlaceholderPanel({ title }: { title: string }) {
  return (
    <Card title={title}>
      <p className="muted small">Details for {title} will be added here.</p>
    </Card>
  );
}

/** The organization this platform runs for. Everyone can read the name; only the administrator can save it. */
function OrganizationPanel() {
  const { session, guard } = useSession();
  const toast = useToast();
  const loaded = useAsync(() => guard(api.getOrganization(session.token)), [session.token]);
  const [saved, setSaved] = useState<Organization | null>(null);
  const [draft, setDraft] = useState<Organization | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (loaded.data) {
      setSaved(loaded.data);
      setDraft(loaded.data);
    }
  }, [loaded.data]);

  // Save is only enabled when a field differs from what is saved (an empty field and a missing value are the same).
  const dirty = !!saved && !!draft && (
    draft.name.trim() !== saved.name.trim() || (draft.address ?? "") !== (saved.address ?? "") || (draft.website ?? "") !== (saved.website ?? "")
  );

  if (loaded.loading && !loaded.data) return <Spinner label="Loading organization" />;
  if (loaded.error) return <ErrorMessage onRetry={loaded.reload}>{loaded.error.message}</ErrorMessage>;
  if (!draft) return null;

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const next = await guard(api.saveOrganization(session.token, draft));
      setSaved(next);
      setDraft(next);
      toast.show("Organization saved", "success");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the organization");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Organization">
      <p className="muted small">The organization this platform runs for. Users see the name; only the administrator can change it.</p>
      <form onSubmit={save} className="org-form">
        <Field label="Name" value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} required maxLength={200} />
        <Field label="Address" value={draft.address ?? ""} onChange={(e) => setDraft({ ...draft, address: e.target.value })} maxLength={500} />
        <Field label="Website" type="url" value={draft.website ?? ""} onChange={(e) => setDraft({ ...draft, website: e.target.value })} maxLength={300} />
        {error && <ErrorMessage>{error}</ErrorMessage>}
        <Button variant="primary" type="submit" loading={busy} disabled={!dirty || busy}>Save</Button>
      </form>
    </Card>
  );
}

function SchedulerPanel({ initial, onSaved }: { initial: SchedulerSettings; onSaved: () => void }) {
  const { session, guard } = useSession();
  const toast = useToast();
  const [saved, setSaved] = useState(initial);
  const [draft, setDraft] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const dirty = !sameSettings(saved, draft);

  useEffect(() => {
    setSaved(initial);
    setDraft(initial);
  }, [initial]);

  const setCron = (key: string, value: string) => {
    setDraft({ ...draft, cron: { ...draft.cron, [key]: value } });
    setFieldErrors(({ [`cron.${key}`]: _removed, ...rest }) => rest);
  };

  const save = async () => {
    const badLocally = draft.enabled ? CONNECTOR_KEYS.filter((k) => !looksLikeCron(draft.cron[k])) : [];
    if (badLocally.length) {
      setFieldErrors(Object.fromEntries(badLocally.map((k) => [`cron.${k}`, "Needs 5 fields: minute hour day-of-month month day-of-week"])));
      toast.show("Fix the highlighted cron expressions", "danger");
      return;
    }
    setBusy(true);
    try {
      setSaved(await guard(api.saveSchedulerSettings(session.token, draft)));
      setFieldErrors({});
      toast.show("Scheduler saved", "success");
      onSaved();
    } catch (e) {
      if (e instanceof ApiError && e.fields) setFieldErrors(e.fields);
      toast.show(e instanceof ApiError ? e.message : "Could not save the scheduler settings", "danger");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="settings-grid">
      <Card title="Scheduler" className="settings-card">
        <p className="muted">Choose how often the platform re-reads each source so the knowledge graph stays up to date.</p>
        <p className="muted small">Applies as soon as you save, to every ready connector. At each time the source is read again and only what changed since the last read is fetched. A connector with a typed-in token is refetched only while the secrets vault is on.</p>
        <div className="settings-switch">
          <Switch label="Update sources automatically" hint="When off, a source is only read when you start a run yourself." checked={draft.enabled} onChange={(enabled) => setDraft({ ...draft, enabled })} />
        </div>
        <div className="schedule-list">
          {CONNECTOR_KEYS.map((key) => {
            const error = fieldErrors[`cron.${key}`];
            return (
              <div key={key} className="schedule-row">
                <label htmlFor={`cron-${key}`}>{CONNECTOR_META[key].label}</label>
                <div className="schedule-cron">
                  <input
                    id={`cron-${key}`}

                    className="mono"
                    value={draft.cron[key]}
                    disabled={!draft.enabled}
                    placeholder="*/30 * * * *"
                    spellCheck={false}
                    aria-invalid={!!error}
                    aria-describedby={error ? `cron-${key}-err` : undefined}
                    onChange={(e) => setCron(key, e.target.value)}
                  />
                  {error && <span id={`cron-${key}-err`} className="field-error">{error}</span>}
                </div>
              </div>
            );
          })}
        </div>
        <div className="profile-actions row-gap">
          <Button variant="primary" loading={busy} disabled={!dirty} onClick={() => void save()}>Save</Button>
          <Button variant="secondary" disabled={!dirty || busy} onClick={() => { setDraft(saved); setFieldErrors({}); }}>Discard changes</Button>
        </div>
      </Card>
      <CronGuide />
    </div>
  );
}
