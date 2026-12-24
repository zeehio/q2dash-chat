# Chat completions use Databricks or a generic OpenAI-compatible provider

`Q2DASH_LLM_PROVIDER=openai_compatible` calls any OpenAI-compatible chat-completions endpoint (OpenRouter, OpenAI, Ollama, vLLM) using `Q2DASH_LLM_BASE_URL`, `Q2DASH_LLM_MODEL`, `Q2DASH_LLM_API_KEY` and optional `Q2DASH_LLM_HEADERS_JSON`. `Q2DASH_LLM_PROVIDER=databricks` keeps the existing Model Serving gateway.

## Consequences

- The OpenAI-compatible path uses credentials from the process/content environment, including when hosted on Connect without Databricks; no Connect OAuth integration is involved.
- Only the Databricks gateway sends `Databricks-Ai-Gateway-Request-Tags`; API keys are never persisted or sent to the LLM.
- No native Anthropic provider is added in this version.
