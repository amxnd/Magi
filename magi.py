from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

from pywinauto import Desktop


MAGI = {
    "MELCHIOR-1": ("Claude", "Claude_pzs8sxrjxfjjc!Claude"),
    "BALTHASAR-2": ("Gemini", "com.google.gemini.windows"),
    "CASPER-3": ("ChatGPT", "OpenAI.Codex_2p2nqsd0c76g0!App"),
}

WINDOW_TIMEOUT = 20
PAUSE_BETWEEN_LAUNCHES = 0.2
_TILED_BOUNDS: dict[int, tuple[int, int, int, int]] = {}


def get_work_area() -> tuple[int, int, int, int]:
    ctypes.windll.user32.SetProcessDPIAware()
    rect = wintypes.RECT()
    if not ctypes.windll.user32.SystemParametersInfoW(
        48, 0, ctypes.byref(rect), 0  # SPI_GETWORKAREA
    ):
        raise ctypes.WinError()
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def get_screen_area() -> tuple[int, int, int, int]:
    ctypes.windll.user32.SetProcessDPIAware()
    user32 = ctypes.windll.user32
    return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def find_window(title: str, minimum_height: int = 0):
    matches = []
    for window in Desktop(backend="win32").windows():
        current_title = window.window_text()
        if title.casefold() in current_title.casefold():
            try:
                rect = window.rectangle()
                if rect.height() < minimum_height:
                    continue
                area = max(0, rect.width()) * max(0, rect.height())
                matches.append((area, window))
            except Exception:
                if minimum_height == 0:
                    matches.append((0, window))
    if not matches:
        return None
    return max(matches, key=lambda item: item[0])[1]


def wait_for_window(title: str, minimum_height: int = 0):
    give_up_at = time.monotonic() + WINDOW_TIMEOUT
    while time.monotonic() < give_up_at:
        window = find_window(title, minimum_height)
        if window is not None:
            return window
        time.sleep(0.25)
    return None


def get_invisible_border(window) -> tuple[int, int, int, int]:
    outer = window.rectangle()
    visible = wintypes.RECT()
    result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(window.handle),
        9,  # DWMWA_EXTENDED_FRAME_BOUNDS
        ctypes.byref(visible),
        ctypes.sizeof(visible),
    )
    if result != 0:
        return 0, 0, 0, 0
    return (
        visible.left - outer.left,
        visible.top - outer.top,
        outer.right - visible.right,
        outer.bottom - visible.bottom,
    )


def place_window(window, x: int, y: int, width: int, height: int) -> None:
    window.restore()
    left, top, right, bottom = get_invisible_border(window)
    window.move_window(
        x - left,
        y - top,
        width + left + right,
        height + top + bottom,
    )
    _TILED_BOUNDS[window.handle] = (x, y, width, height)


def raise_window_without_focus(hwnd: int) -> None:
    """Show an AI window above the fullscreen MAGI canvas without stealing focus."""
    user32 = ctypes.windll.user32
    user32.SetWindowPos.argtypes = (
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint,
    )
    user32.SetWindowPos.restype = wintypes.BOOL
    flags = 0x0001 | 0x0002 | 0x0010 | 0x0040  # NOSIZE | NOMOVE | NOACTIVATE | SHOWWINDOW
    if not user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(0), 0, 0, 0, 0, flags):
        raise ctypes.WinError()


def launch_and_tile_apps(
    reserve_magi_half: bool = True,
    fullscreen_layout: bool = False,
) -> dict[str, int]:
    area_x, area_y, area_width, area_height = (
        get_screen_area() if fullscreen_layout else get_work_area()
    )
    gemini_minimum_height = int(area_height * 0.4)

    for name, (title, app_id) in MAGI.items():
        minimum_height = gemini_minimum_height if name == "BALTHASAR-2" else 0
        if find_window(title, minimum_height) is not None:
            print(f"Reusing open {name} window.")
            continue
        print(f"Opening {name}...")
        # Launch the registered app entry point. Starting Gemini.exe directly
        # can open its launcher/bootstrap window beside the real app window.
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])
        time.sleep(PAUSE_BETWEEN_LAUNCHES)

    # The reference layout puts Claude across the top-left, with Gemini and
    # ChatGPT side by side below it. The fullscreen MAGI canvas shows through
    # as a black background if any AI window is unavailable.
    ai_area_width = area_width // 2 if reserve_magi_half else area_width
    if reserve_magi_half:
        top_height = round(area_height * 0.37)
        lower_y = area_y + top_height
        lower_height = area_height - top_height
        lower_left_width = ai_area_width // 2
        target_bounds = {
            "MELCHIOR-1": (area_x, area_y, ai_area_width, top_height),
            "BALTHASAR-2": (area_x, lower_y, lower_left_width, lower_height),
            "CASPER-3": (
                area_x + lower_left_width,
                lower_y,
                ai_area_width - lower_left_width,
                lower_height,
            ),
        }
    else:
        column_width = ai_area_width // len(MAGI)
        target_bounds = {
            name: (area_x + index * column_width, area_y, column_width, area_height)
            for index, name in enumerate(MAGI)
        }
    windows = {}

    for name, (title, _app_id) in MAGI.items():
        minimum_height = gemini_minimum_height if name == "BALTHASAR-2" else 0
        window = wait_for_window(title, minimum_height)
        if window is None:
            print(f"Could not find a visible {title} window; it may still be starting.")
            continue

        bounds = target_bounds[name]
        place_window(window, *bounds)
        windows[name] = window.handle
        print(f"{name} placed in its reference-layout region.")

    # Some packaged apps finish their first-run UI after their window title
    # appears and reapply a maximized placement. Tile a second time once all
    # three windows have had a moment to finish opening.
    time.sleep(0.8)
    for name, (_title, _app_id) in MAGI.items():
        hwnd = windows.get(name)
        if hwnd is None:
            continue
        place_window(
            Desktop(backend="win32").window(handle=hwnd),
            *target_bounds[name],
        )
        if fullscreen_layout:
            raise_window_without_focus(hwnd)

    return windows


