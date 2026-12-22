import { expect, test } from "@playwright/test";

test("ALBUM_EDIT_5 FIELD_SUGGEST_5 TAG_GRID_15 READ_ORDER_8 library grid: query, expand, edit, check, apply, undo", async ({
  page,
}) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  await page.goto(`/auth/exchange?token=${token}`);
  await page.getByRole("navigation").getByRole("link", { name: "Library" }).click();
  await expect(page.getByRole("heading", { name: "Library" })).toBeVisible();
  await expect(page.getByTestId("library-overview")).toBeVisible({ timeout: 30_000 });
  await page.getByTestId("tab-browse").click();

  // The query runs in the read-only worker against the real beets library.
  await page.getByRole("textbox", { name: "Query" }).fill("'album:Preview Sessions'");
  const rows = page.getByTestId("grid-row");
  await expect(rows).toHaveCount(1, { timeout: 30_000 });
  const album = rows.first();
  await expect(album).toContainText("Preview Sessions");

  await album.getByRole("button", { name: "Expand" }).click();
  await expect(rows.nth(1)).toHaveAttribute("data-row", /^item:/);

  const artist = album.locator('[data-testid=cell][data-field="albumartist"]');
  const originalArtist = await artist.textContent();
  await artist.dblclick();
  const artistInput = page.getByRole("combobox", { name: "albumartist value" });
  await artistInput.fill("ulture");
  await expect(page.getByRole("option", { name: "Culture Shock" })).toBeVisible();
  await artistInput.press("ArrowDown");
  await artistInput.press("Enter");
  await expect(artistInput).toHaveValue("Culture Shock");
  await expect(artist).not.toHaveAttribute("data-pending", "true");
  await page.getByRole("button", { name: "Done", exact: true }).click();
  await expect(artist).toHaveAttribute("data-pending", "true");

  const year = album.locator('[data-testid=cell][data-field="year"]');
  const before = (await year.textContent())?.trim() ?? "";
  const wanted = before === "1987" ? "1988" : "1987";
  await album.getByRole("checkbox").check();
  await page.getByRole("button", { name: "Edit…" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("combobox", { name: "albumartist", exact: true })).toHaveValue(
    "Culture Shock",
  );
  await dialog.getByRole("textbox", { name: "year", exact: true }).fill(wanted);
  await dialog.getByRole("button", { name: "Add pending edits" }).click();
  await expect(year).toHaveAttribute("data-pending", "true");
  await expect(year).toContainText(`→ ${wanted}`);

  // Checked by the server, then applied through the journal.
  const apply = page.getByRole("button", { name: "Apply" });
  await expect(apply).toBeEnabled({ timeout: 15_000 });
  await apply.click();
  await expect(page.getByTestId("notice")).toContainText("Edits applied.", { timeout: 30_000 });
  await expect(year).toHaveText(wanted, { timeout: 15_000 });
  await expect(year).not.toHaveAttribute("data-pending", "true");

  const edit = page.getByTestId("recent-edit").first();
  await expect(edit).toContainText("year");
  await expect(edit).toContainText("applied");
  await edit.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByTestId("undo-result").first()).toContainText("Undone.", {
    timeout: 30_000,
  });
  await expect(artist).toHaveText(originalArtist ?? "");
  await expect(year).toHaveText(before, { timeout: 15_000 });
  await expect(edit).toContainText("undone");
});

test("LIBRARY_HUB_13 letter bar narrows the real beets query by album artist initial", async ({
  page,
}) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  await page.goto(`/auth/exchange?token=${token}`);
  await page.getByRole("navigation").getByRole("link", { name: "Library" }).click();
  await expect(page.getByTestId("library-overview")).toBeVisible({ timeout: 30_000 });
  await page.getByTestId("tab-browse").click();

  await page.getByRole("textbox", { name: "Query" }).fill("'album:Preview Sessions'");
  const rows = page.getByTestId("grid-row");
  await expect(rows).toHaveCount(1, { timeout: 30_000 });
  const artist =
    (await rows.first().locator('[data-testid=cell][data-field="albumartist"]').textContent()) ??
    "";
  const initial = artist.trim().replace(/^The /i, "").charAt(0).toUpperCase();
  const other = initial === "Q" ? "X" : "Q";

  const bar = page.getByRole("toolbar", { name: "Album artist initial" });
  await bar.getByRole("button", { name: other, exact: true }).click();
  await expect(rows).toHaveCount(0, { timeout: 30_000 });
  await bar.getByRole("button", { name: initial, exact: true }).click();
  await expect(rows).toHaveCount(1, { timeout: 30_000 });
  await bar.getByRole("button", { name: "Clear" }).click();
  await expect(rows).toHaveCount(1, { timeout: 30_000 });
  await expect(page.getByRole("textbox", { name: "Query" })).toHaveValue(
    "'album:Preview Sessions'",
  );
});

test("ALBUM_EDIT_2 ALBUM_EDIT_5 all matching tracks start one review run", async ({ page }) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  // Exercise real pagination with a small fixture library.
  await page.route("**/api/profiles/main/library?*", async (route) => {
    const url = new URL(route.request().url());
    url.searchParams.set("limit", "1");
    await route.continue({ url: url.href });
  });
  await page.goto(`/auth/exchange?token=${token}`);
  await page.getByRole("navigation").getByRole("link", { name: "Library" }).click();
  await page.getByTestId("tab-browse").click();
  await page.getByText("Items", { exact: true }).click();
  await page.getByRole("textbox", { name: "Query" }).fill("'album:Preview Sessions'");
  const rows = page.getByTestId("grid-row");
  await expect(rows.first()).toContainText("Preview Sessions", { timeout: 30000 });
  await page.getByRole("checkbox", { name: "Select all" }).check();
  await page.getByTestId("select-all-matching").getByRole("button").click();
  await page.getByRole("button", { name: "Edit…" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByText("All fields with a value").click();
  const title = dialog.getByRole("combobox", { name: "title", exact: true });
  await expect(title).toHaveAttribute("placeholder", "(not loaded)");
  await title.fill("New track title");
  await dialog.getByRole("button", { name: "Start run (changes wait in review)" }).click();
  await page.getByTestId("waiting-review").getByRole("link").first().click({ timeout: 30000 });
  const card = page
    .locator('[data-testid=queue-item][data-kind="changeset"]')
    .filter({ hasText: "New track title" });
  await expect(card).toHaveCount(1);
  await card.getByRole("button", { name: "Reject", exact: true }).click();
  await expect(card).toHaveCount(0);
});
