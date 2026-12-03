"""Run the original MAGI Dash/React interface in a centered desktop window."""

from __future__ import annotations

import os
from pathlib import Path
import threading

from dash import dcc
from dash.html import Div, Label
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
        Div(className="input-container", children=[
            Label("access code: "),
            dcc.Input(id="key", autoComplete="off", type="password", value=""),
            Label("question: "),
            dcc.Input(id="query", type="text", value="", debounce=True, autoComplete="off", n_submit=0),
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
    Input("query", "n_submit"),
    State("query", "value"),
    State("question", "data"),
    prevent_initial_call=True,
)
def question(_submit_count: int, query: str, previous: dict):
    global _active_run_id
    query = (query or "").strip()
    if not query:
        return previous

    with _lock:
        if _active_run_id and _runs.get(_active_run_id, {}).get("running"):
            return previous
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
    return {"id": run_id, "query": query}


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
    Input("poll", "n_intervals"),
    Input("question", "data"),
)
def poll_run(_tick: int, question_data: dict):
    with _lock:
        run = _runs.get(question_data["id"])
        if run is None:
            answers = [_initial_answer() for _ in AGENTS]
            return answers, "info", 0, "????", {"id": 0, "query": "", "is_yes_or_no_question": False}
        answers = [dict(run["answers"][name]) for name in AGENTS]
        status = run["status"] if run["status"] in {"error", "info", "no", "conditional", "yes"} else "info"
        answer_id = run["answer_id"]
        annotated = dict(run["annotated"])

    if annotated["id"] != question_data["id"]:
        extension = "????"
    else:
        extension = "7312" if annotated["is_yes_or_no_question"] else "3023"
    return answers, status, answer_id, extension, annotated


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
    try:
        import webview
    except ImportError as error:
        raise SystemExit(
            "Install the MAGI desktop dependencies with: py -m pip install -r requirements.txt"
        ) from error

    server = make_server("127.0.0.1", 0, app.server, threaded=True, request_handler=_QuietRequestHandler)
    threading.Thread(target=server.serve_forever, name="magi-web-server", daemon=True).start()
    width, height = 1000, 660
    try:
        import ctypes
        screen_width = ctypes.windll.user32.GetSystemMetrics(0)
        screen_height = ctypes.windll.user32.GetSystemMetrics(1)
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2)
    except Exception:
        x, y = 120, 80

    try:
        webview.create_window(
            "MAGI",
            f"http://127.0.0.1:{server.server_port}/",
            width=width,
            height=height,
            x=x,
            y=y,
            resizable=True,
        )
        webview.start(gui="edgechromium")
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
