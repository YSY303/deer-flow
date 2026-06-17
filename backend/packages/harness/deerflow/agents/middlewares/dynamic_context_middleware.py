"""Middleware to inject dynamic context (memory, current date) as a system-reminder.

The system prompt is kept fully static for maximum prefix-cache reuse across users
and sessions.  The current date is always injected.  Per-user memory is also injected
when ``memory.injection_enabled`` is True in the app config.  Both are delivered once
per conversation as a dedicated <system-reminder> HumanMessage inserted before the
first user message (frozen-snapshot pattern).

When a conversation spans midnight the middleware detects the date change and injects
a lightweight date-update reminder as a separate HumanMessage before the current turn.
This correction is persisted so subsequent turns on the new day see a consistent history
and do not re-inject.

Reminder format:

    <system-reminder>
    <memory>...</memory>

    <current_date>2026-05-08, Friday</current_date>
    </system-reminder>

Date-update format:

    <system-reminder>
    <current_date>2026-05-09, Saturday</current_date>
    </system-reminder>
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, override

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime

if TYPE_CHECKING:
    from deerflow.config.app_config import AppConfig

logger = logging.getLogger(__name__)

_DATE_RE = re.compile(r"<current_date>([^<]+)</current_date>")
_WORK_MODE_RE = re.compile(r'<work_mode mode="([^"]+)">')
_VALID_WORK_MODES = frozenset({"ask", "plan", "agent"})
_DYNAMIC_CONTEXT_REMINDER_KEY = "dynamic_context_reminder"
_SUMMARY_MESSAGE_NAME = "summary"


def _extract_date(content: str) -> str | None:
    """Return the first <current_date> value found in *content*, or None."""
    m = _DATE_RE.search(content)
    return m.group(1) if m else None


def _extract_work_mode(content: str) -> str | None:
    """Return the work mode value from an injected reminder, or None."""
    m = _WORK_MODE_RE.search(content)
    return m.group(1) if m else None


def _normalize_work_mode(value: object) -> str | None:
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _VALID_WORK_MODES:
            return normalized
    return None


def is_dynamic_context_reminder(message: object) -> bool:
    """Return whether *message* is a hidden dynamic-context reminder."""
    return isinstance(message, HumanMessage) and bool(message.additional_kwargs.get(_DYNAMIC_CONTEXT_REMINDER_KEY))


def _last_injected_date(messages: list) -> str | None:
    """Scan messages in reverse and return the most recently injected date.

    Detection uses the ``dynamic_context_reminder`` additional_kwargs flag rather
    than content substring matching, so user messages containing ``<system-reminder>``
    are not mistakenly treated as injected reminders.
    """
    for msg in reversed(messages):
        if is_dynamic_context_reminder(msg):
            content_str = msg.content if isinstance(msg.content, str) else str(msg.content)
            date = _extract_date(content_str)
            if date is not None:
                return date
    return None


def _last_injected_work_mode(messages: list) -> str | None:
    for msg in reversed(messages):
        if is_dynamic_context_reminder(msg):
            content_str = msg.content if isinstance(msg.content, str) else str(msg.content)
            work_mode = _extract_work_mode(content_str)
            if work_mode is not None:
                return work_mode
    return None


def _is_user_injection_target(message: object) -> bool:
    """Return whether *message* can receive a dynamic-context reminder."""
    return isinstance(message, HumanMessage) and not is_dynamic_context_reminder(message) and message.name != _SUMMARY_MESSAGE_NAME


class DynamicContextMiddleware(AgentMiddleware):
    """Inject memory and current date into HumanMessages as a <system-reminder>.

    First turn
    ----------
    Prepends a full system-reminder (memory + date) to the first HumanMessage and
    persists it (same message ID).  The first message is then frozen for the whole
    session — its content never changes again, so the prefix cache can hit on every
    subsequent turn.

    Midnight crossing
    -----------------
    If the conversation spans midnight, the current date differs from the date that
    was injected earlier.  In that case a lightweight date-update reminder is prepended
    to the **current** (last) HumanMessage and persisted.  Subsequent turns on the new
    day see the corrected date in history and skip re-injection.
    """

    def __init__(self, agent_name: str | None = None, *, app_config: AppConfig | None = None, work_mode: str | None = None):
        super().__init__()
        self._agent_name = agent_name
        self._app_config = app_config
        self._work_mode = _normalize_work_mode(work_mode)

    def _current_work_mode(self, runtime: Runtime | None) -> str | None:
        runtime_mode = None
        if runtime is not None and isinstance(runtime.context, dict):
            runtime_mode = _normalize_work_mode(runtime.context.get("work_mode"))
        return runtime_mode or self._work_mode

    @staticmethod
    def _build_work_mode_section(work_mode: str) -> str:
        if work_mode == "ask":
            body = "Ask mode: answer, inspect, search, and explain using read-only tools only. If the user asks you to modify state, explain that Agent mode is required."
        elif work_mode == "plan":
            body = "Plan mode: inspect with read-only tools and produce an execution plan. Do not modify state or execute the plan."
        else:
            body = "Agent mode: execute the user's request with available tools, while respecting skill gates, permissions, and confirmations."
        return "\n".join([f'<work_mode mode="{work_mode}">', body, "</work_mode>"])

    def _build_full_reminder(self, work_mode: str | None) -> str:
        from deerflow.agents.lead_agent.prompt import _get_memory_context

        # Memory injection is gated by injection_enabled; date is always included.
        injection_enabled = self._app_config.memory.injection_enabled if self._app_config else True
        memory_context = _get_memory_context(self._agent_name, app_config=self._app_config) if injection_enabled else ""
        current_date = datetime.now().strftime("%Y-%m-%d, %A")

        lines: list[str] = ["<system-reminder>"]
        if memory_context:
            lines.append(memory_context.strip())
            lines.append("")  # blank line separating memory from date
        lines.append(f"<current_date>{current_date}</current_date>")
        if work_mode is not None:
            lines.append(self._build_work_mode_section(work_mode))
        lines.append("</system-reminder>")

        return "\n".join(lines)

    def _build_date_update_reminder(self, work_mode: str | None) -> str:
        current_date = datetime.now().strftime("%Y-%m-%d, %A")
        lines = ["<system-reminder>", f"<current_date>{current_date}</current_date>"]
        if work_mode is not None:
            lines.append(self._build_work_mode_section(work_mode))
        lines.append("</system-reminder>")
        return "\n".join(lines)

    def _build_mode_update_reminder(self, work_mode: str) -> str:
        return "\n".join(["<system-reminder>", self._build_work_mode_section(work_mode), "</system-reminder>"])

    @staticmethod
    def _make_reminder_and_user_messages(original: HumanMessage, reminder_content: str) -> tuple[HumanMessage, HumanMessage]:
        """Return (reminder_msg, user_msg) using the ID-swap technique.

        reminder_msg takes the original message's ID so that add_messages replaces it
        in-place (preserving position).  user_msg carries the original content with a
        derived ``{id}__user`` ID and is appended immediately after by add_messages.

        If the original message has no ID a stable UUID is generated so the derived
        ``{id}__user`` ID never collapses to the ambiguous ``None__user`` string.
        """
        stable_id = original.id or str(uuid.uuid4())
        reminder_msg = HumanMessage(
            content=reminder_content,
            id=stable_id,
            additional_kwargs={"hide_from_ui": True, _DYNAMIC_CONTEXT_REMINDER_KEY: True},
        )
        user_msg = HumanMessage(
            content=original.content,
            id=f"{stable_id}__user",
            name=original.name,
            additional_kwargs=original.additional_kwargs,
        )
        return reminder_msg, user_msg

    def _inject(self, state, runtime: Runtime | None = None) -> dict | None:
        messages = list(state.get("messages", []))
        if not messages:
            return None

        current_date = datetime.now().strftime("%Y-%m-%d, %A")
        current_work_mode = self._current_work_mode(runtime)
        last_date = _last_injected_date(messages)
        last_work_mode = _last_injected_work_mode(messages)
        logger.debug(
            "DynamicContextMiddleware._inject: msg_count=%d last_date=%r current_date=%r last_work_mode=%r current_work_mode=%r",
            len(messages),
            last_date,
            current_date,
            last_work_mode,
            current_work_mode,
        )

        if last_date is None:
            # ── First turn: inject full reminder as a separate HumanMessage ─────
            first_idx = next((i for i, m in enumerate(messages) if _is_user_injection_target(m)), None)
            if first_idx is None:
                return None
            full_reminder = self._build_full_reminder(current_work_mode)
            logger.info(
                "DynamicContextMiddleware: injecting full reminder (len=%d, has_memory=%s) into first HumanMessage id=%r",
                len(full_reminder),
                "<memory>" in full_reminder,
                messages[first_idx].id,
            )
            reminder_msg, user_msg = self._make_reminder_and_user_messages(messages[first_idx], full_reminder)
            return {"messages": [reminder_msg, user_msg]}

        if last_date == current_date:
            if current_work_mode is not None and current_work_mode != last_work_mode:
                last_human_idx = next((i for i in reversed(range(len(messages))) if _is_user_injection_target(messages[i])), None)
                if last_human_idx is None:
                    return None

                reminder_msg, user_msg = self._make_reminder_and_user_messages(messages[last_human_idx], self._build_mode_update_reminder(current_work_mode))
                logger.info("DynamicContextMiddleware: work mode changed — injected mode update before current turn")
                return {"messages": [reminder_msg, user_msg]}

            # ── Same day and same mode: nothing to do ───────────────────────────
            return None

        # ── Midnight crossed: inject date-update reminder as a separate HumanMessage ──
        last_human_idx = next((i for i in reversed(range(len(messages))) if _is_user_injection_target(messages[i])), None)
        if last_human_idx is None:
            return None

        reminder_msg, user_msg = self._make_reminder_and_user_messages(messages[last_human_idx], self._build_date_update_reminder(current_work_mode))
        logger.info("DynamicContextMiddleware: midnight crossing detected — injected date update before current turn")
        return {"messages": [reminder_msg, user_msg]}

    @override
    def before_agent(self, state, runtime: Runtime) -> dict | None:
        return self._inject(state, runtime)

    @override
    async def abefore_agent(self, state, runtime: Runtime) -> dict | None:
        return self._inject(state, runtime)
