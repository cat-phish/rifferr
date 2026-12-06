import { Stack, Tabs, Text, Title } from "@mantine/core";
import { useState } from "react";
import { useSearchParams } from "react-router";
import type { ProfileSummary } from "../api/types";
import { LibraryActions } from "../components/LibraryActions";
import { LibraryBrowse } from "../components/LibraryBrowse";
import { LibraryOverview } from "../components/LibraryOverview";
import { useProfile } from "../hooks/useProfile";
import type { Scope } from "../lib/grid";

export { GRID_DELAY_MS } from "../components/LibraryBrowse";

type LibraryTab = "overview" | "browse" | "actions";

function initialTab(params: URLSearchParams): LibraryTab {
  const explicit = params.get("tab");
  if (explicit === "overview" || explicit === "browse" || explicit === "actions") return explicit;
  // Direct links with a query (e.g. RetryAlbum, saved query bookmarks) open Browse directly.
  if (params.get("query")) return "browse";
  return "overview";
}

/** The Library hub (F-TAG-GRID, F-LIBRARY-HUB): Overview (default), Browse & Edit, Actions. */
export function LibraryPage() {
  const { profile, profiles } = useProfile();
  if (profile === null) return <Text c="dimmed">Choose a profile.</Text>;
  const summary = profiles.find((p) => p.name === profile);
  return <LibraryHub key={profile} profile={profile} summary={summary} />;
}

function LibraryHub({
  profile,
  summary,
}: {
  profile: string;
  summary: ProfileSummary | undefined;
}) {
  const [params, setParams] = useSearchParams();
  const tab = initialTab(params);
  const urlQuery = params.get("query") ?? "";
  const urlScope: Scope = params.get("scope") === "item" ? "item" : "album";
  const [prevUrl, setPrevUrl] = useState({ query: urlQuery, scope: urlScope });
  const [query, setQuery] = useState(urlQuery);
  const [scope, setScope] = useState<Scope>(urlScope);

  if (prevUrl.query !== urlQuery || prevUrl.scope !== urlScope) {
    setPrevUrl({ query: urlQuery, scope: urlScope });
    setQuery(urlQuery);
    setScope(urlScope);
  }

  const switchTab = (next: LibraryTab) => {
    const updated = new URLSearchParams(params);
    updated.set("tab", next);
    setParams(updated, { replace: false });
  };

  const openBrowse = (nextQuery: string, nextScope: Scope = "album") => {
    setQuery(nextQuery);
    setScope(nextScope);
    const updated = new URLSearchParams(params);
    updated.set("tab", "browse");
    if (nextQuery) updated.set("query", nextQuery);
    else updated.delete("query");
    if (nextScope === "item") updated.set("scope", "item");
    else updated.delete("scope");
    setParams(updated, { replace: false });
  };

  return (
    <Stack>
      <Title order={2}>Library</Title>
      <Tabs
        value={tab}
        onChange={(v) => {
          if (v === "overview" || v === "browse" || v === "actions") switchTab(v);
        }}
      >
        <Tabs.List mb="md">
          <Tabs.Tab value="overview" data-testid="tab-overview">
            Overview
          </Tabs.Tab>
          <Tabs.Tab value="browse" data-testid="tab-browse">
            Browse &amp; Edit
          </Tabs.Tab>
          <Tabs.Tab value="actions" data-testid="tab-actions">
            Actions
          </Tabs.Tab>
        </Tabs.List>

        <Tabs.Panel value="overview">
          {tab === "overview" && (
            <LibraryOverview
              profile={profile}
              onBrowse={openBrowse}
              onOpenActions={() => {
                switchTab("actions");
              }}
            />
          )}
        </Tabs.Panel>

        <Tabs.Panel value="browse">
          {tab === "browse" && (
            <LibraryBrowse
              profile={profile}
              summary={summary}
              query={query}
              scope={scope}
              onQueryChange={setQuery}
              onScopeChange={setScope}
            />
          )}
        </Tabs.Panel>

        <Tabs.Panel value="actions">
          {tab === "actions" && <LibraryActions profile={profile} onBrowse={openBrowse} />}
        </Tabs.Panel>
      </Tabs>
    </Stack>
  );
}
