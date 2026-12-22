import { Autocomplete, type OptionsFilter, TagsInput, TextInput } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../api/client";
import type { FieldValue, Scope } from "../lib/grid";

// The server already matched Unicode text using casefold.
const matched: OptionsFilter = ({ options }) => options;

export function inputKind(value: FieldValue | undefined) {
  if (typeof value === "number") return "number";
  if (typeof value === "boolean") return "boolean";
  return Array.isArray(value) ? "list" : "text";
}

type Props = {
  profile: string;
  scope: Scope;
  field: string;
  kind?: "text" | "list" | "number" | "date" | "boolean";
  value: string | string[];
  onChange: (next: string | string[]) => void;
  placeholder?: string;
  cell?: boolean;
  learns?: boolean;
};

/** Free entry with profile suggestions. The parent owns submission (FIELD-SUGGEST-4..6). */
export function FieldInput({
  profile,
  scope,
  field,
  kind = "text",
  value,
  onChange,
  placeholder,
  cell,
  learns,
}: Props) {
  const [focused, setFocused] = useState(false);
  const [entry, setEntry] = useState("");
  const q = Array.isArray(value) ? entry : value;
  const [debounced] = useDebouncedValue(q, 150);
  const suggest = kind === "list" || kind === "text";
  const { data } = useQuery({
    queryKey: ["field-values", profile, scope, field, q],
    enabled: suggest && focused && q === debounced,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/library/values", {
          params: { path: { profile }, query: { field, scope, q } },
          signal,
        }),
      ),
    retry: false,
  });
  const common = cell
    ? {
        "aria-label": `${field} ${Array.isArray(value) ? "entries" : "value"}`,
        "data-autofocus": true,
      }
    : { label: field, size: "xs", placeholder };
  const options = {
    filter: matched,
    data: data ? [...new Set([...data.rule_values, ...data.values])] : [],
    onFocus: () => {
      setFocused(true);
    },
    onBlur: () => {
      setFocused(false);
    },
    comboboxProps: { withinPortal: !cell },
  };
  const help = learns ? "New values are remembered when you apply." : undefined;
  if (Array.isArray(value)) {
    return (
      <TagsInput
        {...common}
        {...options}
        value={value}
        onChange={onChange}
        searchValue={entry}
        onSearchChange={setEntry}
        splitChars={[]}
        acceptValueOnBlur
        clearable
        description={help ?? "One value per entry; press Enter to add one"}
      />
    );
  }
  if (!suggest)
    return (
      <TextInput
        {...common}
        value={value}
        onChange={(e) => {
          onChange(e.currentTarget.value);
        }}
      />
    );
  return (
    <Autocomplete {...common} {...options} value={value} onChange={onChange} description={help} />
  );
}
