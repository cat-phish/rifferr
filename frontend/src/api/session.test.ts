import { describe, expect, it } from "vitest";

import { signInMessage } from "./session";

describe("signInMessage", () => {
  it("SECURITY-22: https_required names the http sign-in link for this address", () => {
    const text = signInMessage("https_required", 403, null, "10.44.44.44:8766");
    expect(text).toContain("rifferr sign-in --host 10.44.44.44:8766 --http");
    expect(text).toContain("docker exec -it rifferr rifferr sign-in");
  });
});
