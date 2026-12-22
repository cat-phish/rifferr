import {
  Autocomplete,
  Button,
  Checkbox,
  Group,
  Modal,
  Stack,
  Text,
  Box,
  SegmentedControl,
} from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../api/client";
import { sameValue } from "../lib/format";
import {
  pendingValue,
  populatedFields,
  show,
  type Pending,
  type Row,
  type Scope,
} from "../lib/grid";
import { FieldInput, inputKind } from "./FieldInput";

type Value = string | string[];
export type BulkChanges = { set: Record<string, Value> | null; delete: string[] | null };
const storageKey = "rifferr.edit.fields";
const validName = (field: string) => /^[a-z_][a-z0-9_]*$/.test(field);

export function BulkEdit({
  mode,
  profile,
  scope,
  query,
  columns,
  lists,
  fields,
  rows,
  pending,
  matching,
  move,
  onClose,
  onApply,
}: {
  mode: "set" | "delete";
  profile: string;
  scope: Scope;
  query: string;
  columns: string[];
  lists: Set<string>;
  fields: string[];
  rows: Row[];
  pending: Pending;
  matching: string | null;
  move: { rules: string; problem: string | null } | null;
  onClose: () => void;
  onApply: (changes: BulkChanges, move: boolean) => void;
}) {
  const [field, setField] = useState("");
  const [added, setAdded] = useState<string[]>([]);
  const [view, setView] = useState(() =>
    localStorage.getItem(storageKey) === "all" ? "all" : "grid",
  );
  const [changes, setChanges] = useState(new Map<string, Value | null>());
  const [moving, setMoving] = useState(false);
  const moveTicked = moving && move !== null && move.problem === null;
  const editing = mode === "set";
  const lookup = useQuery({
    queryKey: ["library-fields", profile, scope, query],
    enabled: editing && matching !== null,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/library/fields", {
          params: { path: { profile }, query: { query, scope } },
          signal,
        }),
      ),
  });
  const kinds = new Map(Object.entries(lookup.data ?? {}));
  const populated = matching === null ? populatedFields(rows, pending) : [...kinds.keys()].sort();
  const visible = new Set([
    ...(view === "grid" ? columns : populated),
    ...added,
    ...changes.keys(),
  ]);
  const work = editing ? changes : new Map([[field, null]]);
  const sets = [...work].filter((pair): pair is [string, Value] => pair[1] !== null);
  const deleted = [...work].filter(([, v]) => v === null).map(([name]) => name);
  const valid = editing ? changes.size > 0 && changes.size <= 50 : validName(field);
  function renderField(name: string) {
    const values = rows.map((row) => pendingValue(row, pending, name));
    const sample = values.find((v) => v !== null);
    const kind =
      (matching === null ? undefined : kinds.get(name)) ??
      (sample === undefined && lists.has(name) ? "list" : inputKind(sample));
    const placeholder =
      matching !== null
        ? "(not loaded)"
        : values.some((v) => !sameValue(v, values[0]))
          ? "(several values)"
          : undefined;
    const initial =
      kind === "list"
        ? !placeholder && Array.isArray(sample)
          ? sample
          : []
        : placeholder
          ? ""
          : show(sample);
    const change = changes.get(name);
    function update(value: Value | null | undefined) {
      const next = new Map(changes);
      if (value === undefined || (!placeholder && sameValue(value, initial))) next.delete(name);
      else next.set(name, value);
      setChanges(next);
    }
    return (
      <Group key={name} align="end" gap="xs" wrap="nowrap">
        <Box flex={1} miw={0}>
          {change === null ? (
            <Text size="sm">{name} (removed)</Text>
          ) : (
            <FieldInput
              profile={profile}
              scope={scope}
              field={name}
              kind={kind}
              value={change ?? initial}
              placeholder={change === undefined ? placeholder : undefined}
              onChange={update}
            />
          )}
        </Box>
        {change !== undefined && (
          <Button
            size="compact-xs"
            variant="subtle"
            aria-label={`Reset ${name}`}
            onClick={() => {
              update(undefined);
            }}
          >
            Reset
          </Button>
        )}
        {change !== null && (
          <Button
            size="compact-xs"
            color="red"
            variant="subtle"
            aria-label={`Remove field ${name}`}
            onClick={() => {
              update(null);
            }}
          >
            Remove field
          </Button>
        )}
      </Group>
    );
  }
  return (
    <Modal
      opened
      size="lg"
      onClose={onClose}
      title={`${editing ? "Edit" : "Delete a field on"} ${matching === null ? "the selected rows" : `all ${matching}`}`}
    >
      <Stack>
        {editing && (
          <SegmentedControl
            value={view}
            data={[
              { value: "grid", label: "Grid columns" },
              { value: "all", label: "All fields with a value" },
            ]}
            onChange={(next) => {
              setView(next);
              localStorage.setItem(storageKey, next);
            }}
          />
        )}
        <Group align="end">
          <Autocomplete
            flex={1}
            label="Field"
            data={[...new Set([...fields, ...populated])]}
            value={field}
            onChange={setField}
            error={
              field && !validName(field)
                ? "a beets field name: lowercase letters, digits, _"
                : undefined
            }
          />
          {editing && (
            <Button
              disabled={!validName(field) || visible.has(field)}
              onClick={() => {
                setAdded([...added, field]);
                setField("");
              }}
            >
              Add field
            </Button>
          )}
        </Group>
        {editing && matching !== null && lookup.isLoading && <Text>Loading matching fields…</Text>}
        {editing && matching !== null && lookup.isError && (
          <Text c="red">{lookup.error.message}</Text>
        )}
        {editing && [...visible].filter(validName).map(renderField)}
        {changes.size > 50 && <Text c="red">Change at most 50 fields at once.</Text>}
        {move !== null && (
          <Checkbox
            label="Move files to match"
            data-testid="bulk-move"
            checked={moveTicked}
            disabled={move.problem !== null}
            description={
              move.problem ??
              `Folders move automatically, using the folder rules of ${move.rules}, as soon as you accept the tag change.`
            }
            onChange={(e) => {
              setMoving(e.currentTarget.checked);
            }}
          />
        )}
        <Group justify="end">
          <Button variant="default" onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={!valid}
            onClick={() => {
              onApply(
                {
                  set: sets.length ? Object.fromEntries(sets) : null,
                  delete: deleted.length ? deleted : null,
                },
                moveTicked,
              );
            }}
          >
            {moveTicked
              ? "Edit and move"
              : matching === null
                ? "Add pending edits"
                : "Start run (changes wait in review)"}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}
