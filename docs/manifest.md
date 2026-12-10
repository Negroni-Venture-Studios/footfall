# Writing a manifest and briefs

Footfall reads two files from an app's repository before it tests the app. `footfall.toml` at the root says how to install, seed, and start the app. A brief says what the app is for and what the testers should try. You or your coding agent write them once. They stay the same however often the code changes.

## An example

This is the manifest of [Tiny Tasks](../demo-app/README.md), Footfall's demo app.

```toml
name = "Tiny Tasks"

[app]
runtime = "python3.13"
seed = "python3 seed.py"
start = "python3 serve.py --host 0.0.0.0"
port = 8080
ready = "/healthz"
ready_timeout = 30

[login]
page = "/login"
username_label = "Username"
password_label = "Password"
submit = "Sign in"

[test]
pages = ["/", "/settings"]
briefs = "footfall/briefs"
personas = ["largest-text", "low-vision", "skims", "less-motion", "right-to-left", "first-visit"]
```

Tiny Tasks has nothing to install. Its seed step makes an account and a dozen tasks. The scripted checks load its start page and its settings page. Six personas test it unless a run names others.

## The fields

| Field | What it says | When left out |
|---|---|---|
| `name` | The app's name, in up to 200 characters | Required |
| `app.runtime` | Which of Footfall's base images runs the app: `python3.13` or `node26` | Required |
| `app.install` | The command that installs the app's dependencies | Nothing is installed |
| `app.seed` | The command that prepares the app's data | Nothing is seeded |
| `app.start` | The command that starts the app | Required |
| `app.port` | The port on which the app listens, from 1024 to 65535 | Required |
| `app.ready` | A path Footfall asks for until the app answers | `/` |
| `app.ready_timeout` | How many seconds Footfall waits for that answer, from 1 to 600 | 60 |
| `app.egress` | The hosts the app may reach while it seeds and runs | None |
| `browser.assets` | The other hosts from which the pages may load, such as a map's tile server | None |
| `login` | The app's sign-in page, the labels of its two fields, and the text of its button | No sign-in |
| `login.code_label`, `login.code_submit` | For an app that asks for a code from an authenticator app after the password: the label of the field for the code and the text of the button that sends it | No code. The button is `login.submit` |
| `test.pages` | The paths the scripted checks load | `["/"]` |
| `test.briefs` | The folder in the repository that holds the briefs | `footfall/briefs` |
| `test.personas` | The ids of the personas a run uses unless it names others | The instance's default personas, else every persona up to the personas allowed in a run |

A command has at most 2,000 characters. A list has at most 64 entries. A path starts with a single `/` and may have a query string. It holds no spaces, backslashes, or `#`. It has no `.` or `..` segment.

A host is a name such as `tiles.example.org`. Footfall refuses an address or a wildcard. The egress proxy lets the app reach only the hosts in `app.egress`. It lets the browsers reach only those in `browser.assets`. It connects only to public addresses on ports 80 and 443.

## Install, seed, and start

Footfall runs each command with `sh -c` in a fresh container from the runtime's base image. The app's files are in `/workspace` there. The command runs as an unprivileged user. It can write in `/workspace` and in `/tmp`. The rest of the file system is read-only. `/tmp` holds 256 MiB in memory and cannot run programs.

`install` runs first, then `seed`. Each runs in a container of its own and has five minutes to finish. If either exits with anything but 0 the run fails. Its reason ends with the step's last output. `install` can reach `pypi.org`, `files.pythonhosted.org`, and `registry.npmjs.org` as well as the hosts in `app.egress`. `seed` can reach only the hosts in `app.egress`.

In the Python image a plain `pip install` installs into `/workspace/.local`. An `install` that makes its own virtual environment needs `PIP_USER=0` for that environment's pip. `python -m venv .venv && PIP_USER=0 .venv/bin/pip install -r requirements.txt` does that. [images/README.md](../images/README.md) says more about both images.

Footfall then copies the prepared files once for each persona and once for the scripted checks. It runs `start` in each copy with `PORT` set to `app.port`. Because the browsers reach the app from another container, the app must listen on every interface. Tiny Tasks passes `--host 0.0.0.0` for that.

Footfall asks each copy for `app.ready` until the copy answers with a status in the 200s or 300s. A redirect counts as an answer. If a copy has not answered after `app.ready_timeout` seconds the run fails. Its reason ends with that copy's last output.

Every container Footfall starts has `FOOTFALL=1` in its environment. An app can use it to turn on a way in that is meant only for testing, such as skipping an emailed code.

## Signing in

Add a `[login]` section when the app has its own sign-in. Footfall makes a throwaway account for each run. It passes the username and password to `seed` as `FOOTFALL_USERNAME` and `FOOTFALL_PASSWORD`. Your seed step creates the account with them. Only the seed step gets the password in its environment.

The username is `tester-` and eight more characters. The password has 32 characters. Both use only letters, digits, hyphens, and underscores.

To sign in, Footfall opens `login.page` and fills the two fields whose labels match `username_label` and `password_label` exactly. It then presses the button whose name matches `submit` exactly. The app must then take the browser to another of its pages. A sign-in that leaves the browser on the sign-in page has failed.

Some apps ask for a code from an authenticator app after the password. Give the label of the field for the code. Give the text of its button too if it differs from `submit`. If the field for the code appears on the same page as the password, the two buttons need different text. Footfall cannot tell two buttons with the same text apart, and the sign-in fails.

```toml
[login]
page = "/login"
username_label = "Username"
password_label = "Password"
submit = "Sign in"
code_label = "Authenticator code"
code_submit = "Verify"
```

