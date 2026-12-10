# What Footfall's runs found and cost

Footfall has tested its demo app [Tiny Tasks](../demo-app/README.md) four times in full on a droplet with 4 vCPUs and 8 GB of memory. Each run found between 6 and 9 of the app's twelve planted bugs and cost between $0.25 and $0.61. The runs were on 27 November, 2 December, and 10 December 2026. The two on 27 November ended phase 1 of the [build order](design.md#build-order), the one on 2 December ended phase 2, and the last tested release 0.3.0. This page gives every figure measured in them.

| | 27 November, first run | 27 November, second run | 2 December | 10 December |
|---|---|---|---|---|
| Footfall | `main` at 9517816 | 70ff324 | 53b4dca | Release 0.3.0 |
| Run id | Not recorded | Not recorded | `r_dh624v254lyp3upohv3fqdlmfm` | `r_av3t2krecs74yrh32fugudf6a3` |
| Started from | `footfall test` | `footfall test` | `footfall run --wait` | The Runs page |
| Personas | 12 | 12 | 12 | 6 |
| Testers' findings | 57 | 59 | 61 | 28 |
| Scripted checks' findings | None | None | 59 | 26 |
| Planted bugs found, of 12 | 8 | 9 | 9 | 6 |
| Cost | $0.58 | $0.61 | $0.61 | $0.25 |
| Time | 2 min 24 s | 2 min 33 s | 2 min 25 s | 1 min 52 s |

