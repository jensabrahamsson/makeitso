"""Pure parser and checker for project REQUIREMENTS.md files, and the
requirement status derivation used by `makeitso requirements`.

Standard library only; no imports from jstack_cli. The proof checks that
the status needs (verification coverage, landing, containment) are passed
in as callables by the caller.
"""

import re
from dataclasses import dataclass
from typing import Callable, Optional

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


# --------------------------------------------------------------------------
# Requirement status (B2). Derived on every run from the graph and the proof
# checks the caller supplies; never stored in the plan and never edited.
# A requirement is shown as landed or verified only with proof. When in
# doubt, the weaker status is shown and the reason names what is missing.
# --------------------------------------------------------------------------

NOT_STARTED = "not started"
IN_PROGRESS = "in progress"
UNVERIFIED = "unverified"
VERIFIED = "verified"
LANDED = "landed"
STATUS_ORDER = (NOT_STARTED, IN_PROGRESS, UNVERIFIED, VERIFIED, LANDED)

_FULL_SHA_RE = re.compile(r"[0-9a-fA-F]{40}")
_OPEN_STATUSES = ("blocked", "ready")
_CLAIM_STATUSES = ("verified", "done")


@dataclass
class Proof:
    """Proof checks supplied by the caller (jstack_cli binds them to the repo and graph).

    candidate: the graph's candidate_sha, or None when the graph has none.
    has_repo: whether a git repository is available to check containment and landings.
    verify(task, revision, what) -> problem strings; empty when the task's
        criteria are covered at revision (what is "candidate", "landing" or "revision").
    passing(task, revision) -> one bool per passing check at revision; True
        when the CLI ran it (a valid cli-run record), False when recorded by hand.
    landed(task) -> (merged, reason) from the landed record and git.
    landing_tree(task) -> problem strings from the done gate's tree rule: when
        the landing tree differs from the candidate tree, the landing needs its
        own passing verification. Empty when the trees match or there is no candidate.
    quality(task, revision) -> problem strings from the quality-policy gate at
        the candidate stage, as the verified and done transitions apply it.
        Empty when no policy applies or the mandatory checks are met.
    contains(older, newer) -> True or False, or None when git is unavailable.
    tree_equal(left, right) -> True when both commits exist with the same tree;
        False when they differ; None when either cannot be read.
    shared_failures(task, revision) -> (check id, "failed" or "timed out", shared
        run id) for each usable shared decision at revision that covers the task
        and did not pass. Empty without a repo.
    shared_revisions(task) -> distinct revisions of usable shared decisions that
        cover the task, including revisions with no task record. Empty without a repo.
    is_commit(revision) -> True when the full SHA is a commit in the repository,
        False when it is not (or git cannot tell), None without a repo.
    """

    candidate: Optional[str]
    has_repo: bool
    verify: Callable
    passing: Callable
    landed: Callable
    landing_tree: Callable
    quality: Callable
    contains: Callable
    tree_equal: Callable
    shared_failures: Callable
    shared_revisions: Callable
    is_commit: Callable


def _traces(task):
    traces = task.get("traces_to") if isinstance(task, dict) else None
    return traces if isinstance(traces, list) else []


def traced_ids(tasks):
    """Requirement IDs that tasks name in traces_to, in order of first use."""
    seen, ordered = set(), []
    for task in tasks:
        for entry in _traces(task):
            if isinstance(entry, str) and entry and entry not in seen:
                seen.add(entry)
                ordered.append(entry)
    return ordered


def _is_full_sha(value):
    return isinstance(value, str) and bool(_FULL_SHA_RE.fullmatch(value))


def _same(left, right):
    """Revisions match exactly, or as full SHAs ignoring case."""
    if left == right:
        return True
    return _is_full_sha(left) and _is_full_sha(right) and left.lower() == right.lower()


def _landing_sha(task):
    landed = task.get("landed")
    if isinstance(landed, dict):
        return landed.get("landing_sha") or None
    return None


def _tip_sha(task):
    """The commit the review must be of: the landed tip, else the task tip, when recorded."""
    landed = task.get("landed")
    if isinstance(landed, dict) and landed.get("tip_sha"):
        return landed.get("tip_sha")
    return task.get("tip_sha") or None


def _strip_task_prefix(message, tid):
    prefix = "%s: " % tid
    return message[len(prefix):] if tid and message.startswith(prefix) else message


