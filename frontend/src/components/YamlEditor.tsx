import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import { yaml } from "@codemirror/lang-yaml";
import {
  HighlightStyle,
  bracketMatching,
  defaultHighlightStyle,
  syntaxHighlighting,
} from "@codemirror/language";
import { type Diagnostic, lintGutter, setDiagnostics } from "@codemirror/lint";
import { EditorState, type Text } from "@codemirror/state";
import {
  EditorView,
  drawSelection,
  highlightActiveLine,
  keymap,
  lineNumbers,
} from "@codemirror/view";
import { useEffect, useRef } from "react";
import type { WorkflowError } from "../api/types";
import { codeColor } from "../theme";

/** Server errors as editor diagnostics: 1-based line and column (WORKFLOW-EDIT-10). An
 * error without a line, or past the end, gets no marker; the list below shows it. */
export function diagnostics(doc: Text, errors: WorkflowError[]): Diagnostic[] {
  const out: Diagnostic[] = [];
  for (const e of errors) {
    if (e.line === null || e.line === undefined || e.line < 1 || e.line > doc.lines) continue;
    const line = doc.line(e.line);
    const col = e.column ?? 1;
    const from = Math.min(line.from + Math.max(col - 1, 0), line.to);
    // Underline from the column to the end of the line, at least one character.
    const to = from < line.to ? line.to : Math.min(from + 1, doc.length);
    out.push({ from, to, severity: "error", message: e.message });
  }
  return out;
}

/** CodeMirror's default highlighting with each color swapped for a light/dark variable. */
export const highlight = HighlightStyle.define(
  defaultHighlightStyle.specs.map((s) =>
    typeof s.color === "string" ? { ...s, color: codeColor(s.color) } : s,
  ),
);

const theme = EditorView.theme({
  "&": {
    border: "1px solid var(--mantine-color-default-border)",
    borderRadius: "var(--mantine-radius-sm)",
    fontSize: "13px",
    backgroundColor: "var(--mantine-color-body)",
    color: "var(--mantine-color-text)",
  },
  ".cm-content": { fontFamily: "var(--mantine-font-family-monospace)", minHeight: "24rem" },
  ".cm-gutters": {
    backgroundColor: "var(--mantine-color-default)",
    color: "var(--mantine-color-dimmed)",
    borderRight: "1px solid var(--mantine-color-default-border)",
  },
  ".cm-activeLine": { backgroundColor: "var(--mantine-color-default-hover)" },
  "&.cm-focused": { outline: "2px solid var(--mantine-primary-color-filled)" },
});

/** CodeMirror 6 YAML editor. ``value`` seeds it and replaces the text only when it
 * differs from what the editor holds (a reload); typing flows out through ``onChange``. */
export function YamlEditor({
  value,
  onChange,
  errors,
  label,
}: {
  value: string;
  onChange: (text: string) => void;
  errors: WorkflowError[];
  label: string;
}) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const change = useRef(onChange);
  useEffect(() => {
    change.current = onChange;
  }, [onChange]);

  useEffect(() => {
    if (host.current === null) return;
    const v = new EditorView({
      parent: host.current,
      state: EditorState.create({
        doc: value,
        extensions: [
          lineNumbers(),
          lintGutter(),
          history(),
          drawSelection(),
          highlightActiveLine(),
          bracketMatching(),
          syntaxHighlighting(highlight),
          yaml(),
          keymap.of([...defaultKeymap, ...historyKeymap, indentWithTab]),
          EditorView.contentAttributes.of({ "aria-label": label }),
          EditorView.updateListener.of((u) => {
            if (u.docChanged) change.current(u.state.doc.toString());
          }),
          theme,
        ],
      }),
    });
    view.current = v;
    return () => {
      v.destroy();
      view.current = null;
    };
    // The editor is created once; later values arrive through the effect below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const v = view.current;
    if (v === null || v.state.doc.toString() === value) return;
    v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: value } });
  }, [value]);

  useEffect(() => {
    const v = view.current;
    if (v === null) return;
    v.dispatch(setDiagnostics(v.state, diagnostics(v.state.doc, errors)));
  }, [errors]);

  return <div ref={host} data-testid="yaml-editor" />;
}
