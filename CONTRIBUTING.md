# How we work on this repo

Three people change this code at the same time, so these rules keep us out of each other's way.
Change them by opening a PR.

## Branches and pull requests
- Never commit to `main` or `dev` directly. `main` is what runs live (Render deploys it).
- Start from the latest `dev`: `git fetch && git checkout -b <name> origin/dev`.
- Branch names: `feat/...`, `fix/...`, `docs/...`, `chore/...`.
- **One feature per PR**, as small as you can make it. Open it against `dev`. The owner merges `dev` into `main`.
- Fill in the PR template. The "what is in this PR" list is what the reviewer checks against what was agreed.
- A feature that is postponed does not go in, even if it is finished.

## Adding a feature (the order matters)
`app/schemas/` -> `app/services/` -> `app/routers/` -> `app/main.py` -> `therapy-api.postman_collection.json`.

Features that call the old backend (Medisina): first add the endpoint to `app/medisina/operations.py`
(look it up with `python portal-backend/contract.py show "<path>"`), then the flow above, then run
`python portal-backend/contract.py check`. See `CLAUDE.md` and `portal-backend/README.md`.

## Commits
- Style: `feat:`, `fix:`, `docs:`, `chore:`, `test:`.
- Use several `-m` lines so the message reads cleanly: a title, then why, what, and anything others must do.

## Database changes
- Only through a migration file in `db/migrations/`, named `V<yyyymmddhhmmss>__what_it_does.sql`.
- **Never edit a migration that was merged.** Write a new one.
- Tell the others, and run `flyway migrate` on the shared database only from merged `dev` (see `db/README.md`).
- Test data lives in `db/seed/` (local database only, never run on the shared one).

## Docs
- Notes, decisions and write-ups go in `docs/`, named `YYYYMMDD_topic_author.md`
  (for example `20261124_database-sync_mohdumar178.md`).
- Guides that keep changing have no date (for example `docs/dev-environment.md`).

## Secrets
- Never commit `.env`, `.env.*` (except the `*.example` files), keys or Postman environment files.
- Real values live in a password manager and in Render's Environment page, never in chat or git.
- A new required setting must be added to `.env.example` and to Render **before** the PR is merged.
