# MAGI desktop app

The desktop uses the real Claude, Gemini, and ChatGPT Windows apps over a black left half. Claude fills the top-left region; Gemini and ChatGPT split the lower-left region. The fullscreen MAGI dashboard spans the whole display, with its diagram and command-line panel filling the right half. MAGI is not set to stay on top, so the AI windows can receive focus during automation.

Dash hosts the MAGI UI locally and pywebview displays it fullscreen. After the fullscreen window appears, the AI apps open and tile evenly on the left. Enter a question in the command line on the right and press Enter or select `TRANSMIT`. The Python runner submits the question, reads the responses through Windows UI Automation, and applies the MAGI result priority. It uses no API key. The `ACCESS CODE` field remains for visual fidelity and is ignored.

## Start

Install the dependencies once:

```bat
py -m pip install -r requirements.txt
```

`setuptools` is capped below version 81 because the reference Dash 2.9.3 UI imports `pkg_resources`, which setuptools removed in version 82. The launcher checks installed packages without importing Dash, avoiding its deprecation warning in the startup console.

Then double-click `launch_magi.bat` or run `pyw magi_app.py`. The batch launcher checks package availability without importing Dash, then starts the app detached so its temporary command window closes.
The fullscreen MAGI app uses the Edge WebView2 runtime. Use `Alt+F4` to close it.

## Prompt delivery

The runner creates a fresh chat for each agent: ChatGPT uses its documented New chat shortcut, Gemini uses the blank chat already shown on its default screen, and Claude opens `claude://claude.ai/new`. Agent answers are limited to two short sentences and 60 words. It restores and retiles the app windows after launch, and opens Gemini through its registered Windows app entry so its launcher executable does not create a second window. Prompt entry uses the accessible composer when available or preserves the app's keyboard focus, then verifies the run marker in the conversation. It uses no injected mouse clicks. If chat creation, focus, or prompt delivery cannot be verified, that agent reports an error. A Claude free-message limit is reported for Melchior while Gemini and ChatGPT are still attempted.

Response state priority follows the reference: error, info, no, conditional, yes. A subsystem blocked by a detected chat usage limit is excluded from the vote; at least two available votes are required, and other errors still produce ERROR. Structured answers can be recovered if an agent omits the run markers, after the response remains stable across several reads. Each subsystem’s source response can be opened by clicking its original MAGI panel. After collecting answers, the runner deletes only chats whose unique run marker was confirmed in that app, using the active-chat menu or selected history row's accessible context menu. If the app does not expose an unambiguous delete action, it leaves the chat intact.

This project contains copied interface components under the upstream MIT license; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
