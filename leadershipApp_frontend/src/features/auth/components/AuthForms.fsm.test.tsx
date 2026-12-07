import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { signIn, signOut, useSession } from "next-auth/react";

import { requestPasswordReset, verifyResetOtp } from "@/features/auth/api/password-recovery.api";
import {
  clearLoginSuccessToast,
  navigateToAuthenticatedDestination,
  recordLoginSuccessToast,
} from "@/features/auth/lib/login-success";
import { AUTH_SESSION_EXPIRED_EVENT } from "@/features/auth/lib/session-expiry";

import { SignUpForm } from "./AuthStaticForms";
import { LoginForm } from "./LoginForm";
import { OtpForm } from "./PasswordRecoveryForms";
import { SessionExpiryBoundary } from "./SessionExpiryBoundary";

const push = jest.fn();
const replace = jest.fn();

jest.mock("next-auth/react", () => ({
  signIn: jest.fn(),
  signOut: jest.fn(),
  useSession: jest.fn(),
}));

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace }),
  useSearchParams: () => new URLSearchParams(),
}));

jest.mock("@/features/auth/lib/login-success", () => ({
  clearLoginSuccessToast: jest.fn(),
  navigateToAuthenticatedDestination: jest.fn(),
  recordLoginSuccessToast: jest.fn(),
}));

jest.mock("@/features/auth/api/password-recovery.api", () => ({
  requestPasswordReset: jest.fn(),
  resetPassword: jest.fn(),
  verifyResetOtp: jest.fn(),
}));

describe("Frontend Auth Forms & Session Expiry FSMs", () => {
  beforeAll(() => {
    global.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
  });

  beforeEach(() => {
    jest.clearAllMocks();
    window.sessionStorage.clear();
    window.localStorage.clear();
    jest.mocked(useSession).mockReturnValue({
      data: null,
      status: "unauthenticated",
      update: jest.fn(),
    });
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("LoginForm cancels scheduled redirect timer if unmounted before redirect fires", async () => {
    jest.useFakeTimers();
    jest.mocked(signIn).mockResolvedValue({
      error: null,
      ok: true,
      status: 200,
      url: null,
    });

    const { unmount } = render(<LoginForm />);
    fireEvent.change(screen.getByLabelText("Email"), {
      target: { value: "member@example.com" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "password123" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Log in" }));

    await waitFor(() => {
      expect(recordLoginSuccessToast).toHaveBeenCalledTimes(1);
    });

    unmount();
    act(() => {
      jest.advanceTimersByTime(300);
    });

    expect(navigateToAuthenticatedDestination).not.toHaveBeenCalled();
  });

  it("OtpForm disables resend while verifying and vice versa", async () => {
    window.sessionStorage.setItem(
      "leadercoach.password-recovery",
      JSON.stringify({ email: "member@example.com", resendAvailableAt: 0 }),
    );
    let resolveVerify!: () => void;
    jest.mocked(verifyResetOtp).mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          resolveVerify = resolve;
        }),
    );

    render(<OtpForm />);
    const firstDigit = await screen.findByLabelText("OTP digit 1");
    fireEvent.paste(firstDigit, { clipboardData: { getData: () => "123456" } });

    fireEvent.click(screen.getByRole("button", { name: "Verify code" }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Verifying code…" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Resend code" })).toBeDisabled();
    });
    expect(requestPasswordReset).not.toHaveBeenCalled();

    await act(async () => {
      resolveVerify();
    });
  });

  it("SignUpForm enforces mutually exclusive credentials vs Google submission states", async () => {
    let resolveGoogle!: (val: undefined) => void;
    jest.mocked(signIn).mockImplementation(
      () =>
        new Promise<undefined>((resolve) => {
          resolveGoogle = resolve;
        }),
    );

    render(<SignUpForm />);
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: /Sign in with Google/i }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Create account" })).toBeDisabled();
      expect(
        screen.getByRole("button", { name: /Connecting to Google/i }),
      ).toBeDisabled();
    });

    await act(async () => {
      resolveGoogle(undefined);
    });
  });

  it("SessionExpiryBoundary opens once on duplicate expiry events and recovers on re-auth", async () => {
    const updateMock = jest.fn().mockResolvedValue(null);
    jest.mocked(useSession).mockReturnValue({
      data: null,
      status: "unauthenticated",
      update: updateMock,
    });
    jest.mocked(signIn).mockResolvedValue({
      error: null,
      ok: true,
      status: 200,
      url: null,
    });

    render(
      <SessionExpiryBoundary>
        <div>Workspace</div>
      </SessionExpiryBoundary>,
    );

    act(() => {
      window.dispatchEvent(new Event(AUTH_SESSION_EXPIRED_EVENT));
      window.dispatchEvent(new Event(AUTH_SESSION_EXPIRED_EVENT));
    });

    expect(await screen.findByText("Sign in to continue")).toBeInTheDocument();
    expect(signOut).toHaveBeenCalledTimes(1);

    fireEvent.change(screen.getByLabelText("Email"), {
      target: { value: "member@example.com" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "password123" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => {
      expect(updateMock).toHaveBeenCalledTimes(1);
    });
    expect(clearLoginSuccessToast).not.toHaveBeenCalled();
  });
});
