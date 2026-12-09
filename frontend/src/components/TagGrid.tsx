import {
  ActionIcon,
  Box,
  Button,
  Checkbox,
  Group,
  Popover,
  Stack,
  TagsInput,
  Text,
  TextInput,
  Tooltip,
} from "@mantine/core";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  memo,
  useCallback,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type Ref,
} from "react";
import { albumArt } from "../lib/covers";
import {
  ART_COLUMN,
  type AlbumSnapshot,
  type Edit,
  type FieldValue,
  MIN_WIDTH,
  type Pending,
  type Row,
  type Scope,
  albumRow,
  cellKey,
  deleteEdit,
  display,
  type FieldKinds,
  itemRow,
  setEdit,
  show,
} from "../lib/grid";
import { tc } from "../theme";

const ROW = 34;
const SELECT = 36;
const EXPAND = 32;

/** A conflict from apply: what the field holds now and what the user wanted (TAG-GRID-10). */
export interface CellConflict {
  current: FieldValue;
  wanted: Edit;
}

export interface GridProps {
  albums: AlbumSnapshot[];
  scope: Scope;
  columns: Record<Scope, string[]>;
  widths: Record<Scope, Record<string, number>>;
  defaultWidth: number;
  onResize: (scope: Scope, field: string, width: number) => void;
  expanded: Set<string>;
  onToggle: (albumId: string) => void;
  selected: Set<string>;
  onSelect: (rows: Row[], on: boolean) => void;
  pending: Pending;
  problems: Map<string, string>;
  conflicts: Map<string, CellConflict>;
  failures: Map<string, string>;
  busy: Set<string>;
  lists: Set<string>;
  onEdit: (row: Row, field: string, edit: Edit | null) => void;
  height?: number;
  /** For the art column (COVER-PICKER-16): thumbnails and "Change cover". */
  profile?: string;
  onChangeCover?: (row: Row) => void;
  /** Bumped after cover changes so thumbnails cache-bust without hashing art on every query. */
  artVersion?: number;
  /** Track counts per album id when album items are lazy-loaded on expand (LIBRARY-HUB-2). */
  itemCounts?: Record<string, number>;
  /** Album ids whose items are currently being fetched on expand. */
  loadingItems?: Set<string>;
  /** Display kinds of fields (TAG-GRID-16): durations show as m:ss. */
  kinds?: FieldKinds;
  /** Fields the backend also writes into the files as tags (FILE-TAGS-7). */
  fileTags?: readonly string[];
}

type Line =
  | { kind: "album"; row: Row; album: AlbumSnapshot }
  | { kind: "items"; album: AlbumSnapshot }
  | { kind: "loading"; album: AlbumSnapshot }
  | { kind: "item"; row: Row };

function lines(
  albums: AlbumSnapshot[],
  scope: Scope,
  expanded: Set<string>,
  loadingItems?: Set<string>,
): Line[] {
  const out: Line[] = [];
  for (const a of albums) {
    if (scope === "item") {
      for (const i of a.items ?? []) out.push({ kind: "item", row: itemRow(a, i) });
      continue;
    }
    out.push({ kind: "album", row: albumRow(a), album: a });
    if (expanded.has(a.id)) {
      const items = a.items ?? [];
      if (items.length === 0 && loadingItems?.has(a.id)) {
        out.push({ kind: "loading", album: a });
      } else {
        out.push({ kind: "items", album: a });
        for (const i of items) out.push({ kind: "item", row: itemRow(a, i) });
      }
    }
  }
  return out;
}

/**
 * The library as a virtualized grid (TAG-GRID-1, -4, -5): albums expand to their items,
 * cells edit in place into pending edits. Values are always text, never HTML (TAG-GRID-14).
 */
