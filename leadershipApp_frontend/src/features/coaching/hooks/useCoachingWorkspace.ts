"use client";

import {
  useDeferredValue,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from "react";
import { useParams, useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import { useQueryClient } from "@tanstack/react-query";

import { getConversationMessages, streamChat } from "../api/chat.api";
import {
  loadPersistedDraftsAsync,
  loadPersistedDraftsSync,
  savePersistedDrafts,
} from "../lib/draft-storage";
import type {
  CoachingMessage,
  CoachingStreamStage,
  SubmissionState,
} from "../types";
import {
  chatKeys,
  useConversationMessages,
  useConversations,
  useDeleteConversation,
} from "./useChat";

const NEW_SESSION_KEY = "new";

type OptimisticCoachingMessage = CoachingMessage & {
  persistedId?: string;
};

type StreamCompletion = {
  assistantMessageId: string;
  conversationId: string;
  userMessageId: string;
};

export type SubmissionAction =
  | { type: "START_SEND"; draftSnapshot: string }
  | {
      type: "ACCEPTED";
      conversationId?: string;
      draftSnapshot: string;
    }
  | {
      type: "STAGE_CHANGE";
      conversationId?: string;
      draftSnapshot: string;
      stage: CoachingStreamStage;
    }
  | { type: "COMPLETE" }
  | {
      type: "FAIL_UNKNOWN";
      conversationId?: string;
      draftSnapshot: string;
      errorMessage?: string;
    }
  | { type: "FAIL_BEFORE_RESPONSE"; draftSnapshot: string; errorMessage?: string }
  | { type: "RESET" };

export function submissionReducer(
  state: SubmissionState,
  action: SubmissionAction,
): SubmissionState {
  switch (action.type) {
    case "START_SEND":
      if (state.status === "sending" || state.status === "streaming") {
        return state;
      }
      return { status: "sending", draftSnapshot: action.draftSnapshot };

    case "ACCEPTED":
      if (state.status !== "sending") {
        return state;
      }
      return {
        status: "streaming",
        conversationId: action.conversationId,
        draftSnapshot: action.draftSnapshot,
        stage: "accepted",
      };

    case "STAGE_CHANGE":
      if (state.status !== "sending" && state.status !== "streaming") {
        return state;
      }
      return {
        status: "streaming",
        conversationId: action.conversationId,
        draftSnapshot: action.draftSnapshot,
        stage: action.stage,
      };

    case "COMPLETE":
      if (state.status !== "sending" && state.status !== "streaming") {
        return state;
      }
      return { status: "completed" };

    case "FAIL_UNKNOWN":
      if (state.status !== "sending" && state.status !== "streaming") {
        return state;
      }
      return {
        status: "outcome-unknown",
        conversationId: action.conversationId,
        draftSnapshot: action.draftSnapshot,
        errorMessage: action.errorMessage,
      };

    case "FAIL_BEFORE_RESPONSE":
      if (
        state.status !== "sending" &&
        state.status !== "streaming" &&
        state.status !== "outcome-unknown"
      ) {
        return state;
      }
      return {
        status: "failed-before-response",
        draftSnapshot: action.draftSnapshot,
        errorMessage: action.errorMessage,
      };

    case "RESET":
      return { status: "idle" };

    default:
      return state;
  }
}

function createTemporaryId(prefix: string) {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function getErrorMessage(error: unknown) {
  return error instanceof Error
    ? error.message
    : "Jess couldn’t respond just now.";
}

export function getStreamFailureRecovery({
  error,
  hasReceivedToken,
  isAborted,
}: {
  error: unknown;
  hasReceivedToken: boolean;
  isAborted: boolean;
}) {
  if (hasReceivedToken || isAborted) {
    return {
      errorMessage:
        "The response was interrupted. Refresh this session to check whether it was saved.",
      preservePartialResponse: true,
    };
  }

  return {
    errorMessage: getErrorMessage(error),
    preservePartialResponse: false,
  };
}

function getGreetingName(name: string | null | undefined) {
  const trimmedName = name?.trim();
  return trimmedName ? trimmedName.split(/\s+/u)[0] : null;
}

function toCoachingMessage(
  message: OptimisticCoachingMessage,
): CoachingMessage {
  const { persistedId, ...coachingMessage } = message;
  void persistedId;
  return coachingMessage;
}

function mergeMessages(
  persistedMessages: CoachingMessage[],
  optimisticMessages: OptimisticCoachingMessage[],
): CoachingMessage[] {
  const persistedIds = new Set(persistedMessages.map((message) => message.id));

  return [
    ...persistedMessages,
    ...optimisticMessages
      .filter(
        (message) =>
          !message.persistedId || !persistedIds.has(message.persistedId),
      )
      .map(toCoachingMessage),
  ];
}

function mergePersistedMessages(
  cachedMessages: CoachingMessage[] | undefined,
  completedMessages: CoachingMessage[],
) {
  const messagesById = new Map(
    (cachedMessages ?? []).map((message) => [message.id, message]),
  );

  for (const message of completedMessages) {
    messagesById.set(message.id, message);
  }

  return [...messagesById.values()];
}

export function useCoachingWorkspace() {
  const router = useRouter();
  const params = useParams<{ conversationId?: string | string[] }>();
  const queryClient = useQueryClient();
  const { data: session, status: sessionStatus } = useSession();
  const userScopeId =
    sessionStatus === "authenticated"
      ? session.user.id || session.user.email || session.user.name
      : "anonymous";

  const conversationsQuery = useConversations();
  const activeConversationId =
    typeof params.conversationId === "string" ? params.conversationId : null;
  const messagesQuery = useConversationMessages(activeConversationId);
  const deleteConversation = useDeleteConversation();

  const [drafts, setDrafts] = useState<Record<string, string>>(() =>
    loadPersistedDraftsSync(userScopeId),
  );
  const [isSearchOpen, setIsSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [optimisticMessages, setOptimisticMessages] = useState<
    OptimisticCoachingMessage[]
  >([]);
  const [submissionState, dispatchSubmission] = useReducer(submissionReducer, {
    status: "idle",
  });
  const streamController = useRef<AbortController | null>(null);
  const activeStreamOwnerKey = useRef<string | null>(null);
  const pendingResponseTokens = useRef("");
  const responseFrame = useRef<number | null>(null);
  const isMountedRef = useRef(true);
  const draftKey = activeConversationId ?? NEW_SESSION_KEY;
  const draftKeyRef = useRef(draftKey);
  draftKeyRef.current = draftKey;
  const draft = drafts[draftKey] ?? "";
  const deferredSearchQuery = useDeferredValue(searchQuery);

  // Hydrate drafts from IndexedDB when available
  useEffect(() => {
    if (typeof indexedDB === "undefined") return;
    let cancelled = false;
    void loadPersistedDraftsAsync(userScopeId).then((loaded) => {
      if (cancelled || Object.keys(loaded).length === 0) return;
      setDrafts((current) => ({ ...loaded, ...current }));
    });
    return () => {
      cancelled = true;
    };
  }, [userScopeId]);

  const activeConversation = useMemo(
    () =>
      conversationsQuery.data?.find(
        (conversation) => conversation.id === activeConversationId,
      ) ?? null,
    [activeConversationId, conversationsQuery.data],
  );

  const messages = useMemo(
    () => mergeMessages(messagesQuery.data ?? [], optimisticMessages),
    [messagesQuery.data, optimisticMessages],
  );

  const filteredConversations = useMemo(() => {
    const query = deferredSearchQuery.trim().toLocaleLowerCase();
    if (!query) return conversationsQuery.data ?? [];

    return (conversationsQuery.data ?? []).filter((conversation) =>
      conversation.title.toLocaleLowerCase().includes(query),
    );
  }, [conversationsQuery.data, deferredSearchQuery]);

  const isStreaming =
    submissionState.status === "sending" ||
    submissionState.status === "streaming";
  const streamError =
    "errorMessage" in submissionState
      ? (submissionState.errorMessage ?? null)
      : null;

  // Abort any in-flight stream if the active conversation changes out from under it
  useEffect(() => {
    if (
      streamController.current &&
      activeStreamOwnerKey.current !== null &&
      activeStreamOwnerKey.current !== draftKey
    ) {
      streamController.current.abort();
      streamController.current = null;
      activeStreamOwnerKey.current = null;
      pendingResponseTokens.current = "";
      if (responseFrame.current !== null) {
        cancelAnimationFrame(responseFrame.current);
        responseFrame.current = null;
      }
      setOptimisticMessages([]);
      dispatchSubmission({ type: "RESET" });
    }
  }, [draftKey]);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
      streamController.current?.abort();
      streamController.current = null;
      activeStreamOwnerKey.current = null;
      pendingResponseTokens.current = "";
      if (responseFrame.current !== null) {
        cancelAnimationFrame(responseFrame.current);
        responseFrame.current = null;
      }
    };
  }, []);

  function updateDrafts(
    updater: (current: Record<string, string>) => Record<string, string>,
  ) {
    setDrafts((currentDrafts) => {
      const next = updater(currentDrafts);
      savePersistedDrafts(userScopeId, next);
      return next;
    });
  }

  function setDraft(value: string) {
    updateDrafts((currentDrafts) => ({
      ...currentDrafts,
      [draftKey]: value,
    }));
  }

  function createNewSession() {
    if (isStreaming) return;
    setOptimisticMessages([]);
    dispatchSubmission({ type: "RESET" });
    setIsSearchOpen(false);
    router.push("/coaching/new");
  }

  function selectSession(conversationId: string) {
    if (isStreaming) return;
    setOptimisticMessages([]);
    dispatchSubmission({ type: "RESET" });
    setIsSearchOpen(false);
    router.push(`/coaching/${conversationId}`);
  }

  function toggleSearch() {
    setIsSearchOpen((isOpen) => !isOpen);
    setSearchQuery("");
  }

  async function refreshActiveConversation() {
    if (!activeConversationId) return;

    const refreshedMessages = await queryClient.fetchQuery({
      queryKey: chatKeys.messages(activeConversationId),
      queryFn: () => getConversationMessages(activeConversationId),
      staleTime: 0,
    });

    if (submissionState.status === "outcome-unknown") {
      const wasSaved = refreshedMessages.some(
        (message) =>
          message.role === "user" &&
          message.content === submissionState.draftSnapshot,
      );

      if (wasSaved) {
        setDraft("");
        dispatchSubmission({ type: "RESET" });
      } else {
        setDraft(submissionState.draftSnapshot);
        dispatchSubmission({
          type: "FAIL_BEFORE_RESPONSE",
          draftSnapshot: submissionState.draftSnapshot,
        });
      }
    }

    setOptimisticMessages([]);
  }

  async function removeConversation(conversationId: string) {
    await deleteConversation.mutateAsync(conversationId);
    queryClient.removeQueries({ queryKey: chatKeys.messages(conversationId) });
    updateDrafts((currentDrafts) => {
      const remainingDrafts = { ...currentDrafts };
      delete remainingDrafts[conversationId];
      return remainingDrafts;
    });

    if (activeConversationId === conversationId) {
      createNewSession();
    }
  }

  async function copySubmittedMessage() {
    if (submissionState.status !== "outcome-unknown" || !navigator.clipboard) {
      return;
    }

    await navigator.clipboard.writeText(submissionState.draftSnapshot);
  }

  function stopGenerating() {
    streamController.current?.abort();
  }

  async function retryLastMessage() {
    if (
      !("draftSnapshot" in submissionState) ||
      !submissionState.draftSnapshot
    ) {
      return false;
    }
    const content = submissionState.draftSnapshot;
    return sendMessage(content);
  }

  async function sendMessage(retryContent?: string) {
    const content = (retryContent ?? draft).trim();
    if (
      !content ||
      isStreaming ||
      (!retryContent && submissionState.status === "outcome-unknown")
    ) {
      return false;
    }

    const conversationId = activeConversationId ?? undefined;
    const submissionDraftKey = draftKey;
    const userMessage: CoachingMessage = {
      content,
      createdAt: new Date().toISOString(),
      id: createTemporaryId("message"),
      role: "user",
    };
    const assistantMessage: CoachingMessage = {
      content: "",
      createdAt: new Date().toISOString(),
      id: createTemporaryId("reply"),
      isStreaming: true,
      role: "assistant",
    };
    const controller = new AbortController();
    pendingResponseTokens.current = "";
    let receivedToken = false;
    let streamedResponse = "";
    let completion: StreamCompletion | undefined;

    function isStreamOwnedByActiveView() {
      return (
        isMountedRef.current &&
        activeStreamOwnerKey.current === submissionDraftKey &&
        draftKeyRef.current === submissionDraftKey
      );
    }

    function flushResponseTokens() {
      const tokens = pendingResponseTokens.current;
      if (!tokens || !isStreamOwnedByActiveView()) {
        pendingResponseTokens.current = "";
        return;
      }

      pendingResponseTokens.current = "";
      setOptimisticMessages((currentMessages) =>
        currentMessages.map((message) =>
          message.id === assistantMessage.id
            ? { ...message, content: `${message.content}${tokens}` }
            : message,
        ),
      );
    }

    streamController.current = controller;
    activeStreamOwnerKey.current = submissionDraftKey;
    dispatchSubmission({ type: "START_SEND", draftSnapshot: content });
    setOptimisticMessages([userMessage, assistantMessage]);

    try {
      await streamChat(
        { conversationId, message: content, stream: true },
        {
          onAccepted: () => {
            if (!isMountedRef.current) return;
            updateDrafts((currentDrafts) => ({
              ...currentDrafts,
              [submissionDraftKey]: "",
            }));
            if (isStreamOwnedByActiveView()) {
              dispatchSubmission({
                type: "ACCEPTED",
                conversationId,
                draftSnapshot: content,
              });
            }
          },
          onDone: (event) => {
            completion = event;
          },
          onStatus: (stage) => {
            if (!isStreamOwnedByActiveView()) return;
            dispatchSubmission({
              type: "STAGE_CHANGE",
              conversationId,
              draftSnapshot: content,
              stage,
            });
          },
          onToken: (token) => {
            if (!isStreamOwnedByActiveView() || controller.signal.aborted) {
              return;
            }
            receivedToken = true;
            streamedResponse += token;
            pendingResponseTokens.current += token;
            if (responseFrame.current === null) {
              responseFrame.current = requestAnimationFrame(() => {
                responseFrame.current = null;
                flushResponseTokens();
              });
            }
          },
        },
        controller.signal,
      );

      if (responseFrame.current !== null) {
        cancelAnimationFrame(responseFrame.current);
        responseFrame.current = null;
      }
      flushResponseTokens();

      if (!isStreamOwnedByActiveView()) {
        return false;
      }

      const persistedCompletion = completion;
      if (!persistedCompletion) {
        throw new Error("The response ended before it was saved");
      }

      const finalizedMessages: OptimisticCoachingMessage[] = [
        {
          ...userMessage,
          persistedId: persistedCompletion.userMessageId,
        },
        {
          ...assistantMessage,
          content: streamedResponse,
          isStreaming: false,
          persistedId: persistedCompletion.assistantMessageId,
        },
      ];
      const completedPersistedMessages = finalizedMessages.map((message) => ({
        ...toCoachingMessage(message),
        id: message.persistedId ?? message.id,
      }));

      setOptimisticMessages(finalizedMessages);
      queryClient.setQueryData<CoachingMessage[]>(
        chatKeys.messages(persistedCompletion.conversationId),
        (cachedMessages) =>
          mergePersistedMessages(cachedMessages, completedPersistedMessages),
      );
      dispatchSubmission({ type: "COMPLETE" });
      if (streamController.current === controller) {
        streamController.current = null;
        activeStreamOwnerKey.current = null;
      }

      const historyRefresh = queryClient.fetchQuery({
        queryKey: chatKeys.messages(persistedCompletion.conversationId),
        queryFn: () =>
          getConversationMessages(persistedCompletion.conversationId),
        staleTime: 0,
      });

      router.replace(`/coaching/${persistedCompletion.conversationId}`);
      void queryClient
        .invalidateQueries({ queryKey: chatKeys.conversations })
        .catch(() => undefined);
      void historyRefresh
        .then((persistedMessages) => {
          if (!isMountedRef.current) return;
          const persistedIds = new Set(
            persistedMessages.map((message) => message.id),
          );
          setOptimisticMessages((currentMessages) =>
            currentMessages.filter(
              (message) =>
                !message.persistedId || !persistedIds.has(message.persistedId),
            ),
          );
        })
        .catch(() => undefined);
      return true;
    } catch (error) {
      if (responseFrame.current !== null) {
        cancelAnimationFrame(responseFrame.current);
        responseFrame.current = null;
      }

      // If unmounted or switched to a different conversation, drop stale cleanup silently.
      if (!isMountedRef.current || draftKeyRef.current !== submissionDraftKey) {
        pendingResponseTokens.current = "";
        return false;
      }

      flushResponseTokens();
      const recovery = getStreamFailureRecovery({
        error,
        hasReceivedToken: receivedToken,
        isAborted: controller.signal.aborted,
      });

      if (recovery.preservePartialResponse) {
        dispatchSubmission({
          type: "FAIL_UNKNOWN",
          conversationId,
          draftSnapshot: content,
          errorMessage: recovery.errorMessage ?? undefined,
        });
      } else {
        setOptimisticMessages([]);
        updateDrafts((currentDrafts) => ({
          ...currentDrafts,
          [submissionDraftKey]: content,
        }));
        dispatchSubmission({
          type: "FAIL_BEFORE_RESPONSE",
          draftSnapshot: content,
          errorMessage: recovery.errorMessage ?? undefined,
        });
      }
      return false;
    } finally {
      if (streamController.current === controller) {
        streamController.current = null;
        activeStreamOwnerKey.current = null;
      }
    }
  }

  return {
    activeConversationId,
    activeTitle: activeConversation?.title ?? "New coaching session",
    accountName:
      sessionStatus === "authenticated" ? session.user.name : "Account",
    conversationCount: conversationsQuery.data?.length ?? 0,
    conversationsError: conversationsQuery.isError,
    copySubmittedMessage,
    createNewSession,
    draft,
    filteredConversations,
    greetingName:
      sessionStatus === "authenticated"
        ? getGreetingName(session.user.name)
        : null,
    hasActiveConversation:
      Boolean(activeConversationId) || optimisticMessages.length > 0,
    isDeletingConversation: deleteConversation.isPending,
    isHistoryLoading: conversationsQuery.isLoading,
    isSearchOpen,
    isStreaming,
    isTranscriptError: messagesQuery.isError,
    isTranscriptLoading:
      Boolean(activeConversationId) && messagesQuery.isLoading,
    messages,
    refreshActiveConversation,
    removeConversation,
    retryLastMessage,
    searchQuery,
    selectSession,
    sendMessage,
    sessionStatus,
    setDraft,
    setSearchQuery,
    stopGenerating,
    streamError,
    submissionState,
    toggleSearch,
  };
}
