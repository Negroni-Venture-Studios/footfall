# Phase 2's runs on a droplet

Footfall tested [Tiny Tasks](../demo-app/README.md) on a droplet and produced a merged report of 17 groups. The run cost $0.61 against a ceiling of $12. The day's ceiling was $50. Phase 2 is done when a run produces a merged report. This run produced one.

Tiny Tasks is the demo app, with twelve planted bugs. The testers and the scripted checks found 9 of them. On 2 December 2026 Footfall tested it twice on the same droplet as phase 1. In the full run the scripted checks went first, then all twelve personas, then the merge. The quick run was the scripted checks alone. Two faults in Footfall showed up in the full run. Each put findings that Footfall itself caused into the report.

## The setup

The droplet is in London and runs Ubuntu 24.04.5. It has 4 vCPUs and 8 GB of memory. It runs Docker Engine 29.10.1 and gVisor's `runsc` release 20261026. Both runs used commit 53b4dca.

Before the runs the isolation suite ran on the droplet as it does in CI. Of the 48 tests in its sandbox group, 47 passed. The end-to-end test and the 8 checks the workflow makes on the host all passed. The other test failed because it only means something inside a GitHub Actions job.

Each run was `footfall run /repo/demo-app --wait` inside the development stack, with all twelve personas named. The full run used `claude-sonnet-5-5` and a ceiling of $12. The quick run added `--quick`.

## The two runs

| | Full run | Quick run |
|---|---|---|
| Run id | `r_dh624v254lyp3upohv3fqdlmfm` | `r_7juh5rmycinx6iw7uolw7ykbd4` |
| Time from start to finish | 2 min 25 s | 52 s |
| Preparing the app and the scripted checks | 67 s | 52 s |
| The personas, from the first start to the last report | 66 s | Not run |
| Longest persona | 43 s | Not run |
| The merge | 12 s | Not run |
| Problems the scripted checks found | 59 | 59 |
| Testers' findings | 61 | None |
| Actions | 74 | None |
| Cost | $0.61 | $0.00 |

The times come from the run's own record. The command first copies the app and then checks on the run every 2 seconds. Timed around the command the two runs took 2 min 32 s and 59 s.

Every persona finished on its own by calling `finish`. The most any persona cost was $0.09.

| Persona | Device | Engine | Findings | Actions | Cost | Seconds |
|---|---|---|---|---|---|---|
| edge-cases | iPad | WebKit | 5 | 9 | $0.09 | 39 |
| first-visit | iPhone SE | WebKit | 5 | 6 | $0.04 | 27 |
| in-a-hurry | Laptop (Safari) | WebKit | 5 | 6 | $0.06 | 35 |
| largest-text | iPhone SE | WebKit | 4 | 3 | $0.02 | 20 |
| less-motion | iPhone 13 | WebKit | 6 | 11 | $0.06 | 42 |
| long-labels | Laptop (Chrome) | Chromium | 5 | 1 | $0.03 | 14 |
| low-vision | Pixel 7 | Chromium | 5 | 7 | $0.04 | 30 |
| one-handed | Pixel 5 | Chromium | 6 | 9 | $0.06 | 43 |
| right-to-left | Pixel 7 | Chromium | 5 | 4 | $0.04 | 26 |
| skims | Pixel 7 | Chromium | 5 | 5 | $0.04 | 25 |
| tablet-layout | iPad Mini | WebKit | 5 | 7 | $0.07 | 32 |
| unusual-text | Galaxy S9+ | Chromium | 5 | 6 | $0.04 | 38 |

## The merged report

The merge put all 120 findings into 17 groups. The testers wrote 61 of them and the scripted checks found 59. The merge called 6 groups bugs, 5 accessibility problems, and 6 usability problems. It called none a likely test artefact.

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

The merge joined the scripted checks' findings to the testers' only for the page that scrolls sideways. Bug 9 has two groups. The testers' twelve findings are about the settings link. The scripted checks' 18 are about controls with no name. On every page that control is the settings link. Bug 8 is split the same way, between the delete control and the small touch targets.

Footfall itself caused two of these problems. One is the finding that Mark done changed the wrong task. The other is part of the console errors on WebKit. The merge called both bugs.

## The planted bugs

| Bug | Found by |
|---|---|
| 1. Every sign-in error says "Something went wrong" | No |
| 2. Search is case-sensitive | Narrowly: in-a-hurry and edge-cases |
| 3. Empty tasks can be added | No |
| 4. The header is cut off at 200% text | low-vision |
| 5. "1 tasks left" | No |
| 6. No empty state | in-a-hurry and edge-cases |
| 7. Task text is unreadable in dark mode | All six personas with a dark colour scheme |
| 8. The delete control is tiny and permanent | Ten personas, and the touch-target check |
| 9. The settings button has no accessible name | All twelve, and the accessible-name check |
| 10. The toolbar overflows small phones | Eight personas, and the check for sideways scrolling |
| 11. Due dates always show the month first | Four personas, in Arabic, German, French, and Spanish |
| 12. The settings page throws a JavaScript error | The scripted checks, on all nine devices |

The testers found 8 of bugs 1 to 11, as many as in phase 1's first run. The scripted checks found bug 12. Together they found 9 of the twelve.

Bug 2 counts narrowly, as it did in phase 1. in-a-hurry searched for "Istanbul" and edge-cases for "istanbul". Both missed the task about the İstanbul trip. The Turkish dotted İ is a different letter from I. No tester searched for a word that differed only in case. Without bug 2 the testers found 7.

