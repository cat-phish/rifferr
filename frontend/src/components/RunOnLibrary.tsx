import {
  Alert,
  Button,
  Group,
  Modal,
  NumberInput,
  Stack,
  Switch,
  Text,
  TextInput,
} from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";
import { api, ok } from "../api/client";
import { useProfile, withProfile } from "../hooks/useProfile";

/** How many library albums a beets query matches (IN-PLACE-9), through the read-only
 * worker. `null` query: nothing to count yet. */
export function useMatchCount(query: string | null) {
  const { profile } = useProfile();
  const [debounced] = useDebouncedValue(query, 400);
  return useQuery({
    queryKey: ["match-count", profile, debounced],
    enabled: profile !== null && debounced !== null,
    retry: false,
    queryFn: async () =>
      ok(
        await api.GET("/api/profiles/{profile}/library", {
          params: {
            path: { profile: profile ?? "" },
            query: {
              query: debounced ?? "",
              scope: "album",
              limit: 1,
              include_items: false,
              include_art_hash: false,
            },
          },
        }),
      ).matched,
  });
}

/** "N albums match" for a query; nothing while it loads, "can't count" when the
 * read-only worker is unavailable. */
export function MatchCount({ query, limit }: { query: string | null; limit?: number }) {
  const count = useMatchCount(query);
  if (query === null) return null;
  let text: string | null = null;
  if (count.isError) text = "Can't count the matching albums right now.";
  else if (count.data !== undefined) {
    const n = count.data;
    text = `${String(n)} album${n === 1 ? "" : "s"} match`;
    if (limit !== undefined && n > limit) text += `; this run takes the first ${String(limit)}`;
    text += ".";
  }
  return text === null ? null : (
    <Text size="sm" c="dimmed" data-testid="match-count">
      {text}
    </Text>
  );
}

/** The per-script switch for "Run on library" (IN-PLACE-10), off by default. */
export function RunOnLibrarySwitch({ name, enabled }: { name: string; enabled: boolean }) {
  const { profile } = useProfile();
  const queryClient = useQueryClient();
  const toggle = useMutation({
    mutationFn: async (on: boolean) =>
      ok(
        await api.PUT("/api/profiles/{profile}/scripts/{name}/run-on-library", {
          params: { path: { profile: profile ?? "", name } },
          body: { enabled: on },
        }),
      ),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["scripts", profile] });
      await queryClient.invalidateQueries({ queryKey: ["script", profile, name] });
    },
  });
  return (
    <Stack gap={2}>
      <Switch
        size="xs"
        label="Run on library"
        checked={toggle.isPending ? toggle.variables : enabled}
        disabled={toggle.isPending}
        onChange={(e) => {
          toggle.mutate(e.currentTarget.checked);
        }}
        data-testid={`run-on-library-switch-${name}`}
      />
      {toggle.error && (
        <Text size="xs" c="red">
          {toggle.error.message}
        </Text>
      )}
    </Stack>
  );
}

/** "Run on library…": the script on library albums in place, every change to review. */
export function RunOnLibraryButton({ name }: { name: string }) {
  const { profile } = useProfile();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState<number>(200);
  const start = useMutation({
    mutationFn: async () =>
      ok(
        await api.POST("/api/profiles/{profile}/scripts/{name}/run-on-library", {
          params: { path: { profile: profile ?? "", name } },
          body: { query, limit, all: false },
        }),
      ),
    onSuccess: async (created) => {
      setOpen(false);
      await navigate(withProfile(`/runs/${created.id}`, profile));
    },
  });
  return (
    <>
      <Button
        size="compact-xs"
        variant="light"
        onClick={() => {
          start.reset();
          setOpen(true);
        }}
        data-testid={`run-on-library-${name}`}
      >
        Run on library…
      </Button>
      <Modal
        opened={open}
        onClose={() => {
          setOpen(false);
        }}
        title={`Run ${name} on the library`}
      >
        <Stack gap="sm">
          <Text size="sm">
            Runs the script on library albums where they are. Every change waits in review, one
            album at a time; nothing is written until you accept it.
          </Text>
          <TextInput
            label="Albums"
            description="A beets query; empty for every album"
            placeholder="albumartist:Bad Manners"
            value={query}
            onChange={(e) => {
              setQuery(e.currentTarget.value);
            }}
            data-testid="run-on-library-query"
          />
          <NumberInput
            label="At most"
            description="Albums in this run, oldest added first"
            min={1}
            max={10000}
            value={limit}
            onChange={(v) => {
              setLimit(typeof v === "number" ? v : Number.parseInt(v, 10) || 200);
            }}
          />
          <MatchCount query={query} limit={limit} />
          {start.error && <Alert color="red">{start.error.message}</Alert>}
          <Group justify="flex-end">
            <Button
              loading={start.isPending}
              onClick={() => {
                start.mutate();
              }}
              data-testid="run-on-library-start"
            >
              Start
            </Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}
