import { Autocomplete, Button, Group, Modal, Stack, TextInput } from "@mantine/core";
import { useState } from "react";

/** "Set field" / "Delete field" on the selected rows (TAG-GRID-6). Values are literal. */
export function BulkEdit({
  mode,
  fields,
  matching,
  prefill,
  onClose,
  onApply,
}: {
  mode: "set" | "delete" | null;
  fields: string[];
  /** Every match is selected (LIBRARY-HUB-15): the edit starts a reviewed run on them. */
  matching: number | null;
  /** The value box's start for a field until the person types (TAG-GRID-6). */
  prefill: (field: string) => { value: string; placeholder?: string };
  onClose: () => void;
  onApply: (field: string, value: string) => void;
}) {
  const [field, setField] = useState("");
  const [typed, setTyped] = useState<string | null>(null);
  const valid = /^[a-z_][a-z0-9_]*$/.test(field);
  const shared = prefill(field);
  const value = typed ?? shared.value;
  const close = () => {
    setField("");
    setTyped(null);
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
        <Group justify="end">
          <Button variant="default" onClick={close}>
            Cancel
          </Button>
          <Button
            disabled={!valid}
            onClick={() => {
              onApply(field, value);
              setField("");
              setTyped(null);
            }}
          >
            {matching === null ? "Add pending edits" : "Start run (changes wait in review)"}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}