def get_uia_window(hwnd: int):
    return Desktop(backend="uia").window(handle=hwnd)


def activate_window(hwnd: int, timeout: float = 4.0) -> None:
    """Bring the target app to the foreground without injecting mouse input."""
    user32 = ctypes.windll.user32
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    user32.ShowWindow(wintypes.HWND(hwnd), 9)  # SW_RESTORE
    user32.SetForegroundWindow(wintypes.HWND(hwnd))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        foreground_handle = user32.GetForegroundWindow()
        foreground = getattr(foreground_handle, "value", foreground_handle) or 0
        root_handle = user32.GetAncestor(wintypes.HWND(foreground), 2) if foreground else 0
        root = getattr(root_handle, "value", root_handle) or 0  # GA_ROOT
        if foreground == hwnd or root == hwnd:
            bounds = _TILED_BOUNDS.get(hwnd)
            if bounds is not None:
                place_window(Desktop(backend="win32").window(handle=hwnd), *bounds)
            return
        time.sleep(0.05)
    raise RuntimeError("Windows did not give the target app keyboard focus.")


def inspect_ui(windows: dict[str, int]) -> None:
    """Print actionable UIA metadata without dumping chat history text."""
    for name, hwnd in windows.items():
        print(f"\n=== {name} ===")
        for control in get_uia_window(hwnd).descendants():
            try:
                info = control.element_info
                control_type = info.control_type
                if control_type not in {
                    "Button", "Hyperlink", "MenuItem", "Custom", "Edit", "Document"
                }:
                    continue
                metadata = _control_metadata(control)
                label = " | ".join(metadata)
                if control_type in {"Edit", "Document"} or control_type in {
                    "Button", "Hyperlink", "MenuItem"
                } or any(word in label.casefold() for word in ("new", "chat", "menu", "navigation")):
                    try:
                        rect = control.rectangle()
                        bounds = f"({rect.left},{rect.top},{rect.right},{rect.bottom})"
                    except Exception:
                        bounds = "(?)"
                    print(f"{control_type} bounds={bounds}: {label}")
            except Exception:
                continue


def accessible_name(control) -> str:
    try:
        return (control.element_info.name or control.window_text() or "").strip()
    except Exception:
        return ""


def _control_metadata(control) -> list[str]:
    """Return UIA labels that may describe an icon-only control."""
    try:
        info = control.element_info
    except Exception:
        return []
    metadata = []
    for attribute in ("name", "automation_id", "help_text", "access_key", "class_name"):
        try:
            value = getattr(info, attribute, "")
            if value:
                value = " ".join(str(value).split())
                if value and value not in metadata:
                    metadata.append(value)
        except Exception:
            continue
    return metadata


def _matches_action(control, phrases: tuple[str, ...]) -> bool:
    metadata = _control_metadata(control)
    words = " ".join(" ".join(metadata).casefold().split())
    compact = "".join(character for character in words if character.isalnum())
    return any(
        phrase in words or "".join(character for character in phrase if character.isalnum()) in compact
        for phrase in phrases
    )


