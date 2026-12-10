"""Shared output settings for Seedance reference generation."""

DEFAULT_RESOLUTION = "720p"
DEFAULT_RATIO = "9:16"
RESOLUTIONS = ("480p", "720p", "1080p", "4k")
RATIOS = ("9:16", "16:9", "1:1", "3:4", "4:3", "21:9", "adaptive")

# The full reference-generation models share these limits on Ark and ToAPIs.
DURATION_LIMITS = {"seedance-2.0": (4, 15), "seedance-2.5": (4, 30)}

# Official Seedance dimensions. 2.0 uses different portrait and landscape sizes at 480p.
FIXED_RATIOS = ("16:9", "4:3", "1:1", "3:4", "9:16", "21:9")
SIZES = {
    "480p": ((854, 480), (752, 560), (640, 640), (560, 752), (480, 854), (992, 432)),
    "720p": ((1280, 720), (1112, 834), (960, 960), (834, 1112), (720, 1280), (1470, 630)),
    "1080p": ((1920, 1080), (1664, 1248), (1440, 1440), (1248, 1664), (1080, 1920), (2206, 946)),
    "4k": ((3840, 2160), (3326, 2494), (2880, 2880), (2494, 3326), (2160, 3840), (4398, 1886)),
}


def matches_output_size(width, height, model, resolution, ratio):
    sizes = dict(zip(FIXED_RATIOS, SIZES[resolution]))
    if model == "seedance-2.0" and resolution == "480p":
        sizes.update({"16:9": (864, 496), "9:16": (496, 864)})
    if ratio == "adaptive":
        pixels = [w * h for w, h in sizes.values()]
        return min(pixels) * 0.88 <= width * height <= max(pixels) * 1.12
    expected_w, expected_h = sizes[ratio]
    return abs(width - expected_w) <= 16 and abs(height - expected_h) <= 16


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
