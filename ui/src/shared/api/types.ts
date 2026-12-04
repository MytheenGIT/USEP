// The API contract between the console UI and the backend (services/connectors/console_api). Keep in sync with
// console_api/models.py and the table in ../../../README.md.
export type ConfigStatus = "submitted" | "processing" | "ready" | "failed";
export type SourceState = "pending" | "success" | "failed" | "skipped";

export type ConnectorKey = "ado" | "jira" | "confluence" | "gitlab" | "github" | "servicenow" | "figma";
export type TargetField = "project_names" | "project_keys" | "space_keys" | "project_paths" | "repositories" | "tables" | "file_keys";
/** Another way to say what to read, besides the target list: Jira's own JQL, or every GitLab or GitHub repository the token's user can reach. */
export type AlternativeField = "jql_queries" | "all_member_projects";
export type CredentialMode = "provided" | "server" | "none";
/** GitHub and GitLab: a token calls the platform API; an SSH key reads the commit history with git. */
export type AuthMethod = "token" | "ssh_key";

/**
 * What the form sends for one connector. No connector is mandatory: `enabled: false` (or leaving it out) means the
 * connector is not used and nothing else in it is checked. `api_token` is write-only: the server never returns or stores it.
 */
export interface ConnectorInput {
  enabled: boolean;
  use_server_credentials: boolean;
  base_url?: string;
  email?: string; // Atlassian: the account email. ServiceNow: the username
  api_token?: string; // the token (the password for ServiceNow); write-only
  auth_method?: AuthMethod; // GitHub and GitLab; token when left out
  ssh_key?: string; // GitHub and GitLab with auth_method "ssh_key"; write-only
  project_names?: string[]; // ado: projects to ingest
  project_keys?: string[]; // jira: any number; each is read in full
  jql_queries?: string[]; // jira: the admin's own JQL, one scope each
  space_keys?: string[]; // confluence
  project_paths?: string[]; // gitlab: any number of repositories
  repositories?: string[]; // github: owner/repo, a link, or an SSH link
  all_member_projects?: boolean; // gitlab and github: also every repository the token's user can reach
  tables?: string[]; // servicenow: incident, change_request, ...
  encoded_query?: string; // servicenow: narrows every table
  file_keys?: string[]; // figma
}

export interface ConfigInput {
  name: string;
  connectors: Partial<Record<ConnectorKey, ConnectorInput>>;
}

/** What was configured for one connector. Secrets are never part of it. */
export interface ConnectorSummary {
  enabled: boolean;
  base_url?: string | null;
  email?: string | null;
  targets: string[];
  jql_queries: string[];
  all_member_projects: boolean;
  auth_method: AuthMethod;
  encoded_query: string;
  credentials: CredentialMode;
  /** When the connector was first read for this configuration, and last read successfully. Empty until a read succeeds. */
  first_read_at?: string | null;
  last_read_at?: string | null;
}

/** What the server already holds for a connector (so the form can offer "use server credentials"). */
export interface ConnectorDefault {
  base_url?: string | null;
  credentials_configured: boolean;
  /** Why the connector cannot be used right now (Figma until the DPIA is signed off), else null. */
  blocked_reason?: string | null;
  /** GitHub and GitLab: whether this server can read repositories over SSH. */
  ssh_available?: boolean;
}

export interface RepositoryChoice {
  path: string;
  name: string;
  visibility?: string | null;
  description?: string | null;
}

export interface RepositoryList {
  repositories: RepositoryChoice[];
  truncated: boolean;
}

export interface ConnectionCheck {
  ok: boolean;
  message: string;
}

/** Outcome of reading one source for a configuration. `source` is a connector key. */
export interface SourceStatus {
  source: string;
  state: SourceState;
  documents_count: number;
  detail?: string | null;
}

export interface Configuration {
  id: string;
  name: string;
  connectors: Record<string, ConnectorSummary>;
  status: ConfigStatus;
  status_detail?: string | null;
  created_at: string;
  created_by: string;
  sources?: SourceStatus[];
}

export interface Session {
  token: string;
  username: string;
  /** "admin" runs the application (settings, activity, organization); "user" builds configurations. */
  role: "admin" | "user";
}

/** One account in the Users table. */
export interface UserRow {
  first_name: string;
  last_name: string | null;
  email: string;
  role: "admin" | "user";
}

/** The organization this server runs for: shown in admin Settings. */
export interface Organization {
  name: string;
  address: string | null;
  website: string | null;
}

/** How often the platform re-reads each source to keep the knowledge graph current. A 5-field cron expression per connector. */
export interface SchedulerSettings {
  enabled: boolean;
  cron: Record<ConnectorKey, string>;
}

