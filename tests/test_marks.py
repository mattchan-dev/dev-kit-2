"""Scripted marks: the kit sets every preflight mark it can prove, "not used" never reaches the Owner, old 14-habit
lists still parse, the comment check, and the Runner keeps the PR body's kit lines and the sign-off box current."""
import os
import random
import subprocess
import tempfile
import unittest

from harness import SandboxTest, git

from kit import doors, generate, marks, nocomments, preflight, settings

OLD_HABITS = ["Design first", "Every correction becomes a check", "Feature proof with evidence", "Peer review (fresh session)",
              "Doors", "No comments", "Clean up old patterns", "Property tests where useful",
              "Formal model for hard state machines", "Reusable verify driver", "Ban what is easy to misuse",
              "Keep written rules thin", "Plan first", "Script the chore"]
NEW_HABITS = [name for name, _ in preflight.HABITS]


def evidence(**values):
    found = marks.Evidence()
    for key, value in values.items():
        setattr(found, key, value)
    return found


class HabitListTest(unittest.TestCase):
    def test_thirteen_habits_with_the_merged_and_renamed_names(self):
        self.assertEqual(len(NEW_HABITS), 13)
        self.assertEqual(NEW_HABITS[0], "Plan and design first")
        self.assertEqual(NEW_HABITS[4], "One-way doors")
        self.assertNotIn("Plan first", NEW_HABITS)

    def test_an_old_fourteen_line_list_satisfies_the_new_habits(self):
        old_body = "\n".join("- %s: applied" % h for h in OLD_HABITS)
        self.assertEqual(preflight.check_body(old_body, NEW_HABITS), [])

    def test_a_new_list_satisfies_an_old_preflight_md(self):
        new_body = preflight.template(NEW_HABITS, {preflight.norm(h): ("applied", "") for h in NEW_HABITS})
        self.assertEqual(preflight.check_body(new_body, OLD_HABITS), [])
        self.assertEqual(new_body.count("Plan and design first"), 1, "old Design first and Plan first make one line")

    def test_an_old_skip_on_either_merged_habit_is_kept(self):
        old_body = "- Design first: applied\n- Plan first: skipped: tiny fix\n- Doors: waived: Owner said so"
        found = preflight.parse_marks(old_body)
        self.assertEqual(found[preflight.norm("Plan and design first")], ("skipped", "tiny fix"))
        self.assertEqual(found[preflight.norm("One-way doors")], ("waived", "Owner said so"))

    def test_not_used_shows_its_own_mark_stays_out_of_the_sign_off_box_and_needs_a_reason(self):
        body = preflight.template(["Formal model for hard state machines", "Script the chore"],
                                  {preflight.norm("Formal model for hard state machines"): ("not used", "kit: no rows"),
                                   preflight.norm("Script the chore"): ("skipped", "nothing to script")})
        self.assertIn("- ➖ Formal model for hard state machines: not used: kit: no rows", body)
        self.assertEqual([kind for kind, _ in preflight.sign_off_items(body, NEW_HABITS, [], [])], ["skip"])
        problems = preflight.check_body("- Formal model for hard state machines: not used", ["Formal model for hard state machines"])
        self.assertTrue(problems and "without a reason" in problems[0])

    def test_preflight_md_lists_the_new_habits_and_the_not_used_status(self):
        text = preflight.preflight_md()
        self.assertEqual(preflight.habits_from(text), NEW_HABITS)
        self.assertIn("**not used**", text)

    def test_the_kits_own_preflight_text_counts_as_prose_only_where_its_source_changes(self):
        root = tempfile.mkdtemp(prefix="kit-prose-")
        try:
            git(["init", "-q", "-b", "main"], root)
            with open(os.path.join(root, "PREFLIGHT.md"), "w") as handle:
                handle.write(preflight.preflight_md())
            git(["add", "-A"], root)
            git(["commit", "-q", "-m", "x"], root)
            added = {"PREFLIGHT.md": {1, 2, 3}}
            self.assertEqual(marks.prose_rules(root, "HEAD", added, ["PREFLIGHT.md"]), [])
            found = marks.prose_rules(root, "HEAD", added, ["PREFLIGHT.md", marks.HABIT_SOURCE])
            self.assertTrue(found and all(f.startswith("PREFLIGHT.md:") for f in found))
        finally:
            subprocess.run(["rm", "-rf", root])

    def test_ordinary_pr_omits_only_routine_prompts_and_keeps_exceptions(self):
        self.assertTrue(preflight.evidence_only(preflight.preflight_md()))
        self.assertFalse(preflight.evidence_only(None))
        self.assertFalse(preflight.evidence_only("# Preflight: good habits\n"))
        facts = marks.compute(evidence(feature_rows=1, comments_on=True, reviewer_rows=1))
        visible = preflight.pr_habits(NEW_HABITS, facts)
        body = marks.section(visible, facts, [])
        self.assertEqual(preflight.check_body(body, NEW_HABITS, evidence_only_pr=True), [])
        self.assertEqual(len(preflight.check_body(body, NEW_HABITS)), 5)
        self.assertEqual(preflight.pr_habits(OLD_HABITS, {}), OLD_HABITS)
        self.assertIn("Project rule", preflight.check_body(body, NEW_HABITS + ["Project rule"], evidence_only_pr=True)[0])
        preview = marks.render(visible, facts, [])
        self.assertNotIn("yours", preview)
        self.assertNotIn("skipped: pending:", preview)
        self.assertIn("pending: the Runner reviews this commit", preview)
        self.assertIn("Peer review (fresh session): pending:", body)
        self.assertEqual(preflight.parse_marks(body)[marks.REVIEW], facts[marks.REVIEW])
        for habit in ("Plan and design first", "Every correction becomes a check", "Clean up old patterns",
                      "Ban what is easy to misuse", "Script the chore"):
            self.assertNotIn(habit, body)
            for status in ("skipped", "waived"):
                edited = body + "\n- %s: %s" % (habit, status)
                self.assertIn("without a reason", preflight.check_body(edited, NEW_HABITS, evidence_only_pr=True)[0])
                updated = marks.rewrite_body(edited + ": special case", NEW_HABITS, facts, [], evidence_only_pr=True)
                self.assertEqual(preflight.sign_off_items(updated, NEW_HABITS, [], [])[0][1], "%s: %s: special case" % (habit, status))

    def test_replace_section_keeps_what_follows(self):
        body = "summary\n\n## Preflight\n\n- old line\n\n## Notes\n\nkeep me\n"
        new = preflight.replace_section(body, "## Preflight\n\n- new line")
        self.assertEqual(new, "summary\n\n## Preflight\n\n- new line\n\n## Notes\n\nkeep me\n")
        self.assertIn("## Preflight", preflight.replace_section("no section yet", "## Preflight\n\n- x"))