def _review_problems(task, proof, contained_in=None):
    review = task.get("review")
    if not isinstance(review, dict):
        return ["no review recorded"]
    verdict = review.get("verdict")
    if verdict is None:
        return ["review has no verdict"]
    if verdict != "pass":
        return ["review verdict is %s, not pass" % verdict]
    sha = review.get("sha")
    if not isinstance(sha, str) or not sha:
        return ["review has no sha"]
    problems = []
    tip = _tip_sha(task)
    if tip is not None and not _same(sha, tip):
        problems.append("review is of %s but the task tip is %s" % (sha, tip))
    if _is_full_sha(contained_in) and proof.contains(sha, contained_in) is False:
        problems.append("reviewed SHA %s is not in candidate %s" % (sha, contained_in))
    return problems


def _latest_record(task, revision):
    """The last verification record for this task at revision, or None."""
    latest = None
    for ver in task.get("verifications") or []:
        if isinstance(ver, dict) and _same(ver.get("revision"), revision):
            latest = ver
    return latest


def _verification_problems(task, revision, what, proof):
    problems = []
    latest = _latest_record(task, revision)
    if latest is not None and latest.get("result") != "pass":
        problems.append("latest verification at %s %s is %s"
                        % (what, revision, latest.get("result") or "unrecorded"))
    if not proof.passing(task, revision):
        problems.append("no passing verification at %s %s" % (what, revision))
        return problems
    for message in proof.verify(task, revision, what):
        problems.append(_strip_task_prefix(message, task.get("id")))
    return problems


def _quality_problems(task, revision, proof):
    return [_strip_task_prefix(message, task.get("id")) for message in proof.quality(task, revision)]


def _evidence_problems(task, revision, what, proof, contained_in):
    """Review, passing verification and quality gate at one revision; [] when all hold."""
    problems = _review_problems(task, proof, contained_in)
    problems.extend(_verification_problems(task, revision, what, proof))
    problems.extend(_quality_problems(task, revision, proof))
    return problems


def _recorded_revisions(task):
    """Distinct revisions with a verification record on this task, in recording order."""
    revisions = []
    for ver in task.get("verifications") or []:
        if isinstance(ver, dict):
            revision = ver.get("revision")
            if isinstance(revision, str) and revision and not any(_same(revision, s) for s in revisions):
                revisions.append(revision)
    return revisions


def _revision_blockers(task, proof, revision, where):
    """What one revision says against the task: its latest task record is not a pass,
    or a usable shared decision there failed or timed out. Each revision is judged on
    its own: a pass at another revision never cancels it, and a fail followed by a
    pass at the same revision is a pass. where names the revision in the reason, e.g.
    "candidate <sha>" or "<sha> (same tree as the landing)".
    """
    blockers = []
    latest = _latest_record(task, revision)
    if latest is not None and latest.get("result") != "pass":
        blockers.append("latest verification at %s is %s"
                        % (where, latest.get("result") or "unrecorded"))
    for check_id, state, run_id in proof.shared_failures(task, revision):
        blockers.append("shared check %s %s at %s (shared run %s)"
                        % (check_id, state, where, run_id))
    return blockers


def _candidate_blockers(task, proof):
    """What the candidate says against the task; empty when there is no candidate and
    no blocker at it. These block every route, route 1 included.

    A malformed candidate_sha, or one that is not a commit in the repository (when
    there is one), blocks: the candidate cannot be checked, so the task is not proven.
    """
    candidate = proof.candidate
    if candidate is None:
        return []
    if not _is_full_sha(candidate):
        return ["candidate_sha %r is not a full 40-hex SHA" % (candidate,)]
    if proof.is_commit(candidate) is False:
        return ["candidate_sha %s is not a commit in the repository" % candidate]
    return _revision_blockers(task, proof, candidate, "candidate %s" % candidate)


def _landing_blockers(task, proof):
    """What the landing and every other revision with the landing's tree say against
    the task. Those revisions are the ones recorded on the task and the ones known
    only through a usable shared decision covering it; both kinds gate routes 2 and
    3 only, and route 1 is not gated by them. The candidate is not repeated here
    (see _candidate_blockers).
    """
    landing = _landing_sha(task)
    if not landing:
        return []
    candidate = proof.candidate
    blockers = []
    if candidate is None or not _same(landing, candidate):
        blockers.extend(_revision_blockers(task, proof, landing, "landing %s" % landing))
    revisions = _recorded_revisions(task)
    for revision in proof.shared_revisions(task) or []:
        if isinstance(revision, str) and revision \
                and not any(_same(revision, seen) for seen in revisions):
            revisions.append(revision)
    for revision in revisions:
        if _same(revision, landing) or (candidate is not None and _same(revision, candidate)):
            continue
        if proof.tree_equal(revision, landing) is True:
            blockers.extend(_revision_blockers(task, proof, revision,
                                               "%s (same tree as the landing)" % revision))
    return blockers


