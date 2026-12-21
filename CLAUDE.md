for every new feature: first add in: schema folder -> in services, -> routers, -> main.py, -> therapy-api.postman.
for features that call the Medisina API: first add the endpoint to app/medisina/operations.py (look it up with `python portal-backend/contract.py show "<path>"`), then the same flow above, then run `python portal-backend/contract.py check`.

whenever you add a new feature connecting to old backend, these are the folders that will be touched. claude will refer to portal-backend/swagger.json to find the endpoint which we will connect in medisina/operations.py file.
medisina/operations.py enter the api address of old backend. once that is fetched, use it in services/[feature.py]. then of course, like any feature, mention it in routers, schemaa, main.py and therapy-api.

## Environment variables (never forget)
every new setting (a field in `Settings` in app/config.py) must be added to `.env.example` in the SAME change, with a comment saying what it is and a safe placeholder (never a real key). `tests/test_env_example.py` fails if one is missing. Also tell the owner which variables to add on Render (a missing required one stops the deploy; optional ones should default to the safe behaviour). Put real values only in the local `.env` and on Render, never in git.
