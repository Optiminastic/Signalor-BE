# API Explorer

A local page that lists every backend API and lets you call it.

- URL: `/api/_explorer/` on the backend you are running (e.g. `http://localhost:8000/api/_explorer/`).
- The route list comes from Django's URL config, so it never drifts from the real API.

## Turning it on

- Off by default everywhere.
- `config.settings.development`: on (set `API_EXPLORER_ENABLED=false` to turn it off).
- `config.settings.local_prod`: set `API_EXPLORER_ENABLED=true` in the environment.
- `config.settings.production`: always off; it would publish the full route list.
- When off, `/api/_explorer/` and `/api/_explorer/routes/` return 404.

## What each endpoint shows

- Methods, path parameters, permissions and throttles.
- The view's own docstring and per-method docstrings.
- Input hints: query and body fields the view's code reads, and serializer fields.
- A note when the endpoint is scoped to the caller (needs an email or a Bearer token).

## Calling an endpoint

- **Email**: sent as `email` (query string, and in JSON bodies) for endpoints that still accept the legacy identity.
- **Bearer**: a better-auth JWT or an `sk_live_` API key, sent as `Authorization: Bearer ...`.
  It is kept only for the browser tab (session storage), never in local storage.
- Path values (like `slug`) are remembered by name, so one slug fills every endpoint that uses it.
- **Send** shows status, time and the response; the last response per endpoint is kept in the browser.
- **Copy as curl** copies the request with the token masked.

## Caution

- Requests are real: POST, PATCH and DELETE change data, and some endpoints spend money (LLM or DataForSEO calls).
- Point it at a local database, never at production data.
