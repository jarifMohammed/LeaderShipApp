import {
  computeSessionPollingInterval,
  MAX_SESSION_POLL_MS,
} from "./useCoachWorkspace";
import type { CoachSession } from "../types";

const makeSession = (
  status: CoachSession["processing_status"],
): CoachSession => ({
  id: "sess-1",
  user_id: 7,
  title: "Coaching Call",
  file_type: "audio",
  extracted_facts: {},
  processing_status: status,
  created_at: new Date().toISOString(),
});

describe("Frontend Slice 4: Coach Session Bounded Polling", () => {
  it("polls every 3s while active within budget, stops on terminal states, and stops when timed out", () => {
    expect(typeof computeSessionPollingInterval).toBe("function");

    const start = 1_000_000;
    // Active session within polling budget -> 3000ms
    expect(
      computeSessionPollingInterval([makeSession("transcribing")], start, start + 10_000),
    ).toBe(3_000);

    // Terminal session -> false
    expect(
      computeSessionPollingInterval([makeSession("completed")], start, start + 10_000),
    ).toBe(false);

    // Active session past MAX_SESSION_POLL_MS -> stops polling (false)
    expect(
      computeSessionPollingInterval(
        [makeSession("transcribing")],
        start,
        start + MAX_SESSION_POLL_MS + 1,
      ),
    ).toBe(false);
  });
});
