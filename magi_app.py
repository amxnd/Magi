"""Run the fullscreen MAGI dashboard behind three tiled native AI windows."""

from __future__ import annotations

import os
from pathlib import Path
import threading
from contextlib import redirect_stderr, redirect_stdout

from dash import dcc, no_update
from dash.html import Button, Div, Label, Pre, Span
from dash_extensions.enrich import ALL, MATCH, Dash, Input, Output, State, Trigger, callback
from dash_local_react_components import load_react_component
from werkzeug.serving import WSGIRequestHandler, make_server

from magi_logic import AGENTS, AgentResult, Decision
from magi_runner import run_question


ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)

app = Dash(__name__, assets_folder=str(ROOT / "assets"))
Magi = load_react_component(app, "components", "magi.js")
WiseMan = load_react_component(app, "components", "wise_man.js")
Response = load_react_component(app, "components", "response.js")
Modal = load_react_component(app, "components", "modal.js")
Header = load_react_component(app, "components", "header.js")
Status = load_react_component(app, "components", "status.js")

_lock = threading.RLock()
_runs: dict[int, dict] = {}
_active_run_id = 0
_startup_tile_started = False
_startup_tiles_done = threading.Event()


def _initial_answer() -> dict:
    return {
        "id": 0,
        "status": "info",
        "error": "",
        "conditions": "",
        "response": "Waiting for query...",
    }


def _answer_from_result(result: AgentResult, run_id: int) -> dict:
    return {
        "id": run_id,
        "status": result.status if result.status in {"error", "info", "no", "conditional", "yes"} else "error",
        "error": result.error or "",
        "conditions": result.conditions or "",
        "response": result.answer or "",
    }


def _terminal_snapshot(run_id: int, run: dict) -> str:
    lines = [
        "MAGI_SYS // COMMAND INTERFACE",
        f"RUN:{run_id:04d}  STATE:{'PROCESSING' if run['running'] else run['status'].upper()}",
        f"> {run['query']}",
        "",
    ]
    for agent in AGENTS:
        answer = run["answers"][agent]
        if answer["id"] != run_id and run["running"]:
            lines.append(f"{agent:<12} [RUNNING] waiting for response")
        elif answer["error"]:
            lines.append(f"{agent:<12} [ERROR] {answer['error']}")
        elif answer["response"]:
            lines.append(f"{agent:<12} [{answer['status'].upper()}] response received")
        else:
            lines.append(f"{agent:<12} [STANDBY] waiting for response")

    for agent, detail in run["cleanup"].items():
        lines.append(f"CLEANUP {agent:<12} {detail.upper()}")
    if not run["running"]:
        lines.extend(["", f"VERDICT> {run['status'].upper()}"])
    return "\n".join(lines)


def _record_event(run_id: int, event: dict) -> None:
    with _lock:
        run = _runs.get(run_id)
        if run is None:
            return

        if event.get("event") == "agent":
            name = event.get("agent")
            if name not in run["answers"]:
                return
            if event.get("status") == "complete":
                run["answers"][name] = _answer_from_result(event["result"], run_id)
            elif event.get("status") == "error":
                run["answers"][name] = {
                    "id": run_id,
                    "status": "error",
                    "error": event.get("detail", "Agent failed."),
                    "conditions": "",
                    "response": "",
                }

        elif event.get("event") == "decision":
            decision: Decision = event["decision"]
            run["decision"] = decision
            run["status"] = decision.status
            run["answer_id"] = run_id
            run["running"] = False
            for name, result in decision.agents.items():
                if name in run["answers"]:
                    run["answers"][name] = _answer_from_result(result, run_id)
            classifications = [
                item.question_type for item in decision.agents.values()
                if item.question_type in {"YES_NO", "OPEN"}
            ]
            open_count = classifications.count("OPEN")
            is_yes_or_no = len(classifications) == len(AGENTS) and open_count < 2
            run["annotated"] = {
                "id": run_id,
                "query": run["query"],
                "is_yes_or_no_question": is_yes_or_no,
                "error": decision.detail if decision.status == "error" else None,
            }

        elif event.get("event") == "cleanup":
            run["cleanup"][event.get("agent")] = event.get("detail", "")


