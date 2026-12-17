# Putting Footfall on DigitalOcean

Footfall runs on one DigitalOcean droplet, for a GitHub organisation or for your own GitHub account. Every step happens in your web browser. DigitalOcean's website has a window onto the droplet called the console. You type the few commands Footfall needs there.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/setup-dark.svg">
  <img alt="A DigitalOcean droplet with 4 vCPUs and 8 GB runs Footfall on Ubuntu 24.04. Footfall is Caddy, the web process, the orchestrator, the runner, and the egress proxy. Docker and gVisor run each test in a sandbox. Your domain's DNS has an A and an AAAA record that point your Footfall address, such as footfall.yourcompany.com, at the droplet. People sign in from their browsers at that address over HTTPS. Footfall's GitHub App belongs to your organisation or your own account. Footfall signs people in through it, hears from GitHub through its webhook, and reads code through it. The App is installed on the repositories Footfall may test. An admin adds the Anthropic key in Settings. Full runs use it to call Anthropic's API, and the key's workspace has a spend limit." src="images/diagrams/setup-light.svg">
</picture>

*What you set up, and how the parts connect.*

## Before you start

You need:

- **A DigitalOcean account**, with a payment card added.
- **A domain whose DNS you can change**, such as `yourcompany.com`, and the login for the company that hosts its DNS.
- **An Anthropic API key**, made in an [Anthropic Console](https://console.anthropic.com) workspace with a spend limit.
- **An SSH key added to DigitalOcean**. DigitalOcean explains how in [Add SSH keys to Droplets](https://docs.digitalocean.com/products/droplets/how-to/add-ssh-keys/).
- **Owner rights on the GitHub organisation** that will use Footfall. For Footfall on your own account, you need only that account.

Decide on the address people will use for Footfall. A part of your own domain works best, such as `footfall.yourcompany.com`. This guide calls it **your Footfall address**.

## 1. Create the droplet

1. Sign in to DigitalOcean at [cloud.digitalocean.com](https://cloud.digitalocean.com).
2. Click **Create** at the top of the page, then **Droplets**.
3. Under **Choose a datacenter region**, choose the region nearest you.
4. Under **Choose an image**, leave **Ubuntu** and **24.04 (LTS) x64** chosen.
5. Under **Choose a Droplet Plan**, leave **Basic** chosen. Under **CPU Options**, choose **Regular**. Then choose a plan with 4 vCPUs and 8 GB of memory, or more.

   One run of 12 personas needs 4 vCPUs and 8 GB. Add the same again for each further run you want at once. Then raise **Personas running at once** in Settings to match. The chart shows where the memory went in a run of 12.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/memory-dark.svg">
  <img alt="A bar chart of two runs of twelve personas on a droplet with 4 vCPUs and 8 GB, on 27 November and 2 December 2026. One browsers container served all twelve personas. It peaked at 1,985 MiB under the 2 GiB limit it had then, and at 2,098 MiB under its limit now of 4 GiB. Each app copy peaked at 47 and then 67 MiB of 512. The orchestrator peaked at 200 and 392 MiB of the 1,024 it now has. The egress proxy peaked at 96 and 110 MiB of 256, and the runner at 96 and 113 of 256. The seed step peaked at 31 and 28 MiB of 512." src="images/diagrams/memory-light.svg">
</picture>

6. Under **Authentication**, choose **SSH Key** and tick your key.
7. Under **Networking**, tick **Public IPv6 address**. Leave **Public IPv4 address** ticked.
8. Under **Additional Options**, tick **Startup scripts (Free)**. A box appears, headed **Enter your scripts or data**. Open [Footfall's startup script](https://raw.githubusercontent.com/Negroni-Venture-Studios/footfall/main/deploy/cloud-init.yaml) in a new tab. Select all of it (⌘A on a Mac, Ctrl+A on Windows), copy it, and paste it into the box. It starts `#cloud-config`.
9. Under **Give your Droplet a name**, delete the name DigitalOcean suggests and type `footfall`.
10. Click **Create Droplet**.

DigitalOcean opens the droplet's page. The droplet starts in about a minute. It then installs Docker, gVisor, and the latest release of Footfall. Carry on with the next step meanwhile.

The droplet's own firewall allows ports 80 and 443. If your account has a DigitalOcean cloud firewall that includes this droplet, allow inbound TCP on ports 80 and 443 there too.

## 2. Point a name at it

The droplet's page lists its addresses under **Connection Details**. **Public IPv4** looks like `203.0.113.25`. **Public IPv6** is longer, like `2a03:b0c0:1:e0::1a2b:3001`. The button beside each copies it.

Go to the website of the company that hosts your domain's DNS, sign in, and find the domain's **DNS** settings. They may be called *DNS records*, *DNS zone*, or *Manage DNS*. Add two records:

| Type | Name, or host | Value, or data |
|---|---|---|
| `A` | the first part of your Footfall address, such as `footfall` | the droplet's **Public IPv4** address |
| `AAAA` | the same, such as `footfall` | the droplet's **Public IPv6** address |

Leave the TTL as it is, and save. Some DNS hosts have a second button, such as **Save all changes**, at the bottom of the list.

Things that often go wrong:

- **The wrong domain.** If you own several similar domains, check you are adding the records to the one in your Footfall address.
- **The whole address as the name.** Most DNS hosts want only `footfall`, and add `yourcompany.com` themselves. A few want `footfall.yourcompany.com.`, ending in a dot. If the host shows the full name beside the box as you type, check it reads your Footfall address once.
- **An old record.** If there is already a record with that name, of type `A`, `AAAA`, or `CNAME`, delete it first.
- **Waiting.** New records usually work within minutes. They can take up to an hour to reach everyone.

## 3. Set Footfall up on the droplet

1. On the droplet's page click **Web Console** at the top right. A black window opens.
2. Type this and press Return:

   ```bash
   cloud-init status --wait
   ```

   It prints a dot every few seconds while the droplet installs what Footfall needs. When it has finished it prints `status: done`.

3. Type this and press Return:

   ```bash
   sudo footfall setup
   ```

4. Footfall asks for `Domain name for Footfall:`. Type your Footfall address, such as `footfall.yourcompany.com`, without `https://`, and press Return.

Footfall checks your DNS records, starts, and prints:

```
Open https://footfall.yourcompany.com/setup and type this setup code. It works once, within 24 hours.

    7KQ2-M9XD-4TPA
```

Your own code will be different. Leave the console open because step 6 uses it again.

## 4. Create the GitHub App

Footfall signs people in through a GitHub App. It creates the App for you.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/screenshots/setup-dark.png">
  <img alt="The first page of a new Footfall instance, headed Set up Footfall. A line asks for the setup code that sudo footfall setup printed on your server. Below it are a field labelled Setup code and an orange button, Continue." src="images/screenshots/setup-light.png">
</picture>

*The first page of a new instance.*

1. In your browser, open your Footfall address followed by `/setup`, such as `https://footfall.yourcompany.com/setup`. If the browser says the connection is not private, wait a minute and reload the page.
2. Type the setup code into **Setup code** and click **Continue**.
3. Choose who owns the App.
   - For an organisation type its name into **The App belongs to this GitHub organisation** and click **Use this organisation**.
   - For your own account click **Use my own account**.
4. Click **Create the App on GitHub**.
5. GitHub shows the App it will create. You can change the App's name there. Then click the green button. It reads **Create GitHub App for** and then the owner's name.
6. GitHub asks where to install the App. Choose **Only select repositories** and pick the repositories Footfall may test.
7. Click **Install**.

GitHub sends you back to Footfall. Footfall then asks you to sign in.

If you leave GitHub before you install the App, open your `/setup` page again. It then shows **Install the App on GitHub**, which takes you back.

## 5. Add the Anthropic key

1. Click **Sign in with GitHub**.
2. The first time you sign in, GitHub asks you to authorise the App. Click **Authorize**.
3. Click **Settings** at the top of the page.
4. Under **Anthropic key**, paste your key into **New key** and click **Add the key**.

The page then shows the key's last four characters, such as **Ends in 3fQa**.

GitHub's App takes no picture from Footfall. To give it Footfall's logo, download [the logo](design/logo/footfall-icon-campari.png). Footfall links the App's settings on GitHub at the bottom of its Settings page. Open them and upload the logo under **Display information**. The App's **Advanced** page lists each webhook delivery with Footfall's answer.

## 6. Check the server

In the console, type this and press Return:

```bash
sudo footfall doctor
```

It prints a line for each check. Every line starts with `ok` when Footfall is working. A line that starts with `FAIL` says what is wrong.

## 7. Add Footfall to one of your repositories

1. In a repository the App can read, add a `footfall.toml` at the top level and a brief in its briefs folder. Start from [the example](manifest.md#an-example). It tests Tiny Tasks, Footfall's demo app.
2. In Footfall, click **Runs** at the top of the page.
3. Under **Start a run**, choose the repository. Leave **Branch, tag, or commit** empty for the default branch.
4. Choose **Quick** for the first run. It runs only the scripted checks and uses no model.
5. Click **Start the run**.

Footfall shows the run's page. Once a quick run passes, start a **Full** run. The AI testers then use the app.

## 8. Connect your agents

Your coding agents can now test their own changes with Footfall. [Connecting your agents](connecting-agents.md#add-footfall-to-claude) gives these steps in full. On a Team or Enterprise plan an owner of your Claude organisation adds the connector first.

1. In Claude, open [your connectors](https://claude.ai/customize/connectors). Click **+ Add**, then **Add custom connector**.
2. Type your Footfall's address with `/mcp` at the end, such as `https://footfall.yourcompany.com/mcp`. Click **Continue**, then **Add**, then **Connect**.
3. Footfall's consent page opens. Choose what Claude can do, the repositories it may reach, and its allowance. Click **Approve**.
4. Start a new session in Claude Desktop's Code tab and ask it to list your apps with Footfall.

The session lists the repositories Footfall can test. [Connecting your agents](connecting-agents.md) also covers Claude Code in a terminal, scripts, and continuous integration.

## Who can sign in

On an organisation's instance any member of the organisation may sign in. An admin can name a team in Settings, under **Team that may sign in**. Only its members and the organisation's owners may then sign in. The organisation's owners are Footfall's admins.

On your own account's instance only you may sign in, as its admin.

Each person sees and starts runs only for the repositories they can read on GitHub that have the App installed. Footfall checks again every hour and after each change that GitHub reports.

## Keeping Footfall up to date

In the console, type this and press Return:

```bash
sudo footfall update
```

Footfall downloads the latest release, checks each file against the release's checksums, and pulls its images. It restarts and waits for the new version to answer at your Footfall address. It then prints the version, such as `Footfall 0.3.1 is installed.`

An update to a new version restarts Footfall. A run under way then stops and ends as failed, with the reason `the orchestrator stopped`. Runs waiting in the queue start once Footfall is back. Update when **Runs** shows no run under way.

To see what is installed, type `sudo footfall version`. It prints the version and the digest of each image.

`sudo footfall update` never installs a release older than the one you have. To go back to an earlier release, build it on the droplet, such as:

```bash
sudo env FOOTFALL_REF=v0.3.0 footfall update --build
```

## Changing the domain

1. Add the A and AAAA records for the new address, as in step 2.
2. In the console, run `sudo footfall setup` and type the new address.
3. Footfall prints the GitHub App's four addresses on the new domain: **Homepage URL**, **Callback URL**, **Setup URL**, and **Webhook URL**. It also prints the address of the App's settings on GitHub. Open it and change each of the four.

## Fixing problems

| What you see | What to do |
|---|---|
| `footfall: command not found` | The droplet is still installing. Run `cloud-init status --wait` and try again once it prints `status: done`. |
| `cloud-init status` says `status: error` | Type `sudo tail -n 40 /var/log/cloud-init-output.log` to see the step that failed. Then type `sudo cloud-init clean --logs --reboot`. The droplet restarts and runs every step again. |
| The log ends with `Could not find Footfall's latest release on GitHub` | The droplet could not reach GitHub, or Footfall has no release yet. Wait a few minutes, then type `sudo cloud-init clean --logs --reboot`. |
| The log ends with `does not match its checksum` | The footfall command the droplet downloaded is not the one the release published, and the droplet did not run it. Type `sudo cloud-init clean --logs --reboot` to try again. If it happens again, report it as [SECURITY.md](../SECURITY.md) describes. |
| Setup says your address `has no A record` or `has no AAAA record` | Add the record from step 2, wait a few minutes, and run `sudo footfall setup` again. |
| Setup says your address has a record `which is not this droplet's address` | Change the record's value to the droplet's address. |
| Setup says `this droplet has no IPv6 address` | Delete the AAAA record, or turn on IPv6 on the droplet's **Networking** page and add the record again. |
| Setup says `/etc/hosts lists` your address | The droplet is named after your address. Remove the address from that line of `/etc/hosts`, or name the droplet `footfall`. |
| `footfall update` says the files `may still be on their way` | A release is still being published. Try again in a few minutes. |
| `footfall update` says your address `did not answer` | The new version is installed. Run `sudo footfall doctor` to see why it does not answer. |
| Anything else | Run `sudo footfall doctor`. Each line that starts with `FAIL` says what is wrong. |
