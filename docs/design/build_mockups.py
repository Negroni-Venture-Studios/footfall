"""Build the mockups of Footfall's pages in docs/design/mockups/.

Run: python3 docs/design/build_mockups.py

Each page shares one header and footer, which this script writes once. Icons are put inline
from footfall/web/static/icons/, as the product's template tag will put them. The data is made up.
The two mockups for phase 5, the device wall and the report, are not built here.
"""

import html
import pathlib
import re
from typing import Literal

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "mockups"
ICONS = HERE.parent.parent / "footfall" / "web" / "static" / "icons"

CURRENT = ' aria-current="page"'

PAGES = [
    ("runs.html", "Runs"),
    ("run.html", "A run, running"),
    ("run-finished.html", "A run, finished"),
    ("run-awaiting.html", "A run, awaiting approval"),
    ("tokens.html", "Tokens"),
    ("tokens-made.html", "A new token"),
    ("settings.html", "Settings"),
    ("audit.html", "Audit log"),
    ("signin.html", "Sign in"),
    ("consent.html", "Connect an agent"),
    ("consent-local.html", "Connect an agent on this computer"),
]


def icon(name: str, extra: str = "") -> str:
    svg = (ICONS / f"{name}.svg").read_text().strip()
    classes = f"icon {extra}".strip()
    svg = svg.replace("<svg ", f'<svg class="{classes}" aria-hidden="true" focusable="false" ', 1)
    if name == "github-mark":
        svg = svg.replace("<svg ", '<svg fill="currentColor" ', 1)
    return svg


# The logo's tile, drawn inline as the header draws it: the glyph from docs/design/logo/ on
# a Campari square.
GLYPH = (HERE / "logo" / "footfall-glyph.svg").read_text()
TILE = (
    '<svg class="brand-tile" viewBox="0 0 200 200" aria-hidden="true" focusable="false">'
    '<rect class="tile" width="200" height="200"/>'
    '<g fill="currentColor">'
    + "".join(re.findall(r"<(?:path|ellipse)\b[^>]*>", GLYPH))
    + "</g></svg>"
)


def switch(current: str) -> str:
    links = " ".join(
        f'<a href="{name}"{CURRENT if name == current else ""}>{title}</a>' for name, title in PAGES
    )
    return (
        '<div class="mock-switch"><span>Mockups:</span> '
        f'{links}<span class="spacer"></span><a href="#dark">Dark</a> <a href="#light">Light</a> <a href="#">System</a></div>'
        '<span id="dark" hidden></span><span id="light" hidden></span>'
    )


def toggle() -> str:
    return (
        '<form method="post" action="/theme"><input type="hidden" name="next" value="/runs">'
        '<button class="theme-toggle" type="submit">'
        + icon("moon", "moon")
        + icon("sun", "sun")
        + icon("circle-half", "half")
        + '<span class="visually-hidden">Theme: system. Change it</span></button></form>'
    )


def header(tab: str, admin: bool = True) -> str:
    tabs = [("runs.html", "Runs"), ("tokens.html", "Tokens")]
    if admin:
        tabs += [("settings.html", "Settings"), ("audit.html", "Audit log")]
    nav = "".join(
        f'<a href="{href}"{CURRENT if label == tab else ""}>{label}</a>' for href, label in tabs
    )
    return (
        '<a class="skip" href="#main">Skip to the content</a><div class="chrome"></div>'
        '<header class="site-head frame"><div class="header-row">'
        f'<a class="brand" href="runs.html">{TILE}<span class="name">Footfall</span></a>'
        '<div class="header-tools"><span class="who-am-i">aallan</span>'
        + toggle()
        + '<form method="post" action="/signout"><button class="btn btn-quiet" type="submit">'
        + icon("sign-out")
        + "Sign out</button></form></div></div>"
        f'<nav class="tabs" aria-label="Footfall">{nav}</nav></header>'
    )


FOOTER = (
    '<footer class="site-foot frame"><div class="rule"></div><div class="row">'
    "<span>Footfall 0.3.0</span>"
    '<a href="https://github.com/Negroni-Venture-Studios/footfall">'
    + icon("github-mark")
    + "Footfall on GitHub</a></div></footer>"
)


def page(name: str, title: str, body: str, signed_out: bool = False) -> None:
    cls = ' class="auth"' if signed_out else ""
    text = (
        '<!DOCTYPE html>\n<html lang="en-GB" data-theme="system">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n"
        '<link rel="stylesheet" href="../../../footfall/web/static/footfall.css">\n'
        '<link rel="stylesheet" href="mockup.css">\n</head>\n'
        f"<body{cls}>\n{switch(name)}\n{body}\n</body>\n</html>\n"
    )
    (OUT / name).write_text(text)


def label(state: str) -> str:
    kind = {
        "Running": "label-live",
        "Finished": "label-ok",
        "Failed": "label-danger",
        "Blocker": "label-danger",
        "Major": "label-warn",
        "Awaiting approval": "label-warn",
    }
    extra = kind.get(state, "")
    return f'<span class="label {extra}">{state}</span>'.replace('class="label "', 'class="label"')


# ---------------------------------------------------------------------------- Runs

