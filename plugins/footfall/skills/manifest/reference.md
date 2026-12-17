# The manifest and the brief

Footfall refuses an unknown field or a value out of range. It lists every problem with its field's name before it copies anything.

## The fields of footfall.toml

| Field | What it says | When left out |
|---|---|---|
| `name` | The app's name, in up to 200 characters | Required |
| `app.runtime` | The base image that runs the app, `python3.13` or `node26` | Required |
| `app.install` | The command that installs the app's dependencies | Nothing is installed |
| `app.seed` | The command that prepares the app's data | Nothing is seeded |
| `app.start` | The command that starts the app | Required |
| `app.port` | The port on which the app listens, from 1024 to 65535 | Required |
| `app.ready` | A path Footfall asks for until the app answers | `/` |
| `app.ready_timeout` | How many seconds Footfall waits for that answer, from 1 to 600 | 60 |
| `app.egress` | The hosts the app may reach while it seeds and runs | None |
| `browser.assets` | The other hosts from which the pages may load, such as a map's tile server | None |
| `login` | The app's own sign-in, in the fields below | No sign-in |
| `login.page` | The path of the sign-in page | Required in `[login]` |
| `login.username_label` | The label of the username field, exactly as the page shows it | Required in `[login]` |
| `login.password_label` | The label of the password field, exactly as the page shows it | Required in `[login]` |
| `login.submit` | The text of the sign-in button, exactly as the page shows it | Required in `[login]` |
| `login.code_label` | The label of the field for an authenticator code, for an app that asks for one after the password | No code |
| `login.code_submit` | The text of the button that sends the code | `login.submit` |
| `test.pages` | The paths the scripted checks load | `["/"]` |
| `test.briefs` | The folder in the repository that holds the briefs | `footfall/briefs` |
| `test.personas` | The ids of the personas a run uses unless it names others. `list_personas` lists them, and Footfall refuses any other. An id has up to 32 lower-case letters, digits, and hyphens, and starts with a letter | The instance's default personas, else every persona up to the most a run may have |

A command has at most 2,000 characters. A label has at most 200. A list has at most 64 entries.

A path starts with a single `/` and may have a query string. It holds no spaces, backslashes, or `#`. It has no `.` or `..` segment.

A host is a name such as `tiles.example.org`. Footfall refuses an address or a wildcard.

## Install, seed, and start

Footfall runs each command with `sh -c` in a fresh container from the runtime's base image. The command runs as an unprivileged user with the app's files in `/workspace`. It can write in `/workspace` and in `/tmp`. The rest of the file system is read-only. `/tmp` holds 256 MiB in memory and cannot run programs.

`app.install` runs first and `app.seed` second. Each runs in a container of its own and has five minutes to finish. A step that exits with anything but 0 fails the run. The run's reason ends with that step's last output.

The egress proxy decides what each step can reach. It connects only to public addresses on ports 80 and 443.

- `app.install` can reach `pypi.org`, `files.pythonhosted.org`, `registry.npmjs.org`, and the hosts in `app.egress`.
- `app.seed` and the running app can reach only the hosts in `app.egress`.
- The browsers can reach the app and the hosts in `browser.assets`.

In the Python image a plain `pip install` installs into `/workspace/.local`. An install step that makes its own virtual environment needs `PIP_USER=0` for that environment's pip, as in `python -m venv .venv && PIP_USER=0 .venv/bin/pip install -r requirements.txt`.

Footfall then copies the prepared files once for each persona and once for the scripted checks. It runs `app.start` in each copy with `PORT` set to `app.port`. The app must listen on every interface because the browsers reach it from another container.

Footfall asks each copy for `app.ready` until it answers with a status in the 200s or 300s. A redirect counts as an answer. A copy that has not answered after `app.ready_timeout` seconds fails the run. The run's reason ends with that copy's last output.

Every container Footfall starts has `FOOTFALL=1` in its environment.

## Signing in

Footfall makes a throwaway account for each run. The seed step gets the username and password as `FOOTFALL_USERNAME` and `FOOTFALL_PASSWORD` and creates the account with them. No other step gets the password. The username is `tester-` and eight more characters. The password has 32 characters. Both use only letters, digits, hyphens, and underscores.

Footfall opens `login.page` and fills the two fields whose labels match `login.username_label` and `login.password_label` exactly. It presses the button whose name matches `login.submit` exactly. The app must then take the browser to another of its pages. A sign-in that leaves the browser on the sign-in page has failed.

For an app that asks for an authenticator code, add the label of the code's field and the text of its button if that differs from `login.submit`.

```text
[login]
page = "/login"
username_label = "Username"
password_label = "Password"
submit = "Sign in"
code_label = "Authenticator code"
code_submit = "Verify"
```

Footfall then makes a throwaway authenticator secret of 20 random bytes in base32. The seed step gets it as `FOOTFALL_TOTP_SECRET` and sets up the account with it. Footfall works out each code by RFC 6238 with SHA-1, six digits, and 30 seconds. A slow sandbox can make a code a few seconds old by the time the app checks it. Let the app accept the code for the step before the current one as well. If the code's field is on the same page as the password, the two buttons need different text.

Each persona starts signed in unless the brief says otherwise. Footfall cannot sign in through an outside provider such as Google or GitHub because the testers cannot leave the app.

## Briefs

A brief is a Markdown file in the `test.briefs` folder. A run uses `default.md` unless `start_run` names another brief. A brief's name has up to 64 lower-case letters, digits, and hyphens, and starts with a letter or a digit. Its text has at most 8,000 characters.

Optional TOML front matter sits between two lines of `+++` at the top and does not count towards the 8,000 characters.

| Setting | What it does | When left out |
|---|---|---|
| `start` | `signed-in` or `signed-out`. `signed-in` needs a `[login]` section. `signed-out` cannot be used with `login.code_label` because a tester cannot work out the codes | `signed-in` when the manifest has a `[login]` section, else `signed-out` |
| `max_actions` | How many actions each persona may take, from 1 to 120 | 30 |

The `focus` of `start_run` adds a note to every persona's prompt for one run.

## Seed data

The seed step runs once for each run. Every copy of the app starts from the files it leaves in `/workspace`. Every tester gets the same data and none sees another's changes. Anything it leaves in `/tmp` is removed with its container.

## The files Footfall gets

A run of a repository on GitHub gets the tarball GitHub builds for the commit. It has no history and no submodules. GitHub leaves out any path that `.gitattributes` marks `export-ignore`. A project that marks `footfall/` or a seed file that way fails at prepare. GitHub includes Git LFS content only when the repository's archive settings ask for it.