/** A row of the connector table. The token itself is never sent, only whether one is stored. */
export interface ConnectorRow {
  id: number; type: string; name: string; url: string | null; project_id: string | null; query: string | null;
  user_email: string | null; repo_list: string[]; has_token: boolean; activities: number; last_activity_at: string | null;
}
/** A row of connector_activity: one read of a connector. */
export interface ActivityRow {
  id: number; connector_id: number; connector_type: string; url: string | null; started_at: string | null;
  ended_at: string | null; status: string; details: string | null; size: number | null; hash_key: string | null;
  ingestion_type: string | null;
}
/** A row of audit_log. trace_type is the area's name (CONNECTORS, USER, ...); connector_type is the connector's type, if it has one. */
export interface AuditRow {
  id: string;
  created_at: string;
  trace_type: string | null;
  trace_id: string | null;
  source: string | null;
  action: string;
  status: string | null;
  created_by: string;
  connector_type: string | null;
  details: Record<string, unknown> | null;
}

/** What the Logs table asks for: one page, sorted, with every filter applied on the server. */
export interface AuditQuery {
  page: number;
  pageSize: number;
  sort?: "when" | "event" | "connector" | "status" | "created_by" | "details";
  descending?: boolean;
  connector?: string;
  authentication?: boolean;
  whenFrom?: string;
  whenTo?: string;
  event?: string;
  status?: string;
  createdBy?: string;
  details?: string;
}

/** Which stored graph is the organization's knowledge graph. */
export interface TenantGraphRef {
  configuration_id: string;
}

/** A state from the status table: type is the stored code, name the label. */
export interface StatusOption {
  type: string;
  name: string;
}

/** One page of the Logs table. */
export interface AuditPage {
  items: AuditRow[];
  total: number;
  page: number;
  page_size: number;
}

export interface FileText {
  content?: string | null;
  content_skipped?: string | null;
}

export interface Api {
  connectorDefaults(token: string): Promise<Record<string, ConnectorDefault>>;
  testConnector(token: string, key: ConnectorKey, input: ConnectorInput): Promise<ConnectionCheck>;
  /** GitHub and GitLab: the repositories the entered token can reach, for choosing from. */
  listRepositories(token: string, key: ConnectorKey, input: ConnectorInput): Promise<RepositoryList>;
  /** The password is sent as its SHA-256 hex digest (computed in the browser); the server compares it with the stored hash. */
  login(username: string, passwordDigest: string): Promise<Session>;
  logout(token: string): Promise<void>;
  listConfigurations(token: string): Promise<Configuration[]>;
  createConfiguration(token: string, input: ConfigInput): Promise<Configuration>;
  /** Add connectors to a configuration that is ready. Only the new ones are read; the graph is rebuilt from saved results. */
  addConnectors(token: string, id: string, connectors: ConfigInput["connectors"]): Promise<Configuration>;
  /** Edit one connector of a ready configuration: its settings are updated in place and it is read again in full.
   *  The configuration is not copied: the same one answers, "processing" until the read finishes. */
  updateConnector(token: string, id: string, key: ConnectorKey, connector: ConnectorInput): Promise<Configuration>;
  /** Read one connector of a ready configuration again, now. Answers at once with the configuration "processing". */
  refetchConnector(token: string, id: string, key: ConnectorKey): Promise<Configuration>;
  getConfiguration(token: string, id: string): Promise<Configuration>;
  /** The whole text of one changed file (the graph holds only its diff). */
  getFile(token: string, configId: string, blobSha: string): Promise<FileText>;
  getSchedulerSettings(token: string): Promise<SchedulerSettings>;
  saveSchedulerSettings(token: string, settings: SchedulerSettings): Promise<SchedulerSettings>;
  listUsers(token: string): Promise<UserRow[]>;
  getOrganization(token: string): Promise<Organization>;
  saveOrganization(token: string, organization: Organization): Promise<Organization>;
  /** The database's connector, connector_activity and audit_log tables, newest first. */
  listConnectorRows(token: string): Promise<ConnectorRow[]>;
  listActivities(token: string): Promise<ActivityRow[]>;
  listAudit(token: string, query: AuditQuery): Promise<AuditPage>;
  listStatuses(token: string): Promise<StatusOption[]>;
  /** The organization's knowledge graph: the configuration it is stored under, or null when there is none yet. */
  getTenantGraph(token: string): Promise<TenantGraphRef | null>;
}

/** Field errors keyed "name", "connectors", or "<connector>.<field>" such as "jira.project_keys". */
export type FieldMessages = Record<string, string>;

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public fields?: FieldMessages,
    public code?: string,
    public traceId?: string,
  ) {
    super(message);
  }
}
