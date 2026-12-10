"""Human-readable presentation for the existing admin audit records."""
import re


ACTIONS = {
    "request": ("requests", "异常请求"),
    "login": ("accounts", "登录"),
    "user_create": ("accounts", "新建账号"),
    "user_update": ("accounts", "更新账号"),
    "password_change": ("accounts", "修改密码"),
    "user_sessions_revoke": ("accounts", "撤销会话"),
    "provider_asset_grant": ("accounts", "管理素材授权"),
    "settings": ("settings", "保存生成配置"),
    "connection_save": ("settings", "保存供应商连接"),
    "connection_test": ("settings", "测试供应商连接"),
    "provider_capacity": ("settings", "保存供应商容量策略"),
    "template_save": ("settings", "保存模板"),
    "points_adjustment": ("billing", "调整积分"),
    "provider_cost": ("billing", "登记供应商费用"),
    "model_point_rate": ("billing", "更新积分费率"),
    "point_package": ("billing", "保存积分套餐"),
    "point_order_paid": ("billing", "积分订单到账"),
    "point_order_reversed": ("billing", "积分订单冲正"),
    "hold_assign": ("billing", "分派积分复核"),
    "admin_job_access": ("tasks", "访问任务"),
    "job_close_no_delivery": ("tasks", "终止未交付任务"),
    "runninghub_receipt_reconcile": ("tasks", "核对白模任务单号"),
    "admin_scene_access": ("tasks", "查看场景素材"),
    "scene_visibility": ("settings", "更新场景可见性"),
    "portrait_remove": ("tasks", "移除人物素材"),
    "link_resolved": ("tasks", "解析视频分享链接"),
    "notice_save": ("communications", "保存公告"),
    "feedback_reply": ("communications", "回复反馈"),
}
CATEGORIES = {kind for kind, _ in ACTIONS.values()} | {""}

JOB_ACCESS = {
    "/api/jobs/<job_id>": "查看任务详情",
    "/api/jobs/<job_id>/video": "读取成片视频",
    "/api/jobs/<job_id>/video?download=1": "请求下载成片",
    "/api/jobs/<job_id>/repeat-spec": "读取复用任务所需的设置",
    "/api/jobs/<job_id>/cancel": "访问任务取消操作",
    "/api/jobs/<job_id>/resume": "访问任务恢复操作",
    "/api/jobs/<job_id>/reconcile": "访问上游单号核对操作",
}
HTTP_STATUSES = {
    "400": "请求参数有误", "401": "登录状态无效", "402": "可用积分不足",
    "403": "权限不足", "404": "未找到资源", "409": "请求与当前状态冲突",
    "413": "请求内容过大", "429": "请求频率过高", "503": "服务暂不可用",
}
SERVICES = {"ark": "火山方舟", "toapis": "ToAPIs", "tos": "TOS 对象存储",
            "links": "分享链接解析", "runninghub": "RunningHub"}
TASK_ACTIONS = {"admin_job_access", "job_close_no_delivery", "runninghub_receipt_reconcile", "provider_cost"}


def describe_operation(item):
    action, detail, target = item["action"], item["detail"], item["target"]
    _, label = ACTIONS.get(action, ("", "其他操作"))
    summary = ""
    target_label = ""
    if action == "admin_job_access":
        label = JOB_ACCESS.get(detail, ACTIONS[action][1])
        summary = "任务标题不可用" if not item["subject_name"] else ""
    elif action == "request":
        status = re.search(r" ([45][0-9]{2})$", detail or "")
        if status:
            code = status[1]
            summary = f"{HTTP_STATUSES.get(code, '请求未成功')}（{code}）"
        target_label = "请求编号"
    elif action == "login":
        summary = "登录成功"
    elif action == "settings" and target.isdecimal():
        summary = f"配置版本 {target}"
    elif action in {"connection_save", "connection_test", "provider_capacity"}:
        summary = SERVICES.get(target, "供应商服务")
    elif action == "link_resolved":
        summary = "已取得可用的视频参考地址"
    if action in TASK_ACTIONS:
        target_label = "任务编号"
    return {**item, "action_label": label, "summary": summary,
            "target_label": (target_label or "关联编号") if target else ""}


def matching_labels(needle):
    return (tuple(action for action, (_, label) in ACTIONS.items() if needle in label),
            tuple(route for route, label in JOB_ACCESS.items() if needle in label))
