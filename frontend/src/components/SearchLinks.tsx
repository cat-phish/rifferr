import { Button, Group, Text } from "@mantine/core";
import type { components } from "../api/schema";
import { type SearchLinkQuery, searchLinkUrl } from "../lib/covers";

type SearchLink = components["schemas"]["SearchLink"];
type SearchLinkGroup = components["schemas"]["SearchLinkGroup"];

/** "Search <name>" buttons, each a plain link filled from `query` that opens a new tab;
 * Rifferr never fetches it (F-SEARCH-LINKS SEARCH-LINKS-1, -4). */
export function SearchLinks({
  links,
  query,
  label,
}: {
  links: readonly SearchLink[] | undefined;
  query: SearchLinkQuery;
  label?: string;
}) {
  if (!links || links.length === 0) return null;
  return (
    <Group gap={4} wrap="wrap" data-testid="search-links">
      {label && (
        <Text size="xs" c="dimmed">
          {label}:
        </Text>
      )}
      {links.map((link) => (
        <Button
          key={link.name}
          component="a"
          href={searchLinkUrl(link.url, query)}
          target="_blank"
          rel="noopener noreferrer"
          size="compact-xs"
          variant="subtle"
          data-testid="search-link"
        >
          Search {link.name}
        </Button>
      ))}
    </Group>
  );
}

/** One labelled row of search buttons per link list, in the step's order
 * (F-REVIEW-POLISH REVIEW-POLISH-4). */
export function SearchLinkGroups({
  groups,
  query,
}: {
  groups: readonly SearchLinkGroup[] | undefined;
  query: SearchLinkQuery;
}) {
  if (!groups?.length) return null;
  return groups.map((g) => (
    <SearchLinks
      key={g.name}
      links={g.links}
      query={query}
      label={g.name.charAt(0).toUpperCase() + g.name.slice(1)}
    />
  ));
}