class MarkRulesTest(unittest.TestCase):
    def test_plan_applied_only_with_a_plan_file(self):
        self.assertEqual(marks.plan_mark(evidence(plans=["docs/plans/a.md"])), ("applied", "kit: plan docs/plans/a.md"))
        self.assertIsNone(marks.plan_mark(evidence()), "no plan must not earn an applied mark")

    def test_feature_proof_needs_passing_proofs_and_evidence_on_the_pr(self):
        passing = [{"kind": "feature", "feature": "sign in", "ok": True, "journey": "UI"}]
        mixed = passing + [{"kind": "feature", "feature": "checkout", "ok": True}]
        status, reason = marks.proof_mark(evidence(proofs=mixed, evidence_posted=True))
        self.assertEqual(status, "skipped")
        self.assertIn('feature "checkout" has no complete proof record', reason)
        self.assertEqual(marks.proof_mark(evidence(proofs=passing, evidence_posted=True))[0], "applied")
        self.assertIsNone(marks.proof_mark(evidence(proofs=passing, evidence_posted=False)))
        self.assertIsNone(marks.proof_mark(evidence(proofs=[dict(passing[0], ok=False)], evidence_posted=True)))

    def test_peer_review_mark_follows_the_review_that_ran(self):
        self.assertEqual(marks.review_mark(evidence()), ("skipped", "kit: main's kit-settings has no reviewer rows"))
        self.assertTrue(marks.review_mark(evidence(reviewer_rows=1))[1].startswith("pending: "))
        done = [{"tool": "claude", "verdict": "approve", "counts": True}]
        self.assertEqual(marks.review_mark(evidence(reviewer_rows=1, reviews=done)),
                         ("applied", "kit: reviewed on this commit by claude (approve, counts)"))
        own = [{"tool": "claude", "verdict": "rejected"}]
        self.assertEqual(marks.review_mark(evidence(reviewer_rows=1, reviews=own))[0], "skipped")
        broken = [{"tool": "codex", "verdict": "", "problem": "the tool exited with 1"}]
        self.assertIn("the tool exited with 1", marks.review_mark(evidence(reviewer_rows=1, reviews=broken))[1])

    def test_one_way_doors(self):
        self.assertEqual(marks.doors_mark(evidence())[0], "not used")
        self.assertEqual(marks.doors_mark(evidence(one_way_rows=1, doors=[])), ("not used", "kit: no one-way door used"))
        self.assertEqual(marks.doors_mark(evidence(one_way_rows=1, doors=[("abc", True)])),
                         ("applied", "kit: the Owner's yes for one-way door request abc"))
        self.assertEqual(marks.doors_mark(evidence(one_way_rows=1, doors=[("abc", True), ("def", False)]))[0], "skipped")
        self.assertEqual(marks.doors_mark(evidence(one_way_rows=1, doors=None))[0], "skipped")

    def test_comments_property_formal_verify_and_thin_rules(self):
        self.assertTrue(nocomments.is_on(settings.load_text("")))
        self.assertTrue(nocomments.is_on(settings.load_text("option no-comments on")))
        self.assertFalse(nocomments.is_on(settings.load_text("option no-comments off")))
        self.assertEqual(marks.comments_mark(evidence(comments_on=False)), ("not used", "kit: the target sets option no-comments off"))
        self.assertEqual(marks.comments_mark(evidence(comments_on=True))[0], "applied")
        self.assertEqual(marks.comments_mark(evidence(comments_on=True, comment_problems=["a.py:3: new comment"]))[0], "skipped")
        prop = [{"kind": "property", "feature": "round trip", "ok": True}]
        self.assertEqual(marks.property_mark(evidence(proofs=prop))[0], "applied")
        self.assertEqual(marks.property_mark(evidence(proofs=[]))[0], "not used")
        self.assertEqual(marks.property_mark(evidence(property_rows=1))[0], "skipped", "preview: the Runner runs it")
        self.assertEqual(marks.compute(evidence())[marks.FORMAL][0], "not used")
        model = [{"kind": "model", "feature": "pr lifecycle", "ok": True}]
        self.assertEqual(marks.formal_mark(evidence(proofs=model)), ("applied", "kit: model row ran on this commit: pr lifecycle"))
        self.assertEqual(marks.formal_mark(evidence(proofs=[dict(model[0], ok=False)])), ("skipped", "kit: model row pr lifecycle failed on this commit"))
        self.assertEqual(marks.formal_mark(evidence(model_rows=1))[0], "skipped", "preview: the Runner runs it")
        self.assertEqual(marks.formal_mark(evidence(proofs=prop))[0], "not used", "a property row is not a model")
        self.assertEqual(marks.verify_mark(evidence(proofs=[{"kind": "feature", "feature": "x", "ok": False}]))[0], "skipped")
        self.assertEqual(marks.verify_mark(evidence(proofs=[]))[0], "not used")
        ran = [{"kind": "feature", "feature": "x", "ok": True}]
        self.assertEqual(marks.verify_mark(evidence(proofs=ran, feature_rows_after=2))[0], "applied")
        self.assertEqual(marks.verify_mark(evidence(proofs=ran, feature_rows_after=3)),
                         ("skipped", "kit: the feature rows ran on this commit (1), but kit-settings has 3 feature rows and no verify row"))
        self.assertEqual(marks.verify_mark(evidence(proofs=ran, feature_rows_after=3, verify_rows_after=1))[0], "applied")
        self.assertEqual(marks.thin_mark(evidence())[0], "applied")
        self.assertIsNone(marks.thin_mark(evidence(prose_added=["AGENTS.md:20"])))

    def test_judgment_habits_are_left_to_the_agent(self):
        decided = marks.compute(evidence())
        for habit in ("Clean up old patterns", "Ban what is easy to misuse", "Script the chore", "Every correction becomes a check"):
            self.assertNotIn(preflight.norm(habit), decided)

    def test_the_kit_writes_over_the_agent_and_an_agent_not_used_becomes_a_skip(self):
        agent = {marks.REVIEW: ("applied", "I reviewed it myself"), marks.CLEANUP: ("not used", "nothing old")}
        decided = marks.decide(agent, marks.compute(evidence()))
        self.assertEqual(decided[marks.REVIEW][0], "skipped")
        self.assertEqual(decided[marks.CLEANUP], ("skipped", "nothing old"))

    def test_hints_do_not_read_as_marks(self):
        hint_lines = marks.hints(evidence(parsers_added=["parse_name"]))
        text = marks.section(NEW_HABITS, {}, hint_lines)
        self.assertIn("consider a property row", text)
        self.assertEqual(preflight.parse_marks(text), {})