Footfall then makes a throwaway authenticator secret for each run as well. It is 20 random bytes in base32. Your seed step gets it as `FOOTFALL_TOTP_SECRET` and sets up the account with it. Only the seed step gets the secret. Footfall works out each code by [RFC 6238](https://datatracker.ietf.org/doc/html/rfc6238) with SHA-1, six digits, and 30 seconds. After pressing `submit` it waits for the field labelled `code_label`, types the current code, and presses `code_submit`. With fewer than 5 seconds of a code left it waits for the next one. A slow sandbox can still make the code a few seconds old by the time your app checks it. Let your app accept the code for the step before the current one as well, as RFC 6238 advises. The sign-in has failed if the browser is still where the code was typed or is back on the sign-in page.

Footfall types a code only when it signs in. If your app asks for a code again later in a session, before a payment for example, the persona that meets it reports it as a finding. Each copy of the app signs in on its own. If your app signs in through an outside service it reaches through `app.egress`, copies that sign in at once can show that service the same code. The service may refuse all but the first. Each refused sign-in gives a finding.

The scripted checks sign in for each persona before they load the pages. If a sign-in fails, Footfall records a blocker finding for that persona and its device. It skips the rest of that persona's checks and carries on with the run. The personas meet the same failure when they sign in. An app that asks for a code takes each code once. The scripted checks then sign in once on the first persona's device. Every persona's checks start from that session. If that one sign-in fails, the checks load no pages and give one finding for the first persona's device. A device has lost the session when its first page goes back to the sign-in page. Its checks then give the finding.

Each persona starts signed in unless the brief says otherwise. A persona that starts signed out gets the account in its first message and signs in itself.

Footfall cannot sign in through an outside provider such as Google or GitHub because the testers cannot leave the app.

## Briefs

A brief is a Markdown file in the `test.briefs` folder. A run uses `default.md` unless `footfall run --brief` names another. `--brief checkout` reads `checkout.md`. A brief's name has up to 64 lower-case letters, digits, and hyphens. It starts with a letter or a digit.

Footfall puts the brief into every persona's prompt. Its text can have at most 8,000 characters.

Write what the app is for and what each kind of person should try to do. Name the pages and states the testers should see. Say what is out of scope. The testers look far more than they act. Name the actions you want them to take, such as adding a task with nothing typed.

This is the brief for Tiny Tasks.

```markdown
+++
start = "signed-in"
max_actions = 40
+++

Tiny Tasks is a small to-do list. You are already signed in, and your list has a dozen tasks on it.

Use it the way you would use any to-do list. Add a task, with a due date and without one. Mark a task done and mark it not done again. Search for a task you can see on the list. Delete a task you no longer need. Open the settings page and look through it. Sign out and sign back in if you want to see what that is like.

Judge it as the person you are, on the device you have. Say what got in your way, what you could not read, reach or tap, and what you did not understand. Do not report what works well.

The sign-in page accepts the username and password you were given, and nothing else.

Leave out how the app would look on a device you do not have, and how fast it loads.
```

The lines between the two `+++` are optional TOML front matter. They do not count towards the 8,000 characters.

| Setting | What it does | When left out |
|---|---|---|
| `start` | `signed-in` or `signed-out`. `signed-in` needs a `[login]` section. `signed-out` cannot be used with `login.code_label` because a tester cannot work out the codes | `signed-in` when the manifest has a `[login]` section, else `signed-out` |
| `max_actions` | How many actions each persona may take, from 1 to 120 | 30 |

`footfall run --focus 'the new filter on the list'` adds that note to every persona's prompt for one run.

## Seed data

Where the data comes from is up to the app. The seed step can copy a committed fixture, make fake data, or fetch live public data from a host in `app.egress`. It runs once for each run. Every copy of the app starts from the files the seed step leaves in `/workspace`. The testers each get the same data and never see each other's changes. Anything the seed step leaves in `/tmp` is removed with its container.

Seed the awkward states as well as the happy path. For a flood map that means a severe flood warning, a gauge that has stopped reporting, gaps in a time series, and readings either side of midnight. An agent that writes both a change and the data against which it is tested can otherwise test only what it expects.

The seed for Tiny Tasks makes a dozen tasks. Three of the tasks are done and three have no due date. One is due at 23:58 on the last day of November. One has a Turkish İ in it. The due dates are fixed so that every run has the same data. They fall on days 13 to 30 of the month so that a reader who puts the day first cannot take one for a month.

Everything a tester sees goes to Anthropic's API. Seed nothing real.

## What Footfall copies

`footfall run` and `footfall test` copy only the files git tracks. `--untracked` adds the untracked files git does not ignore. `--all-files` copies everything and is needed outside git. Commit the manifest, the briefs, and any fixture the seed step reads. A `.env` that git ignores stays behind.

A run of a repository on GitHub gets the files in the tarball that GitHub builds for the commit. It has no history and no submodules. GitHub leaves out any path that `.gitattributes` marks `export-ignore`. A project that marks `footfall/` or a seed file that way fails at prepare. GitHub includes Git LFS content only when the repository's archive settings ask for it.

## When the manifest has problems

Footfall reads the manifest and the brief before it copies anything. It refuses an unknown field or a value out of range. It lists every problem in a file at once with the field's name. It also refuses a persona that is not in its [personas file](personas.md).

```
footfall run: The manifest or brief has problems:
  - app.port: must be between 1024 and 65535, not 80
  - test.pages[1]: must be a path on the app that starts with a single /, not 'settings'
  - test.colour: unknown field
```
