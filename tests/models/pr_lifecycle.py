"""Model row "runner pr lifecycle": an explicit-state model of the Runner's PR lifecycle and its merge gate's rules: full
check, peer review, To fix rounds, sign-off, certificate, merge and revert. It explores, breadth first and up to small
bounds, every order of poll, push, approve, tick, answer, merge and main moving on. It is a model, not the real merge
path: gate() follows runner.merge's refusals in its order and fix_state() follows runner.to_fix_state, built from the
kit's own helpers (runner.owner_approved, runner.earlier_reviews, runner.review_key, tofix.collect,
tofix.merge_blockers, tofix.loop_sign_off, tofix.render, preflight.cleared). It stands in for git, certificates, the
github PR (its state moves from "open" to "merged", and back to "open" if auto-revert undoes the merge; like
runner.poll, which lists only open PRs, it never polls a merged one) and the reviewer.

Invariants, each checked against the model's own record of what happened, not against the gate's answer:
    certified     nothing merges without a passing full check (its certificate) for the current head and main tip
    reviewed      a saved pass alone cannot merge while the review is pending
    locked        one merger owns the PR lock and its saved head and target tip are still current
    cleared       nothing merges with an open blocker or a sign-off line still waiting
    once          nothing merges twice
    approval      a new push always needs a new approval: the merged head is the one the Owner approved last
    carry         a failed check never drops open review items: every finding of the last review stays on the list
    no-revert     auto-revert never has an uncertified merge to undo (the backstop if certified ever broke)
    loop-ends     at the round limit the Agent owes nothing (the list shows 0 open), and from every state whose check
                  passed or has not run the PR can still merge
    tidy-once     notes are owed for one tidy-up round at most: once a review of an earlier head had only notes, no
                  note is open for the Agent on any later head

A broken invariant prints the shortest trace that breaks it (and every invariant that trace breaks) and exits 1. `--old-carry` runs the model with the To fix
list as it was before Dec 18 (no earlier reviews), which must break `carry`. Writes $KIT_EVIDENCE_DIR/pr-lifecycle.log.
"""
import collections
import os
import sys
from typing import Any, Dict, FrozenSet, Iterator, List, NamedTuple, Optional, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "src"))

from kit import preflight, review, runner, tofix
from kit.settings import load_text

OWNER, AGENT, REPO, NUMBER, TOOL = "owner", "agent", "org/app", 1, "claude"
MAX_HEAD, MAX_MAIN, LIMIT = 2, 1, 3
OWNER_FILE = ("owner-file", "owner-only file changed: kit-settings")
FINDINGS = {"none": (), "blocker": (("blocker", "handle an empty list"),), "should-fix": (("should-fix", "name the helper"),),
            "note": (("note", "say why in the docstring"),)}
POLLS_OPEN_PRS_ONLY = True
ASKING = (("question", "Which report?"),)
REVIEW_SETTINGS = load_text('reviewer claude run="fixture"\n')
INVARIANTS = ["certified", "reviewed", "locked", "cleared", "once", "approval", "carry", "no-revert", "loop-ends", "tidy-once"]


class State(NamedTuple):
    head: int
    main: int
    verdicts: FrozenSet[Tuple[int, int, bool]]
    reviews: Tuple[Tuple[Tuple[int, int], Tuple[Tuple[str, str], ...]], ...]
    rounds: Tuple[int, ...]
    approved: int
    ticks: FrozenSet[str]
    answers: FrozenSet[str]
    merged: Tuple[Tuple[int, int], ...]
    pr_state: str
    tidy: int
    merger: Optional[Tuple[str, int, int]] = None


START = State(0, 0, frozenset(), (), (), -1, frozenset(), frozenset(), (), "open", -1)


def sha(kind: str, number: int) -> str:
    return (kind + str(number)).ljust(40, "0")


def stored(state: State) -> Dict[str, List[Dict[str, Any]]]:
    return {"%d:%s:%s" % (NUMBER, sha("m", main), sha("h", head)): review_list(head, main, findings)
            for (head, main), findings in state.reviews}