class RowHintTest(unittest.TestCase):
    def test_a_trigger_without_a_row_adds_a_hint_to_the_not_used_reason(self):
        found = marks.compute(evidence(parsers_added=["parse_header"], state_machines_added=["ORDER_STATES"],
                                       feature_rows_after=3, proofs=[]))
        self.assertEqual(found[marks.PROPERTY], ("not used", "kit: no property row ran; consider a property row: this PR adds parse_header"))
        self.assertIn("consider a model row: this PR adds ORDER_STATES", found[marks.FORMAL][1])
        self.assertIn("consider a verify row: kit-settings has 3 feature rows and no verify driver", found[marks.VERIFY][1])
        self.assertEqual(found[marks.FORMAL][0], "not used", "a hint never changes the status")

    def test_no_trigger_or_an_existing_row_means_no_hint(self):
        quiet = marks.compute(evidence(feature_rows_after=2, proofs=[]))
        for habit in (marks.PROPERTY, marks.FORMAL, marks.VERIFY):
            self.assertNotIn("consider", quiet[habit][1])
        covered = marks.row_hints(evidence(parsers_added=["decode"], property_rows=1, feature_rows_after=4, verify_rows_after=1))
        self.assertEqual(covered, {})

    def test_only_new_prose_needs_an_explanation(self):
        self.assertEqual(marks.hints(evidence()), [])
        lines = marks.hints(evidence(prose_added=["AGENTS.md: always run the linter", "CLAUDE.md: never push on Friday"]))
        self.assertIn("Keep written rules thin: this PR adds or rewrites 2 prose rule lines; say why each one cannot be a check", lines)
        quiet = " ".join(marks.hints(evidence(plans=["docs/plans/x.md"])))
        self.assertNotIn("Plan and design first", quiet)
        self.assertNotIn("Keep written rules thin", quiet)

    def test_hints_name_the_habit_for_kit_marks_and_kit_pr(self):
        lines = marks.hints(evidence(parsers_added=["serialize_row"]))
        self.assertIn("Property tests where useful: consider a property row: this PR adds serialize_row", lines)

    def test_triggers_come_from_added_code_lines_only(self):
        root = tempfile.mkdtemp(prefix="kit-triggers-")
        try:
            git(["init", "-q", "-b", "main"], root)
            with open(os.path.join(root, "a.py"), "w") as handle:
                handle.write("def parse_old(x):\n    return x\n")
            git(["add", "-A"], root)
            git(["commit", "-q", "-m", "base"], root)
            with open(os.path.join(root, "a.py"), "a") as handle:
                handle.write("def parse_new(x):\n    return x\n\nclass DoorState:\n    pass\n\ndef parsed(x):\n    return x\n")
            with open(os.path.join(root, "b.js"), "w") as handle:
                handle.write("function encodeRow(r) { return r }\nconst JOB_STATES = ['a', 'b']\n")
            with open(os.path.join(root, "notes.md"), "w") as handle:
                handle.write("def parse_in_docs\n")
            os.makedirs(os.path.join(root, "tests"))
            with open(os.path.join(root, "tests", "test_x.py"), "w") as handle:
                handle.write('FIXTURE = "def parse_in_a_test(x):"\n')
            with open(os.path.join(root, "app.test.js"), "w") as handle:
                handle.write("function decodeFixture(r) { return r }\n")
            git(["add", "-A"], root)
            git(["commit", "-q", "-m", "change"], root)
            found = marks.from_git(root, "HEAD~1", "HEAD", marks.Settings([], []))
            self.assertEqual(found.parsers_added, ["parse_new", "encodeRow"])
            self.assertEqual(found.state_machines_added, ["DoorState", "JOB_STATES"])
        finally:
            subprocess.run(["rm", "-rf", root])

    def test_preflight_md_is_one_line_per_habit_and_the_agents_block_says_who_adds_rows(self):
        text = preflight.preflight_md()
        habit_lines = [l for l in text.splitlines() if l[:1].isdigit()]
        self.assertEqual(len(habit_lines), len(preflight.HABITS))
        for number, (line, (name, _)) in enumerate(zip(habit_lines, preflight.HABITS), 1):
            self.assertTrue(line.startswith("%d. **%s:** " % (number, name)), line)
            self.assertLessEqual(len(line), 200, "one short line per habit: %s" % name)
        self.assertNotIn("The kit marks it applied", text)
        self.assertIn("add the row in your PR; the Owner approves it", generate.agents_section())


