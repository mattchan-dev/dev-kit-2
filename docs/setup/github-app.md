# GitHub setup: the org, the Gatekeeper App, rulesets

How-to for the Owner. Do it once per organization, after `kit host setup --apply` on the Runner host. Names such as `my-org`, `my-app` and the ids below are examples.

## 1. The organization

1. On GitHub, click your avatar, then **Your organizations**, then **New organization**, and choose the **Free** plan.
2. Move or create the repos there. Keep the kit's own repo (`dev-kit-2`) public; project repos may be private.
3. In the org's **Settings > Member privileges**, allow forking of private repos. In **Settings > Actions > General**, allow Actions to run on pull requests from forks, with no write token and no secrets.

**Free-plan limit:** rulesets (branch protection) work on public repos only. Rulesets on private repos need the Team plan. On the Free plan a private repo's `main` is protected by write access alone: only the Owner and the Gatekeeper App may write, and `kit audit` checks that daily.

## 2. The Gatekeeper App, the quick way: `kit app create`

### What you need

- You are an **owner** of the org, and signed in to GitHub as that owner in the browser on the Runner host.
- `kit host setup --apply` has run on this host, so the gatekeeper user (`kit-gatekeeper`) exists.
- `sudo` on the host, so the kit can write the App's private key into the gatekeeper user's home, owned by that user, mode 600.
- No `gh` login or token. GitHub's App manifest flow returns the App's id and key after one click. The kit does not change rulesets. You add the App to the ruleset bypass list by hand (step 4), so no `admin:org` token is needed.

### Run it

```sh
sudo python3 kit.pyz app create --org my-org
```

Flags (`kit app create --help` shows the same):

| Flag | Default | Use |
| --- | --- | --- |
| `--org` | (required) | the organization |
| `--name` | `kit-gatekeeper` | the App's name; must be unique on all of GitHub |
| `--key-path` | the host config's `app-key`, else `~kit-gatekeeper/.kit/gatekeeper-app.pem` | where the private key goes |
| `--force` | off | replace a key that is already at `--key-path` (without it the command stops before talking to GitHub) |
| `--port` | `8771` | local port for the page and GitHub's redirect (127.0.0.1 only) |
| `--no-browser` | off | print the address instead of opening a browser (always so under `sudo`) |
| `--timeout` | `900` | seconds to wait for your click |

### What happens

1. The kit prints `Open http://127.0.0.1:8771/ ...`. Under `sudo` it does not open the browser itself, so open that address in the browser on this machine.
2. That page sends the App's manifest to `https://github.com/organizations/my-org/settings/apps/new`. GitHub shows the new App with its name and permissions filled in (the list is in section 3).
3. Check the name and click **Create GitHub App for my-org**.
4. GitHub sends the browser back to `127.0.0.1` with a one-time code. The kit trades the code for the App's id and private key, and writes the key to `--key-path` with mode 600, owned by the gatekeeper user. Its folder is set to mode 700 only when the command made it or it is the gatekeeper's own `~/.kit`; any other existing folder is left as it was. The kit checks the gatekeeper user, the folder and any old key before it contacts GitHub, because the one-time code can be used once. The key is never printed, logged or put in a repo.
5. The terminal prints the App id and the next steps (sections 4 to 6).

### Troubleshooting

- **`the gatekeeper user ... does not exist`:** run `kit host setup --apply` first (or pass `--key-path`).
- **`the App ... already exists on GitHub but its key was not saved`:** the code was spent but the file could not be written. In the App's settings click **Generate a private key** and save it to the key path (mode 600), or delete the App and run again.
- **404 on GitHub's page:** you are not an owner of that org, the org name is wrong, or the browser is signed in as another account.
- **`cannot listen on 127.0.0.1:8771`:** the port is in use; pass `--port 8772` (any free port).
- **"Name is already in use" on GitHub:** App names are global; run again with `--name my-org-kit-gatekeeper`.
- **`GitHub refused the manifest code`:** the code works once, within an hour; run the command again.
- **`no answer from GitHub within 900 s`:** nobody clicked Create in time; run it again.

