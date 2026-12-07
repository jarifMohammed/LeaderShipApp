"use client";

import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  getClientConversations,
  getClientDossier,
  getCoachSessions,
  getConversationMessages,
  createClientGoal,
  updateClientDossier,
  updateClientGoal,
  uploadCoachSession,
} from "../api/coach-workspace.api";
import type {
  CreateGoalPayload,
  UpdateDossierPayload,
  UpdateGoalPayload,
} from "../types";

export const coachWorkspaceKeys = {
  dossier: (userId: string | number) => ["coach-workspace", "dossier", String(userId)] as const,
  sessions: (userId: string | number) => ["coach-workspace", "sessions", String(userId)] as const,
  conversations: (userId: string | number) =>
    ["coach-workspace", "conversations", String(userId)] as const,
  messages: (conversationId: string) =>
    ["coach-workspace", "messages", conversationId] as const,
};

export function useClientDossier(userId: string | number) {
  return useQuery({
    queryKey: coachWorkspaceKeys.dossier(userId),
    queryFn: () => getClientDossier(userId),
    enabled: Boolean(userId),
  });
}

export function useUpdateDossier(userId: string | number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: UpdateDossierPayload) => updateClientDossier(userId, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: coachWorkspaceKeys.dossier(userId) });
    },
  });
}

export function useCreateGoal(userId: string | number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: CreateGoalPayload) => createClientGoal(userId, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: coachWorkspaceKeys.dossier(userId) });
    },
  });
}

export function useUpdateGoal(userId: string | number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ goalId, data }: { goalId: string; data: UpdateGoalPayload }) =>
      updateClientGoal(userId, goalId, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: coachWorkspaceKeys.dossier(userId) });
    },
  });
}

export const MAX_SESSION_POLL_MS = 5 * 60 * 1000;
const SESSION_POLL_INTERVAL_MS = 3000;
const ACTIVE_PROCESSING_STATUSES = new Set([
  "queued",
  "transcribing",
  "extracting",
  "indexing",
]);

export function computeSessionPollingInterval(
  sessions: Array<{ processing_status: string }> | undefined,
  pollStartedAt: number | null,
  now: number = Date.now(),
): number | false {
  if (!sessions || sessions.length === 0) return false;
  const hasProcessing = sessions.some((s) =>
    ACTIVE_PROCESSING_STATUSES.has(s.processing_status),
  );
  if (!hasProcessing) return false;
  if (pollStartedAt !== null && now - pollStartedAt > MAX_SESSION_POLL_MS) {
    return false;
  }
  return SESSION_POLL_INTERVAL_MS;
}

export function useCoachSessions(userId: string | number) {
  const pollStartedAtRef = useRef<number | null>(null);
  const [pollingTimedOut, setPollingTimedOut] = useState(false);
  const [pollEpoch, setPollEpoch] = useState(0);

  const query = useQuery({
    queryKey: coachWorkspaceKeys.sessions(userId),
    queryFn: () => getCoachSessions(userId),
    enabled: Boolean(userId),
    refetchInterval: (q) => {
      const data = q.state.data;
      const hasProcessing = Boolean(
        data?.some((s) => ACTIVE_PROCESSING_STATUSES.has(s.processing_status)),
      );
      if (!hasProcessing) {
        pollStartedAtRef.current = null;
        return false;
      }
      if (pollStartedAtRef.current === null) {
        pollStartedAtRef.current = Date.now();
      }
      return computeSessionPollingInterval(data, pollStartedAtRef.current);
    },
  });

  const hasActiveProcessing = Boolean(
    query.data?.some((s) => ACTIVE_PROCESSING_STATUSES.has(s.processing_status)),
  );

  useEffect(() => {
    if (!hasActiveProcessing) {
      pollStartedAtRef.current = null;
      return;
    }

    const elapsed =
      pollStartedAtRef.current !== null ? Date.now() - pollStartedAtRef.current : 0;
    const remaining = Math.max(0, MAX_SESSION_POLL_MS - elapsed);
    const timer = window.setTimeout(() => {
      setPollingTimedOut(true);
    }, remaining);

    return () => {
      window.clearTimeout(timer);
    };
  }, [hasActiveProcessing, pollEpoch]);

  const isPollingTimedOut = hasActiveProcessing && pollingTimedOut;

  const refreshSessions = () => {
    pollStartedAtRef.current = Date.now();
    setPollingTimedOut(false);
    setPollEpoch((epoch) => epoch + 1);
    return query.refetch();
  };

  return {
    ...query,
    isPollingTimedOut,
    refreshSessions,
  };
}

export function useUploadCoachSession(userId: string | number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      file,
      title,
      sessionDate,
    }: {
      file: File;
      title: string;
      sessionDate?: string;
    }) => uploadCoachSession(userId, file, title, sessionDate),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: coachWorkspaceKeys.sessions(userId) });
      queryClient.invalidateQueries({ queryKey: coachWorkspaceKeys.dossier(userId) });
    },
  });
}

export function useClientConversations(userId: string | number) {
  return useQuery({
    queryKey: coachWorkspaceKeys.conversations(userId),
    queryFn: () => getClientConversations(userId),
    enabled: Boolean(userId),
  });
}

export function useConversationMessages(conversationId: string | null) {
  return useQuery({
    queryKey: coachWorkspaceKeys.messages(conversationId ?? ""),
    queryFn: () => (conversationId ? getConversationMessages(conversationId) : Promise.resolve([])),
    enabled: Boolean(conversationId),
  });
}

