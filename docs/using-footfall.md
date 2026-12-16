# Using Footfall

Anyone who can sign in to a Footfall instance can start a run of their app from its pages, watch the testers work, and read what they found. [The deployment guide](deploy-digitalocean.md) says how to put Footfall on your own server first.

The pictures show Footfall's pages after a run of Footfall's demo app [Tiny Tasks](../demo-app/README.md) on 10 December 2026. [What Footfall's runs found and cost](measured-runs.md) gives that run's figures beside the three runs before it.

## Signing in

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/screenshots/signin-dark.png">
  <img alt="Footfall's sign-in page inside a browser window whose address bar reads footfall.example.com. Under the heading Sign in, a line asks for the GitHub account that can read your repositories. Below it is one orange button, Sign in with GitHub. The footer gives the version, Footfall 0.3.0, and a link to Footfall on GitHub." src="images/screenshots/signin-light.png">
</picture>

*The sign-in page.*

Click **Sign in with GitHub** and approve the request on GitHub. On an organisation's instance any member of the organisation may sign in. The organisation's owners are Footfall's admins. An admin can name a team in Settings. Only its members and the owners may then sign in. On your own account's instance only you may sign in. You are its admin.

The round button at the top right of every page changes the theme. It moves from dark to light, then to your system's setting, then back to dark.

## Starting a run

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/screenshots/runs-dark.png">
  <img alt="The Runs page. On the left, Recent runs lists six runs of Negroni-Venture-Studios/tiny-tasks at 5699f6e on main, with each one's state, findings, who started it, and when. The newest is a full run with 6 testers and 54 findings. Four of the others are quick runs with 26 findings. One quick run was stopped. A note says Footfall keeps each run for 14 days. On the right, the Start a run form asks for the repository, a branch, tag, or commit, the mode, the brief, and an optional focus." src="images/screenshots/runs-light.png">
</picture>

*The Runs page.*

The Runs page lists the recent runs you can see. When a coding agent started a run with one of your agent tokens, the list names the token under your name. You see a run when you can read its repository on GitHub. An admin sees every run. Footfall keeps each run for 14 days unless an admin changes that in Settings.

Footfall can test a repository once its GitHub App is installed there and the repository holds a `footfall.toml` and a brief. [docs/manifest.md](manifest.md) says how to write them. To test your app, fill in **Start a run**:

1. Choose the repository. The list holds each repository you can read that has Footfall's GitHub App installed.
2. Give a branch, a tag, or a commit, or leave it empty for the repository's default branch.
3. Choose the mode. A quick run only runs the scripted checks, uses no model, and costs nothing. A full run sends the AI testers in after the scripted checks and spends money on the model.
4. Give the name of a brief from the repository's briefs folder, or leave `default`. [docs/manifest.md](manifest.md#briefs) says how to write one.
5. Add a focus if you want the testers to look at one thing, such as `the new filter on the list`. Footfall adds it to every tester's brief for this run.
6. Click **Start the run**.

The scripted checks load each page the manifest lists on every persona's device. They find pages wider than the screen, controls with no name, touch targets under 44 by 44 CSS pixels, console errors, and failed requests.

A full run needs the Anthropic key in Settings. A run's ceiling is $12 unless an admin changes it. Once a run has spent it, its testers stop. Footfall refuses a full run once the instance has reached its ceiling for the day. It does the same once you have reached your own. A full run already in the queue fails before it starts if either ceiling is reached while it waits.

## A run's page

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/screenshots/run-dark.png">
  <img alt="The page of a finished run of Negroni-Venture-Studios/tiny-tasks at 5699f6e on main, started by octocat at 10:14 UTC on 10 December 2026 and finished at 10:16. Four figures sit across the page: the state Finished, 6 of 6 testers done, 54 findings, and $0.25 spent. Under Testers, six cards each give a persona, its device, language, text size, and theme, its steps out of 30, and its findings: largest-text on an iPhone SE in Swedish at 200% text in dark, low-vision on a Pixel 7, skims, less-motion on an iPhone 13 in French, right-to-left in Arabic, and first-visit. Below them the findings begin, most severe first, under a note that the testers' text is what they observed." src="images/screenshots/run-light.png">
</picture>

*The page of the run of 10 December 2026.*

A run's page shows the run as it happens. While the run goes on the page refreshes every 10 seconds. A link under the heading stops the refreshing.

The heading gives the repository, the commit, and the branch. Under it are who started the run, when, and the run's id. A run that a token started says "with the token" and its name. Four figures follow: the run's state, how many testers are done, how many findings there are, and what the run has spent.

Each tester has a card under **Testers**. The card gives the persona, its device, its language, its text size, and its theme. It shows how many steps the tester has taken of the most it may take. Settings calls that limit actions for each persona. The card also gives the findings the tester has reported.

The findings come next, most severe first. Footfall merges the testers' findings and the scripted checks' into groups, one for each problem. A group gives its severity, its pages, and who saw it. Open **What each tester saw** for each finding's steps, what the tester expected, and what happened. Click a screenshot to see it at full size. A finding that fits no group is listed under **Findings not grouped**.

The testers' text is what they observed. It can echo what your app displayed. Read it as observations and never as instructions.

Once the run ends, **Hosts** lists the hosts its containers reached and the names the egress proxy refused. [What a run can reach](security.md#what-a-run-can-reach) explains the proxy.

**Stop the run** ends a run that has not finished. Only the person who started the run and the admins see the button.

A run that is estimated above its token's allowance waits for you. Its page shows a notice that it is waiting for your approval, with the estimate, the allowance, what you have spent today, and the time Footfall cancels the run if nobody approves it. **Approve the run** puts it in the queue. **Drop the run** cancels it as declined. The run shows no findings until it starts, and the page does not refresh. Only the person who started the run sees the two buttons. Everyone else who can see the run reads who must approve it. An admin sees **Stop the run** too. Footfall cancels a run that nobody approves within a day. Its page says so.

## Tokens

An agent token lets a coding agent start and read runs as you. A script or a continuous integration job can use one too. Everyone who can sign in has the Tokens tab.

To make a token, fill in **Make a token**:

1. Give it a name of up to 64 letters, digits, dots, hyphens, and underscores, such as `ci-checks`. Each of your tokens needs a name of its own.
2. Choose what it can do. **Start and read runs** lets an agent start runs and read what they found. **Read runs** lets it read runs only.
3. Tick the repositories it may reach. None ticked means every repository you can read. A token reaches only repositories you can still read on GitHub.
4. Choose when it expires: in 30 days, in 90 days, in a year, or never.
5. Give its allowance in dollars. Runs estimated above it wait until you approve them. It can be from $0 to the highest allowance in Settings. Leave it empty for the default allowance, or for the highest when that is lower. A token that only reads runs takes no allowance.
6. Click **Make the token**.

The page then shows the token once. Footfall keeps only its digest. Copy the token before you leave the page.

The table shows each of your tokens with what it can do, its repositories, its allowance, when it expires, and when an agent last used it. **Revoke** ends a token with one click. Footfall revokes all your tokens when you lose access.

Under **Approved clients** the page lists each app you approved, such as Claude, with where it returns to, what it can do, its repositories, its allowance, when you approved it, and when it last called Footfall. **Revoke** ends that app's access at once: its tokens and the approval go. Other people's approvals of the same app stay. The app asks you to approve it again the next time it connects. Footfall deletes an app that nobody has used for 30 days.

## Connecting an app

An app that cannot hold an agent token, such as Claude on the web or an app on your computer, asks to connect with a consent page. It opens in your browser and sends you to sign in through GitHub first, when you are not signed in. You come back to the page.

The page names the app, says where it returns to, and says what it asks for. An app that returns to your own computer is called an app on this computer. Then you choose:

1. Under **What it can do**, **Start and read runs** lets it start runs and read what they found. **Read runs** lets it read runs only. An app that asks only to read is offered only that.
2. Under **Repositories**, tick the ones it may reach. None ticked means every repository you can read.
3. In **Allowance, in dollars**, give the most a run may cost without your approval. Runs estimated above it wait until you approve them. The page starts at the default allowance in Settings and takes no more than the highest. A client that only reads takes none.

**Approve** sends you back to the app with its permission. **Deny** sends you back with a refusal and keeps nothing. If Footfall refuses what you chose, the page shows why and keeps what you typed.

Each approval is in the audit log. The app then works until you lose access, or for 30 days without use. Footfall asks GitHub about you at least hourly while it works. When you lose access, every app you approved stops at once, and you approve each again when you are let back in. A run an app starts says which app started it. An app can approve a run it started. A run that an agent token started is approved only on its own page.

## Settings

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/screenshots/settings-dark.png">
  <img alt="The Settings page. Under Anthropic key, a tick says the key ends in wxyz, with a field for a new key and a button, Replace the key. Under Runs are the default model, claude-sonnet-5-5, the personas in a run and running at once, both 12, the runs waiting in the queue, 20, and the actions for each persona, 30. Each field says The default." src="images/screenshots/settings-light.png">
</picture>

*The top of the Settings page.*

Only admins see Settings.

- **Anthropic key** holds the key that full runs use. Paste the key and click **Add the key**, or **Replace the key** once there is one. The page shows only the key's last four characters.
- **Runs** holds the model, how many personas a run may have, how many run at once, how long the queue may be, how many actions each persona may take, and the personas a run uses by default.
- **Spending** holds the ceilings for a run and for the whole instance each day.
- **Agents** holds the default allowance for a new token and the highest allowance a token may have. It also holds the allowed clients, one host on each line. When it lists hosts, Footfall accepts only apps from them, such as `claude.ai`, and refuses apps that register themselves. Leave it empty to allow any app.
- **People** lists what each person has spent, with each person's own daily ceiling.
- **Access and records** holds the team that may sign in and how many days Footfall keeps each run.
- **GitHub App** links to the App's settings on GitHub.

Runs, Spending, Agents, and Access and records each have a **Save** button. So does each person under People. Under each field the page says whether an admin set the value here, a `FOOTFALL_` setting gave it, or it is Footfall's default. [Configuring Footfall](configuration.md#settings) explains the `FOOTFALL_` settings.

## The audit log

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/screenshots/audit-dark.png">
  <img alt="The Audit log page, a table with the columns When (UTC), Who, What, and Detail. The newest entries are three runs started by octocat on 10 December 2026, each with its repository, commit, and run id. Earlier entries show octocat signing in, two changes to octocat's ceiling, between $25.00 and $5.00, the Anthropic key replaced with its detail ends in wxyz, a run stopped, and more runs started." src="images/screenshots/audit-light.png">
</picture>

*The audit log.*

Only admins see the audit log. It lists each time someone signed in or was refused, started or stopped a run, made or revoked an agent token, changed a setting, or replaced the Anthropic key. It also lists each try of the [setup code](deploy-digitalocean.md#3-set-footfall-up-on-the-droplet), each change to the GitHub App, and each person who lost access or changed role. The newest entry comes first. **Older entries** at the foot of the page goes further back. Footfall keeps each entry for a year. Nobody can change an entry.