export function TagGrid(props: GridProps) {
  const { albums, scope, expanded, height = 520 } = props;
  const parent = useRef<HTMLDivElement>(null);
  const { loadingItems } = props;
  const all = useMemo(
    () => lines(albums, scope, expanded, loadingItems),
    [albums, scope, expanded, loadingItems],
  );
  const [target, setTarget] = useState<CellTarget | null>(null);
  const [resize, setResize] = useState<ColumnResize | null>(null);
  const widths = useMemo(
    () =>
      resize === null
        ? props.widths
        : {
            ...props.widths,
            [resize.scope]: { ...props.widths[resize.scope], [resize.field]: resize.width },
          },
    [props.widths, resize],
  );
  const openEditor = useCallback((anchor: HTMLElement, row: Row, field: string) => {
    setTarget({ anchor, row, field });
  }, []);
  // eslint-disable-next-line react-hooks/incompatible-library -- the virtualizer is meant to be used this way
  const virtualizer = useVirtualizer({
    count: all.length,
    getScrollElement: () => parent.current,
    estimateSize: () => ROW,
    overscan: 10,
  });
  const width = (s: Scope) =>
    SELECT +
    EXPAND +
    props.columns[s].reduce((sum, c) => sum + (widths[s][c] ?? props.defaultWidth), 0);
  const rows = useMemo(() => all.flatMap((l) => ("row" in l ? [l.row] : [])), [all]);
  const visible = virtualizer.getVirtualItems();
  const activeLine =
    target &&
    visible
      .map(({ index }) => all[index])
      .find((line) => line && "row" in line && line.row.key === target.row.key);
  const activeRow =
    target &&
    activeLine &&
    "row" in activeLine &&
    props.columns[activeLine.row.target.scope].includes(target.field) &&
    !props.busy.has(activeLine.row.key)
      ? activeLine.row
      : null;
  // The virtualizer can unmount the trigger while an editor is open.
  if (target && !activeRow) setTarget(null);
  const allSelected = rows.length > 0 && rows.every((r) => props.selected.has(r.key));

  return (
    <Box
      ref={parent}
      role="grid"
      aria-label="Library"
      aria-rowcount={all.length}
      data-testid="tag-grid"
      style={{
        height,
        overflow: "auto",
        border: "1px solid var(--mantine-color-default-border)",
        borderRadius: 4,
      }}
    >
      <div
        role="row"
        style={{
          display: "flex",
          position: "sticky",
          top: 0,
          zIndex: 2,
          minWidth: width(scope),
          background: "var(--mantine-color-body)",
          borderBottom: "1px solid var(--mantine-color-default-border)",
          fontWeight: 600,
          fontSize: 13,
        }}
      >
        <Cellbox w={SELECT}>
          <Checkbox
            size="xs"
            aria-label="Select all"
            checked={allSelected}
            onChange={(e) => {
              props.onSelect(rows, e.currentTarget.checked);
            }}
          />
        </Cellbox>
        <Cellbox w={EXPAND} />
        {props.columns[scope].map((c) => (
          <HeaderCell
            key={c}
            {...props}
            widths={widths}
            scope={scope}
            field={c}
            onPreview={setResize}
          />
        ))}
      </div>
      <div style={{ height: virtualizer.getTotalSize(), position: "relative" }}>
        {visible.map((v) => {
          const line = all[v.index];
          if (line === undefined) return null;
          const style = rowStyle(v.start);
          if (line.kind === "loading") {
            return (
              <div
                key={`l:${line.album.id}`}
                role="row"
                style={{
                  ...style,
                  minWidth: width("item"),
                  alignItems: "center",
                  paddingLeft: SELECT + EXPAND + 8,
                  color: "var(--mantine-color-dimmed)",
                }}
              >
                Loading tracks…
              </div>
            );
          }
          if (line.kind === "items") {
            return (
              <div
                key={`h:${line.album.id}`}
                role="row"
                style={{
                  ...style,
                  minWidth: width("item"),
                  fontWeight: 600,
                  color: "var(--mantine-color-dimmed)",
                }}
              >
                <Cellbox w={SELECT + EXPAND} />
                {props.columns.item.map((c) => (
                  <HeaderCell
                    key={c}
                    {...props}
                    widths={widths}
                    scope="item"
                    field={c}
                    onPreview={setResize}
                  />
                ))}
              </div>
            );
          }
          const s: Scope = line.row.target.scope;
          return (
            <GridRow
              key={line.row.key}
              line={line}
              start={v.start}
              minWidth={width(s)}
              indent={scope === "album" && s === "item"}
              {...props}
              widths={widths}
              onOpen={openEditor}
            />
          );
        })}
      </div>
      {target && activeRow && (
        <CellEditorPopover
          target={{ ...target, row: activeRow }}
          edit={props.pending[activeRow.key]?.changes[target.field]}
          problem={props.problems.get(cellKey(activeRow.key, target.field))}
          lists={props.lists}
          onEdit={props.onEdit}
          onClose={() => {
            setTarget(null);
          }}
        />
      )}
      {all.length === 0 && (
        <Text c="dimmed" size="sm" p="sm">
          Nothing matches.
        </Text>
      )}
    </Box>
  );
}