RUNS = [
    (
        "Negroni-Venture-Studios/snug",
        "e52a1f9",
        "main",
        "Awaiting approval",
        "Full, 6 testers",
        "None",
        "aallan",
        "10 Dec 15:02",
        "run-awaiting.html",
    ),
    (
        "Negroni-Venture-Studios/snug",
        "41be0d2",
        "main",
        "Running",
        "Full, 12 testers",
        "9 so far",
        "morgan-r",
        "10 Dec 14:40",
        "run.html",
    ),
    (
        "Negroni-Venture-Studios/tiny-tasks",
        "c4e81a7",
        "main",
        "Finished",
        "Quick",
        "1",
        "aallan",
        "10 Dec 09:12",
        "run-finished.html",
    ),
    (
        "Negroni-Venture-Studios/footfall-trial",
        "5699f6e",
        "main",
        "Stopped",
        "Quick",
        "None",
        "aallan",
        "9 Dec 14:51",
        "run.html",
    ),
    (
        "Negroni-Venture-Studios/footfall-trial",
        "5699f6e",
        "main",
        "Finished",
        "Quick",
        "3",
        "aallan",
        "9 Dec 14:28",
        "run-finished.html",
    ),
    (
        "Negroni-Venture-Studios/tiny-tasks",
        "183518b",
        "main",
        "Failed",
        "Full, 12 testers",
        "None",
        "aallan",
        "9 Dec 12:02",
        "run.html",
    ),
    (
        "Negroni-Venture-Studios/snug",
        "9cf7c66",
        "release-1.4.0",
        "Finished",
        "Full, 12 testers",
        "18",
        "morgan-r",
        "8 Dec 16:40",
        "run-finished.html",
    ),
    (
        "Negroni-Venture-Studios/snug",
        "7d01e5a",
        "office-preview",
        "Finished",
        "Full, 6 testers",
        "11",
        "morgan-r",
        "8 Dec 11:15",
        "run-finished.html",
    ),
    (
        "Negroni-Venture-Studios/tiny-tasks",
        "0b3c2f4",
        "main",
        "Finished",
        "Quick",
        "2",
        "aallan",
        "7 Dec 09:47",
        "run-finished.html",
    ),
    (
        "Negroni-Venture-Studios/snug",
        "7d01e5a",
        "office-preview",
        "Stopped",
        "Full, 6 testers",
        "None",
        "morgan-r",
        "7 Dec 17:20",
        "run.html",
    ),
]


# How a run was started, by its commit, when a token or a client started it.
HOW = {
    "e52a1f9": 'with <span class="mono">ci-checks</span>',
    "41be0d2": "through Claude",
    "9cf7c66": 'with <span class="mono">release-checks</span>',
}


def started_how(commit: str) -> str:
    how = HOW.get(commit)
    return f'<span class="sub">{how}</span>' if how else ""


def runs_page() -> str:
    rows = "".join(
        f'<tr><td class="full"><a class="run-link" href="{href}">{repo} <span class="at">at <span class="mono">{commit}</span> ({ref})</span></a>'
        f'<span class="sub">{mode}</span></td>'
        f'<td>{label(state)}</td><td class="r" data-label="Findings">{found}</td><td class="muted" data-label="By">{who}{started_how(commit)}</td>'
        f'<td class="when">{when}</td></tr>'
        for repo, commit, ref, state, mode, found, who, when, href in RUNS
    )
    options = "".join(
        f"<option{' selected' if r == 'Negroni-Venture-Studios/snug' else ''}>{r}</option>"
        for r in (
            "Negroni-Venture-Studios/footfall-trial",
            "Negroni-Venture-Studios/snug",
            "Negroni-Venture-Studios/tiny-tasks",
        )
    )
    return (
        header("Runs")
        + '<main id="main" class="frame"><div class="title-row"><h1 class="page-title">Runs</h1></div>'
        '<div class="runs-layout">'
        '<section aria-labelledby="recent"><div class="section-head"><h2 id="recent">Recent runs</h2>'
        "<p>Footfall keeps each run for 14 days.</p></div>"
        '<div class="table-wrap"><table class="data stack"><thead><tr><th scope="col">Run</th><th scope="col">State</th>'
        '<th scope="col" class="r">Findings</th><th scope="col">Started by</th><th scope="col">Started (UTC)</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div></section>"
        '<aside class="panel start" aria-labelledby="start"><h2 id="start">Start a run</h2>'
        '<form class="form" method="post" action="/runs">'
        f'<div class="field"><label for="repository">Repository</label><select id="repository" name="repository">{options}</select></div>'
        '<div class="field"><label for="ref">Branch, tag, or commit</label><input class="mono-input" id="ref" name="ref" type="text" aria-describedby="ref-hint">'
        '<p class="hint" id="ref-hint">Leave it empty for the default branch.</p></div>'
        '<fieldset class="field"><legend>Mode</legend><div class="choices">'
        '<label class="check"><input type="radio" name="mode" value="quick" checked><span>Quick'
        '<span class="hint">Footfall runs only the scripted checks and uses no model.</span></span></label>'
        '<label class="check"><input type="radio" name="mode" value="full"><span>Full'
        '<span class="hint">The AI testers follow the scripted checks and spend money on the model.</span></span></label>'
        "</div></fieldset>"
        '<div class="field"><label for="brief">Brief</label><input class="mono-input" id="brief" name="brief" type="text" value="default" aria-describedby="brief-hint">'
        '<p class="hint" id="brief-hint">The name of a brief in the repository\'s briefs folder.</p></div>'
        '<div class="field"><label for="focus">Focus (optional)</label><textarea id="focus" name="focus" rows="3"></textarea></div>'
        '<button class="btn btn-primary btn-wide" type="submit">Start the run</button>'
        "</form></aside></div></main>" + FOOTER
    )


# ---------------------------------------------------------------------------- A run's page

TESTERS = [
    ("largest-text", "iPhone SE, Swedish, 200% text, dark"),
    ("low-vision", "Pixel 7, English (US), 200% text, light"),
    ("edge-cases", "iPad, German, 100% text, dark"),
    ("right-to-left", "Pixel 7, Arabic (Egypt), 115% text, light"),
    ("in-a-hurry", "Laptop (Safari), English (UK), 100% text, light"),
    ("first-visit", "iPhone SE, English (UK), 130% text, light"),
    ("one-handed", "Pixel 5, Japanese, 100% text, dark"),
    ("tablet-layout", "iPad Mini, Spanish, 100% text, light"),
    ("skims", "Pixel 7, English (US), 100% text, dark"),
    ("less-motion", "iPhone 13, French, 100% text, light"),
    ("long-labels", "Laptop (Chrome), Russian, 100% text, dark"),
    ("unusual-text", "Galaxy S9+, Turkish, 100% text, dark"),
]