def review_list(head: int, main: int, findings: Tuple[Tuple[str, str], ...]) -> List[Dict[str, Any]]:
    if findings == ASKING:
        return [{"tool": TOOL, "head": sha("h", head), "base": sha("m", main), "counts": False,
                 "finished": False, "questions": [ASKING[0][1]], "verdict": "awaiting evidence"}]
    return [{"tool": TOOL, "head": sha("h", head), "base": sha("m", main), "counts": True,
             "verdict": "changes" if findings else "approve", "findings": [{"tag": tag, "text": text} for tag, text in findings]}]


class Workspace:
    def __init__(self, state: State):
        self.state = state

    def load_state(self) -> Dict[str, Any]:
        return {"reviews": stored(self.state)}


class GitHub:
    def __init__(self, state: State):
        self.state = state

    def reviews(self, repo: str, number: int) -> List[Dict[str, Any]]:
        if self.state.approved < 0:
            return []
        return [{"user": OWNER, "state": "APPROVED", "commit_id": sha("h", self.state.approved)}]


def verdict(state: State) -> Optional[bool]:
    for head, main, ok in state.verdicts:
        if (head, main) == (state.head, state.main):
            return ok
    return None


def pr_of(state: State) -> Dict[str, Any]:
    return {"number": NUMBER, "head_sha": sha("h", state.head)}


def fix_state(state: State, old_carry: bool) -> Dict[str, Any]:
    """What runner.to_fix_state computes, with the model's stored reviews, answers and ticks."""
    ok = verdict(state)
    record = {"pr_head": sha("h", state.head), "base": sha("m", state.main),
              "results": [] if ok is None else [{"name": "tests", "ok": ok, "lines": []}]}
    ws, pr = Workspace(state), pr_of(state)
    current = stored(state).get(runner.review_key(pr, record["base"]), [])
    comments = [{"id": n, "author": AGENT, "body": "kit answer %s: won't fix: covered" % ident} for n, ident in enumerate(sorted(state.answers))]
    earlier = None if old_carry else runner.earlier_reviews(ws, pr, record["base"])
    heads = list(state.rounds)
    round_number = heads.index(state.head) + 1 if state.head in heads else max(1, len(heads))
    spare = tofix.spare_reason(sha("h", state.head), sha("h", state.tidy) if state.tidy >= 0 else "", round_number, LIMIT)
    items = tofix.collect(record, current, comments, [], OWNER, AGENT, earlier, spare)
    ticks = {ident: True for ident in state.ticks}
    stopped = round_number >= LIMIT and bool(tofix.open_for_agent(items, ticks))
    return {"items": items, "ticks": ticks, "round": round_number, "limit": LIMIT, "stopped": stopped}


def sign_off_waiting(state: State, fix: Dict[str, Any], approved: bool) -> List[str]:
    return preflight.cleared([OWNER_FILE] + tofix.loop_sign_off(fix), fix["ticks"], approved)


def gate(state: State, old_carry: bool) -> bool:
    """runner.merge's refusals, in its order: no passing check for this head and tip, no Owner approval of this head,
    a blocking To fix item, a sign-off line still waiting."""
    if verdict(state) is not True or (state.head, state.main) not in dict(state.reviews):
        return False
    if dict(state.reviews)[state.head, state.main] == ASKING:
        pending = review_list(state.head, state.main, ASKING)
        if review.unfinished_review(pending, pr_of(state), {"base": sha("m", state.main)}, REVIEW_SETTINGS):
            return False
    approved = runner.owner_approved(GitHub(state), REPO, pr_of(state), OWNER)
    if not approved:
        return False
    fix = fix_state(state, old_carry)
    return not tofix.merge_blockers(fix["items"], fix["ticks"]) and not sign_off_waiting(state, fix, approved)


def last_findings(state: State) -> Tuple[Tuple[int, int], Tuple[Tuple[str, str], ...]]:
    return state.reviews[-1] if state.reviews else ((-1, -1), ())


def finding_ids(key: Tuple[int, int], findings: Tuple[Tuple[str, str], ...]) -> List[str]:
    return [tofix.item_id(tag, "%s:%s" % (sha("h", key[0]), TOOL), text) for tag, text in findings]


