# Set up GitHub for 04-gateway

Create the GitHub App, the token, the CI workflow, the ruleset and the issue that [`04-gateway`](../README.md) needs. The stack cannot do any of this for you. Allow about 15 minutes.

Follow the sections in order. The workflow goes into `shop-api` before the ruleset, because the ruleset refuses a direct push to `main`.

In the commands below, replace `<you>` with your GitHub username. If your repository is not `yadv-arvind/shop-api`, change `github.repo` in [`app/devagent/resources.yaml`](../app/devagent/resources.yaml) to match.

## What you create

| Item | Used by | Permission it has | Where its secret goes |
|:-----|:--------|:------------------|:----------------------|
| A GitHub App and its private key | The git proxy | Contents read and write on `shop-api` | AWS Secrets Manager, `devagent/github-app` |
| A fine-grained token | The gateway's `Tracker` and `CI` targets | Issues read and write, Actions read-only on `shop-api` | AgentCore Identity, through `AGENTCORE_CREDENTIAL_GITHUB_API` |
| A CI workflow | The `CI` target reads its runs | `contents: read` | Nothing secret |
| A ruleset on `main` | GitHub itself | Blocks direct pushes to `main` | Nothing secret |
| An issue | The job reads it as the change request | None | Nothing secret |

## Before you start

- You own `shop-api`, created by the root [`setup.sh`](../../setup.sh).
- **Issues** is on for it: **Settings** → **General** → **Features** → **Issues**.
- You have a local clone of `shop-api` with a clean `main`.

## 1. Create the GitHub App

1. Open [github.com/settings/apps/new](https://github.com/settings/apps/new). The path is your avatar → **Settings** → **Developer settings** → **GitHub Apps** → **New GitHub App**.
2. Fill in the form:

   | Field | Value |
   |:------|:------|
   | GitHub App name | A name no one else has, such as `devagent-<you>` |
   | Homepage URL | `https://github.com/<you>/shop-api` |
   | Webhook → **Active** | Cleared |
   | Repository permissions → **Contents** | **Read and write** |
   | Repository permissions → **Metadata** | **Read-only**, which GitHub selects for you |
   | Every other permission | **No access** |
   | Where can this GitHub App be installed? | **Only on this account** |

3. Select **Create GitHub App**.
4. Note the **App ID** near the top of the App's **General** page. The App ID is a number. It is not the Client ID.
5. On the same page, under **Private keys**, select **Generate a private key**. Your browser downloads a `.pem` file.

Keep the `.pem` file outside this repository. Do not commit it or paste it into a chat.

## 2. Install the App on shop-api

1. On the App's page, select **Install App** in the left sidebar.
2. Select **Install** next to your account.
3. Select **Only select repositories**, choose `shop-api`, then select **Install**.

The proxy gets its tokens through this installation. The App can reach no other repository.

## 3. Create the fine-grained token

1. Open [github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new). The path is **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. Fill in the form:

   | Field | Value |
   |:------|:------|
   | Token name | `devagent-gateway` |
   | Expiration | 30 days |
   | Resource owner | Your account |
   | Repository access | **Only select repositories** → `shop-api` |
   | Repository permissions → **Issues** | **Read and write** |
   | Repository permissions → **Actions** | **Read-only** |

3. Select **Generate token** and copy the value. GitHub shows it once.

When the token expires, create a new one, export it again and redeploy.

## 4. Add the CI workflow to shop-api

The workflow runs `ruff` and `pytest` on `main`, on `devagent/**` branches and on pull requests. `ruff` is a check the sandbox does not run, so a change can pass in the sandbox and still fail in CI. devagent detects that, but [cannot fix it yet](../README.md#known-limits).

Pushing a workflow file over HTTPS with the GitHub CLI's login needs the `workflow` scope. An SSH remote does not. If you use HTTPS, add the scope first:

```bash
gh auth refresh -h github.com -s workflow
```

Then copy the file and push it. Set `SAMPLES` to the path of your clone of this repository:

```bash
SAMPLES=<path-to-agentcore-deep-dive-samples>
cd <path-to-shop-api>

mkdir -p .github/workflows
cp "$SAMPLES/04-gateway/shop-api-files/.github/workflows/test.yml" .github/workflows/test.yml
git add .github/workflows/test.yml
git commit -m "Run ruff and pytest in CI"
git push origin main
```

Wait for the run to pass:

```bash
gh run watch --repo <you>/shop-api
```

Do not continue until the run is green. A failing `main` makes every devagent branch fail too.

## 5. Protect main with a ruleset

1. Open `https://github.com/<you>/shop-api/settings/rules`. The path is `shop-api` → **Settings** → **Rules** → **Rulesets**.
2. Select **New ruleset** → **New branch ruleset**.
3. Fill in the form:

   | Field | Value |
   |:------|:------|
   | Ruleset Name | `protect-main` |
   | Enforcement status | **Active** |
   | Bypass list | Empty |
   | Target branches → **Add target** | **Include default branch** |
   | **Restrict deletions** | Selected |
   | **Require a pull request before merging** | Selected, with **Required approvals** at `0` |
   | **Block force pushes** | Selected |

4. Select **Create**.

> [!IMPORTANT]
> Set **Enforcement status** to **Active**. A ruleset left **Disabled** protects nothing. Keep required approvals at `0`: you cannot approve your own pull request.

## 6. Open the issue

```bash
gh issue create --repo <you>/shop-api \
  --title "Add a GET /items/count endpoint" \
  --body 'Add GET /items/count that returns {"count": n}, with a test.'
```

Note the issue number. You pass it to the job in the README's Step 6.

## 7. Verify the setup

```bash
# The workflow is on main
gh api repos/<you>/shop-api/contents/.github/workflows --jq '.[].name'

# The ruleset exists and is active
gh api repos/<you>/shop-api/rulesets --jq '.[] | "\(.name) \(.enforcement)"'

# The latest CI run on main passed
gh run list --repo <you>/shop-api --branch main --limit 1
```

You should see `test.yml`, then `protect-main active`, then a run marked as successful.

To check the fine-grained token, export it and read the issue with it:

```bash
export AGENTCORE_CREDENTIAL_GITHUB_API=<fine-grained-token>
curl -s -H "Authorization: Bearer $AGENTCORE_CREDENTIAL_GITHUB_API" \
  https://api.github.com/repos/<you>/shop-api/issues/<issue-number> | jq .title
```

You should see the issue's title. The same variable is what the deploy reads, so keep this shell for the README's Step 5.

The App's key is checked by the first job: a `cloned` event means the proxy could sign in as the App.

## Troubleshooting

### Issue: `refusing to allow an OAuth App to create or update workflow`
**Solution**: Your HTTPS login lacks the `workflow` scope. Run the `gh auth refresh` command in section 4, or push over SSH.

### Issue: `Changes must be made through a pull request`
**Solution**: The ruleset is already active. Push the workflow on a branch and merge it with a pull request:

```bash
git switch -c add-ci
git push -u origin add-ci
gh pr create --fill
gh pr merge --merge
```

### Issue: `Resource not accessible by personal access token`
**Solution**: The token is missing a permission or a repository. Check section 3: Issues read and write, Actions read-only, and `shop-api` selected.

## Next step

Store the App's ID and private key in Secrets Manager, then deploy: [README, Step 2](../README.md#2-store-the-apps-key-in-secrets-manager-1-min).
