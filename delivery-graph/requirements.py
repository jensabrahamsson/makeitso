"""Pure parser and checker for project REQUIREMENTS.md files.

Standard library only; no imports from jstack_cli.
"""

import re

_ID_PATTERN = r"(?:REQ|R)[-_]?\d+(?:[A-Za-z]+|(?:\.\d+)+)?"
_FULL_ID_RE = re.compile(r"^" + _ID_PATTERN + r"$")
_LEADING_ID_RE = re.compile(
    r"^(?P<open>\*\*`|`\*\*|__`|`__|\*\*|__|`)?"
    r"(?P<id>" + _ID_PATTERN + r")"
    r"(?P<trail>:)?"
    r"(?P<close>`\*\*|\*\*`|`__|__`|\*\*|__|`)?"
    r"(?=$|[\s:;,\)—–\(]|\.(?=$|\s))"
)

_OPEN_FENCE_BACKTICK_RE = re.compile(r"^\s{0,3}(`{3,})([^`]*)$")
_OPEN_FENCE_TILDE_RE = re.compile(r"^\s{0,3}(~{3,})(.*)$")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_TRAILING_HASHES_RE = re.compile(r"\s+#+\s*$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
_SEP_CELL_RE = re.compile(r"^:?-{1,}:?$")


def _strip_md_wrappers(text):
    """Strip surrounding whitespace and Markdown bold or backtick markers."""
    s = text.strip()
    while True:
        if len(s) >= 4 and (
            (s.startswith("**") and s.endswith("**"))
            or (s.startswith("__") and s.endswith("__"))
        ):
            s = s[2:-2].strip()
        elif len(s) >= 2 and s.startswith("`") and s.endswith("`"):
            s = s[1:-1].strip()
        else:
            break
    return s


def _visible_lines(text):
    """Return lines outside fenced code blocks and HTML comments."""
    lines = []
    fence = None
    in_comment = False
    for raw_line in text.splitlines():
        if fence is not None:
            fchar, flen = fence
            stripped = raw_line.strip()
            leading = raw_line[: len(raw_line) - len(raw_line.lstrip())]
            if (
                len(stripped) >= flen
                and all(ch == fchar for ch in stripped)
                and "\t" not in leading
                and len(leading) <= 3
            ):
                fence = None
            continue
        if not in_comment:
            m = _OPEN_FENCE_BACKTICK_RE.match(raw_line) or _OPEN_FENCE_TILDE_RE.match(raw_line)
            if m:
                marker = m.group(1)
                fence = (marker[0], len(marker))
                continue
        pos = 0
        parts = []
        n = len(raw_line)
        while pos < n:
            if in_comment:
                end = raw_line.find("-->", pos)
                if end == -1:
                    pos = n
                else:
                    in_comment = False
                    pos = end + 3
            else:
                start = raw_line.find("<!--", pos)
                if start == -1:
                    parts.append(raw_line[pos:])
                    pos = n
                else:
                    parts.append(raw_line[pos:start])
                    in_comment = True
                    pos = start + 4
        cleaned = "".join(parts)
        if cleaned and not in_comment and raw_line != cleaned:
            m = _OPEN_FENCE_BACKTICK_RE.match(cleaned) or _OPEN_FENCE_TILDE_RE.match(cleaned)
            if m:
                marker = m.group(1)
                fence = (marker[0], len(marker))
                continue
        # Only preserve genuine blank lines so commented-out rows do not split tables.
        if raw_line.strip() == "" and not in_comment:
            lines.append("")
        elif cleaned.strip() != "":
            lines.append(cleaned)
    return lines


def _split_table_row(line):
    """Split a Markdown pipe table row into stripped cell strings."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = []
    cur = []
    in_code = False
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and not in_code:
            cur.append(s[i : i + 2])
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
            cur.append(ch)
        elif ch == "|" and not in_code:
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    return cells


def _is_separator_row(line):
    """True when line is a Markdown table header separator row."""
    if "|" not in line:
        return False
    cells = _split_table_row(line)
    return bool(cells) and all(_SEP_CELL_RE.match(cell) for cell in cells)


def _extract_leading_id(rest):
    """Return a leading requirement ID from a list item or heading body, or None."""
    s = rest.lstrip()
    m = _LEADING_ID_RE.match(s)
    if not m:
        return None
    opened = m.group("open")
    closed = m.group("close")
    if closed is not None:
        if opened is None or closed != opened[::-1]:
            return None
    elif opened is not None:
        if opened not in ("**", "__") or opened not in s[m.end():]:
            return None
    return m.group("id")


def _record(mapping, req_id, priority):
    if req_id not in mapping:
        mapping[req_id] = priority
    elif mapping[req_id] is None and priority is not None:
        mapping[req_id] = priority


def parse(text):
    """Parse requirement definitions from REQUIREMENTS.md text.

    Returns an ordered dict mapping requirement ID -> lowercase priority
    string, or None when priority is not stated.
    """
    if not isinstance(text, str):
        return {}
    lines = _visible_lines(text)
    result = {}
    in_table = False
    priority_col = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if i + 1 < len(lines) and "|" in line and _is_separator_row(lines[i + 1]):
            headers = _split_table_row(line)
            priority_col = None
            for idx, col in enumerate(headers):
                if _strip_md_wrappers(col).lower() == "priority":
                    priority_col = idx
                    break
            in_table = True
            i += 2
            continue
        if in_table:
            if not line.strip() or "|" not in line or _HEADING_RE.match(line):
                in_table = False
                priority_col = None
            else:
                cells = _split_table_row(line)
                if cells:
                    first = _strip_md_wrappers(cells[0])
                    if _FULL_ID_RE.fullmatch(first):
                        prio = None
                        if priority_col is not None and priority_col < len(cells):
                            raw_prio = _strip_md_wrappers(cells[priority_col]).lower()
                            if raw_prio not in ("", "-", "—"):
                                prio = raw_prio
                        _record(result, first, prio)
                i += 1
                continue
        m = _HEADING_RE.match(line)
        if m:
            rest = _TRAILING_HASHES_RE.sub("", m.group(1))
            req_id = _extract_leading_id(rest)
            if req_id is not None:
                _record(result, req_id, None)
            i += 1
            continue
        m = _LIST_ITEM_RE.match(line)
        if m:
            req_id = _extract_leading_id(m.group(1))
            if req_id is not None:
                _record(result, req_id, None)
            i += 1
            continue
        i += 1
    return result


def check(graph, ids):
    """Check task `traces_to` references against defined requirement IDs.

    Returns (errors, warnings):
    - errors: one entry per traces_to entry that is not in `ids`
    - warnings: one entry per uncovered requirement whose priority is `must`
      or not stated (None); no uncovered warnings when the graph has no tasks
    """
    errors = []
    warnings = []
    if not isinstance(graph, dict):
        return errors, warnings
    tasks = graph.get("tasks")
    if not isinstance(tasks, list):
        return errors, warnings
    known = ids if isinstance(ids, dict) else {}
    known_label = ", ".join(known.keys()) if known else "none"
    covered = set()
    has_tasks = False
    for task in tasks:
        if not isinstance(task, dict):
            continue
        has_tasks = True
        raw_id = task.get("id")
        tid = raw_id if isinstance(raw_id, str) and raw_id else "?"
        traces = task.get("traces_to")
        if not isinstance(traces, list):
            continue
        for entry in traces:
            if not isinstance(entry, str):
                continue
            if entry in known:
                covered.add(entry)
            else:
                errors.append(
                    "%s: traces_to unknown requirement %s (known: %s)"
                    % (tid, entry, known_label)
                )
    if has_tasks:
        for req_id, priority in known.items():
            if req_id in covered:
                continue
            if priority is None or priority == "must":
                reason = "priority must" if priority == "must" else "no priority stated"
                warnings.append(
                    "%s: requirement has no task tracing to it (%s)"
                    % (req_id, reason)
                )
    return errors, warnings
