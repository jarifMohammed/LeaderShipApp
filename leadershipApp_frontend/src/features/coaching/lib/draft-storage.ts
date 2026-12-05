import { indexedDbStorage } from "@/lib/indexed-db-storage";

const DRAFT_STORAGE_PREFIX = "leadercoach.drafts:";

export function getDraftStorageKey(userId?: string | null): string {
  const normalized = userId?.trim() || "anonymous";
  return `${DRAFT_STORAGE_PREFIX}${normalized}`;
}

export function loadPersistedDraftsSync(
  userId?: string | null,
): Record<string, string> {
  if (typeof window === "undefined") return {};
  const key = getDraftStorageKey(userId);
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return {};
    }
    const clean: Record<string, string> = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (typeof v === "string" && v.length > 0) {
        clean[k] = v;
      }
    }
    return clean;
  } catch {
    return {};
  }
}

export async function loadPersistedDraftsAsync(
  userId?: string | null,
): Promise<Record<string, string>> {
  const syncDrafts = loadPersistedDraftsSync(userId);
  if (
    typeof window === "undefined" ||
    typeof indexedDB === "undefined"
  ) {
    return syncDrafts;
  }
  const key = getDraftStorageKey(userId);
  try {
    const raw = await indexedDbStorage.getItem(key);
    if (!raw) return syncDrafts;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return syncDrafts;
    }
    const idbDrafts: Record<string, string> = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (typeof v === "string" && v.length > 0) {
        idbDrafts[k] = v;
      }
    }
    return { ...idbDrafts, ...syncDrafts };
  } catch {
    return syncDrafts;
  }
}

export function savePersistedDrafts(
  userId: string | null | undefined,
  drafts: Record<string, string>,
): void {
  if (typeof window === "undefined") return;
  const key = getDraftStorageKey(userId);
  const nonEmpty: Record<string, string> = {};
  for (const [k, v] of Object.entries(drafts)) {
    if (typeof v === "string" && v.length > 0) {
      nonEmpty[k] = v;
    }
  }
  const serialized = JSON.stringify(nonEmpty);
  try {
    if (Object.keys(nonEmpty).length === 0) {
      window.localStorage.removeItem(key);
    } else {
      window.localStorage.setItem(key, serialized);
    }
  } catch {
    // Ignore storage quota / privacy mode failures
  }

  if (typeof indexedDB !== "undefined") {
    void Promise.resolve(
      Object.keys(nonEmpty).length === 0
        ? indexedDbStorage.removeItem(key)
        : indexedDbStorage.setItem(key, serialized),
    ).catch(() => undefined);
  }
}
