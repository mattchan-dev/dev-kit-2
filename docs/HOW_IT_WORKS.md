# How the kit works

This page is for anyone who wants to know what happens to a change before it becomes official: a program manager, a business partner, a new teammate. You don't need to read code to follow it.

When a word has a special meaning here, it's in **bold** the first time you see it. The [glossary](GLOSSARY.md) explains them all.

## The short version

Picture a workshop with a quality inspector at the door. (The table [below](#plain-words-and-the-repos-words) maps each everyday word here to the term the repo uses.)

- **AI assistants do the work.** They write the changes.
- **One person decides what goes out.** We call them the **Owner**.
- **Nothing goes straight in.** Every change starts as a proposal, called a **pull request** (or PR).
- **An inspector checks every proposal.** A separate computer, the **Runner**, tests it, collects proof that it works, asks a fresh AI (the **Reviewer**) for a second opinion, and lists anything that's wrong.
- **The assistant fixes what was found,** and the inspector checks again.
- **The Owner gives the final yes.** They only need to look at the proof and at the few things that need a human decision.
- **Only one door lets changes in.** A locked-down robot account, the **Gatekeeper**, adds the approved change to the official version. Nothing else can.

```mermaid
flowchart LR
    A["🤖 AI assistant<br/>makes a change"] --> B["📋 Proposal<br/>(pull request)"]
    B --> C["🔍 Inspector<br/>tests it and<br/>collects proof"]
    C -->|"something's wrong"| A
    C -->|"all good"| D["🙋 Owner<br/>looks at the proof<br/>and says yes"]
    D --> E["🔒 Gatekeeper<br/>lets it in"]
    E --> F["✅ Official version"]
```

## Plain words and the repo's words

This page uses everyday words. Use this table to map them to the terms the rest of the repo, the kit's commands and GitHub use.

| On this page | In the repo |
|---|---|
| AI assistant | **Agent** |
| inspector | the **Runner** (tests) together with the **Reviewer** (second opinion) |
| second opinion | peer review by a **Reviewer** |
| proposal | **pull request** (PR) |
| the official version | the `main` branch (the **target**) |
| evidence and exceptions | the **preflight** list, [PREFLIGHT.md](../PREFLIGHT.md) |
| the checks run again on their own | the Runner's **full check** |
| list of problems to fix | the **To fix** list |
| things only a person can decide | the **sign-off box** |
| stamped as approved | a signed **pass certificate** |
| adding a change | a **merge** |
| risky action | a **door** (**one-way** or **two-way**) |
| proof that it works | a **feature** row's **proof** and its **evidence** |
| proposal to undo a change | a **revert PR** |
| the settings file | `kit-settings` (one **row** per check) |

## Who does what

| Who | What it is | What it does |
|---|---|---|
| **Owner** | a person | asks for work and approves changes and risky actions |
| **Agent** | an AI coding assistant with its own account | does the work and answers every problem that's found |
| **Runner** | a computer the Owner controls (today, a Mac) | tests every change and posts the results |
| **Reviewer** | a fresh AI that didn't write the change | reads it and gives a second opinion |
| **Gatekeeper** | a robot account on GitHub | the only thing allowed to update the official version |

## What happens to a change, step by step

```mermaid
flowchart LR
    owner[Owner asks] --> agent[Agent builds it and shows it working]
    agent --> pr[Pull request]
    pr --> runner[Runner tests it and a reviewer reads it]
    runner -->|problems| tofix[To fix list]
    tofix --> agent
    tofix -.->|after 12 rounds by default| signoff
    runner -->|all clear| signoff[Owner checks the proof and says yes]
    signoff --> gate[Gatekeeper adds it to the official version]
```

1. **The Owner asks for something.** For example, for a hugging robot: "the hug should let go if someone squeezes too hard" (see example 2). If it's something new, the agent first writes a short plan so the idea can be questioned before any work starts.
2. **The agent works on its own copy.** It never touches the official version. It runs quick checks as it goes; on its own machine a quick check runs only the tests tied to what it just changed (`picked 34 of 607 tests`), while the Runner always runs them all.
3. **The agent shows it working.** Each **feature** has a small script, called a **proof**, that uses it the way a person would and saves what happened: screenshots, logs or a chart. That saved material is the **evidence**.
4. **The agent sends in the proposal.** The author explains what changed and links the proof. Kit writes the **preflight** results and lists any exceptions for the Owner. For example, Kit checks new code comments by default. Only an exception already in the target project's settings can turn that check off. Authors and reviewers use [the engineering habits](../PREFLIGHT.md) to decide what else needs attention. Irreversible actions still require the full checklist.
5. **The Runner checks everything again on its own.** A check that takes an hour stops and fails. It builds exactly what would go in, runs every test, runs the proofs again and posts the evidence on the PR. The one exception is a brand-new feature: its proof isn't on the main branch yet, so the Runner checks the agent's posted run of it instead (same code, same command, passed) and the reviewer checks that the proof really tests the feature. A fresh reviewer reads the change too, using the project's own review checklist if it has one, taken from the main branch so a change can't rewrite it. The always-on Runner also tests advisory reviewers in advance and shows whether they are ready on its dashboard. A passing readiness check never makes the reviewer trusted; that still needs the Owner's approval and a separate test. A change that only touches folders the Owner names as needing no review (experiments, say) gets no fresh review; the tests, the proofs and the Owner's approval still apply, and the Owner can still ask for a review on one of them.
6. **Problems come back as one list.** Failed tests, the reviewer's comments and the Owner's own comments all land in one **To fix** list. When new items appear, even a new Owner comment on a version already checked, an agent starts on them by itself within minutes on an always-on machine. New setups use Codex for this follow-up. The reviewer groups examples of the same problem. A fresh session can see what that reviewer checked and why it closed earlier issues on this proposal. A changed target or missing local history means a full review. Old decisions never grant approval. The agent checks related cases and tests the fixes together. On the next round the reviewer sees what changed alongside the full proposal and can still flag serious problems anywhere. The agent fixes each item or explains why not, with all its answers for one push in a single comment that ends with a link to the sign-off box. A reviewer's must-fix item stays in the way until it is fixed, the reviewer accepts the agent's reason, or the Owner ticks it. When a new push fails its tests (a merge conflict, say), no review runs on it, so the reviewer's open items from the last push stay on the list instead of disappearing. Small notes are fixed in the same PR, not saved for later. When a review has only notes, the agent makes one more push to fix them. Notes from the review of that push are shown, but nobody owes them, so the loop ends there. If it still isn't settled after the review limit (12 rounds by default), the agent stops and the Owner takes over. The list shows how many items still need a decision. A new push starts another check and review.
7. **The Owner decides.** Open the **sign-off box** at the top of the PR. It shows unresolved problems, the author's replies and links to the test results above the approval controls. If the author says “fixed” but the test still fails, you can see both. Pending checks are still waiting for a result. A passing check earns a **pass certificate** for that exact version. Required reviews must finish even if the Owner already approved. The Gatekeeper checks every two minutes for changes ready to merge, even while another project is being tested.
8. **Safety nets keep running.** Every night the Runner tests the whole official version again and raises an alarm if something broke. It also lists the places where random-input (property) tests or a model would pay off, such as code that reads text from GitHub or a status that moves through steps, and says which ones a property test or a model already covers (`kit report hotspots` shows the same list on demand). When the project names a review checklist, the Runner now and then suggests a point for it; only the points the Owner ticks are added. If anything ever gets in without approval, the kit automatically opens a proposal to undo it.

   A model tries every order of events on such a status, like a push after the Owner's approval or a check that fails mid-review, and checks that the rules that must always hold still do; the kit has one for its own merge gate's rules.

### Risky actions need a yes every time

Some actions cost money or can't be taken back: publishing a release, a paid service, ordering parts. Each of these is set up as a **door**. The agent can't run it on its own. It asks first, in a GitHub issue called "kit: door requests", and waits until the Owner replies `kit door yes <id>`.

- A **one-way door** can't be undone, so the Owner has to say yes every single time.
- A **two-way door** can be undone, so the Owner can say yes once for a day, or until a date they pick.

A kit release is one such door. After the Owner's yes, the release's tests run once more (the dashboard shows them), the Gatekeeper tags the release, and GitHub then builds kit.pyz and publishes it, but only if it is exactly the file the Owner said yes to. A tag made outside the door is published only when the Owner starts the publish by hand.
For enrolled projects, `kit release` lists the exact build, projects and computers in one request. One yes lets each project take that build after its checks and reviews pass. Extra changes need separate approval. The computers wait for every project to finish before updating. See [one-time setup](setup/doors-and-review.md#one-approval-for-enrolled-projects).

To [add a Kit-ready project](setup/doors-and-review.md#add-a-project-on-existing-runners), the Agent names the project and its primary Runner. The Owner checks one request. Each enabled computer adds the project locally and reports back in the issue. Existing projects stay untouched. The next release waits for all reports and asks for a separate yes.

On a Mac, the dashboard exits with code 75 when the project switches Kit versions. The updater accepts that restart once the replacement has run for two minutes, owns the dashboard port and answers a local request. A failed check rolls back the launcher and the scheduled updater can retry. A Mac enrolled with release 16 needs an administrator to refresh its separate updater once. Updating the launcher alone leaves the old check in place.


Every reviewer must approve an automatic Kit upgrade, even one who normally only gives advice. The proposal shows the checksum verified for both the published file and the copy in the project. If a reviewer asks for proof, the agent can answer without changing the file. Kit asks the reviewer to check only the outstanding concerns, the answers and any problems introduced by a new edit. The upgrade waits for approval.

If apps can write directly to a private project's main branch, Kit groups projects that have the same writers in one warning. The Owner can accept that exact risk for verified Kit updates after checking the apps and any hidden bypass list. Check again if the writers or their permissions change. When GitHub hides the bypass list, each new revision of that ruleset also needs your confirmation. The warning stays visible, ordinary automatic merges stay off and each release still needs its own yes.

## What runs by itself, and what needs you

| Happens automatically | Needs the Owner |
|---|---|
| running every test and proof on each proposal | asking for the work |
| posting the evidence (pictures, logs) | looking at the evidence |
| ticking every habit it can confirm | deciding on the habits that were skipped |
| the second-opinion review, and starting the agent on new To fix items | ticking their own To fix items and a trusted reviewer's blockers, or overriding a completed review for one version with a reason |
| keeping the To fix list and nudging the agent | saying yes to add the change |
| stamping, adding, nightly tests, proposing to undo bad changes | saying yes to each risky action |
| setting up a machine or a project, step by step (`kit setup`), and taking a new kit release on the Runner (`sudo kit host update-launcher`) | the few GitHub clicks only a person can make: the organization, the agent's account and token, creating and installing the Gatekeeper App, and the reviewer's login |

## Where to look

- **The proposal on GitHub.** The description has the summary and the checklist. The comments below it have the evidence and the To fix list.
- **The dashboard** (`kit dashboard`). A live view of open proposals, what's waiting and the logs.
- **[docs/STATUS.md](STATUS.md).** Where the project stands and what's next.
- **[docs/CHANGELOG.md](CHANGELOG.md).** What has changed, one line per approved proposal.

## The settings file

Everything the Runner checks is listed in one file, `kit-settings`, and only the Owner can change it. Each line says what kind of check it is and gives it a name. Most lines also name a command to run: if the command finishes without an error, the check passes. A few are simple rules instead, like the `also-update` line in example 4.

```
check    tests        run="cd tests && python3 run_tests.py"
feature  "review loop"  proof="python3 tests/proofs/review_loop.py"
door     release-tag  one-way  run="python3 scripts/release_tag.py"
```

The kit doesn't care what the project is made of. A line can run any script, so the same process works for things that aren't software at all.

## Examples

The first example is how this repo works today. The other three show how a hardware project, such as a small robot, could use the same process. They're sketches: the kinds of lines are real, but each project would write its own scripts, and none of them come with the kit.

### 1. A software change (this repo)

The Owner asks for the dashboard to show two panels side by side. The agent writes a short plan, builds it, and adds a proof that opens the dashboard in a browser and takes screenshots. The Runner runs the proof again and posts the screenshots. The reviewer asks for a check on narrow screens, so the agent adds one. The Owner looks at the screenshots and says yes.

### 2. A change to a robot's code

The Owner asks: "let go of the hug if someone squeezes too hard." The project might add these lines:

```
check     firmware-build  run="arduino-cli compile --fqbn teensy:avr:teensy31 firmware/hug"
property  "squeeze detect"  run="python3 firmware/test/squeeze_fuzz.py"
feature   "arm hug"  proof="python3 hil/arm_hug.py"
```

- The first line makes sure the code still builds for the robot's board.
- The second (a **property** test) throws thousands of random squeeze readings at the code, to catch cases nobody would think to try. If one fails, the proposal shows exactly how to repeat it.
- The third runs on the real robot, plugged into the Runner. It loads the new code, starts a hug, records the air pressure and saves a chart. The Owner sees the chart on the proposal.

### 3. A change to the circuit

The Owner changes a resistor in the circuit drawing. A person usually makes the drawing in a design program, and the kit does the checking:

```
check  schematic-erc  run="kicad-cli sch erc --exit-code-violations elec/robot.kicad_sch"
check  pins-match     run="python3 scripts/check_pins.py"
check  bom-budget     run="python3 scripts/check_bom.py --max 100"
door   order-parts    one-way  run="python3 scripts/order_cart.py"
```

- The design program's own checker catches wiring mistakes.
- Two small scripts check that the code and the drawing agree on which wire goes where, and that the parts still fit the budget.
- Ordering parts is a one-way door, so nothing gets bought until the Owner says yes.

### 4. A 3D-printed part

The Owner wants the inner case 5 mm wider so the battery fits. The 3D model is written as a script, so the agent only changes one number.

```
check        part-fit    run="python3 cad/check_fit.py"
check        part-print  run="python3 scripts/slice_check.py cad/out/pod.stl --max-hours 6"
feature      "part renders"  proof="python3 cad/render_views.py"
also-update  docs/shell-spec.md  when=cad/
door         send-print  two-way  run="python3 scripts/send_print.py cad/out/pod.3mf"
```

- The fit check makes sure the part still sits inside the outer shell with room to spare, and that its walls aren't too thin.
- The print check prepares the print the way the printer would and fails if it would take too long. The print time and the amount of plastic show up on the proposal.
- The proof posts pictures of the part from several angles.
- The **also-update** line means that whenever the model changes, the written spec has to change too. That way whoever crochets the outer shell is never working from old measurements.
- Whether the part actually fits and feels right still takes a real test print. The kit can't judge that, and nice pictures don't prove it. So the Owner leaves a comment on the proposal, like "test print done?". The Owner's comments block approval until they tick them off, so the change can't go in before the part has been printed and tried.

## What the kit can't do

- It can't judge how something looks, feels or fits in real life. A person still checks that.
- Tests on real hardware are sometimes unreliable. A new proof only counts as a warning until it has passed several times, and the kit points out proofs that only pass on a second try (`kit flaky`).
- It only checks what it's told to check. A project gets the checks someone writes, and no more.
