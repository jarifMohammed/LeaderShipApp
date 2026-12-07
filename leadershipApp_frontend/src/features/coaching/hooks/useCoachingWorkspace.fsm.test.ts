import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement, type PropsWithChildren } from "react";

import { streamChat } from "../api/chat.api";
import {
  submissionReducer,
  useCoachingWorkspace,
} from "./useCoachingWorkspace";

const push = jest.fn();
const replace = jest.fn();
let mockActiveConversationId: string | undefined = "conversation-1";

jest.mock("next/navigation", () => ({
  useParams: () => ({ conversationId: mockActiveConversationId }),
  useRouter: () => ({ push, replace }),
}));

jest.mock("next-auth/react", () => ({
  useSession: () => ({
    data: { user: { id: "42", name: "Test Leader", email: "leader@example.com" } },
    status: "authenticated",
  }),
}));

jest.mock("../api/chat.api", () => ({
  getConversationMessages: jest.fn().mockResolvedValue([]),
  streamChat: jest.fn(),
}));

jest.mock("./useChat", () => ({
  chatKeys: {
    conversations: ["chat", "conversations"],
    messages: (conversationId: string) => [
      "chat",
      "conversations",
      conversationId,
      "messages",
    ],
  },
  useConversationMessages: () => ({
    data: [],
    isError: false,
    isLoading: false,
  }),
  useConversations: () => ({ data: [], isError: false, isLoading: false }),
  useDeleteConversation: () => ({ isPending: false, mutateAsync: jest.fn() }),
}));

const mockedStreamChat = jest.mocked(streamChat);

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: PropsWithChildren) {
    return createElement(QueryClientProvider, { client: queryClient }, children);
  };
}

describe("Frontend Slice 2: Chat SSE FSM & Multi-Session Draft Persistence", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    window.localStorage.clear();
    mockActiveConversationId = "conversation-1";
    Object.assign(global, {
      cancelAnimationFrame: jest.fn(),
      requestAnimationFrame: (cb: FrameRequestCallback) => {
        cb(0);
        return 1;
      },
    });
  });

  it("enforces legal transitions in submissionReducer and rejects impossible ones", () => {
    expect(typeof submissionReducer).toBe("function");
    const idle = { status: "idle" as const };
    // Cannot move directly from idle to stage change
    expect(
      submissionReducer(idle, {
        type: "STAGE_CHANGE",
        conversationId: "c1",
        draftSnapshot: "hi",
        stage: "generating_response",
      }),
    ).toEqual(idle);

    const sending = submissionReducer(idle, {
      type: "START_SEND",
      draftSnapshot: "hi",
    });
    expect(sending.status).toBe("sending");

    // Cannot start a second concurrent send while sending
    expect(
      submissionReducer(sending, { type: "START_SEND", draftSnapshot: "two" }),
    ).toEqual(sending);
  });

  it("aborts in-flight SSE stream and prevents token bleed when active conversation changes", async () => {
    let capturedSignal: AbortSignal | undefined;
    let triggerToken!: (token: string) => void;
    let rejectStream!: (err: unknown) => void;

    mockedStreamChat.mockImplementation(async (_input, handlers, signal) => {
      capturedSignal = signal;
      handlers.onAccepted?.();
      triggerToken = handlers.onToken;
      await new Promise<void>((_resolve, reject) => {
        rejectStream = reject;
        signal?.addEventListener("abort", () =>
          reject(new DOMException("Aborted", "AbortError")),
        );
      });
    });

    const { result, rerender } = renderHook(() => useCoachingWorkspace(), {
      wrapper: createWrapper(),
    });

    act(() => {
      result.current.setDraft("Question for conv 1");
    });

    let sendPromise!: Promise<boolean>;
    act(() => {
      sendPromise = result.current.sendMessage();
    });

    await waitFor(() => expect(capturedSignal).toBeDefined());
    expect(result.current.isStreaming).toBe(true);

    // Navigate to conversation-2 while streaming in conversation-1
    mockActiveConversationId = "conversation-2";
    rerender();

    expect(capturedSignal?.aborted).toBe(true);
    expect(result.current.isStreaming).toBe(false);
    expect(result.current.messages).toEqual([]);

    // Late token arrival from old stream must NOT bleed into conversation-2
    act(() => {
      triggerToken?.("stale-token-from-conv-1");
    });
    await act(async () => {
      rejectStream?.(new DOMException("Aborted", "AbortError"));
      await sendPromise;
    });

    expect(result.current.messages).toEqual([]);
  });

  it("persists multi-session drafts across hook unmount and remount", () => {
    const wrapper = createWrapper();
    const first = renderHook(() => useCoachingWorkspace(), { wrapper });

    act(() => {
      first.result.current.setDraft("Draft for conv 1");
    });
    mockActiveConversationId = undefined;
    first.rerender();
    act(() => {
      first.result.current.setDraft("Draft for new session");
    });

    first.unmount();

    // Remount fresh hook (simulating page reload)
    mockActiveConversationId = "conversation-1";
    const second = renderHook(() => useCoachingWorkspace(), { wrapper });
    expect(second.result.current.draft).toBe("Draft for conv 1");

    mockActiveConversationId = undefined;
    second.rerender();
    expect(second.result.current.draft).toBe("Draft for new session");
  });

  it("derives streamError cleanly from SubmissionState failure variants and clears it on RESET", async () => {
    mockedStreamChat.mockRejectedValueOnce(new Error("Network error"));

    const { result } = renderHook(() => useCoachingWorkspace(), {
      wrapper: createWrapper(),
    });

    act(() => {
      result.current.setDraft("Help me prepare");
    });

    await act(async () => {
      await result.current.sendMessage();
    });

    expect(result.current.submissionState.status).toBe("failed-before-response");
    expect(result.current.streamError).toBe("Network error");

    act(() => {
      result.current.createNewSession();
    });

    expect(result.current.submissionState).toEqual({ status: "idle" });
    expect(result.current.streamError).toBeNull();
  });
});
