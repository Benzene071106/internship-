# Connect a real Slack and Jira

About 20 minutes, on your own laptop. You need Git and Python 3.10 or newer. The commands are for Windows PowerShell.

**Three secrets, three files.** They stay in the folder `.ops-secrets` in your home folder. Never paste them into a chat, this repository or the DGX.

## 1. Slack

1. Make a channel for this, such as `#ops-test`. Pick a workspace where you may add apps, or make a free one.
2. Open <https://api.slack.com/apps?new_app=1>, create an app, name it `ops-incidents` and choose the workspace.
3. In the app, open **Incoming Webhooks** and switch **Activate Incoming Webhooks** on.
4. Click **Add New Webhook to Workspace**, choose the channel, and authorize.
5. Copy the address that starts with `https://hooks.slack.com/services/`. **This is secret 1.**

## 2. Jira

1. On your Jira Cloud site (a free one is enough), create a project from the Kanban template. Note its **key**, such as `OPS`. Use a new project, not one with real work in it.
2. Open <https://id.atlassian.com/manage-profile/security/api-tokens>. Click **Create API token**, not the one "with scopes", which needs another address. Let it expire in 30 days.
3. Copy the token. Jira shows it only once. **This is secret 2.** Secret 3 is the e-mail address of the same account.

The token can do everything that your account can do in Jira, so delete it when you no longer need it.

## 3. Put the secrets on your laptop

Notepad opens three times and asks whether to create the file: say yes, paste one value, save, close.

```powershell
mkdir $HOME\.ops-secrets
notepad $HOME\.ops-secrets\slack.txt         # the Slack address
notepad $HOME\.ops-secrets\jira-token.txt    # the API token
notepad $HOME\.ops-secrets\jira-user.txt     # the e-mail address
```

## 4. Get the code

```powershell
git clone -b claude/project-thread-pdoxc8 https://github.com/Benzene071106/internship-.git ops-connect
cd ops-connect
py -m venv .venv
.venv\Scripts\python -m pip install aiohttp pyyaml prometheus_client
notepad configs\notify.yaml
```

Paste this into Notepad, change `site` and `project`, and save. It holds no secret, and Git ignores the file.

```yaml
channels:
  - type: webhook
    style: slack
    url_env: OPS_NOTIFY_WEBHOOK_URL
  - type: jira
    site: https://YOUR-SITE.atlassian.net
    project: OPS
    user_env: OPS_JIRA_USER
    token_env: OPS_JIRA_TOKEN
    done_transition: Done
```

## 5. The drill

The first three lines say where the secrets are. They hold for this PowerShell window only.

```powershell
$env:OPS_NOTIFY_WEBHOOK_URL_FILE = "$HOME\.ops-secrets\slack.txt"
$env:OPS_JIRA_TOKEN_FILE = "$HOME\.ops-secrets\jira-token.txt"
$env:OPS_JIRA_USER_FILE = "$HOME\.ops-secrets\jira-user.txt"
.venv\Scripts\python -m scripts.connect_drill --config configs\notify.yaml
```

It opens an incident called `ConnectDrill`, creates one Jira ticket, posts to Slack, resolves the incident and closes the ticket. Then it asks Jira whether that is true. It rings no phone and touches no alert.

**It has passed when both are true:**

- The last line starts with `DRILL: PASS`.
- Slack shows two messages, `INCIDENT OPEN` and `RESOLVED`. The drill cannot read Slack, so only you can see that.

| It says | Do this |
|---|---|
| `Jira returned HTTP 400` | Check the project key, and that the project has the issue type `Task` |
| `Jira returned HTTP 401` | Check the e-mail address, or make a new token |
| `status: new` or `indeterminate` | The project's last column has another name. Write it after `done_transition`. |
| `webhook returned HTTP 404` or `403` | Copy the Slack address again |
| `Cannot read secret from ..._FILE` | Notepad saved it under another name, or the three `$env:` lines were not run in this window |

The output holds no secret, so it may be shared. The ticket stays in Jira as done; you may delete it.

## What a PASS shows

Slack and Jira accept what the notifier sends, on your laptop. It does not show that a real alert from the DGX gets there, because nothing on the DGX is connected to them.

To undo everything: delete the token at Atlassian, delete the Slack app, and delete the folder `.ops-secrets`.
