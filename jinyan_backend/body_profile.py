"""Validate JinYan's body controls and describe them for the image and video models."""

PRESET_NAMES = {
    "hourglass": "沙漏 S 型",
    "pear": "梨形曲线",
    "slender": "高挑纤细",
    "curvy": "圆润柔和",
}

PROPORTIONS = {
    "shoulder": ("肩宽", "偏窄", "适中", "偏宽"),
    "bust": ("胸部轮廓", "偏平缓", "适中", "偏饱满"),
    "waist": ("腰部轮廓", "偏纤细", "适中", "偏宽"),
    "hip": ("臀部轮廓", "偏平缓", "适中", "偏圆润"),
}


def read_body_profile(value):
    if not isinstance(value, dict):
        raise ValueError("身材参数格式不正确。")
    profile = {}
    for key, label, minimum, maximum in (("height", "身高", 150, 182), ("weight", "体重", 38, 68)):
        number = value.get(key)
        if type(number) is not int or not minimum <= number <= maximum:
            raise ValueError(f"{label}须为 {minimum} 至 {maximum} 的整数。")
        profile[key] = number
    if "preset_id" in value:
        preset = value["preset_id"]
        if not isinstance(preset, str) or preset not in PRESET_NAMES:
            raise ValueError("身材预设无效。")
        profile["preset_id"] = preset
    for key, (label, *_levels) in PROPORTIONS.items():
        if key not in value:
            continue
        number = value[key]
        if type(number) not in (float, int) or not 0 <= number <= 1:
            raise ValueError(f"{label}的相对比例须在 0 到 1 之间。")
        profile[key] = number
    return profile


def describe_body(profile):
    details = [f"身高 {profile['height']} cm、体重 {profile['weight']} kg"]
    if preset := PRESET_NAMES.get(profile.get("preset_id")):
        details.append(preset + "体型")
    shapes = []
    for key, (label, low, middle, high) in PROPORTIONS.items():
        if key in profile:
            value = profile[key]
            direction = low if value < 0.4 else high if value >= 0.65 else middle
            shapes.append(f"{label}{direction}（相对值 {value:.0%}）")
    if shapes:
        details.append("、".join(shapes))
    return "，".join(details)