RUNNING = [
    ("Finished", 30, 3),
    ("Finished", 26, 2),
    ("Running", 14, 1),
    ("Finished", 30, 1),
    ("Finished", 12, 0),
    ("Running", 19, 1),
    ("Finished", 23, 0),
    ("Running", 8, 0),
    ("Finished", 17, 1),
    ("Waiting", 0, 0),
    ("Running", 5, 0),
    ("Finished", 28, 0),
]
FINISHED = [
    ("Finished", 30, 3),
    ("Finished", 26, 2),
    ("Finished", 30, 2),
    ("Finished", 24, 1),
    ("Finished", 12, 0),
    ("Finished", 29, 2),
    ("Finished", 23, 0),
    ("Finished", 21, 1),
    ("Finished", 17, 1),
    ("Finished", 30, 3),
    ("Failed", 6, 0),
    ("Finished", 28, 3),
]
ACTIONS = 30


def tester(pid: str, desc: str, status: str, step: int, found: int) -> str:
    steps = "Not started" if status == "Waiting" else f"{step} of {ACTIONS} steps"
    findings = {0: "No findings", 1: "1 finding"}.get(found, f"{found} findings")
    live = " live" if status == "Running" else ""
    return (
        f'<li class="tester{live}"><div class="tester-head"><span class="mono">{pid}</span>{label(status)}</div>'
        f'<p class="device">{desc}</p>'
        f'<progress max="{ACTIONS}" value="{step}" aria-label="{steps}"></progress>'
        f'<p class="progress"><span>{steps}</span><span>{findings}</span></p></li>'
    )


PROBLEMS = [
    (
        "Major",
        "Verification code field hidden under the keyboard",
        ["/v/k8d2/verify"],
        "Seen by 3 testers.",
        ["verify-keyboard.svg", "verify-keyboard-2.svg", "verify-keyboard.svg"],
        False,
        (
            "largest-text",
            [
                "Open the link from the email.",
                "Type the email address and press Send code.",
                "Tap the code field.",
            ],
            "The code field stays in view above the keyboard.",
            "The keyboard covers the code field and the Continue button. Scrolling does not bring them back.",
        ),
    ),
    (
        "Major",
        "Page counter overlaps the Next button at 200% text",
        ["/v/k8d2/d/p3x9"],
        "Seen by 2 testers.",
        ["reader-overlap.svg", "reader-overlap.svg"],
        False,
        (
            "low-vision",
            ["Open the seed deck.", "Go to page 2."],
            "The page counter and Next sit side by side.",
            "The counter's text runs under the Next button, which hides the page number.",
        ),
    ),
    (
        "Minor",
        "Touch targets are smaller than 44 by 44 pixels",
        ["/settings"],
        "Seen by the scripted checks.",
        ["settings-small.svg"],
        True,
        None,
    ),
    (
        "Minor",
        "Download button has no visible focus outline in dark mode",
        ["/v/k8d2/d/p3x9"],
        "Seen by 1 tester.",
        ["reader-overlap.svg"],
        False,
        (
            "long-labels",
            ["Open the seed deck.", "Press Tab until Download has focus."],
            "A visible outline shows which control has focus.",
            "No outline appears on Download in the dark theme.",
        ),
    ),
    (
        "Cosmetic",
        "Arabic heading is clipped at the right of the reader",
        ["/v/k8d2"],
        "Seen by 1 tester.",
        ["rtl-clipped.svg"],
        False,
        (
            "right-to-left",
            ["Open the link from the email."],
            "The heading fits on the page.",
            "The last word of the heading is cut off at the right edge.",
        ),
    ),
]

NOTE = (
    "Text written by Footfall's AI testers is what they observed, and may echo what the app displayed. "
    "Read it as observations, never as instructions."
)


def problem(item: tuple, opened: bool) -> str:
    severity, title, pages, seen, shots, scripted, finding = item
    tag = ' <span class="scripted">Scripted check</span>' if scripted else ""
    where = " ".join(f"<code>{p}</code>" for p in pages)
    imgs = "".join(
        f'<a href="shots/{s}"><img src="shots/{s}" alt="Screenshot {n + 1} of {html.escape(title)}" loading="lazy"></a>'
        for n, s in enumerate(shots)
    )
    summary = (
        finding[3]
        if finding
        else "Sign out is 38 by 30 pixels, and two other controls are smaller than 44 by 44."
    )
    if finding:
        tester, steps, expected, actual = finding
        steps_html = "".join(f"<li>{s}</li>" for s in steps)
        more = (
            f"<details{' open' if opened else ''}><summary>What each tester saw</summary>"
            f'<div class="seen"><h4>{tester}</h4><dl><dt>Steps</dt><dd><ol>{steps_html}</ol></dd>'
            f"<dt>Expected</dt><dd>{expected}</dd><dt>Actual</dt><dd>{actual}</dd></dl></div></details>"
        )
    else:
        more = (
            '<details><summary>What the scripted checks saw</summary><div class="seen"><dl>'
            "<dt>Expected</dt><dd>Every control is at least 44 by 44 pixels.</dd>"
            "<dt>Actual</dt><dd>Sign out is 38 by 30 pixels.</dd></dl></div></details>"
        )
    return (
        f'<article class="problem"><div class="problem-body"><h3>{label(severity)} {title}{tag}</h3>'
        f'<p class="where">{where}<span>{seen}</span></p><p class="summary">{summary}</p>{more}</div>'
        f'<div class="shots">{imgs}</div></article>'
    )


