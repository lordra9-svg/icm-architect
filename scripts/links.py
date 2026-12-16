#!/usr/bin/env python3
"""List every relative link and input path that does not resolve. Exit 1 if there are any.

Copy to _tools/ in a workspace and run from anywhere:
    python -I _tools/links.py [ROOT] [--skip FOLDER ...] [--graph FILE]
ROOT defaults to the folder that holds _tools/. Standard library only.

Checks every .md file outside dot-folders, node_modules/, _archive/, _templates/, raw/ and any
folder named with --skip:
  - markdown links [text](path), .md paths in consumes: / produces: frontmatter, and import
    lines such as @AGENTS.md (the one-line pointers CLAUDE.md and GEMINI.md hold).
    Web links, #anchors, {placeholders} and [[wikilinks]] are not checked.
  - backticked paths in list items under an Inputs heading, relative to the file or to ROOT.
    A reference (every-run) input must exist; any other input passes if its folder exists,
    since this run's output may not be made yet.
Fenced code blocks are skipped. Inside a git repository, untracked files that git ignores are
left out too. Repository-location overrides (GIT_DIR, GIT_WORK_TREE, ...) are ignored so the scan
targets ROOT, and an explicit GIT_INDEX_FILE is honored only when it lies inside ROOT (named on
stderr).

--graph FILE also writes the graph it walked, one JSON object per line: first the root (relative
to FILE), then each file (path, type, title, description, tags) and each link between .md files.
Git-ignored untracked files are omitted from the graph and listed on stderr. viz.py draws it.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

SKIP = {"node_modules", "_archive", "_templates", "raw"}
LINK = re.compile(r"\[[^\]]*\]\((<[^>]+>|[^)\s]+)\)")
TICK = re.compile(r"`([^`\s]+)`")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
LINK_KEYS = re.compile(r"^(?:consumes|produces):\s*(.+)$", re.M)
IMPORT = re.compile(r"^@(\S+\.md)\s*$")
FENCE = re.compile(r"(`{3,}|~{3,})(.*)")


def front_matter(text):
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[3:end], text[end + 4:]
    return "", text


def field(front, name):
    m = re.search(rf"^{name}:\s*(.+)$", front, re.M)
    if not m:
        return ""
    v = m.group(1).strip()
    if v[:1] not in "\"'":
        v = re.split(r"\s+#", v, maxsplit=1)[0]  # drop a YAML comment
    if len(v) > 1 and v[0] == v[-1] == '"':
        try:
            return json.loads(v)  # YAML double quotes allow \u escapes
        except ValueError:
            return v[1:-1]
    return v[1:-1] if len(v) > 1 and v[0] == v[-1] == "'" else v


def lines_outside_fences(body):
    fence = None
    for line in body.splitlines():
        match = FENCE.match(line.lstrip())
        if fence is not None:
            if match and match[1].startswith(fence) and not match[2].strip():
                fence = None
            continue
        if match and (match[1][0] == "~" or "`" not in match[2]):
            fence = match[1]
        else:
            yield line


def git_path():
    """The git executable. On Windows, skip the current directory so a workspace git.exe cannot run."""
    if os.name != "nt":
        return "git"
    exe = "git.exe"
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder or not os.path.isabs(folder):
            continue
        candidate = os.path.join(folder, exe)
        if os.path.isfile(candidate):
            return candidate
    return None


def inside_root(root, path):
    """True when path resolves inside root; used to accept only a workspace's own alternate index."""
    try:
        root_real = os.path.realpath(root)
        path_real = os.path.realpath(path)
    except OSError:
        return False
    return path_real.startswith(root_real + os.sep)


def git_ignored(root, files):
    """The files git ignores and does not track. Empty outside a git repository or without git."""
    if not files:
        return set()
    git = git_path()
    if not git:  # no absolute PATH entry holds git: check every file rather than run a bare name
        return set()
    names = b"\0".join(os.fsencode(f.relative_to(root).as_posix()) for f in files) + b"\0"
    drop = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX")
    env = {k: v for k, v in os.environ.items() if k not in drop}
    index = os.environ.get("GIT_INDEX_FILE")
    if index and inside_root(root, index):
        print(f"note: using GIT_INDEX_FILE={index} for git ignore checks", file=sys.stderr)
    else:
        env.pop("GIT_INDEX_FILE", None)
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    try:
        r = subprocess.run([git, "-C", str(root), "check-ignore", "-z", "--stdin"],
                           input=names, capture_output=True, env=env)
    except OSError:  # git not installed
        return set()
    if r.returncode not in (0, 1):  # 128: not a git repository
        return set()
    return {root / n for n in os.fsdecode(r.stdout).split("\0") if n}