function Cellbox({ w, children }: { w: number; children?: React.ReactNode }) {
  return (
    <div
      style={{
        width: w,
        minWidth: w,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
      }}
    >
      {children}
    </div>
  );
}

type ColumnResize = { scope: Scope; field: string; width: number };

function HeaderCell({
  scope,
  field,
  onPreview,
  ...props
}: { scope: Scope; field: string; onPreview: (resize: ColumnResize | null) => void } & GridProps) {
  const w = props.widths[scope][field] ?? props.defaultWidth;
  const start = useRef<{ x: number; w: number } | null>(null);
  const resizedWidth = (origin: { x: number; w: number }, x: number) =>
    Math.round(Math.max(MIN_WIDTH, origin.w + x - origin.x));
  const reset = () => {
    start.current = null;
    onPreview(null);
  };
  return (
    <div
      role="columnheader"
      style={{
        width: w,
        minWidth: w,
        padding: "0 8px",
        display: "flex",
        alignItems: "center",
        position: "relative",
        fontFamily: "var(--mantine-font-family-monospace)",
      }}
    >
      <span
        style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
        title={
          props.fileTags?.includes(field)
            ? `${field}: also written to the files as a tag`
            : undefined
        }
      >
        {field === ART_COLUMN ? "Art" : field}
        {props.fileTags?.includes(field) && (
          <span aria-label="written to files" style={{ opacity: 0.6, marginLeft: 4 }}>
            ◆
          </span>
        )}
      </span>
      <div
        aria-hidden
        data-testid={`resize-${field}`}
        onPointerDown={(e) => {
          start.current = { x: e.clientX, w };
          try {
            e.currentTarget.setPointerCapture(e.pointerId);
          } catch {
            // jsdom and old browsers: resizing still follows the pointer over the handle
          }
        }}
        onPointerMove={(e) => {
          if (start.current === null) return;
          onPreview({ scope, field, width: resizedWidth(start.current, e.clientX) });
        }}
        onPointerUp={(e) => {
          if (start.current === null) return;
          const next = resizedWidth(start.current, e.clientX);
          if (next !== start.current.w) props.onResize(scope, field, next);
          reset();
        }}
        onPointerCancel={reset}
        onLostPointerCapture={() => {
          if (start.current !== null) reset();
        }}
        style={{
          position: "absolute",
          right: 0,
          top: 0,
          bottom: 0,
          width: 6,
          cursor: "col-resize",
          touchAction: "none",
        }}
      />
    </div>
  );
}

function rowStyle(start: number): React.CSSProperties {
  return {
    position: "absolute",
    top: 0,
    left: 0,
    height: ROW,
    transform: `translateY(${String(start)}px)`,
    display: "flex",
    fontSize: 13,
    borderBottom: "1px solid var(--mantine-color-default-border)",
  };
}

