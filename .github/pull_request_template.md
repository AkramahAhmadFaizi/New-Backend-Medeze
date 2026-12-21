## What and why
<!-- One or two sentences. What changes, and what problem does it solve? -->

## What is in this PR
<!-- A short list of the things it adds, changes or removes. The reviewer checks this list against what was agreed. -->
-

## Checklist
- [ ] **One feature only.** Nothing here that is unrelated to the title.
- [ ] **Nothing we agreed to postpone** is included (the reviewer checks this against the list above).
- [ ] Tests added or updated, and `pytest` passes.
- [ ] New feature follows the flow: `schemas` -> `services` -> `routers` -> `main.py` -> Postman collection.
- [ ] Calls the Medisina API? Endpoint added to `app/medisina/operations.py` and `python portal-backend/contract.py check` passes.
- [ ] New environment variable? Added to `.env.example` **and** to Render (a missing required one stops the deploy).
- [ ] Database change? New migration file (never edit an existing one). Say when to run `flyway migrate`.
- [ ] No secrets, keys or `.env*` files committed.

## Frontend impact
<!-- Does the frontend need to change anything (new header, new field, new error code, removed field)? Write "None" if not. -->

## How to test
<!-- Steps, or the Postman request to run. -->
