import { fireEvent, render, screen } from "@testing-library/react";

import { LiveTraceInspectorTable } from "./LiveTraceInspectorTable";
import type { ManagerTraceItem } from "../types";

const makeTrace = (id: string, email: string): ManagerTraceItem => ({
  message_id: `msg-${id}`,
  conversation_id: `conv-${id}`,
  user_id: 10,
  user_email: email,
  created_at: "2026-12-01T02:00:00Z",
  trace_id: id,
  traceparent: `00-${id}-root-01`,
  model_name: "gpt-4o",
  tokens: 1500,
  prompt_tokens: 1000,
  completion_tokens: 500,
  cost_usd: 0.01234,
  ttft_ms: 190.5,
  total_turn_latency_ms: 820.0,
  spans: [
    {
      name: "span.ttft",
      duration_ms: 190.5,
      status: "OK",
      attributes: {},
    },
  ],
});

describe("Frontend Slice 3: LiveTraceInspectorTable Snapshot Preservation", () => {
  it("preserves the inspected trace snapshot even if background polling drops it from recent traces", () => {
    const traceA = makeTrace("trace-A", "alpha@example.com");
    const traceB = makeTrace("trace-B", "beta@example.com");

    const { rerender } = render(<LiveTraceInspectorTable traces={[traceA]} />);

    // Open trace-A inspector
    fireEvent.click(screen.getByText("alpha@example.com"));
    expect(screen.getByText("Trace Details & Span Breakdown")).toBeInTheDocument();
    expect(screen.getByText(/00-trace-A-root-01/)).toBeInTheDocument();

    // Background 10s poll replaces traces with trace-B (trace-A aged out)
    rerender(<LiveTraceInspectorTable traces={[traceB]} />);

    // Inspector MUST stay open with the snapshotted trace-A details
    expect(screen.getByText("Trace Details & Span Breakdown")).toBeInTheDocument();
    expect(screen.getByText(/00-trace-A-root-01/)).toBeInTheDocument();
    expect(screen.getByText("span.ttft")).toBeInTheDocument();
  });
});
