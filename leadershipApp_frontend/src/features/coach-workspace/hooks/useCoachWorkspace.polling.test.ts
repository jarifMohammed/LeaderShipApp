import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement, type PropsWithChildren } from "react";

import { getCoachSessions } from "../api/coach-workspace.api";
import {
  computeSessionPollingInterval,
  MAX_SESSION_POLL_MS,
  useCoachSessions,
} from "./useCoachWorkspace";
import type { CoachSession } from "../types";

jest.mock("../api/coach-workspace.api", () => ({
  getClientConversations: jest.fn(),
  getClientDossier: jest.fn(),
  getCoachSessions: jest.fn(),
  getConversationMessages: jest.fn(),
  createClientGoal: jest.fn(),
  updateClientDossier: jest.fn(),
  updateClientGoal: jest.fn(),
  uploadCoachSession: jest.fn(),
}));

const makeSession = (
  status: CoachSession["processing_status"],
): CoachSession => ({
  id: "sess-1",
  user_id: 7,
  title: "Coaching Call",
  file_type: "audio",
  extracted_facts: {},
  processing_status: status,
  created_at: new Date().toISOString(),
});

describe("Frontend Slice 4: Coach Session Bounded Polling", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("polls every 3s while active within budget, stops on terminal states, and stops when timed out", () => {
    expect(typeof computeSessionPollingInterval).toBe("function");

    const start = 1_000_000;
    // Active session within polling budget -> 3000ms
    expect(
      computeSessionPollingInterval([makeSession("transcribing")], start, start + 10_000),
    ).toBe(3_000);

    // Terminal session -> false
    expect(
      computeSessionPollingInterval([makeSession("completed")], start, start + 10_000),
    ).toBe(false);

    // Active session past MAX_SESSION_POLL_MS -> stops polling (false)
    expect(
      computeSessionPollingInterval(
        [makeSession("transcribing")],
        start,
        start + MAX_SESSION_POLL_MS + 1,
      ),
    ).toBe(false);
  });

  it("transitions isPollingTimedOut via effect timeout without mutating state in refetchInterval", async () => {
    jest.useFakeTimers();
    jest.mocked(getCoachSessions).mockResolvedValue([makeSession("transcribing")]);

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const wrapper = ({ children }: PropsWithChildren) =>
      createElement(QueryClientProvider, { client: queryClient }, children);

    const { result } = renderHook(() => useCoachSessions(7), { wrapper });

    await waitFor(() => {
      expect(result.current.data?.[0]?.processing_status).toBe("transcribing");
    });
    expect(result.current.isPollingTimedOut).toBe(false);

    act(() => {
      jest.advanceTimersByTime(MAX_SESSION_POLL_MS + 50);
    });

    expect(result.current.isPollingTimedOut).toBe(true);
  });
});