class ReviewFixesTest(unittest.TestCase):
    def test_a_kit_line_the_kit_did_not_decide_this_time_is_dropped(self):
        previous = preflight.parse_marks("- Feature proof with evidence: applied: kit: 1 feature proof passed\n"
                                         "- Plan and design first: applied: kit: plan docs/plans/x.md\n"
                                         "- Peer review (fresh session): skipped: pending: the Runner reviews this commit\n"
                                         "- Script the chore: applied: kit-made script")
        decided = marks.decide(previous, {})
        self.assertNotIn(marks.PROOF, decided)
        self.assertNotIn(marks.PLAN, decided)
        self.assertNotIn(marks.REVIEW, decided)
        self.assertEqual(decided[preflight.norm("Script the chore")], ("applied", "kit-made script"))

    def test_an_agent_cannot_mark_applied_what_the_kit_could_not_prove(self):
        previous = preflight.parse_marks("- Feature proof with evidence: applied: trust me\n- Keep written rules thin: applied: fine\n"
                                         "- Plan and design first: applied: one-line design, no plan needed")
        with_rows = evidence(feature_rows=1, proofs=[{"kind": "feature", "feature": "sign in", "ok": False}], prose_added=["AGENTS.md:3"])
        decided = marks.decide(previous, marks.compute(with_rows))
        self.assertEqual(decided[marks.PROOF], ("skipped", "kit: feature proof sign in failed on this commit"))
        self.assertEqual(decided[marks.THIN], ("skipped", "the kit could not prove it on this commit: fine"))
        self.assertEqual(decided[marks.PLAN][0], "applied", "a design line is the agent's to write")
        self.assertEqual(marks.proof_mark(evidence(feature_rows=1))[1], "pending: the Runner's full check runs the feature proofs")
        self.assertEqual(marks.proof_mark(evidence(feature_rows=1, proofs=[{"kind": "feature", "feature": "a", "ok": True}]))[1],
                         "kit: the proofs passed but their evidence is not on the PR")
        self.assertIsNone(marks.proof_mark(evidence(proofs=[])), "without feature rows on main it is the agent's line")

    def test_verify_is_not_applied_when_a_feature_proof_failed(self):
        found = marks.verify_mark(evidence(proofs=[{"kind": "feature", "feature": "sign in", "ok": False}]))
        self.assertEqual(found, ("skipped", "kit: feature row sign in failed on this commit"))

    def test_a_pending_line_never_reaches_the_sign_off_box(self):
        body = "- Peer review (fresh session): skipped: pending: the Runner reviews this commit\n- Script the chore: skipped: none"
        items = preflight.sign_off_items(body, NEW_HABITS, [], [])
        self.assertEqual([text for _, text in items], ["Script the chore: skipped: none"])

    def test_a_box_whose_check_never_ran_says_so_instead_of_nothing_to_sign_off(self):
        text = preflight.render_sign_off([], {}, "merge: PR #3 does not merge cleanly into main")
        self.assertIn("Sign-off box not ready: merge: PR #3 does not merge cleanly into main.", text)
        self.assertNotIn("Nothing to sign off", text)
        self.assertIn("Nothing to sign off", preflight.render_sign_off([], {}))

    def test_replace_section_keeps_text_after_the_list(self):
        body = "Summary\n\n## Preflight\n\n- Script the chore: applied\n\nA note from the agent.\n\n## Notes\nmore\n"
        out = preflight.replace_section(body, "## Preflight\n\n- Script the chore: skipped: x")
        self.assertIn("- Script the chore: skipped: x\n\nA note from the agent.\n\n## Notes\nmore", out)
        self.assertNotIn("Script the chore: applied", out)

    def test_a_judgment_skip_the_check_saw_stays_on_the_box_after_an_edit(self):
        from kit import runner
        record = {"checked_skips": ["Clean up old patterns: skipped: later", "Script the chore: skipped: none"]}
        body = "## Preflight\n\n- Clean up old patterns: applied\n- Script the chore: skipped: none\n"
        self.assertEqual(runner.changed_after_check(record, body),
                         [("skip", "Clean up old patterns: skipped: later", "changed after the full check")])
        self.assertEqual(runner.changed_after_check(record, "## Preflight\n\n- Script the chore: skipped: none\n")[0][1],
                         "Clean up old patterns: skipped: later")

    def test_replace_section_keeps_the_agents_own_bullets_after_the_list(self):
        body = ("## Preflight\n\n- Script the chore: applied\n\nKit hints for the judgment lines:\n- _Clean up old patterns_ \u2014 x\n\n"
                "- my own note about the rollout\n")
        out = preflight.replace_section(body, "## Preflight\n\n- Script the chore: skipped: x")
        self.assertIn("- my own note about the rollout", out)
        self.assertNotIn("_Clean up old patterns_", out)

    def test_a_named_feature_that_did_not_run_is_never_reported_as_passed(self):
        e = marks.Evidence()
        e.feature_rows = 2
        e.proofs = [{"feature": "greets the user", "kind": "feature", "ok": True, "journey": "CLI"}]
        e.evidence_posted = True
        e.named = ["greets the user"]
        status, reason = marks.proof_mark(e)
        self.assertEqual(status, "applied")
        self.assertIn('feature "greets the user" passed on this commit', reason)
        e.named = ["greets the user", "pays the bill"]
        status, reason = marks.proof_mark(e)
        self.assertEqual(status, "skipped")
        self.assertIn('feature "pays the bill" did not run on this commit', reason)
        self.assertNotIn("passed", reason)
        self.assertIn('(named: feature "greets the user", feature "pays the bill")', reason)
        self.assertEqual(preflight.named_features("- %s: %s: %s" % (preflight.FEATURE_PROOF, status, reason)),
                         ["pays the bill", "greets the user"])

    def test_a_property_or_model_never_substitutes_for_a_named_feature(self):
        for kind in ("property", "model"):
            other = {"kind": kind, "feature": "sensor", "ok": True}
            feature = {"kind": "feature", "feature": "playground", "ok": True, "journey": "UI"}
            found = evidence(feature_rows=1, proof_kinds={"sensor": kind}, named=["playground", "sensor"],
                             proofs=[other], evidence_posted=True)
            self.assertEqual(marks.proof_mark(found)[0], "skipped")
            alone = evidence(proof_kinds={"sensor": kind}, named=["sensor"], proofs=[other], evidence_posted=True)
            self.assertEqual(marks.proof_mark(alone)[0], "skipped")
            found.proofs.append(feature)
            status, reason = marks.proof_mark(found)
            self.assertEqual(status, "applied")
            self.assertIn('%s "sensor"' % kind, reason)
            self.assertNotIn('feature "sensor"', reason)
            self.assertEqual(preflight.named_features("- %s: %s: %s" % (preflight.FEATURE_PROOF, status, reason)), found.named)
            other["ok"] = False
            self.assertEqual((marks.property_mark if kind == "property" else marks.formal_mark)(found)[0], "skipped")

    def test_an_old_target_list_gets_every_old_name_and_no_not_used(self):
        old = ["Design first", "Every correction becomes a check", "Doors", "Property tests where useful", "Plan first"]
        decided = {preflight.norm("Plan first"): ("applied", "kit: plan docs/plans/x.md"),
                   preflight.norm("Doors"): (preflight.NOT_USED, "kit: main has no one-way door rows"),
                   preflight.norm("Every correction becomes a check"): ("applied", "a test")}
        text = preflight.template(old, decided)
        self.assertIn("Design first: applied: kit: plan docs/plans/x.md", text)
        self.assertIn("Plan first: applied: kit: plan docs/plans/x.md", text)
        self.assertIn("Doors: skipped: kit: main has no one-way door rows (not used)", text)
        self.assertNotIn(": not used", text)
        problems = preflight.check_body(text, old)
        self.assertEqual([p for p in problems if "Property tests" not in p], [])
        new = preflight.template(["Plan and design first", "One-way doors"], decided)
        self.assertIn("One-way doors: not used: kit: main has no one-way door rows", new)
        self.assertEqual(new.count("Plan and design first"), 1)

    def test_marks_round_trip_through_the_template_for_random_inputs(self):
        rng = random.Random(1216)
        words = ["kit:", "pending:", "no", "row", "ran", "a: b", "x", "✅", "—", "(applied / skipped)", "skipped:", "  "]
        for _ in range(300):
            decided = {}
            for habit in rng.sample(NEW_HABITS, rng.randint(0, len(NEW_HABITS))):
                status = rng.choice(["applied", "skipped", "waived", preflight.NOT_USED])
                reason = " ".join(rng.choice(words) for _ in range(rng.randint(0 if status == "applied" else 1, 5))).strip()
                decided[preflight.norm(habit)] = (status, reason or "r")
            body = "Intro\n\n" + preflight.template(NEW_HABITS, decided) + "\n\nAfter the list.\n"
            parsed = preflight.parse_marks(body)
            for habit, (status, reason) in decided.items():
                self.assertEqual(parsed[habit], (status, " ".join(reason.split())), body)
            again = preflight.replace_section(body, preflight.template(NEW_HABITS, decided))
            self.assertEqual(again, body)


