import { expect, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

test("REVIEW_AUDIO_1 REVIEW_AUDIO_3 REVIEW_AUDIO_4 play a choice card, next track, a second card pauses the first", async ({
  page,
}) => {
  await page.goto(`/auth/exchange?token=${process.env.RIFFERR_E2E_TOKEN ?? ""}`);
  await page
    .getByRole("navigation")
    .getByRole("link", { name: /^Workflows/ })
    .first()
    .click();
  await page.getByRole("main").getByRole("link", { name: "Edit workflows" }).click();
  await page.getByRole("main").getByRole("link", { name: "audio-flow" }).click();
  await trustWorkflow(page);
  await page
    .getByRole("textbox", { name: /inbox/ })
    .fill(process.env.RIFFERR_E2E_AUDIO_INBOX ?? "");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const runId = /\/runs\/([0-9A-Z]{26})/.exec(page.url())?.[1] ?? "";
  const waiting = page.getByTestId("waiting-review");
  await expect(waiting).toBeVisible({ timeout: 30_000 });
  await waiting.getByRole("link").click();

  const cards = page.locator('[data-testid=queue-item][data-kind="choice"]');
  await expect(cards).toHaveCount(2, { timeout: 30_000 });
  const first = cards.nth(0).getByTestId("review-player");
  const second = cards.nth(1).getByTestId("review-player");
  await expect(first.getByTestId("review-player-track")).toHaveText("Play album");
  // The fixture tracks last half a second: play them slowly so the test can watch them.
  await page.evaluate(() => {
    for (const el of document.querySelectorAll("audio")) el.defaultPlaybackRate = 0.0625;
  });

  await first.getByTestId("review-player-play").click();
  await expect(first.getByTestId("review-player-track")).toHaveText("1. First");
  await expect(first.getByRole("button", { name: "Pause" })).toBeVisible();
  await first.getByTestId("review-player-next").click();
  await expect(first.getByTestId("review-player-track")).toHaveText("2. Second");
  await expect(first.getByRole("button", { name: "Pause" })).toBeVisible();

  await second.getByTestId("review-player-play").click();
  await expect(second.getByRole("button", { name: "Pause" })).toBeVisible();
  await expect(first.getByRole("button", { name: "Play" })).toBeVisible();
  const firstAudio = first.getByTestId("review-player-audio");
  expect(await firstAudio.evaluate((el: HTMLAudioElement) => el.paused && !el.ended)).toBe(true);
  await expect(first.getByTestId("review-player-problems")).toHaveCount(0);

  // Leave the queue empty for the specs that count it.
  const cancel = await page.request.post(`/api/runs/${runId}/cancel`, {
    data: {},
    headers: { Origin: new URL(page.url()).origin }, // the server's Origin check
  });
  expect(cancel.status()).toBe(202);
});