## 3. The Gatekeeper App, by hand (same result)

1. Open `https://github.com/organizations/my-org/settings/apps/new` (org **Settings > Developer settings > GitHub Apps > New GitHub App**).
2. Name: `kit-gatekeeper`. Homepage URL: the org's page. **Webhook: untick Active.**
3. **Repository permissions:**
   - Contents: Read and write
   - Workflows: Read and write
   - Pull requests: Read and write
   - **Issues: Read and write.** This is under Repository permissions. Do not confuse it with "Issue types" or "Issue fields", which are organization settings.
   - Checks: Read and write
   - Administration: Read-only
   - Metadata: Read-only (always on)
4. **Organization permissions:** Members: Read-only; Administration: Read-only.
5. **Where can this GitHub App be installed?** Only on this account. Click **Create GitHub App**, and note the **App ID** at the top of its page.
6. Under **Private keys**, click **Generate a private key**; the browser downloads a `.pem` file. Move it at once to the gatekeeper user and lock it down:

   ```sh
   sudo mkdir -p /Users/kit-gatekeeper/.kit
   sudo mv ~/Desktop/kit-gatekeeper.*.private-key.pem /Users/kit-gatekeeper/.kit/gatekeeper-app.pem
   sudo chown -R kit-gatekeeper /Users/kit-gatekeeper/.kit
   sudo chmod 700 /Users/kit-gatekeeper/.kit
   sudo chmod 600 /Users/kit-gatekeeper/.kit/gatekeeper-app.pem
   ```

   On Linux the home is `/home/kit-gatekeeper`. Never commit the `.pem`, paste it in chat or leave a copy behind.

## 4. Install the App and add it to the ruleset bypass

1. Open `https://github.com/apps/kit-gatekeeper/installations/new`, choose the org, pick **Only select repositories**, and select the repos the kit serves.
2. After you save, the page address ends in `/installations/<number>`. That number is the **installation id**.
3. On each repo with a ruleset on `main` (public repos, such as `dev-kit-2`): **Settings > Rules > Rulesets > protect-main > Bypass list > Add bypass**, choose the App `kit-gatekeeper`, and set it to **Always allow**. `kit merge` pushes the certified merge commit through this bypass.

## 5. Fill this host's `github` row

```sh
sudo python3 kit.pyz host set-app --app-id 123456 --installation-id 7890123
```

This writes `github app-id=... installation-id=... app-key=... app-slug=kit-gatekeeper` into `/etc/kit/host`, replacing the commented example row. Running it again changes nothing.

## 6. Check

```sh
sudo -u kit-gatekeeper -H python3 /usr/local/lib/kit/kit.pyz host check
```

It must say PASS: the runner user cannot read the signing key or the App key. Then run the first permission audit (`kit audit`). It should list exactly the Owner and the Gatekeeper App as writers. To keep another app that needs write access (for example a coding assistant's GitHub App), the Owner adds a `role writer app=<slug>` row to kit-settings. The audit then marks that app ok, but only while a **Restrict updates** rule on each target branch stops its pushes and merges, and only the Gatekeeper App and admins may skip that rule. A pull request rule alone is not enough: the app could open a PR and merge it itself. Add the rule in **Settings > Rules > Rulesets > protect-main > Restrict updates**, with the bypass list from step 4. The App needs Administration: Read-only (step 3) for the audit to see who may skip the rules; without it, the allowed app is flagged. Never give it write on Administration.

## Merging as the org admin before the gate is on

Until the Gatekeeper merges, the Owner merges by hand. On a repo with a ruleset, the merge button stays blocked until you tick **Merge without waiting for requirements to be met (bypass rules)** in the merge box. Only org admins on the bypass list see it.
