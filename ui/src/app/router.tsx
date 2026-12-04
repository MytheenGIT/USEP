import { AnchorHTMLAttributes, useEffect, useState } from "react";

/**
 * Tiny hash router (no dependency): #/graph (the organization's knowledge graph, the landing page), #/configurations,
 * #/configurations/new[?from=:id], #/configurations/:id, #/configurations/:id/add, #/configurations/:id/processing,
 * #/profile, #/settings, #/logs
 */
export type Route =
  | { name: "configurations" }
  | { name: "new"; from?: string; tab?: string }
  | { name: "configuration"; id: string }
  | { name: "add"; id: string }
  | { name: "processing"; id: string }
  | { name: "knowledge" }
  | { name: "profile" }
  | { name: "settings" }
  | { name: "logs" }
  | { name: "notfound" };

export function parseRoute(hash: string): Route {
  const [pathPart, query = ""] = hash.replace(/^#\/?/, "").split("?");
  const parts = pathPart.split("/").filter(Boolean).map(decodeURIComponent);
  if (parts.length === 2 && parts[0] === "configurations" && parts[1] === "new") {
    const params = new URLSearchParams(query);
    const from = params.get("from") ?? undefined;
    const tab = params.get("tab") ?? undefined;
    return { name: "new", ...(from && { from }), ...(tab && { tab }) };
  }
  if (parts.length === 0 || (parts.length === 1 && parts[0] === "graph")) return { name: "knowledge" };
  if (parts.length === 1 && parts[0] === "configurations") return { name: "configurations" };
  if (parts[0] === "configurations" && parts.length === 2) return { name: "configuration", id: parts[1] };
  if (parts[0] === "configurations" && parts.length === 3 && parts[2] === "add") return { name: "add", id: parts[1] };
  if (parts[0] === "configurations" && parts.length === 3 && parts[2] === "processing") return { name: "processing", id: parts[1] };
  if (parts.length === 1 && parts[0] === "profile") return { name: "profile" };
  if (parts.length === 1 && parts[0] === "settings") return { name: "settings" };
  if (parts.length === 1 && parts[0] === "logs") return { name: "logs" };
  return { name: "notfound" };
}

export const paths = {
  configurations: () => "#/configurations",
  /** The New connector page; `from` pre-fills it from a connection, `tab` opens that connector's tab. */
  newConfiguration: (from?: string, tab?: string) => {
    const params = new URLSearchParams();
    if (from) params.set("from", from);
    if (tab) params.set("tab", tab);
    const query = params.toString();
    return query ? `#/configurations/new?${query}` : "#/configurations/new";
  },
  configuration: (id: string) => `#/configurations/${encodeURIComponent(id)}`,
  addConnectors: (id: string) => `#/configurations/${encodeURIComponent(id)}/add`,
  processing: (id: string) => `#/configurations/${encodeURIComponent(id)}/processing`,
  knowledge: () => "#/graph",
  profile: () => "#/profile",
  settings: () => "#/settings",
  logs: () => "#/logs",
};

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash));
  useEffect(() => {
    const onChange = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}

export const navigate = (to: string) => {
  window.location.hash = to;
};

export function Link({ to, ...rest }: { to: string } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  return <a href={to} {...rest} />;
}
