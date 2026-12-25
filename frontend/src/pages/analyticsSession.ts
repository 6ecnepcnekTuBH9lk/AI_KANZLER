import type { Snapshot } from "./MarketplaceAnalyticsPage";

// All current users of this SPA share one access scope. Keep data in this tab only.
const entries = new Map<string, Snapshot>();
let publication: string | undefined;

export function clearAnalyticsSession() {
  entries.clear();
  publication = undefined;
}

export function acceptPublication(data: Snapshot, verified = false) {
  const next = data.publication?.published_at ?? "";
  if (next === publication || (!verified && publication && next < publication)) return false;
  const changed = publication !== undefined;
  entries.clear();
  publication = next;
  return changed;
}

export function updateAttempt(data: Snapshot) {
  if (!data.update_attempt || data.publication?.published_at !== publication) return;
  for (const [key, value] of entries) {
    entries.set(key, { ...value, update_attempt: data.update_attempt, source_labels: data.source_labels });
  }
}

export function cachedView(key: string) {
  const hit = entries.get(key);
  if (hit) {
    entries.delete(key);
    entries.set(key, hit);
  }
  return hit;
}

export function rememberView(key: string, data: Snapshot) {
  if (!data.publication || data.publication.published_at !== publication) return false;
  entries.set(key, data);
  if (entries.size > 16) entries.delete(entries.keys().next().value!);
  return true;
}

export function currentPublication() {
  return publication;
}