All four runs used the model `claude-sonnet-5-5`. Phase 2 added the scripted checks and the merge. The scripted checks find problems without a model. The merge groups the findings. The first three runs were started with commands of the development stack, which [CONTRIBUTING.md](../CONTRIBUTING.md#the-development-stack) describes. They named all twelve personas. The 10 December run used the six that Tiny Tasks' manifest lists.

## What the runs found

Tiny Tasks has twelve planted bugs. Each is a problem that a person on a particular device would meet. [demo-app/BUGS.md](../demo-app/BUGS.md) describes them. The default brief mentions none of them.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/bugs-found-dark.svg">
  <img alt="A bar chart of the planted bugs that each full run of Tiny Tasks found, of twelve. On 27 November twelve personas found 8 and then 9. On 2 December the testers found 8 and the scripted checks found bug 12, for 9. On 10 December six personas found 5 and the scripted checks found bug 12, for 6." src="images/diagrams/bugs-found-light.svg">
</picture>

*Planted bugs found by each full run.*

Each cell names the personas that found the bug. A persona is one of the twelve people in [docs/personas.md](personas.md) that a tester plays.

| Bug | 27 November, first run | 27 November, second run | 2 December | 10 December |
|---|---|---|---|---|
| 1. Every sign-in error says "Something went wrong" | No | `one-handed` | No | No |
| 2. Search is case-sensitive | Narrowly | Narrowly: `edge-cases` | Narrowly: `in-a-hurry` and `edge-cases` | No |
| 3. Empty tasks can be added | No | No | No | No |
| 4. The header is cut off at 200% text | Yes | `low-vision` and `largest-text` | `low-vision` | No |
| 5. "1 tasks left" | No | No | No | No |
| 6. No empty state | Yes | `edge-cases` and `unusual-text` | `in-a-hurry` and `edge-cases` | No |
| 7. Task text is unreadable in dark mode | Yes | Six personas | All six with a dark colour scheme | `skims` and `largest-text` |
| 8. The delete control is tiny and permanent | Yes | Nine personas | Ten personas, and the touch-target check | Five personas, and the touch-target check |
| 9. The settings button has no accessible name | Yes | All twelve | All twelve, and the accessible-name check | All six, and the accessible-name check |
| 10. The toolbar overflows small phones | Yes | Eight personas | Eight personas, and the check for sideways scrolling | All six, and the check for sideways scrolling |
| 11. Due dates always show the month first | Yes | Six personas | Four personas | `less-motion` and `right-to-left` |
| 12. The settings page throws a JavaScript error | No | No | The scripted checks | The scripted checks |

On 10 December the testers found bugs 7 to 11, and the scripted checks found bug 12. The run found fewer because it ran half the personas. Where the reports say who found them, only `edge-cases`, `in-a-hurry`, `one-handed`, and `unusual-text` found bugs 1, 2, and 6. None of those four ran that day. `low-vision` ran and reported the page cut off at its right edge, but not the header of bug 4.

Bug 2 counts narrowly. The Turkish dotted İ is a different letter from I. In phase 1 `edge-cases` searched for "istanbul" and missed the task that begins "İstanbul". On 2 December `in-a-hurry` searched for "Istanbul" and `edge-cases` for "istanbul". Neither search tested case on its own. Without bug 2 the testers found 7 and 8 of the first eleven bugs in phase 1 and 7 on 2 December.

Bug 1 came through a fault in Footfall. In the second run `one-handed` typed its username, a tab, and its password in one call. The tab went into the field as a character. The form went with an empty password. The app answered with the one vague message it gives for every mistake. The tester now presses the Tab key.

No run found bugs 3 or 5. Each needs a deliberate act: pressing Add task with nothing typed, or deleting tasks until one is left. The brief asks for neither.

Bug 12 shows only in the browser's console. No tester sees it. The scripted checks found it on `/settings` on every device. Chromium logs "TypeError: Cannot read properties of null (reading 'addEventListener')". WebKit logs "TypeError: null is not an object (evaluating 'picker.addEventListener')". Phase 1 had no scripted checks.

### The merged report

Since phase 2 Footfall merges the testers' findings and the scripted checks' into groups, one for each problem. On 2 December the merge put 120 findings into 17 groups. It called none a likely test artefact.

| Class | Severity | Group | Testers' findings | Scripted findings |
|---|---|---|---|---|
| Bug | Major | Console errors | 0 | 14 |
| Bug | Major | The page scrolls sideways and the search row is cut off | 8 | 8 |
| Bug | Major | Search misses the İstanbul task | 2 | 0 |
| Bug | Major | The language, direction, and dates ignore the locale | 4 | 0 |
| Bug | Major | Mark done changed the wrong task | 1 | 0 |
| Bug | Minor | The count ignores a search, and an empty search shows nothing | 4 | 0 |
| Accessibility | Major | Controls with no accessible name | 0 | 18 |
| Accessibility | Major | Task titles are unreadable in dark mode | 6 | 0 |
| Accessibility | Major | Due dates are cut off at 200% text | 1 | 0 |
| Accessibility | Minor | The settings link has no accessible name | 12 | 0 |
| Accessibility | Minor | Touch targets under 44 by 44 pixels | 0 | 19 |
| Usability | Major | The delete control is tiny and permanent | 9 | 0 |
| Usability | Minor | Nothing shows that a task was added | 5 | 0 |
| Usability | Minor | Mark done goes back to the top of the page | 1 | 0 |
| Usability | Minor | Task titles squeeze into a narrow column | 3 | 0 |
| Usability | Minor | The tablet layout stays one narrow column | 1 | 0 |
| Usability | Cosmetic | The settings page is nearly empty | 4 | 0 |

Footfall itself caused two of these problems. The group "Mark done changed the wrong task" came from a tap after a scroll. Part of the console errors came from Footfall's screenshots on WebKit. [What the runs found in Footfall](#what-the-runs-found-in-footfall) describes both faults.

That merge joined the scripted checks' findings to the testers' only for the page that scrolls sideways. Bugs 8 and 9 each have two groups: the testers' findings and the scripted checks' describe the same control in different words.

On 10 December the merge put 54 findings into 10 groups. It joined the two kinds of finding in three of them.

| Class | Severity | Group | Testers' findings | Scripted findings |
|---|---|---|---|---|
| Accessibility | Major | Controls have no accessible name | 5 | 6 |
| Bug | Major | The page scrolls sideways and content is clipped at the right edge | 7 | 6 |
| Bug | Major | Console errors on the settings page | 0 | 3 |
| Usability | Major | No localisation or right-to-left support | 2 | 0 |
| Accessibility | Major | Task titles have low contrast in dark mode | 2 | 0 |
| Usability | Major | Tiny delete buttons without confirmation | 1 | 0 |
| Accessibility | Minor | Touch targets smaller than 44 pixels | 1 | 11 |
| Usability | Minor | Cramped task rows and awkward text wrapping | 2 | 0 |
| Usability | Minor | No feedback after task actions, and the page jumps to the top | 5 | 0 |
| Usability | Cosmetic | The settings page's Preferences section is empty | 3 | 0 |

### Problems nobody planted

The testers also found real problems that `BUGS.md` does not list. The runs on all three dates reported the first five.

- After every action the page reloads at the top. Nothing on screen says a task was added. A new task goes to the bottom of a long list.
- The count of tasks left ignores a search. It says 9 while one task shows.
- Beside the wide buttons, task titles squeeze into a column one word wide.
- The settings page has a Preferences heading with nothing under it.
- The app is only in English. It keeps a left-to-right layout for Arabic.
- At large text the due dates are cut off at the right edge of each task. One tester reported it on 2 December and three on 10 December.
- On an iPad Mini the layout stays one narrow column. Only `tablet-layout` uses an iPad Mini. It did not run on 10 December.

### What the runs found in Footfall

The runs, and the isolation tests around them, found faults in Footfall itself. Footfall has fixed each of them.

- **A tap after a scroll.** `low-vision` uses a Pixel 7 at 200% text. There Tiny Tasks is 562 pixels wide on a screen 412 pixels wide. When a page is wider than the screen, Chromium gives it a layout viewport as wide as the page. A scroll can then move the visible part 306 pixels down inside that viewport while `scrollY` stays where it is. Footfall measured elements from the top of the layout. Playwright tapped from the top of the screen. In both phases a tap on "Mark done: Buy oat milk" landed 306 pixels lower, on another task. `low-vision` reported it as a bug in the app. [#45](https://github.com/Negroni-Venture-Studios/footfall/pull/45) fixed it.
- **Reading a page in motion.** A tap posted a form. The tester read the screen before the app replied. WebKit then gave it the page the tap had left. Five WebKit personas reported a black screen. The tester now waits for a navigation it started and for the page to stop moving. The second run had no black screen.
- **Steps that fail at once.** In CI an install exited at once. Docker had already cleared its network details. The runner reported a missing address in place of the exit code. The runner now asks Docker whether the container has stopped.
- **Console errors from screenshots.** Playwright adds an empty `<style>` element to a WebKit page before each screenshot. Tiny Tasks' content security policy refuses inline styles. WebKit then logs an error. On 2 December the scripted checks found that error on every page of the five WebKit devices. They now stop reading the console before they take their screenshot.

One mistake in phase 1 was the model's. `edge-cases` deleted the wrong task by reusing an element number from an earlier screen.

## What they cost

The four runs cost $0.58, $0.61, $0.61, and $0.25. Each ran under the default ceiling of $12 a run. The runs on 2 and 10 December also had a ceiling of $50 a day for the instance. None used more than about 5% of its run's ceiling. With twelve personas a run cost about 5 cents a persona: $0.58 and $0.61 over twelve is $0.048 and $0.051. The six personas on 10 December cost $0.042 each.

The most any persona cost was $0.11 in phase 1 and $0.09 on 2 December. The merge's one model call cost $0.02 of the 2 December run. A quick run uses no model and costs nothing. [docs/configuration.md](configuration.md) says how to change the ceilings.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/cost-dark.svg">
  <img alt="A bar chart of the cost of each full run of Tiny Tasks. The two runs of 27 November cost $0.58 and $0.61 with twelve personas. The run of 2 December cost $0.61 with twelve personas. The run of 10 December cost $0.25 with six personas." src="images/diagrams/cost-light.svg">
</picture>

*The cost of each full run.*

## Memory

All the personas in a run share one browsers container. It uses the most memory. In phase 1 twelve personas peaked at 1,985 MiB, 97% of the 2 GiB that the browsers had then. The browsers now get 1 GiB and 256 MiB for each persona. That makes 4 GiB for twelve. On 2 December twelve personas peaked at 2,098 MiB, 51% of that.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/memory-dark.svg">
  <img alt="A bar chart of two runs of twelve personas on a droplet with 4 vCPUs and 8 GB, on 27 November and 2 December 2026. One browsers container served all twelve personas. It peaked at 1,985 MiB under the 2 GiB limit it had then, and at 2,098 MiB under its limit now of 4 GiB. Each app copy peaked at 47 and then 67 MiB of 512. The orchestrator peaked at 200 and 392 MiB of the 1,024 it now has. The egress proxy peaked at 96 and 110 MiB of 256, and the runner at 96 and 113 of 256. The seed step peaked at 31 and 28 MiB of 512." src="images/diagrams/memory-light.svg">
</picture>

*Peak memory of each container in two runs of twelve personas.*

| Role | Containers | Limit on a server (MiB) | 2 personas (MiB) | 27 November, first run (MiB) | 27 November, second run (MiB) | 2 December (MiB) |
|---|---|---|---|---|---|---|
| browsers | 1 | 1,024 and 256 for each persona | 519 | 1,985 | 1,940 | 2,098 |
| app | One per persona, and one for the scripted checks since phase 2 | 512 | 47 | 47 | 49 | 67 |
| orchestrator | 1 | 1,024 | 288 | 200 | 200 | 392 |
| runner | 1 | 256 | 94 | 96 | 96 | 113 |
| proxy | 1 | 256 | 97 | 96 | 96 | 110 |
| seed | 1 | 512 | 28 | 31 | 29 | 28 |

`scripts/measure_memory.py` sampled each container through each run and read its peak from its cgroup. The two-persona figures come from an end-to-end test on the same droplet, with a scripted model. It is one of the isolation tests, which start real containers under gVisor. The orchestrator's figure there includes the suite's own test runner. On 2 December the orchestrator, the runner, and the proxy started a minute before the run. Their peaks include that minute. The 10 December run was not measured.

At its busiest moment the whole stack used 2,706 MiB in phase 1 and 3,061 MiB on 2 December. The browsers' highest sample was 2,083 MiB, a little under the 2,098 MiB their cgroup recorded. With the browsers at their limit a run of twelve could therefore reach about 5,100 MiB. That is 3,061 MiB less 2,083 MiB, plus 4,096 MiB. On a server the web process and Caddy may use up to 512 and 256 MiB more. A droplet with 8 GB holds that. One with 4 GB would not.

## Time

| | 27 November, first run | 27 November, second run | 2 December | 10 December |
|---|---|---|---|---|
| Start to finish | 2 min 24 s | 2 min 33 s | 2 min 25 s | 1 min 52 s |
| Preparing the app | 22 s | Not recorded | 67 s, with the scripted checks | Not recorded |
| Longest persona | 64 s | 66 s | 43 s | Not recorded |
| The merge | No merge | No merge | 12 s | Not recorded |

Phase 1's times run to the last tester's report. The later times come from the run's own record. Timed around the command, the 2 December run took 2 min 32 s. A quick run on 2 December took 52 s. A quick run only prepares the app and runs the scripted checks.

Most of a run is preparing the app and then the personas. The personas run at the same time. On 2 December preparing the app and the scripted checks took 67 s. The personas took 66 s from the first start to the last report. The merge took 12 s.

## Why the testers take few actions

The twelve testers took 76, 78, and 74 actions in the first three runs, about six each. On 2 December the most any took was 11, against the 40 a tester could then take. `long-labels` took one action and reported five findings. Every tester called `finish` itself.

A tester finishes when it judges its goal met. `long-labels`' goal is to check that each label on every settings page fits. Tiny Tasks has one settings page. `long-labels` opened it, saw that every label fitted, and finished. Its five findings came from the two screens it saw. Footfall lists accessibility warnings with each screen. Those warnings gave it the unnamed settings link and the small delete buttons. A tester sees the brief, its persona, and the screen after each action. The scripted checks' findings never reach it.

## How the runs were set up

Phase 1's two runs were on 27 November 2026 and phase 2's on 2 December 2026. They used one droplet in London with 4 vCPUs, 8 GB of memory, and a 160 GB disk. It ran Ubuntu 24.04.5, Docker Engine 29.10.1, and gVisor's `runsc` release 20261026. Its cloud firewall let in only SSH. Each run went through the development stack in [deploy/dev/compose.yaml](../deploy/dev/compose.yaml).

Before each phase's runs the isolation suite ran on the droplet as it does in CI. In phase 1, 46 of its 48 tests passed. In phase 2, 47 of 48 passed. The end-to-end test and the 8 checks the workflow makes on the host passed both times. The tests that failed check things that exist only in a GitHub Actions job. On the phase 1 droplet the isolation suite took 15 min 50 s. A GitHub Actions runner also has 4 vCPUs. The suite takes 7 to 8 minutes there.

The run on 10 December 2026 used a droplet of the same size and the same versions, apart from gVisor's release 20261130. It ran Footfall 0.3.0 behind Caddy, set up as [the deployment guide](deploy-digitalocean.md) describes. The run was started from the Runs page on a repository that holds a copy of Tiny Tasks. The run's settings were at their defaults.

## Each tester

This table gives each persona's figures from the second run of 27 November, then from 2 December.

| Persona | Device | Engine | Findings | Actions | Cost | Seconds |
|---|---|---|---|---|---|---|
| `edge-cases` | iPad | WebKit | 5 and 5 | 11 and 9 | $0.11 and $0.09 | 64 and 39 |
| `first-visit` | iPhone SE | WebKit | 5 and 5 | 4 and 6 | $0.03 and $0.04 | 30 and 27 |
| `in-a-hurry` | Laptop (Safari) | WebKit | 4 and 5 | 5 and 6 | $0.05 and $0.06 | 33 and 35 |
| `largest-text` | iPhone SE | WebKit | 4 and 4 | 1 and 3 | $0.02 and $0.02 | 11 and 20 |
| `less-motion` | iPhone 13 | WebKit | 6 and 6 | 5 and 11 | $0.04 and $0.06 | 37 and 42 |
| `long-labels` | Laptop (Chrome) | Chromium | 5 and 5 | 1 and 1 | $0.03 and $0.03 | 18 and 14 |
| `low-vision` | Pixel 7 | Chromium | 4 and 5 | 9 and 7 | $0.05 and $0.04 | 41 and 30 |
| `one-handed` | Pixel 5 | Chromium | 7 and 6 | 17 and 9 | $0.10 and $0.06 | 66 and 43 |
| `right-to-left` | Pixel 7 | Chromium | 5 and 5 | 4 and 4 | $0.03 and $0.04 | 28 and 26 |
| `skims` | Pixel 7 | Chromium | 4 and 5 | 5 and 5 | $0.04 and $0.04 | 35 and 25 |
| `tablet-layout` | iPad Mini | WebKit | 4 and 5 | 6 and 7 | $0.06 and $0.07 | 42 and 32 |
| `unusual-text` | Galaxy S9+ | Chromium | 6 and 5 | 10 and 6 | $0.06 and $0.04 | 55 and 38 |

On 10 December `largest-text` reported 5 findings, `low-vision` 6, `skims` 4, `less-motion` 6, `right-to-left` 3, and `first-visit` 4.
