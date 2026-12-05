const PASSWORD_RECOVERY_STORAGE_KEY = "leadercoach.password-recovery";
const PASSWORD_RECOVERY_CHANGED_EVENT = "leadercoach:password-recovery-changed";
const OTP_LENGTH = 6;
const RESEND_COOLDOWN_MS = 60_000;

export type PasswordRecoveryState = {
  code?: string;
  email: string;
  resendAvailableAt: number;
};

function isPasswordRecoveryState(
  value: unknown,
): value is PasswordRecoveryState {
  if (!value || typeof value !== "object") return false;
  const state = value as Record<string, unknown>;
  return (
    typeof state.email === "string" &&
    state.email.trim().length > 0 &&
    typeof state.resendAvailableAt === "number" &&
    (state.code === undefined ||
      (typeof state.code === "string" &&
        new RegExp(`^\\d{${OTP_LENGTH}}$`).test(state.code)))
  );
}

function getEmailFromUrl(): string | null {
  if (typeof window === "undefined") return null;
  try {
    const email = new URLSearchParams(window.location.search).get("email");
    return email && email.includes("@") ? email.trim() : null;
  } catch {
    return null;
  }
}

function writeStorage(serialized: string): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(PASSWORD_RECOVERY_STORAGE_KEY, serialized);
  } catch {
    // Ignore restricted sessionStorage
  }
  try {
    window.localStorage.setItem(PASSWORD_RECOVERY_STORAGE_KEY, serialized);
  } catch {
    // Ignore restricted localStorage
  }
  window.dispatchEvent(new Event(PASSWORD_RECOVERY_CHANGED_EVENT));
}

export function subscribePasswordRecoveryState(callback: () => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === PASSWORD_RECOVERY_STORAGE_KEY) {
      callback();
    }
  };
  window.addEventListener("storage", onStorage);
  window.addEventListener(PASSWORD_RECOVERY_CHANGED_EVENT, callback);
  return () => {
    window.removeEventListener("storage", onStorage);
    window.removeEventListener(PASSWORD_RECOVERY_CHANGED_EVENT, callback);
  };
}

export function getPasswordRecoveryStateSnapshot(): string | null {
  if (typeof window === "undefined") return null;
  try {
    const sessionRaw = window.sessionStorage.getItem(
      PASSWORD_RECOVERY_STORAGE_KEY,
    );
    if (sessionRaw) return sessionRaw;
  } catch {
    // Ignore
  }
  try {
    const localRaw = window.localStorage.getItem(PASSWORD_RECOVERY_STORAGE_KEY);
    if (localRaw) return localRaw;
  } catch {
    // Ignore
  }
  const urlEmail = getEmailFromUrl();
  if (urlEmail) {
    return JSON.stringify({ email: urlEmail, resendAvailableAt: 0 });
  }
  return null;
}

export function getPasswordRecoveryState(): PasswordRecoveryState | null {
  const rawState = getPasswordRecoveryStateSnapshot();
  if (!rawState) return null;

  try {
    const state: unknown = JSON.parse(rawState);
    return isPasswordRecoveryState(state) ? state : null;
  } catch {
    return null;
  }
}

export function saveRecoveryEmail(email: string): PasswordRecoveryState {
  const state = {
    email,
    resendAvailableAt: Date.now() + RESEND_COOLDOWN_MS,
  };
  writeStorage(JSON.stringify(state));
  return state;
}

export function saveVerifiedRecoveryCode(
  code: string,
): PasswordRecoveryState | null {
  const state = getPasswordRecoveryState();
  if (!state) return null;

  const nextState = { ...state, code };
  writeStorage(JSON.stringify(nextState));
  return nextState;
}

export function setResendAvailableAt(
  resendAvailableAt: number,
): PasswordRecoveryState | null {
  const state = getPasswordRecoveryState();
  if (!state) return null;

  const nextState = { ...state, resendAvailableAt };
  writeStorage(JSON.stringify(nextState));
  return nextState;
}

export function clearPasswordRecoveryState(): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(PASSWORD_RECOVERY_STORAGE_KEY);
  } catch {
    // Ignore
  }
  try {
    window.localStorage.removeItem(PASSWORD_RECOVERY_STORAGE_KEY);
  } catch {
    // Ignore
  }
  window.dispatchEvent(new Event(PASSWORD_RECOVERY_CHANGED_EVENT));
}
