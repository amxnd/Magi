"""Desktop-app orchestration for MAGI. Uses the signed-in apps, not APIs."""

from __future__ import annotations

import os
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
from magi_logic import AGENTS, AgentResult, Decision, build_agent_prompt, decide, parse_agent_response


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


def _find_current_prompt_field(window, agent: str):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        field = find_prompt_field(window)
        if field is not None:
            return field
        time.sleep(0.4)
    if agent == "MELCHIOR-1":
        # The Claude WebView has been observed exposing only its root document.
        # Opening claude://claude.ai/new usually focuses the composer; the
        # post-send text check below prevents this fallback being reported as
        # successful when focus was lost.
        return None
    raise RuntimeError("No accessible chat composer was found.")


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
            raise RuntimeError("Claude usage limit detected; Melchior could not run.")
        if not reuse_chat:
            os.startfile("claude://claude.ai/new")
            time.sleep(2.0)
            # The registered URI may reuse the current window or create a new
            # one. Keep the largest visible Claude window if that happened.
            from magi import find_window

            candidate = find_window("Claude")
            if candidate is not None:
                hwnd = candidate.handle
            if created_chats is not None:
                created_chats[agent] = hwnd
            window = get_uia_window(hwnd)
            window.wait("visible enabled", timeout=15)
            # Preserve the deep link's composer focus. Activating the root
            # UIA window with set_focus() was stealing focus from Claude's
            # non-accessible WebView editor.
            activate_window(hwnd)
    elif not reuse_chat:
        if not start_fresh_chat(window):
            raise RuntimeError("Could not uniquely identify the New Chat control.")
        if created_chats is not None:
            created_chats[agent] = hwnd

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
        if marker in accessible_window_text(window).casefold():
            return hwnd
        time.sleep(0.5)
    raise RuntimeError("Prompt was not visible in the chat after Enter.")


def _poll_result(agent: str, hwnd: int, run_id: str) -> AgentResult:
    window = get_uia_window(hwnd)
    deadline = time.monotonic() + RESPONSE_TIMEOUT_SECONDS
    begin = f"<<<MAGI-{run_id}-BEGIN>>>".casefold()
    end = f"<<<MAGI-{run_id}-END>>>".casefold()
    last_text = ""

    while time.monotonic() < deadline:
        last_text = accessible_window_text(window)
        if agent == "MELCHIOR-1" and claude_limit_visible(window):
            raise RuntimeError("Claude usage limit appeared while generating.")
        lower = last_text.casefold()
        if begin in lower and end in lower:
            try:
                return parse_agent_response(agent, last_text, run_id)
            except ValueError:
                # The submitted user prompt includes a blank result template
                # with the same markers. Ignore that copy until the assistant
                # has emitted a parseable result block.
                newest_begin = lower.rfind(begin)
                first_begin = lower.find(begin)
                newest_end = lower.find(end, newest_begin + len(begin))
                is_second_block = newest_begin > first_begin
                if is_second_block and newest_end >= 0:
                    raise
        time.sleep(POLL_INTERVAL_SECONDS)

    if begin in last_text.casefold():
        raise TimeoutError("The response started but did not finish before timeout.")
    raise TimeoutError("No response marker appeared before timeout.")


def _delete_run_chat(agent: str, hwnd: int) -> str:
    """Best-effort deletion, guarded by a unique current-chat menu control."""
    try:
        window = get_uia_window(hwnd)
        window.set_focus()
        rect = window.rectangle()
        options = []
        for control in window.descendants(control_type="Button"):
            label = accessible_name(control).casefold().strip()
            if label not in {"more options", "chat options", "conversation options"}:
                continue
            try:
                bounds = control.rectangle()
                in_header_right = (
                    bounds.top < rect.top + rect.height() * 0.24
                    and bounds.left > rect.left + rect.width() * 0.65
                )
                if in_header_right:
                    options.append(control)
            except Exception:
                continue
        if len(options) != 1:
            return "kept: current-chat delete menu was not uniquely exposed"

        _invoke(options[0])
        time.sleep(0.35)
        delete_items = []
        for control in window.descendants():
            label = accessible_name(control).casefold().strip()
            if label in {"delete", "delete chat", "delete conversation"}:
                delete_items.append(control)
        if len(delete_items) != 1:
            return "kept: delete action was not uniquely exposed"

        _invoke(delete_items[0])
        time.sleep(0.4)
        confirmations = []
        for control in window.descendants(control_type="Button"):
            label = accessible_name(control).casefold().strip()
            if label in {"delete", "delete chat", "delete conversation"}:
                confirmations.append(control)
        if len(confirmations) == 1:
            _invoke(confirmations[0])
            return "deleted"
        # Some apps delete immediately after the menu action; a fresh-chat
        # control or changed title is not treated as proof either way.
        return "delete requested; confirmation could not be verified"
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
                windows = launch_and_tile_apps()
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
        except Exception as error:
            results[agent] = AgentResult(agent=agent, error=str(error))
            _emit(callback, "agent", agent=agent, status="error", detail=str(error))

    # The prior user instruction requested deleting only chats created by this
    # run. Every non-reused chat was opened fresh above; UIA deletion is only
    # invoked when the active chat's header menu and delete action are unique.
    if not reuse_chat:
        for agent, hwnd in created_chats.items():
            cleanup = _delete_run_chat(agent, hwnd)
            _emit(callback, "cleanup", agent=agent, detail=cleanup)

    decision = decide(results)
    _emit(callback, "decision", decision=decision)
    return decision
