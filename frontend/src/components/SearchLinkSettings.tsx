/** Parts of the Settings page's Search links section (F-SEARCH-LINKS SEARCH-LINKS-8 to -10,
 * -15): one card per link list and the album search-name card. */
import {
  Badge,
  Button,
  Card,
  Code,
  Group,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { type ReactNode, useState } from "react";
import type { components } from "../api/schema";

type S = components["schemas"];
type FieldErrors = Record<string, string>;

export type SearchLink = S["SearchLink"];
export interface LinkList {
  links: SearchLink[];
  /** Follows the built-in entries; saving removes its key (SEARCH-LINKS-9). */
  default: boolean;
  builtin: boolean;
}
export interface LinkValues {
  covers: LinkList;
  choices: Record<string, LinkList>;
  album_strip: string[];
}

export function LinkListCard({
  title,
  description,
  list,
  saved,
  errorPrefix,
  errors,
  onChange,
  onDelete,
}: {
  title: string;
  description: ReactNode;
  list: LinkList;
  saved: LinkList | undefined;
  errorPrefix: string;
  errors: FieldErrors;
  onChange: (next: LinkList) => void;
  onDelete?: () => void;
}) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  // Restored but not saved yet: the built-in entries come back from the server on save.
  const restoring = list.default && !saved?.default;
  const own = (links: SearchLink[]) => {
    onChange({ ...list, links, default: false });
  };
  const dup = list.links.some((l) => l.name === name.trim());
  const listError = errors[`${errorPrefix}.links`];
  return (
    <Card withBorder data-testid="search-link-list" data-list={title}>
      <Stack gap="xs">
        <Group gap="xs">
          <Title order={5}>{title}</Title>
          {list.default && (
            <Badge size="xs" variant="light" data-testid="search-links-default">
              default
            </Badge>
          )}
        </Group>
        <Text size="sm" c="dimmed">
          {description}
        </Text>
        {restoring ? (
          <Text size="sm">The built-in entries come back when you save.</Text>
        ) : list.links.length === 0 ? (
          <Text size="sm" c="dimmed">
            No links: these cards show no search buttons.
          </Text>
        ) : (
          <Table withRowBorders={false} verticalSpacing={2}>
            <Table.Tbody>
              {list.links.map((link, i) => {
                const at = (f: string) => errors[`${errorPrefix}.links.${String(i)}.${f}`];
                const edit = (next: Partial<SearchLink>) => {
                  own(list.links.map((l, j) => (j === i ? { ...l, ...next } : l)));
                };
                const move = (by: number) => {
                  const next = [...list.links];
                  const [moved] = next.splice(i, 1);
                  if (moved) next.splice(i + by, 0, moved);
                  own(next);
                };
                return (
                  // By position: editing the name must not remount the row and lose focus.
                  <Table.Tr key={i} data-testid="search-link-entry">
                    <Table.Td w={180}>
                      <TextInput
                        size="xs"
                        aria-label={`Name of link ${String(i + 1)}`}
                        value={link.name}
                        maxLength={40}
                        error={at("name")}
                        onChange={(ev) => {
                          edit({ name: ev.currentTarget.value });
                        }}
                      />
                    </Table.Td>
                    <Table.Td>
                      <TextInput
                        size="xs"
                        aria-label={`URL of ${link.name || `link ${String(i + 1)}`}`}
                        value={link.url}
                        error={at("url")}
                        onChange={(ev) => {
                          edit({ url: ev.currentTarget.value });
                        }}
                      />
                    </Table.Td>
                    <Table.Td w={170}>
                      <Group gap={2} wrap="nowrap">
                        <Button
                          size="compact-xs"
                          variant="subtle"
                          aria-label={`Move ${link.name} up`}
                          disabled={i === 0}
                          onClick={() => {
                            move(-1);
                          }}
                        >
                          ↑
                        </Button>
                        <Button
                          size="compact-xs"
                          variant="subtle"
                          aria-label={`Move ${link.name} down`}
                          disabled={i === list.links.length - 1}
                          onClick={() => {
                            move(1);
                          }}
                        >
                          ↓
                        </Button>
                        <Button
                          size="compact-xs"
                          variant="subtle"
                          color="red"
                          aria-label={`Remove ${link.name}`}
                          onClick={() => {
                            own(list.links.filter((_, j) => j !== i));
                          }}
                        >
                          Remove
                        </Button>
                      </Group>
                    </Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
        )}
        {listError && (
          <Text size="xs" c="red">
            {listError}
          </Text>
        )}
        <Group align="flex-end" gap="xs">
          <TextInput
            label="Name"
            size="xs"
            value={name}
            maxLength={40}
            error={dup ? "There is a link with this name" : null}
            onChange={(ev) => {
              setName(ev.currentTarget.value);
            }}
          />
          <TextInput
            label="URL template"
            size="xs"
            placeholder="https://example.com/search?q={artist}"
            style={{ flex: 1 }}
            value={url}
            onChange={(ev) => {
              setUrl(ev.currentTarget.value);
            }}
          />
          <Button
            size="xs"
            variant="default"
            disabled={name.trim() === "" || url.trim() === "" || dup}
            onClick={() => {
              own([...(restoring ? [] : list.links), { name: name.trim(), url: url.trim() }]);
              setName("");
              setUrl("");
            }}
          >
            Add
          </Button>
        </Group>
        <Group gap="xs">
          {list.builtin && !list.default && (
            <Button
              size="xs"
              variant="subtle"
              onClick={() => {
                onChange(saved?.default ? saved : { ...list, default: true });
              }}
            >
              Restore defaults
            </Button>
          )}
          {onDelete && (
            <Button size="xs" variant="subtle" color="red" onClick={onDelete}>
              Delete list
            </Button>
          )}
        </Group>
      </Stack>
    </Card>
  );
}

/** `search.album_strip` and the patterns read from workflow actions (SEARCH-LINKS-11 to -15).
 * Only the manual list is edited and saved; the derived list is read again on every load. */
export function AlbumStripCard({
  strip,
  derived,
  errors,
  onChange,
}: {
  strip: string[];
  derived: S["DerivedPattern"][];
  errors: FieldErrors;
  onChange: (next: string[]) => void;
}) {
  const [draft, setDraft] = useState("");
  return (
    <Card withBorder data-testid="album-strip">
      <Stack gap="xs">
        <Title order={5}>Album search name</Title>
        <Text size="sm" c="dimmed">
          Search links and cover searches use the album name without these patterns, for example
          &ldquo;Abbey Road&rdquo; for &ldquo;Abbey Road (Vinyl)&rdquo;. The album tag is not
          changed. Your regular expressions run first, then the ones read from workflow actions.
        </Text>
        {strip.map((pattern, i) => (
          <Group key={i} gap="xs" align="flex-start">
            <TextInput
              aria-label={`Pattern ${String(i + 1)}`}
              style={{ flex: 1 }}
              value={pattern}
              error={errors[`album_strip.${String(i)}`]}
              onChange={(ev) => {
                onChange(strip.map((p, j) => (j === i ? ev.currentTarget.value : p)));
              }}
            />
            <Button
              variant="default"
              onClick={() => {
                onChange(strip.filter((_, j) => j !== i));
              }}
            >
              Remove
            </Button>
          </Group>
        ))}
        <Group gap="xs" align="flex-end">
          <TextInput
            label="New pattern"
            placeholder="\s*\(Deluxe.*\)$"
            style={{ flex: 1 }}
            value={draft}
            onChange={(ev) => {
              setDraft(ev.currentTarget.value);
            }}
          />
          <Button
            variant="default"
            disabled={draft === ""}
            onClick={() => {
              onChange([...strip, draft]);
              setDraft("");
            }}
          >
            Add pattern
          </Button>
        </Group>
        <Text size="sm" fw={500}>
          Read from workflow actions
        </Text>
        {derived.length === 0 ? (
          <Text size="sm" c="dimmed">
            No workflow action adds text to the album name.
          </Text>
        ) : (
          <Table data-testid="derived-patterns">
            <Table.Tbody>
              {derived.map((d) => (
                <Table.Tr key={d.source}>
                  <Table.Td>{d.source}</Table.Td>
                  <Table.Td>
                    <Code>{d.template}</Code>
                  </Table.Td>
                  <Table.Td>
                    {d.pattern ? (
                      <Code>{d.pattern}</Code>
                    ) : (
                      <Badge color="gray" variant="light" title={d.reason ?? undefined}>
                        not derived: {d.reason}
                      </Badge>
                    )}
                  </Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        )}
      </Stack>
    </Card>
  );
}
