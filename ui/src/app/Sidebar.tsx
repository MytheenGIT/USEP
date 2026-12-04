import { useState } from "react";
import { useAuth } from "../features/auth/AuthContext";
import { useConfigurationList } from "../features/configurations/ConfigurationsContext";
import { BrandLogo, Icon } from "../shared/ui";
import { Link, paths, Route } from "./router";

const MAX_LISTED = 8;
const DOT: Record<string, string> = { ready: "dot-success", processing: "dot-warning", submitted: "dot-info", failed: "dot-danger" };

interface Props {
  route: Route;
  collapsed: boolean;
  onToggleCollapsed: () => void;
}

/**
 * Collapsible left panel. Collapsed it is a 64px rail of icons; tapping a group's icon opens the panel on it.
 * Items: the Knowledge graph (the landing page), Connectors (each saved one), Logs, Settings. At the bottom is
 * the signed-in admin with a link to the profile and a way to sign out.
 */
export function Sidebar({ route, collapsed, onToggleCollapsed }: Props) {
  const { items } = useConfigurationList();
  const { session, signOut } = useAuth();
  const [configsOpen, setConfigsOpen] = useState(true);
  const activeId = route.name === "configuration" || route.name === "processing" ? route.id : undefined;
  const inConfigs = route.name === "configurations" || route.name === "new" || route.name === "configuration" || route.name === "processing";
  const username = session?.username ?? "";

  const toggleConfigs = () => {
    if (collapsed) { onToggleCollapsed(); setConfigsOpen(true); }
    else setConfigsOpen((o) => !o);
  };

  return (
    <aside className="sidebar" aria-label="Sidebar">
      <div className="sidebar-top">
        <div className="sidebar-brand">
          <span className="rail-logo"><BrandLogo brand="ust" size={34} /></span>
          <span className="side-label brand-row"><BrandLogo brand="ust" size={30} /><span className="product-wrap"><span className="product">Universal Semantic Engineering Platform</span></span></span>
        </div>
        <button className="icon-btn side-collapse" onClick={onToggleCollapsed} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} aria-expanded={!collapsed}>
          <Icon name={collapsed ? "chevronRight" : "chevronLeft"} />
        </button>
      </div>

      <nav aria-label="Main" className="side-nav">
        <Link to={paths.knowledge()} className={route.name === "knowledge" ? "nav-item active" : "nav-item"} title="Knowledge graph">
          <Icon name="graph" />
          <span className="side-label nav-text">Knowledge graph</span>
        </Link>

        <button className={inConfigs ? "nav-item active" : "nav-item"} onClick={toggleConfigs} aria-expanded={!collapsed && configsOpen} aria-controls="side-configs" title="Connectors">
          <Icon name="layers" />
          <span className="side-label nav-text">Connectors</span>
          <span className="side-label"><Icon name={configsOpen ? "chevronDown" : "chevronRight"} size={16} /></span>
        </button>
        {!collapsed && configsOpen && (
          <ul id="side-configs" className="sub-list">
            <li>
              <Link to={paths.newConfiguration()} className={route.name === "new" ? "sub-item active" : "sub-item"}>
                <Icon name="plus" size={15} /> New connector
              </Link>
            </li>
            {items === null && <li className="sub-note muted small">Loading…</li>}
            {items?.length === 0 && <li className="sub-note muted small">None yet</li>}
            {items?.slice(0, MAX_LISTED).map((c) => (
              <li key={c.id}>
                <Link to={c.status === "ready" || c.status === "failed" ? paths.configuration(c.id) : paths.processing(c.id)} className={c.id === activeId ? "sub-item active" : "sub-item"} title={`${c.name} (${c.status})`}>
                  <span className={`dot ${DOT[c.status] ?? ""}`} aria-hidden="true" />
                  <span className="sub-name">{c.name}</span>
                  <span className="sr-only"> ({c.status})</span>
                </Link>
              </li>
            ))}
            {items && items.length > MAX_LISTED && <li><Link to={paths.configurations()} className="sub-item muted">View all {items.length}</Link></li>}
          </ul>
        )}

        <Link to={paths.logs()} className={route.name === "logs" ? "nav-item active" : "nav-item"} title="Logs">
          <Icon name="layers" />
          <span className="side-label nav-text">Logs</span>
        </Link>

        <Link to={paths.settings()} className={route.name === "settings" ? "nav-item active" : "nav-item"} title="Settings">
          <Icon name="settings" />
          <span className="side-label nav-text">Settings</span>
        </Link>
      </nav>

      <div className="sidebar-profile">
        <Link to={paths.profile()} className={route.name === "profile" ? "profile-link active" : "profile-link"} title="Profile">
          <BrandLogo brand="kf" size={34} />
          <span className="side-label profile-text">
            <span className="profile-name">{username}</span>
            <span className="muted small">{session?.role === "admin" ? "Administrator" : "User"}</span>
          </span>
        </Link>
        <button className="icon-btn" onClick={() => void signOut()} aria-label="Sign out" title="Sign out"><Icon name="logout" /></button>
      </div>
    </aside>
  );
}
