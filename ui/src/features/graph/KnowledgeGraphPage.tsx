import { navigate, paths } from "../../app/router";
import { api } from "../../shared/api/client";
import { useAsync } from "../../shared/hooks/useAsync";
import { Button, Card, EmptyState, ErrorMessage, Spinner } from "../../shared/ui";
import { useSession } from "../auth/AuthContext";

/** The organization's knowledge graph, the landing page after sign-in. Nothing in this service builds a graph any more;
 * the page asks for connectors to be configured until a stored graph exists in the database. */
export function KnowledgeGraphPage() {
  const { session, guard } = useSession();
  const ref = useAsync(() => guard(api.getTenantGraph(session.token)), [session.token]);

  if (ref.loading && !ref.data) return <Spinner label="Loading knowledge graph" />;
  if (ref.error) return <ErrorMessage onRetry={ref.reload}>{ref.error.message}</ErrorMessage>;
  if (!ref.data) {
    return (
      <EmptyState title="No knowledge graph yet" action={<Button variant="primary" onClick={() => navigate(paths.newConfiguration())}>Configure connectors</Button>}>
        Configure connectors to build your own knowledge graph.
      </EmptyState>
    );
  }
  return <Card>A knowledge graph is stored for this organization. The graph view is not built yet.</Card>;
}