class ReviewRoundsTest(unittest.TestCase):
    ITEMS = [("skip", "Script the chore: skipped: none")]

    def test_the_box_shows_the_rounds_as_a_plain_line_under_the_intro(self):
        box = preflight.render_sign_off(self.ITEMS, {}, "", 3)
        lines = box.splitlines()
        self.assertEqual(lines[lines.index("Peer review: 3 rounds") - 2][:6], "Owner:")
        self.assertNotIn("of 12", box)
        self.assertEqual(list(preflight.checkbox_lines(box)), ["Script the chore: skipped: none"])
        self.assertIn("Peer review: 1 round\n", preflight.render_sign_off(self.ITEMS, {}, "", 1))
        self.assertNotIn("Peer review:", preflight.render_sign_off(self.ITEMS, {}))

    def test_an_owner_tick_survives_the_count_going_up(self):
        first = preflight.render_sign_off(self.ITEMS, {}, "", 1)
        ticked = first.replace("- [ ] Script", "- [x] Script")
        keep = preflight.owner_ticks([{"editor": "bot", "body": first}, {"editor": "owner", "body": ticked}], "owner")
        second = preflight.render_sign_off(self.ITEMS, keep, "", 2)
        revisions = [{"editor": "bot", "body": first}, {"editor": "owner", "body": ticked}, {"editor": "bot", "body": second}]
        self.assertIn("Peer review: 2 rounds", second)
        self.assertEqual(preflight.owner_ticks(revisions, "owner"), {"Script the chore: skipped: none": True})

    def test_only_a_review_that_ran_carries_the_rounds(self):
        done = [{"tool": "claude", "verdict": "approve", "counts": True}]
        self.assertTrue(marks.review_mark(evidence(reviewer_rows=1, reviews=done, review_round=2))[1].endswith("; 2 rounds"))
        self.assertNotIn("round", marks.review_mark(evidence(reviewer_rows=1, review_round=1))[1], "a pending review ran no round")
        self.assertEqual(marks.review_mark(evidence(review_round=4)), ("skipped", "kit: main's kit-settings has no reviewer rows"),
                         "a skip is a sign-off line keyed by its text, so a count there would clear the Owner's tick")


