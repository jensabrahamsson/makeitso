"""Pure parser and checker for project REQUIREMENTS.md files.

Standard library only; no imports from jstack_cli.
"""

import re

_ID_PATTERN = r"(?:REQ|R)[-_]?[0-9]+(?:[A-Za-z]+|(?:\.[0-9]+)+)?"
_ID_RE = re.compile(_ID_PATTERN)
_FULL_ID_RE = re.compile(r"^" + _ID_PATTERN + r"$")
_MD_LINK_RE = re.compile(r"^\[([^\[\]]+)\]\((?:[^()\n]|\([^()\n]*\))+\)$")

_OPEN_FENCE_BACKTICK_RE = re.compile(r"^[ ]{0,3}(`{3,})([^`]*)$")
_OPEN_FENCE_TILDE_RE = re.compile(r"^[ ]{0,3}(~{3,})(.*)$")
_HEADING_RE = re.compile(r"^[ ]{0,3}(#{1,6})[ \t]+(.*)$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.*)$")
_SEP_CELL_RE = re.compile(r"^:?-{1,}:?$")

_IGNORED_SECTIONS = frozenset({
    "non-goals",
    "non goals",
    "out of scope",
    "change history",
    "changelog",
    "history",
    "open questions",
    "reserved decisions",
})


def _strip_md_wrappers(text):
    """Strip surrounding whitespace and Markdown bold or backtick markers."""
    s = text.strip()
    start = 0
    end = len(s)
    while True:
        while start < end and s[start].isspace():
            start += 1
        while end > start and s[end - 1].isspace():
            end -= 1
        length = end - start
        if length >= 4 and (
            (s.startswith("**", start) and s.endswith("**", start, end))
            or (s.startswith("__", start) and s.endswith("__", start, end))
        ):
            start += 2
            end -= 2
        elif length >= 2 and s[start] == "`" and s[end - 1] == "`":
            start += 1
            end -= 1
        else:
            break
    return s[start:end]


def _strip_trailing_hashes(text):
    """Strip optional CommonMark closing '#' sequence from an ATX heading body."""
    s = text.rstrip(" \t")
    trimmed = s.rstrip("#")
    if trimmed != s and (not trimmed or trimmed[-1] in (" ", "\t")):
        return trimmed.rstrip(" \t")
    return text


def _find_comment_start(line, pos):
    """Find the index of the next '<!--' outside inline code spans, or -1."""
    n = len(line)
    i = pos
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n and line[i + 1] == "`":
            i += 2
            continue
        if ch == "`":
            j = i
            while j < n and line[j] == "`":
                j += 1
            tick_len = j - i
            k = j
            closed_at = -1
            while k < n:
                if line[k] == "`":
                    m = k
                    while m < n and line[m] == "`":
                        m += 1
                    if m - k == tick_len:
                        closed_at = m
                        break
                    k = m
                else:
                    k += 1
            i = closed_at if closed_at != -1 else j
            continue
        if line.startswith("<!--", i):
            return i
        i += 1
    return -1


def _visible_lines(text):
    """Return lines outside fenced code blocks and HTML comments."""
    lines = []
    fence = None
    in_comment = False
    for raw_line in text.splitlines():
        if fence is not None:
            fchar, flen = fence
            leading_len = len(raw_line) - len(raw_line.lstrip(" "))
            rest = raw_line[leading_len:].rstrip(" \t")
            if (
                leading_len <= 3
                and len(rest) >= flen
                and all(ch == fchar for ch in rest)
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
                start = _find_comment_start(raw_line, pos)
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


def _extract_table_id(cell):
    """Return a requirement ID from a table first cell, or None."""
    s = cell.strip()
    # Allow bold wrappers around a link, e.g. **[REQ-12](url)**,
    # without unwrapping links inside inline code (`[REQ-12](url)`).
    while len(s) >= 4 and (
        (s.startswith("**") and s.endswith("**"))
        or (s.startswith("__") and s.endswith("__"))
    ):
        s = s[2:-2].strip()
    link = _MD_LINK_RE.fullmatch(s)
    if link:
        candidate = _strip_md_wrappers(link.group(1))
    else:
        candidate = _strip_md_wrappers(cell)
    return candidate if _FULL_ID_RE.fullmatch(candidate) else None


def _extract_leading_id(rest):
    """Return a leading requirement ID from a list item or heading body, or None."""
    s = rest.lstrip()
    opened = []
    pos = 0
    if s.startswith("`"):
        opened.append("`")
        pos = 1
        if s.startswith(("**", "__"), pos):
            opened.append(s[pos : pos + 2])
            pos += 2
    elif s.startswith(("**", "__")):
        opened.append(s[:2])
        pos = 2
        if s.startswith("`", pos):
            opened.append("`")
            pos += 1
    m = _ID_RE.match(s, pos)
    if not m:
        return None
    pos = m.end()
    while opened:
        expected = opened[-1]
        if s.startswith(expected, pos):
            pos += len(expected)
            opened.pop()
        elif pos < len(s) and s[pos] in (":", ".") and s.startswith(expected, pos + 1):
            pos += 1 + len(expected)
            opened.pop()
        else:
            break
    if opened:
        if len(opened) != 1 or opened[0] not in ("**", "__") or opened[0] not in s[pos:]:
            return None
    n = len(s)
    if pos < n:
        ch = s[pos]
        if not (
            ch.isspace()
            or ch in ":;()"
            or (ch == "." and (pos + 1 == n or s[pos + 1].isspace()))
        ):
            return None
    return m.group(0)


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
    lines = _visible_lines(text.removeprefix("\ufeff"))
    result = {}
    in_table = False
    priority_col = None
    ignored_level = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if in_table:
            if (
                not line.strip()
                or "|" not in line
                or _HEADING_RE.match(line)
                or _LIST_ITEM_RE.match(line)
            ):
                in_table = False
                priority_col = None
            else:
                if ignored_level is None:
                    cells = _split_table_row(line)
                    if cells:
                        first = _extract_table_id(cells[0])
                        if first is not None:
                            prio = None
                            if priority_col is not None and priority_col < len(cells):
                                raw_prio = _strip_md_wrappers(cells[priority_col]).lower()
                                if raw_prio not in ("", "-", "–", "—"):
                                    prio = raw_prio
                            _record(result, first, prio)
                i += 1
                continue
        hm = _HEADING_RE.match(line)
        if hm:
            level = len(hm.group(1))
            rest = _strip_trailing_hashes(hm.group(2))
            title = " ".join(_strip_md_wrappers(rest).split()).lower()
            if ignored_level is not None and level <= ignored_level:
                ignored_level = None
            if title in _IGNORED_SECTIONS:
                if ignored_level is None:
                    ignored_level = level
            elif ignored_level is None:
                req_id = _extract_leading_id(rest)
                if req_id is not None:
                    _record(result, req_id, None)
            i += 1
            continue
        if ignored_level is not None:
            i += 1
            continue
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
                shown = repr(entry) if not entry or not entry.strip() else entry
                errors.append(
                    "%s: traces_to unknown requirement %s (known: %s)"
                    % (tid, shown, known_label)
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
