import { api } from "../../shared/api/client";
import { useAsync } from "../../shared/hooks/useAsync";
import { useSession } from "../auth/AuthContext";

/** Whether automatic updates are on, for the "automatic updates are off" banner. `null` while loading or if it
 * could not be checked -- this is a hint for the admin, not a critical read, so a failure here must not block
 * or alarm anything else on the page. */
export function useSchedulerEnabled(): boolean | null {
  const { session, guard } = useSession();
  // Only the administrator may read the schedule; a user gets no banner and no request.
  const { data } = useAsync(
    () => (session.role !== "admin" ? Promise.resolve(null) : guard(api.getSchedulerSettings(session.token)).catch(() => null)),
    [session.token, session.role],
  );
  return data?.enabled ?? null;
}
