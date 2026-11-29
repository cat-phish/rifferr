import { Button, Group } from "@mantine/core";
import type { components } from "../api/schema";
import { type SearchLinkQuery, searchLinkUrl } from "../lib/covers";

type SearchLink = components["schemas"]["SearchLink"];

/** "Search <name>" buttons, each a plain link filled from `query` that opens a new tab;
 * Rifferr never fetches it (F-SEARCH-LINKS SEARCH-LINKS-1, -4). */
export function SearchLinks({
  links,
  query,
}: {
  links: readonly SearchLink[] | undefined;
  query: SearchLinkQuery;
}) {
  if (!links || links.length === 0) return null;
  return (
    <Group gap={4} data-testid="search-links">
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
