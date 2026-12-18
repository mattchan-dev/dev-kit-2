# How the kit works (for non-engineers)

A plain-language tour for anyone who wants to understand what happens to a change before it lands, such as a program manager, a partner or a new teammate. You do not need to read code to follow it. Words the kit uses are in **bold** the first time; the [glossary](GLOSSARY.md) has the full list.

## The idea in brief

Think of it like a workshop with a quality inspector at the door.

- **AI assistants do the work.** Coding agents write the changes.
- **One person decides what ships.** That person is the **Owner**.
- **Every change is a proposal first.** It arrives as a **pull request** (PR), never straight into the official version.
- **An inspector checks every proposal.** A separate machine, the **Runner**, tests it, collects proof that it works, gets a second opinion, and lists anything wrong.
- **The assistant fixes what was found.** Then the inspector checks again.
- **The Owner gives the final yes.** They look only at the proof and the few things that need a human call.
- **Only a locked door lets changes in.** A robot account, the **Gatekeeper**, puts the approved change into the official version (`main`). Nothing else can.

```mermaid
flowchart LR
    A["🤖 AI assistant<br/>makes a change"] --> B["📋 Proposal<br/>(pull request)"]
    B --> C["🔍 Inspector<br/>tests it and<br/>collects proof"]
    C -->|"something's wrong"| A
    C -->|"all good"| D["🙋 Owner<br/>looks at the proof<br/>and says yes"]
    D --> E["🔒 Gatekeeper<br/>lets it in"]
    E --> F["✅ Official version"]
```

## Who is who

| Role | Who | What they do |
|---|---|---|
| Owner | a person | asks for work, approves changes and risky actions |
| **Agent** | an AI coding assistant, on its own account | does the work, answers every problem found |
| Runner | a computer the Owner controls (today a Mac) | tests each change and posts the results |
| **Reviewer** | a fresh AI session that did not write the change | reads it and gives a second opinion |
| Gatekeeper | a GitHub robot account | the only one allowed to update `main` |

## A change, start to finish

```mermaid
flowchart LR
    owner[Owner asks] --> agent[Agent builds and proves it]
    agent --> pr[Pull request]
    pr --> runner[Runner checks, posts evidence, reviewer reads]
    runner -->|problems| tofix[To fix list]
    tofix --> agent
    runner -->|all clear| signoff[Owner reads evidence and says yes]
    signoff --> gate[Gatekeeper merges into main]
```

1. **The Owner asks.** For example: "the hug should let go if it is squeezed too hard." For anything new, the agent first writes a short plan (a page in `docs/plans/`) so the design can be questioned before work starts.
2. **The agent works in its own copy.** It never touches the official version directly. It runs the quick checks on its own machine as it goes.
3. **The agent shows it working.** Each **feature** has a small script, its **proof**, that uses the feature the way a person would and saves what it saw (its **evidence**): screenshots, logs, a plot. The agent runs the proofs its change touches (`kit test-drive`).
4. **The agent opens the PR.** One command (`kit pr`) writes the change log entry, fills in a checklist of good habits (the **preflight** list; see [PREFLIGHT.md](../PREFLIGHT.md)) and attaches its proof.
5. **The Runner checks it on its own.** It does not trust the agent's results. It builds exactly what would land, runs every check as a restricted user, reruns the proofs, and posts the evidence on the PR. A fresh reviewer session reads the change.
6. **Problems come back as one list.** Failed checks, reviewer findings and the Owner's own comments go into a single **To fix** list on the PR. The agent fixes each item and pushes again, or answers it with a reason ("won't fix: ..."). After a set number of rounds (three in this repo) the loop stops and hands the PR to the Owner.
7. **The Owner decides.** The Owner reads the evidence and a short **sign-off box** that lists only the habits that were skipped. Everything the kit could prove is already ticked. With the Owner's yes, the Runner signs a **pass certificate** for that exact version, and the Gatekeeper merges it.
8. **Safety nets keep running.** Every night the Runner tests the whole official version again and opens an issue if something broke. Anything that reaches `main` without a certificate is undone automatically with a revert PR.

### Risky actions: doors

Some actions cost money or cannot be undone: publishing a release, a paid service call, ordering parts. Each is listed as a **door**, and the agent can only run it by name through the kit. Whenever a door needs a yes, the kit posts a request in an issue called "kit: door requests" and stops. It runs only after the Owner answers `kit door yes <id>` there.

- A **one-way door** cannot be undone, so the Owner says yes every single time.
- A **two-way door** can be undone, so the Owner may say yes to it for a day or until a date.

## What is automatic, and what needs a person