def _run_in_background(run_id: int, query: str) -> None:
    try:
        if _startup_tile_started:
            _startup_tiles_done.wait()
        run_question(query, callback=lambda event: _record_event(run_id, event))
    except Exception as error:
        with _lock:
            run = _runs.get(run_id)
            if run is None:
                return
            run["status"] = "error"
            run["answer_id"] = run_id
            run["running"] = False
            run["annotated"] = {
                "id": run_id,
                "query": query,
                "is_yes_or_no_question": False,
                "error": str(error),
            }
            for name in AGENTS:
                run["answers"][name] = {
                    "id": run_id,
                    "status": "error",
                    "error": str(error),
                    "conditions": "",
                    "response": "",
                }


app.layout = Div(
    className="system",
    children=[
        Div(className="left-black"),
        Div(className="right-stack", children=[
            Magi(id="magi", children=[
                Header(side="left", title="質 問"),
                Header(side="right", title="解 決"),
                Status(id="status"),
                WiseMan(
                    id={"type": "wise-man", "name": "melchior"},
                    name="melchior",
                    order_number=1,
                    personality=AGENTS["MELCHIOR-1"]["personality"],
                ),
                WiseMan(
                    id={"type": "wise-man", "name": "balthasar"},
                    name="balthasar",
                    order_number=2,
                    personality=AGENTS["BALTHASAR-2"]["personality"],
                ),
                WiseMan(
                    id={"type": "wise-man", "name": "casper"},
                    name="casper",
                    order_number=3,
                    personality=AGENTS["CASPER-3"]["personality"],
                ),
                Response(id="response", status="info"),
            ]),
            Div(className="cli-panel", children=[
                Div(className="cli-heading", children=[
                    Span("MAGI_SYS // COMMAND INTERFACE"),
                    Span("LOCAL DESKTOP BRIDGE", className="cli-mode"),
                ]),
                Pre(id="cli-output", className="cli-output", children="MAGI_SYS // COMMAND INTERFACE\nAwaiting operator input..."),
                Div(className="cli-input-row", children=[
                    Label("MAGI>", htmlFor="query", className="cli-prompt"),
                    dcc.Input(
                        id="query", type="text", value="", debounce=False, autoComplete="off",
                        n_submit=0, placeholder="Enter a question for the three subsystems...",
                    ),
                    Button("TRANSMIT", id="send-question", n_clicks=0, type="button"),
                ]),
                Div(className="cli-footer", children=[
                    Label("ACCESS CODE", htmlFor="key"),
                    dcc.Input(id="key", autoComplete="off", type="password", value=""),
                    Span("Enter or TRANSMIT to begin a run", className="cli-help"),
                ]),
            ]),
        ]),
        Modal(id={"type": "modal", "name": "melchior"}, name="melchior"),
        Modal(id={"type": "modal", "name": "balthasar"}, name="balthasar"),
        Modal(id={"type": "modal", "name": "casper"}, name="casper"),
        dcc.Store(id="question", data={"id": 0, "query": ""}),
        dcc.Store(id="annotated-question", data={"id": 0, "query": "", "is_yes_or_no_question": False}),
        dcc.Interval(id="poll", interval=350, n_intervals=0),
    ],
)


@callback(
    Output("question", "data"),
    Output("query", "value"),
    Input("query", "n_submit"),
    Input("send-question", "n_clicks"),
    State("query", "value"),
    State("question", "data"),
    prevent_initial_call=True,
)
def question(_submit_count: int, _button_clicks: int, query: str, previous: dict):
    global _active_run_id
    query = (query or "").strip()
    if not query:
        return previous, no_update

    with _lock:
        if _active_run_id and _runs.get(_active_run_id, {}).get("running"):
            return previous, no_update
        run_id = int(previous["id"]) + 1
        prior_answers = (
            dict(_runs[previous["id"]]["answers"])
            if previous["id"] in _runs
            else {name: _initial_answer() for name in AGENTS}
        )
        _runs[run_id] = {
            "query": query,
            "answers": prior_answers,
            "status": "info",
            "answer_id": previous["id"],
            "annotated": {"id": previous["id"], "query": query, "is_yes_or_no_question": False, "error": None},
            "cleanup": {},
            "decision": None,
            "running": True,
        }
        _active_run_id = run_id

    threading.Thread(
        target=_run_in_background,
        args=(run_id, query),
        name=f"magi-{run_id}",
        daemon=True,
    ).start()
    return {"id": run_id, "query": query}, ""