def _candidate_problems(task, proof, blockers):
    """Proof at the candidate revision, which a verified task needs. Empty when proven.

    blockers is _candidate_blockers(task, proof), computed once by the caller.
    """
    candidate = proof.candidate
    if candidate is None:
        return ["no candidate revision recorded"]
    problems = []
    if not _is_full_sha(candidate):
        problems.append("candidate_sha %r is not a full 40-hex SHA" % (candidate,))
    problems.extend(_evidence_problems(task, candidate, "candidate", proof, candidate))
    for blocker in blockers:
        if blocker not in problems:
            problems.append(blocker)
    return problems


def _has_passing_evidence(task, revision, proof):
    """True when the latest record at revision passes (or none is recorded) and a passing check covers it."""
    latest = _latest_record(task, revision)
    if latest is not None and latest.get("result") != "pass":
        return False
    return bool(proof.passing(task, revision))


def _passing_revisions(task, proof):
    """Distinct revisions with passing evidence for this task, in recording order."""
    revisions = _recorded_revisions(task)
    candidate = proof.candidate
    if candidate is not None and not any(_same(candidate, s) for s in revisions):
        revisions.append(candidate)
    return [revision for revision in revisions if _has_passing_evidence(task, revision, proof)]


def _done_proof(task, proof):
    """(revision, problems) for a done task.

    The first route whose checks all pass proves the task:
      1. the candidate, with the done gate's landing-tree rule;
      2. the landing commit itself;
      3. another revision with passing evidence whose tree is identical to the landing's.
    Route 1 is blocked only by what the candidate says (_candidate_blockers). Routes 2
    and 3 are also blocked by what the landing and every revision with the landing's tree
    say (_landing_blockers). Without a proving route, the problems of the primary route
    are returned (the candidate, or the landing when there is no candidate), then the
    blockers that stopped the landing routes, then the revisions with passing evidence.
    """
    tid = task.get("id")
    landing = _landing_sha(task)
    candidate = proof.candidate
    cand_blockers = _candidate_blockers(task, proof)
    primary = None
    if candidate is not None:
        primary = _candidate_problems(task, proof, cand_blockers)
        if landing:
            primary.extend(_strip_task_prefix(message, tid) for message in proof.landing_tree(task))
        if not primary:
            return candidate, []
    route_blockers = _landing_blockers(task, proof) if landing else []
    landing_problems = None
    if landing:
        if not cand_blockers and not route_blockers:
            landing_problems = _evidence_problems(task, landing, "landing", proof, None)
            if not landing_problems:
                return landing, []
            for revision in _passing_revisions(task, proof):
                if _same(revision, landing) or (candidate is not None and _same(revision, candidate)):
                    continue
                if proof.tree_equal(revision, landing) is True \
                        and not _evidence_problems(task, revision, "revision", proof, None):
                    return revision, []
        elif primary is None:
            landing_problems = _evidence_problems(task, landing, "landing", proof, None)
    if primary is None:
        primary = landing_problems if landing_problems is not None else [
            "no candidate revision recorded", "no landed record (landing_sha)"]
    for message in route_blockers:
        if message not in primary:
            primary.append(message)
    passing = _passing_revisions(task, proof)
    if passing:
        primary.append("passing evidence exists only at %s" % ", ".join(passing))
    return None, primary


def _landing_status(task, proof):
    """(merged, reason) for a done task's landing; nothing is merged without a landing commit."""
    if not _landing_sha(task):
        return False, "no landed record (landing_sha)"
    return proof.landed(task)


def _proof_reasons(rows, proof):
    reasons = []
    for task, revision, merged, reason in rows:
        tid = task.get("id")
        if task.get("status") == "verified":
            reasons.append("%s is verified but not done" % tid)
            continue
        if proof.candidate is not None and not _same(revision, proof.candidate):
            reasons.append("%s: proven at %s; not rechecked at the current candidate %s"
                           % (tid, revision, proof.candidate))
        if not merged:
            reasons.append("landing not proven: %s: %s" % (tid, reason))
    return reasons