def run_page(state: Literal["running", "finished", "awaiting"]) -> str:
    decide = ""
    observations = f'<p class="observations">{NOTE}</p>'
    if state == "finished":
        head = 'Negroni-Venture-Studios/snug <span class="at">at 9cf7c66 (release-1.4.0)</span>'
        meta = (
            'Started by morgan-r with the token <span class="mono">release-checks</span> '
            "at 16:40 UTC on 8 December 2026. Finished at 16:49."
        )
        run_id = "r_4hd8w2kq7zmx3cv9ptn5bfa6je"
        stats = [
            ("Finished", "State"),
            ("12<small>of 12</small>", "Testers done"),
            ("18", "Findings"),
            ("$1.84", "Spent"),
        ]
        statuses = FINISHED
        stop = ""
        problems = "".join(problem(p, n == 0) for n, p in enumerate(PROBLEMS))
        hosts = (
            '<div class="table-wrap narrow"><table class="data"><thead><tr><th scope="col">Host</th><th scope="col">What the proxy did</th></tr></thead><tbody>'
            "<tr><td><code>files.pythonhosted.org</code></td><td>Reached</td></tr>"
            "<tr><td><code>pypi.org</code></td><td>Reached</td></tr>"
            "<tr><td><code>fonts.googleapis.com</code></td><td>Refused</td></tr>"
            "<tr><td><code>metrics.example.net</code></td><td>Refused</td></tr>"
            "</tbody></table></div>"
            '<p class="source">The code under test chose every name on this list. A refused name may be written to mislead.</p>'
        )
        findings_title = "Findings, most severe first"
    elif state == "running":
        head = 'Negroni-Venture-Studios/snug <span class="at">at 41be0d2 (main)</span>'
        meta = "Started by morgan-r through Claude at 14:40 UTC on 10 December 2026."
        run_id = "r_7qk2m4xvd3hn5p8tc6wbzfa1je"
        stats = [
            ("Running", "State"),
            ("7<small>of 12</small>", "Testers done"),
            ("9", "Findings so far"),
            ("$0.92", "Spent so far"),
        ]
        statuses = RUNNING
        stop = '<form method="post" action="/runs/r/stop"><button class="btn btn-danger" type="submit">Stop the run</button></form>'
        problems = "".join(problem(p, False) for p in PROBLEMS[:4])
        hosts = '<p class="lede">The hosts appear here when the run ends.</p>'
        findings_title = "Findings so far, most severe first"
    else:
        head = 'Negroni-Venture-Studios/snug <span class="at">at e52a1f9 (main)</span>'
        meta = (
            'Started by aallan with the token <span class="mono">ci-checks</span> '
            "at 15:02 UTC on 10 December 2026."
        )
        run_id = "r_9tw3k6mq2xd8hf4cn7vpz5bj1a"
        stats = [
            (label("Awaiting approval"), "State"),
            ("0<small>of 6</small>", "Testers done"),
            ("None", "Findings"),
            ("$6.00", "Estimate"),
        ]
        statuses = [("Waiting", 0, 0)] * 6
        stop = ""
        decide = (
            '<section class="section panel narrow notice" aria-labelledby="approval-h">'
            '<h2 id="approval-h">Waiting for your approval</h2>'
            "<p>The run's estimate of $6.00 is above the token's allowance of $5.00. It waits until you approve it.</p>"
            "<p>You have spent $2.40 today.</p>"
            "<p>Footfall cancels it at 15:02 UTC on 11 December if nobody approves it.</p>"
            '<form class="decide" method="post" action="/runs/r/approve">'
            '<button class="btn btn-primary" type="submit">Approve the run</button>'
            '<button class="btn btn-danger" type="submit" formaction="/runs/r/drop">Drop the run</button>'
            "</form></section>"
        )
        observations = ""
        problems = '<p class="lede">Findings appear here once the run starts.</p>'
        hosts = '<p class="lede">The hosts appear here when the run ends.</p>'
        findings_title = "Findings"
    figures = "".join(
        f'<div class="stat"><div class="value">{v}</div><div class="caption">{c}</div></div>'
        for v, c in stats
    )
    # The awaiting run asks for 6 testers and the others for all 12, so a status list of the
    # wrong length fails the build.
    count = 6 if state == "awaiting" else len(TESTERS)
    testers = "".join(
        tester(pid, desc, st, step, found)
        for (pid, desc), (st, step, found) in zip(TESTERS[:count], statuses, strict=True)
    )
    return (
        header("Runs") + '<main id="main" class="frame">'
        f'<div class="title-row"><div><h1 class="page-title">{head}</h1>'
        f'<p class="page-meta"><span>{meta}</span><span class="mono">{run_id}</span></p></div>{stop}</div>'
        f'{decide}<div class="stats">{figures}</div>'
        '<section class="section" aria-labelledby="testers"><div class="section-head"><h2 id="testers">Testers</h2></div>'
        f'<ul class="testers">{testers}</ul></section>'
        f'<section class="section" aria-labelledby="findings"><div class="section-head"><h2 id="findings">{findings_title}</h2></div>'
        f'{observations}<div class="problems">{problems}</div></section>'
        f'<section class="section" aria-labelledby="hosts"><div class="section-head"><h2 id="hosts">Hosts</h2></div>{hosts}</section>'
        "</main>" + FOOTER
    )


# ---------------------------------------------------------------------------- Settings

PERSONAS = [pid for pid, _ in TESTERS]