class CommentCheckTest(unittest.TestCase):
    def test_python_comments_are_found_with_tokenize(self):
        text = "#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\nX = '# not a comment'\ny = 1  # a comment\n# another\n"
        self.assertEqual(sorted(nocomments.comment_lines("a.py", text)), [4, 5])

    def test_shell_and_c_like_comments(self):
        self.assertEqual(sorted(nocomments.comment_lines("a.sh", "#!/bin/sh\n# why\necho hi\n")), [2])
        self.assertEqual(sorted(nocomments.comment_lines("a.ts", "// why\nconst a = 1\n/* block */\n")), [1, 3])
        self.assertEqual(nocomments.comment_lines("README.md", "# Title\n"), {})

    def test_trailing_comments_block_comments_and_quotes_outside_python(self):
        found = nocomments.comment_lines("a.ts", "x(); // why\nconst u = \"http://x // y\";\n/* a\n * b\n */\nz = 1\n")
        self.assertEqual(sorted(found), [1, 3, 4, 5])
        found = nocomments.comment_lines("a.sh", "#!/bin/sh\necho hi # why\necho \"a # b\"\nn=${#arr}\n")
        self.assertEqual(sorted(found), [2])

    def test_a_python_file_tokenize_cannot_read_is_still_checked(self):
        self.assertEqual(sorted(nocomments.comment_lines("a.py", "def f(:\n  # c\n")), [2])

    def test_a_new_file_not_committed_yet_counts_in_the_working_tree(self):
        root = tempfile.mkdtemp(prefix="kit-comments-")
        try:
            git(["init", "-q", "-b", "main"], root)
            with open(os.path.join(root, "a.py"), "w") as handle:
                handle.write("X = 1\n")
            git(["add", "-A"], root)
            git(["commit", "-q", "-m", "base"], root)
            with open(os.path.join(root, "new.py"), "w") as handle:
                handle.write("Y = 2  # why\n")
            self.assertEqual(len(nocomments.find(root, "HEAD")), 1)
        finally:
            subprocess.run(["rm", "-rf", root])

    def test_only_comments_this_change_adds_count(self):
        root = tempfile.mkdtemp(prefix="kit-comments-")
        try:
            git(["init", "-q", "-b", "main"], root)
            with open(os.path.join(root, "a.py"), "w") as handle:
                handle.write("# old comment\nX = 1\n")
            git(["add", "-A"], root)
            git(["commit", "-q", "-m", "base"], root)
            with open(os.path.join(root, "a.py"), "w") as handle:
                handle.write("# old comment\nX = 1\n# new comment\nY = '#text'\n")
            git(["commit", "-qam", "change"], root)
            found = nocomments.find(root, "HEAD~1", "HEAD")
            self.assertEqual(len(found), 1)
            self.assertTrue(found[0].startswith("a.py:3: new comment"))
            with open(os.path.join(root, "a.py"), "a") as handle:
                handle.write("Z = 2  # working tree\n")
            self.assertEqual(len(nocomments.find(root, "HEAD~1")), 2, "the working tree counts for the agent")
        finally:
            subprocess.run(["rm", "-rf", root])


