# Protecting main on GitHub

After the CI workflow checks have appeared at least once, open **Settings ? Rules ? Rulesets ? New branch ruleset**.

1. Name it `main-review`, set **Enforcement status** to **Active**, and set **Target branches** to **Include by pattern** `main`. Leave the bypass list empty.
2. Enable **Require a pull request before merging**. Set **Required approvals** to **1**, enable **Dismiss stale pull request approvals when new commits are pushed**, and enable **Require approval of the most recent reviewable push**.
3. Enable **Require status checks to pass**, select **Require branches to be up to date before merging**, and add both GitHub Actions checks from the **CI** workflow: `Test (ubuntu-latest, Python 3.11)` and `Test (windows-latest, Python 3.11)`. Choose GitHub Actions as the expected source when the picker offers it.
4. Enable **Block force pushes** and **Restrict deletions**. Save the ruleset.

## Preventing self-merge

An approval requirement blocks self-approval. GitHub does not offer a native per-PR check that the merger differs from the author. Keep a separate active `main-merge-actors` ruleset targeting `main` with **Restrict updates** enabled. Give bypass for this ruleset only to a designated merge team whose members do not author PRs, or a dedicated merge GitHub App. Choose **For pull requests only**. Keep the `main-review` ruleset above active with no bypass so the designated actor still needs approval and CI.

For a personal repository, or when maintainers also author PRs, enforcing this mechanically requires an App that checks the PR author against the requesting merger, rejects a match, and merges approved PRs through GitHub. Until that exists, assign someone else to perform the merge and verify the author and merger differ in the PR timeline.

This repository only contains the workflow and these instructions. No repository settings are changed here.

[GitHub ruleset rules](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets) ? [Create a ruleset](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository) ? [Required reviews](https://docs.github.com/en/pull-requests/how-tos/review-pull-requests/approving-a-pull-request-with-required-reviews)