def _ranked_action_controls(window, phrases: tuple[str, ...]):
    action_types = {"Button", "Hyperlink", "MenuItem", "Custom", "Text"}
    window_rect = window.rectangle()
    controls = []
    for control in window.descendants():
        try:
            if control.element_info.control_type not in action_types:
                continue
            if not _matches_action(control, phrases):
                continue
            if not control.is_visible() or not control.is_enabled():
                continue
            rect = control.rectangle()
            if rect.width() <= 0 or rect.height() <= 0:
                continue
            metadata = _control_metadata(control)
            label = " ".join(metadata).casefold()
            automation_id = "".join(
                character for character in str(getattr(control.element_info, "automation_id", "")).casefold()
                if character.isalnum()
            )
            in_left_header = (
                rect.left < window_rect.left + window_rect.width() * 0.45
                and rect.top < window_rect.top + window_rect.height() * 0.35
            )
            score = 100 if in_left_header else 0
            if any(phrase in label for phrase in phrases):
                score += 20
            if any("".join(ch for ch in phrase if ch.isalnum()) in automation_id for phrase in phrases):
                score += 30
            score -= max(0, rect.top - window_rect.top) / max(window_rect.height(), 1)
            score -= max(0, rect.left - window_rect.left) / max(window_rect.width(), 1)
            key = (
                control.element_info.control_type,
                tuple(metadata),
                rect.left,
                rect.top,
                rect.right,
                rect.bottom,
            )
            if not any(existing[1] == key for existing in controls):
                controls.append((score, key, control))
        except Exception:
            continue

    return sorted(controls, key=lambda item: item[0], reverse=True)


def _invoke_uia(control) -> bool:
    try:
        control.iface_invoke.Invoke()
        return True
    except Exception:
        try:
            control.invoke()
            return True
        except Exception:
            return False


def _invoke_best_action(window, phrases: tuple[str, ...]) -> bool:
    for _score, _key, control in _ranked_action_controls(window, phrases):
        if _invoke_uia(control):
            return True
    return False


def start_fresh_chat(window, agent: str | None = None) -> bool:
    """Prepare the agent's new-chat view without injecting mouse input."""
    if agent == "BALTHASAR-2":
        # Gemini opens directly to a blank chat on its default screen.
        return True

    if agent == "CASPER-3":
        # The ChatGPT desktop app documents Ctrl+Shift+O as New chat.
        from pywinauto.keyboard import send_keys

        send_keys("^+o")
        time.sleep(0.6)
        return True

    new_chat_phrases = (
        "new chat", "new conversation", "start new chat", "create new chat",
        "start a new conversation",
    )
    if _invoke_best_action(window, new_chat_phrases):
        time.sleep(0.5)
        return True

    return False


def find_prompt_field(window):
    candidates = []
    keywords = ("message", "prompt", "ask", "reply", "question")
    for control in window.descendants():
        try:
            info = control.element_info
            if info.control_type not in {"Edit", "Document", "Pane", "Group", "Custom", "Text"}:
                continue
            if not control.is_visible() or not control.is_enabled():
                continue

            name = accessible_name(control).casefold()
            has_prompt_name = any(word in name for word in keywords)
            if info.control_type != "Edit" and not has_prompt_name:
                # Claude exposes its whole webview as a root Document.
                continue
            type_priority = {"Edit": 50, "Document": 40, "Pane": 30, "Group": 20, "Custom": 10, "Text": 5}
            score = type_priority[info.control_type]
            if has_prompt_name:
                score += 10
            if "search" in name:
                score -= 10
            candidates.append((score, control, name))
        except Exception:
            continue

    if not candidates:
        return None

    window_rect = window.rectangle()
    ranked = []
    seen = set()
    for score, control, name in candidates:
        try:
            rect = control.rectangle()
            key = (name, rect.left, rect.top, rect.right, rect.bottom)
            if key in seen:
                continue
            seen.add(key)
            # Chat composers sit at the bottom of these apps; prefer them over
            # equally labelled search or navigation fields.
            lower_page = (rect.bottom - window_rect.top) / max(window_rect.height(), 1)
            width_ratio = rect.width() / max(window_rect.width(), 1)
            ranked.append((score + lower_page * 8 + width_ratio * 4, rect.bottom, rect.width(), control, name))
        except Exception:
            ranked.append((score, 0, 0, control, name))
    ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return ranked[0][3]


def click_claude_composer(hwnd: int) -> None:
    """Compatibility shim retained for older callers; never injects a click."""
    window = Desktop(backend="uia").window(handle=hwnd)
    window.set_focus()


def accessible_window_text(window) -> str:
    pieces = []
    try:
        pieces.append(window.window_text())
    except Exception:
        pass
    # WebView/Electron apps often expose the page as a single Document node.
    # TextPattern can still return its text even when descendants are hidden.
    try:
        pieces.append(window.iface_text.DocumentRange.GetText(-1))
    except Exception:
        pass
    for control in window.descendants():
        try:
            name = control.element_info.name
            text = control.window_text()
            if name:
                pieces.append(name)
            if text:
                pieces.append(text)
            try:
                document_text = control.iface_text.DocumentRange.GetText(-1)
                if document_text:
                    pieces.append(document_text)
            except Exception:
                pass
        except Exception:
            continue
    # Keep a useful limit for UIA providers that accidentally return a very
    # large page tree; the newest answer is normally at the end of the text.
    return "\n".join(piece for piece in pieces if piece)[-100000:]


