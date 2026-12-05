import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { getToken, type JWT } from "next-auth/jwt";

const ROLE_REVALIDATE_TTL_MS = 60_000;

async function revalidateTokenIdentity(
  token: JWT,
): Promise<{ role: string; isActive: boolean; acceptedAgreementVersion?: string | null } | null> {
  if (
    typeof fetch !== "function" ||
    !token.accessToken ||
    typeof token.roleCheckedAt !== "number" ||
    Date.now() - token.roleCheckedAt <= ROLE_REVALIDATE_TTL_MS
  ) {
    return null;
  }

  const baseUrl =
    process.env.INTERNAL_API_URL ||
    process.env.NEXT_PUBLIC_API_URL ||
    "http://127.0.0.1:8000/api/v1";

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 800);
  try {
    const res = await fetch(`${baseUrl}/users/me`, {
      headers: { Authorization: `Bearer ${token.accessToken}` },
      cache: "no-store",
      signal: controller.signal,
    });
    if (res.status === 401 || res.status === 403) {
      return { role: token.role, isActive: false };
    }
    if (!res.ok) return null;
    const data = (await res.json()) as {
      role?: string;
      is_active?: boolean;
      accepted_agreement_version?: string | null;
    };
    return {
      role: data.role || token.role,
      isActive: data.is_active !== false,
      acceptedAgreementVersion: data.accepted_agreement_version,
    };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export async function proxy(request: NextRequest) {
  const token = await getToken({ req: request });
  const { pathname } = request.nextUrl;
  const isProtected =
    pathname === "/" ||
    pathname.startsWith("/coaching") ||
    pathname.startsWith("/dashboard");

  const hasValidSession = Boolean(
    token && token.error !== "RefreshAccessTokenError",
  );

  if (!hasValidSession && isProtected) {
    const callbackUrl = pathname === "/" ? "/coaching/new" : pathname;
    return NextResponse.redirect(
      new URL(
        `/login?callbackUrl=${encodeURIComponent(callbackUrl)}`,
        request.url,
      ),
    );
  }

  let effectiveRole = token?.role;
  let effectiveAgreement = token?.acceptedAgreementVersion;

  if (token && hasValidSession && isProtected) {
    const revalidated = await revalidateTokenIdentity(token);
    if (revalidated) {
      if (!revalidated.isActive) {
        const callbackUrl = pathname === "/" ? "/coaching/new" : pathname;
        return NextResponse.redirect(
          new URL(
            `/login?callbackUrl=${encodeURIComponent(callbackUrl)}`,
            request.url,
          ),
        );
      }
      effectiveRole = revalidated.role;
      if (revalidated.acceptedAgreementVersion !== undefined) {
        effectiveAgreement = revalidated.acceptedAgreementVersion;
      }
    }
  }

  if (token && hasValidSession && !effectiveAgreement && isProtected) {
    return NextResponse.redirect(new URL("/agreement", request.url));
  }

  const isDashboardRole =
    effectiveRole === "admin" || effectiveRole === "manager";

  if (
    token &&
    hasValidSession &&
    pathname.startsWith("/dashboard") &&
    !isDashboardRole
  ) {
    return NextResponse.redirect(new URL("/coaching/new", request.url));
  }

  if (
    token &&
    hasValidSession &&
    pathname.startsWith("/dashboard/manager") &&
    effectiveRole !== "manager"
  ) {
    return NextResponse.redirect(new URL("/dashboard", request.url));
  }

  if (hasValidSession && effectiveAgreement && pathname === "/agreement") {
    return NextResponse.redirect(
      new URL(
        isDashboardRole ? "/dashboard" : "/coaching/new",
        request.url,
      ),
    );
  }

  const response = NextResponse.next();
  if (isProtected) {
    response.headers.set(
      "Cache-Control",
      "private, no-store, max-age=0, must-revalidate",
    );
  }
  return response;
}

export const config = {
  matcher: [
    "/((?!api|_next/static|_next/image|assets|favicon.ico|sitemap.xml|robots.txt).*)",
  ],
};
