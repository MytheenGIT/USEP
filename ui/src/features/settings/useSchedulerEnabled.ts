import { api } from "../../shared/api/client";
import { useAsync } from "../../shared/hooks/useAsync";
import { useSession } from "../auth/AuthContext";

/** Whether automatic updates are on, for the "automatic updates are off" banner. `null` while loading or if it
 * could not be checked -- this is a hint for the admin, not a critical read, so a failure here must not block
 * or alarm anything else on the page. */
export function useSchedulerEnabled(): boolean | null {
  const { session, guard } = useSession();
  const { data } = useAsync(() => guard(api.getSchedulerSettings(session.token)).catch(() => null), [session.token]);
  return data?.enabled ?? null;
}
