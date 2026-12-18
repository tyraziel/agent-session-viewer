"""Provider-independent lookup against the viewer's known model catalogs."""

from agent_session_viewer.pricing import ModelPricing, get_pricing as get_claude_pricing


def get_known_model_pricing(model: str) -> ModelPricing | None:
    """Use explicit provider mappings, then fall back to known model IDs."""
    provider, separator, model_id = model.partition("/")
    if not separator:
        provider = ""
        model_id = model
    if not model_id:
        return None

    if provider in {"anthropic", "claude"}:
        return get_claude_pricing(model_id)
    if provider in {"openai", "openai-codex"}:
        return _get_codex_pricing(model_id)

    claude_pricing = get_claude_pricing(model_id)
    if claude_pricing is not None:
        return claude_pricing
    return _get_codex_pricing(model_id)


def _get_codex_pricing(model_id: str) -> ModelPricing | None:
    # Import lazily because the Codex catalog uses ModelPricing from pricing.py.
    from agent_session_viewer.providers.codex import get_codex_pricing

    return get_codex_pricing(model_id)
