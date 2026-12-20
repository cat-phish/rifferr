import { Autocomplete, Button, Checkbox, Group, Modal, Stack, TextInput } from "@mantine/core";
import { useState } from "react";

/** "Set field" / "Delete field" on the selected rows (TAG-GRID-6). Values are literal. */
export function BulkEdit({
  mode,
  fields,
  matching,
  prefill,
  move,
  onClose,
  onApply,
}: {
  mode: "set" | "delete" | null;
  fields: string[];
  /** Every match is selected (LIBRARY-HUB-15): the edit starts a reviewed run on them. */
  matching: number | null;
  /** The value box's start for a field until the person types (TAG-GRID-6). */
  prefill: (field: string) => { value: string; placeholder?: string };
  /** "Move files to match" (LIBRARY-HUB-19): null hides it; `problem` disables it. */
  move: { rules: string; problem: string | null } | null;
  onClose: () => void;
  onApply: (field: string, value: string, move: boolean) => void;
}) {
  const [field, setField] = useState("");
  const [typed, setTyped] = useState<string | null>(null);
  const [moving, setMoving] = useState(false);
  const moveTicked = moving && move !== null && move.problem === null;
  const valid = /^[a-z_][a-z0-9_]*$/.test(field);
  const shared = prefill(field);
  const value = typed ?? shared.value;
  const close = () => {
    setField("");
    setTyped(null);
    setMoving(false);
    onClose();
  };
  return (
    <Modal
      opened={mode !== null}
      onClose={close}
      title={`${mode === "delete" ? "Delete" : "Set"} a field on ${
        matching === null ? "the selected rows" : `all ${String(matching)} matching`
      }`}
    >
      <Stack>
        <Autocomplete
          label="Field"
          data={fields}
          value={field}
          onChange={setField}
          error={field && !valid ? "a beets field name: lowercase letters, digits, _" : undefined}
        />
        {mode === "set" && (
          <TextInput
            label="Value"
            description="Literal text; templates belong in tag scripts"
            value={value}
            placeholder={typed === null ? shared.placeholder : undefined}
            onChange={(e) => {
              setTyped(e.currentTarget.value);
            }}
          />
        )}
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
          <Button variant="default" onClick={close}>
            Cancel
          </Button>
          <Button
            disabled={!valid}
            onClick={() => {
              onApply(field, value, moveTicked);
              setField("");
              setTyped(null);
              setMoving(false);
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
