export function basename(path: string): string {
  return path.replace(/\/+$/, "").split("/").pop() ?? path;
}

export function dirname(path: string): string {
  const cut = path.lastIndexOf("/");
  return cut <= 0 ? "/" : path.slice(0, cut);
}

/** The deepest folder holding every one of ``paths`` (files). */
export function commonDir(paths: readonly string[]): string {
  return commonPathDir(paths.map(dirname));
}

/** The deepest directory shared by the given directories. */
export function commonPathDir(dirs: readonly string[]): string {
  if (dirs.length === 0) return "";
  let parts = (dirs[0] ?? "").split("/");
  for (const d of dirs.slice(1)) {
    const other = d.split("/");
    let n = 0;
    while (n < parts.length && n < other.length && parts[n] === other[n]) n += 1;
    parts = parts.slice(0, n);
  }
  return parts.join("/") || "/";
}

/** ``path`` relative to ``dir``, or the whole path when it isn't below it. */
export function relative(path: string, dir: string): string {
  const prefix = dir.endsWith("/") ? dir : `${dir}/`;
  return path.startsWith(prefix) ? path.slice(prefix.length) : path;
}
