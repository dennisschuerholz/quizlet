import hashlib
import hmac
import json
from pathlib import Path
from typing import Dict, List
import yaml
import secrets
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI()

BOARDS_DIR = Path("boards")
STATE_DIR = Path("state")
BOARDS_DIR.mkdir(exist_ok=True)
STATE_DIR.mkdir(exist_ok=True)


class LoginRequest(BaseModel):
    code: str
    password: str


def make_token(code: str, password: str) -> str:
    return hashlib.sha256(f"{code}:{password}".encode("utf-8")).hexdigest()


class RoomManager:
    def __init__(self, code: str):
        self.code = code
        self.board_config = self._load_board()
        self.state = self._load_or_init_state()
        self.hosts: List[WebSocket] = []
        self.players: Dict[str, WebSocket] = {}
        self.team_tokens: Dict[str, str] = {}  # {team_name: token}
        self.active_sockets: Dict[str, WebSocket] = {}  # {team_name: ws}

    def _load_board(self) -> dict:
        for ext in ("json", "yml", "yaml"):
            path = BOARDS_DIR / f"{self.code}.{ext}"
            if path.exists():
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f) if ext == "json" else yaml.safe_load(f)
        raise FileNotFoundError(f"Board '{self.code}' nicht gefunden.")

    def verify_password(self, password: str) -> bool:
        expected = str(self.board_config.get("password", ""))
        if not expected:
            return True
        return hmac.compare_digest(expected, password)

    def get_auth_token(self) -> str:
        expected = str(self.board_config.get("password", ""))
        return make_token(self.code, expected)

    def is_valid_token(self, token: str) -> bool:
        return hmac.compare_digest(self.get_auth_token(), token)

    def _state_path(self) -> Path:
        return STATE_DIR / f"{self.code}_state.json"

    def _load_or_init_state(self) -> dict:
        path = self._state_path()
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                data["active_question"] = None
                data["buzzed_team"] = None
                data["locked_teams"] = []
                data["show_answer"] = False
                return data
        return {
            "scores": {},
            "played": [],
            "active_question": None,
            "buzzed_team": None,
            "locked_teams": [],
            "show_answer": False,
            "final_phase": None,  # None | "collecting" | "reveal"
            "final_submissions": {},  # {team: {"wager": int, "answer": str, "graded": bool | None}}
        }

    def save_state(self):
        with open(self._state_path(), "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False, indent=2)

    def get_wrong_penalty(self, points: int) -> int:
        fixed = self.board_config.get("wrong_penalty_fixed")
        if fixed is not None:
            return max(0, int(fixed))
        factor = self.board_config.get("wrong_penalty_factor", 0.5)
        return max(0, int(int(points) * float(factor)))

    async def rename_team(self, old_name: str, new_name: str) -> bool:
        old_name = old_name.strip()
        new_name = new_name.strip()
        if not old_name or not new_name or old_name == new_name:
            return False
        if old_name not in self.state["scores"] and old_name not in self.team_tokens:
            return False
        if new_name in self.state["scores"] or new_name in self.team_tokens:
            return False

        # Punkte & Tokens übertragen
        if old_name in self.state["scores"]:
            self.state["scores"][new_name] = self.state["scores"].pop(old_name)
        if old_name in self.team_tokens:
            self.team_tokens[new_name] = self.team_tokens.pop(old_name)

        # Aktive Frage / Buzzer / Sperren / Masterfrage aktualisieren
        if self.state.get("buzzed_team") == old_name:
            self.state["buzzed_team"] = new_name
        if old_name in self.state.get("locked_teams", []):
            self.state["locked_teams"] = [
                new_name if t == old_name else t for t in self.state["locked_teams"]
            ]
        if old_name in self.state.get("final_submissions", {}):
            self.state["final_submissions"][new_name] = self.state["final_submissions"].pop(old_name)

        # Aktiven WebSocket-Client umhängen & benachrichtigen
        ws = self.players.pop(old_name, None)
        if ws is not None:
            self.players[new_name] = ws
        sock = self.active_sockets.pop(old_name, None)
        if sock is not None:
            self.active_sockets[new_name] = sock
            sock.state.team_name = new_name
            try:
                await sock.send_text(json.dumps({
                    "type": "renamed",
                    "old_name": old_name,
                    "team_name": new_name,
                    "team_token": self.team_tokens.get(new_name, "")
                }))
            except Exception:
                pass

        self.save_state()
        return True

    async def kick_team(self, team_name: str):
        team_name = team_name.strip()
        if not team_name:
            return

        self.state["scores"].pop(team_name, None)
        self.state.get("final_submissions", {}).pop(team_name, None)
        if self.state.get("buzzed_team") == team_name:
            self.state["buzzed_team"] = None
            self.state["timer_end"] = None
        if team_name in self.state.get("locked_teams", []):
            self.state["locked_teams"] = [t for t in self.state["locked_teams"] if t != team_name]

        self.team_tokens.pop(team_name, None)
        self.players.pop(team_name, None)
        existing_ws = self.active_sockets.pop(team_name, None)
        if existing_ws is not None:
            try:
                await existing_ws.close(code=4005, reason="Vom Spielleiter entfernt")
            except Exception:
                pass

        self.save_state()

    def _sanitized_categories_for_players(self) -> list:
        # Fragen und Lösung an Spieler nur senden, wenn sie offiziell aufgedeckt wurde
        aq = self.state.get("active_question")
        show = self.state.get("show_answer", False)
        result = []
        for c_idx, cat in enumerate(self.board_config.get("categories", [])):
            qs = []
            for q_idx, q in enumerate(cat.get("questions", [])):
                is_revealed = show and aq and aq.get("cat") == c_idx and aq.get("q") == q_idx
                item = {
                    "points": q["points"],
                }
                if is_revealed:
                    item["question"] = q["question"],
                    item["answer"] = q["answer"]
                qs.append(item)
            result.append({"name": cat["name"], "questions": qs})
        return result

    def get_payload(self, is_host: bool) -> dict:
        aq = self.state.get("active_question")
        active_q_payload = None
        if aq:
            pts = int(aq["points"])
            raw_q = self.board_config["categories"][aq["cat"]]["questions"][aq["q"]]
            active_q_payload = {
                "id": aq["id"],
                "cat": aq["cat"],
                "q": aq["q"],
                "category_name": aq["category_name"],
                "question": aq["question"],
                "question_image": raw_q.get("question_image"),
                "points": pts,
                "wrong_penalty": self.get_wrong_penalty(pts),
            }
            if is_host or self.state.get("show_answer"):
                active_q_payload["answer"] = aq["answer"]
                active_q_payload["answer_image"] = raw_q.get("answer_image")

        state_copy = dict(self.state)
        state_copy["active_question"] = active_q_payload
        state_copy["timer_end"] = self.state.get("timer_end")
        state_copy["timer_duration"] = int(self.board_config.get("answer_seconds", 10))

        final_cfg = self.board_config.get("final")
        final_payload = None
        if final_cfg:
            final_payload = {
                "category": final_cfg.get("category", "Masterfrage"),
            }
            if is_host or self.state.get("final_phase") in ("answering", "grading"):
                final_payload["question"] = final_cfg.get("question", "")
                final_payload["question_image"] = final_cfg.get("question_image")
            if is_host or self.state.get("final_phase") == "grading":
                final_payload["answer"] = final_cfg.get("answer", "")
                final_payload["answer_image"] = final_cfg.get("answer_image")

        state_copy["final_phase"] = self.state.get("final_phase")
        state_copy["final_config"] = final_payload

        if is_host:
            state_copy["final_submissions"] = self.state.get("final_submissions", {})
        elif self.state.get("final_phase") == "grading":
            # Für das Board / die Spieler nur die einzeln freigegebenen Antworten mitsenden
            visible_subs = {}
            for t, sub in self.state.get("final_submissions", {}).items():
                if sub.get("revealed"):
                    visible_subs[t] = sub
                else:
                    visible_subs[t] = {
                        "wager_submitted": sub.get("wager_submitted", False),
                        "answer_submitted": sub.get("answer_submitted", False),
                        "revealed": False,
                        "graded": sub.get("graded"),
                    }
            state_copy["final_submissions"] = visible_subs
        else:
            state_copy["final_wager_teams"] = [
                t for t, sub in self.state.get("final_submissions", {}).items()
                if sub.get("wager_submitted")
            ]
            state_copy["final_answer_teams"] = [
                t for t, sub in self.state.get("final_submissions", {}).items()
                if sub.get("answer_submitted")
            ]
            state_copy["final_submissions"] = {}

        return {
            "title": self.board_config.get("title", "Quizlet"),
            "categories": self.board_config.get("categories", []) if is_host else self._sanitized_categories_for_players(),
            "state": state_copy,
            "connected_teams": list(self.players.keys())
        }

    async def broadcast(self):
        host_payload = json.dumps(self.get_payload(is_host=True))
        player_payload = json.dumps(self.get_payload(is_host=False))

        for ws in list(self.hosts):
            try:
                await ws.send_text(host_payload)
            except Exception:
                if ws in self.hosts:
                    self.hosts.remove(ws)

        for team, ws in list(self.players.items()):
            try:
                await ws.send_text(player_payload)
            except Exception:
                if team in self.players:
                    del self.players[team]


rooms: Dict[str, RoomManager] = {}


def get_room(code: str) -> RoomManager:
    code = code.strip().lower()
    if code not in rooms:
        rooms[code] = RoomManager(code)
    return rooms[code]


@app.post("/api/auth")
async def auth_host(req: LoginRequest):
    code = req.code.strip().lower()
    try:
        room = get_room(code)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Board nicht gefunden")

    if not room.verify_password(req.password):
        raise HTTPException(status_code=401, detail="Falsches Passwort")

    return {"token": room.get_auth_token(), "code": code}


@app.get("/")
async def get_player_ui():
    return FileResponse("static/index.html")


@app.get("/board")
async def get_board_ui():
    return FileResponse("static/board.html")


@app.get("/host")
async def get_host_ui():
    return FileResponse("static/host.html")


@app.websocket("/ws/{code}/host")
async def ws_host(websocket: WebSocket, code: str, token: str = ""):
    try:
        room = get_room(code)
    except FileNotFoundError:
        await websocket.close(code=4004, reason="Board nicht gefunden")
        return

    if not room.is_valid_token(token):
        await websocket.close(code=4001, reason="Nicht autorisiert")
        return

    await websocket.accept()
    room.hosts.append(websocket)
    await room.broadcast()

    try:
        while True:
            msg = json.loads(await websocket.receive_text())
            action = msg.get("action")

            if action == "select_question":
                c_idx, q_idx = msg["cat"], msg["q"]
                q_id = f"{c_idx}_{q_idx}"
                if q_id not in room.state["played"]:
                    q_data = room.board_config["categories"][c_idx]["questions"][q_idx]
                    room.state["active_question"] = {
                        "id": q_id,
                        "cat": c_idx,
                        "q": q_idx,
                        "category_name": room.board_config["categories"][c_idx]["name"],
                        "question": q_data["question"],
                        "answer": q_data["answer"],
                        "points": int(q_data["points"])
                    }
                    room.state["buzzed_team"] = None
                    room.state["locked_teams"] = []
                    room.state["show_answer"] = False

            elif action == "start_timer":
                if room.state.get("buzzed_team") and not room.state.get("show_answer"):
                    import time
                    duration = int(msg.get("seconds") or room.board_config.get("answer_seconds", 10))
                    room.state["timer_duration"] = max(1, duration)
                    room.state["timer_end"] = time.time() + room.state["timer_duration"]

            elif action == "answer_correct":
                team = room.state["buzzed_team"]
                aq = room.state["active_question"]
                if team and aq:
                    room.state["scores"][team] = room.state["scores"].get(team, 0) + aq["points"]
                    if aq["id"] not in room.state["played"]:
                        room.state["played"].append(aq["id"])
                    room.state["buzzed_team"] = None
                    room.state["show_answer"] = True
                    room.state["timer_end"] = None
                    room.save_state()


            elif action == "answer_wrong":
                team = room.state["buzzed_team"]
                aq = room.state["active_question"]
                if team and aq:
                    penalty = room.get_wrong_penalty(aq["points"])
                    room.state["scores"][team] = room.state["scores"].get(team, 0) - penalty
                    if team not in room.state["locked_teams"]:
                        room.state["locked_teams"].append(team)
                    room.state["buzzed_team"] = None
                    room.state["timer_end"] = None
                    room.save_state()

            elif action == "reveal_answer":
                aq = room.state["active_question"]
                if aq:
                    if aq["id"] not in room.state["played"]:
                        room.state["played"].append(aq["id"])
                    room.state["buzzed_team"] = None
                    room.state["show_answer"] = True
                    room.state["timer_end"] = None
                    room.save_state()

            elif action == "close_question":
                room.state["active_question"] = None
                room.state["buzzed_team"] = None
                room.state["locked_teams"] = []
                room.state["show_answer"] = False
                room.state["timer_end"] = None

            elif action == "start_final":
                if room.board_config.get("final"):
                    room.state["active_question"] = None
                    room.state["buzzed_team"] = None
                    room.state["locked_teams"] = []
                    room.state["show_answer"] = False
                    room.state["timer_end"] = None
                    room.state["final_phase"] = "wagering"
                    room.state["final_submissions"] = {}
                    room.save_state()

            elif action == "open_final_question":
                if room.state.get("final_phase") == "wagering":
                    room.state["final_phase"] = "answering"
                    room.save_state()

            elif action == "reveal_final":
                if room.state.get("final_phase") in ("wagering", "answering"):
                    room.state["final_phase"] = "grading"
                    room.save_state()

            elif action == "reveal_final_answer":
                if room.state.get("final_phase") == "grading":
                    room.state["show_answer"] = True
                    room.save_state()

            elif action == "grade_final_team":
                team = str(msg.get("team", "")).strip()
                correct = bool(msg.get("correct"))
                sub = room.state.get("final_submissions", {}).get(team)
                if sub and sub.get("revealed"):
                    wager = int(sub.get("wager", 0))
                    # Falls bereits einmal bewertet, vorherige Wertung sauber zurückrechnen
                    prev = sub.get("graded")
                    if prev is True:
                        room.state["scores"][team] = room.state["scores"].get(team, 0) - wager
                    elif prev is False:
                        room.state["scores"][team] = room.state["scores"].get(team, 0) + wager

                    if correct:
                        room.state["scores"][team] = room.state["scores"].get(team, 0) + wager
                        sub["graded"] = True
                    else:
                        room.state["scores"][team] = room.state["scores"].get(team, 0) - wager
                        sub["graded"] = False
                    room.save_state()

            elif action == "reveal_final_team":
                team = str(msg.get("team", "")).strip()
                sub = room.state.get("final_submissions", {}).get(team)
                if sub:
                    sub["revealed"] = True
                    room.save_state()

            elif action == "end_final":
                room.state["final_phase"] = None
                room.save_state()

            elif action == "adjust_score":
                team = msg["team"]
                delta = int(msg["delta"])
                room.state["scores"][team] = room.state["scores"].get(team, 0) + delta
                room.save_state()

            elif action == "release_team_lock":
                team = str(msg.get("team", "")).strip()
                if team:
                    room.team_tokens.pop(team, None)
                    existing_ws = room.active_sockets.pop(team, None)
                    room.players.pop(team, None)
                    if existing_ws is not None:
                        try:
                            await existing_ws.close(code=4000, reason="Namens-Sperre durch Spielleiter aufgehoben")
                        except Exception:
                            pass

            elif action == "rename_team":
                old_name = str(msg.get("old_name", "")).strip()
                new_name = str(msg.get("new_name", "")).strip()
                await room.rename_team(old_name, new_name)

            elif action == "kick_team":
                team = str(msg.get("team", "")).strip()
                await room.kick_team(team)

            elif action == "reset_board":
                room.state["scores"] = {}
                room.state["played"] = []
                room.state["active_question"] = None
                room.state["buzzed_team"] = None
                room.state["locked_teams"] = []
                room.state["show_answer"] = False
                room.state["timer_end"] = None
                room.state["final_phase"] = None
                room.state["final_submissions"] = {}

                room.team_tokens.clear()
                existing_sockets = list(room.active_sockets.values())
                room.active_sockets.clear()
                room.players.clear()

                for p_ws in existing_sockets:
                    try:
                        await p_ws.close(code=4000, reason="Spielstand zurückgesetzt")
                    except Exception:
                        pass
                room.save_state()

            await room.broadcast()

    except WebSocketDisconnect:
        if websocket in room.hosts:
            room.hosts.remove(websocket)


@app.websocket("/ws/{code}/player/{team_name}")
@app.websocket("/ws/{code}/player/{team_name}")
async def ws_player(
    websocket: WebSocket,
    code: str,
    team_name: str,
    team_token: str = Query(default="")
):
    try:
        room = get_room(code)
    except FileNotFoundError:
        await websocket.close(code=4004, reason="Board nicht gefunden")
        return

    team_name = team_name.strip()
    if not team_name:
        await websocket.close(code=4002, reason="Ungültiger Teamname")
        return

    # Prüfen, ob Teamname bereits registriert ist
    if team_name in room.team_tokens:
        # Falsches oder fehlendes Token -> Übernahme blockieren
        if not team_token or not hmac.compare_digest(room.team_tokens[team_name], team_token):
            await websocket.close(code=4003, reason="Teamname bereits vergeben")
            return
        # Falls bereits ein aktiver Socket verbunden ist, blockieren
        existing = room.active_sockets.get(team_name)
        if existing is not None and existing != websocket:
            await websocket.close(code=4003, reason="Team bereits aktiv verbunden")
            return
    else:
        # Neues Team: eigenes Token ausstellen
        team_token = secrets.token_urlsafe(12)
        room.team_tokens[team_name] = team_token

    await websocket.accept()
    websocket.state.team_name = team_name
    room.players[team_name] = websocket
    room.active_sockets[team_name] = websocket

    if team_name not in room.state["scores"]:
        room.state["scores"][team_name] = 0
        room.save_state()

    # Eigenes Token nur an diesen Client senden
    await websocket.send_text(json.dumps({
        "type": "session",
        "team_name": team_name,
        "team_token": team_token
    }))

    await room.broadcast()

    try:
        while True:
            msg = json.loads(await websocket.receive_text())
            current_team = getattr(websocket.state, "team_name", team_name)

            if msg.get("action") == "buzz":
                aq = room.state["active_question"]
                if (
                    aq is not None
                    and not room.state["show_answer"]
                    and room.state["buzzed_team"] is None
                    and current_team not in room.state["locked_teams"]
                ):
                    room.state["buzzed_team"] = current_team
                    await room.broadcast()

            elif msg.get("action") == "submit_final_wager":
                if room.state.get("final_phase") == "wagering":
                    current_score = int(room.state["scores"].get(current_team, 0))
                    max_wager = max(0, current_score)
                    raw_wager = int(msg.get("wager", 0))
                    wager = max(0, min(max_wager, raw_wager))
                    sub = room.state.setdefault("final_submissions", {}).setdefault(current_team, {
                        "wager": 0,
                        "wager_submitted": False,
                        "answer": "",
                        "answer_submitted": False,
                        "graded": None
                    })
                    sub["wager"] = wager
                    sub["wager_submitted"] = True
                    room.save_state()
                    await room.broadcast()

            elif msg.get("action") == "submit_final_answer":
                if room.state.get("final_phase") == "answering":
                    answer_text = str(msg.get("answer", "")).strip()
                    sub = room.state.setdefault("final_submissions", {}).setdefault(current_team, {
                        "wager": 0,
                        "wager_submitted": False,
                        "answer": "",
                        "answer_submitted": False,
                        "graded": None
                    })
                    sub["answer"] = answer_text
                    sub["answer_submitted"] = True
                    room.save_state()
                    await room.broadcast()

    except WebSocketDisconnect:
        current_team = getattr(websocket.state, "team_name", team_name)
        if room.active_sockets.get(current_team) == websocket:
            del room.active_sockets[current_team]
        if room.players.get(current_team) == websocket:
            del room.players[current_team]
        await room.broadcast()


app.mount("/static", StaticFiles(directory="static"), name="static")