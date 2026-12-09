"""任务级内存事件缓冲（docs/DESIGN_DISCOVERY.md §论文搜索-结果分析）。

分析任务在 worker 里产生 delta / tool / status 等细粒度事件，落库只有
status/message 两个槽位装不下；/api/jobs/{id}/events 轮询到新事件时按 seq
补发给前端，断线重连/刷新页面后从 seq 0 全量重放（前端据此重建流式文本）。
缓冲不随任务终止清空——任务完成与消费者 drain 之间存在竞态，立刻清空会把
还没补发的 delta 一并丢掉；改为按 buffer 个数上限淘汰最旧的任务，内存有界。
"""

from __future__ import annotations

import threading

_MAX_EVENTS = 4000
_MAX_BUFFERS = 32

_lock = threading.Lock()
_buffers: dict[str, list[dict]] = {}


def push_job_event(job_id: str, event_type: str, data: dict) -> int:
    """追加一条事件，返回其 seq（从 1 起，单调递增）。"""
    with _lock:
        buffer = _buffers.setdefault(job_id, [])
        if len(buffer) >= _MAX_EVENTS:
            # 极端长回答：丢最旧的 delta，保住 recent 事件与 seq 单调性。
            del buffer[: len(buffer) - _MAX_EVENTS + 1]
        if len(_buffers) > _MAX_BUFFERS:
            # 淘汰最旧任务的缓冲（消费它的连接早已结束；无消费者的任务也不至于泄漏）。
            for stale in list(_buffers)[: len(_buffers) - _MAX_BUFFERS]:
                del _buffers[stale]
        event = {"seq": (buffer[-1]["seq"] if buffer else 0) + 1, "type": event_type, "data": data}
        buffer.append(event)
        return event["seq"]


def drain_job_events(job_id: str, after_seq: int = 0) -> list[dict]:
    with _lock:
        return [dict(event) for event in _buffers.get(job_id, []) if event["seq"] > after_seq]


def clear_job_events(job_id: str) -> None:
    with _lock:
        _buffers.pop(job_id, None)
