# Configuration is a set of independent axes

The app used to be a single Databricks + Posit Connect deployment. We split configuration into independent axes — auth mode, publisher, app backend, LLM provider and named dashboard sources — so Connect can host the app without Databricks, and local deployments can run without Connect. All selectors are explicit and there is no legacy translation layer: the old env-only configuration is replaced and the docs/tests move to the explicit form.

## Considered Options

- A single `Q2DASH_DEPLOYMENT=connect|local` switch was simpler, but would couple hosting/auth to storage and LLM choice, which the project explicitly wants to avoid.
- Auto-inferring modes from whichever variables happen to be set was rejected as hidden defaults.

## Consequences

- `Q2DASH_AUTH=connect|header|local`, `Q2DASH_PUBLISHER=connect|none`, `Q2DASH_APP_BACKEND=sql|databricks` and `Q2DASH_LLM_PROVIDER=openai_compatible|databricks` are selected explicitly.
- `auth=local` uses an optional `Q2DASH_USER` defaulting to `local`; `auth=header` requires `Q2DASH_USER_HEADER`; `auth=connect` keeps the Connect header flow.
- `Q2DASH_LOCAL_ROOT` and the old `Q2DASH_DEV_*` fallbacks leave production configuration; test doubles stay in tests.
