# MAGI desktop app

The desktop window renders the original [TomaszRewak/MAGI](https://github.com/TomaszRewak/MAGI) React components and `assets/style.css` directly. The copied UI files and their MIT notice are in this folder. The MAGI layout and component styling are not reimplemented in Tkinter.

The app uses Dash to host that UI locally and pywebview to show it as a centered desktop window. Enter a question in the reference UI’s `question` field and press Enter. The Python runner opens the signed-in Claude, Gemini, and ChatGPT desktop apps, submits the question, reads their responses through Windows UI Automation, and applies the MAGI result priority. It uses no API key. The reference UI’s `access code` field remains for visual fidelity and is ignored.

## Start

Install the dependencies once:

```bat
py -m pip install -r requirements.txt
```

Then double-click `launch_magi.bat` or run `pyw magi_app.py`.
The centered app window uses the Edge WebView2 runtime.

## Prompt delivery

The runner creates a fresh chat for each agent, focuses the app window and accessible composer, pastes from the clipboard, and sends Enter. For Claude it opens the working `claude://claude.ai/new` link and preserves the new-chat composer focus. It uses no injected mouse clicks. If the app window cannot be focused, the composer cannot be identified, or the run marker is not visible after submission, that agent reports an error instead of silently claiming success.

Response state priority follows the reference: error, info, no, conditional, yes. Each subsystem’s source response can be opened by clicking its original MAGI panel. Chats created by the run are deleted after collection only when the app exposes a unique current-chat delete action; ambiguous controls are left alone.

This project contains copied interface components under the upstream MIT license; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