@callback(
    Output({"type": "wise-man", "name": ALL}, "question_id"),
    Input("question", "data"),
)
def wise_man_question_id(question_data: dict):
    return [question_data["id"] for _ in AGENTS]


@callback(
    Output("response", "question_id"),
    Input("question", "data"),
)
def response_question_id(question_data: dict):
    return question_data["id"]


@callback(
    Output({"type": "wise-man", "name": ALL}, "answer"),
    Output("response", "status"),
    Output("response", "answer_id"),
    Output("status", "extention"),
    Output("annotated-question", "data"),
    Output("cli-output", "children"),
    Output("query", "disabled"),
    Output("send-question", "disabled"),
    Input("poll", "n_intervals"),
    Input("question", "data"),
)
def poll_run(_tick: int, question_data: dict):
    with _lock:
        run = _runs.get(question_data["id"])
        if run is None:
            answers = [_initial_answer() for _ in AGENTS]
            initial_run = {
                "query": "", "answers": {name: _initial_answer() for name in AGENTS},
                "status": "standby", "running": False, "cleanup": {},
            }
            return (
                answers, "info", 0, "????", {"id": 0, "query": "", "is_yes_or_no_question": False},
                _terminal_snapshot(0, initial_run), False, False,
            )
        answers = [dict(run["answers"][name]) for name in AGENTS]
        status = run["status"] if run["status"] in {"error", "info", "no", "conditional", "yes"} else "info"
        answer_id = run["answer_id"]
        annotated = dict(run["annotated"])
        snapshot = dict(run)
        snapshot["answers"] = {name: dict(run["answers"][name]) for name in AGENTS}
        snapshot["cleanup"] = dict(run["cleanup"])
        is_running = run["running"]

    if annotated["id"] != question_data["id"]:
        extension = "????"
    else:
        extension = "7312" if annotated["is_yes_or_no_question"] else "3023"
    return (
        answers, status, answer_id, extension, annotated,
        _terminal_snapshot(question_data["id"], snapshot),
        is_running, is_running,
    )


@callback(
    Output({"type": "modal", "name": MATCH}, "is_open"),
    Trigger({"type": "wise-man", "name": MATCH}, "n_clicks"),
    prevent_initial_call=True,
)
def modal_visibility():
    return True


@callback(
    Output({"type": "modal", "name": MATCH}, "question"),
    Output({"type": "modal", "name": MATCH}, "answer"),
    Input("question", "data"),
    Input({"type": "wise-man", "name": MATCH}, "answer"),
)
def modal_content(question_data: dict, answer: dict):
    return question_data, answer


class _QuietRequestHandler(WSGIRequestHandler):
    def log(self, _type, _message, *_args):
        return


def main() -> None:
    global _startup_tile_started
    try:
        import webview
    except ImportError as error:
        raise SystemExit(
            "Install the MAGI desktop dependencies with: py -m pip install -r requirements.txt"
        ) from error

    from magi import launch_and_tile_apps

    server = make_server("127.0.0.1", 0, app.server, threaded=True, request_handler=_QuietRequestHandler)
    threading.Thread(target=server.serve_forever, name="magi-web-server", daemon=True).start()

    def open_ai_windows() -> None:
        try:
            with open(os.devnull, "w", encoding="utf-8") as sink:
                with redirect_stdout(sink), redirect_stderr(sink):
                    launch_and_tile_apps(fullscreen_layout=True)
        except Exception:
            pass
        finally:
            _startup_tiles_done.set()

    def start_ai_windows(*_event_args) -> None:
        global _startup_tile_started
        if _startup_tile_started:
            return
        _startup_tile_started = True
        threading.Thread(target=open_ai_windows, name="magi-open-ai-windows", daemon=True).start()

    try:
        window = webview.create_window(
            "MAGI",
            f"http://127.0.0.1:{server.server_port}/",
            fullscreen=True,
            on_top=False,
        )
        window.events.shown += start_ai_windows
        webview.start(gui="edgechromium")
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
