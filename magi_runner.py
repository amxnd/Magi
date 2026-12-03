"""Desktop-app orchestration for MAGI. Uses the signed-in apps, not APIs."""

from __future__ import annotations

import os
import re
import time
import uuid
from contextlib import redirect_stderr, redirect_stdout
from typing import Callable

import pyperclip
from pywinauto import Desktop
from pywinauto.keyboard import send_keys

from magi import (
    MAGI,
    activate_window,
    accessible_name,
    accessible_window_text,
    claude_limit_visible,
    find_prompt_field,
    get_uia_window,
    launch_and_tile_apps,
    start_fresh_chat,
)
from magi_logic import (
    AGENTS,
    AgentResult,
    ChatLimitError,
    Decision,
    build_agent_prompt,
    decide,
    parse_agent_response,
)


RESPONSE_TIMEOUT_SECONDS = 240
POLL_INTERVAL_SECONDS = 2


def _emit(callback: Callable | None, event: str, **data) -> None:
    if callback:
        callback({"event": event, **data})


def _invoke(control) -> None:
    try:
        control.iface_invoke.Invoke()
    except Exception:
        control.invoke()


def _uia_labels(control) -> list[str]:
    labels = [accessible_name(control)]
    try:
        info = control.element_info
    except Exception:
        return [label for label in labels if label]
    for attribute in ("automation_id", "help_text", "access_key"):
        try:
            value = getattr(info, attribute, "")
            if value:
                labels.append(str(value))
        except Exception:
            continue
    return [" ".join(label.split()).casefold() for label in labels if label]


def _uia_matches(control, phrases: tuple[str, ...]) -> bool:
    labels = _uia_labels(control)
    for label in labels:
        compact_label = re.sub(r"[^a-z0-9]+", "", label)
        for phrase in phrases:
            normalized_phrase = " ".join(phrase.casefold().split())
            compact_phrase = re.sub(r"[^a-z0-9]+", "", normalized_phrase)
            if label == normalized_phrase or label.startswith(normalized_phrase + " "):
                return True
            if compact_phrase and compact_phrase in compact_label:
                return True
    return False


def _is_delete_action(control) -> bool:
    exact_names = {
        "delete", "delete chat", "delete conversation",
        "remove chat", "remove conversation",
    }
    exact_ids = {
        "deletebutton", "deletechat", "deletechatbutton",
        "deleteconversation", "deleteconversationbutton",
    }
    for label in _uia_labels(control):
        normalized = " ".join(label.split())
        compact = re.sub(r"[^a-z0-9]+", "", normalized)
        if normalized in exact_names or compact in exact_ids:
            return True
    return False


def _control_rect(control):
    try:
        rect = control.rectangle()
        if rect.width() <= 0 or rect.height() <= 0:
            return None
        return rect
    except Exception:
        return None


def _unique_controls(controls):
    unique = {}
    for control in controls:
        rect = _control_rect(control)
        if rect is None:
            continue
        unique.setdefault((rect.left, rect.top, rect.right, rect.bottom), control)
    return list(unique.values())


def _find_current_prompt_field(window, agent: str):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        field = find_prompt_field(window)
        if field is not None:
            return field
        time.sleep(0.4)
    # Some packaged WebViews expose only their root document. Preserve the
    # focus from the new-chat action and let the post-send marker check decide
    # whether the keyboard paste reached the composer.
    return None


