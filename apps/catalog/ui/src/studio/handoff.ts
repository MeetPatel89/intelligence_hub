/** SQL carried from a verified query or an imported query to the base query form, across one navigation. */
export type BaseQuerySeed = { sql: string; dialect: string; parameters?: any[]; from?: string; at?: number };

const KEY = "studio.baseQuerySeed";
const MAX_AGE_MS = 10 * 60 * 1000; // an abandoned handoff does not fill a later, unrelated form

export function offerBaseQuery(seed: BaseQuerySeed) {
  try { sessionStorage.setItem(KEY, JSON.stringify({ ...seed, at: Date.now() })); } catch { /* storage unavailable: the form starts empty */ }
}

export function peekBaseQuery(): BaseQuerySeed | null {
  try {
    const seed: BaseQuerySeed | null = JSON.parse(sessionStorage.getItem(KEY) || "null");
    return seed && Date.now() - (seed.at || 0) < MAX_AGE_MS ? seed : null;
  } catch { return null; }
}

export function takeBaseQuery(): BaseQuerySeed | null {
  const seed = peekBaseQuery();
  try { sessionStorage.removeItem(KEY); } catch { /* nothing to clear */ }
  return seed;
}
