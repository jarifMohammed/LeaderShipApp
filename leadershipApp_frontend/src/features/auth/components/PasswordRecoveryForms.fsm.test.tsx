import { render, screen } from "@testing-library/react";

import { getPasswordRecoveryState } from "@/features/auth/lib/password-recovery";
import { OtpForm } from "./PasswordRecoveryForms";

const replace = jest.fn();
const push = jest.fn();

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace }),
}));

jest.mock("@/features/auth/api/password-recovery.api", () => ({
  requestPasswordReset: jest.fn(),
  resetPassword: jest.fn(),
  verifyResetOtp: jest.fn(),
}));

describe("Frontend Slice 3: Password Recovery Cross-Tab & URL Fallback", () => {
  beforeEach(() => {
    push.mockReset();
    replace.mockReset();
    window.sessionStorage.clear();
    window.localStorage.clear();
    window.history.replaceState({}, "", "/verify-otp");
  });

  it("recovers email from URL query param when storage is empty (cross-tab / incognito)", async () => {
    window.history.replaceState(
      {},
      "",
      "/verify-otp?email=cross.tab%40example.com",
    );

    const state = getPasswordRecoveryState();
    expect(state?.email).toBe("cross.tab@example.com");

    render(<OtpForm />);
    expect(
      await screen.findByText(/cross\.tab@example\.com/),
    ).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });
});