const GridRow = memo(function GridRow({
  line,
  start,
  minWidth,
  indent,
  onOpen,
  ...props
}: {
  line: Exclude<Line, { kind: "items" | "loading" }>;
  start: number;
  minWidth: number;
  indent: boolean;
  onOpen: OpenCell;
} & GridProps) {
  const { row } = line;
  const s = row.target.scope;
  const failure = props.failures.get(row.key);
  const rowProblem = props.problems.get(cellKey(row.key, ""));
  return (
    <div
      role="row"
      data-testid="grid-row"
      data-row={row.key}
      data-busy={props.busy.has(row.key) ? "true" : undefined}
      style={{
        ...rowStyle(start),
        minWidth,
        background: failure || rowProblem ? "var(--mantine-color-red-light)" : undefined,
        opacity: props.busy.has(row.key) ? 0.6 : undefined,
      }}
      title={failure ?? rowProblem}
    >
      <Cellbox w={indent ? SELECT + EXPAND / 2 : SELECT}>
        <Checkbox
          size="xs"
          aria-label={`Select ${row.key}`}
          checked={props.selected.has(row.key)}
          onChange={(e) => {
            props.onSelect([row], e.currentTarget.checked);
          }}
        />
      </Cellbox>
      <Cellbox w={indent ? EXPAND / 2 : EXPAND}>
        {line.kind === "album" &&
          ((line.album.items ?? []).length > 0 || (props.itemCounts?.[line.album.id] ?? 0) > 0) && (
            <ActionIcon
              size="sm"
              variant="subtle"
              aria-label={props.expanded.has(row.album) ? "Collapse" : "Expand"}
              aria-expanded={props.expanded.has(row.album)}
              onClick={() => {
                props.onToggle(row.album);
              }}
            >
              {props.expanded.has(row.album) ? "▾" : "▸"}
            </ActionIcon>
          )}
      </Cellbox>
      {props.columns[s].map((field) => {
        if (field === ART_COLUMN) {
          const sha = row.fields.art_sha256;
          const artpath = row.fields.artpath;
          const key =
            typeof sha === "string"
              ? sha
              : typeof artpath === "string" && artpath
                ? `${artpath}:${String(props.artVersion ?? 0)}`
                : "none";
          return <ArtCell key={`${field}:${key}`} row={row} {...props} />;
        }
        const key = cellKey(row.key, field);
        return (
          <FieldCell
            key={field}
            row={row}
            field={field}
            w={props.widths[s][field] ?? props.defaultWidth}
            edit={props.pending[row.key]?.changes[field]}
            problem={props.problems.get(key)}
            conflict={props.conflicts.get(key)}
            editable={!props.busy.has(row.key)}
            kind={props.kinds?.[field]}
            onOpen={onOpen}
          />
        );
      })}
    </div>
  );
});

/** The album's current art, loaded only for rows on screen that have art (COVER-PICKER-2,
 * -16, LIBRARY-HUB-3), and "Change cover". */
function ArtCell({ row, ...props }: { row: Row } & GridProps) {
  const w = props.widths[row.target.scope][ART_COLUMN] ?? props.defaultWidth;
  const [missing, setMissing] = useState(false);
  const album = row.target.scope === "album";
  const sha = row.fields.art_sha256;
  const artpath = row.fields.artpath;
  // Skip requesting /art when the snapshot already tells us the album has no cover (LIBRARY-HUB-3).
  const hasArt =
    typeof sha === "string" || (typeof artpath === "string" && artpath.trim().length > 0);
  // The sha (or artVersion) in the URL makes a changed cover a new image for the browser's cache.
  const version =
    typeof sha === "string"
      ? `&v=${sha.slice(0, 16)}`
      : props.artVersion
        ? `&v=${String(props.artVersion)}`
        : "";
  return (
    <div
      role="gridcell"
      data-testid="art-cell"
      data-field={ART_COLUMN}
      style={{
        width: w,
        minWidth: w,
        display: "flex",
        alignItems: "center",
        gap: 2,
        padding: "0 4px",
      }}
    >
      {album && props.profile !== undefined && hasArt && !missing && (
        <img
          src={albumArt(props.profile, row.album, true) + version}
          alt=""
          loading="lazy"
          width={28}
          height={28}
          style={{ objectFit: "cover", borderRadius: 2 }}
          onError={() => {
            setMissing(true);
          }}
        />
      )}
      {album && props.onChangeCover && (
        <Tooltip label="Change cover">
          <ActionIcon
            size="sm"
            variant="subtle"
            aria-label={`Change cover of ${show(row.fields.album) || row.album}`}
            onClick={() => {
              props.onChangeCover?.(row);
            }}
          >
            ✎
          </ActionIcon>
        </Tooltip>
      )}
    </div>
  );
}

export type OpenCell = (anchor: HTMLElement, row: Row, field: string) => void;
export type CellTarget = { anchor: HTMLElement; row: Row; field: string };