def looks_like_path(s):
    if any(c in s for c in "{}<>*?|") or re.match(r"^[a-z]+:", s):
        return False
    return "/" in s or bool(re.search(r"\.\w{1,5}$", s))


def main():
    parser = argparse.ArgumentParser(
        usage="%(prog)s [ROOT] [--skip FOLDER ...] [--graph FILE]",
        description="Check that relative links and Inputs paths resolve.")
    parser.add_argument("root", nargs="?", metavar="ROOT",
                        help="folder to scan; defaults to the folder that holds _tools/")
    parser.add_argument("--skip", action="append", default=[], metavar="FOLDER",
                        help="folder name to skip (may be repeated)")
    parser.add_argument("--graph", metavar="FILE",
                        help="write the walked graph to FILE, one JSON object per line")
    opts = parser.parse_args()
    skip, graph_out = set(SKIP), (Path(opts.graph).resolve() if opts.graph else None)
    skip.update(opts.skip)
    if opts.root is None:
        root = Path(__file__).resolve().parent.parent
    else:
        root = Path(opts.root).resolve()
        if not root.is_dir():
            parser.error(f"ROOT is not an existing directory: {opts.root}")

    files = sorted(f for f in root.rglob("*.md")
                   if not any(p.startswith(".") or p in skip for p in f.relative_to(root).parts[:-1]))
    ignored = git_ignored(root, files)
    files = [f for f in files if f not in ignored]
    if graph_out and ignored:
        skipped = ", ".join(sorted(f.relative_to(root).as_posix() for f in ignored))
        print(f"warning: {len(ignored)} git-ignored untracked file(s) omitted from the graph: {skipped}",
              file=sys.stderr)
    broken, nodes, edges, checked = [], [], [], 0

    def link(f, rel, target):
        nonlocal checked
        if re.match(r"^[a-z]+:", target) or target.startswith("#") or "{" in target:
            return  # web link, anchor, or a template's {placeholder}
        checked += 1
        path = (f.parent / urllib.parse.unquote(target.split("#")[0])).resolve()
        if not path.exists():
            broken.append(f"{rel}: {target}")
        elif path.suffix == ".md" and path != f.resolve():
            try:
                edges.append((rel, Path(os.path.relpath(path, root)).as_posix()))
            except ValueError:  # another drive
                pass

    for f in files:
        rel = f.relative_to(root).as_posix()
        front, body = front_matter(f.read_text(encoding="utf-8-sig", errors="replace"))
        for m in LINK_KEYS.finditer(front):
            for target in re.findall(r"[^\s\[\],\"']+\.md\b", m.group(1)):
                link(f, rel, target)
        title = field(front, "title")
        in_inputs = False
        for line in lines_outside_fences(body):
            h = HEADING.match(line)
            if h:
                in_inputs = h.group(2).strip().lower() == "inputs"
                title = title or (h.group(2) if h.group(1) == "#" else "")
            imp = IMPORT.match(line.strip())
            if imp and not re.match(r"^(~|/|[A-Za-z]:)", imp.group(1)):  # home or absolute paths aren't the tree's
                link(f, rel, imp.group(1))
            for m in LINK.finditer(line):
                link(f, rel, m.group(1)[1:-1] if m.group(1).startswith("<") else m.group(1))
            if in_inputs and re.match(r"\s*[-*]\s", line):
                strict = "reference" in line.lower()  # every-run inputs must already exist
                for m in TICK.finditer(line):
                    p = m.group(1)
                    if not looks_like_path(p):
                        continue
                    checked += 1
                    hits = [(f.parent / p).resolve(), (root / p).resolve()]
                    if not any(h.exists() or (not strict and h.parent.is_dir()) for h in hits):
                        broken.append(f"{rel}: input `{p}`")
        nodes.append({"node": rel, "type": field(front, "type"), "title": title or f.stem,
                      "description": field(front, "description"), "tags": field(front, "tags")})

    if graph_out:
        try:
            where = Path(os.path.relpath(root, graph_out.parent)).as_posix()
        except ValueError:  # another drive
            where = root.as_posix()
        with graph_out.open("w", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps({"root": where}) + "\n")
            for n in nodes:
                out.write(json.dumps(n, ensure_ascii=False) + "\n")
            for a, b in dict.fromkeys(edges):
                out.write(json.dumps({"edge": [a, b]}, ensure_ascii=False) + "\n")

    for b in broken:
        print(b)
    print(f"{len(files)} files, {checked} links and inputs checked, {len(broken)} broken")
    sys.exit(1 if broken else 0)


if __name__ == "__main__":
    main()
