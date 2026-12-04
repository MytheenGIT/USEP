import { lazy, Suspense } from "react";
import { AuthProvider, useAuth } from "../features/auth/AuthContext";
import { LoginPage } from "../features/auth/LoginPage";
import { ProfilePage } from "../features/auth/ProfilePage";
import { SettingsPage } from "../features/settings/SettingsPage";
import { ActivityPage } from "../features/activity/ActivityPage";
import { AgentPage } from "../features/agent/AgentPage";
import { ProcessingPage } from "../features/configurations/ProcessingPage";
import { ConfigDetailPage } from "../features/configurations/ConfigDetailPage";
import { ConfigurationsProvider } from "../features/configurations/ConfigurationsContext";
import { AddConnectorPage, NewConfigurationPage } from "../features/configurations/NewConfigurationPage";
import { ConfigurationsPage } from "../features/configurations/ConfigurationsPage";
import { EmptyState, Spinner, ToastProvider } from "../shared/ui";
import { AppShell } from "./AppShell";
import { Link, paths, useRoute } from "./router";
import { useTheme } from "./theme";

// The graph page pulls in Cytoscape, the largest dependency, so it loads only when opened.
const GraphPage = lazy(() => import("../features/graph/GraphPage").then((m) => ({ default: m.GraphPage })));

function Routes() {
  const { session } = useAuth();
  const route = useRoute();
  const { theme, setTheme } = useTheme();
  if (!session) return <LoginPage />;
  // Activity and Settings are for the administrator; a user who opens the address gets this instead.
  const adminOnly = route.name === "activity" || route.name === "settings";
  const forbidden = adminOnly && session.role !== "admin";
  return (
    <>
    <ConfigurationsProvider>
    <AppShell route={route} theme={theme} onSetTheme={setTheme}>
      {route.name === "configurations" && <ConfigurationsPage />}
      {route.name === "new" && <NewConfigurationPage key={route.from ?? "blank"} templateId={route.from} />}
      {route.name === "configuration" && <ConfigDetailPage key={route.id} id={route.id} />}
      {route.name === "add" && <AddConnectorPage key={route.id} id={route.id} />}
      {route.name === "processing" && <ProcessingPage key={route.id} id={route.id} />}
      {route.name === "agent" && <AgentPage key={route.id ?? "latest"} id={route.id} />}
      {route.name === "profile" && <ProfilePage theme={theme} onTheme={setTheme} />}
      {forbidden && <EmptyState title="Only an administrator can open this page" action={<Link to={paths.configurations()}>Go to connectors</Link>} />}
      {!forbidden && route.name === "settings" && <SettingsPage />}
      {!forbidden && route.name === "activity" && <ActivityPage />}
      {route.name === "graph" && (
        <Suspense fallback={<Spinner label="Loading graph view" />}>
          <GraphPage key={route.id} id={route.id} themeKey={theme} />
        </Suspense>
      )}
      {route.name === "notfound" && (
        <EmptyState title="Page not found" action={<Link to={paths.configurations()}>Go to configurations</Link>} />
      )}
    </AppShell>
    </ConfigurationsProvider>
    </>
  );
}

export function App() {
  return (
    <ToastProvider>
      <AuthProvider>
        <Routes />
      </AuthProvider>
    </ToastProvider>
  );
}