def normal(state: State) -> State:
    """The same state with what can never matter again dropped, so equal futures are one state: heads and main tips
    only move forward, so only the last two stored reviews can reach the list (this head's and the one carried), ticks
    and answers only count for their ids, an approval only counts for this head, and a verdict only for this head and
    tip or a merged pair."""
    reviews = state.reviews[-2:]
    live = {OWNER_FILE[1]} | {item[1] for item in tofix.loop_sign_off({"stopped": True, "limit": LIMIT})}
    for key, findings in reviews:
        live |= set(finding_ids(key, findings))
    keep = {(state.head, state.main)} | set(state.merged)
    return state._replace(reviews=reviews, ticks=state.ticks & live, answers=state.answers & live,
                          approved=state.approved if state.approved == state.head else -1,
                          verdicts=frozenset(v for v in state.verdicts if v[:2] in keep))


def steps(state: State, old_carry: bool) -> Iterator[Tuple[str, State]]:
    if state.pr_state == "merged" and (state.merged[-1][0], state.merged[-1][1], True) not in state.verdicts:
        yield "auto-revert", state._replace(pr_state="open", main=state.main + 1)
    if state.pr_state == "merged" and POLLS_OPEN_PRS_ONLY:
        return
    if state.merger:
        job, head, main = state.merger
        if (head, main) == (state.head, state.main) and gate(state, old_carry):
            yield job + ": merge", state._replace(merger=None, merged=state.merged + ((head, main),),
                                                   pr_state="merged", main=main + 1)
        else:
            yield job + ": release", state._replace(merger=None)
    elif verdict(state) is None:
        rounds = state.rounds if state.head in state.rounds else state.rounds + (state.head,)
        yield "poll: check fails", state._replace(verdicts=state.verdicts | {(state.head, state.main, False)}, rounds=rounds)
        yield "poll: pass saved before review", state._replace(verdicts=state.verdicts | {(state.head, state.main, True)}, rounds=rounds)
        for name, findings in FINDINGS.items():
            first_tidy = state.tidy < 0 and tofix.only_notes(review_list(state.head, state.main, findings))
            yield "poll: check passes, review %s" % name, state._replace(
                verdicts=state.verdicts | {(state.head, state.main, True)}, rounds=rounds,
                reviews=state.reviews + (((state.head, state.main), findings),), tidy=state.head if first_tidy else state.tidy)
    elif verdict(state) is True:
        if (state.head, state.main) not in dict(state.reviews):
            yield "poll: review finishes", state._replace(reviews=state.reviews + (((state.head, state.main), ()),))
            if state.head == 0 and state.main == 0:
                yield "poll: ask once", state._replace(reviews=(((0, 0), ASKING),))
        elif dict(state.reviews)[state.head, state.main] == ASKING:
            yield "poll: assess reply or timeout", state._replace(reviews=(((0, 0), ()),))
        if state.approved == state.head or gate(state, old_carry):
            for job in ("poll", "merge-ready"):
                yield job + ": lock", state._replace(merger=(job, state.head, state.main))
    if state.head < MAX_HEAD:
        yield "push", state._replace(head=state.head + 1)
    if state.main < MAX_MAIN:
        yield "main moves", state._replace(main=state.main + 1)
    if state.approved != state.head:
        yield "Owner approves", state._replace(approved=state.head)
    fix = fix_state(state, old_carry)
    for ident in [i["id"] for i in fix["items"] if tofix.blocks_merge(i) and not fix["ticks"].get(i["id"])]:
        yield "Owner ticks %s" % ident, state._replace(ticks=state.ticks | {ident})
    for line in sign_off_waiting(state, fix, False):
        yield "Owner ticks the line %r" % line, state._replace(ticks=state.ticks | {line})
    owed = [item["id"] for item in tofix.open_for_agent(fix["items"], fix["ticks"]) if item["tag"] != "check"]
    if owed:
        yield "Agent answers %s" % ", ".join(owed), state._replace(answers=state.answers | set(owed))