def _submit_to_app(
    agent: str,
    hwnd: int,
    text: str,
    reuse_chat: bool = False,
    created_chats: dict[str, int] | None = None,
) -> int:
    window = get_uia_window(hwnd)
    window.wait("visible enabled", timeout=15)
    window.set_focus()
    activate_window(hwnd)

    if agent == "MELCHIOR-1":
        if claude_limit_visible(window):
            raise ChatLimitError("Claude usage limit detected; Melchior could not run.")
        if not reuse_chat:
            os.startfile("claude://claude.ai/new")
            time.sleep(2.0)
            # The registered URI may reuse the current window or create a new
            # one. Keep the largest visible Claude window if that happened.
            from magi import find_window

            candidate = find_window("Claude")
            if candidate is not None:
                hwnd = candidate.handle
            window = get_uia_window(hwnd)
            window.wait("visible enabled", timeout=15)
            # Preserve the deep link's composer focus. Activating the root
            # UIA window with set_focus() was stealing focus from Claude's
            # non-accessible WebView editor.
            activate_window(hwnd)
    elif not reuse_chat:
        if not start_fresh_chat(window, agent):
            raise RuntimeError(
                "No accessible New chat action was found; run `py magi.py --inspect-ui`."
            )
        # Gemini's default screen is already a blank new chat; do not navigate.

    prompt_field = _find_current_prompt_field(window, agent)
    pyperclip.copy(text)
    activate_window(hwnd)
    if prompt_field is not None:
        prompt_field.set_focus()
    time.sleep(0.5)
    send_keys("^v")
    time.sleep(0.7)
    send_keys("{ENTER}")

    # Verify that the unique run marker made it into the conversation. An
    # Enter key that only inserted text or went to the wrong window is an error.
    marker = next(
        (line.casefold() for line in text.splitlines() if line.startswith("<<<MAGI-") and line.endswith("-BEGIN>>>")),
        "",
    )
    until = time.monotonic() + 12
    while time.monotonic() < until:
        if agent == "MELCHIOR-1" and claude_limit_visible(window):
            raise ChatLimitError("Claude usage limit detected; Melchior could not run.")
        if marker in accessible_window_text(window).casefold():
            if created_chats is not None and not reuse_chat:
                created_chats[agent] = hwnd
            return hwnd
        time.sleep(0.5)
    raise RuntimeError("Prompt was not visible in the chat after Enter.")


def _poll_result(agent: str, hwnd: int, run_id: str) -> AgentResult:
    window = get_uia_window(hwnd)
    deadline = time.monotonic() + RESPONSE_TIMEOUT_SECONDS
    begin = f"<<<MAGI-{run_id}-BEGIN>>>".casefold()
    end = f"<<<MAGI-{run_id}-END>>>".casefold()
    last_text = ""
    unmarked_signature = None
    stable_unmarked_polls = 0

    while time.monotonic() < deadline:
        last_text = accessible_window_text(window)
        if agent == "MELCHIOR-1" and claude_limit_visible(window):
            raise ChatLimitError("Claude usage limit appeared while generating.")
        lower = last_text.casefold()
        try:
            candidate = parse_agent_response(agent, last_text, run_id)
        except ValueError:
            candidate = None

        if candidate is not None:
            headers = list(re.finditer(r"(?im)^\s*QUESTION_TYPE\s*:", lower))
            header_at = headers[-1].start() if headers else -1
            first_begin = lower.find(begin)
            newest_begin = lower.rfind(begin, 0, header_at) if header_at >= 0 else -1
            has_answer_markers = (
                newest_begin > first_begin
                and lower.find(end, header_at) >= 0
            )
            if has_answer_markers:
                return candidate

            # Recover a structured answer when a model omits its wrapper
            # markers. Wait for several identical polls so streamed text is
            # not mistaken for a completed answer.
            signature = (
                candidate.question_type,
                candidate.vote,
                candidate.conditions,
                candidate.answer,
            )
            if signature == unmarked_signature:
                stable_unmarked_polls += 1
            else:
                unmarked_signature = signature
                stable_unmarked_polls = 0
            if stable_unmarked_polls >= 3:
                return candidate
        else:
            unmarked_signature = None
            stable_unmarked_polls = 0
        time.sleep(POLL_INTERVAL_SECONDS)

    raise TimeoutError(
        "No complete, parseable MAGI result appeared before timeout."
    )