const FieldCell = memo(function FieldCell({
  row,
  field,
  w,
  edit,
  problem,
  conflict,
  editable,
  kind,
  onOpen,
}: {
  row: Row;
  field: string;
  w: number;
  edit: Edit | undefined;
  problem: string | undefined;
  conflict: CellConflict | undefined;
  editable: boolean;
  kind: "duration" | undefined;
  onOpen: OpenCell;
}) {
  const current = row.fields[field];
  const bg = problem
    ? "var(--mantine-color-red-light)"
    : conflict
      ? "var(--mantine-color-orange-light)"
      : edit
        ? "var(--mantine-color-yellow-light)"
        : undefined;
  return (
    <div
      role="gridcell"
      tabIndex={0}
      data-testid="cell"
      data-field={field}
      data-pending={edit ? "true" : undefined}
      data-problem={problem ? "true" : undefined}
      data-conflict={conflict ? "true" : undefined}
      aria-invalid={problem ? true : undefined}
      title={problem ?? (conflict ? `now ${show(conflict.current)}` : fullTitle(current, kind))}
      aria-haspopup={editable ? "dialog" : undefined}
      aria-expanded={editable ? false : undefined}
      onDoubleClick={(e) => {
        if (editable) onOpen(e.currentTarget, row, field);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter" && editable) {
          e.preventDefault();
          onOpen(e.currentTarget, row, field);
        }
      }}
      style={{
        width: w,
        minWidth: w,
        padding: "0 8px",
        display: "flex",
        alignItems: "center",
        overflow: "hidden",
        whiteSpace: "nowrap",
        textOverflow: "ellipsis",
        background: bg,
        cursor: editable ? "text" : undefined,
      }}
    >
      {edit ? (
        <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>
          <s style={{ opacity: 0.6 }}>{display(edit.old, kind) || "(none)"}</s> →{" "}
          <b>{edit.op === "delete" ? "(deleted)" : display(edit.new, kind) || "(empty)"}</b>
        </span>
      ) : conflict ? (
        <span>
          now <b>{display(conflict.current, kind) || "(none)"}</b>, you wanted{" "}
          <b>
            {conflict.wanted.op === "delete" ? "(deleted)" : display(conflict.wanted.new, kind)}
          </b>
        </span>
      ) : (
        <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>
          {display(current, kind)}
        </span>
      )}
    </div>
  );
});

export function CellEditorPopover({
  target,
  edit,
  problem,
  lists,
  before,
  onEdit,
  onClose,
}: {
  target: CellTarget;
  edit: Edit | undefined;
  problem?: string;
  lists: Set<string>;
  before?: FieldValue | null;
  onEdit: GridProps["onEdit"];
  onClose: () => void;
}) {
  const { anchor, row, field } = target;
  const close = () => {
    anchor.focus({ preventScroll: true });
    onClose();
  };

  return (
    <Popover
      key={cellKey(row.key, field)}
      opened
      position="bottom-start"
      withinPortal
      trapFocus
      closeOnEscape={false}
      onDismiss={onClose}
    >
      <Popover.Target>
        <EditorAnchor anchor={anchor} />
      </Popover.Target>
      <Popover.Dropdown
        onKeyDownCapture={(e) => {
          if (e.key !== "Escape" || e.nativeEvent.isComposing) return;
          e.preventDefault();
          e.stopPropagation();
          close();
        }}
      >
        <CellEditor
          row={row}
          field={field}
          edit={edit}
          problem={problem}
          isList={Array.isArray(row.fields[field]) || lists.has(field)}
          lists={lists}
          before={before}
          onDone={(next) => {
            onEdit(row, field, next);
            close();
          }}
          onCancel={close}
        />
      </Popover.Dropdown>
    </Popover>
  );
}

// Give Mantine the existing trigger without wrapping every cell in a Popover.Target.
function EditorAnchor({
  anchor,
  ref,
  id,
  "aria-controls": controls,
}: {
  anchor: HTMLElement;
  ref?: Ref<HTMLElement>;
  id?: string;
  "aria-controls"?: string;
}) {
  useImperativeHandle(ref, () => anchor, [anchor]);
  useLayoutEffect(() => {
    if (id) anchor.setAttribute("id", id);
    if (controls) anchor.setAttribute("aria-controls", controls);
    anchor.setAttribute("aria-expanded", "true");
    return () => {
      anchor.removeAttribute("id");
      anchor.removeAttribute("aria-controls");
      anchor.setAttribute("aria-expanded", "false");
    };
  }, [anchor, controls, id]);
  return null;
}