The scripted checks found bug 12 on `/settings` on every device the twelve personas use. Chromium logs it as "TypeError: Cannot read properties of null (reading 'addEventListener')". WebKit logs "TypeError: null is not an object (evaluating 'picker.addEventListener')". No tester reported it because it shows only in the console.

The testers missed bugs 1, 3, and 5. Each needs a deliberate act: a wrong password, Add task with nothing typed, or deleting tasks until one is left. less-motion signed out and back in with the right password. The brief asks for none of the three. It has not changed since phase 1.

## Why the testers took few actions

The twelve testers took 74 actions between them. The most any took was 11. long-labels took one action and reported five findings. All twelve called `finish` themselves. None came near the 40 actions the brief allows, or the $1 and 10 minutes each persona may spend. The run's spend stayed at 5% of its ceiling.

The testers decided to stop there. Several wrote in their summaries which parts of the task they had not tried. The testers' prompt, the brief, and the personas are the same as in phase 1. Phase 1's runs took 76 and 78 actions. A tester sees the brief, its persona, and the screen after each action. The scripted checks' findings never reach it.

A tester finishes when it judges its goal met. long-labels' goal is to check that each label on every settings page fits. Tiny Tasks has one settings page. long-labels opened it, saw that every label fitted, and finished. Its five findings came from the two screens it saw. Footfall lists accessibility warnings with each screen. The first screen's warnings include the settings link as a control with no name and the delete buttons as touch targets 16 by 16 pixels. In long-labels' dark colour scheme the task titles on that screen were hard to read. The settings page showed its English labels and its empty Preferences section.

## What the runs found in Footfall

- **Taps on a wide page.** low-vision uses a Pixel 7 at 200% text. There Tiny Tasks is 562 pixels wide on a screen 412 pixels wide. After a scroll low-vision asked to tap "Mark done: Buy oat milk". Footfall tapped 306 pixels below that button. The tap hit the button for "Book train to Cardiff". That task went back to not done. low-vision reported it as a bug in the app. low-vision made the same tap in phase 1's first run, also 306 pixels out. #24 made the tester wait for a scroll to stop. The tap still missed. Chromium on a phone causes the 306 pixels. When a page is wider than the screen, Chromium gives it a layout viewport as wide as the page and in the screen's proportions. Here that is 562 by 1,145 pixels, on a screen of 412 by 839. The visible part of the page can then move 306 pixels down inside the layout viewport while `scrollY` stays where it is. [`snapshot.js`](../footfall/tester/snapshot.js) uses `getBoundingClientRect` to read each element's position relative to the layout viewport. Playwright takes the screenshot and makes the tap relative to the visible part. `WHERE_JS` in [`tools.py`](../footfall/tester/tools.py) reads only `scrollX` and `scrollY`. The wait for stillness and the check that the page kept still both rely on it. Neither detects the gap. The fault needs a Chromium phone, a page wider than the screen, and a scroll before the tap. Taps after a scroll in WebKit landed on their targets. [#45](https://github.com/Negroni-Venture-Studios/footfall/pull/45) fixes it.
- **Console errors from screenshots.** Playwright adds an empty `<style>` element to a WebKit page before each screenshot and removes it afterwards. Tiny Tasks' content security policy refuses inline styles. WebKit then logs "Refused to apply a stylesheet" as a console error. The scripted checks read the console until their screenshot is done. On the five WebKit devices they found an error that Footfall caused on every page. Five of the 14 console findings hold only that error. The other five WebKit findings hold it beside bug 12's TypeError. In Chromium Playwright adds no style. The four Chromium devices logged only bug 12's error. The scripted checks now stop reading the console before they take their screenshot.

## Cost

The full run cost $0.61, 5% of its $12 ceiling. The merge's one model call cost $0.02 of that. The quick run used no model and cost nothing. Phase 1's two runs cost $0.58 and $0.61.

The day's spend was $0.61 of its $50 ceiling. `footfall runs` lists every run in the orchestrator's database. Four were made on 2 December. Besides these two, the isolation suite's end-to-end tests made two with a scripted model. `footfall status` gives what each one spent: $0.61 for the full run and $0.00 for each of the other three. The day starts again at midnight UTC. With no `FOOTFALL_DAILY_SPEND_USD` in the development stack's compose file the ceiling is its default of $50.

## Memory

With twelve personas the browsers container peaked at 2,098 MiB. That is 51% of its limit. The limit is 1 GiB plus 256 MiB for each persona. Twelve personas get 4 GiB. In phase 1 the browsers peaked at 1,985 and 1,940 MiB under a fixed 2 GiB.

`scripts/measure_memory.py` sampled each container through the full run and read each one's own peak from its cgroup.

| Role | Containers | Limit (MiB) | Phase 1, second run (MiB) | Phase 2 (MiB) |
|---|---|---|---|---|
| browsers | 1 | 4,096 | 1,940 | 2,098 |
| app | One per persona, and one for the scripted checks | 512 | 49 | 67 |
| orchestrator | 1 | None | 200 | 392 |
| runner | 1 | None | 96 | 113 |
| proxy | 1 | None | 96 | 110 |
| seed | 1 | 512 | 29 | 28 |

The orchestrator, the runner, and the proxy started a minute before the full run. Their peaks cover that minute too.

At its busiest moment the whole stack used 3,061 MiB, against 2,706 MiB in phase 1. With the browsers at their limit a run of twelve could reach about 5,100 MiB. That is 3,061 MiB less the browsers' sampled peak of 2,083 MiB, plus 4,096 MiB. A droplet with 8 GB holds that.