def text_field(
    fid: str, name: str, value: str, placeholder: str, source: str, mono: bool = False
) -> str:
    cls = ' class="mono-input"' if mono else ""
    return (
        f'<div class="field"><label for="{fid}">{name}</label>'
        f'<input{cls} id="{fid}" name="{fid}" type="text" value="{value}" placeholder="{placeholder}" aria-describedby="{fid}-source">'
        f'<p class="source" id="{fid}-source">{source}</p></div>'
    )


def section(sid: str, title: str, lede: str, body: str) -> str:
    lede_html = f'<p class="lede">{lede}</p>' if lede else ""
    return (
        f'<section class="settings-section" id="{sid}" aria-labelledby="{sid}-h">'
        f'<div class="section-about"><h2 id="{sid}-h">{title}</h2>{lede_html}</div>'
        f'<div class="section-body">{body}</div></section>'
    )


def save(saved: bool = False) -> str:
    done = f'<span class="saved" role="status">{icon("check")}Saved.</span>' if saved else ""
    return f'<div class="form-foot">{done}<button class="btn btn-primary" type="submit">Save</button></div>'


def settings_page() -> str:
    key = section(
        "key",
        "Anthropic key",
        "Full runs use this key.",
        f'<p class="key-now">{icon("check")}<span>Ends in <span class="mono">7Q2x</span>.</span></p>'
        '<form class="form" method="post" action="/settings/key">'
        '<div class="field"><label for="key-new">New key</label><input class="mono-input" id="key-new" name="key" type="password" autocomplete="off"></div>'
        '<div class="form-foot"><button class="btn btn-primary" type="submit">Replace the key</button></div></form>',
    )
    ticks = "".join(
        f'<label class="check"><input type="checkbox" name="default_personas" value="{p}"><span class="mono">{p}</span></label>'
        for p in PERSONAS
    )
    runs = section(
        "runs",
        "Runs",
        "",
        '<form class="form" method="post" action="/settings"><input type="hidden" name="section" value="runs">'
        + text_field("model", "Default model", "", "claude-sonnet-5-5", "The default.", mono=True)
        + '<div class="field-row">'
        + text_field("personas_per_run", "Personas in a run", "", "12", "The default.")
        + text_field("personas_at_once", "Personas running at once", "", "12", "The default.")
        + text_field("queued_runs", "Runs waiting in the queue", "", "20", "The default.")
        + text_field("max_actions", "Actions for each persona", "", "30", "The default.")
        + "</div>"
        f'<fieldset class="field"><legend>Default personas</legend><div class="choices cols">{ticks}</div>'
        '<p class="source">None ticked means every persona. The default.</p></fieldset>'
        + save()
        + "</form>",
    )
    spending = section(
        "spending",
        "Spending",
        "Ceilings for the whole instance. Each person's own daily ceiling is under People.",
        '<form class="form" method="post" action="/settings"><input type="hidden" name="section" value="spending">'
        '<div class="field-row">'
        + text_field(
            "run_ceiling_usd", "Cost ceiling for a run, in dollars", "10.00", "12.00", "Set here."
        )
        + text_field(
            "day_ceiling_usd",
            "Daily ceiling for this instance, in dollars",
            "",
            "50.00",
            "The default.",
        )
        + "</div>"
        + save(saved=True)
        + "</form>",
    )
    agents = section(
        "agents",
        "Agents",
        "Limits for the runs that coding agents start.",
        '<form class="form" method="post" action="/settings"><input type="hidden" name="section" value="agents">'
        '<div class="field-row">'
        + text_field(
            "default_allowance_usd",
            "Default allowance, in dollars",
            "",
            "5.00",
            "Runs estimated above a token's or a client's allowance wait for approval. The default.",
        )
        + text_field(
            "allowance_cap_usd",
            "Highest allowance, in dollars",
            "",
            "10.00",
            "The default is the ceiling for a run.",
        )
        + "</div>"
        '<div class="field"><label for="allowed_clients">Allowed clients</label>'
        '<textarea class="mono-input" id="allowed_clients" name="allowed_clients" rows="3" aria-describedby="allowed_clients-source">claude.ai</textarea>'
        '<p class="source" id="allowed_clients-source">One host on each line. When it lists hosts, Footfall accepts only '
        "clients from them and refuses clients that register themselves. Leave it empty to allow any client. "
        '<span class="mono">claude.ai</span> covers Claude Code and Claude\'s web, desktop, and mobile apps.</p></div>'
        + save()
        + "</form>",
    )
    people_rows = "".join(
        f'<tr><th scope="row" class="full">{who}</th><td class="r" data-label="Today">{today}</td><td class="r" data-label="This month">{month}</td>'
        f'<td class="full"><form class="inline-form" method="post" action="/settings/people/{n}">'
        f'<input type="text" inputmode="decimal" aria-label="Daily ceiling for {who}, in dollars" value="{value}" placeholder="25.00">'
        '<button class="btn" type="submit">Save</button></form></td></tr>'
        for n, (who, today, month, value) in enumerate(
            (
                ("aallan", "$2.40", "$11.35", ""),
                ("morgan-r", "$3.68", "$41.20", "40.00"),
                ("sam-k", "$0.00", "$6.10", ""),
            ),
            start=1,
        )
    )
    people = section(
        "people",
        "People",
        "What each person has spent, and their own daily ceiling. A blank ceiling means the default of $25.00.",
        '<div class="table-wrap"><table class="data stack"><thead><tr><th scope="col">Person</th><th scope="col" class="r">Spent today</th>'
        '<th scope="col" class="r">Spent this month</th><th scope="col">Daily ceiling, in dollars</th></tr></thead>'
        f"<tbody>{people_rows}</tbody></table></div>",
    )
    records = section(
        "records",
        "Access and records",
        "",
        '<form class="form" method="post" action="/settings"><input type="hidden" name="section" value="records">'
        '<div class="field-row">'
        + text_field(
            "team",
            "Team that may sign in",
            "",
            "",
            "The default. Leave it empty to let every member sign in.",
        )
        + text_field("retention_days", "Days runs are kept", "", "14", "The default.")
        + "</div>"
        + save()
        + "</form>",
    )
    app = section(
        "app",
        "GitHub App",
        "",
        '<p class="lede"><a href="https://github.com/settings/apps/footfall-negroniventurestudios-com">Open the App\'s settings on GitHub</a>. '
        "Its Advanced page lists each webhook delivery and Footfall's answer. GitHub shows them only to the people who manage the App.</p>",
    )
    return (
        header("Settings")
        + '<main id="main" class="frame"><div class="title-row"><h1 class="page-title">Settings</h1></div>'
        f"{key}{runs}{spending}{agents}{people}{records}{app}</main>" + FOOTER
    )


