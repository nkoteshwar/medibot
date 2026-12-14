from langchain_groq import ChatGroq

from backend.config import GROQ_API_KEY, GROQ_MODEL, LLM_PROVIDER

# Strict mode makes Groq enforce the schema while generating. Without it some verdicts come back as invalid JSON.
STRUCTURED_OUTPUT = {"method": "json_schema"} if LLM_PROVIDER == "ollama" else {"method": "json_schema", "strict": True}


def get_llm(model: str = GROQ_MODEL, cache=None):
    """Single place that builds a chat model. `cache` is only passed by the offline evaluators."""
    if LLM_PROVIDER == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=model, temperature=0, seed=42, num_ctx=8192, cache=cache)
    return ChatGroq(
        model=model,
        temperature=0,
        api_key=GROQ_API_KEY,
        reasoning_format="parsed",
        max_retries=8 if cache else 2,  # offline evaluation waits out rate limits, live traffic does not
        cache=cache,
    )
