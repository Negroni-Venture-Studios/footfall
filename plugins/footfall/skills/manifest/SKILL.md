---
name: manifest
description: Add Footfall to a web app's repository by writing its footfall.toml and a brief for the testers. Use it when a repository has no footfall.toml, when Footfall's list_apps says so, or when someone asks to add Footfall to an app.
---

# Adding Footfall to a repository

Footfall reads two files from a repository before it tests the app. `footfall.toml` at the root says how to install, seed, and start the app. A brief says what the app is for and what the testers should try. [reference.md](reference.md) gives every field and its limits.

## Read the app first

Find out how the app installs its dependencies and how it starts. Note the port it listens on and a path that answers once it is ready. Check whether it has its own sign-in.

## Write footfall.toml

Give the app a `name` and an `[app]` section. `runtime` is `python3.13` or `node26`. Footfall sets `PORT` to `app.port` when it starts the app. The app must listen on every interface because the browsers reach it from another container.

Every container Footfall starts has `FOOTFALL=1` in its environment. The app can use it to turn on a way in meant only for testing, such as skipping an emailed code.

## Add the sign-in

Add a `[login]` section when the app has its own sign-in. Footfall makes a throwaway account for each run. The seed step gets it as `FOOTFALL_USERNAME` and `FOOTFALL_PASSWORD` and creates the account. An app that asks for an authenticator code after the password needs `login.code_label` as well.

## Seed the data

Every tester starts with the data the seed step prepares. Seed the awkward states as well as the happy path, such as an empty list, a very long name, and a date just before midnight. Everything a tester sees goes to Anthropic's API. Seed nothing real.

## Write a brief

Write `footfall/briefs/default.md`. Say what the app is for, what each kind of person should try, and what is out of scope. The testers look far more than they act. Name the actions you want them to take, such as adding an item with nothing typed. A brief has at most 8,000 characters.

## Push and check

Commit and push the manifest, the briefs, and any fixture the seed step reads. Start a quick run at that commit with the `testing` skill. If it fails, fix what its reason names and start another.

## An example

This manifest is for a shared shopping list with its own sign-in.

```toml
name = "Pantry"

[app]
runtime = "node26"
install = "npm ci"
seed = "node scripts/seed.js"
start = "node server.js --host 0.0.0.0"
port = 3000
ready = "/health"

[login]
page = "/sign-in"
username_label = "Username"
password_label = "Password"
submit = "Sign in"

[test]
pages = ["/", "/lists", "/settings"]
```

This is its brief, in `footfall/briefs/default.md`.

```markdown
+++
start = "signed-in"
max_actions = 40
+++

Pantry is a shopping list that a household shares. You are already signed in, and your household has two lists with a few items on each.

Add an item to a list, with a quantity and without one. Tick an item off and untick it. Make a new list and rename it. Search for an item you can see. Open the settings page and change how the lists are sorted.

Judge it as the person you are, on the device you have. Say what got in your way, what you could not read, reach, or tap, and what you did not understand. Do not report what works well.

Leave out how fast the app loads.
```