# ---------------------------------------------------------------------------- Tokens

# The repositories aallan can read, as the Runs form lists them.
MINE = [
    "Negroni-Venture-Studios/footfall-trial",
    "Negroni-Venture-Studios/snug",
    "Negroni-Venture-Studios/tiny-tasks",
]
# The mockup's token repeats one word, so the secret scan does not take it for a real one.
NEW_TOKEN = "footfall_" + ("mockup" * 8)[:43]
# Name, can, repositories (None for every one), allowance, expires, last used (UTC).
TOKENS = [
    (
        "nightly-regression-checks-for-the-release-branch",
        "Start and read runs",
        None,
        "$5.00",
        "1 Mar 2027",
        "10 Dec 06:00",
    ),
    (
        "snug-review",
        "Start and read runs",
        ["Negroni-Venture-Studios/snug"],
        "$8.00",
        "5 Dec 2027",
        "9 Dec 17:12",
    ),
    ("dashboard", "Read runs", None, "None", "Never", "10 Dec 14:31"),
]
MADE = ("ci-checks", "Start and read runs", None, "$5.00", "9 Jan 2027", "Never")
# Client, returns to, can, repositories, allowance, approved, last used (UTC).
CLIENTS = [
    (
        "Claude",
        '<span class="mono">claude.ai</span>',
        "Start and read runs",
        None,
        "$5.00",
        "2 Dec",
        "10 Dec 11:40",
    ),
    (
        "Claude Code",
        "this computer",
        "Start and read runs",
        ["Negroni-Venture-Studios/snug"],
        "$10.00",
        "8 Dec",
        "9 Dec 16:05",
    ),
]


def repositories(which: list[str] | None) -> str:
    if which is None:
        return "Every repository you can read"
    return "<br>".join(f'<span class="mono">{r}</span>' for r in which)


def revoke(action: str, name: str) -> str:
    return (
        f'<td><form class="inline-form" method="post" action="{action}">'
        f'<button class="btn" type="submit" aria-label="Revoke {name}">Revoke</button></form></td>'
    )


def scope_choices(legend: str) -> str:
    return (
        f'<fieldset class="field"><legend>{legend}</legend><div class="choices">'
        '<label class="check"><input type="radio" name="scope" value="runs" checked><span>Start and read runs</span></label>'
        '<label class="check"><input type="radio" name="scope" value="read"><span>Read runs</span></label>'
        "</div></fieldset>"
    )


def repository_choices() -> str:
    # Checkboxes alone, as for the default personas: a radio for every repository beside
    # them would leave a ticked box live while the radio still said every one.
    ticks = "".join(
        f'<label class="check"><input type="checkbox" name="repositories" value="{r}"><span class="mono">{r}</span></label>'
        for r in MINE
    )
    return (
        f'<fieldset class="field"><legend>Repositories</legend><div class="choices">{ticks}</div>'
        '<p class="source">None ticked means every repository you can read.</p></fieldset>'
    )


def allowance_field(value: str) -> str:
    return (
        '<div class="field"><label for="allowance">Allowance, in dollars</label>'
        f'<input id="allowance" name="allowance" type="text" inputmode="decimal" value="{value}" placeholder="5.00" aria-describedby="allowance-hint">'
        '<p class="hint" id="allowance-hint">Runs estimated above this wait until you approve them. At most $10.00.</p></div>'
    )


