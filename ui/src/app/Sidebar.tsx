import { useAuth } from "../features/auth/AuthContext";
import { BrandLogo, Icon } from "../shared/ui";
import { Link, paths, Route } from "./router";

interface Props {
  route: Route;
  collapsed: boolean;
  onToggleCollapsed: () => void;
}

/**
 * Collapsible left panel. Collapsed it is a 64px rail of icons.
 * Items: Knowledge graph (the landing page), Connectors (opens the New connector page), Logs, Settings. At the bottom is
 * the signed-in account with a link to the profile and a way to sign out.
 */
export function Sidebar({ route, collapsed, onToggleCollapsed }: Props) {
  const { session, signOut } = useAuth();
  const username = session?.username ?? "";
  const onConnectors = route.name === "configurations" || route.name === "new" || route.name === "configuration" || route.name === "add" || route.name === "processing";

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

        <Link to={paths.newConfiguration()} className={onConnectors ? "nav-item active" : "nav-item"} title="Connectors">
          <Icon name="layers" />
          <span className="side-label nav-text">Connectors</span>
        </Link>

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
