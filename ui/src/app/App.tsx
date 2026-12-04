import { AuthProvider, useAuth } from "../features/auth/AuthContext";
import { LoginPage } from "../features/auth/LoginPage";
import { ProfilePage } from "../features/auth/ProfilePage";
import { SettingsPage } from "../features/settings/SettingsPage";
import { ActivityPage } from "../features/activity/ActivityPage";
import { ProcessingPage } from "../features/configurations/ProcessingPage";
import { ConfigDetailPage } from "../features/configurations/ConfigDetailPage";
import { ConfigurationsProvider } from "../features/configurations/ConfigurationsContext";
import { AddConnectorPage, NewConfigurationPage } from "../features/configurations/NewConfigurationPage";
import { ConfigurationsPage } from "../features/configurations/ConfigurationsPage";
import { KnowledgeGraphPage } from "../features/graph/KnowledgeGraphPage";
import { EmptyState, ToastProvider } from "../shared/ui";
import { AppShell } from "./AppShell";
import { Link, paths, useRoute } from "./router";
import { useTheme } from "./theme";


function Routes() {
  const { session } = useAuth();
  const route = useRoute();
  const { theme, setTheme } = useTheme();
  if (!session) return <LoginPage />;
  return (
    <>
    <ConfigurationsProvider>
    <AppShell route={route} theme={theme} onSetTheme={setTheme}>
      {route.name === "configurations" && <ConfigurationsPage />}
      {route.name === "new" && <NewConfigurationPage key={route.from ?? "blank"} templateId={route.from} />}
      {route.name === "configuration" && <ConfigDetailPage key={route.id} id={route.id} />}
      {route.name === "add" && <AddConnectorPage key={route.id} id={route.id} />}
      {route.name === "processing" && <ProcessingPage key={route.id} id={route.id} />}
      {route.name === "profile" && <ProfilePage theme={theme} onTheme={setTheme} />}
      {route.name === "settings" && <SettingsPage />}
      {route.name === "logs" && <ActivityPage />}
      {route.name === "knowledge" && <KnowledgeGraphPage />}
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