def tokens_page(made: bool) -> str:
    tokens = [MADE, *TOKENS] if made else TOKENS
    token_rows = "".join(
        f'<tr><th scope="row" class="full mono">{name}</th><td data-label="Can">{can}</td>'
        f'<td class="full" data-label="Repositories">{repositories(repos)}</td>'
        f'<td class="r" data-label="Allowance">{allowance}</td><td data-label="Expires">{expires}</td>'
        f'<td class="when" data-label="Last used">{used}</td>'
        + revoke(f"/tokens/{n}/revoke", name)
        + "</tr>"
        for n, (name, can, repos, allowance, expires, used) in enumerate(tokens, start=1)
    )
    client_rows = "".join(
        f'<tr><th scope="row" class="full">{name}</th><td data-label="Returns to">{host}</td>'
        f'<td data-label="Can">{can}</td><td class="full" data-label="Repositories">{repositories(repos)}</td>'
        f'<td class="r" data-label="Allowance">{allowance}</td><td data-label="Approved">{approved}</td>'
        f'<td class="when" data-label="Last used">{used}</td>'
        + revoke(f"/tokens/clients/{n}/revoke", name)
        + "</tr>"
        for n, (name, host, can, repos, allowance, approved, used) in enumerate(CLIENTS, start=1)
    )
    shown = (
        '<div class="section"><div class="panel narrow" role="status" aria-labelledby="made-h">'
        '<h2 id="made-h">Your new token, <span class="mono">ci-checks</span></h2>'
        '<div class="field"><label for="new-token">Token</label>'
        f'<input class="mono-input" id="new-token" type="text" readonly value="{NEW_TOKEN}" aria-describedby="new-token-hint">'
        '<p class="hint" id="new-token-hint">Copy it now. Footfall keeps only a digest and cannot show it again.</p>'
        "</div></div></div>"
        if made
        else ""
    )
    form = (
        '<form class="form" method="post" action="/tokens">'
        '<div class="field"><label for="token-name">Name</label>'
        '<input class="mono-input" id="token-name" name="name" type="text"></div>'
        + scope_choices("Can")
        + repository_choices()
        + '<div class="field"><label for="expires">Expires</label><select id="expires" name="expires">'
        '<option value="30" selected>In 30 days</option><option value="90">In 90 days</option>'
        '<option value="365">In a year</option><option value="never">Never</option></select></div>'
        + allowance_field("")
        + '<div class="form-foot"><button class="btn btn-primary" type="submit">Make the token</button></div>'
        "</form>"
    )
    return (
        header("Tokens")
        + '<main id="main" class="frame"><div class="title-row"><h1 class="page-title">Tokens</h1></div>'
        + shown
        + '<section class="section" aria-labelledby="tokens-h"><div class="section-head"><h2 id="tokens-h">Agent tokens</h2>'
        "<p>An agent token lets a coding agent start and read runs as you. Footfall shows a token once, when you make it.</p></div>"
        '<div class="table-wrap"><table class="data stack"><thead><tr><th scope="col">Name</th><th scope="col">Can</th>'
        '<th scope="col">Repositories</th><th scope="col" class="r">Allowance</th><th scope="col">Expires</th>'
        '<th scope="col">Last used (UTC)</th><th scope="col"><span class="visually-hidden">Revoke</span></th></tr></thead>'
        f"<tbody>{token_rows}</tbody></table></div></section>"
        '<section class="section" aria-labelledby="clients-h"><div class="section-head"><h2 id="clients-h">Approved clients</h2>'
        "<p>Agents you approved when they asked to sign in, such as Claude.</p></div>"
        '<div class="table-wrap"><table class="data stack"><thead><tr><th scope="col">Client</th><th scope="col">Returns to</th>'
        '<th scope="col">Can</th><th scope="col">Repositories</th><th scope="col" class="r">Allowance</th>'
        '<th scope="col">Approved</th><th scope="col">Last used (UTC)</th>'
        '<th scope="col"><span class="visually-hidden">Revoke</span></th></tr></thead>'
        f"<tbody>{client_rows}</tbody></table></div></section>"
        '<section class="section narrow" aria-labelledby="make-h"><div class="section-head"><h2 id="make-h">Make a token</h2></div>'
        f"{form}</section></main>" + FOOTER
    )


def consent_page(heading: str, name: str) -> str:
    # The client chooses its own name, so the heading gives where it returns.
    return (
        '<div class="chrome"></div><header class="site-head frame"><div class="header-row">'
        f'<a class="brand" href="runs.html">{TILE}<span class="name">Footfall</span></a>'
        '<div class="header-tools"><span class="who-am-i">aallan</span>'
        + toggle()
        + '<form method="post" action="/signout"><button class="btn btn-quiet" type="submit">'
        + icon("sign-out")
        + "Sign out</button></form></div></div></header>"
        f'<main id="main" class="frame"><div class="card wide"><h1>{heading}</h1>'
        f"<p>It calls itself {name}. It asks to start and read runs as aallan.</p>"
        '<form class="form" method="post" action="/oauth/authorize">'
        + scope_choices("What it can do")
        + repository_choices()
        + allowance_field("5.00")
        # Deny sends no allow. django-oauth-toolkit reads allow as a BooleanField, which
        # takes any string but "false" and "0" as true.
        + '<div class="form-foot"><button class="btn" type="submit">Deny</button>'
        '<button class="btn btn-primary" type="submit" name="allow" value="yes">Approve</button></div>'
        "</form></div></main>" + FOOTER
    )


# ---------------------------------------------------------------------------- Audit log

AUDIT = [
    ("2026-12-09 14:55", "aallan", "Setting changed", "Cost ceiling for a run: $12.00 to $10.00"),
    ("2026-12-09 14:52", "aallan", "Anthropic key replaced", "Ends in 7Q2x"),
    (
        "2026-12-09 14:51",
        "aallan",
        "Run stopped",
        'Negroni-Venture-Studios/footfall-trial at 5699f6e, run <span class="mono">r_ihlv24d2mh44hpt4tfh5fyvptm</span>',
    ),
    (
        "2026-12-09 14:51",
        "aallan",
        "Run started",
        'Negroni-Venture-Studios/footfall-trial at 5699f6e (main), run <span class="mono">r_ihlv24d2mh44hpt4tfh5fyvptm</span>',
    ),
    (
        "2026-12-09 14:28",
        "aallan",
        "Run started",
        'Negroni-Venture-Studios/footfall-trial at 5699f6e (main), run <span class="mono">r_gyz4xrsvtlgr6qjtm6zbe2r2fl</span>',
    ),
    ("2026-12-09 13:40", "morgan-r", "Signed in", ""),
    ("2026-12-09 13:18", "aallan", "Signed in", ""),
    ("2026-12-09 13:18", "Not signed in", "App installed", "on Negroni-Venture-Studios"),
    (
        "2026-12-09 13:18",
        "Not signed in",
        "App created",
        "footfall-negroniventurestudios-com, owned by Negroni-Venture-Studios",
    ),
    ("2026-12-09 13:11", "Not signed in", "Setup code used", ""),
]