class DoorRequestTest(unittest.TestCase):
    def request(self, rid, kind, commit, author="agent"):
        return {"author": author, "body": doors.request_text(rid, "release", kind, ["./release.sh"], commit, "", "")}

    def test_one_way_requests_on_the_prs_commits_and_the_owners_yes(self):
        comments = [self.request("a" * 12, "one-way", "1" * 40), self.request("b" * 12, "one-way", "2" * 40),
                    self.request("c" * 12, "two-way", "1" * 40), self.request("d" * 12, "one-way", "1" * 40, author="stranger"),
                    {"author": "owner", "body": "kit door yes " + "a" * 12},
                    {"author": "stranger", "body": "kit door yes " + "b" * 12}]
        self.assertEqual(doors.one_way_requests(comments, "owner", ["agent"], ["1" * 40]), [("a" * 12, True)])
        self.assertEqual(doors.one_way_requests(comments, "owner", ["agent"], ["2" * 40]), [("b" * 12, False)])


MARKS = ["Every correction becomes a check: applied: tested", "Clean up old patterns: applied: none",
         "Ban what is easy to misuse: applied: n/a", "Script the chore: applied: n/a", "Feature proof with evidence: skipped: no feature",
         "No comments: applied: none added", "Plan and design first: applied: small change, design in the code"]


