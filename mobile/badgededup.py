"""通知角标同步与本地提醒时区 —— 核心模块。

修复的六类问题：
1. 角标按服务端全量同步（nbd_badge_sync）：不再本地逐条累加，
   每次以服务端下发的全量未读数为准，读一条不影响其余会话的计数口径。
2. 通知按会话聚合 id（nbd_notify_aggregate）：通知 id 由会话 id 派生，
   同一会话的多条消息更新同一条系统通知，而不是互相覆盖或堆叠。
3. 提醒按本地时区重算（nbd_tz_recompute）：定时时刻以 UTC 存储，
   展示/调度时按设备当前时区换算，跨时区后提醒时间不偏移。
4. 前台按可见性抑制（nbd_foreground_suppress）：应用在前台且目标页
   可见时不弹系统通知，避免点开后重复进入同一页面。
5. 权限按状态降级（nbd_permission_degrade）：通知权限被关闭后
   清空角标并停止本地通知，不再挂着不存在的未读。
6. 点击按意图去重（nbd_intent_dedup）：相同意图（目标页 + 参数）
   的点击只路由一次。
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _as_dict(payload):
    """把任意输入规整为 dict；非 dict 输入包装成 {"value": payload}。"""
    if isinstance(payload, dict):
        return dict(payload)
    return {"value": payload}


def _stable_id(*parts) -> int:
    """由若干字段派生稳定的 31 位正整数 id（同一输入永远同一 id）。"""
    key = "|".join(str(p) for p in parts)
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) & 0x7FFFFFFF


# ---------------------------------------------------------------------------
# 1. 角标按服务端全量同步
# ---------------------------------------------------------------------------

def nbd_badge_sync(payload):
    """以服务端全量未读为准计算角标。

    输入 dict 可含：
      - server_unread: 服务端下发的全量未读，list[int] 或 {会话: 未读数}
      - permission_granted: 通知权限是否开启（默认 True）
    返回 {"badge": int, "source": "server"}。角标永远等于服务端全量之和，
    不做本地累加，因此不会出现"读了一条其余没清、角标停在旧数字"。
    """
    state = _as_dict(payload)
    server_unread = state.get("server_unread", 0)
    if isinstance(server_unread, dict):
        total = sum(max(0, int(v)) for v in server_unread.values())
    elif isinstance(server_unread, (list, tuple)):
        total = sum(max(0, int(v)) for v in server_unread)
    else:
        try:
            total = max(0, int(server_unread))
        except (TypeError, ValueError):
            total = 0
    if not state.get("permission_granted", True):
        total = 0
    return {"badge": total, "source": "server"}


# ---------------------------------------------------------------------------
# 2. 通知按会话聚合 id
# ---------------------------------------------------------------------------

def nbd_notify_aggregate(payload):
    """把消息列表按会话聚合成系统通知。

    输入 dict 可含：
      - messages: [{"conversation_id": ..., "text": ..., "ts": ...}, ...]
    每条系统通知的 id 由 conversation_id 派生（稳定），同一会话的多条
    消息合并为一条通知（messages 列表保留全部，count 计数）。
    返回 {"notifications": [...]}，按会话 id 排序保证确定性。
    """
    state = _as_dict(payload)
    messages = state.get("messages", [])
    if not isinstance(messages, (list, tuple)):
        messages = [messages]
    groups = {}
    for msg in messages:
        msg = _as_dict(msg)
        conv = msg.get("conversation_id", msg.get("conversation", "default"))
        group = groups.setdefault(str(conv), {
            "notification_id": _stable_id("conversation", conv),
            "conversation_id": str(conv),
            "messages": [],
            "count": 0,
        })
        group["messages"].append(msg)
        group["count"] += 1
    notifications = [groups[k] for k in sorted(groups)]
    for n in notifications:
        last = n["messages"][-1]
        n["latest_text"] = last.get("text", last.get("value", ""))
    return {"notifications": notifications}


# ---------------------------------------------------------------------------
# 3. 提醒按本地时区重算
# ---------------------------------------------------------------------------

def nbd_tz_recompute(payload):
    """把 UTC 存储的提醒时刻换算到设备当前本地时区。

    输入 dict 可含：
      - reminders: [{"id": ..., "utc": "ISO8601 或 epoch 秒"}, ...]
      - tz_offset_minutes: 设备本地时区相对 UTC 的偏移（默认 0）
    存储层永远用 UTC，调度/展示时按当前设备时区重算，
    跨时区飞行后提醒的绝对时刻不变、本地显示随之更新。
    返回 {"reminders": [{"id", "utc", "local"}...]}。
    """
    state = _as_dict(payload)
    offset = timedelta(minutes=int(state.get("tz_offset_minutes", 0)))
    local_tz = timezone(offset)
    reminders = state.get("reminders", [])
    if not isinstance(reminders, (list, tuple)):
        reminders = [reminders]
    out = []
    for rem in reminders:
        rem = _as_dict(rem)
        raw = rem.get("utc", rem.get("value", 0))
        if isinstance(raw, (int, float)):
            utc_dt = datetime.fromtimestamp(raw, tz=timezone.utc)
        else:
            text = str(raw).replace("Z", "+00:00")
            utc_dt = datetime.fromisoformat(text)
            if utc_dt.tzinfo is None:
                utc_dt = utc_dt.replace(tzinfo=timezone.utc)
            else:
                utc_dt = utc_dt.astimezone(timezone.utc)
        local_dt = utc_dt.astimezone(local_tz)
        out.append({
            "id": rem.get("id", _stable_id("reminder", raw)),
            "utc": utc_dt.isoformat(),
            "local": local_dt.isoformat(),
        })
    return {"reminders": out}


# ---------------------------------------------------------------------------
# 4. 前台按可见性抑制
# ---------------------------------------------------------------------------

def nbd_foreground_suppress(payload):
    """应用在前台且目标页可见时抑制系统通知。

    输入 dict 可含：
      - app_state: "foreground" | "background"（默认 "background"）
      - visible_page: 当前可见页面路由
      - target_page: 通知目标页面路由
    返回 {"show_notification": bool, "reason": str}。
    前台且目标页已可见 -> 不弹通知，直接视为已读，避免重复进入同一页面。
    """
    state = _as_dict(payload)
    app_state = state.get("app_state", "background")
    visible = state.get("visible_page")
    target = state.get("target_page")
    if app_state != "foreground":
        return {"show_notification": True, "reason": "app_in_background"}
    if visible is not None and visible == target:
        return {"show_notification": False, "reason": "target_page_visible"}
    return {"show_notification": True, "reason": "foreground_other_page"}


# ---------------------------------------------------------------------------
# 5. 权限按状态降级
# ---------------------------------------------------------------------------

def nbd_permission_degrade(payload):
    """通知权限关闭时降级：清角标、停本地通知。

    输入 dict 可含：
      - permission_granted: bool（默认 True）
      - pending_notifications: 待发送通知列表
      - badge: 当前角标
    返回 {"permission_granted", "badge", "deliver": [...]}。
    权限关闭时 badge 归零、deliver 为空，不再累计不存在的未读。
    """
    state = _as_dict(payload)
    granted = bool(state.get("permission_granted", True))
    pending = state.get("pending_notifications", [])
    if not isinstance(pending, (list, tuple)):
        pending = [pending]
    if granted:
        badge = state.get("badge")
        try:
            badge = max(0, int(badge)) if badge is not None else len(pending)
        except (TypeError, ValueError):
            badge = len(pending)
        return {"permission_granted": True, "badge": badge, "deliver": list(pending)}
    return {"permission_granted": False, "badge": 0, "deliver": []}


# ---------------------------------------------------------------------------
# 6. 点击按意图去重
# ---------------------------------------------------------------------------

def nbd_intent_dedup(payload):
    """对点击意图按 (目标页, 参数) 去重，相同意图只路由一次。

    输入 dict 可含：
      - intents: [{"route": ..., "params": {...}}, ...]
    返回 {"intents": [...]}，保持首次出现顺序，重复项丢弃。
    """
    state = _as_dict(payload)
    intents = state.get("intents", [])
    if not isinstance(intents, (list, tuple)):
        intents = [intents]
    seen = set()
    unique = []
    for intent in intents:
        intent = _as_dict(intent)
        route = intent.get("route", intent.get("target", ""))
        params = intent.get("params", {})
        if isinstance(params, dict):
            param_key = tuple(sorted((str(k), str(v)) for k, v in params.items()))
        else:
            param_key = (("value", str(params)),)
        key = (str(route), param_key)
        if key in seen:
            continue
        seen.add(key)
        unique.append(intent)
    return {"intents": unique}


# ---------------------------------------------------------------------------
# 流水线：load -> build -> render -> validate -> metrics -> audit
# ---------------------------------------------------------------------------

def load_badgededup(payload):
    """加载原始事件流，规整为统一的事件 dict 列表。"""
    state = _as_dict(payload)
    events = state.get("events", state.get("value", []))
    if not isinstance(events, (list, tuple)):
        events = [events]
    return {"events": [_as_dict(e) for e in events], "config": state}


def build_badgededup(payload):
    """由事件流构建通知计划：聚合 -> 时区重算 -> 前台抑制 -> 权限降级。"""
    state = _as_dict(payload)
    config = state.get("config", {})
    events = state.get("events", [])

    messages = [e for e in events if e.get("type", "message") == "message"]
    aggregated = nbd_notify_aggregate({"messages": messages})

    reminders = [e for e in events if e.get("type") == "reminder"]
    recomputed = nbd_tz_recompute({
        "reminders": reminders,
        "tz_offset_minutes": config.get("tz_offset_minutes", 0),
    })

    plan = {
        "notifications": aggregated["notifications"],
        "reminders": recomputed["reminders"],
        "config": config,
    }

    suppress = nbd_foreground_suppress({
        "app_state": config.get("app_state", "background"),
        "visible_page": config.get("visible_page"),
        "target_page": config.get("target_page"),
    })
    if not suppress["show_notification"]:
        plan["notifications"] = []

    degraded = nbd_permission_degrade({
        "permission_granted": config.get("permission_granted", True),
        "pending_notifications": plan["notifications"],
        "badge": sum(n["count"] for n in plan["notifications"]),
    })
    plan["notifications"] = degraded["deliver"]
    plan["badge"] = degraded["badge"]
    return plan


def render_badgededup(payload):
    """把通知计划渲染为可投递项：去重点击意图并生成最终展示结构。"""
    plan = _as_dict(payload)
    notifications = plan.get("notifications", [])
    rendered = []
    for n in notifications:
        n = _as_dict(n)
        rendered.append({
            "notification_id": n.get("notification_id"),
            "conversation_id": n.get("conversation_id"),
            "count": n.get("count", 1),
            "title": n.get("latest_text", ""),
            "intent": {
                "route": plan.get("config", {}).get("target_page", "/conversation"),
                "params": {"conversation_id": n.get("conversation_id")},
            },
        })
    intents = nbd_intent_dedup({"intents": [r["intent"] for r in rendered]})
    keep = {(i.get("route"), str(sorted((i.get("params") or {}).items())))
            for i in intents["intents"]}
    rendered = [r for r in rendered
                if (r["intent"]["route"], str(sorted(r["intent"]["params"].items()))) in keep]
    return {
        "badge": plan.get("badge", 0),
        "items": rendered,
        "reminders": plan.get("reminders", []),
    }


def validate_badgededup(payload):
    """校验渲染结果：角标非负、通知 id 稳定且按会话唯一。"""
    rendered = _as_dict(payload)
    items = rendered.get("items", [])
    errors = []
    if not isinstance(rendered.get("badge", 0), int) or rendered.get("badge", 0) < 0:
        errors.append("badge_must_be_non_negative_int")
    seen_conv = set()
    for item in items:
        item = _as_dict(item)
        conv = item.get("conversation_id")
        if conv in seen_conv:
            errors.append(f"duplicate_conversation:{conv}")
        seen_conv.add(conv)
        expected = _stable_id("conversation", conv)
        if item.get("notification_id") not in (None, expected):
            errors.append(f"unstable_notification_id:{conv}")
    return {"ok": not errors, "errors": errors}


def metrics_badgededup(payload):
    """统计渲染结果的基础指标。"""
    rendered = _as_dict(payload)
    items = rendered.get("items", [])
    return {
        "badge": rendered.get("badge", 0),
        "notification_count": len(items),
        "reminder_count": len(rendered.get("reminders", [])),
        "total_unread": sum(_as_dict(i).get("count", 1) for i in items),
    }


def audit_badgededup(payload):
    """审计：跑一遍完整流水线并校验，返回审计报告。"""
    state = _as_dict(payload)
    plan = build_badgededup(state if "events" in state else {"events": [], "config": state})
    rendered = render_badgededup(plan)
    validation = validate_badgededup(rendered)
    metrics = metrics_badgededup(rendered)
    return {
        "ok": validation["ok"],
        "errors": validation["errors"],
        "metrics": metrics,
        "rendered": rendered,
    }


def fallback_badgededup(payload):
    """降级路径：任一阶段异常时返回安全空态（角标 0、无通知）。"""
    try:
        return audit_badgededup(payload)
    except Exception as exc:  # noqa: BLE001 - 降级路径必须兜底
        return {
            "ok": False,
            "errors": [f"fallback:{type(exc).__name__}"],
            "metrics": {"badge": 0, "notification_count": 0,
                        "reminder_count": 0, "total_unread": 0},
            "rendered": {"badge": 0, "items": [], "reminders": []},
        }


def determinism_badgededup(payload):
    """确定性检查：同一输入跑两遍流水线，结果必须完全一致。"""
    first = audit_badgededup(payload)
    second = audit_badgededup(payload)
    return {"deterministic": first == second, "first": first, "second": second}


def replay_badgededup(payload):
    """重放：把事件流按顺序逐条喂入流水线，返回每步后的角标轨迹。"""
    state = _as_dict(payload)
    events = state.get("events", [])
    if not isinstance(events, (list, tuple)):
        events = [events]
    config = state.get("config", {k: v for k, v in state.items() if k != "events"})
    trace = []
    for i in range(len(events) + 1):
        audit = audit_badgededup({"events": list(events[:i]), "config": config})
        trace.append({"step": i, "badge": audit["metrics"]["badge"],
                      "ok": audit["ok"]})
    return {"trace": trace}