def claude_limit_visible(window) -> bool:
    text = accessible_window_text(window)
    limit_phrases = (
        "usage limit",
        "limit reached",
        "you've reached your",
        "you’ve reached your",
        "you have reached your",
        "out of messages",
        "out of credits",
        "no credits remaining",
        "usage resets",
        "out of free messages",
        "no free messages",
        "free messages left",
        "free message limit",
        "free messages are used",
        "you have no messages left",
        "no messages remaining",
    )
    text = text.casefold()
    return any(phrase in text for phrase in limit_phrases)


def submit_prompt(
    windows: dict[str, int], prompt: str, reuse_chat: bool
) -> dict[str, str]:
    try:
        import pyperclip
        from pywinauto.keyboard import send_keys
    except ImportError as error:
        raise RuntimeError(
            "Prompt submission needs the packages in requirements.txt. "
            "Install them with `py -m pip install -r requirements.txt`."
        ) from error

    pyperclip.copy(prompt)
    statuses = {}
    for name, hwnd in windows.items():
        try:
            window = get_uia_window(hwnd)
            window.wait("visible enabled", timeout=15)
            window.set_focus()
            activate_window(hwnd)

            if name == "MELCHIOR-1":
                if claude_limit_visible(window):
                    statuses[name] = "unavailable: Claude usage limit detected"
                    print(f"{name}: {statuses[name]}")
                    continue
                if not reuse_chat:
                    os.startfile("claude://claude.ai/new")
                    time.sleep(0.8)
                    native_window = find_window("Claude")
                    if native_window is not None:
                        hwnd = native_window.handle
                        window = get_uia_window(hwnd)
                    # The URI activation itself focuses the new Claude chat.
                    # Do not reset focus to the WebView root; Claude exposes
                    # no composer child in UI Automation on some builds.
                    activate_window(hwnd)
            elif not reuse_chat and not start_fresh_chat(window, name):
                raise RuntimeError(
                    "no accessible New chat action was found; run `py magi.py --inspect-ui`"
                )

            prompt_field = find_prompt_field(window)
            pyperclip.copy(prompt)
            activate_window(hwnd)
            if prompt_field is None:
                # Some app WebViews hide the editor from UI Automation. Keep
                # the focus established by the new-chat action and try the
                # keyboard paste; the post-send text check verifies delivery.
                pass
            else:
                prompt_field.set_focus()
            time.sleep(0.2)
            send_keys("^v")
            time.sleep(0.2)
            send_keys("{ENTER}")
            time.sleep(1.5)

            # Do not claim success if the app did not expose the pasted
            # prompt. This catches lost focus and the common silent no-op.
            submitted_text = accessible_window_text(window)
            marker = prompt[:80].casefold()
            if marker and marker not in submitted_text.casefold():
                raise RuntimeError(
                    "the prompt was not visible in the chat after Enter; "
                    "the composer may not have received keyboard focus"
                )

            if name == "MELCHIOR-1" and claude_limit_visible(window):
                statuses[name] = "unavailable: Claude usage limit detected"
            else:
                statuses[name] = "prompt submitted; response not checked"
        except Exception as error:
            statuses[name] = f"unavailable: {error}"
        print(f"{name}: {statuses[name]}")
    return statuses


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Open and tile the installed Claude, Gemini, and ChatGPT apps."
    )
    parser.add_argument("prompt", nargs="?", help="Prompt to submit to all three apps.")
    parser.add_argument(
        "--inspect-ui",
        action="store_true",
        help="Print UI Automation controls instead of submitting a prompt.",
    )
    parser.add_argument(
        "--reuse-chat",
        action="store_true",
        help="Submit into the current chat instead of starting a new one.",
    )
    return parser.parse_args()


def main() -> int:
    if sys.platform != "win32":
        print("This launcher supports Windows only.", file=sys.stderr)
        return 2

    args = parse_args()
    if args.inspect_ui and args.prompt:
        print("Use --inspect-ui without a prompt.", file=sys.stderr)
        return 2

    try:
        windows = launch_and_tile_apps(reserve_magi_half=False)
        if args.inspect_ui:
            inspect_ui(windows)
        elif args.prompt:
            statuses = submit_prompt(windows, args.prompt, args.reuse_chat)
            for name in MAGI:
                if name not in windows:
                    statuses[name] = "unavailable: app window not found"
                    print(f"{name}: {statuses[name]}")
            if not any(status.startswith("prompt submitted") for status in statuses.values()):
                return 1
    except (OSError, RuntimeError) as error:
        print(f"MAGI: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