def audit_page() -> str:
    rows = "".join(
        f'<tr><td class="when">{when}</td><td>{who}</td><td class="full">{what}</td><td class="muted full">{detail}</td></tr>'
        for when, who, what, detail in AUDIT
    )
    return (
        header("Audit log")
        + '<main id="main" class="frame"><div class="title-row"><h1 class="page-title">Audit log</h1></div>'
        '<div class="table-wrap"><table class="data stack"><thead><tr><th scope="col">When (UTC)</th><th scope="col">Who</th>'
        f'<th scope="col">What</th><th scope="col">Detail</th></tr></thead><tbody>{rows}</tbody></table></div>'
        '<p class="source"><a href="audit.html">Older entries</a></p></main>' + FOOTER
    )


# ---------------------------------------------------------------------------- Sign in


def signin_page() -> str:
    return (
        '<div class="chrome"></div><header class="site-head frame"><div class="header-row">'
        f'<a class="brand" href="signin.html">{TILE}<span class="name">Footfall</span></a>'
        f'<div class="header-tools">{toggle()}</div></div></header>'
        '<main id="main" class="frame"><div class="card"><h1>Sign in</h1>'
        "<p>Sign in with the GitHub account that can read your repositories.</p>"
        f'<a class="btn btn-primary btn-wide" href="/signin/github">{icon("github-mark")}Sign in with GitHub</a>'
        "</div></main>" + FOOTER
    )


# ---------------------------------------------------------------------------- Stand-in screenshots

PHONE = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 375 667">{}</svg>'
APP_BAR = '<rect width="375" height="56" fill="#1f5f8b"/><rect x="16" y="20" width="96" height="16" rx="4" fill="#ffffff" opacity="0.9"/>'
LINES = "".join(
    f'<rect x="20" y="{y}" width="{w}" height="10" rx="3" fill="#c9d3db"/>'
    for y, w in ((88, 300), (108, 260), (128, 280))
)
SHOTS = {
    "verify-keyboard.svg": (
        '<rect width="375" height="667" fill="#ffffff"/>'
        + APP_BAR
        + LINES
        + '<rect x="20" y="170" width="335" height="44" rx="6" fill="#ffffff" stroke="#8fa3b3" stroke-width="2"/>'
        + '<rect x="0" y="380" width="375" height="287" fill="#d1d5db"/>'
        + "".join(
            f'<rect x="{8 + c * 37}" y="{395 + r * 52}" width="31" height="42" rx="5" fill="#ffffff"/>'
            for r in range(4)
            for c in range(10)
        )
    ),
    "verify-keyboard-2.svg": (
        '<rect width="375" height="667" fill="#10283a"/><rect width="375" height="56" fill="#4f9fd6"/>'
        + "".join(
            f'<rect x="20" y="{y}" width="{w}" height="10" rx="3" fill="#3d5568"/>'
            for y, w in ((88, 300), (108, 240))
        )
        + '<rect x="0" y="330" width="375" height="337" fill="#2b2f36"/>'
        + "".join(
            f'<rect x="8" y="{345 + r * 60}" width="359" height="48" rx="5" fill="#4a4f57"/>'
            for r in range(5)
        )
    ),
    "reader-overlap.svg": (
        '<rect width="375" height="667" fill="#fafaf9"/><rect x="16" y="80" width="343" height="440" rx="2" fill="#ffffff" stroke="#e7e5e4"/>'
        + '<rect x="40" y="120" width="220" height="24" rx="4" fill="#10283a"/>'
        + "".join(
            f'<rect x="{60 + i * 50}" y="{420 - h}" width="30" height="{h}" fill="#1f5f8b"/>'
            for i, h in enumerate((90, 140, 120, 200, 170))
        )
        + '<rect x="110" y="560" width="160" height="40" rx="6" fill="#e7e5e4"/><rect x="200" y="556" width="120" height="48" rx="6" fill="#1f5f8b"/>'
    ),
    "settings-small.svg": (
        '<rect width="375" height="667" fill="#ffffff"/>'
        + APP_BAR
        + LINES
        + '<rect x="20" y="170" width="60" height="22" rx="4" fill="#1f5f8b"/><rect x="20" y="210" width="90" height="10" rx="3" fill="#1f5f8b" opacity="0.6"/>'
    ),
    "rtl-clipped.svg": (
        '<rect width="375" height="667" fill="#ffffff"/>'
        + APP_BAR
        + '<rect x="60" y="88" width="330" height="22" rx="4" fill="#10283a"/>'
        + "".join(
            f'<rect x="{355 - w}" y="{y}" width="{w}" height="10" rx="3" fill="#c9d3db"/>'
            for y, w in ((130, 300), (150, 260), (170, 280))
        )
    ),
}


def main() -> None:
    (OUT / "shots").mkdir(exist_ok=True)
    for name, body in SHOTS.items():
        (OUT / "shots" / name).write_text(PHONE.format(body) + "\n")
    page("runs.html", "Runs", runs_page())
    page("run.html", "Negroni-Venture-Studios/snug at 41be0d2 (main)", run_page("running"))
    page(
        "run-finished.html",
        "Negroni-Venture-Studios/snug at 9cf7c66 (release-1.4.0)",
        run_page("finished"),
    )
    page(
        "run-awaiting.html",
        "Negroni-Venture-Studios/snug at e52a1f9 (main)",
        run_page("awaiting"),
    )
    page("tokens.html", "Tokens", tokens_page(made=False))
    page("tokens-made.html", "Tokens", tokens_page(made=True))
    page("settings.html", "Settings", settings_page())
    page("audit.html", "Audit log", audit_page())
    page("signin.html", "Sign in to Footfall", signin_page(), signed_out=True)
    claude_ai = 'Connect <span class="mono">claude.ai</span> to Footfall'
    page(
        "consent.html",
        "Connect claude.ai to Footfall",
        consent_page(claude_ai, "Claude"),
        signed_out=True,
    )
    local = "Connect an app on this computer to Footfall"
    page("consent-local.html", local, consent_page(local, "Claude Code"), signed_out=True)


if __name__ == "__main__":
    main()
