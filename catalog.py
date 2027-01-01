"""
Curated model catalog keyed by VRAM tier (GB).
All selections are deterministic — no LLM involvement.
Each entry lists models that fit comfortably within the available VRAM.
"""

from models import ModelRecommendation

# fmt: off
_CATALOG: dict[int, list[ModelRecommendation]] = {
    16: [  # NVIDIA T4
        ModelRecommendation(repo_id="meta-llama/Llama-3.2-1B-Instruct",       display_name="Llama 3.2 1B Instruct",    size_params="1B",    vram_required_gb=4),
        ModelRecommendation(repo_id="meta-llama/Llama-3.2-3B-Instruct",       display_name="Llama 3.2 3B Instruct",    size_params="3B",    vram_required_gb=8),
        ModelRecommendation(repo_id="google/gemma-2-2b-it",                   display_name="Gemma 2 2B Instruct",      size_params="2B",    vram_required_gb=6),
        ModelRecommendation(repo_id="microsoft/Phi-3-mini-4k-instruct",       display_name="Phi-3 Mini 4K",            size_params="3.8B",  vram_required_gb=8),
        ModelRecommendation(repo_id="mistralai/Mistral-7B-Instruct-v0.3",     display_name="Mistral 7B Instruct",      size_params="7B",    vram_required_gb=14, notes="fp16 only"),
    ],
    24: [  # NVIDIA A10G
        ModelRecommendation(repo_id="meta-llama/Meta-Llama-3.1-8B-Instruct",  display_name="Llama 3.1 8B Instruct",   size_params="8B",    vram_required_gb=16),
        ModelRecommendation(repo_id="meta-llama/Llama-3.2-11B-Vision-Instruct",display_name="Llama 3.2 11B Vision",   size_params="11B",   vram_required_gb=22),
        ModelRecommendation(repo_id="google/gemma-2-9b-it",                   display_name="Gemma 2 9B Instruct",     size_params="9B",    vram_required_gb=18),
        ModelRecommendation(repo_id="mistralai/Mistral-7B-Instruct-v0.3",     display_name="Mistral 7B Instruct",     size_params="7B",    vram_required_gb=14),
        ModelRecommendation(repo_id="Qwen/Qwen2.5-7B-Instruct",               display_name="Qwen 2.5 7B Instruct",   size_params="7B",    vram_required_gb=14),
    ],
    80: [  # NVIDIA H100/A100 80GB
        ModelRecommendation(repo_id="openai/gpt-oss-120b",                    display_name="Codex OSS 120B (MXFP4)",  size_params="120B",  vram_required_gb=75, notes="MXFP4 MoE weights; fits single 80GB GPU"),
        ModelRecommendation(repo_id="meta-llama/Meta-Llama-3.1-70B-Instruct", display_name="Llama 3.1 70B Instruct",  size_params="70B",   vram_required_gb=70),
        ModelRecommendation(repo_id="meta-llama/Llama-3.3-70B-Instruct",      display_name="Llama 3.3 70B Instruct",  size_params="70B",   vram_required_gb=70),
        ModelRecommendation(repo_id="Qwen/Qwen2.5-72B-Instruct",              display_name="Qwen 2.5 72B Instruct",   size_params="72B",   vram_required_gb=72, notes="tight; use fp8"),
        ModelRecommendation(repo_id="mistralai/Mixtral-8x7B-Instruct-v0.1",   display_name="Mixtral 8×7B MoE",        size_params="~46B",  vram_required_gb=60),
        ModelRecommendation(repo_id="google/gemma-2-27b-it",                  display_name="Gemma 2 27B Instruct",    size_params="27B",   vram_required_gb=54),
    ],
    96: [  # 4× NVIDIA A10G
        ModelRecommendation(repo_id="meta-llama/Meta-Llama-3.1-70B-Instruct", display_name="Llama 3.1 70B Instruct",  size_params="70B",   vram_required_gb=70),
        ModelRecommendation(repo_id="Qwen/Qwen2.5-72B-Instruct",              display_name="Qwen 2.5 72B Instruct",   size_params="72B",   vram_required_gb=72),
        ModelRecommendation(repo_id="mistralai/Mixtral-8x7B-Instruct-v0.1",   display_name="Mixtral 8×7B MoE",        size_params="~46B",  vram_required_gb=60),
        ModelRecommendation(repo_id="google/gemma-2-27b-it",                  display_name="Gemma 2 27B Instruct",    size_params="27B",   vram_required_gb=54),
    ],
    320: [  # 4× NVIDIA A100
        ModelRecommendation(repo_id="meta-llama/Meta-Llama-3.1-405B-Instruct-FP8", display_name="Llama 3.1 405B FP8", size_params="405B", vram_required_gb=280),
        ModelRecommendation(repo_id="meta-llama/Llama-3.3-70B-Instruct",      display_name="Llama 3.3 70B Instruct",  size_params="70B",   vram_required_gb=70),
        ModelRecommendation(repo_id="Qwen/Qwen2.5-72B-Instruct",              display_name="Qwen 2.5 72B Instruct",   size_params="72B",   vram_required_gb=72),
    ],
}
# fmt: on

def get_compatible_models(vram_gb: int) -> list[ModelRecommendation]:
    """Prefer the closest fitting tier, retaining smaller models without duplicates."""
    choices: dict[str, ModelRecommendation] = {}
    for tier in sorted(_CATALOG, key=lambda gb: (gb > vram_gb, abs(gb - vram_gb))):
        for model in _CATALOG[tier]:
            if model.vram_required_gb <= vram_gb:
                choices.setdefault(model.repo_id, model)
    return list(choices.values())


def minimum_vram(repo_id: str) -> int | None:
    """Unknown models have no catalog estimate."""
    return min(
        (m.vram_required_gb for models in _CATALOG.values() for m in models if m.repo_id == repo_id),
        default=None,
    )
