import { httpApi } from "./http";
import { Api } from "./types";

/** The one API the UI uses: the backend under /api. */
export const api: Api = httpApi;
