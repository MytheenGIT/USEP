import { Api, ApiError, FieldMessages } from "./types";

interface ErrorBody {
  message?: string;
  code?: string;
  trace_id?: string;
  fields?: FieldMessages;
}

/** Calls the backend. Paths are relative to /api (the dev server proxies /api to VITE_API_TARGET). */
async function call<T>(method: string, path: string, token?: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Cannot reach the API. Check that the backend is running.", undefined, "network");
  }
  if (!res.ok) {
    let detail: ErrorBody = {};
    try {
      detail = (await res.json()) as ErrorBody;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail.message ?? `Request failed (${res.status})`, detail.fields, detail.code, detail.trace_id);
  }
  return res.status === 204 ? (undefined as T) : ((await res.json()) as T);
}

export const httpApi: Api = {
  connectorDefaults: (t) => call("GET", "/connector-defaults", t),
  testConnector: (t, key, input) => call("POST", `/connectors/${encodeURIComponent(key)}/test`, t, input),
  listRepositories: (t, key, input) => call("POST", `/connectors/${encodeURIComponent(key)}/repositories`, t, input),
  login: (username, password) => call("POST", "/auth/login", undefined, { username, password }),
  logout: (token) => call("POST", "/auth/logout", token),
  listConfigurations: (t) => call("GET", "/configurations", t),
  createConfiguration: (t, input) => call("POST", "/configurations", t, input),
  addConnectors: (t, id, connectors) => call("POST", `/configurations/${encodeURIComponent(id)}/connectors`, t, { connectors }),
  updateConnector: (t, id, key, connector) => call("PUT", `/configurations/${encodeURIComponent(id)}/connectors/${encodeURIComponent(key)}`, t, { connectors: { [key]: connector } }),
  // the path keeps its original name ("refresh"): the backend route is unchanged, only this action's own name is
  refetchConnector: (t, id, key) => call("POST", `/configurations/${encodeURIComponent(id)}/connectors/${encodeURIComponent(key)}/refresh`, t),
  getConfiguration: (t, id) => call("GET", `/configurations/${encodeURIComponent(id)}`, t),
  getSchedulerSettings: (t) => call("GET", "/settings/scheduler", t),
  saveSchedulerSettings: (t, settings) => call("PUT", "/settings/scheduler", t, settings),
  listUsers: (t) => call("GET", "/users", t),
  getOrganization: (t) => call("GET", "/organization", t),
  saveOrganization: (t, organization) => call("PUT", "/organization", t, organization),
  getFile: (t, id, sha) => call("GET", `/configurations/${encodeURIComponent(id)}/files/${encodeURIComponent(sha)}`, t),
  listConnectorRows: (t) => call("GET", "/data/connectors", t),
  listActivities: (t) => call("GET", "/data/activities", t),
  listStatuses: (t) => call("GET", "/data/statuses", t),
  getTenantGraph: (t) => call("GET", "/graph", t),
  listAudit: (t, q) => {
    const params = new URLSearchParams({ page: String(q.page), page_size: String(q.pageSize) });
    const set = (key: string, value: string | undefined) => value && params.set(key, value);
    set("sort", q.sort);
    set("direction", q.descending === false ? "asc" : "desc");
    set("connector", q.connector);
    set("authentication", q.authentication ? "true" : undefined);
    set("when_from", q.whenFrom);
    set("when_to", q.whenTo);
    set("event", q.event);
    set("status", q.status);
    set("created_by", q.createdBy);
    set("details", q.details);
    return call("GET", `/data/audit?${params.toString()}`, t);
  },
};
