"""Canonical display names shared by publication planning and rendering."""

_MODEL_DISPLAY_NAMES = {
    "cma-es": "CMA-ES",
    "de": "DE",
    "pso": "PSO",
    "qwen2.5-coder-14b": "Qwen 14B",
    "qwen2.5-coder-32b": "Qwen 32B",
    "qwen3-coder-next": "Qwen3",
    "gpt-6 luna": "Luna",
    "gpt-6-luna": "Luna",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "baseline": "Baseline",
    "thinking": "Thinking",
    "vectorization": "Vectorization",
    "guided": "Guided",
    "explicit": "Explicit",
    "implicit": "Implicit",
}


def model_display_name(model: str) -> str:
    """Return the established publication display name for a solver or model ID."""
    key = model.casefold().removeprefix("gwdg.").removeprefix("openai.").removeprefix("anthropic.")
    key = key.removesuffix("-instruct-q4_k_m.gguf")
    return _MODEL_DISPLAY_NAMES.get(key, model)
