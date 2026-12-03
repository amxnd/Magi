from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

from pywinauto import Desktop


MAGI = {
    "MELCHIOR-1": ("Claude", "Claude_pzs8sxrjxfjjc!Claude"),
    "BALTHASAR-2": ("Gemini", "com.google.gemini.windows"),
    "CASPER-3": ("ChatGPT", "OpenAI.Codex_2p2nqsd0c76g0!App"),
}

WINDOW_TIMEOUT = 20
PAUSE_BETWEEN_LAUNCHES = 0.2


def get_work_area() -> tuple[int, int, int, int]:
    ctypes.windll.user32.SetProcessDPIAware()
    rect = wintypes.RECT()
    if not ctypes.windll.user32.SystemParametersInfoW(
        48, 0, ctypes.byref(rect), 0  # SPI_GETWORKAREA
    ):
        raise ctypes.WinError()
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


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


def launch_and_tile_apps() -> dict[str, int]:
    area_x, area_y, area_width, area_height = get_work_area()
    gemini_minimum_height = int(area_height * 0.4)

    for name, (title, app_id) in MAGI.items():
        minimum_height = gemini_minimum_height if name == "BALTHASAR-2" else 0
        if find_window(title, minimum_height) is not None:
            print(f"Reusing open {name} window.")
            continue
        print(f"Opening {name}...")
        if name == "BALTHASAR-2":
            gemini_exe = (
                Path(os.environ.get("LOCALAPPDATA", ""))
                / "Google"
                / "Gemini"
                / "Gemini.exe"
            )
            if gemini_exe.is_file():
                subprocess.Popen([str(gemini_exe)])
            else:
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])
        else:
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])
        time.sleep(PAUSE_BETWEEN_LAUNCHES)

    column_width, extra_pixels = divmod(area_width, len(MAGI))
    windows = {}

    for index, (name, (title, _app_id)) in enumerate(MAGI.items()):
        minimum_height = gemini_minimum_height if name == "BALTHASAR-2" else 0
        window = wait_for_window(title, minimum_height)
        if window is None:
            print(f"Could not find a visible {title} window; it may still be starting.")
            continue

        x = area_x + index * column_width + min(index, extra_pixels)
        width = column_width + (1 if index < extra_pixels else 0)
        place_window(window, x, area_y, width, area_height)
        windows[name] = window.handle
        print(f"{name} placed in column {index + 1}.")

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
            return
        time.sleep(0.05)
    raise RuntimeError("Windows did not give the target app keyboard focus.")


def inspect_ui(windows: dict[str, int]) -> None:
    """Print relevant UI Automation controls without dumping chat history text."""
    for name, hwnd in windows.items():
        print(f"\n=== {name} ===")
        for control in get_uia_window(hwnd).descendants():
            try:
                info = control.element_info
                control_name = (info.name or "").strip()
                control_type = info.control_type
                name_key = control_name.casefold()
                relevant_button = control_type == "Button" and any(
                    word in name_key
                    for word in ("new chat", "new conversation", "more options", "delete")
                )
                if control_type in {"Edit", "Document"} or relevant_button:
                    print(
                        f"{control_type}: name={control_name!r}, "
                        f"automation_id={(info.automation_id or '').strip()!r}"
                    )
            except Exception:
                continue


def accessible_name(control) -> str:
    try:
        return (control.element_info.name or control.window_text() or "").strip()
    except Exception:
        return ""


def start_fresh_chat(window) -> bool:
    new_chat_buttons = []
    for control in window.descendants(control_type="Button"):
        name = accessible_name(control).casefold()
        if name in {"new chat", "new conversation", "start new chat"} or name.startswith(
            ("new chat ", "new conversation ", "start new chat ")
        ):
            new_chat_buttons.append(control)

    if len(new_chat_buttons) == 1:
        # Invoke the UIA control directly.  click_input() injects a mouse
        # click at screen coordinates and can leave some Windows surfaces in
        # a bad state when a window is maximized or moved between monitors.
        button = new_chat_buttons[0]
        try:
            button.iface_invoke.Invoke()
        except Exception:
            button.invoke()
        time.sleep(0.7)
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

    best_score = max(score for score, _control, _name in candidates)
    best = [item for item in candidates if item[0] == best_score]
    if len(best) != 1:
        labels = ", ".join(repr(name) for _score, _control, name in best)
        raise RuntimeError(
            f"Prompt field is ambiguous ({labels}). Run `py magi.py --inspect-ui` "
            "to refine the app-specific selector."
        )
    return best[0][1]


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
        "you have reached your",
        "out of messages",
        "out of credits",
        "no credits remaining",
        "usage resets",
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
            elif not reuse_chat and not start_fresh_chat(window):
                raise RuntimeError("could not find a unique New Chat button")

            prompt_field = find_prompt_field(window)
            if prompt_field is None and name != "MELCHIOR-1":
                raise RuntimeError(
                    "no accessible prompt field; run `py magi.py --inspect-ui`"
                )

            pyperclip.copy(prompt)
            activate_window(hwnd)
            if prompt_field is None:
                # Claude's desktop deep link normally places focus in the new
                # chat composer. Its WebView currently exposes no editable
                # child control, so use that keyboard focus without a mouse.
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
        windows = launch_and_tile_apps()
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