def _delete_run_chat(agent: str, hwnd: int, run_id: str) -> str:
    """Delete only the current run's chat through its UI Automation menus."""
    try:
        window = get_uia_window(hwnd)
        window.set_focus()
        window_rect = window.rectangle()
        menu_phrases = (
            "more options", "more actions", "chat options", "conversation options",
            "chat menu", "conversation menu", "more",
        )
        action_types = {"Button", "MenuItem", "Hyperlink", "Custom"}

        def collect(phrases, control_types, region=None):
            found = []
            for control in window.descendants():
                try:
                    if control.element_info.control_type not in control_types:
                        continue
                    if not control.is_visible() or not control.is_enabled():
                        continue
                    if not _uia_matches(control, phrases):
                        continue
                    bounds = _control_rect(control)
                    if bounds is None or (region is not None and not region(bounds)):
                        continue
                    found.append(control)
                except Exception:
                    continue
            return _unique_controls(found)

        def header_right(bounds):
            return (
                bounds.top < window_rect.top + window_rect.height() * 0.32
                and bounds.left > window_rect.left + window_rect.width() * 0.52
            )

        def selected_chat_row():
            rows = []
            for control in window.descendants():
                try:
                    if control.element_info.control_type not in {"ListItem", "TreeItem", "DataItem"}:
                        continue
                    if not control.is_visible() or not control.is_enabled():
                        continue
                    try:
                        selected = control.is_selected()
                    except Exception:
                        selected = bool(getattr(control.element_info, "is_selected", False))
                    if selected:
                        rows.append(control)
                except Exception:
                    continue
            rows = _unique_controls(rows)
            return rows[0] if len(rows) == 1 else None

        def selected_row_menu(row):
            row_rect = _control_rect(row)
            if row_rect is None:
                return None

            def inside_row(bounds):
                return (
                    bounds.top >= row_rect.top - 3
                    and bounds.bottom <= row_rect.bottom + 3
                    and bounds.left >= row_rect.left + row_rect.width() * 0.5
                )

            controls = collect(menu_phrases, action_types, inside_row)
            return controls[0] if len(controls) == 1 else None

        menu_buttons = collect(menu_phrases, action_types, header_right)
        menu_button = menu_buttons[0] if len(menu_buttons) == 1 else None
        selected_row = selected_chat_row()
        if menu_button is None:
            menu_button = selected_row_menu(selected_row) if selected_row else None

        if menu_button is None:
            # ChatGPT, Gemini, and Claude can expose deletion from the selected
            # history row instead of the active-chat header. Reveal that pane
            # through the accessible top-left navigation action, then retry.
            nav_phrases = (
                "main menu", "navigation menu", "open menu", "menu",
                "toggle sidebar", "open sidebar", "show sidebar", "open navigation",
            )
            def upper_left(bounds):
                return (
                    bounds.left < window_rect.left + window_rect.width() * 0.45
                    and bounds.top < window_rect.top + window_rect.height() * 0.3
                )
            nav_buttons = collect(nav_phrases, {"Button", "MenuItem", "Custom"}, upper_left)
            if nav_buttons:
                # Prefer the control with the most specific navigation label.
                nav_buttons.sort(
                    key=lambda control: max(
                        (len(label) for label in _uia_labels(control)), default=0
                    ),
                    reverse=True,
                )
                if len(nav_buttons) == 1 or max(
                    (len(label) for label in _uia_labels(nav_buttons[0])), default=0
                ) > max((len(label) for label in _uia_labels(nav_buttons[1])), default=0):
                    _invoke(nav_buttons[0])
                    time.sleep(0.3)
                    selected_row = selected_chat_row()
                    menu_button = selected_row_menu(selected_row) if selected_row else None

        if menu_button is not None:
            _invoke(menu_button)
            time.sleep(0.35)
        elif selected_row is not None:
            # On apps that show row actions only on hover, use the row's
            # keyboard context menu instead of injecting a mouse click.
            selected_row.set_focus()
            send_keys("+{F10}")
            time.sleep(0.35)
        else:
            return f"kept: {agent} did not expose the current chat's options menu"

        delete_phrases = ("delete chat", "delete conversation", "delete")
        delete_items = [
            control for control in collect(delete_phrases, action_types)
            if _is_delete_action(control)
        ]
        if len(delete_items) != 1:
            return f"kept: {agent} did not expose one current-chat Delete action"

        _invoke(delete_items[0])
        confirmed = False
        confirmation_deadline = time.monotonic() + 1.5
        while time.monotonic() < confirmation_deadline:
            confirmations = [
                control for control in collect(delete_phrases, {"Button"})
                if _is_delete_action(control)
            ]
            if len(confirmations) == 1:
                _invoke(confirmations[0])
                confirmed = True
                break
            if len(confirmations) > 1:
                break
            time.sleep(0.2)

        marker = f"<<<MAGI-{run_id}-BEGIN>>>".casefold()
        deadline = time.monotonic() + 2.5
        while marker in accessible_window_text(window).casefold() and time.monotonic() < deadline:
            time.sleep(0.25)
        if marker not in accessible_window_text(window).casefold():
            return "deleted"
        if confirmed:
            return "delete confirmed; app still exposes the old chat text"
        return "delete requested; unable to verify the chat disappeared"
    except Exception as error:
        return f"kept: {error}"