/** The cell's tooltip: for a duration also the stored seconds, which the editor shows. */
function fullTitle(current: FieldValue | undefined, kind: "duration" | undefined): string {
  const text = display(current, kind);
  return kind === undefined || text === show(current) ? text : `${text} (${show(current)} s)`;
}

function initialText(edit: Edit | undefined, current: FieldValue | undefined): string {
  if (edit?.op === "set") return Array.isArray(edit.new) ? "" : show(edit.new);
  return Array.isArray(current) ? "" : show(current);
}

function initialList(edit: Edit | undefined, current: FieldValue | undefined): string[] {
  const value = edit?.op === "set" ? edit.new : current;
  if (Array.isArray(value)) return value;
  return value === null || value === undefined || value === "" ? [] : [String(value)];
}

/** The in-place editor: text, or a list of entries for multi-value fields (TAG-GRID-5). */
function CellEditor({
  row,
  field,
  edit,
  problem,
  isList,
  lists,
  onDone,
  onCancel,
  before,
}: {
  row: Row;
  field: string;
  edit: Edit | undefined;
  problem: string | undefined;
  isList: boolean;
  lists: Set<string>;
  onDone: (edit: Edit | null) => void;
  onCancel: () => void;
  /** The value before this run, offered to fill in when it differs (REVIEW-14). */
  before?: FieldValue | null;
}) {
  const current = row.fields[field];
  const showBefore =
    before !== undefined && JSON.stringify(before ?? null) !== JSON.stringify(current ?? null);
  const was = show(before ?? null);
  const [text, setText] = useState(() => initialText(edit, current));
  const [entries, setEntries] = useState(() => initialList(edit, current));
  const commit = () => {
    if (isList) onDone({ op: "set", old: current ?? null, new: entries });
    else onDone(setEdit(row, field, text, lists));
  };
  return (
    <Stack gap="xs" w={280} data-testid="cell-editor">
      <Text size="xs" c="dimmed" ff="monospace">
        {field}
      </Text>
      {isList ? (
        <TagsInput
          aria-label={`${field} entries`}
          data-autofocus
          value={entries}
          onChange={setEntries}
          splitChars={[]}
          acceptValueOnBlur
          clearable
          description="One value per entry; press Enter to add one"
        />
      ) : (
        <TextInput
          aria-label={`${field} value`}
          data-autofocus
          value={text}
          onChange={(e) => {
            setText(e.currentTarget.value);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              commit();
            }
          }}
        />
      )}
      {showBefore && (
        <Group gap="xs" wrap="nowrap" justify="space-between" data-testid="cell-editor-before">
          <Text size="xs" c="dimmed" style={{ wordBreak: "break-word" }}>
            Before this run: {was === "" ? "(empty)" : was}
          </Text>
          <Button
            size="compact-xs"
            variant="light"
            onClick={() => {
              setText(initialText(undefined, before ?? null));
              setEntries(initialList(undefined, before ?? null));
            }}
          >
            Use this value
          </Button>
        </Group>
      )}
      {problem && (
        <Text size="xs" style={{ color: tc("danger") }}>
          {problem}
        </Text>
      )}
      <Group gap="xs" justify="space-between">
        <Group gap="xs">
          <Button size="xs" onClick={commit}>
            Done
          </Button>
          <Button size="xs" variant="default" onClick={onCancel}>
            Cancel
          </Button>
        </Group>
        <Group gap="xs">
          {edit !== undefined && (
            <Tooltip label="Discard this pending edit">
              <Button
                size="xs"
                variant="subtle"
                onClick={() => {
                  onDone(null);
                }}
              >
                Revert
              </Button>
            </Tooltip>
          )}
          {current !== undefined && current !== null && (
            <Button
              size="xs"
              variant="subtle"
              color="red"
              onClick={() => {
                onDone(deleteEdit(row, field));
              }}
            >
              Delete field
            </Button>
          )}
        </Group>
      </Group>
    </Stack>
  );
}
