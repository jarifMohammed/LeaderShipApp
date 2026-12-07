"use client";

import {
  type FormEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { signIn, signOut, useSession } from "next-auth/react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  AUTH_SESSION_EXPIRED_EVENT,
  notifySessionExpired,
  restoreSessionDraft,
} from "@/features/auth/lib/session-expiry";

import { AuthField } from "./AuthFields";

type ExpiryDialogState =
  | { status: "closed" }
  | { status: "open"; error?: string }
  | { status: "submitting" };

export function SessionExpiryBoundary({ children }: { children: ReactNode }) {
  const { data: session, update } = useSession();
  const [dialogState, setDialogState] = useState<ExpiryDialogState>({
    status: "closed",
  });
  const dialogStatusRef = useRef<ExpiryDialogState["status"]>("closed");

  const setSyncedDialogState = useCallback((next: ExpiryDialogState) => {
    dialogStatusRef.current = next.status;
    setDialogState(next);
  }, []);

  const isOpen = dialogState.status !== "closed";
  const isSubmitting = dialogState.status === "submitting";
  const error = dialogState.status === "open" ? dialogState.error : undefined;

  const openExpiredSession = useCallback(() => {
    if (dialogStatusRef.current !== "closed") return;

    setSyncedDialogState({ status: "open" });
    toast.warning("Your session expired. Please sign in again.");
    void signOut({ redirect: false });
  }, [setSyncedDialogState]);

  useEffect(() => {
    window.addEventListener(AUTH_SESSION_EXPIRED_EVENT, openExpiredSession);
    return () =>
      window.removeEventListener(
        AUTH_SESSION_EXPIRED_EVENT,
        openExpiredSession,
      );
  }, [openExpiredSession]);

  useEffect(() => {
    if (
      session?.error === "RefreshAccessTokenError" &&
      dialogStatusRef.current === "closed"
    ) {
      notifySessionExpired();
    }
  }, [session?.error]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isSubmitting) return;

    const formData = new FormData(event.currentTarget);
    setSyncedDialogState({ status: "submitting" });
    try {
      const response = await signIn("credentials", {
        callbackUrl: window.location.pathname,
        email: String(formData.get("email") ?? ""),
        password: String(formData.get("password") ?? ""),
        redirect: false,
      });

      if (!response?.ok) {
        setSyncedDialogState({
          status: "open",
          error: "Invalid email or password.",
        });
        return;
      }

      await update();
      restoreSessionDraft();
      setSyncedDialogState({ status: "closed" });
      toast.success("You are signed in again.");
    } catch {
      setSyncedDialogState({
        status: "open",
        error: "Unable to sign in. Please try again.",
      });
    }
  }

  return (
    <>
      {children}
      <Dialog open={isOpen}>
        <DialogContent
          onEscapeKeyDown={(event) => event.preventDefault()}
          onInteractOutside={(event) => event.preventDefault()}
          showCloseButton={false}
        >
          <DialogHeader>
            <DialogTitle>Sign in to continue</DialogTitle>
            <DialogDescription>
              Your session expired. Your current draft will remain here after
              you sign in.
            </DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={handleSubmit}>
            <div className="space-y-2">
              <Label htmlFor="session-expiry-email">Email</Label>
              <Input
                autoComplete="email"
                id="session-expiry-email"
                name="email"
                required
                type="email"
              />
            </div>
            <AuthField
              autoComplete="current-password"
              id="session-expiry-password"
              label="Password"
              name="password"
              placeholder="Your password"
              type="password"
            />
            {error ? (
              <p className="text-sm text-destructive" role="alert">
                {error}
              </p>
            ) : null}
            <Button className="w-full" disabled={isSubmitting} type="submit">
              {isSubmitting ? "Signing in…" : "Sign in"}
            </Button>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
