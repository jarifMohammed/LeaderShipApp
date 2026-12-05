"use client";

import { useRouter } from "next/navigation";
import { getSession, useSession } from "next-auth/react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { acceptCurrentAgreement } from "../api/agreements.api";
import { CURRENT_AGREEMENT_VERSION } from "../agreement";
import { TermsAgreementContent } from "./TermsAgreementContent";

type AgreementStep =
  | { status: "idle" }
  | { status: "recording" }
  | { status: "syncing-session" }
  | { status: "redirecting" }
  | { status: "error"; message: string };

export function AgreementGate() {
  const router = useRouter();
  const { data: session, update } = useSession();
  const [step, setStep] = useState<AgreementStep>({ status: "idle" });

  const isBusy =
    step.status === "recording" ||
    step.status === "syncing-session" ||
    step.status === "redirecting";

  const accept = async () => {
    if (isBusy) return;
    setStep({ status: "recording" });
    try {
      await acceptCurrentAgreement();

      setStep({ status: "syncing-session" });
      const updated = await update({
        acceptedAgreementVersion: CURRENT_AGREEMENT_VERSION,
      });

      // Verify JWT cookie/session reflects acceptance before navigating so proxy.ts won't bounce back.
      const confirmedSession =
        updated?.acceptedAgreementVersion === CURRENT_AGREEMENT_VERSION
          ? updated
          : await getSession();

      if (
        confirmedSession?.acceptedAgreementVersion !==
        CURRENT_AGREEMENT_VERSION
      ) {
        setStep({
          status: "error",
          message:
            "Agreement recorded, but your session did not refresh yet. Please click Continue again.",
        });
        return;
      }

      setStep({ status: "redirecting" });
      const role = confirmedSession.user?.role ?? session?.user?.role;
      const target =
        role === "manager"
          ? "/dashboard/manager"
          : role === "admin"
            ? "/dashboard"
            : "/coaching/new";
      router.replace(target);
      router.refresh();
    } catch {
      setStep({
        status: "error",
        message: "We could not record your acceptance. Please try again.",
      });
    }
  };

  return (
    <main className="min-h-screen bg-[#f7f5f2] px-4 py-10 text-[#1b1818]">
      <div className="mx-auto max-w-3xl rounded-xl border border-[#e5e0da] bg-white p-5 shadow-sm md:p-8">
        <h1 className="text-2xl font-semibold">Coaching & Privacy Agreement</h1>
        <p className="mt-2 text-sm text-[#6e6663]">
          Review and accept the current pilot agreement before continuing.
        </p>
        <div className="mt-6 max-h-[62vh] overflow-y-auto pr-2">
          <TermsAgreementContent />
        </div>
        {step.status === "error" ? (
          <p className="mt-4 text-sm text-red-700" role="alert">
            {step.message}
          </p>
        ) : null}
        <div className="mt-6 flex justify-end">
          <Button disabled={isBusy} onClick={() => void accept()}>
            {step.status === "recording"
              ? "Recording acceptance…"
              : step.status === "syncing-session" ||
                  step.status === "redirecting"
                ? "Finalizing session…"
                : "I Agree & Continue"}
          </Button>
        </div>
      </div>
    </main>
  );
}
