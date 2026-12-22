import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";

test("ALBUM_EDIT_6 FIELD_SUGGEST_6 LIBRARY_HUB_21 rename two albums' album artist with the move, accept, then undo", async ({
  page,
}) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  const library = process.env.RIFFERR_E2E_LIBRARY ?? "";
  const profileYaml = process.env.RIFFERR_E2E_PROFILE_YAML ?? "";
  const original = readFileSync(profileYaml, "utf8");
  // LIBRARY-HUB-17: only this test uses the setting; profile.yaml is read per request.
  writeFileSync(profileYaml, `${original}ui:\n  move_with: hub-paths.yaml#final-move\n`);
  try {
    await page.goto(`/auth/exchange?token=${token}`);
    await page.getByRole("navigation").getByRole("link", { name: "Library" }).click();
    await expect(page.getByTestId("library-overview")).toBeVisible({ timeout: 30_000 });
    await page.getByTestId("tab-browse").click();
    await page.getByRole("textbox", { name: "Query" }).fill("'albumartist:Culture Shock'");
    const rows = page.getByTestId("grid-row");
    await expect(rows).toHaveCount(2, { timeout: 30_000 });
    await page.getByRole("checkbox", { name: "Select all" }).click();

    await page.getByRole("button", { name: "Edit…" }).click();
    const dialog = page.getByRole("dialog");
    const artist = dialog.getByRole("combobox", { name: "albumartist", exact: true });
    await artist.fill("ulture");
    await page.getByRole("option", { name: "Culture Shock", exact: true }).click();
    await expect(artist).toHaveValue("Culture Shock");
    await expect(dialog.getByRole("button", { name: "Add pending edits" })).toBeDisabled();
    await artist.fill("Culture Shock (2)");
    await dialog.getByRole("combobox", { name: "Field", exact: true }).fill("albumartist_sort");
    await dialog.getByRole("button", { name: "Add field" }).click();
    await dialog
      .getByRole("combobox", { name: "albumartist_sort", exact: true })
      .fill("Shock, Culture");
    await dialog.getByRole("button", { name: "Remove field albumtype", exact: true }).click();
    await expect(dialog).toContainText("using the folder rules of final-move in hub-paths.yaml");
    await dialog.getByRole("checkbox", { name: "Move files to match" }).check();
    await dialog.getByRole("button", { name: "Edit and move" }).click();
    await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}/, { timeout: 30_000 });
    const runUrl = page.url();

    // LIBRARY-HUB-21a: every tag card says the folder moves on accept.
    await expect(page.getByTestId("waiting-review")).toBeVisible({ timeout: 30_000 });
    await page.getByTestId("waiting-review").getByRole("link").first().click();
    const cards = page.locator('[data-testid=queue-item][data-kind="changeset"]');
    await expect(cards).toHaveCount(2, { timeout: 30_000 });
    for (const card of await cards.all()) {
      await expect(card).toContainText("albumartist_sort");
      await expect(card).toContainText("albumtype");
      await expect(card.getByTestId("item-notice")).toHaveText(
        "Accepting also moves the album's folder to match the new tags (folder rules: final-move in hub-paths.yaml)",
      );
    }
    for (let left = 2; left > 0; left--) {
      await cards.first().getByRole("button", { name: "Accept", exact: true }).click();
      await expect(cards).toHaveCount(left - 1, { timeout: 30_000 });
    }

    // The folders moved; the run page lists old -> new.
    await page.goto(runUrl);
    await expect(page.getByTestId("step-move")).toContainText("succeeded", { timeout: 30_000 });
    const moved = page.getByTestId("moved-folder");
    await expect(moved).toHaveCount(2, { timeout: 30_000 });
    await expect(moved.first()).toContainText(`→ ${join(library, "Culture Shock (2)")}`);
    for (const name of ["Shock One", "Shock Two"]) {
      expect(existsSync(join(library, "Culture Shock (2)", name))).toBe(true);
      expect(existsSync(join(library, "Culture Shock", name))).toBe(false);
    }

    // Undo moves the files back before restoring the tags (LIBRARY-HUB-23).
    await page.getByRole("button", { name: "Undo this run" }).click();
    await page.getByRole("button", { name: "Undo", exact: true }).click();
    await expect(page.getByTestId("undo-report")).toContainText("Undone", { timeout: 30_000 });
    for (const name of ["Shock One", "Shock Two"]) {
      expect(existsSync(join(library, "Culture Shock", name))).toBe(true);
      expect(existsSync(join(library, "Culture Shock (2)", name))).toBe(false);
    }
  } finally {
    writeFileSync(profileYaml, original);
  }
});
