import type { NextRequest } from "next/server";
import { getToken, type JWT } from "next-auth/jwt";
import { getSession } from "next-auth/react";

import {
  clearRefreshTokenCacheForTests,
  refreshAccessToken,
} from "@/features/auth/api/refresh-token.api";
import { notifySessionExpired } from "@/features/auth/lib/session-expiry";
import { CURRENT_AGREEMENT_VERSION } from "@/features/terms/agreement";
import { proxy } from "@/proxy";

jest.mock("next-auth/jwt", () => ({ getToken: jest.fn() }));
jest.mock("next-auth/react", () => ({
  getSession: jest.fn(),
  useSession: jest.fn(),
}));
jest.mock("@/features/auth/lib/session-expiry", () => ({
  notifySessionExpired: jest.fn(),
}));
jest.mock("next/server", () => ({
  NextResponse: {
    redirect: (url: URL) => ({
      headers: new Headers({ location: url.toString() }),
    }),
    next: () => ({ headers: new Headers({ "x-middleware-next": "1" }) }),
  },
}));

describe("Frontend Slice 1: Auth Refresh, Axios 401 Guard, Proxy & Agreement FSMs", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    clearRefreshTokenCacheForTests();
  });

  it("coalesces concurrent refreshAccessToken calls for the same refresh token into one backend request", async () => {
    let resolveFetch!: (value: Response) => void;
    const fetchMock = jest.fn(
      () =>
        new Promise<Response>((resolve) => {
          resolveFetch = resolve;
        }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;

    const p1 = refreshAccessToken("rt-1");
    const p2 = refreshAccessToken("rt-1");
    const p3 = refreshAccessToken("rt-1");

    expect(fetchMock).toHaveBeenCalledTimes(1);

    resolveFetch({
      ok: true,
      json: async () => ({
        access_token: "at-2",
        refresh_token: "rt-2",
        access_token_expires_in: 3600,
      }),
    } as Response);

    const [r1, r2, r3] = await Promise.all([p1, p2, p3]);
    expect(r1.access_token).toBe("at-2");
    expect(r2.refresh_token).toBe("rt-2");
    expect(r3.refresh_token).toBe("rt-2");

    // Subsequent call within rotation grace window with rt-1 does not replay rotated token
    const r4 = await refreshAccessToken("rt-1");
    expect(r4.access_token).toBe("at-2");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("rejects RefreshAccessTokenError tokens in proxy and redirects demoted roles on stale roleCheckedAt", async () => {
    const req = {
      nextUrl: new URL("https://lab.v2a.com/dashboard"),
      url: "https://lab.v2a.com/dashboard",
    } as unknown as NextRequest;

    jest.mocked(getToken).mockResolvedValue({
      id: "7",
      role: "admin",
      acceptedAgreementVersion: CURRENT_AGREEMENT_VERSION,
      error: "RefreshAccessTokenError",
    } as unknown as JWT);

    const errResp = await proxy(req);
    expect(errResp.headers.get("location")).toContain("/login?callbackUrl=");

    // Stale roleCheckedAt triggers backend role revalidation and redirects demoted user
    jest.mocked(getToken).mockResolvedValue({
      id: "7",
      role: "admin",
      accessToken: "valid-jwt",
      acceptedAgreementVersion: CURRENT_AGREEMENT_VERSION,
      roleCheckedAt: Date.now() - 120_000,
    } as unknown as JWT);

    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ role: "user", is_active: true }),
    }) as unknown as typeof fetch;

    const demotedResp = await proxy(req);
    expect(demotedResp.headers.get("location")).toBe(
      "https://lab.v2a.com/coaching/new",
    );
  });

  it("does not replay 401 requests when getSession returns the same stale access token", async () => {
    const { api } = await import("@/lib/api");
    const adapter = jest.fn(async () => ({
      data: null,
      status: 401,
      statusText: "Unauthorized",
      headers: {},
      config: {},
    }));
    // Force axios adapter rejection with 401
    api.defaults.adapter = jest.fn(async (config) => {
      throw {
        response: { status: 401 },
        config,
        isAxiosError: true,
      };
    });

    jest.mocked(getSession).mockResolvedValue({
      accessToken: "stale-token",
      refreshToken: "rt-1",
      acceptedAgreementVersion: CURRENT_AGREEMENT_VERSION,
      expires: "2099-01-01",
      user: {
        id: "7",
        role: "user",
        name: "User",
        email: "u@example.com",
        image: "",
      },
    });

    await expect(api.get("/users/me")).rejects.toBeDefined();
    // Should only call adapter once (request interceptor got stale-token; 401 saw same token -> no useless replay)
    expect(api.defaults.adapter).toHaveBeenCalledTimes(1);
    expect(notifySessionExpired).toHaveBeenCalled();
    expect(adapter).not.toHaveBeenCalled();
  });
});
