import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { KnowledgeBasePage } from "./KnowledgeBasePage";

const mockMutateAsync = jest.fn();

jest.mock("next/navigation", () => ({
  usePathname: () => "/dashboard/knowledge-base",
}));
jest.mock("next/link", () => {
  function NextLinkMock({
    children,
    href,
  }: {
    children: React.ReactNode;
    href: string;
  }) {
    return <a href={href}>{children}</a>;
  }
  return NextLinkMock;
});
jest.mock("../hooks/useDocuments", () => ({
  useDocuments: () => ({
    isLoading: false,
    isError: false,
    data: [],
    refetch: jest.fn(),
  }),
  useDocumentMutations: () => ({
    upload: { mutateAsync: mockMutateAsync, isPending: false },
    remove: { mutateAsync: jest.fn(), isPending: false },
  }),
}));
jest.mock("../hooks/useProfile", () => ({
  useProfile: () => ({
    data: { fullName: "Test Admin", role: "admin" },
  }),
}));
jest.mock("../hooks/useUsers", () => ({
  useUsers: () => ({ isLoading: false, data: [] }),
}));

describe("Frontend Slice 4: KnowledgeBasePage Upload Cancellation", () => {
  beforeEach(() => {
    mockMutateAsync.mockReset();
  });

  it("aborts in-flight document upload when the upload dialog is closed prematurely", async () => {
    let capturedSignal: AbortSignal | undefined;
    mockMutateAsync.mockImplementation(
      (input: { signal?: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          capturedSignal = input.signal;
          input.signal?.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        }),
    );

    const { container } = render(<KnowledgeBasePage />);
    fireEvent.click(screen.getByRole("button", { name: /upload document/i }));

    const titleInput = screen.getByPlaceholderText(
      /Leadership Assessment 2024/i,
    );
    fireEvent.change(titleInput, { target: { value: "Exec Playbook" } });

    const fileInput = container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement;
    const file = new File(["hello"], "playbook.txt", { type: "text/plain" });
    fireEvent.change(fileInput, { target: { files: [file] } });

    const dialog = screen.getByRole("dialog", { name: "Upload Document" });
    fireEvent.click(
      within(dialog).getByRole("button", { name: /UPLOAD DOCUMENT/i }),
    );

    await waitFor(() => expect(mockMutateAsync).toHaveBeenCalledTimes(1));
    expect(capturedSignal).toBeDefined();
    expect(capturedSignal?.aborted).toBe(false);

    // Close dialog prematurely while upload is in-flight
    fireEvent.click(
      screen.getByRole("button", { name: /Close upload dialog/i }),
    );

    expect(capturedSignal?.aborted).toBe(true);
  });
});
