// src/features/auth/api/refresh-token.api.ts
type RefreshResponse = {
  access_token: string;
  refresh_token: string;
  access_token_expires_in: number;
};

const RECENT_ROTATION_TTL_MS = 5_000;
const inFlightRefreshes = new Map<string, Promise<RefreshResponse>>();
const recentRotations = new Map<
  string,
  { result: RefreshResponse; expiresAt: number }
>();

export function clearRefreshTokenCacheForTests(): void {
  inFlightRefreshes.clear();
  recentRotations.clear();
}

export async function refreshAccessToken(
  refreshToken: string,
): Promise<RefreshResponse> {
  const now = Date.now();
  const cached = recentRotations.get(refreshToken);
  if (cached && cached.expiresAt > now) {
    return cached.result;
  }
  if (cached) {
    recentRotations.delete(refreshToken);
  }

  const existing = inFlightRefreshes.get(refreshToken);
  if (existing) {
    return existing;
  }

  const promise = (async (): Promise<RefreshResponse> => {
    const baseUrl =
      process.env.INTERNAL_API_URL ||
      process.env.NEXT_PUBLIC_API_URL ||
      "/api/v1";
    const response = await fetch(`${baseUrl}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
      cache: "no-store",
    });

    if (!response.ok) {
      throw new Error("Unable to refresh session");
    }

    const result = (await response.json()) as RefreshResponse;
    // Bounded short-lived rotation cache prevents concurrent NextAuth callbacks
    // holding a slightly-stale cookie from replaying an already-rotated token.
    recentRotations.set(refreshToken, {
      result,
      expiresAt: Date.now() + RECENT_ROTATION_TTL_MS,
    });
    if (recentRotations.size > 50) {
      const oldestKey = recentRotations.keys().next().value;
      if (oldestKey) recentRotations.delete(oldestKey);
    }
    return result;
  })().finally(() => {
    inFlightRefreshes.delete(refreshToken);
  });

  inFlightRefreshes.set(refreshToken, promise);
  return promise;
}