def run_question(
    question: str,
    callback: Callable | None = None,
    reuse_chat: bool = False,
) -> Decision:
    """Run one independent, role-based MAGI vote in each installed app."""
    run_id = uuid.uuid4().hex[:10].upper()
    _emit(callback, "system", status="running", run_id=run_id)
    try:
        # The GUI is started with pythonw.exe, where stdout/stderr may be
        # absent. The legacy launcher prints progress, so silence those lines
        # in this GUI path rather than letting a print interrupt the run.
        with open(os.devnull, "w", encoding="utf-8") as sink:
            with redirect_stdout(sink), redirect_stderr(sink):
                windows = launch_and_tile_apps(fullscreen_layout=True)
    except Exception as error:
        results = {
            agent: AgentResult(agent=agent, error=f"Could not launch apps: {error}")
            for agent in AGENTS
        }
        decision = decide(results)
        _emit(callback, "decision", decision=decision)
        return decision

    handles: dict[str, int] = {}
    created_chats: dict[str, int] = {}
    results: dict[str, AgentResult] = {}

    # Submit every agent's independent prompt first so generation overlaps.
    for agent in AGENTS:
        _emit(callback, "agent", agent=agent, status="sending")
        hwnd = windows.get(agent)
        if hwnd is None:
            results[agent] = AgentResult(agent=agent, error="App window was not found.")
            _emit(callback, "agent", agent=agent, status="error", detail=results[agent].error)
            continue
        try:
            prompt = build_agent_prompt(question, agent, run_id)
            handles[agent] = _submit_to_app(
                agent, hwnd, prompt, reuse_chat, created_chats
            )
            _emit(callback, "agent", agent=agent, status="submitted")
        except ChatLimitError as error:
            results[agent] = AgentResult(
                agent=agent, error=str(error), error_kind="chat_limit"
            )
            _emit(callback, "agent", agent=agent, status="error", detail=str(error))
        except Exception as error:
            results[agent] = AgentResult(agent=agent, error=str(error))
            _emit(callback, "agent", agent=agent, status="error", detail=str(error))

    for agent, hwnd in handles.items():
        if agent in results:
            continue
        _emit(callback, "agent", agent=agent, status="evaluating")
        try:
            result = _poll_result(agent, hwnd, run_id)
            results[agent] = result
            _emit(callback, "agent", agent=agent, status="complete", result=result)
        except ChatLimitError as error:
            results[agent] = AgentResult(
                agent=agent, error=str(error), error_kind="chat_limit"
            )
            _emit(callback, "agent", agent=agent, status="error", detail=str(error))
        except Exception as error:
            results[agent] = AgentResult(agent=agent, error=str(error))
            _emit(callback, "agent", agent=agent, status="error", detail=str(error))

    # The prior user instruction requested deleting only chats created by this
    # run. Every non-reused chat was opened fresh above; UIA deletion is only
    # invoked when the active chat's header menu and delete action are unique.
    if not reuse_chat:
        for agent, hwnd in created_chats.items():
            cleanup = _delete_run_chat(agent, hwnd, run_id)
            _emit(callback, "cleanup", agent=agent, detail=cleanup)

    decision = decide(results)
    _emit(callback, "decision", decision=decision)
    return decision
