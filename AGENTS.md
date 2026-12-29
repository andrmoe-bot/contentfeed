# Agent workflow for this repo

This checkout runs on a VM whose GitHub credentials belong to the `andrmoe-bot` account.
`origin` (`github.com/andrmoe/contentfeed`) is read-only for that account; `bot-fork`
(`github.com/andrmoe-bot/contentfeed`) is where agent branches are pushed. Changes reach
upstream only through pull requests from the fork, such as "Merge pull request #69 from
andrmoe-bot/feat/…" in the history.

## Standard workflow

1. Branch off `main`: `git switch -c feat/<name>` (or `fix/<name>`).
2. Run the tests before pushing: `.venv/bin/python -m unittest` and `.venv/bin/python -m py_compile *.py`.
   Also run `.venv/bin/python -m mypy` before pushing. Install the checker with
   `.venv/bin/pip install -r requirements-dev.txt`.
   If `.venv` is missing or `requirements.txt` changed, first run `python3 -m venv .venv` and
   `.venv/bin/pip install -r requirements.txt`.
   Don't edit `VERSION` for a change: the version in the page footer is its major.minor plus the
   commit count, so it counts up by itself. Bump the minor number only for a notable release.
3. Commit, then push the branch to the fork (this VM's credentials are used automatically;
   `gh` is authenticated as andrmoe-bot and git uses it as the HTTPS credential helper):

       git push bot-fork <branch>

4. Open the pull request into upstream:

       gh pr create --repo andrmoe/contentfeed --head andrmoe-bot:<branch> --base main \
         --title "<short title>" --body "<what and why>"

5. Verify with `gh pr view <pr-url>`.

Never push to `origin` directly and never force-push; the bot account cannot write to
upstream, and PRs are reviewed there.

## Single-use functions

Avoid extracting a function for a single production call site when additional call
sites are unlikely. When inlining a helper, keep its explanatory comments
with the code and add a comment if the helper's name was the only clue to its purpose.

## Outbound HTTP

Route every outbound HTTP request made by the app through its shared rate limiter. Use
`outbound.urlopen()` with pacing enabled, or `subscription_sources.feeds.open_url()`
for subscription sources. This applies to pagination, retries, and metadata requests
so they all share the same per-host pacing and backoff.