def _status(tasks, proof):
    """(status, reasons, commit, proven) for the tasks that trace to one requirement.

    proven maps each task ID that has a proof to the revision that proves it.
    It is empty for statuses that are not derived from proof.
    """
    if not tasks:
        return NOT_STARTED, ["no task"], None, {}
    states = [task.get("status") for task in tasks]
    if all(state in _OPEN_STATUSES for state in states):
        listed = ", ".join("%s %s" % (task.get("id"), task.get("status")) for task in tasks)
        return NOT_STARTED, ["every task is blocked or ready: %s" % listed], None, {}
    if not all(state in _CLAIM_STATUSES for state in states):
        reasons = []
        for task in tasks:
            state = task.get("status")
            if state in _CLAIM_STATUSES:
                continue
            if state == "stopped":
                reasons.append("%s is stopped; a stopped task never counts as finished"
                               % task.get("id"))
            else:
                reasons.append("%s is %s" % (task.get("id"), state))
        return IN_PROGRESS, reasons, None, {}

    rows, gaps, proven = [], [], {}
    for task in tasks:
        if task.get("status") == "done":
            revision, problems = _done_proof(task, proof)
            merged, reason = _landing_status(task, proof) if revision is not None else (False, None)
        else:
            problems = _candidate_problems(task, proof, _candidate_blockers(task, proof))
            revision = None if problems else proof.candidate
            merged, reason = False, None
        if revision is None:
            gaps.append("%s: %s" % (task.get("id"), "; ".join(problems)))
        else:
            proven[task.get("id")] = revision
        rows.append((task, revision, merged, reason))
    if gaps:
        return UNVERIFIED, gaps, None, proven

    if all(state == "done" for state in states) and all(merged for _t, _r, merged, _w in rows):
        landings = {_landing_sha(task) for task, _r, _m, _w in rows}
        if len(landings) == 1:
            commit = landings.pop()
        else:
            commit = proof.candidate if _is_full_sha(proof.candidate) else None
        return LANDED, _proof_reasons(rows, proof), commit, proven

    revisions = {revision for _task, revision, _merged, _reason in rows}
    if len(revisions) == 1:
        commit = revisions.pop()
    else:
        commit = proof.candidate if _is_full_sha(proof.candidate) else None
    reasons = _proof_reasons(rows, proof)
    if not proof.has_repo:
        reasons.append("review containment not checked: no git repository")
    return VERIFIED, reasons, commit, proven


def _evidence(tasks, proven, proof):
    """Passing checks per task, each counted at the revision that proves the task.

    An unproven task counts at the candidate, or at its landing when there is no candidate.
    """
    counts = {"cli_run": 0, "recorded": 0}
    for task in tasks:
        revision = proven.get(task.get("id"))
        if revision is None:
            revision = proof.candidate if proof.candidate is not None else _landing_sha(task)
        if revision is None:
            continue
        for cli_run in proof.passing(task, revision):
            counts["cli_run" if cli_run else "recorded"] += 1
    return counts


def _criteria(tasks):
    names = set()
    for task in tasks:
        criteria = task.get("acceptance_criteria")
        if isinstance(criteria, list):
            names.update(name for name in criteria if isinstance(name, str) and name)
    return sorted(names)


def _derive_one(req_id, priority, tasks, proof):
    status, reasons, commit, proven = _status(tasks, proof)
    return {
        "id": req_id,
        "priority": priority,
        "status": status,
        "reasons": reasons,
        "tasks": [{"id": task.get("id"), "status": task.get("status")} for task in tasks],
        "criteria": _criteria(tasks),
        "commit": commit,
        "evidence": _evidence(tasks, proven, proof),
    }


def derive(graph, ids, proof):
    """One status row per requirement ID, in the order of ``ids``.

    ids maps requirement ID -> priority (or None), as requirements.parse
    returns it, or as {ID: None} for IDs taken from traces_to. Nothing is
    written; the result is a fresh list of dicts with a fixed key order.
    """
    tasks = [task for task in (graph.get("tasks") or []) if isinstance(task, dict)]
    rows = []
    for req_id, priority in ids.items():
        matching = [task for task in tasks if req_id in _traces(task)]
        rows.append(_derive_one(req_id, priority, matching, proof))
    return rows


def summarize(rows):
    """Counts per status, and how many requirements are verified or landed."""
    by_status = {state: 0 for state in STATUS_ORDER}
    for row in rows:
        by_status[row["status"]] += 1
    return {
        "total": len(rows),
        "verified_or_landed": by_status[VERIFIED] + by_status[LANDED],
        "by_status": by_status,
    }