| Automatic (the kit and the Runner) | Needs the Owner |
|---|---|
| running every check and proof on each PR | asking for the work |
| posting evidence (pictures, logs) on the PR | reading the evidence |
| ticking every habit it can prove | judging the habits marked "skipped" |
| the fresh-session review | ticking the Owner's own To fix items |
| the To fix list and waking the agent | saying yes to merge |
| signing, merging, nightly runs, auto-revert | saying yes to each door |

## Where to look

- **A PR on GitHub:** the description holds the summary and the preflight list; the comments hold the evidence and the To fix list.
- **The dashboard** (`kit dashboard`): open PRs, queues and logs, live.
- **[docs/STATUS.md](STATUS.md):** where the project stands and the next step.
- **[docs/CHANGELOG.md](CHANGELOG.md):** what changed, one line per merged PR.

## The rules file: `kit-settings`

What the Runner checks is set in one file, `kit-settings`, which only the Owner can change. Each line is one row: what kind it is, a name, and the command it runs. A command passes if it finishes without an error.

```
check    tests        run="cd tests && python3 -m unittest discover -s ."
feature  "review loop"  proof="python3 tests/proofs/review_loop.py"
door     release-tag  one-way  run="python3 scripts/release_tag.py"
```

The kit does not know or care what language the project is in. A row can run any script, which is why the same gate can be used for things that are not software.

## Worked examples

The first example is how this repo works today. The other three show how a hardware project could use the same gate. They are illustrations: the rows below are the kit's real row kinds, but the scripts they name would be written for that project, and none of them ships with the kit.

### 1. A software change (this repo)

The Owner asks for the dashboard to show two panels side by side. The agent writes a plan, builds it, and adds a proof that opens the dashboard in a browser and takes screenshots. The Runner reruns the proof and posts the screenshots on the PR. The reviewer asks for a narrow-screen check; the agent adds it. The Owner looks at the screenshots and says yes.

### 2. A firmware change (a robot's control code)

The Owner asks: "release the hug if it is squeezed too hard." Rows a project might add:

```
check     firmware-build  run="arduino-cli compile --fqbn teensy:avr:teensy31 firmware/hug"
property  "squeeze detect"  run="python3 firmware/test/squeeze_fuzz.py"
feature   "arm hug"  proof="python3 hil/arm_hug.py"
```

- The build check confirms the code still compiles for the board.
- The **property** row throws thousands of random pressure readings at the squeeze logic to find cases a person would not think to try. If one fails, the PR shows the exact command to replay it.
- The proof runs on real hardware plugged into the Runner: it loads the new code onto the board, starts a hug, records the pressure, and saves a plot. The Owner sees the curve on the PR.

### 3. A circuit change (the schematic)

The Owner changes a resistor in the circuit drawing. Here a person usually does the drawing in the design tool, and the kit does the checking:

```
check  schematic-erc  run="kicad-cli sch erc --exit-code-violations elec/robot.kicad_sch"
check  pins-match     run="python3 scripts/check_pins.py"
check  bom-budget     run="python3 scripts/check_bom.py --max 100"
door   order-parts    one-way  run="python3 scripts/order_cart.py"
```

- The circuit tool's own rule check catches wiring mistakes.
- Small project scripts check that the pins in the code match the drawing, and that the parts list stays within budget.
- Ordering the parts is a one-way door: nothing is bought until the Owner says yes.

### 4. A 3D-printed part

The Owner asks for the inner case to be 5 mm wider to fit the battery. With a 3D model written as a script, the agent changes one number.

```
check        part-fit    run="python3 cad/check_fit.py"
check        part-print  run="python3 scripts/slice_check.py cad/out/pod.stl --max-hours 6"
feature      "part renders"  proof="python3 cad/render_views.py"
also-update  docs/shell-spec.md  when=cad/
door         send-print  two-way  run="python3 scripts/send_print.py cad/out/pod.3mf"
```

- The fit check confirms the part sits inside the outer shell with room to spare and that its walls are thick enough.
- The print check runs the printer's slicer and fails if the print would take too long; the time and grams go on the PR.
- The proof posts pictures of the part from several angles.
- The **also-update** rule means a change to the model must also update the written spec, so whoever builds the outer shell is never working from old numbers.
- Whether the part really fits and feels right still needs a test print, and the kit cannot judge that: a passing render proof says nothing about fit. The Owner holds it with a comment on the PR such as "test print done?". Every Owner comment becomes an item on the To fix list that blocks the merge until the Owner ticks it, so the change cannot land before the part has been printed.

## What the kit cannot do

- It cannot judge look, feel or fit in the physical world; a person still checks those.
- Tests on real hardware can be flaky. A new proof is advisory until it has passed on `main` several times, and the kit reports proofs that pass only on a retry (`kit flaky`).
- It checks what the rows ask. A project only gets the checks someone writes.