def broken(before: State, step: str, after: State, old_carry: bool) -> List[str]:
    found = []
    if len(after.merged) > len(before.merged):
        head, main = after.merged[-1]
        if (head, main, True) not in before.verdicts:
            found.append("certified")
        if (head, main) not in dict(before.reviews) or dict(before.reviews)[head, main] == ASKING:
            found.append("reviewed")
        if not before.merger or before.merger[1:] != (before.head, before.main):
            found.append("locked")
        findings = dict(before.reviews).get((head, main), ())
        blockers = [ident for (tag, _), ident in zip(findings, finding_ids((head, main), findings)) if tag == "blocker"]
        if any(ident not in before.ticks for ident in blockers) or (OWNER_FILE[1] not in before.ticks and before.approved != head):
            found.append("cleared")
        if len(after.merged) > 1:
            found.append("once")
        if before.approved != head:
            found.append("approval")
    if step == "poll: check fails":
        key, findings = last_findings(after)
        listed = {item["id"] for item in fix_state(after, old_carry)["items"]}
        if findings == ASKING:
            if any(item["tag"] == "question" for item in fix_state(after, old_carry)["items"]):
                found.append("carry")
        elif any(ident not in listed for ident in finding_ids(key, findings)):
            found.append("carry")
    if step == "auto-revert":
        found.append("no-revert")
    fix = fix_state(after, old_carry)
    if after.pr_state == "open" and fix["round"] >= LIMIT and tofix.open_count(
            tofix.render(fix["items"], fix["ticks"], sha("h", after.head), fix["round"], LIMIT, fix["stopped"])):
        found.append("loop-ends")
    if after.pr_state == "open" and 0 <= after.tidy < after.head and any(
            item["tag"] == "note" for item in tofix.open_for_agent(fix["items"], fix["ticks"])):
        found.append("tidy-once")
    return found


def explore(old_carry: bool = False) -> Dict[str, Any]:
    parent: Dict[State, Optional[Tuple[State, str]]] = {START: None}
    edges: Dict[State, List[State]] = collections.defaultdict(list)
    queue = collections.deque([START])
    transitions = 0
    while queue:
        state = queue.popleft()
        for step, after in steps(state, old_carry):
            after = normal(after)
            transitions += 1
            edges[state].append(after)
            if after not in parent:
                parent[after] = (state, step)
                queue.append(after)
            problems = broken(state, step, after, old_carry)
            if problems:
                return {"states": len(parent), "transitions": transitions, "broken": problems,
                        "trace": trace(parent, state) + [step]}
    stuck = cannot_merge(parent, edges)
    if stuck is not None:
        return {"states": len(parent), "transitions": transitions, "broken": ["loop-ends"], "trace": trace(parent, stuck) + ["(no way to merge from here)"]}
    return {"states": len(parent), "transitions": transitions, "broken": [], "trace": []}


def cannot_merge(parent: Dict[State, Any], edges: Dict[State, List[State]]) -> Optional[State]:
    backward: Dict[State, List[State]] = collections.defaultdict(list)
    for state, targets in edges.items():
        for target in targets:
            backward[target].append(state)
    can = {s for s in parent if s.merged}
    queue = collections.deque(can)
    while queue:
        for before in backward[queue.popleft()]:
            if before not in can:
                can.add(before)
                queue.append(before)
    waiting = [s for s in parent if not s.merged and verdict(s) is not False and s not in can]
    return min(waiting, key=lambda s: len(trace(parent, s))) if waiting else None


def trace(parent: Dict[State, Optional[Tuple[State, str]]], state: State) -> List[str]:
    steps_taken = []
    while parent[state] is not None:
        state, step = parent[state]
        steps_taken.append(step)
    return list(reversed(steps_taken))


def report(result: Dict[str, Any], old_carry: bool) -> List[str]:
    lines = ["runner pr lifecycle%s: %d states, %d transitions (pushes <= %d, main moves <= %d, round limit %d)" % (
        " (old carry)" if old_carry else "", result["states"], result["transitions"], MAX_HEAD, MAX_MAIN, LIMIT)]
    if result["broken"]:
        lines.append("BROKEN: %s; shortest trace:" % ", ".join(result["broken"]))
        lines += ["  %d. %s" % (n, step) for n, step in enumerate(result["trace"], 1)]
    else:
        lines.append("all invariants hold: %s" % ", ".join(INVARIANTS))
    return lines


def main(argv: List[str]) -> int:
    old_carry = "--old-carry" in argv
    result = explore(old_carry)
    lines = report(result, old_carry)
    print("\n".join(lines))
    folder = os.environ.get("KIT_EVIDENCE_DIR")
    if folder:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "pr-lifecycle.log"), "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    return 1 if result["broken"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