class RunnerMarksTest(SandboxTest):
    def body(self, number):
        return self.sb.fake("x").get_pr("org/app", number)["body"]

    def box(self, number):
        return self.sb.fake("x").find_comment("org/app", number, preflight.SIGN_OFF_MARKER)["body"]

    def test_kit_pr_sets_the_proven_marks_and_the_runner_keeps_them_and_the_box_current(self):
        sb = self.sb
        sb.branch("helper")
        sb.commit({"app/util.py": "X = 1\n", "docs/plans/helper.md": "# Helper\n\nAdd a helper.\n"}, "Add a helper")
        number = sb.open_pr("Add a helper", marks=MARKS + ["Peer review (fresh session): applied: I checked it myself"])
        body = self.body(number)
        self.assertIn("- ✅ Plan and design first: applied: kit: plan docs/plans/helper.md", body)
        self.assertIn("Peer review (fresh session): skipped: kit: main's kit-settings has no reviewer rows", body,
                      "the agent cannot mark peer review itself")
        self.assertIn("- ➖ Formal model for hard state machines: not used", body)
        self.assertIn("- ✅ No comments: applied: kit: the comment check found no new comments", body)
        result = sb.poll()
        self.assertEqual(result["checked"], [{"pr": number, "ok": True}], result)
        self.assertNotIn("Formal model", self.box(number), "not used stays out of the sign-off box")
        self.assertNotIn("Peer review:", self.box(number), "no reviewer rows, so no review rounds to show")

        gh = sb.fake("agent")
        typed_over = self.body(number).replace("Formal model for hard state machines: not used", "Formal model for hard state machines: applied")
        typed_over = typed_over.replace("Script the chore: applied: n/a", "Script the chore: skipped: no chore here")
        gh.update_pr("org/app", number, body=typed_over)
        sb.poll()
        body = self.body(number)
        self.assertIn("Formal model for hard state machines: not used", body, "the Runner writes its own lines back")
        self.assertIn("Script the chore: skipped: no chore here", body, "the agent's judgment line stays")
        self.assertIn("- [ ] Script the chore: skipped: no chore here", self.box(number),
                      "the sign-off box follows a body edit without a new commit")

    def test_peer_review_mark_reads_mains_settings_not_the_branchs(self):
        sb = self.sb
        sb.branch("reviewer-row")
        with open(os.path.join(sb.agent, "kit-settings")) as handle:
            settings = handle.read()
        sb.commit({"kit-settings": settings + 'reviewer  claude  run="claude -p"  session=json:session_id\n'}, "Add a reviewer row")
        number = sb.open_pr("Add a reviewer row", marks=MARKS)
        self.assertIn("main's kit-settings has no reviewer rows", self.body(number))

    def test_a_pr_that_does_not_merge_gets_a_box_that_says_it_is_not_ready(self):
        sb = self.sb
        sb.branch("clash")
        sb.commit({"app/main.py": "print('agent')\n"}, "Change the greeting")
        number = sb.open_pr("Change the greeting", marks=MARKS + ["Script the chore: skipped: nothing to script"])
        git(["pull", "-q", "origin", "main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        sb.write(sb.owner, "app/main.py", "print('owner')\n")
        git(["commit", "-qam", "owner-override: change the greeting on main"], sb.owner)
        git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        sb.poll(check=False)
        box = self.box(number)
        self.assertIn("Sign-off box not ready: merge:", box)
        self.assertNotIn("Nothing to sign off", box)
        self.assertIn("- [ ] Script the chore: skipped: nothing to script", box, "the body's skips are still listed")

    def test_a_pr_cannot_disable_its_own_comment_check(self):
        sb = self.sb
        sb.branch("change-setting")
        with open(os.path.join(sb.agent, "kit-settings")) as handle:
            changed = handle.read() + "option no-comments off\n"
        sb.commit({"kit-settings": changed, "app/util.py": "X = 1  # explain\n"}, "Try to disable the check")
        local = sb.kit_run(["check", "--level", "instant"], sb.agent, "agent", check=False)
        self.assertNotEqual(local.returncode, 0)
        self.assertIn("app/util.py:1: new comment", local.stdout)
        number = sb.open_pr("Change setting", marks=["Feature proof with evidence: skipped: no feature"])
        self.assertIn("comment check found 1 new comment", self.body(number))
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": False}])
        status = sb.fake("x").find_comment("org/app", number, "<!-- kit:status -->")["body"]
        self.assertIn("FAIL **comments**", status)
        self.assertIn("app/util.py:1: new comment", status)

    def test_a_new_comment_fails_the_instant_check_and_skips_the_mark(self):
        sb = self.sb
        sb.branch("commented")
        sb.commit({"app/util.py": "X = 1  # explain\n"}, "Add a helper with a comment")
        proc = sb.kit_run(["check", "--level", "instant"], sb.agent, "agent", check=False)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("app/util.py:1: new comment", proc.stdout)
        out = sb.kit_run(["marks"], sb.agent, "agent").stdout
        self.assertIn("No comments", out)
        self.assertIn("skipped: kit: the comment check found 1 new comment", out)


class TargetCommentExceptionTest(SandboxTest):
    extra_settings = "option no-comments off\n"

    def test_a_comment_only_change_passes_under_the_target_exception(self):
        sb = self.sb
        sb.branch("explanation")
        sb.commit({"app/main.py": "print('hello')  # explain\n"}, "Explain the greeting")
        number = sb.open_pr("Explain the greeting", marks=["Feature proof with evidence: skipped: no behavior change"])
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])
        body = sb.fake("x").get_pr("org/app", number)["body"]
        self.assertIn("No comments: not used: kit: the target sets option no-comments off", body)


if __name__ == "__main__":
    unittest.main()
