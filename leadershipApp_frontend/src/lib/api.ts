import axios, { type InternalAxiosRequestConfig } from "axios";
import type { Session } from "next-auth";
import { getSession } from "next-auth/react";

import { notifySessionExpired } from "@/features/auth/lib/session-expiry";

const API_URL = process.env.NEXT_PUBLIC_API_URL;

export const api = axios.create({
  baseURL: API_URL,
  withCredentials: true,
});

type RetryableRequestConfig = InternalAxiosRequestConfig & {
  _retry?: boolean;
};

let inFlightSessionLookup: Promise<Session | null> | null = null;
let sessionExpiryNotified = false;

async function getSharedSession(): Promise<Session | null> {
  if (inFlightSessionLookup) {
    return inFlightSessionLookup;
  }
  inFlightSessionLookup = getSession().finally(() => {
    inFlightSessionLookup = null;
  });
  return inFlightSessionLookup;
}

function extractBearerToken(headerValue: unknown): string | null {
  if (typeof headerValue !== "string") return null;
  const match = headerValue.match(/^Bearer\s+(.+)$/i);
  return match ? match[1] : null;
}

function triggerSessionExpiredOnce(): void {
  if (!sessionExpiryNotified) {
    sessionExpiryNotified = true;
    notifySessionExpired();
    setTimeout(() => {
      sessionExpiryNotified = false;
    }, 2_000);
  }
}

// Request interceptor to add the access token to headers
api.interceptors.request.use(
  async (config) => {
    const session = await getSharedSession();
    if (session?.accessToken) {
      config.headers.Authorization = `Bearer ${session.accessToken}`;
    }
    return config;
  },
  (error) => Promise.reject(error),
);

// Response interceptor to handle 401 errors with shared refresh coalescing
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config as RetryableRequestConfig | undefined;

    if (
      error.response?.status === 401 &&
      originalRequest &&
      !originalRequest._retry
    ) {
      originalRequest._retry = true;
      const failedToken = extractBearerToken(
        originalRequest.headers?.Authorization,
      );

      const session = await getSharedSession();

      // Reject immediately without replaying if refresh failed or token didn't change
      if (
        !session?.accessToken ||
        session?.error === "RefreshAccessTokenError" ||
        (failedToken && session.accessToken === failedToken)
      ) {
        triggerSessionExpiredOnce();
        return Promise.reject(error);
      }

      originalRequest.headers.Authorization = `Bearer ${session.accessToken}`;
      return api(originalRequest);
    }

    if (error.response?.status === 401) {
      triggerSessionExpiredOnce();
    }

    return Promise.reject(error);
  },
);
