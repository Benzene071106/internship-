# Protecting main on GitHub

**State on 2026-12-22:** `main` has no protection and no ruleset, so anyone with write access can push to it without a pull request or a green check. The repository is public, and GitHub's own secret scanning and push protection are off. Only the owner can change this; nothing in the repository can.

## Do this now (one person, 5 minutes)

Open **Settings → Rules → Rulesets → New branch ruleset**.

1. Name it `main`, set **Enforcement status** to **Active**, and add the default branch as target. Leave the bypass list empty.
2. Enable **Restrict deletions** and **Block force pushes**.
3. Enable **Require a pull request before merging** with **0** required approvals. GitHub does not let you approve your own pull request, so 1 would lock a single maintainer out.
4. Enable **Require status checks to pass** and add these checks from GitHub Actions:
   - `Test (ubuntu-latest, Python 3.11)`
   - `Test (windows-latest, Python 3.11)`
   - `Ops dependency import check`
   - `F2 preflight gate on proposed serving changes`
   - `Prometheus rule checks and unit tests`
   - `Dependency audit (pip-audit)`
   - `Image scan and bill of materials (trivy)`
   - `Secret scan (gitleaks)`

   Do not add the Docker and Kubernetes smoke tests. They run only when certain files change, and a required check that never starts blocks the pull request.

Then open **Settings → Advanced Security** and enable **Secret Protection** with **Push protection**. It stops a known kind of key before it reaches GitHub. Our gitleaks job sees it only afterwards.

## When a second maintainer joins

- Set required approvals to **1**, enable **Dismiss stale pull request approvals when new commits are pushed** and **Require approval of the most recent reviewable push**.
- An approval requirement blocks self-approval, but GitHub has no rule that the merger must differ from the author. Agree that the reviewer merges.

[Rules for rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets) · [Create a ruleset](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository) · [Push protection](https://docs.github.com/en/code-security/secret-scanning/introduction/about-push-protection)
