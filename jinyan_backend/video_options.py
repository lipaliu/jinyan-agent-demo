"""Shared output settings for Seedance reference generation."""

DEFAULT_RESOLUTION = "720p"
DEFAULT_RATIO = "9:16"
RESOLUTIONS = ("480p", "720p", "1080p", "4k")
RATIOS = ("9:16", "16:9", "1:1", "3:4", "4:3", "21:9", "adaptive")

# The full reference-generation models share these limits on Ark and ToAPIs.
DURATION_LIMITS = {"seedance-2.0": (4, 15), "seedance-2.5": (4, 30)}


def capabilities():
    return {
        "resolutions": RESOLUTIONS,
        "ratios": RATIOS,
        "durations": {model: {"min": low, "max": high} for model, (low, high) in DURATION_LIMITS.items()},
    }


def read_output_options(values):
    model = values.get("model")
    if not isinstance(model, str) or model not in DURATION_LIMITS:
        raise ValueError("请选择 Seedance 2.0 或 2.5。")
    low, high = DURATION_LIMITS[model]
    duration = values.get("duration")
    if type(duration) is not int or not low <= duration <= high:
        raise ValueError(f"该模型的生成时长须为 {low}–{high} 秒内的整数。")
    resolution = values.get("resolution", DEFAULT_RESOLUTION)
    if resolution not in RESOLUTIONS:
        raise ValueError("请选择支持的成片清晰度。")
    ratio = values.get("ratio", DEFAULT_RATIO)
    if ratio not in RATIOS:
        raise ValueError("请选择支持的成片画幅。")
    return {"model": model, "duration": duration, "resolution": resolution, "ratio": ratio}
