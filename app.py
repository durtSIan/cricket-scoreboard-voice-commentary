import json
import os
import random
import re
import ssl
import socket
import threading
import tkinter as tk
import time
import queue
import platform
import subprocess
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tkinter import messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText
from urllib import error, parse, request

# Reduce noisy Playwright Node deprecation warnings in terminal output.
os.environ.setdefault("NODE_NO_WARNINGS", "1")


BASE_URL = "https://api.playhq.com"
SPECTATOR_GRAPHQL_URL = "https://spectator.playhq.com/graphql"
ACTIVE_GAME_STATUSES = {"LIVE", "PENDING", ""}
CHROME_DEBUG_URL = "http://127.0.0.1:9222"
TV_SERVER_PORT = 8080
SPECTATOR_GAME_VIEW_QUERY = """
query gameViewSpectator($id: ID!, $scope: PeriodScore) {
  game(id: $id) {
    ...GameViewFragment
    __typename
  }
}

fragment GameViewFragment on Game {
  id
  status
  updatedAt
  lastEventRecordedAt
  statistics {
    home {
      statisticsV2 {
        type {
          value
          __typename
        }
        count
        __typename
      }
      players {
        id
        name
        playerNumber
        periodStatistics {
          period {
            value
            __typename
          }
          side
          type
          statistics {
            type {
              value
              __typename
            }
            count
            __typename
          }
          status
          displayOrder
          __typename
        }
        __typename
      }
      __typename
    }
    away {
      statisticsV2 {
        type {
          value
          __typename
        }
        count
        __typename
      }
      players {
        id
        name
        playerNumber
        periodStatistics {
          period {
            value
            __typename
          }
          side
          type
          statistics {
            type {
              value
              __typename
            }
            count
            __typename
          }
          status
          displayOrder
          __typename
        }
        __typename
      }
      __typename
    }
    __typename
  }
  result {
    home {
      periods(scope: $scope) {
        period {
          value
          __typename
        }
        statistics {
          type {
            value
            __typename
          }
          count
          __typename
        }
        type
        role
        closureStatus
        __typename
      }
      __typename
    }
    away {
      periods(scope: $scope) {
        period {
          value
          __typename
        }
        statistics {
          type {
            value
            __typename
          }
          count
          __typename
        }
        type
        role
        closureStatus
        __typename
      }
      __typename
    }
    currentPeriod {
      value
      primarySide
      __typename
    }
    __typename
  }
  __typename
}
"""


@dataclass
class CommentaryState:
    batting_team: str
    bowling_team: str
    runs: int
    wickets: int
    overs: str
    striker: str
    striker_runs: int
    non_striker: str
    non_striker_runs: int
    bowler: str
    source: str
    game_status: str
    latest_event_batter: str
    latest_event_runs: int
    latest_event_key: str
    latest_event_text: str
    toss_winner: str
    toss_decision: str
    target_total: int
    over_limit: float
    break_state: str
    result_label: str = ""
    latest_dismissal_name: str = ""
    latest_dismissal_runs: int = -1
    latest_dismissal_text: str = ""
    over_complete_panel: bool = False
    new_over_panel: bool = False


class VoiceOutput:
    def __init__(self) -> None:
        self.enabled = True
        self.is_windows = platform.system().lower().startswith("win")
        self.voice_available = False
        self.selected_voice_name = ""
        self.selected_culture = ""
        self._voices_cache = []
        self._queue = queue.Queue()
        self._stop = threading.Event()
        self._worker = None

        if self.is_windows and self._check_powershell():
            self.voice_available = True
            self._voices_cache = self.get_available_voices()
            self._worker = threading.Thread(target=self._worker_loop, daemon=True)
            self._worker.start()

    def _check_powershell(self) -> bool:
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Add-Type -AssemblyName System.Speech; 'ok'"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return result.returncode == 0
        except Exception:
            return False

    def _speak_blocking(self, text: str) -> None:
        escaped = str(text or "").replace("'", "''")
        voice_name = str(self.selected_voice_name or "").replace("'", "''")
        culture = str(self.selected_culture or "").replace("'", "''")
        pick_script = ""
        if voice_name:
            pick_script = (
                f"try {{ $s.SelectVoice('{voice_name}') }} catch {{}}; "
            )
        elif culture:
            pick_script = (
                "try { "
                f"$ci=[System.Globalization.CultureInfo]::GetCultureInfo('{culture}'); "
                "$s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet,"
                "[System.Speech.Synthesis.VoiceAge]::NotSet,0,$ci) "
                "} catch {};"
            )
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$s.Rate = 1; $s.Volume = 100; "
            + pick_script
            + f"$s.Speak('{escaped}')"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)

    def get_available_voices(self):
        if not self.is_windows:
            return []
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$items = $s.GetInstalledVoices() | ForEach-Object { "
            "$vi = $_.VoiceInfo; "
            "[PSCustomObject]@{ "
            "name = $vi.Name; "
            "culture = $vi.Culture.Name; "
            "gender = [string]$vi.Gender; "
            "} "
            "}; "
            "$items | ConvertTo-Json -Compress"
        )
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if result.returncode != 0:
                return []
            raw = str(result.stdout or "").strip()
            if not raw:
                return []
            data = json.loads(raw)
            if isinstance(data, dict):
                data = [data]
            out = []
            for row in data if isinstance(data, list) else []:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or "").strip()
                culture = str(row.get("culture") or "").strip()
                gender = str(row.get("gender") or "").strip()
                if not name:
                    continue
                out.append({"name": name, "culture": culture, "gender": gender})
            out.sort(key=lambda x: (x.get("culture", ""), x.get("name", "")))
            return out
        except Exception:
            return []

    def set_voice(self, voice_name: str = "", culture: str = "") -> None:
        self.selected_voice_name = str(voice_name or "").strip()
        self.selected_culture = str(culture or "").strip()

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            item = self._queue.get()
            if item is None:
                break
            try:
                if isinstance(item, tuple):
                    cmd = str(item[0] or "").lower()
                    if cmd == "pause":
                        seconds = float(item[1] or 0)
                        if seconds > 0:
                            time.sleep(seconds)
                    elif cmd == "speak":
                        self._speak_blocking(str(item[1] or ""))
                    else:
                        self._speak_blocking(str(item[1] or ""))
                else:
                    self._speak_blocking(str(item or ""))
            except Exception:
                pass

    def speak(self, text: str) -> None:
        if self.enabled and self.voice_available:
            self._queue.put(("speak", text))

    def speak_with_pause(self, first: str, second: str, pause_seconds: float = 2.0) -> None:
        if not (self.enabled and self.voice_available):
            return
        self._queue.put(("speak", first))
        self._queue.put(("pause", max(0.0, float(pause_seconds))))
        self._queue.put(("speak", second))

    def close(self) -> None:
        self._stop.set()
        if self._worker and self._worker.is_alive():
            self._queue.put(None)


class CommentaryEngine:
    def __init__(self) -> None:
        self.previous = None
        self._last_over_complete_key = ""
        self._last_first_innings_overs_left_key = ""
        self._last_over_boundary_key = ""
        self._last_over_boundary_core = ""
        self._last_over_boundary_source = ""
        self._awaiting_over_start_after_boundary = False
        self._last_boundary_score_ctx = ""
        self._last_boundary_runs = None
        self._last_boundary_wk = None
        self._pending_incoming_batter = None
        self._pending_event = None
        self._tracked_over = None
        self._over_accum_runs = 0
        self._over_accum_wk = 0
        self._over_bowler_history = {}
        self._last_bowler_by_end = {0: "", 1: ""}
        self._bowler_completed_overs = {}
        self._innings_opening_bowler_name = ""
        self._innings_opening_bowler_announced = False
        self._pending_bowler_intro = None
        self._last_start_over_bowler_key = ""
        self._last_opening_batters_key = ""
        self._last_end_innings_key = ""
        self._last_game_end_key = ""
        self._known_toss_winner = ""
        self._known_toss_decision = ""
        self._match_started_once = False
        self._partnership_start_runs = 0
        self._partnership_last_milestone = 0
        self.pending_repeat_seconds = 30.0
        self._last_pending_announcement_ts = 0.0
        self.event_templates = {
            "pending_start": "Waiting for first ball. {toss_summary}",
            "pending_repeat": "Waiting for first ball. {toss_summary}",
            "toss_update": "{toss_summary}",
            "opening_batters": "Opening batters are {striker} and {non_striker}.",
            "live_start": "Play underway. {toss_summary} {score}.",
            "end_innings": "End of {team_name} innings. Total is {total}.",
            "innings_change": "New innings. {batting_team} {score}.",
            "first_over_bowler": "{bowler_name} to Bowl the First over.",
            "first_over_bowler_zero": "New bowler, {bowler_name} to bowl.",
            "break_update": "Break in the game - {break_name}.",
            "game_end": "End of the game. {result}.",
            "maiden_over": "Maiden over.",
            "bowler_change": "{bowler_name} comes on to bowl.",
            "bowler_change_new": "Change of bowler, new bowler is {bowler_name}.",
            "bowler_starts_over": "{bowler_name} starts their {bowler_over_ordinal} over.",
            "wicket": "{wicket_detail} Score now {score}.",
            "incoming_batter": "The incoming batsman is {new_batsman}.",
            "retired": "{retired_detail}. {score}.",
        }
        self.run_templates = {
            1: "{who} takes the single. {score}.",
            2: "{who} comes back for two. {score}.",
            3: "{who} gets three runs. {score}.",
            4: "Four to {who}. {score}.",
            6: "Six to {who}. {score}.",
            "other": "{runs_delta} runs. {score}.",
            "extras_1": "One extra. {score}.",
            "extras_other": "{extras} extras. {score}.",
            "wide_1": "Wide ball. {score}.",
            "wide_other": "{extras} wides. {score}.",
            "no_ball_1": "No ball. {score}.",
            "bye_1": "Bye. {score}.",
            "leg_bye_1": "Leg bye. {score}.",
            "mixed_no_ball": "No ball. {who} {bat_part}. {score}.",
            "mixed_generic": "{extras_part}. {who} {bat_part}. {score}.",
        }
        # Optional extra phrasing variants for standard batter-run calls.
        # Keys are run buckets: "1", "2", "3", "4", "6", "other".
        self.run_variants = {
            "1": [
                ("single_to", "single to {who}. {score}."),
                ("single_to_score", "single to {who}. score onto {score}."),
                ("one_run_to", "One run to {who}. {score}."),
            ],
            "2": [
                ("two_runs_to", "Two runs to {who}. {score}."),
            ],
            "3": [],
            "4": [],
            "6": [],
            "other": [],
        }
        self._last_run_variant_key = {}
        self.over_complete_templates = [
            ("end_of_over", "End of the over. {score_context}."),
            ("over_complete", "Over complete. {score_context}."),
            ("over_num_done", "End of the {over_ordinal} over. {score_context}."),
            (
                "bowler_over_end",
                "End of {bowler_name}'s {bowler_over_ordinal} over. {score_context}.",
            ),
        ]
        self.language_code = "en"
        self._template_sets = {}
        self._init_language_template_sets()

    def _init_language_template_sets(self) -> None:
        english_pack = {
            "event_templates": copy.deepcopy(self.event_templates),
            "run_templates": copy.deepcopy(self.run_templates),
            "run_variants": copy.deepcopy(self.run_variants),
            "over_complete_templates": copy.deepcopy(self.over_complete_templates),
        }
        hindi_pack = {
            "event_templates": {
                "pending_start": "पहली गेंद का इंतज़ार है। {toss_summary}",
                "pending_repeat": "पहली गेंद का इंतज़ार है। {toss_summary}",
                "toss_update": "{toss_summary}",
                "opening_batters": "ओपनिंग बल्लेबाज़ हैं {striker} और {non_striker}।",
                "live_start": "खेल शुरू। {toss_summary} {score}।",
                "end_innings": "{team_name} की पारी समाप्त। कुल स्कोर {total}।",
                "innings_change": "नई पारी। {batting_team} {score}।",
                "first_over_bowler": "{bowler_name} पहला ओवर डालेंगे।",
                "first_over_bowler_zero": "नए गेंदबाज़ {bowler_name}।",
                "break_update": "खेल में ब्रेक - {break_name}।",
                "game_end": "मैच समाप्त। {result}।",
                "maiden_over": "मेडन ओवर।",
                "bowler_change": "{bowler_name} गेंदबाज़ी पर आए हैं।",
                "bowler_change_new": "गेंदबाज़ी में बदलाव, नए गेंदबाज़ {bowler_name}।",
                "bowler_starts_over": "{bowler_name} अपना {bowler_over_no}वां ओवर शुरू कर रहे हैं।",
                "wicket": "{wicket_detail} स्कोर अब {score}।",
                "incoming_batter": "नए बल्लेबाज़ हैं {new_batsman}।",
                "retired": "{retired_detail}। {score}।",
            },
            "run_templates": {
                1: "{who} को एक रन। {score}।",
                2: "{who} को दो रन। {score}।",
                3: "{who} को तीन रन। {score}।",
                4: "{who} को चौका। {score}।",
                6: "{who} को छक्का। {score}।",
                "other": "{runs_delta} रन। {score}।",
                "extras_1": "एक एक्स्ट्रा। {score}।",
                "extras_other": "{extras} एक्स्ट्रा। {score}।",
                "wide_1": "वाइड बॉल। {score}।",
                "wide_other": "{extras} वाइड्स। {score}।",
                "no_ball_1": "नो बॉल। {score}।",
                "bye_1": "बाय। {score}।",
                "leg_bye_1": "लेग बाय। {score}।",
                "mixed_no_ball": "नो बॉल। {who} {bat_part} {score}।",
                "mixed_generic": "{extras_part} {who} {bat_part} {score}।",
            },
            "run_variants": {
                "1": [],
                "2": [],
                "3": [],
                "4": [],
                "6": [],
                "other": [],
            },
            "over_complete_templates": [
                ("end_of_over", "ओवर समाप्त। {score_context}।"),
                ("over_complete", "{over_num} ओवर पूरे। {score_context}।"),
                ("bowler_over_end", "{bowler_name} का {bowler_over_no}वां ओवर समाप्त। {score_context}।"),
            ],
        }
        self._template_sets = {
            "en": english_pack,
            "hi": hindi_pack,
        }
        self.set_language("en")

    def language_options(self):
        return [("en", "English"), ("hi", "Hindi")]

    def set_language(self, code: str):
        lang = str(code or "en").strip().lower()
        if lang not in self._template_sets:
            return False, "Unsupported commentary language"
        pack = self._template_sets[lang]
        self.language_code = lang
        self.event_templates = pack["event_templates"]
        self.run_templates = pack["run_templates"]
        self.run_variants = pack["run_variants"]
        self.over_complete_templates = pack["over_complete_templates"]
        return True, f"Commentary language set to {lang}"

    def _score_phrase(self, runs: int, wickets: int) -> str:
        try:
            wk = int(wickets)
        except Exception:
            wk = wickets
        if self.language_code == "hi":
            wk_text = "0" if wk == 0 else str(wk)
            return f"{wk_text} विकेट पर {runs}"
        wk_text = "None" if wk == 0 else str(wk)
        return f"{wk_text} for {runs}"

    def _safe_format(self, template: str, **values) -> str:
        text = str(template or "")
        try:
            text = text.format(**values)
        except Exception:
            pass
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(r"\s+([.,;:!?])", r"\1", text)
        return text

    def _toss_summary(self, current: CommentaryState) -> str:
        winner = str(current.toss_winner or "").strip()
        decision = str(current.toss_decision or "").strip().lower()
        if decision in {"bowl", "bowling"}:
            decision = "field"
        if winner:
            self._known_toss_winner = winner
        elif self._known_toss_winner:
            winner = self._known_toss_winner
        if decision:
            self._known_toss_decision = decision
        elif self._known_toss_decision:
            decision = self._known_toss_decision
        if self.language_code == "hi":
            decision_hi = {
                "bat": "पहले बल्लेबाज़ी",
                "field": "पहले गेंदबाज़ी",
            }.get(decision, decision)
            if winner and decision_hi:
                return f"{winner} ने टॉस जीता और {decision_hi} चुना।"
            if winner:
                return f"{winner} ने टॉस जीता।"
            if decision_hi:
                return f"टॉस का फैसला: {decision_hi}।"
            return ""
        if winner and decision:
            return f"{winner} won the toss and elected to {decision}."
        if winner:
            return f"{winner} won the toss."
        if decision:
            return f"Toss decision: {decision}."
        return ""

    def _wicket_detail_from_event(self, text: str) -> str:
        t = re.sub(r"\s+", " ", str(text or "")).strip()
        if not t:
            return ""
        lower = t.lower()
        # Ignore pure run-scoring summaries.
        if ("made" in lower and "run" in lower) or "hit a four" in lower or "hit a six" in lower:
            return ""

        # Trim common wicket prefixes to keep speech concise.
        t = re.sub(r"^\s*wicket[:\-\s]*", "", t, flags=re.IGNORECASE).strip()
        t = re.sub(r"^\s*dismissal[:\-\s]*", "", t, flags=re.IGNORECASE).strip()
        t = re.sub(r"^\s*out[:\-\s]*", "", t, flags=re.IGNORECASE).strip()
        if not t:
            return ""

        # Keep it short for fast speech.
        if len(t) > 100:
            t = t[:100].rsplit(" ", 1)[0].strip()
        if t and not t.endswith("."):
            t += "."
        return t

    def _prepend_intro_once(self, line: str, intro: str) -> str:
        base = re.sub(r"\s+", " ", str(line or "")).strip()
        prefix = re.sub(r"\s+", " ", str(intro or "")).strip()
        if not prefix:
            return base
        if not base:
            return prefix
        if base.lower().startswith(prefix.lower()):
            return base
        return f"{prefix} {base}".strip()

    def _infer_dismissed_batter(self, prev: CommentaryState, current: CommentaryState):
        prev_scores = {}
        if str(prev.striker or "").strip():
            prev_scores[str(prev.striker).strip()] = int(prev.striker_runs or 0)
        if str(prev.non_striker or "").strip():
            prev_scores[str(prev.non_striker).strip()] = int(prev.non_striker_runs or 0)
        if not prev_scores:
            return "", 0

        cur_names = set()
        if str(current.striker or "").strip():
            cur_names.add(str(current.striker).strip())
        if str(current.non_striker or "").strip():
            cur_names.add(str(current.non_striker).strip())

        removed = [name for name in prev_scores.keys() if name not in cur_names]
        if removed:
            preferred = str(current.latest_event_batter or "").strip()
            if preferred in removed:
                name = preferred
            else:
                name = removed[0]
            return name, int(prev_scores.get(name, 0))

        fallback_name = str(current.latest_event_batter or "").strip()
        if fallback_name and fallback_name in prev_scores:
            return fallback_name, int(prev_scores.get(fallback_name, 0))
        return "", 0

    def _infer_new_batsman_name(self, prev: CommentaryState, current: CommentaryState, dismissed_name: str = "") -> str:
        prev_names = set()
        for nm in (str(prev.striker or "").strip(), str(prev.non_striker or "").strip()):
            if nm:
                prev_names.add(nm.lower())
        dismissed_key = str(dismissed_name or "").strip().lower()
        for nm in (str(current.striker or "").strip(), str(current.non_striker or "").strip()):
            if not nm:
                continue
            key = nm.lower()
            if key in prev_names:
                continue
            if dismissed_key and key == dismissed_key:
                continue
            return nm
        return ""

    def _dismissal_mode_from_text(self, text: str) -> str:
        t = re.sub(r"\s+", " ", str(text or "")).strip().lower()
        if not t or t in {"wicket", "dismissal type"}:
            return ""
        if "leg before wicket" in t:
            return "lbw"

        mode_map = [
            ("run out", "run out"),
            ("stumped", "stumped"),
            ("lbw", "lbw"),
            ("hit wicket", "hit wicket"),
            ("obstructing the field", "obstructing the field"),
            ("retired hurt", "retired hurt"),
            ("retired out", "retired out"),
            ("timed out", "timed out"),
            ("caught and bowled", "caught and bowled"),
            ("caught", "caught"),
            ("bowled", "bowled"),
        ]
        for token, label in mode_map:
            if token in t:
                return label
        return ""

    def _dismissal_phrase_from_scorecard(self, dismissal_text: str, fallback_bowler: str = "") -> str:
        raw = re.sub(r"\s+", " ", str(dismissal_text or "")).strip()
        if not raw:
            return ""
        t = raw.lower()
        if "not out" in t or t in {"wicket", "dismissal type"}:
            return ""

        # Common scorecard shorthand: "b Bowler Name"
        m = re.match(r"^b\s+(.+)$", raw, re.IGNORECASE)
        if m:
            return f"bowled by {self._short_surname(m.group(1).strip())}"

        # Natural event text: "... was bowled by Bowler"
        m = re.match(r"^.+?\s+was\s+bowled\s+by\s+(.+)$", raw, re.IGNORECASE)
        if m:
            return f"bowled by {self._short_surname(m.group(1).strip())}"

        # Natural event text: "... was caught by Fielder"
        m = re.match(r"^.+?\s+was\s+caught\s+by\s+(.+)$", raw, re.IGNORECASE)
        if m:
            return f"caught by {self._short_surname(m.group(1).strip())}"

        # Natural event text: "... was out leg before wicket"
        if re.match(r"^.+?\s+was\s+out\s+leg\s+before\s+wicket$", raw, re.IGNORECASE):
            bowler_short = self._short_surname(fallback_bowler) if fallback_bowler else ""
            if bowler_short:
                return f"lbw to {bowler_short}"
            return "lbw"

        # Natural event text: "... was run out" / "... was run out by Fielder"
        m = re.match(r"^.+?\s+was\s+run\s+out(?:\s+by\s+(.+))?$", raw, re.IGNORECASE)
        if m:
            fielder = str(m.group(1) or "").strip()
            if fielder:
                return f"run out by {self._short_surname(fielder)}"
            return "run out"

        # Natural event text: "... was stumped by Keeper"
        m = re.match(r"^.+?\s+was\s+stumped\s+by\s+(.+)$", raw, re.IGNORECASE)
        if m:
            return f"stumped by {self._short_surname(m.group(1).strip())}"

        # "c Fielder b Bowler"
        m = re.match(r"^c(?:\s+and\s+b)?\s+(.+?)\s+b\s+(.+)$", raw, re.IGNORECASE)
        if m:
            fielder = self._short_surname(m.group(1).strip())
            bowler = self._short_surname(m.group(2).strip())
            return f"caught by {fielder}, bowled by {bowler}"

        # "lbw b Bowler"
        m = re.match(r"^lbw\s+b\s+(.+)$", raw, re.IGNORECASE)
        if m:
            return f"lbw to {self._short_surname(m.group(1).strip())}"

        # "st Keeper b Bowler"
        m = re.match(r"^st\s+(.+?)\s+b\s+(.+)$", raw, re.IGNORECASE)
        if m:
            keeper = self._short_surname(m.group(1).strip())
            bowler = self._short_surname(m.group(2).strip())
            return f"stumped by {keeper}, bowled by {bowler}"

        if re.search(r"\brun out\b", t):
            return "run out"
        if re.search(r"\bhit wicket\b", t):
            return "hit wicket"
        if re.search(r"\bobstructing the field\b", t):
            return "obstructing the field"
        if re.search(r"\btimed out\b", t):
            return "timed out"
        if re.search(r"\bretired hurt\b", t):
            return "retired hurt"
        if re.search(r"\bretired out\b", t):
            return "retired out"

        mode = self._dismissal_mode_from_text(raw)
        if mode == "bowled":
            bowler_short = self._short_surname(fallback_bowler) if fallback_bowler else ""
            if bowler_short:
                return f"bowled by {bowler_short}"
            return "bowled"
        if mode:
            return mode
        return ""

    def _to_hindi_dismissal_phrase(self, phrase: str) -> str:
        p = re.sub(r"\s+", " ", str(phrase or "")).strip()
        if not p:
            return ""
        low = p.lower()
        m = re.match(r"^caught by (.+), bowled by (.+)$", low, re.IGNORECASE)
        if m:
            fielder = self._short_surname(m.group(1).strip())
            bowler = self._short_surname(m.group(2).strip())
            return f"{fielder} के कैच पर {bowler} की गेंद पर आउट"
        m = re.match(r"^caught by (.+)$", low, re.IGNORECASE)
        if m:
            fielder = self._short_surname(m.group(1).strip())
            return f"{fielder} के कैच पर आउट"
        m = re.match(r"^bowled by (.+)$", low, re.IGNORECASE)
        if m:
            bowler = self._short_surname(m.group(1).strip())
            return f"{bowler} ने बोल्ड किया"
        m = re.match(r"^lbw to (.+)$", low, re.IGNORECASE)
        if m:
            bowler = self._short_surname(m.group(1).strip())
            return f"{bowler} की गेंद पर एलबीडब्ल्यू"
        m = re.match(r"^run out by (.+)$", low, re.IGNORECASE)
        if m:
            fielder = self._short_surname(m.group(1).strip())
            return f"{fielder} के थ्रो पर रन आउट"
        m = re.match(r"^stumped by (.+), bowled by (.+)$", low, re.IGNORECASE)
        if m:
            keeper = self._short_surname(m.group(1).strip())
            bowler = self._short_surname(m.group(2).strip())
            return f"{keeper} ने स्टंप किया, गेंदबाज़ {bowler}"
        m = re.match(r"^stumped by (.+)$", low, re.IGNORECASE)
        if m:
            keeper = self._short_surname(m.group(1).strip())
            return f"{keeper} ने स्टंप किया"
        mode_map = {
            "run out": "रन आउट",
            "stumped": "स्टंप आउट",
            "lbw": "एलबीडब्ल्यू",
            "hit wicket": "हिट विकेट",
            "obstructing the field": "फील्ड में बाधा",
            "retired hurt": "रिटायर्ड हर्ट",
            "retired out": "रिटायर्ड आउट",
            "timed out": "टाइम आउट",
            "caught and bowled": "कैच एंड बोल्ड",
            "caught": "कैच आउट",
            "bowled": "बोल्ड",
        }
        return mode_map.get(low, p)

    def _extract_bowler_wickets_from_line(self, bowler_text: str) -> int:
        text = " ".join(str(bowler_text or "").split())
        if not text:
            return -1
        # Typical shape: "Name 2.2 - 0 - 7 - 2"
        m = re.search(r"-\s*([0-9]+)\s*$", text)
        if not m:
            return -1
        try:
            return int(m.group(1))
        except Exception:
            return -1

    def _compose_wicket_detail(self, prev: CommentaryState, current: CommentaryState) -> str:
        raw_detail = self._wicket_detail_from_event(current.latest_event_text)
        inferred_name, inferred_runs = self._infer_dismissed_batter(prev, current)
        dismissed_name = str(current.latest_dismissal_name or "").strip()
        dismissed_runs = current.latest_dismissal_runs

        prev_names = set()
        for nm in (str(prev.striker or "").strip(), str(prev.non_striker or "").strip()):
            if nm:
                prev_names.add(nm.lower())
        cur_names = set()
        for nm in (str(current.striker or "").strip(), str(current.non_striker or "").strip()):
            if nm:
                cur_names.add(nm.lower())

        dismissed_lower = dismissed_name.lower() if dismissed_name else ""
        dismissed_plausible = bool(
            dismissed_name
            and dismissed_lower in prev_names
            and dismissed_lower not in cur_names
        )
        if not dismissed_plausible:
            dismissed_name = str(inferred_name or "").strip()
            dismissed_runs = inferred_runs
        try:
            dismissed_runs_int = int(dismissed_runs)
        except Exception:
            dismissed_runs_int = -1
        if dismissed_runs_int < 0:
            dismissed_runs = inferred_runs
        dismissed_short = self._short_surname(dismissed_name) if dismissed_name else ""
        bowler_name = self._extract_bowler_name_only(current.bowler)
        bowler_short = self._short_surname(bowler_name) if bowler_name else ""
        prev_bowler_wk = self._extract_bowler_wickets_from_line(prev.bowler)
        cur_bowler_wk = self._extract_bowler_wickets_from_line(current.bowler)
        bowler_credited = bool(
            prev_bowler_wk >= 0 and cur_bowler_wk >= 0 and cur_bowler_wk > prev_bowler_wk
        )
        dismissal_phrase = self._dismissal_phrase_from_scorecard(
            str(current.latest_dismissal_text or raw_detail or current.latest_event_text),
            fallback_bowler=bowler_name,
        )
        dismissal_mode = self._dismissal_mode_from_text(
            str(current.latest_dismissal_text or raw_detail or current.latest_event_text)
        )
        try:
            runs_out = int(dismissed_runs)
        except Exception:
            runs_out = 0

        if dismissed_short:
            if dismissal_phrase:
                if self.language_code == "hi":
                    phrase_hi = self._to_hindi_dismissal_phrase(dismissal_phrase)
                    return f"{dismissed_short} {phrase_hi} {runs_out} रन पर आउट।"
                return f"{dismissed_short} {dismissal_phrase} for {runs_out}."
            if dismissal_mode == "bowled" and bowler_short:
                if self.language_code == "hi":
                    return f"{dismissed_short} {bowler_short} की गेंद पर बोल्ड, {runs_out} रन पर आउट।"
                return f"{dismissed_short} bowled by {bowler_short} for {runs_out}."
            if dismissal_mode:
                if dismissal_mode == "lbw" and bowler_short:
                    if self.language_code == "hi":
                        return f"{dismissed_short} {bowler_short} की गेंद पर एलबीडब्ल्यू, {runs_out} रन पर आउट।"
                    return f"{dismissed_short} lbw to {bowler_short} for {runs_out}."
                non_bowler_modes = {
                    "run out",
                    "caught",
                    "stumped",
                    "retired hurt",
                    "retired out",
                    "timed out",
                    "obstructing the field",
                    "lbw",
                }
                if bowler_short and dismissal_mode not in non_bowler_modes:
                    if self.language_code == "hi":
                        mode_hi = self._to_hindi_dismissal_phrase(dismissal_mode)
                        return f"{dismissed_short} {bowler_short} की गेंद पर {mode_hi}, {runs_out} रन पर आउट।"
                    return f"{dismissed_short} {dismissal_mode} by {bowler_short} for {runs_out}."
                if self.language_code == "hi":
                    mode_hi = self._to_hindi_dismissal_phrase(dismissal_mode)
                    return f"{dismissed_short} {mode_hi} {runs_out} रन पर आउट।"
                return f"{dismissed_short} {dismissal_mode} for {runs_out}."
            # If dismissal mode is unknown, do not assume "bowled" just because
            # the bowler's wicket tally increased (caught/lbw/stumped are also credited).
            if self.language_code == "hi":
                return f"{dismissed_short} {runs_out} रन पर आउट।"
            return f"{dismissed_short} out for {runs_out}."

        if raw_detail:
            if self.language_code == "hi":
                return "विकेट।"
            return raw_detail
        if dismissal_mode == "bowled" and bowler_short:
            if self.language_code == "hi":
                return f"{bowler_short} की गेंद पर बोल्ड।"
            return f"Bowled by {bowler_short}."
        if dismissal_mode:
            if self.language_code == "hi":
                mode_hi = self._to_hindi_dismissal_phrase(dismissal_mode)
                return f"{mode_hi}।"
            return f"{dismissal_mode.capitalize()}."
        if self.language_code == "hi":
            return "विकेट।"
        return ""

    def _compose_retired_detail(self, prev: CommentaryState, current: CommentaryState) -> str:
        text = re.sub(r"\s+", " ", str(current.latest_dismissal_text or current.latest_event_text or "")).strip()
        name = str(current.latest_dismissal_name or "").strip()
        if not name:
            m = re.match(r"^([A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+)\s+retired\b", text, re.IGNORECASE)
            if m:
                name = str(m.group(1) or "").strip()
        short = self._short_surname(name) if name else "Batter"
        retired_not_out = bool(re.search(r"\bretired\s+not\s+out\b", text, re.IGNORECASE))
        if self.language_code == "hi":
            if retired_not_out:
                return f"{short} रिटायर्ड नॉट आउट"
            return f"{short} रिटायर्ड आउट"
        if retired_not_out:
            return f"{short} retired not out"
        return f"{short} retired out"

    def _build_pending_phrase(self, current: CommentaryState, template_key: str) -> str:
        template = self.event_templates.get(template_key, "Waiting for first ball.")
        toss_summary = self._toss_summary(current)
        if template_key in {"pending_start", "pending_repeat"} and not toss_summary:
            if self.language_code == "hi":
                return "टॉस के नतीजे का इंतज़ार है।"
            return "Waiting for the outcome of the toss."
        line = self._safe_format(
            template,
            toss_summary=toss_summary,
            toss_winner=str(current.toss_winner or "").strip(),
            toss_decision=str(current.toss_decision or "").strip().lower(),
        )
        if not line:
            line = "Waiting for first ball."
        return line

    def _opening_batters_pair_key(self, current: CommentaryState) -> str:
        striker = str(current.striker or "").strip()
        non_striker = str(current.non_striker or "").strip()
        if not striker or not non_striker:
            return ""
        if striker.lower() == non_striker.lower():
            return ""
        team = str(current.batting_team or "").strip().lower()
        pair = sorted([striker.lower(), non_striker.lower()])
        return f"{team}|{pair[0]}|{pair[1]}"

    def _build_opening_batters_phrase(self, current: CommentaryState, mark_spoken: bool = False) -> str:
        # Avoid announcing "opening batters" when we reconnect mid-innings and
        # scorer DOM does not expose overs.
        if int(current.runs or 0) > 0 or int(current.wickets or 0) > 0:
            return ""
        over_no = self._whole_over(current.overs)
        if over_no is not None and over_no > 0:
            return ""
        key = self._opening_batters_pair_key(current)
        if not key or key == self._last_opening_batters_key:
            return ""
        striker = str(current.striker or "").strip()
        non_striker = str(current.non_striker or "").strip()
        line = self._safe_format(
            self.event_templates.get("opening_batters", "Opening batters are {striker} and {non_striker}."),
            striker=striker,
            non_striker=non_striker,
        )
        if mark_spoken:
            self._last_opening_batters_key = key
        return line

    def _reset_innings_bowler_intro(self) -> None:
        self._innings_opening_bowler_name = ""
        self._innings_opening_bowler_announced = False
        self._last_first_innings_overs_left_key = ""
        self._over_bowler_history = {}
        self._last_bowler_by_end = {0: "", 1: ""}
        self._bowler_completed_overs = {}
        self._pending_bowler_intro = None
        self._last_start_over_bowler_key = ""

    def _extract_bowler_name_only(self, bowler_text: str) -> str:
        name, _ = self._extract_bowler_name_and_over_no(bowler_text)
        return str(name or "").strip()

    def _maybe_opening_bowler_intro(self, current: CommentaryState) -> str:
        if self._innings_opening_bowler_announced:
            return ""
        # Avoid announcing "first over" when reconnecting mid-innings.
        if int(current.runs or 0) > 0 or int(current.wickets or 0) > 0:
            return ""
        over_text = str(current.overs or "").strip()
        over_no = self._whole_over(over_text)
        completed, ball = self._over_parts(over_text)
        # Opening-bowler intro is pre-ball only; suppress once the over has started.
        if completed is not None and completed == 0 and int(ball or 0) > 0:
            return ""
        if over_no is not None and over_no > 0:
            return ""
        bowler_name = self._extract_bowler_name_only(current.bowler)
        if not bowler_name:
            return ""
        self._innings_opening_bowler_announced = True
        self._innings_opening_bowler_name = bowler_name
        self._over_bowler_history[0] = bowler_name
        use_zero_template = over_text in {"0", "0.0"}
        template = (
            self.event_templates.get("first_over_bowler_zero", "New bowler, {bowler_name} to bowl.")
            if use_zero_template
            else self.event_templates.get("first_over_bowler", "{bowler_name} to Bowl the First over.")
        )
        return self._safe_format(
            template,
            bowler_name=bowler_name,
            who=bowler_name,
        )

    def _build_live_start_phrase(self, current: CommentaryState) -> str:
        score_text = self._score_phrase(current.runs, current.wickets)
        toss_summary = self._toss_summary(current)
        base = self._safe_format(
            self.event_templates.get("live_start", "Play underway. {score}."),
            score=score_text,
            toss_summary=toss_summary,
            batting_team=str(current.batting_team or "").strip(),
        )
        opener_line = self._build_opening_batters_phrase(current, mark_spoken=True)
        if opener_line:
            base = f"{base.rstrip()} {opener_line}".strip()
        opening = self._maybe_opening_bowler_intro(current)
        if opening:
            return f"{base.rstrip()} {opening}".strip()
        return base

    def _build_end_innings_phrase(self, state: CommentaryState) -> str:
        team_name = str(state.batting_team or "").strip() or "Batting side"
        return self._safe_format(
            self.event_templates.get("end_innings", "End of {team_name} innings. Total is {total}."),
            team_name=team_name,
            total=int(state.runs or 0),
            score=self._score_phrase(state.runs, state.wickets),
        )

    def _result_label_for_voice(self, result_label: str) -> str:
        text = re.sub(r"\s+", " ", str(result_label or "")).strip().rstrip(".")
        if not text:
            return ""
        text = re.sub(r"\bwon by\b", "win by", text, flags=re.IGNORECASE)
        return text

    def _game_end_key(self, state: CommentaryState) -> str:
        result = str(state.result_label or "").strip().lower()
        status = str(state.game_status or "").strip().upper()
        team = str(state.batting_team or "").strip().lower()
        try:
            runs = int(state.runs or 0)
        except Exception:
            runs = 0
        try:
            wk = int(state.wickets or 0)
        except Exception:
            wk = 0
        return f"{status}|{result}|{team}|{runs}|{wk}"

    def _build_game_end_phrase(self, state: CommentaryState) -> str:
        result = self._result_label_for_voice(state.result_label)
        if result:
            return self._safe_format(
                self.event_templates.get("game_end", "End of the game. {result}."),
                result=result,
                score=self._score_phrase(state.runs, state.wickets),
            )
        return self._safe_format(
            "End of the game. Final score {score}.",
            score=self._score_phrase(state.runs, state.wickets),
        )

    def _end_innings_key(self, state: CommentaryState) -> str:
        team_name = str(state.batting_team or "").strip().lower()
        try:
            runs = int(state.runs or 0)
        except Exception:
            runs = 0
        try:
            wk = int(state.wickets or 0)
        except Exception:
            wk = 0
        return f"{team_name}|{runs}|{wk}"

    def _is_live_status(self, status: str) -> bool:
        s = str(status or "").strip().upper()
        return s in {"LIVE", "IN_PROGRESS", "IN PROGRESS"}

    def _is_final_status(self, status: str) -> bool:
        s = str(status or "").strip().upper()
        return any(token in s for token in ("FINAL", "COMPLETE", "ABANDONED", "CANCELLED", "CANCELED"))

    def _is_pre_live_status(self, status: str) -> bool:
        s = str(status or "").strip().upper()
        if self._is_live_status(s) or self._is_final_status(s):
            return False
        # Treat unknown/blank as pre-live so toss/pending prompts can still run.
        return s in {"", "PENDING", "SCHEDULED", "NOT_STARTED", "PRE_GAME", "PRE-GAME"}

    def _overs_value(self, over_text: str) -> float:
        text = str(over_text or "").strip()
        if not text or text == "-":
            return 0.0
        try:
            return float(text)
        except Exception:
            return 0.0

    def _state_looks_live(self, state: CommentaryState) -> bool:
        if state is None:
            return False
        status = str(state.game_status or "").strip().upper()
        if self._is_final_status(status):
            return False
        if self._is_live_status(status):
            return True
        # Fallback for flaky/blank status coming from scorer-session extraction.
        over_text = str(state.overs or "").strip()
        if self._overs_value(over_text) > 0.0:
            return True
        # Treat explicit 0.0 as live start context.
        if over_text in {"0.0", "0"}:
            return True
        if int(state.runs or 0) > 0 or int(state.wickets or 0) > 0:
            return True
        return False

    def _has_first_ball_started(self, state: CommentaryState) -> bool:
        if state is None:
            return False
        if self._overs_value(str(state.overs or "").strip()) > 0.0:
            return True
        if int(state.runs or 0) > 0 or int(state.wickets or 0) > 0:
            return True
        return False

    def _extract_bowler_name_and_over_no(self, bowler_text: str):
        text = " ".join(str(bowler_text or "").split())
        if not text:
            return "", ""
        match = re.match(r"^(.*?)\s+([0-9]+(?:\.[0-9]+)?)\s*-\s*", text)
        if not match:
            # Fallback for plain-name values (e.g. extracted from Events lines).
            if re.match(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+$", text):
                return text, ""
            return "", ""
        name = match.group(1).strip()
        over_raw = match.group(2).strip()
        over_no = ""
        try:
            over_val = float(over_raw)
            if abs(over_val - round(over_val)) < 1e-9:
                over_no = str(int(round(over_val)))
            else:
                over_no = str(int(over_val))
        except Exception:
            over_no = ""
        return name, over_no

    def _extract_bowler_name_and_over_parts(self, bowler_text: str):
        text = " ".join(str(bowler_text or "").split())
        if not text:
            return "", None, None
        match = re.match(r"^(.*?)\s+([0-9]+(?:\.[0-9]+)?)\s*-\s*", text)
        if not match:
            if re.match(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+$", text):
                return text, None, None
            return "", None, None
        name = str(match.group(1) or "").strip()
        token = str(match.group(2) or "").strip()
        completed = None
        ball = None
        try:
            if "." in token:
                left, right = token.split(".", 1)
                completed = int(left)
                ball = int(right)
            else:
                completed = int(float(token))
                ball = 0
        except Exception:
            completed = None
            ball = None
        return name, completed, ball

    def _previous_same_end_bowler_name(self, current_over_no: int) -> str:
        if not self._over_bowler_history:
            return ""
        prior = ""
        for over_no in sorted(self._over_bowler_history.keys(), reverse=True):
            try:
                ov = int(over_no)
            except Exception:
                continue
            if ov >= int(current_over_no):
                continue
            if (int(current_over_no) - ov) % 2 != 0:
                continue
            prior = str(self._over_bowler_history.get(ov) or "").strip()
            if prior:
                break
        return prior

    def _compose_over_complete_line(
        self,
        current: CommentaryState,
        over_num: str,
        maiden_over: bool,
        bowler_change_line: str = "",
    ) -> str:
        line = self._build_over_complete_phrase(current, over_num, maiden_over=maiden_over)
        prefix = str(bowler_change_line or "").strip()
        if prefix:
            line = f"{line.rstrip()} {prefix.lstrip()}".strip()
        self._mark_boundary_score_snapshot(current)
        return line

    def _boundary_score_context(self, current: CommentaryState) -> str:
        return "|".join(
            [
                str(current.batting_team or "").strip().lower(),
                str(current.bowling_team or "").strip().lower(),
                str(int(current.target_total or 0)),
                str(float(current.over_limit or 0.0)),
            ]
        )

    def _is_maiden_by_boundary_score(self, current: CommentaryState) -> bool:
        ctx = self._boundary_score_context(current)
        if not ctx or ctx != str(self._last_boundary_score_ctx or ""):
            return False
        if self._last_boundary_runs is None or self._last_boundary_wk is None:
            return False
        try:
            return int(current.runs or 0) == int(self._last_boundary_runs) and int(current.wickets or 0) == int(
                self._last_boundary_wk
            )
        except Exception:
            return False

    def _mark_boundary_score_snapshot(self, current: CommentaryState) -> None:
        self._last_boundary_score_ctx = self._boundary_score_context(current)
        try:
            self._last_boundary_runs = int(current.runs or 0)
        except Exception:
            self._last_boundary_runs = 0
        try:
            self._last_boundary_wk = int(current.wickets or 0)
        except Exception:
            self._last_boundary_wk = 0

    def _build_over_boundary_keys(
        self,
        current: CommentaryState,
        trigger_source: str,
        incoming_bowler: str = "",
    ):
        innings_ctx = "|".join(
            [
                str(current.batting_team or "").strip().lower(),
                str(current.bowling_team or "").strip().lower(),
                str(int(current.target_total or 0)),
                str(float(current.over_limit or 0.0)),
            ]
        )
        score_ctx = f"{int(current.runs or 0)}/{int(current.wickets or 0)}"
        incoming = str(incoming_bowler or "").strip()
        if not incoming:
            incoming, _ = self._extract_bowler_name_and_over_no(current.bowler)
            incoming = str(incoming or "").strip()
        incoming_key = incoming.lower()
        src = str(trigger_source or "").strip() or "unknown"
        key = f"{innings_ctx}|{score_ctx}|{src}|{incoming_key}"
        core = f"{innings_ctx}|{score_ctx}|{incoming_key}"
        return key, core, src

    def _claim_over_boundary(
        self,
        current: CommentaryState,
        trigger_source: str,
        incoming_bowler: str = "",
    ) -> bool:
        key, core, src = self._build_over_boundary_keys(current, trigger_source, incoming_bowler)
        if key and key == self._last_over_boundary_key:
            return False
        if core and core == self._last_over_boundary_core:
            return False
        self._last_over_boundary_key = key
        self._last_over_boundary_core = core
        self._last_over_boundary_source = src
        self._awaiting_over_start_after_boundary = True
        return True

    def _to_ordinal_word(self, number_text: str) -> str:
        text = str(number_text or "").strip()
        try:
            n = int(float(text))
        except Exception:
            return text
        if n <= 0:
            return text
        words_1_19 = {
            1: "first",
            2: "second",
            3: "third",
            4: "fourth",
            5: "fifth",
            6: "sixth",
            7: "seventh",
            8: "eighth",
            9: "ninth",
            10: "tenth",
            11: "eleventh",
            12: "twelfth",
            13: "thirteenth",
            14: "fourteenth",
            15: "fifteenth",
            16: "sixteenth",
            17: "seventeenth",
            18: "eighteenth",
            19: "nineteenth",
        }
        if n in words_1_19:
            return words_1_19[n]

        tens_cardinal = {
            20: "twenty",
            30: "thirty",
            40: "forty",
            50: "fifty",
            60: "sixty",
            70: "seventy",
            80: "eighty",
            90: "ninety",
        }
        tens_ordinal = {
            20: "twentieth",
            30: "thirtieth",
            40: "fortieth",
            50: "fiftieth",
            60: "sixtieth",
            70: "seventieth",
            80: "eightieth",
            90: "ninetieth",
        }
        if n < 100:
            tens = (n // 10) * 10
            ones = n % 10
            if ones == 0:
                return tens_ordinal.get(tens, f"{n}th")
            return f"{tens_cardinal.get(tens, str(tens))}-{words_1_19.get(ones, str(ones))}"
        # Over limits are usually <= 20; keep graceful fallback for larger values.
        suffix = "th"
        if n % 100 not in {11, 12, 13}:
            if n % 10 == 1:
                suffix = "st"
            elif n % 10 == 2:
                suffix = "nd"
            elif n % 10 == 3:
                suffix = "rd"
        return f"{n}{suffix}"

    def _infer_bowler_spell_over_no(self, bowler_name: str, current_over_no: int, reported_over_no: str = "") -> int:
        name = str(bowler_name or "").strip().lower()
        if not name:
            return 1
        completed_from_history = 0
        try:
            completed_from_history = int(self._bowler_completed_overs.get(name, 0) or 0)
        except Exception:
            completed_from_history = 0
        try:
            rep = int(float(str(reported_over_no or "").strip()))
            if rep >= 0:
                return max(rep + 1, completed_from_history + 1)
        except Exception:
            pass

        prior_count = 0
        for over_no, over_bowler in self._over_bowler_history.items():
            try:
                ov = int(over_no)
            except Exception:
                continue
            if ov >= int(current_over_no):
                continue
            if str(over_bowler or "").strip().lower() == name:
                prior_count += 1
        return max(1, completed_from_history + 1, prior_count + 1)

    def _format_rate_for_voice(self, value) -> str:
        try:
            text = f"{float(value):.2f}".rstrip("0").rstrip(".")
            return text or "0"
        except Exception:
            return str(value or "0")

    def _format_break_name(self, value: str) -> str:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if not text:
            return ""
        if text.upper() == text:
            return text.title()
        return text

    def _first_innings_overs_left_phrase(self, current: CommentaryState, over_no: int):
        try:
            limit = float(current.over_limit or 0.0)
        except Exception:
            limit = 0.0
        if limit <= 0 or over_no <= 0:
            return ""
        # Only first innings (no chase target set yet).
        if int(current.target_total or 0) > 0:
            return ""

        # "Around 66%" checkpoint: fire once when we reach/past 2/3 of over limit.
        threshold = max(1, int(limit * (2.0 / 3.0)))
        if over_no < threshold:
            return ""

        overs_left = int(max(0, int(limit) - int(over_no)))
        if overs_left <= 0:
            return ""

        innings_ctx = "|".join(
            [
                str(current.batting_team or "").strip().lower(),
                str(current.bowling_team or "").strip().lower(),
                str(int(current.target_total or 0)),
                str(int(limit)),
                str(threshold),
            ]
        )
        if innings_ctx and innings_ctx == self._last_first_innings_overs_left_key:
            return ""
        self._last_first_innings_overs_left_key = innings_ctx

        if self.language_code == "hi":
            if overs_left == 1:
                return "पहली पारी में 1 ओवर बाकी है।"
            return f"पहली पारी में {overs_left} ओवर बाकी हैं।"
        if overs_left == 1:
            return "1 over left in the first innings."
        return f"{overs_left} overs left in the first innings."

    def _break_voice_phrase(self, value: str) -> str:
        raw = re.sub(r"\s+", " ", str(value or "")).strip()
        if not raw:
            return ""
        key = raw.upper()
        if self.language_code == "hi":
            hi_map = {
                "DRINKS": "ड्रिंक्स ब्रेक लिया जा रहा है।",
                "DRINKS BREAK": "ड्रिंक्स ब्रेक लिया जा रहा है।",
                "RAIN DELAY": "बारिश के कारण खेल रुका है।",
                "LUNCH": "लंच ब्रेक चल रहा है।",
                "TEA": "टी ब्रेक चल रहा है।",
                "INNINGS BREAK": "पारी के बीच ब्रेक है।",
                "STUMPS": "दिन का खेल समाप्त।",
                "BAD LIGHT": "खराब रोशनी के कारण खेल रुका है।",
                "INJURY": "चोट के कारण खेल रुका है।",
                "BREAK": "खेल में ब्रेक है।",
            }
            return hi_map.get(key, f"खेल में ब्रेक - {self._format_break_name(raw)}।")

        en_map = {
            "DRINKS": "Drinks are being taken.",
            "DRINKS BREAK": "Drinks are being taken.",
            "RAIN DELAY": "Rain delay.",
            "LUNCH": "Lunch break.",
            "TEA": "Tea break.",
            "INNINGS BREAK": "Innings break.",
            "STUMPS": "Stumps.",
            "BAD LIGHT": "Play stopped due to bad light.",
            "INJURY": "Play stopped due to injury.",
            "BREAK": "Break in the game.",
        }
        return en_map.get(key, f"Break in the game - {self._format_break_name(raw)}.")

    def _parse_bowler_figures(self, bowler_text: str):
        text = " ".join(str(bowler_text or "").split())
        m = re.match(
            r"^(?P<name>.*?)\s+(?P<overs>\d+(?:\.\d+)?)\s*-\s*(?P<maidens>\d+)\s*-\s*(?P<runs>\d+)\s*-\s*(?P<wk>\d+)\s*$",
            text,
        )
        if not m:
            return None
        try:
            return {
                "name": str(m.group("name") or "").strip().lower(),
                "overs": float(m.group("overs")),
                "maidens": int(m.group("maidens")),
                "runs": int(m.group("runs")),
                "wickets": int(m.group("wk")),
            }
        except Exception:
            return None

    def _maiden_from_bowler_figures(self, prev: CommentaryState, current: CommentaryState) -> bool:
        prev_fig = self._parse_bowler_figures(getattr(prev, "bowler", ""))
        cur_fig = self._parse_bowler_figures(getattr(current, "bowler", ""))
        if not prev_fig or not cur_fig:
            return False
        prev_name = str(prev_fig.get("name") or "").strip().lower()
        cur_name = str(cur_fig.get("name") or "").strip().lower()
        if not prev_name or prev_name != cur_name:
            return False
        try:
            return int(cur_fig.get("maidens", 0)) > int(prev_fig.get("maidens", 0))
        except Exception:
            return False

    def _is_maiden_over(
        self,
        prev: CommentaryState,
        current: CommentaryState,
        over_incremented: bool,
        runs_delta: int,
        wickets_delta: int,
    ) -> bool:
        if not over_incremented:
            return False
        # Strict requirement: six dot balls, no extras, no wickets.
        return runs_delta == 0 and wickets_delta == 0

    def _build_over_complete_phrase(self, current: CommentaryState, over_num: str, maiden_over: bool = False) -> str:
        score = self._score_phrase(current.runs, current.wickets)
        score_with_context = score
        crr_call = ""
        rrr_call = ""
        try:
            over_no = int(str(over_num or "").strip())
        except Exception:
            over_no = None
        if over_no and over_no % 3 == 0:
            team = str(current.batting_team or "").strip()
            if team:
                score_with_context = f"{team} are {score}"
        is_second_innings = int(current.target_total or 0) > 0
        if over_no and over_no > 0:
            try:
                crr_val = float(current.runs) / float(over_no)
            except Exception:
                crr_val = None

            if is_second_innings and over_no % 3 == 0:
                if crr_val is not None:
                    crr_call = f"Current run rate is {self._format_rate_for_voice(crr_val)}."
                try:
                    limit = float(current.over_limit or 0.0)
                except Exception:
                    limit = 0.0
                if limit > float(over_no):
                    runs_needed = max(float(current.target_total) - float(current.runs), 0.0)
                    rem_overs = limit - float(over_no)
                    if rem_overs > 0:
                        rrr_val = runs_needed / rem_overs
                        rrr_call = f"Required run rate is {self._format_rate_for_voice(rrr_val)}."
            elif over_no % 5 == 0:
                # First innings cadence (and fallback cadence when not in second innings).
                if crr_val is not None:
                    crr_call = f"Run rate is {self._format_rate_for_voice(crr_val)}."
        bowler_name, bowler_over_no = self._extract_bowler_name_and_over_no(current.bowler)
        bowler_over_no_int = None
        try:
            bowler_over_no_int = int(float(str(bowler_over_no or "").strip()))
        except Exception:
            bowler_over_no_int = None
        over_ordinal = self._to_ordinal_word(over_num)
        bowler_over_ordinal = self._to_ordinal_word(bowler_over_no)
        over_num_voice = over_ordinal or over_num
        bowler_over_no_voice = bowler_over_ordinal or bowler_over_no
        format_values = {
            "score_context": score_with_context,
            "crr_call": crr_call,
            "over_num": over_num_voice,
            "over_num_cardinal": over_num,
            "over_ordinal": over_ordinal,
            "bowler_name": bowler_name,
            "bowler_over_no": bowler_over_no_voice,
            "bowler_over_no_cardinal": bowler_over_no,
            "bowler_over_ordinal": bowler_over_ordinal,
        }
        options = []
        for key, template in list(self.over_complete_templates):
            if key == "over_num_done" and not over_num:
                continue
            if key == "bowler_over_end" and (
                not (bowler_name and bowler_over_no)
                or not over_num
                or bowler_over_no_int is None
                or bowler_over_no_int <= 0
            ):
                continue
            try:
                line = str(template).format(**format_values)
            except Exception:
                continue
            options.append((key, line))
        if not options:
            options = [("over_complete_fallback", f"Over complete. {score_with_context}.")]

        bowler_option = next((opt for opt in options if opt[0] == "bowler_over_end"), None)

        candidates = [option for option in options if option[0] != self._last_over_complete_key]
        pool = candidates if candidates else options
        key = ""
        line = ""

        # Weight bowler-specific end-of-over phrasing to ~70% when available,
        # while still rotating to other variants for listener variety.
        if bowler_option and pool and bowler_option[0] != self._last_over_complete_key:
            non_bowler_pool = [option for option in pool if option[0] != bowler_option[0]]
            if random.random() < 0.7:
                key, line = bowler_option
            elif non_bowler_pool:
                key, line = random.choice(non_bowler_pool)
            else:
                key, line = bowler_option
        else:
            key, line = random.choice(pool)

        if crr_call and "run rate is" not in str(line).lower():
            line = f"{line.rstrip()} {crr_call}"
        if rrr_call and "required run rate is" not in str(line).lower():
            line = f"{line.rstrip()} {rrr_call}"
        if over_no is not None:
            overs_left_call = self._first_innings_overs_left_phrase(current, int(over_no))
            if overs_left_call:
                line = f"{line.rstrip()} {overs_left_call}".strip()
        if maiden_over:
            maiden_prefix = str(self.event_templates.get("maiden_over") or "Maiden over.").strip()
            if maiden_prefix:
                line = f"{maiden_prefix.rstrip()} {line.lstrip()}".strip()
        self._last_over_complete_key = key
        return line

    def _whole_over(self, over_text: str):
        text = str(over_text or "").strip()
        if not text or text == "-":
            return None
        try:
            return int(float(text))
        except Exception:
            return None

    def _over_parts(self, over_text: str):
        text = str(over_text or "").strip()
        if not text or text == "-":
            return None, None
        m = re.match(r"^(\d+)(?:\.(\d+))?$", text)
        if not m:
            return None, None
        try:
            completed = int(m.group(1))
        except Exception:
            return None, None
        ball = 0
        if m.group(2) is not None:
            try:
                ball = int(m.group(2))
            except Exception:
                ball = 0
        return completed, ball

    def _event_ball_from_key(self, event_key: str):
        text = str(event_key or "").strip()
        if not text:
            return None
        ball_token = text.split("|", 1)[0].strip()
        m = re.match(r"^(\d+)\.(\d+)$", ball_token)
        if not m:
            return None
        try:
            return int(m.group(1)), int(m.group(2))
        except Exception:
            return None

    def _run_bucket_token(self, runs_delta: int) -> str:
        try:
            n = int(runs_delta)
        except Exception:
            return "other"
        if n in {1, 2, 3, 4, 6}:
            return str(n)
        return "other"

    def _select_run_template(self, runs_delta: int) -> str:
        bucket = self._run_bucket_token(runs_delta)
        base_key = int(bucket) if bucket.isdigit() else bucket
        base_template = self.run_templates.get(base_key, self.run_templates["other"])

        options = [("base", base_template)]
        for variant_key, template in self.run_variants.get(bucket, []):
            options.append((f"var:{variant_key}", str(template)))

        last_key = self._last_run_variant_key.get(bucket, "")
        candidates = [opt for opt in options if opt[0] != last_key]
        pool = candidates if candidates else options
        chosen_key, chosen_template = random.choice(pool)
        self._last_run_variant_key[bucket] = chosen_key
        return str(chosen_template)

    def _format_run_phrase(self, who: str, runs_delta: int, score: str) -> str:
        template = self._select_run_template(runs_delta)
        name = str(who or "").strip()
        tokens = [t for t in re.split(r"\s+", name) if t]
        short_name = tokens[-1] if tokens else "Batter"
        return template.format(who=short_name, runs_delta=runs_delta, score=score)

    def _format_run_phrase_no_score(self, who: str, runs_delta: int) -> str:
        short_name = self._short_surname(who)
        n = int(max(1, runs_delta))
        if n == 1:
            return f"{short_name} takes the single."
        if n == 2:
            return f"{short_name} comes back for two."
        if n == 3:
            return f"{short_name} gets three runs."
        if n == 4:
            return f"Four to {short_name}."
        if n == 6:
            return f"Six to {short_name}."
        return f"{n} runs."

    def _short_surname(self, who: str) -> str:
        name = str(who or "").strip()
        tokens = [t for t in re.split(r"\s+", name) if t]
        return tokens[-1] if tokens else "Batter"

    def _bat_part_phrase(self, batter_runs: int) -> str:
        n = int(max(1, batter_runs))
        if n == 1:
            return "takes the single"
        if n == 2:
            return "comes back for two"
        if n == 3:
            return "gets three runs"
        if n == 4:
            return "hits four"
        if n == 6:
            return "hits six"
        return f"gets {n}"

    def _batter_total_delta(self, prev: CommentaryState, cur: CommentaryState) -> int:
        prev_scores = {}
        if prev.striker:
            prev_scores[prev.striker] = prev.striker_runs
        if prev.non_striker:
            prev_scores[prev.non_striker] = prev.non_striker_runs

        total = 0
        seen = set()
        for name, runs in ((cur.striker, cur.striker_runs), (cur.non_striker, cur.non_striker_runs)):
            nm = str(name or "").strip()
            if not nm or nm in seen:
                continue
            seen.add(nm)
            before = prev_scores.get(nm, runs)
            try:
                delta = int(runs) - int(before)
            except Exception:
                delta = 0
            total += max(0, delta)
        return int(max(0, total))

    def _infer_extra_kind(self, text: str) -> str:
        t = str(text or "").lower()
        if "leg bye" in t:
            return "leg_bye"
        if "no ball" in t or "noball" in t or "no-ball" in t:
            return "no_ball"
        if "wide" in t:
            return "wide"
        if "bye" in t:
            return "bye"
        return ""

    def _format_extras_phrase(self, extras: int, score: str, latest_event_text: str = "") -> str:
        n = max(1, int(extras or 1))
        kind = self._infer_extra_kind(latest_event_text)
        if kind == "wide":
            key = "wide_1" if n == 1 else "wide_other"
            return self.run_templates[key].format(extras=n, score=score)
        if kind == "no_ball" and n == 1:
            return self.run_templates["no_ball_1"].format(score=score)
        if kind == "leg_bye" and n == 1:
            return self.run_templates["leg_bye_1"].format(score=score)
        if kind == "bye" and n == 1:
            return self.run_templates["bye_1"].format(score=score)
        key = "extras_1" if n == 1 else "extras_other"
        return self.run_templates[key].format(extras=n, score=score)

    def _format_mixed_runs_phrase(
        self,
        who: str,
        batter_runs: int,
        extras: int,
        score: str,
        latest_event_text: str = "",
    ) -> str:
        surname = self._short_surname(who)
        bat_part = self._bat_part_phrase(batter_runs)
        extras_n = max(1, int(extras or 1))
        kind = self._infer_extra_kind(latest_event_text)
        if kind == "no_ball" and extras_n == 1:
            return self.run_templates["mixed_no_ball"].format(
                who=surname,
                bat_part=bat_part,
                score=score,
            )
        if kind == "wide":
            extras_part = "Wide" if extras_n == 1 else f"{extras_n} wides"
        elif kind == "leg_bye":
            extras_part = "Leg bye" if extras_n == 1 else f"{extras_n} leg byes"
        elif kind == "bye":
            extras_part = "Bye" if extras_n == 1 else f"{extras_n} byes"
        elif kind == "no_ball":
            extras_part = "No ball extra" if extras_n == 1 else f"{extras_n} no-ball extras"
        else:
            extras_part = "One extra" if extras_n == 1 else f"{extras_n} extras"
        return self.run_templates["mixed_generic"].format(
            extras_part=extras_part,
            who=surname,
            bat_part=bat_part,
            score=score,
        )

    def response_table_rows(self):
        rows = []
        rows.append(
            {
                "id": "event:pending_start",
                "event": "pending_start",
                "variant": "default",
                "response": self.event_templates["pending_start"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:toss_update",
                "event": "toss_update",
                "variant": "on_detected_change",
                "response": self.event_templates["toss_update"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:opening_batters",
                "event": "opening_batters",
                "variant": "when_names_known_pre_live",
                "response": self.event_templates["opening_batters"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:pending_repeat",
                "event": "pending_repeat",
                "variant": "every_30s_until_live",
                "response": self.event_templates["pending_repeat"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:live_start",
                "event": "live_start",
                "variant": "default",
                "response": self.event_templates["live_start"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:innings_change",
                "event": "innings_change",
                "variant": "default",
                "response": self.event_templates["innings_change"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:first_over_bowler",
                "event": "innings_start",
                "variant": "opening_bowler",
                "response": self.event_templates["first_over_bowler"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:first_over_bowler_zero",
                "event": "innings_start",
                "variant": "opening_bowler_over_0_0",
                "response": self.event_templates["first_over_bowler_zero"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:break_update",
                "event": "break",
                "variant": "on_break_detected",
                "response": self.event_templates["break_update"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:game_end",
                "event": "game_end",
                "variant": "result_label",
                "response": self.event_templates["game_end"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:end_innings",
                "event": "end_innings",
                "variant": "default",
                "response": self.event_templates["end_innings"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:maiden_over",
                "event": "over_complete",
                "variant": "maiden_prefix",
                "response": self.event_templates["maiden_over"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:bowler_starts_over",
                "event": "bowler_change",
                "variant": "start_of_spell_over",
                "response": self.event_templates["bowler_starts_over"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:wicket",
                "event": "wicket",
                "variant": "default",
                "response": self.event_templates["wicket"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "event:retired",
                "event": "retired",
                "variant": "default",
                "response": self.event_templates["retired"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:1",
                "event": "runs",
                "variant": "1 run",
                "response": self.run_templates[1],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:2",
                "event": "runs",
                "variant": "2 runs",
                "response": self.run_templates[2],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:3",
                "event": "runs",
                "variant": "3 runs",
                "response": self.run_templates[3],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:4",
                "event": "runs",
                "variant": "4 runs",
                "response": self.run_templates[4],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:6",
                "event": "runs",
                "variant": "6 runs",
                "response": self.run_templates[6],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:other",
                "event": "runs",
                "variant": "other",
                "response": self.run_templates["other"],
                "editable": True,
            }
        )
        for bucket in ("1", "2", "3", "4", "6", "other"):
            for variant_key, template in self.run_variants.get(bucket, []):
                label = f"{bucket} alt: {variant_key}" if bucket != "other" else f"other alt: {variant_key}"
                rows.append(
                    {
                        "id": f"runv:{bucket}:{variant_key}",
                        "event": "runs",
                        "variant": label,
                        "response": template,
                        "editable": True,
                        "deletable": True,
                    }
                )
        rows.append(
            {
                "id": "run:extras_1",
                "event": "extras",
                "variant": "1 extra",
                "response": self.run_templates["extras_1"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:extras_other",
                "event": "extras",
                "variant": "multiple extras",
                "response": self.run_templates["extras_other"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:wide_1",
                "event": "extras",
                "variant": "wide (1)",
                "response": self.run_templates["wide_1"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:wide_other",
                "event": "extras",
                "variant": "wides (n)",
                "response": self.run_templates["wide_other"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:no_ball_1",
                "event": "extras",
                "variant": "no ball (1)",
                "response": self.run_templates["no_ball_1"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:bye_1",
                "event": "extras",
                "variant": "bye (1)",
                "response": self.run_templates["bye_1"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:leg_bye_1",
                "event": "extras",
                "variant": "leg bye (1)",
                "response": self.run_templates["leg_bye_1"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:mixed_no_ball",
                "event": "mixed",
                "variant": "no ball + bat runs",
                "response": self.run_templates["mixed_no_ball"],
                "editable": True,
            }
        )
        rows.append(
            {
                "id": "run:mixed_generic",
                "event": "mixed",
                "variant": "extras + bat runs",
                "response": self.run_templates["mixed_generic"],
                "editable": True,
            }
        )
        for key, template in self.over_complete_templates:
            rows.append(
                {
                    "id": f"over:{key}",
                    "event": "over_complete",
                    "variant": key,
                    "response": template,
                    "editable": True,
                    "deletable": True,
                }
            )
        rows.append(
            {
                "id": "rule:context_rule",
                "event": "over_complete",
                "variant": "context_rule",
                "response": "Every 3rd over: score context becomes '{batting_team} are {score}'.",
                "editable": False,
                "deletable": False,
            }
        )
        rows.append(
            {
                "id": "rule:weighting_rule",
                "event": "over_complete",
                "variant": "weighting_rule",
                "response": "bowler_over_end weighted to ~70% when bowler data is available.",
                "editable": False,
                "deletable": False,
            }
        )
        rows.append(
            {
                "id": "rule:toss_tokens",
                "event": "pending_*",
                "variant": "available_tokens",
                "response": "Tokens: {toss_summary}, {toss_winner}, {toss_decision}",
                "editable": False,
                "deletable": False,
            }
        )
        return rows

    def update_response_template(self, row_id: str, new_text: str):
        text = str(new_text or "").strip()
        if not text:
            return False, "Response text cannot be empty."
        rid = str(row_id or "")
        if rid.startswith("event:"):
            key = rid.split(":", 1)[1]
            if key not in self.event_templates:
                return False, f"Unknown event template key: {key}"
            self.event_templates[key] = text
            return True, "Updated."
        if rid.startswith("run:"):
            key_raw = rid.split(":", 1)[1]
            key = int(key_raw) if key_raw.isdigit() else key_raw
            if key not in self.run_templates:
                return False, f"Unknown run template key: {key_raw}"
            self.run_templates[key] = text
            return True, "Updated."
        if rid.startswith("runv:"):
            parts = rid.split(":", 2)
            if len(parts) != 3:
                return False, "Invalid run variant id."
            bucket, variant_key = parts[1], parts[2]
            variants = list(self.run_variants.get(bucket, []))
            updated = []
            found = False
            for existing_key, existing_template in variants:
                if existing_key == variant_key:
                    updated.append((existing_key, text))
                    found = True
                else:
                    updated.append((existing_key, existing_template))
            if not found:
                return False, f"Run variant not found: {variant_key}"
            self.run_variants[bucket] = updated
            return True, "Updated."
        if rid.startswith("over:"):
            key = rid.split(":", 1)[1]
            updated = []
            found = False
            for existing_key, existing_template in self.over_complete_templates:
                if existing_key == key:
                    updated.append((existing_key, text))
                    found = True
                else:
                    updated.append((existing_key, existing_template))
            if not found:
                return False, f"Unknown over-complete template key: {key}"
            self.over_complete_templates = updated
            return True, "Updated."
        return False, "This row is not editable."

    def add_over_complete_template(self, key: str, template: str):
        new_key = re.sub(r"[^a-z0-9_]+", "_", str(key or "").strip().lower()).strip("_")
        new_template = str(template or "").strip()
        if not new_key:
            return False, "Variant key is required.", None
        if not new_template:
            return False, "Template text is required.", None
        if any(existing_key == new_key for existing_key, _ in self.over_complete_templates):
            return False, f"Variant key already exists: {new_key}", None
        self.over_complete_templates.append((new_key, new_template))
        return True, "Added.", f"over:{new_key}"

    def add_run_template_variant(self, bucket: str, key: str, template: str):
        raw_bucket = str(bucket or "").strip().lower()
        bucket_aliases = {
            "1": "1",
            "one": "1",
            "single": "1",
            "1 run": "1",
            "2": "2",
            "two": "2",
            "double": "2",
            "2 runs": "2",
            "3": "3",
            "three": "3",
            "3 runs": "3",
            "4": "4",
            "four": "4",
            "boundary": "4",
            "4 runs": "4",
            "6": "6",
            "six": "6",
            "6 runs": "6",
            "other": "other",
            "others": "other",
        }
        b = bucket_aliases.get(raw_bucket, raw_bucket)
        if b not in self.run_variants:
            return False, f"Unsupported run bucket: {bucket}", None
        new_key = re.sub(r"[^a-z0-9_]+", "_", str(key or "").strip().lower()).strip("_")
        new_template = str(template or "").strip()
        if not new_key:
            return False, "Variant key is required.", None
        if not new_template:
            return False, "Template text is required.", None
        if any(existing_key == new_key for existing_key, _ in self.run_variants[b]):
            return False, f"Variant key already exists in bucket {b}: {new_key}", None
        self.run_variants[b].append((new_key, new_template))
        return True, "Added.", f"runv:{b}:{new_key}"

    def delete_response_template(self, row_id: str):
        rid = str(row_id or "")
        if rid.startswith("runv:"):
            parts = rid.split(":", 2)
            if len(parts) != 3:
                return False, "Invalid run variant id."
            bucket, variant_key = parts[1], parts[2]
            variants = list(self.run_variants.get(bucket, []))
            if not variants:
                return False, f"No run variants in bucket {bucket}."
            updated = [(k, v) for k, v in variants if k != variant_key]
            if len(updated) == len(variants):
                return False, f"Run variant not found: {variant_key}"
            self.run_variants[bucket] = updated
            last = self._last_run_variant_key.get(bucket, "")
            if last == f"var:{variant_key}":
                self._last_run_variant_key[bucket] = ""
            return True, "Deleted."
        if not rid.startswith("over:"):
            return False, "Only custom run variants and over-complete variants can be deleted from the UI."
        key = rid.split(":", 1)[1]
        if len(self.over_complete_templates) <= 1:
            return False, "At least one over-complete variant must remain."
        updated = [(k, v) for k, v in self.over_complete_templates if k != key]
        if len(updated) == len(self.over_complete_templates):
            return False, f"Variant not found: {key}"
        self.over_complete_templates = updated
        if self._last_over_complete_key == key:
            self._last_over_complete_key = ""
        return True, "Deleted."

    def _infer_scoring_batter(self, prev: CommentaryState, cur: CommentaryState, runs_delta: int) -> str:
        # Use event text only when it's a new event for this update tick and
        # the event run-count is compatible with the observed score delta.
        if cur.latest_event_batter and cur.latest_event_key:
            if cur.latest_event_key != prev.latest_event_key:
                if cur.latest_event_runs > 0 and cur.latest_event_runs == runs_delta:
                    return cur.latest_event_batter

        prev_scores = {}
        if prev.striker:
            prev_scores[prev.striker] = prev.striker_runs
        if prev.non_striker:
            prev_scores[prev.non_striker] = prev.non_striker_runs

        # Prefer exact batter run-delta match across named batters.
        exact_match = []
        positive_match = []
        if cur.striker:
            before = prev_scores.get(cur.striker, cur.striker_runs)
            delta = max(0, cur.striker_runs - before)
            if delta == runs_delta:
                exact_match.append(cur.striker)
            elif delta > 0:
                positive_match.append(cur.striker)
        if cur.non_striker:
            before = prev_scores.get(cur.non_striker, cur.non_striker_runs)
            delta = max(0, cur.non_striker_runs - before)
            if delta == runs_delta:
                exact_match.append(cur.non_striker)
            elif delta > 0:
                positive_match.append(cur.non_striker)

        if exact_match:
            return exact_match[0]
        if positive_match:
            return positive_match[0]

        # If we still can't prove it, the batter who faced the previous ball is
        # a better default than current striker (who may have swapped ends).
        if prev.striker:
            return prev.striker
        if cur.striker:
            return cur.striker
        return "Batter"

    def _maybe_partnership_milestone_phrase(self, current: CommentaryState, wickets_delta: int) -> str:
        try:
            if int(wickets_delta or 0) > 0:
                return ""
        except Exception:
            return ""
        try:
            current_runs = int(current.runs)
            current_wickets = int(current.wickets)
        except Exception:
            return ""
        # For opening partnership (0 wickets), partnership is the innings score.
        # This keeps milestones correct even after app reconnect/restart.
        if current_wickets == 0:
            partnership_runs = int(current_runs)
            self._partnership_start_runs = 0
        else:
            partnership_runs = int(current_runs) - int(self._partnership_start_runs)
        if partnership_runs <= 0:
            return ""
        milestones = [50, 100, 150, 200]
        reached = [m for m in milestones if partnership_runs >= m and m > int(self._partnership_last_milestone or 0)]
        if not reached:
            return ""
        top = int(max(reached))
        self._partnership_last_milestone = top
        return f"Partnership reaches {top}."

    def process(self, current: CommentaryState):
        now = time.monotonic()
        current_status = str(current.game_status or "").upper()
        current_final = self._is_final_status(current_status)
        current_has_result = bool(self._result_label_for_voice(current.result_label))
        current_game_end = current_final or current_has_result
        current_started = self._has_first_ball_started(current)
        if current_started:
            self._match_started_once = True
        current_live = self._state_looks_live(current) and current_started
        current_pre_live = (not current_live) and (
            self._is_pre_live_status(current_status) or self._is_live_status(current_status)
        )
        if self.previous is None:
            self._awaiting_over_start_after_boundary = False
            self._pending_incoming_batter = None
            self.previous = current
            self._tracked_over = self._whole_over(current.overs)
            self._over_accum_runs = 0
            self._over_accum_wk = 0
            self._partnership_start_runs = int(current.runs or 0)
            self._partnership_last_milestone = 0
            self._reset_innings_bowler_intro()
            if current_game_end:
                self._last_game_end_key = self._game_end_key(current)
                return self._build_game_end_phrase(current), "game_end"
            if current_pre_live:
                self._last_pending_announcement_ts = now
                return self._build_pending_phrase(current, "pending_start"), "pending_start"
            self._last_pending_announcement_ts = 0.0
            if current_live:
                startup_boundary_source = ""
                if bool(current.over_complete_panel):
                    startup_boundary_source = "overCompletePanel"
                elif bool(current.new_over_panel):
                    startup_boundary_source = "newOverPanel"
                if startup_boundary_source and self._claim_over_boundary(
                    current,
                    startup_boundary_source,
                    incoming_bowler=str(self._extract_bowler_name_only(current.bowler) or "").strip(),
                ):
                    over_label = str(self._whole_over(current.overs) or "")
                    return (
                        self._compose_over_complete_line(
                            current,
                            over_label,
                            maiden_over=False,
                            bowler_change_line="",
                        ),
                        "over_complete",
                    )
                break_name = self._format_break_name(current.break_state)
                if break_name:
                    break_message = self._break_voice_phrase(current.break_state)
                    return (
                        self._safe_format(
                            self.event_templates.get("break_update", "{break_message}"),
                            break_name=break_name,
                            break_message=break_message,
                            Break=break_name,
                        ),
                        "break_update",
                    )
                return self._build_live_start_phrase(current), "live_start"
            return None, "startup"

        prev = self.previous
        prev_status = str(prev.game_status or "").upper()
        prev_started = self._has_first_ball_started(prev)
        prev_live = self._state_looks_live(prev) and prev_started
        prev_pre_live = (not prev_live) and (
            self._is_pre_live_status(prev_status) or self._is_live_status(prev_status)
        )
        if current_game_end:
            game_end_key = self._game_end_key(current)
            self.previous = current
            if game_end_key and game_end_key != self._last_game_end_key:
                self._last_game_end_key = game_end_key
                return self._build_game_end_phrase(current), "game_end"
            return None, "no_change"

        if current_pre_live:
            # Scorer-session/DOM can jump directly from a live score to 0/0 setup
            # for the next innings without emitting an explicit innings-change signal.
            # In that case, announce end-of-innings once before pre-live prompts.
            prev_runs = int(prev.runs or 0)
            prev_wk = int(prev.wickets or 0)
            cur_runs = int(current.runs or 0)
            cur_wk = int(current.wickets or 0)
            reset_to_new_innings = bool(
                (prev_live or self._has_first_ball_started(prev))
                and (prev_runs > 0 or prev_wk > 0)
                and cur_runs == 0
                and cur_wk == 0
            )
            if reset_to_new_innings:
                end_key = self._end_innings_key(prev)
                if end_key and end_key != self._last_end_innings_key:
                    self._last_end_innings_key = end_key
                    self.previous = current
                    return (self._build_end_innings_phrase(prev), "end_innings")

            self._awaiting_over_start_after_boundary = False
            self._pending_incoming_batter = None
            self._pending_event = None
            self._tracked_over = self._whole_over(current.overs)
            self._over_accum_runs = 0
            self._over_accum_wk = 0
            self._partnership_start_runs = int(current.runs or 0)
            self._partnership_last_milestone = 0
            self._reset_innings_bowler_intro()
            prev_toss = self._toss_summary(prev)
            cur_toss = self._toss_summary(current)
            if cur_toss and cur_toss != prev_toss:
                self._last_pending_announcement_ts = now
                self.previous = current
                return self._build_pending_phrase(current, "toss_update"), "toss_update"
            opening_batters_line = self._build_opening_batters_phrase(current, mark_spoken=True)
            if opening_batters_line:
                opening_intro = self._maybe_opening_bowler_intro(current)
                if opening_intro:
                    opening_batters_line = f"{opening_batters_line.rstrip()} {opening_intro}".strip()
                self._last_pending_announcement_ts = now
                self.previous = current
                return opening_batters_line, "opening_batters"
            current_openers_key = self._opening_batters_pair_key(current)
            if current_openers_key and current_openers_key == self._last_opening_batters_key:
                self.previous = current
                return None, "pending_wait"
            if self._match_started_once:
                self.previous = current
                return None, "pending_wait"
            self.previous = current
            elapsed = now - float(self._last_pending_announcement_ts or 0.0)
            if self._last_pending_announcement_ts <= 0.0 or elapsed >= self.pending_repeat_seconds:
                self._last_pending_announcement_ts = now
                return self._build_pending_phrase(current, "pending_repeat"), "pending_repeat"
            return None, "pending_wait"

        if prev_pre_live and current_live:
            self._awaiting_over_start_after_boundary = False
            self._pending_incoming_batter = None
            self._last_pending_announcement_ts = 0.0
            self.previous = current
            self._tracked_over = self._whole_over(current.overs)
            self._over_accum_runs = 0
            self._over_accum_wk = 0
            # Preserve opening-bowler announcement if it was already spoken in pre-live.
            if not self._innings_opening_bowler_announced:
                self._reset_innings_bowler_intro()
            return (self._build_live_start_phrase(current), "live_start")

        if self._pending_event:
            line, event_type = self._pending_event
            self._pending_event = None
            self.previous = current
            return line, event_type

        current_break = self._format_break_name(current.break_state)
        prev_break = self._format_break_name(prev.break_state)
        if (current_live or prev_live) and current_break and current_break != prev_break:
            break_message = self._break_voice_phrase(current.break_state)
            self.previous = current
            return (
                self._safe_format(
                    self.event_templates.get("break_update", "{break_message}"),
                    break_name=current_break,
                    break_message=break_message,
                    Break=current_break,
                ),
                "break_update",
            )

        if current.batting_team and prev.batting_team and current.batting_team != prev.batting_team:
            self._reset_innings_bowler_intro()
            self._pending_incoming_batter = None
            self._partnership_start_runs = int(current.runs or 0)
            self._partnership_last_milestone = 0
            innings_start_line = self._safe_format(
                self.event_templates["innings_change"],
                batting_team=current.batting_team,
                score=self._score_phrase(current.runs, current.wickets),
            )
            opening_intro = self._maybe_opening_bowler_intro(current)
            if opening_intro:
                innings_start_line = f"{innings_start_line.rstrip()} {opening_intro}".strip()
            self._pending_event = (
                innings_start_line,
                "innings_change",
            )
            self.previous = current
            self._tracked_over = self._whole_over(current.overs)
            self._over_accum_runs = 0
            self._over_accum_wk = 0
            end_key = self._end_innings_key(prev)
            if end_key == self._last_end_innings_key:
                return None, "innings_change"
            self._last_end_innings_key = end_key
            return (self._build_end_innings_phrase(prev), "end_innings")

        runs_delta = current.runs - prev.runs
        wickets_delta = current.wickets - prev.wickets
        event_changed = bool(
            current.latest_event_key and current.latest_event_key != prev.latest_event_key
        )
        prev_event_ball = self._event_ball_from_key(prev.latest_event_key)
        cur_event_ball = self._event_ball_from_key(current.latest_event_key)
        event_ball_advanced = False
        if cur_event_ball is not None:
            if prev_event_ball is None:
                event_ball_advanced = True
            else:
                event_ball_advanced = cur_event_ball > prev_event_ball
        event_runs_hint = 0
        if event_changed:
            try:
                event_runs_hint = max(0, int(current.latest_event_runs or 0))
            except Exception:
                event_runs_hint = 0
        prev_whole_over = self._whole_over(prev.overs)
        cur_whole_over = self._whole_over(current.overs)
        prev_completed, prev_ball = self._over_parts(prev.overs)
        cur_completed, cur_ball = self._over_parts(current.overs)
        prev_bowler_name, prev_bowler_over_no = self._extract_bowler_name_and_over_no(prev.bowler)
        cur_bowler_name, cur_bowler_over_no = self._extract_bowler_name_and_over_no(current.bowler)
        _, prev_bowler_completed_parts, prev_bowler_ball_part = self._extract_bowler_name_and_over_parts(prev.bowler)
        _, cur_bowler_completed_parts, cur_bowler_ball_part = self._extract_bowler_name_and_over_parts(current.bowler)
        if self._awaiting_over_start_after_boundary:
            over_has_started = False
            try:
                over_has_started = int(cur_bowler_ball_part or 0) > 0
            except Exception:
                over_has_started = False
            if not over_has_started and (runs_delta != 0 or wickets_delta != 0 or event_ball_advanced):
                over_has_started = True
            if over_has_started:
                self._awaiting_over_start_after_boundary = False
        source_mode = str(current.source or "").strip().lower()
        prev_name_clean = str(prev_bowler_name or "").strip()
        cur_name_clean = str(cur_bowler_name or "").strip()
        dom_missing_overs = (
            source_mode == "chrome_dom" and prev_whole_over is None and cur_whole_over is None
        )
        inferred_swap_shape_ok = bool(
            cur_bowler_ball_part is not None
            and int(cur_bowler_ball_part) == 0
            and (
                prev_bowler_ball_part is None
                or int(prev_bowler_ball_part) == 0
            )
        )
        inferred_over_change = bool(
            dom_missing_overs
            and prev_name_clean
            and cur_name_clean
            and prev_name_clean.lower() != cur_name_clean.lower()
            and inferred_swap_shape_ok
            and not self._awaiting_over_start_after_boundary
        )
        boundary_trigger_source = ""
        if bool(current.over_complete_panel):
            boundary_trigger_source = "overCompletePanel"
        elif bool(current.new_over_panel):
            boundary_trigger_source = "newOverPanel"
        elif inferred_over_change:
            boundary_trigger_source = "inferredSwap"
        over_incremented = False
        maiden_over = False
        over_step = None
        completed_over_runs = None
        completed_over_wk = None
        bowler_change_line = ""
        runs_delta_pos = max(0, int(runs_delta))
        wickets_delta_pos = max(0, int(wickets_delta))

        if prev_whole_over is not None and cur_whole_over is not None:
            if self._tracked_over is None or self._tracked_over != prev_whole_over:
                self._tracked_over = prev_whole_over
                self._over_accum_runs = 0
                self._over_accum_wk = 0
            over_step = cur_whole_over - prev_whole_over
            over_incremented = over_step > 0
            if over_incremented:
                completed_over_runs = int(self._over_accum_runs + runs_delta_pos)
                completed_over_wk = int(self._over_accum_wk + wickets_delta_pos)
                completed_bowler = str(prev_bowler_name or "").strip()
                if not completed_bowler:
                    completed_bowler = self._extract_bowler_name_only(prev.bowler)
                if completed_bowler:
                    k = completed_bowler.lower()
                    try:
                        self._bowler_completed_overs[k] = int(self._bowler_completed_overs.get(k, 0) or 0) + 1
                    except Exception:
                        self._bowler_completed_overs[k] = 1
                if over_step == 1:
                    maiden_over = self._is_maiden_over(
                        prev=prev,
                        current=current,
                        over_incremented=True,
                        runs_delta=completed_over_runs,
                        wickets_delta=completed_over_wk,
                    )
                bowler_name, _ = self._extract_bowler_name_and_over_no(current.bowler)
                clean_bowler = str(bowler_name or "").strip()
                if clean_bowler:
                    if not self._innings_opening_bowler_name:
                        opening_from_prev = self._extract_bowler_name_only(prev.bowler)
                        if opening_from_prev:
                            self._innings_opening_bowler_name = opening_from_prev
                            self._over_bowler_history[0] = opening_from_prev

                    prior_same_end = ""
                    if int(cur_whole_over) == 1:
                        prior_same_end = str(self._innings_opening_bowler_name or "").strip()
                    if not prior_same_end:
                        prior_same_end = self._previous_same_end_bowler_name(int(cur_whole_over))
                    self._over_bowler_history[int(cur_whole_over)] = clean_bowler
                    self._last_bowler_by_end[int(cur_whole_over) % 2] = clean_bowler
                    if prior_same_end and prior_same_end.lower() != clean_bowler.lower():
                        bowler_change_line = self._safe_format(
                            self.event_templates.get(
                                "bowler_change",
                                "Bowling change. {bowler_name} replaces {previous_bowler}.",
                            ),
                            bowler_name=clean_bowler,
                            previous_bowler=prior_same_end,
                            over_num=str(cur_whole_over),
                        )
                    cutoff = int(cur_whole_over) - 12
                    if self._over_bowler_history:
                        self._over_bowler_history = {
                            over_no: name
                            for over_no, name in self._over_bowler_history.items()
                            if int(over_no) >= cutoff
                        }
                self._tracked_over = cur_whole_over
                self._over_accum_runs = 0
                self._over_accum_wk = 0
            else:
                self._over_accum_runs += runs_delta_pos
                self._over_accum_wk += wickets_delta_pos
        else:
            self._tracked_over = cur_whole_over
            self._over_accum_runs = 0
            self._over_accum_wk = 0

        innings_end_by_limit = False
        if over_incremented and cur_whole_over is not None:
            try:
                limit = float(current.over_limit or 0.0)
            except Exception:
                limit = 0.0
            try:
                target = int(current.target_total or 0)
            except Exception:
                target = 0
            if limit > 0 and target <= 0 and float(cur_whole_over) >= float(limit):
                innings_end_by_limit = True

        start_over_intro_line = ""
        # Scorer UI can expose a new bowler either as "0.0" in figures, or we first
        # notice them on the first seen ball of the over (e.g. 5.1/6.2).
        if cur_name_clean:
            names_differ = bool(
                prev_name_clean
                and cur_name_clean
                and cur_name_clean.lower() != prev_name_clean.lower()
            )
            same_bowler_as_prev = bool(
                prev_name_clean
                and cur_name_clean
                and cur_name_clean.lower() == prev_name_clean.lower()
            )
            # Treat only exact 0.0 as pre-ball signal. Do not treat 0.1..0.5
            # as "new bowler" candidates.
            has_zero_fig = bool(
                cur_bowler_completed_parts is not None
                and int(cur_bowler_completed_parts) == 0
                and cur_bowler_ball_part is not None
                and int(cur_bowler_ball_part) == 0
            )
            first_seen_ball_of_over = (
                prev_completed is not None
                and cur_completed is not None
                and prev_completed == cur_completed
                and int(prev_ball or 0) == 0
                and int(cur_ball or 0) > 0
            )
            # If the same bowler is still shown across ticks, don't treat first seen
            # ball progression as a fresh bowler-intro trigger.
            if same_bowler_as_prev and not has_zero_fig:
                first_seen_ball_of_over = False
            quiet_between_overs_swap = (
                prev_completed is not None
                and cur_completed is not None
                and prev_completed == cur_completed
                and int(prev_ball or 0) == 0
                and int(cur_ball or 0) == 0
                and runs_delta == 0
                and wickets_delta == 0
                and not event_changed
            )
            between_over_name_swap = bool(
                self._awaiting_over_start_after_boundary
                and names_differ
                and runs_delta == 0
                and wickets_delta == 0
                and not event_changed
                and not bool(current.over_complete_panel)
                and not bool(current.new_over_panel)
                and (
                    cur_bowler_ball_part is None
                    or int(cur_bowler_ball_part) == 0
                )
            )
            # After an over boundary call, suppress stale "same bowler" intros
            # while waiting for the new over to truly start.
            if self._awaiting_over_start_after_boundary and same_bowler_as_prev:
                has_zero_fig = False
                first_seen_ball_of_over = False
                quiet_between_overs_swap = False
                between_over_name_swap = False
            if has_zero_fig or first_seen_ball_of_over or quiet_between_overs_swap or between_over_name_swap:
                over_key_no = int(cur_completed if cur_completed is not None else (cur_whole_over or 0))
                prev_over_bowler = ""
                if over_key_no >= 1:
                    prev_over_bowler = str(self._over_bowler_history.get(over_key_no - 1, "") or "").strip().lower()
                signal_ok = bool(
                    has_zero_fig
                    or names_differ
                    or between_over_name_swap
                    or not prev_name_clean
                    or (prev_over_bowler and prev_over_bowler != cur_name_clean.lower())
                )
                if not signal_ok:
                    pass
                else:
                    prior_same_end = ""
                    if over_key_no >= 2:
                        # Primary rule: compare against exact bowler from over-2.
                        prior_same_end = str(self._over_bowler_history.get(over_key_no - 2, "") or "").strip()
                    else:
                        prior_same_end = str(self._last_bowler_by_end.get(int(over_key_no) % 2, "") or "").strip()
                        if not prior_same_end:
                            prior_same_end = self._previous_same_end_bowler_name(over_key_no)
                    start_key = f"{over_key_no}:{cur_name_clean.lower()}"
                    if start_key != self._last_start_over_bowler_key:
                        self._last_start_over_bowler_key = start_key
                        self._pending_bowler_intro = None
                        self._over_bowler_history[over_key_no] = cur_name_clean
                        self._last_bowler_by_end[int(over_key_no) % 2] = cur_name_clean
                        if over_key_no == 0:
                            start_over_intro_line = self._safe_format(
                                self.event_templates.get(
                                    "first_over_bowler_zero",
                                    "New bowler, {bowler_name} to bowl.",
                                ),
                                bowler_name=cur_name_clean,
                                who=cur_name_clean,
                                over_num=str(over_key_no),
                            )
                        else:
                            spell_no = self._infer_bowler_spell_over_no(
                                bowler_name=cur_name_clean,
                                current_over_no=over_key_no,
                                reported_over_no=cur_bowler_over_no,
                            )
                            same_end_repeat = bool(
                                prior_same_end
                                and str(prior_same_end).strip().lower() == cur_name_clean.lower()
                            )
                            if int(spell_no) <= 1:
                                start_over_intro_line = self._safe_format(
                                    self.event_templates.get(
                                        "bowler_change_new",
                                        "Change of bowler, new bowler is {bowler_name}.",
                                    ),
                                    bowler_name=cur_name_clean,
                                    previous_bowler=prior_same_end,
                                    over_num=str(over_key_no),
                                    bowler_over_no=str(spell_no),
                                )
                            else:
                                if not same_end_repeat:
                                    spell_ordinal = self._to_ordinal_word(str(spell_no))
                                    start_over_intro_line = self._safe_format(
                                        self.event_templates.get(
                                            "bowler_starts_over",
                                            "{bowler_name} starts their {bowler_over_ordinal} over.",
                                        ),
                                        bowler_name=cur_name_clean,
                                        previous_bowler=prior_same_end,
                                        over_num=str(over_key_no),
                                        bowler_over_no=str(spell_no),
                                        bowler_over_ordinal=spell_ordinal,
                                    )
                        if start_over_intro_line:
                            self._pending_bowler_intro = {
                                "over": int(over_key_no),
                                "line": str(start_over_intro_line),
                            }

        if inferred_over_change and not start_over_intro_line and cur_name_clean:
            # DOM fallback when overs are unavailable:
            # infer over boundary from bowler swap and keep bowler phrasing sensible.
            if prev_name_clean:
                prev_key = prev_name_clean.lower()
                try:
                    self._bowler_completed_overs[prev_key] = int(self._bowler_completed_overs.get(prev_key, 0) or 0) + 1
                except Exception:
                    self._bowler_completed_overs[prev_key] = 1

            cur_key = cur_name_clean.lower()
            reported_completed = 0
            try:
                reported_completed = int(float(str(cur_bowler_over_no or "").strip()))
            except Exception:
                reported_completed = 0
            seen_before = bool(
                any(str(v or "").strip().lower() == cur_key for v in self._over_bowler_history.values())
                or int(self._bowler_completed_overs.get(cur_key, 0) or 0) > 0
                or reported_completed >= 1
            )
            try:
                inferred_over_no = int(max(self._over_bowler_history.keys())) + 1 if self._over_bowler_history else 1
            except Exception:
                inferred_over_no = 1
            self._over_bowler_history[int(inferred_over_no)] = cur_name_clean
            self._last_bowler_by_end[int(inferred_over_no) % 2] = cur_name_clean
            spell_no = self._infer_bowler_spell_over_no(
                bowler_name=cur_name_clean,
                current_over_no=int(inferred_over_no),
                reported_over_no=cur_bowler_over_no,
            )
            if seen_before and int(spell_no) > 1:
                spell_ordinal = self._to_ordinal_word(str(spell_no))
                start_over_intro_line = self._safe_format(
                    self.event_templates.get(
                        "bowler_starts_over",
                        "{bowler_name} starts their {bowler_over_ordinal} over.",
                    ),
                    bowler_name=cur_name_clean,
                    previous_bowler=prev_name_clean,
                    over_num=str(inferred_over_no),
                    bowler_over_no=str(spell_no),
                    bowler_over_ordinal=spell_ordinal,
                )
            else:
                start_over_intro_line = self._safe_format(
                    self.event_templates.get(
                        "bowler_change_new",
                        "Change of bowler, new bowler is {bowler_name}.",
                    ),
                    bowler_name=cur_name_clean,
                    previous_bowler=prev_name_clean,
                    over_num=str(inferred_over_no),
                    bowler_over_no=str(spell_no),
                )

        if start_over_intro_line and over_incremented:
            # Keep over-complete call intact; announce bowler on next idle tick.
            self._pending_event = (start_over_intro_line, "bowler_change")
            start_over_intro_line = ""

        if (
            boundary_trigger_source in {"overCompletePanel", "newOverPanel"}
            and runs_delta == 0
            and wickets_delta == 0
        ):
            incoming_bowler = cur_name_clean or prev_name_clean
            if self._claim_over_boundary(current, boundary_trigger_source, incoming_bowler=incoming_bowler):
                self._pending_bowler_intro = None
                self.previous = current
                over_label = str(cur_whole_over) if cur_whole_over is not None else ""
                # Only call maiden when we have confirmed completed-over tallies.
                panel_maiden = bool(
                    maiden_over
                    or (
                        completed_over_runs is not None
                        and completed_over_wk is not None
                        and int(completed_over_runs) == 0
                        and int(completed_over_wk) == 0
                    )
                    or self._maiden_from_bowler_figures(prev, current)
                    or self._is_maiden_by_boundary_score(current)
                )
                return (
                    self._compose_over_complete_line(
                        current,
                        over_label,
                        maiden_over=panel_maiden,
                        bowler_change_line="",
                    ),
                    "over_complete",
                )

        # Quiet panel update case: announce bowler immediately even without ball event.
        if (
            start_over_intro_line
            and runs_delta == 0
            and wickets_delta == 0
        ):
            if inferred_over_change and not over_incremented:
                if self._claim_over_boundary(current, "inferredSwap", incoming_bowler=cur_name_clean or prev_name_clean):
                    self._pending_bowler_intro = None
                    self.previous = current
                    return (
                        self._compose_over_complete_line(
                            current,
                            "",
                            maiden_over=False,
                            bowler_change_line=start_over_intro_line,
                        ),
                        "over_complete",
                    )
            self._pending_bowler_intro = None
            self.previous = current
            return start_over_intro_line, "bowler_change"

        # If wicket announcement fired before the scorer feed exposed the replacement
        # batter name, announce it as soon as that name appears.
        if (
            isinstance(self._pending_incoming_batter, dict)
            and runs_delta == 0
            and wickets_delta == 0
        ):
            pending_wk = self._pending_incoming_batter.get("wickets")
            try:
                pending_wk = int(pending_wk)
            except Exception:
                pending_wk = None
            if pending_wk is None or int(current.wickets) != pending_wk:
                self._pending_incoming_batter = None
            else:
                dismissed_name = str(self._pending_incoming_batter.get("dismissed") or "").strip()
                incoming_name = self._infer_new_batsman_name(prev, current, dismissed_name)
                if incoming_name:
                    self._pending_incoming_batter = None
                    self.previous = current
                    return (
                        self._safe_format(
                            self.event_templates.get(
                                "incoming_batter",
                                "The incoming batsman is {new_batsman}.",
                            ),
                            new_batsman=incoming_name,
                        ),
                        "incoming_batter",
                    )

        pending_intro_line = ""
        if isinstance(self._pending_bowler_intro, dict):
            pending_over = self._pending_bowler_intro.get("over")
            try:
                pending_over = int(pending_over)
            except Exception:
                pending_over = None
            if cur_whole_over is not None and pending_over is not None:
                if cur_whole_over == pending_over:
                    pending_intro_line = str(self._pending_bowler_intro.get("line") or "").strip()
                elif cur_whole_over > pending_over:
                    self._pending_bowler_intro = None

        retired_text = str(current.latest_dismissal_text or current.latest_event_text or "").strip()
        prev_retired_text = str(prev.latest_dismissal_text or prev.latest_event_text or "").strip()
        retired_changed = bool(retired_text and retired_text != prev_retired_text)
        is_retired_event = bool(re.search(r"\bretired\b", retired_text, re.IGNORECASE))
        if (
            runs_delta == 0
            and wickets_delta == 0
            and retired_changed
            and is_retired_event
        ):
            self.previous = current
            retired_detail = self._compose_retired_detail(prev, current)
            line = self._safe_format(
                self.event_templates.get("retired", "{retired_detail}. {score}."),
                retired_detail=retired_detail,
                score=self._score_phrase(current.runs, current.wickets),
            )
            dismissed_for_new = str(current.latest_dismissal_name or "").strip()
            if not dismissed_for_new:
                m = re.match(
                    r"^([A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+)\s+retired\b",
                    retired_text,
                    re.IGNORECASE,
                )
                if m:
                    dismissed_for_new = str(m.group(1) or "").strip()
            new_batsman = self._infer_new_batsman_name(prev, current, dismissed_for_new)
            if new_batsman:
                incoming_line = self._safe_format(
                    self.event_templates.get(
                        "incoming_batter",
                        "The incoming batsman is {new_batsman}.",
                    ),
                    new_batsman=new_batsman,
                )
                line = f"{line.rstrip()} {incoming_line}".strip()
            return line, "retired"

        if wickets_delta > 0:
            inferred_over_line = ""
            if over_incremented:
                if innings_end_by_limit:
                    self._last_end_innings_key = self._end_innings_key(current)
                    self._pending_event = (self._build_end_innings_phrase(current), "end_innings")
                else:
                    if self._claim_over_boundary(
                        current,
                        "overIncrement",
                        incoming_bowler=cur_name_clean or prev_name_clean,
                    ):
                        self._pending_event = (
                            self._compose_over_complete_line(
                                current,
                                str(cur_whole_over),
                                maiden_over=False,
                                bowler_change_line="",
                            ),
                            "over_complete",
                        )
            elif inferred_over_change:
                if self._claim_over_boundary(current, "inferredSwap", incoming_bowler=cur_name_clean or prev_name_clean):
                    inferred_over_line = self._compose_over_complete_line(
                        current,
                        "",
                        maiden_over=False,
                        bowler_change_line=start_over_intro_line,
                    )
                    start_over_intro_line = ""
            self._partnership_start_runs = int(current.runs or 0)
            self._partnership_last_milestone = 0
            self.previous = current
            wicket_detail = self._compose_wicket_detail(prev, current)
            line = self._safe_format(
                self.event_templates["wicket"],
                wicket_detail=wicket_detail,
                score=self._score_phrase(current.runs, current.wickets),
            )
            dismissed_for_new = str(current.latest_dismissal_name or "").strip()
            if not dismissed_for_new:
                dismissed_for_new, _ = self._infer_dismissed_batter(prev, current)
            new_batsman = self._infer_new_batsman_name(prev, current, dismissed_for_new)
            if new_batsman:
                line = str(line or "").rstrip()
                if line and line[-1] not in ".!?":
                    line = f"{line}."
                incoming_line = self._safe_format(
                    self.event_templates.get(
                        "incoming_batter",
                        "The incoming batsman is {new_batsman}.",
                    ),
                    new_batsman=new_batsman,
                )
                line = f"{line} {incoming_line}".strip()
                self._pending_incoming_batter = None
            else:
                self._pending_incoming_batter = {
                    "wickets": int(current.wickets or 0),
                    "dismissed": dismissed_for_new,
                }
            if start_over_intro_line and not over_incremented:
                line = self._prepend_intro_once(line, start_over_intro_line)
                self._pending_bowler_intro = None
            if pending_intro_line and not over_incremented:
                line = self._prepend_intro_once(line, pending_intro_line)
                self._pending_bowler_intro = None
            if inferred_over_line:
                self._pending_event = (line, "wicket")
                return (inferred_over_line, "over_complete")
            return (line, "wicket")

        if runs_delta > 0:
            inferred_over_line = ""
            score_phrase = self._score_phrase(current.runs, current.wickets)
            batter_total_delta = self._batter_total_delta(prev, current)
            if batter_total_delta == runs_delta and batter_total_delta > 0:
                who = self._infer_scoring_batter(prev, current, runs_delta)
                if not who:
                    who = "Batter"
                line = self._format_run_phrase(
                    who=who,
                    runs_delta=runs_delta,
                    score=score_phrase,
                )
                event_name = "runs"
            elif batter_total_delta > 0 and batter_total_delta < runs_delta:
                extras_delta = max(1, int(runs_delta - batter_total_delta))
                who = self._infer_scoring_batter(prev, current, batter_total_delta)
                if not who:
                    who = "Batter"
                line = self._format_mixed_runs_phrase(
                    who=who,
                    batter_runs=batter_total_delta,
                    extras=extras_delta,
                    score=score_phrase,
                    latest_event_text=current.latest_event_text,
                )
                event_name = "runs"
            else:
                extra_kind = self._infer_extra_kind(current.latest_event_text)
                have_batter_context = bool(
                    str(prev.striker or "").strip()
                    or str(prev.non_striker or "").strip()
                    or str(current.striker or "").strip()
                    or str(current.non_striker or "").strip()
                )
                if extra_kind or (int(batter_total_delta) == 0 and have_batter_context):
                    line = self._format_extras_phrase(
                        extras=runs_delta,
                        score=score_phrase,
                        latest_event_text=current.latest_event_text,
                    )
                    event_name = "extras"
                else:
                    who = self._infer_scoring_batter(prev, current, runs_delta)
                    if not who:
                        who = "Batter"
                    line = self._format_run_phrase(
                        who=who,
                        runs_delta=runs_delta,
                        score=score_phrase,
                    )
                    event_name = "runs"
            milestone_phrase = self._maybe_partnership_milestone_phrase(current, wickets_delta)
            if milestone_phrase:
                line = f"{milestone_phrase} {line}".strip()
            if over_incremented:
                if innings_end_by_limit:
                    self._last_end_innings_key = self._end_innings_key(current)
                    self._pending_event = (self._build_end_innings_phrase(current), "end_innings")
                else:
                    if self._claim_over_boundary(
                        current,
                        "overIncrement",
                        incoming_bowler=cur_name_clean or prev_name_clean,
                    ):
                        self._pending_event = (
                            self._compose_over_complete_line(
                                current,
                                str(cur_whole_over),
                                maiden_over=False,
                                bowler_change_line="",
                            ),
                            "over_complete",
                        )
            elif inferred_over_change:
                if self._claim_over_boundary(current, "inferredSwap", incoming_bowler=cur_name_clean or prev_name_clean):
                    inferred_over_line = self._compose_over_complete_line(
                        current,
                        "",
                        maiden_over=False,
                        bowler_change_line=start_over_intro_line,
                    )
                    start_over_intro_line = ""
            if start_over_intro_line and not over_incremented:
                line = self._prepend_intro_once(line, start_over_intro_line)
                self._pending_bowler_intro = None
            if pending_intro_line and not over_incremented:
                line = self._prepend_intro_once(line, pending_intro_line)
                self._pending_bowler_intro = None
            if inferred_over_line:
                self._pending_event = (line, event_name)
                self.previous = current
                return inferred_over_line, "over_complete"
            self.previous = current
            return line, event_name

        # Fallback for scorer-session timing: event stream can move before score delta
        # is reflected in the parsed score panel. Prefer not missing a ball call.
        if (
            runs_delta == 0
            and wickets_delta == 0
            and event_changed
            and event_runs_hint > 0
            and event_ball_advanced
        ):
            fallback_batter_delta = self._batter_total_delta(prev, current)
            strike_swapped = bool(
                str(prev.striker or "").strip()
                and str(prev.non_striker or "").strip()
                and str(current.striker or "").strip()
                and str(current.non_striker or "").strip()
                and str(prev.striker).strip() == str(current.non_striker).strip()
                and str(prev.non_striker).strip() == str(current.striker).strip()
            )
            names_changed = bool(
                str(prev.striker or "").strip() != str(current.striker or "").strip()
                or str(prev.non_striker or "").strip() != str(current.non_striker or "").strip()
            )
            fallback_corroborated = False
            if fallback_batter_delta >= int(event_runs_hint):
                fallback_corroborated = True
            elif over_incremented:
                # End-of-over updates can keep same striker after side change.
                fallback_corroborated = True
            elif int(event_runs_hint) % 2 == 1 and strike_swapped:
                fallback_corroborated = True
            elif int(event_runs_hint) % 2 == 0 and names_changed:
                fallback_corroborated = True

            if not fallback_corroborated:
                self.previous = current
                return None, "no_change"

            who = str(current.latest_event_batter or "").strip()
            if not who:
                who = self._infer_scoring_batter(prev, current, event_runs_hint)
            if not who:
                who = "Batter"
            line = self._format_run_phrase_no_score(
                who=who,
                runs_delta=event_runs_hint,
            )
            if start_over_intro_line and not over_incremented:
                line = self._prepend_intro_once(line, start_over_intro_line)
                self._pending_bowler_intro = None
            if pending_intro_line and not over_incremented:
                line = self._prepend_intro_once(line, pending_intro_line)
                self._pending_bowler_intro = None
            self.previous = current
            return line, "runs"

        if over_incremented:
            self.previous = current
            if innings_end_by_limit:
                self._last_end_innings_key = self._end_innings_key(current)
                return (self._build_end_innings_phrase(current), "end_innings")
            if not self._claim_over_boundary(
                current,
                "overIncrement",
                incoming_bowler=cur_name_clean or prev_name_clean,
            ):
                return None, "no_change"
            return (
                self._compose_over_complete_line(
                    current,
                    str(cur_whole_over),
                    maiden_over=maiden_over,
                    bowler_change_line="",
                ),
                "over_complete",
            )

        if pending_intro_line and runs_delta == 0 and wickets_delta == 0:
            self.previous = current
            self._pending_bowler_intro = None
            return pending_intro_line, "bowler_change"

        self.previous = current
        return None, "no_change"


class PlayHQViewer(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("live_scores")
        self.geometry("1200x980")
        self.minsize(1100, 900)
        try:
            self.state("zoomed")
        except Exception:
            pass

        self.token = None
        self.ignore_ssl_var = tk.BooleanVar(value=False)
        self.auto_refresh_var = tk.BooleanVar(value=True)
        self.voice_enabled_var = tk.BooleanVar(value=False)
        self._auto_refresh_job = None
        self._tv_server = None
        self._tv_server_thread = None
        self._tv_server_port = TV_SERVER_PORT
        self._viewer_last_seen = {}
        self._viewer_lock = threading.Lock()
        self._commentary_seq = 0
        self._tv_state = {
            "updatedAt": "",
            "result": {},
            "fixtures": [],
            "commentary": {
                "seq": 0,
                "line": "",
                "event": "",
                "detectedAt": "",
                "source": "",
                "lang": "en",
            },
        }
        self.voice_output = VoiceOutput()
        self.voice_output.enabled = bool(self.voice_enabled_var.get())
        if not self.voice_output.voice_available:
            self.voice_enabled_var.set(False)
            self.voice_output.enabled = False
        self._pc_voice_options = []
        self._pc_voice_label_map = {}
        self._pc_language_values = []
        self.commentary_engine = CommentaryEngine()
        self.commentary_engine.set_language("en")
        if isinstance(self._tv_state, dict):
            commentary_state = self._tv_state.get("commentary")
            if isinstance(commentary_state, dict):
                commentary_state["lang"] = str(self.commentary_engine.language_code or "en")
        self.last_commentary_line = ""
        self.last_commentary_event = ""
        self.last_detected_at = ""
        self.last_spoken_at = ""
        self.last_source_mode = ""
        self._build_ui()
        self._schedule_viewer_status_refresh()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._start_tv_server()

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 6}

        top = ttk.Frame(self)
        top.pack(fill=tk.X, **pad)

        ttk.Label(top, text="Mode").grid(row=0, column=0, sticky="w")
        self.mode_var = tk.StringVar(value="public")
        self.mode_combo = ttk.Combobox(
            top,
            textvariable=self.mode_var,
            values=["public", "private"],
            state="readonly",
            width=18,
        )
        self.mode_combo.grid(row=0, column=1, sticky="w", **pad)
        self.mode_combo.bind("<<ComboboxSelected>>", lambda _: self._on_mode_change())

        ttk.Label(top, text="Client ID / API Key").grid(row=1, column=0, sticky="w")
        self.client_id_entry = ttk.Entry(top, width=45)
        self.client_id_entry.grid(row=1, column=1, sticky="we", **pad)
        self.client_id_entry.insert(0, os.environ.get("PLAYHQ_API_KEY", ""))

        ttk.Label(top, text="Client Secret").grid(row=2, column=0, sticky="w")
        self.client_secret_entry = ttk.Entry(top, width=45, show="*")
        self.client_secret_entry.grid(row=2, column=1, sticky="we", **pad)

        ttk.Label(top, text="Tenant (slug)").grid(row=3, column=0, sticky="w")
        self.tenant_entry = ttk.Entry(top, width=45)
        self.tenant_entry.grid(row=3, column=1, sticky="we", **pad)
        self.tenant_entry.insert(0, os.environ.get("PLAYHQ_TENANT", "ca"))

        ttk.Label(top, text="Endpoint Path").grid(row=4, column=0, sticky="w")
        self.endpoint_entry = ttk.Entry(top, width=70)
        self.endpoint_entry.insert(0, "/venues?page=1&limit=10")
        self.endpoint_entry.grid(row=4, column=1, columnspan=2, sticky="we", **pad)

        ttk.Label(top, text="Organisation ID").grid(row=5, column=0, sticky="w")
        self.org_id_entry = ttk.Entry(top, width=70)
        self.org_id_entry.grid(row=5, column=1, columnspan=2, sticky="we", **pad)
        self.org_id_entry.insert(0, os.environ.get("PLAYHQ_ORGANISATION_ID", ""))

        ttk.Label(top, text="Date (YYYY-MM-DD)").grid(row=6, column=0, sticky="w")
        self.date_entry = ttk.Entry(top, width=25)
        self.date_entry.insert(0, datetime.now().strftime("%Y-%m-%d"))
        self.date_entry.grid(row=6, column=1, sticky="w", **pad)

        ttk.Checkbutton(
            top,
            text="Ignore SSL verification (dev only)",
            variable=self.ignore_ssl_var,
        ).grid(row=7, column=1, columnspan=2, sticky="w", **pad)

        ttk.Checkbutton(
            top,
            text="Auto-refresh every 5s",
            variable=self.auto_refresh_var,
            command=self._on_auto_refresh_toggle,
        ).grid(row=8, column=1, columnspan=2, sticky="w", **pad)
        self.tv_server_button = ttk.Button(
            top, text="Restart TV Server", command=self._restart_tv_server
        )
        self.tv_server_button.grid(row=8, column=2, sticky="e", **pad)

        self.fetch_button = ttk.Button(top, text="Fetch", command=self.fetch_data)
        self.fetch_button.grid(row=0, column=2, rowspan=4, sticky="ns", **pad)
        self.saturday_button = ttk.Button(
            top, text="Saturday Teams (Public)", command=self.fetch_saturday_teams
        )
        self.saturday_button.grid(row=6, column=2, sticky="e", **pad)

        top.columnconfigure(1, weight=1)
        top.columnconfigure(2, weight=1)

        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(self, textvariable=self.status_var).pack(anchor="w", **pad)

        self.hint_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.hint_var).pack(anchor="w", **pad)
        self.tv_url_var = tk.StringVar(value="TV URL: starting...")
        ttk.Label(self, textvariable=self.tv_url_var).pack(anchor="w", **pad)

        self.output = ScrolledText(self, wrap=tk.WORD, font=("Consolas", 10), height=18)
        self.output.pack(fill=tk.BOTH, expand=False, **pad)

        commentary_frame = ttk.LabelFrame(self, text="Commentary Debug")
        commentary_frame.pack(fill=tk.BOTH, expand=True, **pad)

        controls = ttk.Frame(commentary_frame)
        controls.pack(fill=tk.X, padx=8, pady=6)

        ttk.Checkbutton(
            controls,
            text="Voice enabled",
            variable=self.voice_enabled_var,
            command=self._on_voice_toggle,
        ).pack(side=tk.LEFT)

        ttk.Label(controls, text="Commentary language").pack(side=tk.LEFT, padx=(12, 4))
        self.commentary_lang_code_to_label = {
            code: label for code, label in self.commentary_engine.language_options()
        }
        self.commentary_lang_label_to_code = {
            label: code for code, label in self.commentary_lang_code_to_label.items()
        }
        default_lang_label = self.commentary_lang_code_to_label.get(
            self.commentary_engine.language_code, "English"
        )
        self.commentary_lang_var = tk.StringVar(value=default_lang_label)
        self.commentary_lang_combo = ttk.Combobox(
            controls,
            textvariable=self.commentary_lang_var,
            values=list(self.commentary_lang_label_to_code.keys()),
            state="readonly",
            width=12,
        )
        self.commentary_lang_combo.pack(side=tk.LEFT)
        self.commentary_lang_combo.bind(
            "<<ComboboxSelected>>", lambda _e: self._on_commentary_language_change()
        )

        ttk.Label(controls, text="PC language").pack(side=tk.LEFT, padx=(12, 4))
        self.pc_voice_lang_var = tk.StringVar(value="Auto")
        self.pc_voice_lang_combo = ttk.Combobox(
            controls,
            textvariable=self.pc_voice_lang_var,
            state="readonly",
            width=14,
        )
        self.pc_voice_lang_combo.pack(side=tk.LEFT)
        self.pc_voice_lang_combo.bind(
            "<<ComboboxSelected>>", lambda _e: self._on_pc_language_selected()
        )

        ttk.Label(controls, text="PC voice").pack(side=tk.LEFT, padx=(10, 4))
        self.pc_voice_name_var = tk.StringVar(value="Auto")
        self.pc_voice_name_combo = ttk.Combobox(
            controls,
            textvariable=self.pc_voice_name_var,
            state="readonly",
            width=28,
        )
        self.pc_voice_name_combo.pack(side=tk.LEFT)
        self.pc_voice_name_combo.bind(
            "<<ComboboxSelected>>", lambda _e: self._on_pc_voice_selected()
        )

        ttk.Button(
            controls,
            text="Test phrase",
            command=self._speak_test_phrase,
        ).pack(side=tk.LEFT, padx=6)

        ttk.Button(
            controls,
            text="Clear log",
            command=self._clear_commentary_log,
        ).pack(side=tk.LEFT, padx=6)

        info = ttk.Frame(commentary_frame)
        info.pack(fill=tk.X, padx=8, pady=4)

        self.commentary_event_var = tk.StringVar(value="Event Type: -")
        self.commentary_line_var = tk.StringVar(value="Latest Line: -")
        self.commentary_detected_var = tk.StringVar(value="Detected: -")
        self.commentary_spoken_var = tk.StringVar(value="Spoken: -")
        self.commentary_source_var = tk.StringVar(value="Source Mode: -")
        self.viewer_count_var = tk.StringVar(value="TV viewers: 0 active")

        ttk.Label(info, textvariable=self.commentary_event_var).pack(anchor="w")
        ttk.Label(info, textvariable=self.commentary_line_var).pack(anchor="w")
        ttk.Label(info, textvariable=self.commentary_detected_var).pack(anchor="w")
        ttk.Label(info, textvariable=self.commentary_spoken_var).pack(anchor="w")
        ttk.Label(info, textvariable=self.commentary_source_var).pack(anchor="w")
        ttk.Label(info, textvariable=self.viewer_count_var).pack(anchor="w")

        ttk.Button(
            controls,
            text="Refresh responses",
            command=self._populate_response_table,
        ).pack(side=tk.LEFT, padx=6)

        tabs = ttk.Notebook(commentary_frame)
        tabs.pack(fill=tk.BOTH, expand=True, padx=8, pady=6)

        log_tab = ttk.Frame(tabs)
        responses_tab = ttk.Frame(tabs)
        tabs.add(log_tab, text="Log")
        tabs.add(responses_tab, text="Responses")

        self.commentary_log = ScrolledText(
            log_tab,
            wrap=tk.WORD,
            font=("Consolas", 9),
            height=14,
        )
        self.commentary_log.pack(fill=tk.BOTH, expand=True)

        responses_controls = ttk.Frame(responses_tab)
        responses_controls.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        ttk.Button(
            responses_controls,
            text="Edit selected",
            command=self._edit_selected_response,
        ).pack(side=tk.LEFT)
        ttk.Button(
            responses_controls,
            text="Add variant",
            command=self._add_response_variant,
        ).pack(side=tk.LEFT, padx=6)
        ttk.Button(
            responses_controls,
            text="Delete selected",
            command=self._delete_selected_response,
        ).pack(side=tk.LEFT, padx=6)

        self.responses_table = ttk.Treeview(
            responses_tab,
            columns=("event", "variant", "response"),
            show="headings",
            height=12,
        )
        self.responses_table.heading("event", text="Event")
        self.responses_table.heading("variant", text="Variant / Rule")
        self.responses_table.heading("response", text="Current Response")
        self.responses_table.column("event", width=130, anchor="w", stretch=False)
        self.responses_table.column("variant", width=180, anchor="w", stretch=False)
        self.responses_table.column("response", width=620, anchor="w", stretch=True)

        responses_scroll_y = ttk.Scrollbar(
            responses_tab,
            orient="vertical",
            command=self.responses_table.yview,
        )
        responses_scroll_x = ttk.Scrollbar(
            responses_tab,
            orient="horizontal",
            command=self.responses_table.xview,
        )
        self.responses_table.configure(
            yscrollcommand=responses_scroll_y.set,
            xscrollcommand=responses_scroll_x.set,
        )
        self.responses_table.grid(row=1, column=0, sticky="nsew")
        responses_scroll_y.grid(row=1, column=1, sticky="ns")
        responses_scroll_x.grid(row=2, column=0, sticky="ew")
        responses_tab.rowconfigure(1, weight=1)
        responses_tab.columnconfigure(0, weight=1)

        self._populate_response_table()
        self._setup_pc_voice_controls()
        self._on_mode_change()

    def _setup_pc_voice_controls(self) -> None:
        if not hasattr(self, "pc_voice_lang_combo") or not hasattr(self, "pc_voice_name_combo"):
            return
        voices = self.voice_output._voices_cache if self.voice_output.voice_available else []
        if not voices:
            self.pc_voice_lang_combo.configure(values=["Auto"])
            self.pc_voice_name_combo.configure(values=["Auto"])
            self.pc_voice_lang_var.set("Auto")
            self.pc_voice_name_var.set("Auto")
            self.pc_voice_lang_combo.configure(state="disabled")
            self.pc_voice_name_combo.configure(state="disabled")
            return

        langs = sorted({str(v.get("culture") or "").strip() for v in voices if str(v.get("culture") or "").strip()})
        self._pc_language_values = langs
        self.pc_voice_lang_combo.configure(values=["Auto"] + langs)
        self.pc_voice_lang_var.set("Auto")

        self._pc_voice_options = voices
        self._pc_voice_label_map = {}
        labels = ["Auto"]
        for voice in voices:
            name = str(voice.get("name") or "").strip()
            culture = str(voice.get("culture") or "").strip()
            label = f"{name} ({culture})" if culture else name
            labels.append(label)
            self._pc_voice_label_map[label] = voice
        self.pc_voice_name_combo.configure(values=labels)
        self.pc_voice_name_var.set("Auto")
        self.pc_voice_lang_combo.configure(state="readonly")
        self.pc_voice_name_combo.configure(state="readonly")

    def _on_pc_language_selected(self) -> None:
        lang = str(self.pc_voice_lang_var.get() or "").strip()
        culture = "" if lang.lower() == "auto" else lang
        if culture:
            filtered = [v for v in self._pc_voice_options if str(v.get("culture") or "").strip() == culture]
            labels = ["Auto"]
            self._pc_voice_label_map = {}
            for voice in filtered:
                name = str(voice.get("name") or "").strip()
                label = f"{name} ({culture})"
                labels.append(label)
                self._pc_voice_label_map[label] = voice
            self.pc_voice_name_combo.configure(values=labels)
            self.pc_voice_name_var.set("Auto")
        else:
            labels = ["Auto"]
            self._pc_voice_label_map = {}
            for voice in self._pc_voice_options:
                name = str(voice.get("name") or "").strip()
                vc = str(voice.get("culture") or "").strip()
                label = f"{name} ({vc})" if vc else name
                labels.append(label)
                self._pc_voice_label_map[label] = voice
            self.pc_voice_name_combo.configure(values=labels)
            self.pc_voice_name_var.set("Auto")
        self.voice_output.set_voice(voice_name="", culture=culture)
        self._append_commentary_log(
            f"[{self._ts()}] PC voice language set to {culture or 'Auto'}"
        )

    def _on_pc_voice_selected(self) -> None:
        label = str(self.pc_voice_name_var.get() or "").strip()
        if not label or label.lower() == "auto":
            culture = str(self.pc_voice_lang_var.get() or "").strip()
            culture = "" if culture.lower() == "auto" else culture
            self.voice_output.set_voice(voice_name="", culture=culture)
            self._append_commentary_log(
                f"[{self._ts()}] PC voice set to Auto ({culture or 'default'})"
            )
            return
        voice = self._pc_voice_label_map.get(label) or {}
        name = str(voice.get("name") or "").strip()
        culture = str(voice.get("culture") or "").strip()
        self.voice_output.set_voice(voice_name=name, culture=culture)
        self._append_commentary_log(
            f"[{self._ts()}] PC voice set to {name} ({culture or 'default'})"
        )

    def _on_voice_toggle(self) -> None:
        self.voice_output.enabled = bool(self.voice_enabled_var.get())
        self._append_commentary_log(
            f"[{self._ts()}] Voice {'enabled' if self.voice_output.enabled else 'disabled'}"
        )

    def _on_commentary_language_change(self) -> None:
        label = str(self.commentary_lang_var.get() or "").strip()
        code = self.commentary_lang_label_to_code.get(label, "en")
        ok, msg = self.commentary_engine.set_language(code)
        if not ok:
            messagebox.showerror("Commentary Language", msg)
            self.commentary_lang_var.set(
                self.commentary_lang_code_to_label.get(self.commentary_engine.language_code, "English")
            )
            return
        self._populate_response_table()
        if isinstance(self._tv_state, dict):
            commentary_state = self._tv_state.get("commentary")
            if isinstance(commentary_state, dict):
                commentary_state["lang"] = str(self.commentary_engine.language_code or "en")
        self._append_commentary_log(f"[{self._ts()}] {msg}")

    def _speak_test_phrase(self) -> None:
        phrase = "Commentary test. Voice output is working."
        self.commentary_line_var.set(f"Latest Line: {phrase}")
        if self.voice_enabled_var.get() and self.voice_output.voice_available:
            self.last_spoken_at = self._ts()
            self.commentary_spoken_var.set(f"Spoken: {self.last_spoken_at}")
            self.voice_output.speak(phrase)
            self._append_commentary_log(f"[{self.last_spoken_at}] TEST | {phrase}")
        else:
            self.commentary_spoken_var.set("Spoken: -")
            self._append_commentary_log(f"[{self._ts()}] TEST skipped | voice disabled")

    def _clear_commentary_log(self) -> None:
        self.commentary_log.delete("1.0", tk.END)
        self.commentary_event_var.set("Event Type: -")
        self.commentary_line_var.set("Latest Line: -")
        self.commentary_detected_var.set("Detected: -")
        self.commentary_spoken_var.set("Spoken: -")
        self.commentary_source_var.set("Source Mode: -")
        self.viewer_count_var.set("TV viewers: 0 active")

    def _ts(self) -> str:
        return time.strftime("%H:%M:%S")

    def _split_runs_voice_line(self, line: str):
        text = str(line or "").strip()
        if not text:
            return None, None
        parts = text.split(". ", 1)
        if len(parts) != 2:
            return None, None
        first = parts[0].strip()
        second = parts[1].strip()
        if not first or not second:
            return None, None
        if not first.endswith("."):
            first = first + "."
        return first, second

    def _append_commentary_log(self, text: str) -> None:
        self.commentary_log.insert(tk.END, text + "\n")
        self.commentary_log.see(tk.END)

    def _populate_response_table(self) -> None:
        if not hasattr(self, "responses_table"):
            return
        selected = self.responses_table.selection()
        selected_id = selected[0] if selected else None
        for item_id in self.responses_table.get_children():
            self.responses_table.delete(item_id)
        for row in self.commentary_engine.response_table_rows():
            row_id = str(row.get("id") or "")
            if not row_id:
                continue
            self.responses_table.insert(
                "",
                tk.END,
                iid=row_id,
                values=(
                    row.get("event", ""),
                    row.get("variant", ""),
                    row.get("response", ""),
                ),
            )
        if selected_id and self.responses_table.exists(selected_id):
            self.responses_table.selection_set(selected_id)
            self.responses_table.focus(selected_id)

    def _get_selected_response_id(self):
        selected = self.responses_table.selection() if hasattr(self, "responses_table") else []
        if not selected:
            messagebox.showinfo("Responses", "Select a response row first.")
            return None
        return str(selected[0])

    def _edit_selected_response(self) -> None:
        row_id = self._get_selected_response_id()
        if not row_id:
            return
        rows = {row["id"]: row for row in self.commentary_engine.response_table_rows()}
        row = rows.get(row_id)
        if not row:
            messagebox.showerror("Responses", "Selected row was not found.")
            return
        if not bool(row.get("editable", False)):
            messagebox.showinfo("Responses", "This row is read-only.")
            return

        current_text = str(row.get("response") or "")
        new_text = simpledialog.askstring(
            "Edit Response",
            "Update response template text:",
            initialvalue=current_text,
            parent=self,
        )
        if new_text is None:
            return
        ok, msg = self.commentary_engine.update_response_template(row_id, new_text)
        if not ok:
            messagebox.showerror("Responses", msg)
            return
        self._populate_response_table()
        self.responses_table.selection_set(row_id)
        self.responses_table.focus(row_id)
        self._append_commentary_log(f"[{self._ts()}] RESPONSES edit | {row_id}")

    def _add_response_variant(self) -> None:
        event_choice = simpledialog.askstring(
            "Add Variant",
            "Event type to add variant for (supported: runs, over_complete):",
            initialvalue="runs",
            parent=self,
        )
        if event_choice is None:
            return
        raw_choice = str(event_choice).strip().lower()
        normalized_choice = re.sub(r"[^a-z0-9_]+", "", raw_choice)
        if not normalized_choice:
            choice = "runs"
        elif "run" in normalized_choice or normalized_choice in {"bat", "batters"}:
            choice = "runs"
        elif "over" in normalized_choice:
            choice = "over_complete"
        else:
            choice = normalized_choice
        row_id = None
        key_input = None
        if choice == "runs":
            bucket = simpledialog.askstring(
                "Add Run Variant",
                "Run bucket to target (examples: 1, single, 1 run, 2, 3, 4, 6, other)",
                initialvalue="1",
                parent=self,
            )
            if bucket is None:
                return
            bucket = str(bucket).strip().lower()
            key_input = simpledialog.askstring(
                "Add Run Variant",
                "Variant key (example: single_quick):",
                parent=self,
            )
            if key_input is None:
                return
            template_input = simpledialog.askstring(
                "Add Run Variant",
                "Template text. Tokens: {who}, {runs_delta}, {score}",
                parent=self,
            )
            if template_input is None:
                return
            ok, msg, row_id = self.commentary_engine.add_run_template_variant(
                bucket=bucket,
                key=key_input,
                template=template_input,
            )
        elif choice == "over_complete":
            key_input = simpledialog.askstring(
                "Add Variant",
                "Variant key (example: end_crowd):",
                parent=self,
            )
            if key_input is None:
                return
            template_input = simpledialog.askstring(
                "Add Variant",
                "Template text. Tokens: {score_context}, {over_num}, {over_ordinal}, {over_num_cardinal}, {bowler_name}, {bowler_over_no}, {bowler_over_ordinal}, {bowler_over_no_cardinal}",
                parent=self,
            )
            if template_input is None:
                return
            ok, msg, row_id = self.commentary_engine.add_over_complete_template(
                key=key_input,
                template=template_input,
            )
        else:
            messagebox.showinfo(
                "Responses",
                "Supported event types are: runs, over_complete. Example inputs: run, runs event, over, end of over.",
            )
            return

        if not ok:
            messagebox.showerror("Responses", msg)
            return
        self._populate_response_table()
        if row_id and self.responses_table.exists(row_id):
            self.responses_table.selection_set(row_id)
            self.responses_table.focus(row_id)
        self._append_commentary_log(f"[{self._ts()}] RESPONSES add  | {row_id or key_input or choice}")

    def _delete_selected_response(self) -> None:
        row_id = self._get_selected_response_id()
        if not row_id:
            return
        rows = {row["id"]: row for row in self.commentary_engine.response_table_rows()}
        row = rows.get(row_id)
        if not row:
            messagebox.showerror("Responses", "Selected row was not found.")
            return
        if not bool(row.get("deletable", False)):
            messagebox.showinfo("Responses", "This row cannot be deleted.")
            return

        if not messagebox.askyesno(
            "Delete Response Variant",
            f"Delete variant '{row.get('variant', '')}'?",
            parent=self,
        ):
            return

        ok, msg = self.commentary_engine.delete_response_template(row_id)
        if not ok:
            messagebox.showerror("Responses", msg)
            return
        self._populate_response_table()
        self._append_commentary_log(f"[{self._ts()}] RESPONSES del  | {row_id}")

    def _pick_commentary_row(self, fixtures):
        if not isinstance(fixtures, list) or not fixtures:
            return None
        preferred_order = {
            "chrome_scorer_session": 0,
            "chrome_dom": 1,
            "chrome_debug": 2,
        }
        best_row = None
        best_rank = 99
        fallback_row = None
        for row in fixtures:
            if not isinstance(row, dict):
                continue
            if fallback_row is None:
                fallback_row = row
            src = str(row.get("liveSource") or "").strip().lower()
            rank = preferred_order.get(src, 99)
            if best_row is None or rank < best_rank:
                best_row = row
                best_rank = rank
                if rank == 0:
                    break
        if best_row is not None and best_rank < 99:
            return best_row
        return fallback_row

    def _extract_commentary_state_from_row(self, row):
        try:
            if not isinstance(row, dict):
                return None
            live_meta = row.get("liveMeta") if isinstance(row.get("liveMeta"), dict) else {}
            batting_team = str(live_meta.get("currentBattingTeam") or "").strip()
            home_team = str(row.get("homeTeam") or "").strip()
            away_team = str(row.get("awayTeam") or "").strip()

            innings = row.get("inningsBreakdown") if isinstance(row.get("inningsBreakdown"), list) else []
            if not batting_team and innings and isinstance(innings[0], dict):
                batting_team = str(innings[0].get("battingTeamName") or "").strip()
            if not batting_team:
                batting_team = home_team or away_team

            bowling_team = ""
            if batting_team and batting_team == home_team:
                bowling_team = away_team
            elif batting_team and batting_team == away_team:
                bowling_team = home_team

            batters = []
            if innings and isinstance(innings[0], dict) and isinstance(innings[0].get("batters"), list):
                batters = innings[0].get("batters")

            striker = ""
            striker_runs = 0
            non_striker = ""
            non_striker_runs = 0
            parsed_batters = []
            seen_batter_names = set()
            for line in batters[:8]:
                text = str(line or "").strip()
                m = re.match(r"^(\*)?\s*([A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+)\s+(\d+)", text)
                if not m:
                    continue
                name = m.group(2).strip()
                key = name.lower()
                if key in seen_batter_names:
                    continue
                seen_batter_names.add(key)
                parsed_batters.append((bool(m.group(1)), name, int(m.group(3))))
                if len(parsed_batters) >= 2:
                    break
            if parsed_batters:
                for is_striker, name, runs in parsed_batters:
                    if is_striker:
                        striker = name
                        striker_runs = runs
                if not striker:
                    striker = parsed_batters[0][1]
                    striker_runs = parsed_batters[0][2]
                others = [x for x in parsed_batters if x[1] != striker]
                if others:
                    non_striker = others[0][1]
                    non_striker_runs = others[0][2]

            score_text = "-"
            if batting_team and batting_team == home_team:
                score_text = str(row.get("homeScore") or "-")
            elif batting_team and batting_team == away_team:
                score_text = str(row.get("awayScore") or "-")
            if score_text == "-":
                for candidate in (row.get("homeScore"), row.get("awayScore")):
                    text = str(candidate or "").strip()
                    if text and text != "-" and re.search(r"\d", text):
                        score_text = text
                        break

            runs = 0
            wickets = 0
            overs = "0"
            lead = score_text.split("(", 1)[0].strip()
            ov_match = re.search(r"\(([^)]+)\)", score_text)
            if ov_match:
                overs = ov_match.group(1).strip()
            if "/" in lead:
                left, right = lead.split("/", 1)
                try:
                    wickets = int(float(left.strip()))
                except Exception:
                    wickets = 0
                try:
                    runs = int(float(right.strip()))
                except Exception:
                    runs = 0
            else:
                try:
                    runs = int(float(lead.strip()))
                except Exception:
                    runs = 0
                wickets = 0

            bowler = ""
            live_current_bowler = str(live_meta.get("currentBowler") or "").strip()
            innings_bowler = ""
            innings_bowler_is_zero = False
            innings_bowler_name = ""
            if innings and isinstance(innings[0], dict):
                innings_bowler = str(innings[0].get("bestBowler") or "").strip()
                if innings_bowler:
                    m = re.match(r"^.*?\s+([0-9]+(?:\.[0-9]+)?)\s*-\s*", innings_bowler)
                    if m:
                        innings_bowler_is_zero = str(m.group(1) or "").strip() in {"0", "0.0"}
                    m_name = re.match(r"^(.*?)\s+[0-9]+(?:\.[0-9]+)?\s*-\s*", innings_bowler)
                    if m_name:
                        innings_bowler_name = str(m_name.group(1) or "").strip()
            # If figures show a 0.0 bowler, prefer that as pre-ball next-over signal.
            if innings_bowler and innings_bowler_is_zero:
                bowler = innings_bowler
            # If live current bowler matches the figures row bowler, prefer figures so
            # we preserve completed-over context (e.g., "4.0 - ...") for spell phrasing.
            elif (
                innings_bowler
                and live_current_bowler
                and innings_bowler_name
                and innings_bowler_name.lower() == live_current_bowler.lower()
            ):
                bowler = innings_bowler
            elif live_current_bowler:
                bowler = live_current_bowler
            elif innings_bowler:
                bowler = innings_bowler
            if not bowler:
                all_bowlers = row.get("allBowlers") if isinstance(row.get("allBowlers"), list) else []
                if all_bowlers:
                    bowler = str(all_bowlers[0] or "").strip()

            latest_event_batter = str(row.get("latestEventBatter") or "").strip()
            latest_event_runs = 0
            try:
                latest_event_runs = int(float(row.get("latestEventRuns") or 0))
            except Exception:
                latest_event_runs = 0
            latest_event_key = str(row.get("latestEventKey") or "").strip()
            latest_event_text = str(row.get("latestEventText") or "").strip()
            latest_dismissal_name = str(row.get("latestDismissalName") or "").strip()
            latest_dismissal_text = str(row.get("latestDismissalText") or "").strip()
            latest_dismissal_runs = -1
            try:
                latest_dismissal_runs = int(float(row.get("latestDismissalRuns")))
            except Exception:
                latest_dismissal_runs = -1
            toss_winner = str(live_meta.get("tossWinner") or "").strip()
            toss_decision = str(live_meta.get("tossDecision") or "").strip().lower()
            if toss_decision == "bowl":
                toss_decision = "field"
            target_total = 0
            over_limit = 0.0
            try:
                target_total = int(float(str(live_meta.get("target") or "").strip() or 0))
            except Exception:
                target_total = 0
            try:
                over_limit = float(str(live_meta.get("overLimit") or "").strip() or 0)
            except Exception:
                over_limit = 0.0
            break_state = str(live_meta.get("breakState") or "").strip()
            result_label = str(row.get("resultLabel") or "").strip()
            over_complete_panel = bool(live_meta.get("overCompletePanel"))
            new_over_panel = bool(live_meta.get("newOverPanel"))

            return CommentaryState(
                batting_team=batting_team,
                bowling_team=bowling_team,
                runs=runs,
                wickets=wickets,
                overs=overs,
                striker=striker,
                striker_runs=striker_runs,
                non_striker=non_striker,
                non_striker_runs=non_striker_runs,
                bowler=bowler,
                source=str(row.get("liveSource") or ""),
                game_status=str(live_meta.get("status") or row.get("gameStatus") or ""),
                latest_event_batter=latest_event_batter,
                latest_event_runs=latest_event_runs,
                latest_event_key=latest_event_key,
                latest_event_text=latest_event_text,
                toss_winner=toss_winner,
                toss_decision=toss_decision,
                target_total=target_total,
                over_limit=over_limit,
                break_state=break_state,
                result_label=result_label,
                latest_dismissal_name=latest_dismissal_name,
                latest_dismissal_runs=latest_dismissal_runs,
                latest_dismissal_text=latest_dismissal_text,
                over_complete_panel=over_complete_panel,
                new_over_panel=new_over_panel,
            )
        except Exception:
            return None

    def _process_commentary_from_fixtures(self, fixtures):
        row = self._pick_commentary_row(fixtures)
        if row is None:
            self.commentary_event_var.set("Event Type: waiting_live_row")
            self.commentary_source_var.set("Source Mode: -")
            return

        state = self._extract_commentary_state_from_row(row)
        if state is None:
            return

        prev_state = self.commentary_engine.previous
        line, event_type = self.commentary_engine.process(state)
        self.last_source_mode = str(row.get("liveSource") or state.source or "-")
        self.commentary_source_var.set(f"Source Mode: {self.last_source_mode}")
        self.commentary_event_var.set(f"Event Type: {event_type}")

        if prev_state is not None:
            runs_delta = state.runs - prev_state.runs
            wickets_delta = state.wickets - prev_state.wickets
            event_changed = bool(
                state.latest_event_key
                and state.latest_event_key != prev_state.latest_event_key
            )
            prev_bowler_name, prev_bowler_ov = self.commentary_engine._extract_bowler_name_and_over_no(
                prev_state.bowler
            )
            cur_bowler_name, cur_bowler_ov = self.commentary_engine._extract_bowler_name_and_over_no(
                state.bowler
            )
            _, prev_bowler_completed_parts, prev_bowler_ball_part = self.commentary_engine._extract_bowler_name_and_over_parts(
                prev_state.bowler
            )
            _, cur_bowler_completed_parts, cur_bowler_ball_part = self.commentary_engine._extract_bowler_name_and_over_parts(
                state.bowler
            )
            bowler_swap_hint = bool(
                str(prev_bowler_name or "").strip()
                and str(cur_bowler_name or "").strip()
                and str(prev_bowler_name).strip().lower() != str(cur_bowler_name).strip().lower()
            )
            should_debug = (
                runs_delta != 0
                or wickets_delta != 0
                or event_changed
                or event_type in {"over_complete", "bowler_change"}
            )
            if should_debug:
                boundary_src = ""
                if event_type == "over_complete":
                    boundary_src = str(getattr(self.commentary_engine, "_last_over_boundary_source", "") or "")
                prev_ball_txt = (
                    str(prev_bowler_ball_part)
                    if prev_bowler_ball_part is not None
                    else "-"
                )
                cur_ball_txt = (
                    str(cur_bowler_ball_part)
                    if cur_bowler_ball_part is not None
                    else "-"
                )
                debug_ts = self._ts()
                debug_lines = [
                    f"[{debug_ts}] DEBUG | src={self.last_source_mode} | score={state.runs}/{state.wickets} ({state.overs}) | delta=+{runs_delta}r +{wickets_delta}w",
                    f"[{debug_ts}] DEBUG | bowl={prev_bowler_name or '-'}(b{prev_ball_txt}) -> {cur_bowler_name or '-'}(b{cur_ball_txt}) | panels=oc:{int(bool(state.over_complete_panel))},no:{int(bool(state.new_over_panel))}",
                    f"[{debug_ts}] DEBUG | swap={int(bowler_swap_hint)} | boundary={boundary_src or '-'} | wait_over_start={int(bool(getattr(self.commentary_engine, '_awaiting_over_start_after_boundary', False)))} | evt={state.latest_event_text or '-'} | batter={state.latest_event_batter or '-'} | runs={state.latest_event_runs}",
                ]
                self._append_commentary_log("\n".join(debug_lines))

        if line:
            self.last_commentary_line = line
            self.last_commentary_event = event_type
            self.last_detected_at = self._ts()
            self._commentary_seq += 1
            self.commentary_line_var.set(f"Latest Line: {line}")
            self.commentary_detected_var.set(f"Detected: {self.last_detected_at}")
            if isinstance(self._tv_state, dict):
                self._tv_state["commentary"] = {
                    "seq": int(self._commentary_seq),
                    "line": str(line),
                    "event": str(event_type or ""),
                    "detectedAt": str(self.last_detected_at or ""),
                    "source": str(self.last_source_mode or ""),
                    "lang": str(self.commentary_engine.language_code or "en"),
                }
            self._append_commentary_log(
                f"[{self.last_detected_at}] DETECTED | {event_type} | {self.last_source_mode} | {line}"
            )

            if self.voice_enabled_var.get() and self.voice_output.voice_available:
                self.last_spoken_at = self._ts()
                self.commentary_spoken_var.set(f"Spoken: {self.last_spoken_at}")
                if event_type == "runs":
                    part_one, part_two = self._split_runs_voice_line(line)
                    if part_one and part_two:
                        self.voice_output.speak_with_pause(part_one, part_two, pause_seconds=2.0)
                    else:
                        self.voice_output.speak(line)
                else:
                    self.voice_output.speak(line)
                self._append_commentary_log(
                    f"[{self.last_spoken_at}] SPOKEN   | {event_type} | {line}"
                )
            else:
                self.commentary_spoken_var.set("Spoken: -")
                reason = "disabled" if not self.voice_enabled_var.get() else "voice_unavailable"
                self._append_commentary_log(
                    f"[{self._ts()}] SKIPPED  | {event_type} | {reason} | {line}"
                )

    def _on_mode_change(self) -> None:
        is_public = self.mode_var.get() == "public"
        if is_public:
            self.client_secret_entry.delete(0, tk.END)
            self.client_secret_entry.config(state=tk.DISABLED)
            self.tenant_entry.config(state=tk.NORMAL)
            self.hint_var.set(
                "Public mode: uses headers x-api-key and x-phq-tenant. Client Secret is not required."
            )
        else:
            self.client_secret_entry.config(state=tk.NORMAL)
            self.tenant_entry.config(state=tk.DISABLED)
            self.tenant_entry.delete(0, tk.END)
            self.hint_var.set(
                "Private mode: uses POST /auth with clientId + clientSecret, then Bearer token."
            )

    def fetch_data(self) -> None:
        self.fetch_button.config(state=tk.DISABLED)
        self.saturday_button.config(state=tk.DISABLED)
        self.status_var.set("Preparing request...")
        self._set_output("")
        thread = threading.Thread(target=self._fetch_data_worker, daemon=True)
        thread.start()

    def fetch_saturday_teams(self) -> None:
        self._cancel_auto_refresh()
        self.fetch_button.config(state=tk.DISABLED)
        self.saturday_button.config(state=tk.DISABLED)
        self.status_var.set("Loading Saturday teams...")
        self._set_output("")
        thread = threading.Thread(target=self._fetch_saturday_teams_worker, daemon=True)
        thread.start()

    def _fetch_data_worker(self) -> None:
        try:
            client_id = self.client_id_entry.get().strip()
            client_secret = self.client_secret_entry.get().strip()
            tenant = self.tenant_entry.get().strip()
            endpoint = self.endpoint_entry.get().strip()
            mode = self.mode_var.get()

            if not client_id:
                raise ValueError("Please enter Client ID / API Key.")
            if not endpoint.startswith("/"):
                raise ValueError("Endpoint Path must start with '/'.")

            header = {"endpoint": endpoint, "fetchedAt": datetime.now(timezone.utc).isoformat()}

            if mode == "private":
                if not client_secret:
                    raise ValueError("Private mode requires Client Secret.")
                self._set_status("Authenticating...")
                token_payload = self._post_json(
                    "/auth", {"clientId": client_id, "clientSecret": client_secret}
                )
                self.token = token_payload["access_token"]
                exp = token_payload.get("exp")
                if exp:
                    header["tokenExpiryUtc"] = datetime.fromtimestamp(exp, tz=timezone.utc).isoformat()
                self._set_status("Fetching endpoint data...")
                data = self._get_json_private(endpoint, self.token)
            else:
                if not tenant:
                    raise ValueError("Public mode requires tenant slug (x-phq-tenant).")
                header["tenant"] = tenant
                self._set_status("Fetching endpoint data...")
                data = self._get_json_public(endpoint, client_id, tenant)

            pretty = json.dumps({"request": header, "response": data}, indent=2)
            self._set_output(pretty)
            self._set_status("Success")
        except Exception as exc:
            fallback_row = None
            try:
                self._set_status("Primary fetch failed. Trying Chrome scorer-session fallback...")
                fallback_row = self._build_row_from_open_scorer_tab()
            except Exception:
                fallback_row = None

            if fallback_row:
                now_local = datetime.now()
                fallback_result = {
                    "date": now_local.strftime("%Y-%m-%d"),
                    "organisationId": "",
                    "tenant": "",
                    "currentSeason": {
                        "id": "",
                        "name": "Scorer Session Fallback",
                        "status": "LIVE",
                    },
                    "matchedSeasonCount": 0,
                    "gradesScanned": 0,
                    "statusesIncluded": sorted(ACTIVE_GAME_STATUSES),
                    "totalTeamsPlaying": 2,
                    "fixturesFound": 1,
                    "fetchError": str(exc),
                }
                self._set_saturday_output(fallback_result, [fallback_row])
                self._set_status("Fallback active (PlayHQ API unavailable)")
                self.after(0, self._schedule_auto_refresh_if_enabled)
            else:
                self._set_output(f"Error:\n{exc}")
                self._set_status("Failed")
        finally:
            self.after(0, lambda: self.fetch_button.config(state=tk.NORMAL))
            self.after(0, lambda: self.saturday_button.config(state=tk.NORMAL))

    def _fetch_saturday_teams_worker(self) -> None:
        try:
            if self.mode_var.get() != "public":
                raise ValueError("Saturday team lookup uses public mode. Set mode to 'public'.")

            api_key = self.client_id_entry.get().strip()
            tenant = self.tenant_entry.get().strip()
            org_id = self.org_id_entry.get().strip()
            target_date = self.date_entry.get().strip()

            if not api_key:
                raise ValueError("Please enter Client ID / API Key.")
            if not tenant:
                raise ValueError("Please enter tenant slug (x-phq-tenant), e.g. ca.")
            if not org_id:
                raise ValueError("Please enter an organisation ID.")
            if not target_date:
                raise ValueError("Please enter a date in YYYY-MM-DD format.")

            self._set_status("Fetching seasons...")
            seasons_payload = self._paginate_public(
                f"/v1/organisations/{org_id}/seasons", api_key, tenant
            )
            seasons = self._extract_items(seasons_payload, ["seasons"])
            if not seasons:
                raise RuntimeError("No seasons returned for this organisation.")

            season = self._pick_active_or_latest(seasons)
            season_id = season.get("id")
            if not season_id:
                raise RuntimeError("Could not determine a season ID.")

            target_season_name = season.get("name")
            matched_seasons = [
                s for s in seasons
                if isinstance(s, dict) and s.get("name") == target_season_name
            ]
            if not matched_seasons:
                matched_seasons = [season]

            grades = []
            season_lookup = {}
            for matched_season in matched_seasons:
                matched_season_id = matched_season.get("id")
                if not matched_season_id:
                    continue
                season_lookup[str(matched_season_id)] = matched_season
                self._set_status(f"Fetching grades for season: {matched_season.get('name', 'Unknown')} ({matched_season.get('status', 'UNKNOWN')})")
                grades_payload = self._paginate_public(f"/v1/seasons/{matched_season_id}/grades", api_key, tenant)
                season_grades = self._extract_items(grades_payload, ["grades"])
                for grade in season_grades:
                    if isinstance(grade, dict):
                        grade_copy = dict(grade)
                        grade_copy["_seasonId"] = str(matched_season_id)
                        grades.append(grade_copy)

            if not grades:
                raise RuntimeError("No grades returned for the matched season set.")

            team_lines = []
            fixture_rows = []
            seen = set()
            all_dates = set()

            for grade in grades:
                grade_id = grade.get("id")
                grade_name = grade.get("name", "Unknown Grade")
                grade_season = season_lookup.get(str(grade.get("_seasonId")), season)
                season_name = grade_season.get("name", "Unknown Season")
                season_status = grade_season.get("status", "UNKNOWN")
                if not grade_id:
                    continue
                self._set_status(f"Fetching games for {season_name} / {grade_name}")
                games_payload = self._get_json_public(f"/v2/grades/{grade_id}/games", api_key, tenant)
                matches, dates_in_grade = self._extract_games_for_date(
                    games_payload,
                    target_date,
                    allowed_statuses=ACTIVE_GAME_STATUSES,
                )
                all_dates.update(dates_in_grade)
                team_map = self._team_map_from_grade_games(games_payload)
                for game in matches:
                    home = self._team_name(game.get("homeTeam"))
                    away = self._team_name(game.get("awayTeam"))
                    if not home and not away:
                        home, away = self._team_names_from_game_team_ids(game, team_map)
                    if not home and not away:
                        home, away = self._fallback_team_names(game)
                    if not home and not away:
                        continue
                    home_id, away_id = self._home_away_team_ids(game)
                    score_map = self._score_map_from_game(game)
                    home_score = self._format_team_score(score_map.get(home_id or ""))
                    away_score = self._format_team_score(score_map.get(away_id or ""))
                    innings_breakdown = []
                    all_bowlers = []
                    all_bowler_overs = []
                    summary_score_map = {}
                    live_meta = {}
                    live_source = "grade_feed"
                    live_errors = []
                    game_id = str(game.get("id") or "")
                    if game_id:
                        try:
                            short_game_id = game_id.split("-")[0]
                            spectator_payload = self._post_graphql_spectator(
                                operation_name="gameViewSpectator",
                                variables={"id": short_game_id, "scope": "BY_PERIOD"},
                                query=SPECTATOR_GAME_VIEW_QUERY,
                            )
                            summary_score_map = self._score_map_from_spectator(spectator_payload)
                            if home_score == "-":
                                home_score = self._format_team_score(summary_score_map.get("home"))
                            if away_score == "-":
                                away_score = self._format_team_score(summary_score_map.get("away"))
                            innings_breakdown = self._innings_breakdown_from_spectator(
                                spectator_payload,
                                home_team_name=home or "?",
                                away_team_name=away or "?",
                                min_runs=0,
                            )
                            live_meta = self._spectator_live_meta(spectator_payload)
                            live_source = "spectator_direct"
                        except Exception as exc:
                            live_errors.append(f"spectator_direct: {exc}")
                            try:
                                self._set_status("Direct live feed blocked. Trying Chrome debug session...")
                                spectator_payload = self._post_graphql_spectator_from_debug_browser(
                                    short_game_id
                                )
                                summary_score_map = self._score_map_from_spectator(spectator_payload)
                                if home_score == "-":
                                    home_score = self._format_team_score(summary_score_map.get("home"))
                                if away_score == "-":
                                    away_score = self._format_team_score(summary_score_map.get("away"))
                                innings_breakdown = self._innings_breakdown_from_spectator(
                                    spectator_payload,
                                    home_team_name=home or "?",
                                    away_team_name=away or "?",
                                    min_runs=0,
                                )
                                live_meta = self._spectator_live_meta(spectator_payload)
                                live_source = "chrome_debug"
                            except Exception as exc:
                                live_errors.append(f"chrome_debug: {exc}")
                                try:
                                    self._set_status("Chrome GraphQL blocked. Reading visible scorecard from Chrome tab...")
                                    dom_live = self._extract_from_chrome_debug_dom(
                                        short_game_id=short_game_id,
                                        full_game_id=game_id,
                                        home_team_name=home or "?",
                                        away_team_name=away or "?",
                                    )
                                    if home_score == "-" and dom_live.get("homeScore"):
                                        home_score = dom_live.get("homeScore")
                                    if away_score == "-" and dom_live.get("awayScore"):
                                        away_score = dom_live.get("awayScore")
                                    if dom_live.get("inningsBreakdown"):
                                        innings_breakdown = dom_live.get("inningsBreakdown")
                                    if dom_live.get("allBowlers"):
                                        all_bowlers = dom_live.get("allBowlers")
                                    all_bowler_overs = (
                                        dom_live.get("allBowlerOvers")
                                        if isinstance(dom_live.get("allBowlerOvers"), list)
                                        else []
                                    )
                                    if dom_live.get("liveMeta"):
                                        live_meta = dom_live.get("liveMeta")
                                    live_source = "chrome_dom"
                                except Exception as exc:
                                    live_errors.append(f"chrome_dom: {exc}")
                                    try:
                                        summary_payload = self._get_json_public(
                                            f"/v2/games/{game_id}/summary", api_key, tenant
                                        )
                                        summary_score_map = self._score_map_from_summary(summary_payload)
                                        if home_score == "-":
                                            home_score = self._format_team_score(
                                                summary_score_map.get(home_id or "")
                                            )
                                        if away_score == "-":
                                            away_score = self._format_team_score(
                                                summary_score_map.get(away_id or "")
                                            )
                                        innings_breakdown = self._innings_breakdown_from_summary(
                                            summary_payload, min_runs=0
                                        )
                                        live_source = "rest_summary"
                                    except Exception:
                                        innings_breakdown = []
                    winner_ids = self._winner_team_ids(game)
                    home_is_winner = bool(home_id and home_id in winner_ids)
                    away_is_winner = bool(away_id and away_id in winner_ids)
                    abandoned = self._is_abandoned(game)
                    result_label = self._result_label(game)

                    line = f"{grade_name}: {home or '?'} {home_score} vs {away or '?'} {away_score}"
                    if abandoned:
                        line += " (ABANDONED)"
                    elif result_label:
                        line += f" ({result_label})"
                    if line not in seen:
                        seen.add(line)
                        team_lines.append(line)
                        fixture_rows.append(
                            {
                                "seasonName": season_name,
                                "seasonStatus": season_status,
                                "grade": grade_name,
                                "gameStatus": str(game.get("status") or "").upper(),
                                "homeTeam": home or "?",
                                "homeScore": home_score,
                                "homeIsWinner": home_is_winner,
                                "awayTeam": away or "?",
                                "awayScore": away_score,
                                "awayIsWinner": away_is_winner,
                                "abandoned": abandoned,
                                "resultLabel": result_label,
                                "inningsBreakdown": innings_breakdown,
                                "allBowlers": all_bowlers,
                                "allBowlerOvers": all_bowler_overs,
                                "liveMeta": live_meta,
                                "liveSource": live_source,
                                "liveErrors": live_errors,
                            }
                        )

            result = {
                "date": target_date,
                "organisationId": org_id,
                "tenant": tenant,
                "currentSeason": {
                    "id": season.get("id"),
                    "name": season.get("name"),
                    "status": season.get("status"),
                },
                "matchedSeasonCount": len(season_lookup),
                "gradesScanned": len(grades),
                "statusesIncluded": sorted(ACTIVE_GAME_STATUSES),
                "totalTeamsPlaying": len(team_lines) * 2,
                "fixturesFound": len(team_lines),
            }
            if not team_lines:
                scorer_row = self._build_row_from_open_scorer_tab()
                if scorer_row:
                    fixture_rows.append(scorer_row)
                    team_lines.append("scorer_session")
                    result["fixturesFound"] = 1
                    result["totalTeamsPlaying"] = 2
            if not team_lines:
                result["availableDates"] = sorted(all_dates)
            self._set_saturday_output(result, fixture_rows)
            self._set_status("Success")
            self.after(0, self._schedule_auto_refresh_if_enabled)
        except Exception as exc:
            self._set_output(f"Error:\n{exc}")
            self._set_status("Failed")
        finally:
            self.after(0, lambda: self.fetch_button.config(state=tk.NORMAL))
            self.after(0, lambda: self.saturday_button.config(state=tk.NORMAL))

    def _post_json(self, path: str, body: dict) -> dict:
        url = BASE_URL + path
        payload = json.dumps(body).encode("utf-8")
        req = request.Request(url=url, data=payload, method="POST")
        req.add_header("Content-Type", "application/json")
        return self._send(req)

    def _get_json_private(self, path: str, token: str) -> dict:
        safe_path = path if "?" not in path else path.split("?")[0] + "?" + parse.urlparse(path).query
        req = request.Request(url=BASE_URL + safe_path, method="GET")
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Accept", "application/json")
        return self._send(req)

    def _get_json_public(self, path: str, api_key: str, tenant: str) -> dict:
        safe_path = path if "?" not in path else path.split("?")[0] + "?" + parse.urlparse(path).query
        req = request.Request(url=BASE_URL + safe_path, method="GET")
        req.add_header("x-api-key", api_key)
        req.add_header("x-phq-tenant", tenant)
        req.add_header("Accept", "application/json")
        return self._send(req)

    def _post_graphql_spectator(self, operation_name: str, variables: dict, query: str) -> dict:
        payload = {
            "operationName": operation_name,
            "variables": variables,
            "query": query,
        }
        req = request.Request(
            url=SPECTATOR_GRAPHQL_URL,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
        )
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        req.add_header("Origin", "https://www.playhq.com")
        req.add_header("User-Agent", "Mozilla/5.0")
        return self._send(req)

    def _post_graphql_spectator_from_debug_browser(self, short_game_id: str) -> dict:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except Exception as exc:
            raise RuntimeError(
                "Playwright is not available. Install with: python -m pip install playwright"
            ) from exc

        script = """
async ({ gameId, query }) => {
  const response = await fetch("https://spectator.playhq.com/graphql", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "accept": "application/json"
    },
    body: JSON.stringify({
      operationName: "gameViewSpectator",
      variables: { id: gameId, scope: "BY_PERIOD" },
      query
    })
  });
  const text = await response.text();
  return { ok: response.ok, status: response.status, text };
}
"""

        highlighted_team = ""
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(CHROME_DEBUG_URL)
            pages = []
            for context in browser.contexts:
                pages.extend(context.pages)
            if not pages:
                raise RuntimeError(
                    "Chrome debug session found, but no open tabs. Open the PlayHQ game tab first."
                )

            target_page = None
            for page in pages:
                url = page.url or ""
                if "playhq.com" in url and short_game_id in url:
                    target_page = page
                    break
            if target_page is None:
                for page in pages:
                    if "playhq.com" in (page.url or ""):
                        target_page = page
                        break
            if target_page is None:
                raise RuntimeError(
                    "No PlayHQ tab found in debug Chrome. Open the PlayHQ game page and try again."
                )

            result = target_page.evaluate(
                script, {"gameId": short_game_id, "query": SPECTATOR_GAME_VIEW_QUERY}
            )

        if not isinstance(result, dict):
            raise RuntimeError("Unexpected response from Chrome debug session.")
        if not result.get("ok"):
            status = result.get("status")
            text = str(result.get("text") or "")[:300]
            raise RuntimeError(f"Chrome debug GraphQL request failed ({status}): {text}")

        body_text = result.get("text")
        if not isinstance(body_text, str) or not body_text.strip():
            raise RuntimeError("Chrome debug GraphQL returned an empty body.")
        try:
            payload = json.loads(body_text)
        except Exception as exc:
            raise RuntimeError("Chrome debug GraphQL returned non-JSON data.") from exc

        if isinstance(payload, dict) and payload.get("errors"):
            raise RuntimeError(f"GraphQL errors: {payload.get('errors')}")
        return payload

    def _extract_from_chrome_debug_dom(
        self,
        short_game_id: str,
        full_game_id: str,
        home_team_name: str,
        away_team_name: str,
    ) -> dict:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except Exception as exc:
            raise RuntimeError(
                "Playwright is not available. Install with: python -m pip install playwright"
            ) from exc

        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(CHROME_DEBUG_URL)
            pages = []
            for context in browser.contexts:
                pages.extend(context.pages)
            if not pages:
                raise RuntimeError("Chrome debug session has no open tabs.")

            target_page = None
            preferred_exact = []
            preferred_short = []
            fallback_exact = []
            fallback_short = []
            score_any = []
            for page in pages:
                url = page.url or ""
                if "ca.score.playhq.com" in url or "/session/" in url:
                    score_any.append(page)
                if "playhq.com" not in url:
                    continue
                if full_game_id and full_game_id in url:
                    if "ca.score.playhq.com" in url or "/session/" in url:
                        preferred_exact.append(page)
                    else:
                        fallback_exact.append(page)
                elif short_game_id and short_game_id in url:
                    if "ca.score.playhq.com" in url or "/session/" in url:
                        preferred_short.append(page)
                    else:
                        fallback_short.append(page)

            if preferred_exact:
                target_page = preferred_exact[0]
            elif preferred_short:
                target_page = preferred_short[0]
            elif fallback_exact:
                target_page = fallback_exact[0]
            elif fallback_short:
                target_page = fallback_short[0]
            elif score_any:
                # Last-resort: use scorer session tab even if URL matching failed.
                target_page = score_any[0]
            if target_page is None:
                raise RuntimeError(
                    f"No PlayHQ game tab for {short_game_id} found in debug Chrome."
                )
            target_url = target_page.url or ""

            front_bowler_line = target_page.evaluate(
                """
() => {
  const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
  const num = (s) => /^\\d+(?:\\.\\d+)?$/.test(clean(s));
  const nameLike = (s) => /^[A-Z][A-Za-z'.`-]+(?:\\s+[A-Z][A-Za-z'.`-]+)+$/.test(clean(s));

  const all = Array.from(document.querySelectorAll('*'));
  for (const el of all) {
    if (clean(el.textContent) !== 'Bowling') continue;
    const container = el.closest('section,article,div,table') || el.parentElement || document.body;
    const rows = Array.from(container.querySelectorAll('tr'));
    for (const row of rows) {
      const cells = Array.from(row.querySelectorAll('td,th')).map(c => clean(c.textContent));
      if (cells.length < 5) continue;
      const [name,o,m,r,w] = cells;
      if (!nameLike(name)) continue;
      if (!(num(o) && num(m) && num(r) && num(w))) continue;
      return `${name} ${o} - ${m} - ${r} - ${w}`;
    }
    const block = clean(container.innerText || '');
    const lines = block.split('\\n').map(clean).filter(Boolean);
    for (let i = 0; i + 4 < lines.length; i++) {
      const name = lines[i], o = lines[i+1], m = lines[i+2], r = lines[i+3], w = lines[i+4];
      if (!nameLike(name)) continue;
      if (!(num(o) && num(m) && num(r) && num(w))) continue;
      return `${name} ${o} - ${m} - ${r} - ${w}`;
    }
  }
  return '';
}
"""
            ) or ""
            body_text = target_page.locator("body").inner_text() or ""
            lines = [line.strip() for line in body_text.splitlines() if line.strip()]
            highlighted_team = self._extract_highlighted_team_from_page(
                target_page, [home_team_name, away_team_name]
            )
            toss_winner, toss_decision = self._extract_toss_from_lines(lines)
            target_total = self._extract_target_from_lines(lines)
            dls_par = self._extract_dls_par_from_lines(lines)
            over_limit = self._extract_over_limit_from_lines(lines)
            break_state = self._detect_break_state(lines)
            new_over_selected = self._is_new_over_selected_without_ball(lines)
            over_complete_panel = self._has_over_complete_panel(lines)
            new_over_panel = self._has_new_over_panel(lines)
            candidate_names = self._candidate_batter_names_from_lines(
                lines,
                home_team_name=home_team_name,
                away_team_name=away_team_name,
            )
            striker_name = self._extract_striker_name_by_candidate_highlight(
                target_page, candidate_names
            )
            live_batters = self._extract_live_batters_from_page(target_page)
            modal_bowlers = self._extract_previous_bowlers_modal_from_page(target_page)
            break_snapshot = self._extract_break_snapshot_from_page(target_page)
            if not striker_name:
                striker_name = self._extract_striker_name_from_page(target_page)
            if not striker_name:
                striker_name = self._extract_striker_name_from_live_batters(live_batters)

        if not lines:
            raise RuntimeError("Scorecard DOM text is empty in PlayHQ tab.")
        break_state = self._detect_break_state(lines)
        is_game_centre = "/game-centre/" in target_url
        current_bowler_name = self._extract_current_bowler_name_from_events_lines(lines)
        if not striker_name:
            striker_name = self._extract_striker_name_from_events_lines(lines)
        figures_by_name = self._extract_front_bowling_figures_map(lines)
        all_bowlers = list(figures_by_name.values()) if isinstance(figures_by_name, dict) else []
        all_bowler_overs = [
            f"{str(x.get('name') or '').strip()} {str(x.get('overs') or '').strip()} ov"
            for x in (modal_bowlers or [])
            if isinstance(x, dict) and str(x.get("name") or "").strip() and str(x.get("overs") or "").strip()
        ]
        # Always prefer strict text-block parsing from the front "Bowling" section
        # (O/M/R/W headers), which avoids modal "Previous bowlers" data.
        strict_front_bowler = self._extract_front_bowler_from_lines(lines)
        if current_bowler_name and current_bowler_name in figures_by_name:
            strict_front_bowler = figures_by_name.get(current_bowler_name) or strict_front_bowler
        if strict_front_bowler:
            front_bowler_line = strict_front_bowler

        home_score, away_score = self._extract_header_scores_from_lines(
            lines, home_team_name, away_team_name
        )
        if home_score == "-" and away_score == "-":
            home_score, away_score = self._extract_scores_from_top_lines(
                lines, home_team_name, away_team_name
            )
        innings_breakdown = self._extract_batters_from_lines(
            lines,
            min_runs=0,
            home_team_name=home_team_name,
            away_team_name=away_team_name,
            front_bowler_line=str(front_bowler_line or ""),
            striker_name=str(striker_name or ""),
        )
        if not innings_breakdown:
            innings_breakdown = self._extract_batters_from_scorer_lines(
                lines,
                home_team_name=home_team_name,
                away_team_name=away_team_name,
                front_bowler_line=str(front_bowler_line or ""),
                striker_name=str(striker_name or ""),
                min_runs=0,
            )
        if live_batters and innings_breakdown:
            innings_breakdown[0]["batters"] = live_batters
        elif innings_breakdown and striker_name:
            updated = []
            for b in innings_breakdown[0].get("batters", []):
                updated.append(self._mark_striker_in_line(b, striker_name))
            innings_breakdown[0]["batters"] = updated
        if innings_breakdown and highlighted_team:
            innings_breakdown[0]["battingTeamName"] = highlighted_team
        if break_state and is_game_centre and isinstance(break_snapshot, dict):
            bs_batting = break_snapshot.get("batting") if isinstance(break_snapshot.get("batting"), list) else []
            bs_bowling = break_snapshot.get("bowling") if isinstance(break_snapshot.get("bowling"), list) else []
            if bs_batting:
                innings_breakdown = [
                    {
                        "battingTeamName": highlighted_team or home_team_name or away_team_name or "Batting Team",
                        "batters": bs_batting,
                        "bestBowler": "",
                        "battingSide": "",
                        "periodKey": "",
                    }
                ]
            if bs_bowling:
                all_bowlers = bs_bowling
        result_label = self._extract_result_label_from_lines(lines)
        status = ""
        if "IN PROGRESS" in lines:
            status = "LIVE"
        elif "COMPLETE" in lines:
            status = "FINAL"
        elif "PENDING" in lines:
            status = "PENDING"
        (
            latest_event_batter,
            latest_event_runs,
            latest_event_key,
            latest_event_text,
        ) = self._extract_latest_scoring_event_from_lines(lines)
        latest_wicket_event_text, _latest_wicket_event_key = self._extract_latest_wicket_event_from_lines(lines)
        dismissal_name, dismissal_runs, dismissal_text = self._extract_latest_dismissal_from_lines(
            lines,
            batting_team_hint=highlighted_team or "",
        )
        if latest_wicket_event_text:
            dismissal_text = latest_wicket_event_text
        if (not latest_event_text) and latest_wicket_event_text:
            latest_event_text = latest_wicket_event_text

        return {
            "homeScore": home_score,
            "awayScore": away_score,
            "resultLabel": result_label or "",
            "inningsBreakdown": innings_breakdown,
            "allBowlers": all_bowlers,
            "allBowlerOvers": all_bowler_overs,
            "latestEventBatter": latest_event_batter or "",
            "latestEventRuns": int(latest_event_runs or 0),
            "latestEventKey": latest_event_key or "",
            "latestEventText": latest_event_text or "",
            "latestDismissalName": dismissal_name or "",
            "latestDismissalRuns": int(dismissal_runs) if isinstance(dismissal_runs, int) else -1,
            "latestDismissalText": dismissal_text or "",
            "liveMeta": {
                "currentPeriod": "",
                "currentSide": "",
                "currentBattingTeam": highlighted_team or "",
                "currentBowler": current_bowler_name or "",
                "tossWinner": toss_winner or "",
                "tossDecision": toss_decision or "",
                "target": target_total or "",
                "dlsPar": dls_par or "",
                "overLimit": over_limit or "",
                "newOverSelected": bool(new_over_selected),
                "overCompletePanel": bool(over_complete_panel),
                "newOverPanel": bool(new_over_panel),
                "breakState": break_state or "",
                "updatedAt": "",
                "status": status,
            },
        }

    def _build_row_from_open_scorer_tab(self):
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except Exception:
            return None

        game_centre_bowlers = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(CHROME_DEBUG_URL)
            pages = []
            for context in browser.contexts:
                pages.extend(context.pages)

            target_page = None
            for page in pages:
                url = page.url or ""
                if "ca.score.playhq.com" in url and "/session/" in url and "/games/" in url:
                    target_page = page
                    break
            if target_page is None:
                return None

            body_text = target_page.locator("body").inner_text() or ""
            lines = [line.strip() for line in body_text.splitlines() if line.strip()]
            toss_winner, toss_decision = self._extract_toss_from_lines(lines)
            target_total = self._extract_target_from_lines(lines)
            dls_par = self._extract_dls_par_from_lines(lines)
            over_limit = self._extract_over_limit_from_lines(lines)
            break_state = self._detect_break_state(lines)
            result_label = self._extract_result_label_from_lines(lines)
            new_over_selected = self._is_new_over_selected_without_ball(lines)
            over_complete_panel = self._has_over_complete_panel(lines)
            new_over_panel = self._has_new_over_panel(lines)
            named_scores = self._extract_named_team_scores_from_lines(lines)
            pre_teams = [(str(x.get("team") or ""), str(x.get("scoreToken") or "")) for x in named_scores]
            if len(pre_teams) < 2:
                pre_teams = self._extract_score_pairs_from_scorer_lines(lines)
            highlighted_team = ""
            if len(pre_teams) >= 2:
                highlighted_team = self._extract_highlighted_team_from_page(
                    target_page, [pre_teams[0][0], pre_teams[1][0]]
                )
            short_game_id = ""
            url_match = re.search(
                r"/games/([0-9a-fA-F-]+)",
                str(target_page.url or ""),
                re.IGNORECASE,
            )
            if url_match:
                short_game_id = str(url_match.group(1)).split("-", 1)[0].lower()
            home_guess = pre_teams[0][0] if len(pre_teams) >= 1 else ""
            away_guess = pre_teams[1][0] if len(pre_teams) >= 2 else ""
            if break_state:
                game_centre_bowlers = self._extract_bowling_from_open_game_centre_pages(
                    pages=pages,
                    exclude_page=target_page,
                    short_game_id=short_game_id,
                    home_team_name=home_guess,
                    away_team_name=away_guess,
                )
            candidate_names = self._candidate_batter_names_from_lines(
                lines,
                home_team_name="",
                away_team_name="",
            )
            striker_name = self._extract_striker_name_by_candidate_highlight(
                target_page, candidate_names
            )
            live_batters = self._extract_live_batters_from_page(target_page)
            modal_bowlers = self._extract_previous_bowlers_modal_from_page(target_page)
            if not striker_name:
                striker_name = self._extract_striker_name_from_page(target_page)
            if not striker_name:
                striker_name = self._extract_striker_name_from_live_batters(live_batters)

        if not lines:
            return None

        named_scores = self._extract_named_team_scores_from_lines(lines)
        teams_scores = [(str(x.get("team") or ""), str(x.get("scoreToken") or "")) for x in named_scores]
        if len(teams_scores) < 2:
            teams_scores = self._extract_score_pairs_from_scorer_lines(lines)
        if len(teams_scores) < 2:
            return None

        (
            latest_event_batter,
            latest_event_runs,
            latest_event_key,
            latest_event_text,
        ) = self._extract_latest_scoring_event_from_lines(lines)
        latest_wicket_event_text, _latest_wicket_event_key = self._extract_latest_wicket_event_from_lines(
            lines
        )

        home_team, home_token = teams_scores[0]
        away_team, away_token = teams_scores[1]
        home_overs_token = None
        away_overs_token = None
        if len(named_scores) >= 2:
            home_overs_token = named_scores[0].get("oversToken")
            away_overs_token = named_scores[1].get("oversToken")
        home_score = (
            self._format_score_token(home_token, home_overs_token) if home_token != "-" else "-"
        )
        away_score = (
            self._format_score_token(away_token, away_overs_token) if away_token != "-" else "-"
        )
        top_overs = self._extract_top_overs_from_scorer_lines(lines)
        batting_team = highlighted_team or self._guess_batting_team_from_score_pairs(teams_scores)
        if top_overs:
            if batting_team == home_team:
                home_score = self._attach_overs_to_formatted_score(home_score, top_overs)
            elif batting_team == away_team:
                away_score = self._attach_overs_to_formatted_score(away_score, top_overs)
        figures_by_name = self._extract_front_bowling_figures_map(lines)
        all_bowlers = list(figures_by_name.values())
        all_bowler_overs = [
            f"{str(x.get('name') or '').strip()} {str(x.get('overs') or '').strip()} ov"
            for x in (modal_bowlers or [])
            if isinstance(x, dict) and str(x.get("name") or "").strip() and str(x.get("overs") or "").strip()
        ]
        if isinstance(game_centre_bowlers, list) and game_centre_bowlers:
            merged = []
            seen = set()
            for b in list(game_centre_bowlers) + list(all_bowlers):
                text = str(b or "").strip()
                if not text or text in seen:
                    continue
                seen.add(text)
                merged.append(text)
            if merged:
                all_bowlers = merged
        current_bowler_name = self._extract_current_bowler_name_from_events_lines(lines)
        if bool(new_over_panel) and isinstance(modal_bowlers, list):
            selected_modal = None
            for mb in modal_bowlers:
                if isinstance(mb, dict) and bool(mb.get("selected")) and str(mb.get("name") or "").strip():
                    selected_modal = str(mb.get("name") or "").strip()
                    break
            if selected_modal:
                current_bowler_name = selected_modal
        front_bowler = self._extract_front_bowler_from_lines(lines)
        if current_bowler_name and current_bowler_name in figures_by_name:
            front_bowler = figures_by_name.get(current_bowler_name) or front_bowler
        if not front_bowler and current_bowler_name:
            front_bowler = current_bowler_name
        if not striker_name:
            striker_name = self._extract_striker_name_from_events_lines(lines)
        innings = self._extract_batters_from_scorer_lines(
            lines,
            home_team_name=home_team,
            away_team_name=away_team,
            front_bowler_line=front_bowler,
            striker_name=str(striker_name or ""),
            min_runs=0,
        )
        if live_batters and innings:
            innings[0]["batters"] = live_batters
        elif innings and striker_name:
            updated = []
            for b in innings[0].get("batters", []):
                updated.append(self._mark_striker_in_line(b, striker_name))
            innings[0]["batters"] = updated
        if innings and batting_team:
            innings[0]["battingTeamName"] = batting_team

        status = ""
        for token in lines[:30]:
            t = str(token).strip().upper()
            if t in {"LIVE", "PENDING", "FINAL", "COMPLETE", "IN PROGRESS"}:
                status = "LIVE" if t == "IN PROGRESS" else t
                break
        dismissal_name, dismissal_runs, dismissal_text = self._extract_latest_dismissal_from_lines(
            lines,
            batting_team_hint=batting_team or "",
        )
        if latest_wicket_event_text:
            dismissal_text = latest_wicket_event_text

        return {
            "seasonName": "Live Session",
            "seasonStatus": "-",
            "grade": "Scorer Session",
            "gameStatus": status,
            "homeTeam": home_team,
            "homeScore": home_score,
            "homeIsWinner": False,
            "awayTeam": away_team,
            "awayScore": away_score,
            "awayIsWinner": False,
            "abandoned": False,
            "resultLabel": result_label or "",
            "inningsBreakdown": innings,
            "allBowlers": all_bowlers,
            "allBowlerOvers": all_bowler_overs,
            "latestEventBatter": latest_event_batter or "",
            "latestEventRuns": int(latest_event_runs or 0),
            "latestEventKey": latest_event_key or "",
            "latestEventText": latest_event_text or "",
            "latestDismissalName": dismissal_name or "",
            "latestDismissalRuns": int(dismissal_runs) if isinstance(dismissal_runs, int) else -1,
            "latestDismissalText": dismissal_text or "",
            "liveMeta": {
                "currentPeriod": "",
                "currentSide": "",
                "currentBattingTeam": batting_team or "",
                "currentBowler": current_bowler_name or "",
                "tossWinner": toss_winner or "",
                "tossDecision": toss_decision or "",
                "target": target_total or "",
                "dlsPar": dls_par or "",
                "overLimit": over_limit or "",
                "newOverSelected": bool(new_over_selected),
                "overCompletePanel": bool(over_complete_panel),
                "newOverPanel": bool(new_over_panel),
                "breakState": break_state or "",
                "updatedAt": "",
                "status": status,
            },
            "liveSource": "chrome_scorer_session",
            "liveErrors": [],
        }

    def _extract_latest_scoring_event_from_lines(self, lines):
        if not isinstance(lines, list):
            return "", 0, "", ""
        start = 0
        for i, token in enumerate(lines):
            if str(token or "").strip().upper() == "EVENTS":
                start = i
                break
        window = lines[start : start + 220]

        def parse_event_text(text: str):
            name_pat = r"([A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)*)"
            m = re.search(
                rf"\b{name_pat}\s+made\s+(\d+)\s+runs?\b",
                text,
                re.IGNORECASE,
            )
            if m:
                return m.group(1).strip(), int(m.group(2)), text

            m = re.search(
                rf"\b{name_pat}\s+made\s+(one|two|three|four|five|six)\s+runs?\b",
                text,
                re.IGNORECASE,
            )
            if m:
                words = {
                    "one": 1,
                    "two": 2,
                    "three": 3,
                    "four": 4,
                    "five": 5,
                    "six": 6,
                }
                return m.group(1).strip(), int(words.get(str(m.group(2)).lower(), 0)), text

            m = re.search(
                rf"\b{name_pat}\s+hit\s+a\s+FOUR\b",
                text,
                re.IGNORECASE,
            )
            if m:
                return m.group(1).strip(), 4, text

            m = re.search(
                rf"\b{name_pat}\s+hit\s+a\s+SIX\b",
                text,
                re.IGNORECASE,
            )
            if m:
                return m.group(1).strip(), 6, text

            # Wicket/dismissal lines (run count 0, still useful for commentary text).
            m = re.search(
                rf"\b{name_pat}\s+(?:is\s+)?out\b",
                text,
                re.IGNORECASE,
            )
            if m:
                return m.group(1).strip(), 0, text
            if re.search(r"\bwicket\b", text, re.IGNORECASE):
                return "", 0, text
            if re.search(r"\bdismiss(?:ed|al)\b", text, re.IGNORECASE):
                return "", 0, text
            return None

        def with_key(seq):
            last_ball = ""
            candidates = []
            ball_tokens = []

            def ball_rank(ball_text: str) -> int:
                m = re.match(r"^(\d+)\.(\d+)$", str(ball_text or "").strip())
                if not m:
                    return -1
                try:
                    return int(m.group(1)) * 10 + int(m.group(2))
                except Exception:
                    return -1

            for token in seq:
                text = str(token or "").strip()
                if not text:
                    continue
                if re.fullmatch(r"\d+\.\d+", text):
                    last_ball = text
                    if not ball_tokens or ball_tokens[-1] != text:
                        ball_tokens.append(text)
                    continue
                parsed = parse_event_text(text)
                if parsed:
                    batter, runs, raw = parsed
                    key = f"{last_ball}|{batter.lower()}|{runs}|{raw.lower()}"
                    candidates.append((batter, int(runs), key, raw, last_ball))
            if not candidates:
                return None

            newest_first = True
            if len(ball_tokens) >= 2:
                r1 = ball_rank(ball_tokens[0])
                r2 = ball_rank(ball_tokens[1])
                if r1 >= 0 and r2 >= 0:
                    newest_first = r1 > r2

            ordered = candidates if newest_first else list(reversed(candidates))
            for batter, runs, key, raw, ball in ordered:
                if str(ball or "").strip():
                    return batter, int(runs), key, raw
            batter, runs, key, raw, _ = ordered[0]
            return batter, int(runs), key, raw

        parsed = with_key(window)
        if parsed:
            return parsed

        parsed = with_key(lines)
        if parsed:
            return parsed

        # No explicit scoring event found.
        for token in window:
            text = str(token or "").strip()
            if text and re.fullmatch(r"\d+\.\d+", text):
                return "", 0, f"{text}|no_event", ""
        return "", 0, "", ""

    def _extract_latest_wicket_event_from_lines(self, lines):
        if not isinstance(lines, list):
            return "", ""
        start = 0
        for i, token in enumerate(lines):
            if str(token or "").strip().upper() == "EVENTS":
                start = i
                break
        window = lines[start : start + 260]

        def is_wicket_text(text: str) -> bool:
            t = str(text or "").strip()
            if not t:
                return False
            low = t.lower()
            # Avoid run/extras text that often appears around deliveries.
            if re.search(
                r"\b(dot ball|made \d+ runs?|hit a four|hit a six|wide|no ball|no-ball|bye|leg bye)\b",
                low,
            ):
                return False
            if re.search(
                r"\b(wicket|out|caught|bowled|lbw|leg before wicket|stumped|run out|hit wicket|retired|timed out|obstructing)\b",
                low,
            ):
                return True
            return False

        def ball_rank(ball_text: str) -> int:
            m = re.match(r"^(\d+)\.(\d+)$", str(ball_text or "").strip())
            if not m:
                return -1
            try:
                return int(m.group(1)) * 10 + int(m.group(2))
            except Exception:
                return -1

        last_ball = ""
        ball_tokens = []
        candidates = []
        for idx, token in enumerate(window):
            text = str(token or "").strip()
            if not text:
                continue
            if re.fullmatch(r"\d+\.\d+", text):
                last_ball = text
                if not ball_tokens or ball_tokens[-1] != text:
                    ball_tokens.append(text)
                continue
            # Join common two-line dismissal fragments:
            # "X was caught by" + "Fielder Name"
            # "X was bowled by" + "Bowler Name"
            if re.search(r"\b(caught by|bowled by|run out by|stumped by)\s*$", text, re.IGNORECASE):
                nxt = str(window[idx + 1] or "").strip() if (idx + 1) < len(window) else ""
                if re.match(r"^[A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+$", nxt):
                    text = f"{text} {nxt}".strip()
            if is_wicket_text(text):
                key = f"{last_ball}|{text.lower()}"
                candidates.append((key, text))
        if not candidates:
            return "", ""

        newest_first = True
        if len(ball_tokens) >= 2:
            r1 = ball_rank(ball_tokens[0])
            r2 = ball_rank(ball_tokens[1])
            if r1 >= 0 and r2 >= 0:
                newest_first = r1 > r2
        ordered = candidates if newest_first else list(reversed(candidates))
        key, text = ordered[0]
        return str(text or ""), str(key or "")

    def _extract_named_team_scores_from_lines(self, lines):
        if not isinstance(lines, list):
            return []
        results = []
        seen = set()
        ignore = {
            "Options",
            "Scorecard",
            "FAQ",
            "EN",
            "Primary",
            "Live",
            "LIVE",
            "1st Innings",
            "Rain Delay",
            "RAIN DELAY",
            "Innings Break",
            "INNINGS BREAK",
            "Drinks Break",
            "DRINKS BREAK",
            "Lunch",
            "LUNCH",
            "Tea",
            "TEA",
            "Stumps",
            "STUMPS",
            "New Over",
            "NEW OVER",
            "Over Complete",
            "OVER COMPLETE",
            "Bowler",
            "Batters",
        }
        # Examples:
        # "Blue Mountains: 1/72 (20)"
        # "Lithgow 0/73 (14.5)"
        pat = re.compile(
            r"^([A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)*)\s*:?\s*(\d+/\d+|-)(?:\s*\(([^)]+)\))?$"
        )
        for token in lines[:140]:
            text = re.sub(r"\s+", " ", str(token or "")).strip()
            if not text:
                continue
            m = pat.match(text)
            if not m:
                continue
            name = str(m.group(1) or "").strip()
            if not name or name in ignore:
                continue
            score_token = str(m.group(2) or "").strip()
            overs_token = str(m.group(3) or "").strip()
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            formatted = self._format_score_token(score_token, overs_token if overs_token else None)
            if formatted == "-":
                continue
            results.append(
                {
                    "team": name,
                    "scoreToken": score_token,
                    "oversToken": overs_token,
                    "formatted": formatted,
                }
            )
            if len(results) >= 2:
                break
        return results

    def _extract_bowling_from_open_game_centre_pages(
        self,
        pages,
        exclude_page=None,
        short_game_id="",
        home_team_name="",
        away_team_name="",
    ):
        if not isinstance(pages, list):
            return []
        short_id = str(short_game_id or "").strip().lower()
        want_home = str(home_team_name or "").strip()
        want_away = str(away_team_name or "").strip()
        for page in pages:
            if exclude_page is not None and page == exclude_page:
                continue
            try:
                url = str(page.url or "")
            except Exception:
                continue
            lower_url = url.lower()
            if "playhq.com" not in lower_url or "/game-centre/" not in lower_url:
                continue

            id_match = bool(short_id and short_id in lower_url)
            body_text = ""
            try:
                body_text = page.locator("body").inner_text() or ""
            except Exception:
                body_text = ""
            body_upper = body_text.upper()
            teams_match = bool(
                want_home
                and want_away
                and want_home.upper() in body_upper
                and want_away.upper() in body_upper
            )
            if not id_match and not teams_match:
                continue

            snapshot = self._extract_break_snapshot_from_page(page)
            bowling = snapshot.get("bowling") if isinstance(snapshot, dict) else []
            if isinstance(bowling, list):
                cleaned = []
                seen = set()
                for b in bowling:
                    text = str(b or "").strip()
                    if not text or text in seen:
                        continue
                    seen.add(text)
                    cleaned.append(text)
                if cleaned:
                    return cleaned

            lines = [x.strip() for x in body_text.splitlines() if str(x).strip()]
            figures = self._extract_front_bowling_figures_map(lines)
            if isinstance(figures, dict) and figures:
                cleaned = []
                seen = set()
                for b in figures.values():
                    text = str(b or "").strip()
                    if not text or text in seen:
                        continue
                    seen.add(text)
                    cleaned.append(text)
                if cleaned:
                    return cleaned
        return []

    def _extract_score_pairs_from_scorer_lines(self, lines):
        pairs = []
        # Allow both single-word and multi-word team names (e.g. "Lithgow", "Blue Mountains").
        name_re = re.compile(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)*$")
        score_re = re.compile(r"^\d+/\d+$")
        ignore = {
            "Options",
            "Scorecard",
            "FAQ",
            "EN",
            "Primary",
            "Live",
            "LIVE",
            "1st Innings",
            "Rain Delay",
            "RAIN DELAY",
            "Innings Break",
            "INNINGS BREAK",
            "Drinks Break",
            "DRINKS BREAK",
            "Lunch",
            "LUNCH",
            "Tea",
            "TEA",
            "Stumps",
            "STUMPS",
            "New Over",
            "NEW OVER",
            "Over Complete",
            "OVER COMPLETE",
        }
        top = lines[:80]

        # Prefer mapping each team name to a nearby following score token.
        for i, token in enumerate(top):
            name = str(token).strip()
            if name in ignore:
                continue
            if not name_re.match(name):
                continue
            if name in [x[0] for x in pairs]:
                continue
            found = None
            for j in range(i + 1, min(i + 8, len(top))):
                val = str(top[j]).strip()
                if score_re.match(val) or val == "-":
                    found = val
                    break
            if found is None:
                continue
            pairs.append((name, found))
            if len(pairs) >= 2:
                break

        # Fallback: previous-token pairing.
        if len(pairs) < 2:
            for i, token in enumerate(top):
                tok = str(token)
                if not score_re.match(tok) and tok != "-":
                    continue
                if i == 0:
                    continue
                name = str(top[i - 1]).strip()
                if name in ignore:
                    continue
                if not name_re.match(name):
                    continue
                if name not in [x[0] for x in pairs]:
                    pairs.append((name, tok))
                if len(pairs) >= 2:
                    break
        return pairs

    def _extract_top_overs_from_scorer_lines(self, lines):
        if not isinstance(lines, list):
            return ""
        # 1) Preferred: explicit top-panel bracket format, e.g. "(28.2)"
        for token in lines[:40]:
            t = str(token).strip()
            m = re.match(r"^\((\d+(?:\.\d+)?)\)$", t)
            if m:
                return self._normalize_over_display(m.group(1))
        # 2) If the scorer overlay is open, use "Over Complete" panel value directly.
        over_complete_idx = None
        for i, token in enumerate(lines):
            if str(token).strip().upper() == "OVER COMPLETE":
                over_complete_idx = i
                break
        if over_complete_idx is not None:
            panel = lines[over_complete_idx : over_complete_idx + 120]
            for token in panel:
                t = str(token).strip()
                m = re.match(r"^Over\s+(\d+)$", t, re.IGNORECASE)
                if m:
                    return m.group(1)
        # 3) Fallback: latest delivery marker from Events block only, e.g. "4.1"
        events_idx = None
        for i, token in enumerate(lines):
            if str(token).strip().upper() == "EVENTS":
                events_idx = i
                break
        if events_idx is not None:
            window = lines[events_idx : events_idx + 260]
            best_over = -1
            best_ball = -1
            best_text = ""
            for token in window:
                t = str(token).strip()
                m = re.match(r"^(\d+)\.(\d+)$", t)
                if not m:
                    continue
                try:
                    over_no = int(m.group(1))
                    ball_no = int(m.group(2))
                except Exception:
                    continue
                # Live delivery markers are X.1 to X.6.
                # Do not allow X.0 here, otherwise batting SR values like "50.0"
                # can be misread as overs.
                if ball_no < 1 or ball_no > 6:
                    continue
                if over_no > best_over or (over_no == best_over and ball_no > best_ball):
                    best_over = over_no
                    best_ball = ball_no
                    best_text = f"{over_no}.{ball_no}"
            if best_text:
                return self._normalize_over_display(best_text)

            # 4) Last resort inside Events block: "Over N" heading.
            best_heading = -1
            for token in window:
                t = str(token).strip()
                m = re.match(r"^Over\s+(\d+)$", t, re.IGNORECASE)
                if not m:
                    continue
                try:
                    n = int(m.group(1))
                except Exception:
                    continue
                if n > best_heading:
                    best_heading = n
            if best_heading >= 0:
                return str(best_heading)
        return ""

    def _normalize_over_display(self, overs_token):
        t = str(overs_token or "").strip()
        m = re.match(r"^(\d+)\.(\d+)$", t)
        if not m:
            return t
        over_no = int(m.group(1))
        ball_no = int(m.group(2))
        # If an over is complete (X.6), display the whole-over count as X+1.
        if ball_no == 6:
            return str(over_no + 1)
        return t

    def _guess_batting_team_from_score_pairs(self, teams_scores):
        if not isinstance(teams_scores, list) or len(teams_scores) < 2:
            return ""
        a_name, a_score = teams_scores[0]
        b_name, b_score = teams_scores[1]

        def runs(score_token):
            t = str(score_token or "")
            if "/" not in t:
                return -1
            try:
                return int(t.split("/", 1)[1])
            except Exception:
                return -1

        a_runs = runs(a_score)
        b_runs = runs(b_score)
        if a_runs > b_runs:
            return a_name
        if b_runs > a_runs:
            return b_name
        return a_name

    def _attach_overs_to_formatted_score(self, formatted_score, overs):
        if not isinstance(formatted_score, str):
            return formatted_score
        lead = formatted_score.split("(", 1)[0].strip()
        if not lead:
            return formatted_score
        return f"{lead} ({overs})"

    def _extract_header_scores_from_lines(self, lines, home_team_name, away_team_name):
        if not isinstance(lines, list):
            return "-", "-"

        status_markers = {"IN PROGRESS", "PENDING", "COMPLETE", "FINAL"}
        start_idx = 0
        for i, line in enumerate(lines):
            if line in status_markers:
                start_idx = i
                break

        end_idx = len(lines)
        for i in range(start_idx, len(lines)):
            token = lines[i]
            if token.startswith("Last updated") or token == "Scorecard" or token.endswith(", Monday, 30 Mar 2026"):
                end_idx = i
                break

        segment = lines[start_idx:end_idx]
        if not segment:
            return "-", "-"

        team_order = []
        for token in segment:
            if token == home_team_name and home_team_name not in team_order:
                team_order.append(home_team_name)
            elif token == away_team_name and away_team_name not in team_order:
                team_order.append(away_team_name)
            if len(team_order) == 2:
                break
        if len(team_order) < 2:
            team_order = [home_team_name, away_team_name]

        score_entries = []
        i = 0
        while i < len(segment):
            token = segment[i]
            if re.match(r"^\d+/\d+$", token):
                overs = "-"
                if i + 1 < len(segment) and re.match(r"^\(\d+(?:\.\d+)?\)$", segment[i + 1]):
                    overs = segment[i + 1].strip("()")
                    i += 1
                score_entries.append(self._format_score_token(token, overs))
            elif token == "-":
                score_entries.append("-")
            if len(score_entries) >= 2:
                break
            i += 1

        if not score_entries:
            return "-", "-"
        if len(score_entries) == 1:
            score_entries.append("-")

        mapping = {
            team_order[0]: score_entries[0],
            team_order[1]: score_entries[1],
        }
        return mapping.get(home_team_name, "-"), mapping.get(away_team_name, "-")

    def _format_score_token(self, score_token, overs_token):
        if score_token == "-":
            return "-"
        wickets = None
        runs = None
        parts = score_token.split("/", 1)
        if len(parts) != 2:
            return "-"
        try:
            wickets = float(parts[0])
            runs = float(parts[1])
        except Exception:
            return "-"
        overs_num = None
        if overs_token and overs_token != "-":
            try:
                overs_num = float(overs_token)
            except Exception:
                overs_num = None
        return self._format_team_score({"wickets": wickets, "score": runs, "overs": overs_num})

    def _extract_scores_from_top_lines(self, lines, home_team_name, away_team_name):
        if not isinstance(lines, list):
            return "-", "-"

        def score_after_team(team_name):
            if not team_name:
                return "-"
            for i, token in enumerate(lines[:80]):
                if str(token).strip().lower() != str(team_name).strip().lower():
                    continue
                for j in range(i + 1, min(i + 8, len(lines))):
                    val = str(lines[j]).strip()
                    if val == "-":
                        return "-"
                    if re.match(r"^\d+/\d+$", val):
                        overs = None
                        if j + 1 < len(lines):
                            next_val = str(lines[j + 1]).strip()
                            m = re.match(r"^\((\d+(?:\.\d+)?)\)$", next_val)
                            if m:
                                try:
                                    overs = float(m.group(1))
                                except Exception:
                                    overs = None
                        parts = val.split("/", 1)
                        try:
                            wk = float(parts[0])
                            runs = float(parts[1])
                            return self._format_team_score({"wickets": wk, "score": runs, "overs": overs})
                        except Exception:
                            return val
            return "-"

        return score_after_team(home_team_name), score_after_team(away_team_name)

    def _extract_batters_from_lines(
        self,
        lines,
        min_runs=0,
        home_team_name="",
        away_team_name="",
        front_bowler_line="",
        striker_name="",
    ):
        if not isinstance(lines, list):
            return []
        current_bowlers = self._extract_current_bowlers_from_lines(lines)
        innings = []
        for idx, line in enumerate(lines):
            if not line.endswith(" Batting"):
                continue
            team_name = line.replace(" Batting", "").strip()
            if not team_name:
                continue
            start_idx = idx + 1
            end_idx = len(lines)
            for j in range(start_idx, len(lines)):
                if lines[j] in {"Extras", "Total"} or lines[j].endswith(" Bowling"):
                    end_idx = j
                    break
            section = lines[start_idx:end_idx]
            batters = []
            for j in range(len(section) - 2):
                name = section[j]
                dismissal = section[j + 1]
                runs_token = section[j + 2]
                balls_token = section[j + 3] if j + 3 < len(section) else ""
                if not name or name in {"BATTERS", "R", "B", "4S", "6S", "SR"}:
                    continue
                if dismissal in {"BATTERS", "R", "B", "4S", "6S", "SR"}:
                    continue
                if "not out" not in dismissal.lower():
                    continue
                if not re.match(r"^\d+\*?$", runs_token):
                    continue
                if not re.match(r"^\d+$", balls_token):
                    continue
                runs = int(runs_token.replace("*", ""))
                balls = int(balls_token)
                if runs < min_runs:
                    continue
                if name.lower() in {"not out", "out", "-"}:
                    continue
                if not re.match(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+$", name):
                    continue
                candidate = f"{name} {runs} ({balls})"
                candidate = self._mark_striker_in_line(candidate, striker_name)
                if candidate not in batters:
                    batters.append(candidate)
            if batters:
                bowler_line = front_bowler_line or current_bowlers.get("__generic__", "")
                innings.append(
                    {
                        "battingTeamName": team_name,
                        "battingSide": "",
                        "periodKey": "",
                        "batters": batters,
                        "bestBowler": bowler_line,
                    }
                )
        return innings

    def _extract_latest_dismissal_from_lines(self, lines, batting_team_hint=""):
        if not isinstance(lines, list):
            return "", -1, ""

        hint = str(batting_team_hint or "").strip().lower()
        dismissed = []

        def looks_like_dismissal_text(text: str) -> bool:
            t = re.sub(r"\s+", " ", str(text or "")).strip().lower()
            if not t:
                return False
            if t in {"batters", "r", "b", "4s", "6s", "sr", "how out", "dismissal"}:
                return False
            if "not out" in t:
                return False
            if re.fullmatch(r"[\d\W_]+", t):
                return False
            if re.match(r"^\d", t):
                return False
            if re.search(
                r"\b(out|bowled|caught|lbw|stumped|run out|retired|hit wicket|obstructing|timed out)\b",
                t,
            ):
                return True
            if re.match(r"^(c|b|lbw|st)\b", t):
                return True
            return False

        for idx, line in enumerate(lines):
            token = str(line or "").strip()
            is_team_batting = token.endswith(" Batting")
            is_plain_batting = token == "Batting"
            if not (is_team_batting or is_plain_batting):
                continue

            team_name = token.replace(" Batting", "").strip() if is_team_batting else ""
            if hint and team_name and team_name.lower() != hint:
                continue

            start_idx = idx + 1
            end_idx = len(lines)
            for j in range(start_idx, len(lines)):
                stop_token = str(lines[j] or "").strip()
                if stop_token in {"Partnership", "Extras", "Bowling"} or stop_token.endswith(" Bowling"):
                    end_idx = j
                    break
            section = lines[start_idx:end_idx]

            i = 0
            while i + 3 < len(section):
                name = str(section[i] or "").strip()
                dismissal = str(section[i + 1] or "").strip()
                runs_token = str(section[i + 2] or "").strip()
                balls_token = str(section[i + 3] or "").strip()

                if not re.match(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+$", name):
                    i += 1
                    continue
                if dismissal in {"BATTERS", "R", "B", "4S", "6S", "SR", "HOW OUT", "DISMISSAL"}:
                    i += 1
                    continue
                if not re.match(r"^\d+\*?$", runs_token):
                    i += 1
                    continue
                if not re.match(r"^\d+$", balls_token):
                    i += 1
                    continue
                if "not out" in dismissal.lower():
                    i += 1
                    continue
                if not looks_like_dismissal_text(dismissal):
                    i += 1
                    continue

                try:
                    runs = int(runs_token.replace("*", ""))
                except Exception:
                    runs = -1
                dismissed.append((name, runs, dismissal))
                i += 1

        if not dismissed:
            return "", -1, ""
        return dismissed[-1]

    def _extract_batters_from_scorer_lines(
        self,
        lines,
        home_team_name="",
        away_team_name="",
        front_bowler_line="",
        striker_name="",
        min_runs=0,
    ):
        if not isinstance(lines, list):
            return []
        innings = []
        for idx, line in enumerate(lines):
            is_team_batting = line.endswith(" Batting")
            is_plain_batting = line == "Batting"
            if not (is_team_batting or is_plain_batting):
                continue
            team_name = line.replace(" Batting", "").strip() if is_team_batting else ""
            if not team_name:
                team_name = self._guess_batting_team_from_scorer_top(lines, home_team_name, away_team_name)
            if not team_name:
                team_name = "Batting Team"
            start_idx = idx + 1
            end_idx = len(lines)
            for j in range(start_idx, len(lines)):
                token = str(lines[j] or "")
                if token in {"Partnership", "Extras", "Bowling"} or token.endswith(" Bowling"):
                    end_idx = j
                    break
            section = lines[start_idx:end_idx]
            batters = []
            i = 0
            while i + 2 < len(section):
                name = str(section[i] or "").strip()
                runs_token = str(section[i + 1] or "").strip()
                balls_token = str(section[i + 2] or "").strip()
                if not re.match(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+$", name):
                    i += 1
                    continue
                if not re.match(r"^\d+\*?$", runs_token):
                    i += 1
                    continue
                if not re.match(r"^\d+$", balls_token):
                    i += 1
                    continue
                runs = int(runs_token.replace("*", ""))
                balls = int(balls_token)
                if runs >= min_runs:
                    line_out = f"{name} {runs} ({balls})"
                    line_out = self._mark_striker_in_line(line_out, striker_name)
                    if line_out not in batters:
                        batters.append(line_out)
                i += 6
            if batters:
                innings.append(
                    {
                        "battingTeamName": team_name,
                        "battingSide": "",
                        "periodKey": "",
                        "batters": batters,
                        "bestBowler": front_bowler_line,
                    }
                )
        return innings

    def _mark_striker_in_line(self, batter_line, striker_name):
        line = str(batter_line or "").strip()
        striker = str(striker_name or "").strip().lower()
        if not line or not striker:
            return line
        m = re.match(r"^([A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+)\s+(.+)$", line)
        if not m:
            return line
        name = m.group(1).strip()
        tail = m.group(2).strip()
        if name.lower() != striker:
            return line
        return f"*{name} {tail}"

    def _extract_striker_name_from_page(self, page):
        try:
            return (
                page.evaluate(
                    r"""
() => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const nameLike = (s) => /^[A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+$/.test(clean(s));
  const numLike = (s) => /^\d+(?:\.\d+)?$/.test(clean(s));
  const parseColor = (s) => {
    const m = String(s || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([0-9.]+))?\)/i);
    if (!m) return null;
    return {
      r: Number(m[1]),
      g: Number(m[2]),
      b: Number(m[3]),
      a: m[4] == null ? 1 : Number(m[4]),
    };
  };
  const visualScore = (el) => {
    if (!el) return -999;
    const nodes = [el, el.firstElementChild, el.parentElement].filter(Boolean);
    let best = -999;
    for (const n of nodes) {
      const cs = getComputedStyle(n);
      const bg = parseColor(cs.backgroundColor);
      const fg = parseColor(cs.color);
      let score = 0;
      if (bg && bg.a > 0.01) {
        // Prefer blue-highlight rows used for striker in scorer UI.
        score += (bg.b - ((bg.r + bg.g) / 2)) + (bg.a * 30);
      }
      if (fg) {
        // White text often appears on selected row.
        const lum = 0.2126 * fg.r + 0.7152 * fg.g + 0.0722 * fg.b;
        score += (255 - lum) / 12;
      }
      if (score > best) best = score;
    }
    return best;
  };

  const all = Array.from(document.querySelectorAll('*'));
  let battingAnchor = null;
  for (const el of all) {
    const t = clean(el.textContent);
    if (t === 'Batting' || t.endsWith(' Batting')) {
      battingAnchor = el;
      break;
    }
  }
  const scope = (battingAnchor && (battingAnchor.closest('section,article,div,table') || battingAnchor.parentElement || battingAnchor)) || document.body;
  const rows = Array.from(scope.querySelectorAll('tr,[role="row"],li,div'));
  const candidates = [];

  for (const row of rows) {
    const rowText = clean(row.innerText || row.textContent || '');
    if (!rowText) continue;
    if (/^(Partnership|Extras|Bowling)\b/i.test(rowText)) continue;

    const cells = Array.from(row.querySelectorAll('td,th,[role="cell"]'));
    const bits = (cells.length ? cells.map(c => clean(c.textContent || '')) : rowText.split('\n').map(clean))
      .filter(Boolean);
    if (!bits.length) continue;

    const player = bits.find(x => nameLike(x)) || '';
    if (!player) continue;
    const numericCount = bits.filter(x => numLike(x)).length;
    if (numericCount < 2) continue;

    const cls = String(row.className || '').toLowerCase();
    const aria = String(row.getAttribute && row.getAttribute('aria-selected') || '').toLowerCase();
    const selected =
      aria === 'true' ||
      cls.includes('selected') ||
      cls.includes('active') ||
      cls.includes('current') ||
      cls.includes('highlight');
    candidates.push({
      player,
      selected,
      score: visualScore(row),
    });
  }

  if (!candidates.length) return '';
  const selectedRows = candidates.filter(c => c.selected);
  if (selectedRows.length) {
    selectedRows.sort((a, b) => b.score - a.score);
    return selectedRows[0].player;
  }
  candidates.sort((a, b) => b.score - a.score);
  if (candidates[0].score > 8) return candidates[0].player;
  return candidates[0].player;
}
"""
                )
                or ""
            )
        except Exception:
            return ""

    def _extract_live_batters_from_page(self, page):
        try:
            rows = (
                page.evaluate(
                    r"""
() => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const nameLike = (s) => /^[A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+$/.test(clean(s));
  const numLike = (s) => /^\d+$/.test(clean(s));
  const parseColor = (s) => {
    const m = String(s || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([0-9.]+))?\)/i);
    if (!m) return null;
    return { r:Number(m[1]), g:Number(m[2]), b:Number(m[3]), a:m[4]==null?1:Number(m[4]) };
  };
  const visualScore = (el) => {
    if (!el) return -999;
    const directCells = Array.from(el.querySelectorAll(':scope > td, :scope > th, :scope > [role="cell"]'));
    const targets = [el, ...directCells.slice(0, 8)];
    let best = -999;
    for (const t of targets) {
      const cs = getComputedStyle(t);
      const bg = parseColor(cs.backgroundColor);
      const fg = parseColor(cs.color);
      let score = 0;
      if (bg && bg.a > 0.01) {
        score += (bg.b - ((bg.r + bg.g) / 2)) + (bg.a * 35);
      }
      if (fg) {
        const lum = 0.2126 * fg.r + 0.7152 * fg.g + 0.0722 * fg.b;
        score += (255 - lum) / 10;
      }
      if (score > best) best = score;
    }
    return best;
  };

  const all = Array.from(document.querySelectorAll('*'));
  let battingAnchor = null;
  for (const el of all) {
    const t = clean(el.textContent);
    if (t === 'Batting' || t.endsWith(' Batting')) {
      battingAnchor = el;
      break;
    }
  }
  const scope = (battingAnchor && (battingAnchor.closest('section,article,div,table') || battingAnchor.parentElement || battingAnchor)) || document.body;
  const nodes = Array.from(scope.querySelectorAll('tr,[role="row"],li,div'));
  const out = [];

  for (const n of nodes) {
    // Use all table-like descendants; scorer layouts vary across releases.
    const cells = Array.from(n.querySelectorAll('td,th,[role="cell"]'));
    if (!cells.length) continue;

    const cls = String(n.className || '').toLowerCase();
    const aria = String(n.getAttribute && n.getAttribute('aria-selected') || '').toLowerCase();
    const childSelected = !!n.querySelector('[aria-selected="true"], .selected, .active, .current, .highlight');
    const selected =
      aria === 'true' ||
      cls.includes('selected') ||
      cls.includes('active') ||
      cls.includes('current') ||
      cls.includes('highlight') ||
      childSelected;

    const bits = cells.map(c => clean(c.textContent || '')).filter(Boolean);
    if (!bits.length) continue;
    if (/^(Partnership|Extras|Bowling)\b/i.test(bits[0])) continue;
    if (bits.length < 3 || bits.length > 12) continue;

    // Accept row if it has exactly one player-looking name and at least two numeric stats.
    const names = bits.filter(x => nameLike(x));
    if (names.length !== 1) continue;
    const name = names[0];
    const nums = bits.filter(x => numLike(x));
    if (nums.length < 2) continue;
    const runs = nums[0];
    const balls = nums[1];

    out.push({
      name,
      runs,
      balls,
      selected,
      score: visualScore(n),
    });
  }

  const dedup = [];
  const seen = new Set();
  for (const r of out) {
    const key = `${r.name}|${r.runs}|${r.balls}`;
    if (seen.has(key)) continue;
    seen.add(key);
    dedup.push(r);
  }

  if (!dedup.length) return [];
  const shown = dedup.slice(0, 2);
  if (!shown.length) return [];
  const selectedRows = shown.filter(r => r.selected);
  let striker = '';
  if (selectedRows.length) {
    selectedRows.sort((a,b) => b.score - a.score);
    striker = selectedRows[0].name;
  } else {
    const byScore = [...shown].sort((a,b) => b.score - a.score);
    // No explicit selected state: choose the more highlighted batter row.
    if (byScore[0]) striker = byScore[0].name;
  }

  return shown.map(r => ({
    line: `${r.name} ${r.runs} (${r.balls})`,
    name: r.name,
    isStriker: striker && r.name === striker,
  }));
}
"""
                )
                or []
            )
        except Exception:
            return []
        result = []
        if not isinstance(rows, list):
            return result
        for item in rows:
            if not isinstance(item, dict):
                continue
            line = str(item.get("line") or "").strip()
            name = str(item.get("name") or "").strip()
            is_striker = bool(item.get("isStriker"))
            if not line:
                continue
            if is_striker and name:
                line = self._mark_striker_in_line(line, name)
            result.append(line)
        return result

    def _extract_striker_name_from_live_batters(self, live_batters):
        if not isinstance(live_batters, list):
            return ""
        for line in live_batters:
            text = str(line or "").strip()
            if not text.startswith("*"):
                continue
            m = re.match(r"^\*\s*([A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+)\s+", text)
            if m:
                return m.group(1).strip()
        return ""

    def _extract_target_from_lines(self, lines):
        if not isinstance(lines, list):
            return ""
        for line in lines:
            text = str(line or "").strip()
            m = re.search(r"\bTarget\s+(\d+)\b", text, re.IGNORECASE)
            if m:
                return m.group(1)
        return ""

    def _extract_toss_from_lines(self, lines):
        if not isinstance(lines, list):
            return "", ""

        def clean_team(text: str) -> str:
            team = re.sub(r"\s+", " ", str(text or "")).strip(" .,:;-")
            return team

        def norm_decision(text: str) -> str:
            d = str(text or "").strip().lower()
            if d in {"bowl", "bowling", "fielding", "field"}:
                return "field"
            if d in {"bat", "batting"}:
                return "bat"
            return d

        def parse_text(text: str):
            raw = re.sub(r"\s+", " ", str(text or "")).strip()
            if not raw:
                return "", ""

            patterns = [
                r"\b(.+?)\s+won\s+(?:the\s+)?toss(?:\s+and)?\s+elected\s+to\s+(bat|field|bowl|batting|fielding)(?:\s+first)?\b",
                r"\bToss\s+won\s+by\s+(.+?)(?:\s*,|\s+)\s*(?:who\s+)?(?:elected|chose)\s+to\s+(bat|field|bowl|batting|fielding)(?:\s+first)?\b",
            ]
            for pat in patterns:
                m = re.search(pat, raw, re.IGNORECASE)
                if m:
                    winner = clean_team(m.group(1))
                    decision = norm_decision(m.group(2))
                    return winner, decision

            m = re.search(r"\b(.+?)\s+won\s+(?:the\s+)?toss\b", raw, re.IGNORECASE)
            if m:
                winner = clean_team(m.group(1))
                if winner:
                    return winner, ""
            return "", ""

        for line in lines[:240]:
            winner, decision = parse_text(line)
            if winner or decision:
                return winner, decision

        # Fallback: parse from concatenated text in case the UI splits toss statement.
        joined = " ".join(str(x or "").strip() for x in lines[:240] if str(x or "").strip())
        winner, decision = parse_text(joined)
        if winner or decision:
            return winner, decision

        return "", ""

    def _extract_dls_par_from_lines(self, lines):
        if not isinstance(lines, list):
            return ""
        for line in lines:
            text = str(line or "").strip()
            # Prefer explicit DLS label when present.
            m = re.search(r"\bDLS\s*Par\s+(\d+)\b", text, re.IGNORECASE)
            if m:
                return m.group(1)
        for line in lines:
            text = str(line or "").strip()
            # Fallback generic Par label from parameters bar.
            m = re.search(r"\bPar\s+(\d+)\b", text, re.IGNORECASE)
            if m:
                return m.group(1)
        return ""

    def _extract_over_limit_from_lines(self, lines):
        if not isinstance(lines, list):
            return ""
        for line in lines:
            text = str(line or "").strip()
            m = re.search(r"\bOver\s*Limit\s*(\d+)\b", text, re.IGNORECASE)
            if m:
                return m.group(1)
        return ""

    def _detect_break_state(self, lines):
        if not isinstance(lines, list):
            return ""
        keywords = [
            "INNINGS BREAK",
            "DRINKS BREAK",
            "DRINKS",
            "LUNCH",
            "TEA",
            "STUMPS",
            "RAIN DELAY",
            "BAD LIGHT",
            "INJURY",
            "BREAK",
        ]
        upper = [str(x or "").strip().upper() for x in lines]
        for key in keywords:
            for token in upper:
                if key in token:
                    return key
        return ""

    def _extract_result_label_from_lines(self, lines):
        if not isinstance(lines, list):
            return ""
        normalized = [re.sub(r"\s+", " ", str(x or "")).strip() for x in lines]
        for text in normalized:
            if not text:
                continue
            if re.search(r"\bwon by\b", text, re.IGNORECASE):
                return text.rstrip(".")
            if re.search(r"\b(no result|abandoned|draw|tied?|tie)\b", text, re.IGNORECASE):
                return text.rstrip(".")
        return ""

    def _extract_break_snapshot_from_page(self, page):
        try:
            payload = (
                page.evaluate(
                    r"""
() => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const nameLike = (s) => /^[A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+$/.test(clean(s));
  const num = (s) => /^-?\d+(?:\.\d+)?$/.test(clean(s));

  const out = { batting: [], bowling: [] };
  const roots = Array.from(document.querySelectorAll('section,article,div,table'));

  for (const root of roots) {
    const txt = clean(root.textContent || '');
    if (!txt) continue;
    const hasBatting = /\bBatting\b/i.test(txt);
    const hasBowling = /\bBowling\b/i.test(txt);
    if (!hasBatting && !hasBowling) continue;

    const rows = Array.from(root.querySelectorAll('tr'));
    for (const row of rows) {
      const cells = Array.from(row.querySelectorAll('td,th')).map(c => clean(c.textContent || '')).filter(Boolean);
      if (cells.length < 3) continue;

      // Batting row: Name, Runs, Balls, ...
      if (hasBatting && nameLike(cells[0]) && num(cells[1]) && num(cells[2])) {
        out.batting.push(`${cells[0]} ${cells[1]} (${cells[2]})`);
        continue;
      }
      // Bowling row: Name, O, M, R, W, ...
      if (hasBowling && cells.length >= 5 && nameLike(cells[0]) && num(cells[1]) && num(cells[2]) && num(cells[3]) && num(cells[4])) {
        out.bowling.push(`${cells[0]} ${cells[1]} - ${cells[2]} - ${cells[3]} - ${cells[4]}`);
      }
    }
  }

  // De-dupe while preserving order.
  const dedup = (arr) => {
    const seen = new Set();
    const out = [];
    for (const x of arr) {
      const k = clean(x);
      if (!k || seen.has(k)) continue;
      seen.add(k);
      out.push(k);
    }
    return out;
  };
  out.batting = dedup(out.batting);
  out.bowling = dedup(out.bowling);
  return out;
}
"""
                )
                or {}
            )
        except Exception:
            return {"batting": [], "bowling": []}
        if not isinstance(payload, dict):
            return {"batting": [], "bowling": []}
        batting = payload.get("batting") if isinstance(payload.get("batting"), list) else []
        bowling = payload.get("bowling") if isinstance(payload.get("bowling"), list) else []
        return {"batting": [str(x).strip() for x in batting if str(x).strip()], "bowling": [str(x).strip() for x in bowling if str(x).strip()]}

    def _is_new_over_selected_without_ball(self, lines):
        if not isinstance(lines, list):
            return False
        # Over Complete screen should not be treated as "new over selected".
        if self._has_over_complete_panel(lines):
            return False
        events_idx = None
        for i, token in enumerate(lines):
            if str(token).strip().upper() == "EVENTS":
                events_idx = i
                break
        if events_idx is None:
            return False
        window = lines[events_idx : events_idx + 260]
        latest_delivery_over = -1
        latest_heading_over = -1
        for token in window:
            t = str(token).strip()
            m_ball = re.match(r"^(\d+)\.(\d+)$", t)
            if m_ball:
                try:
                    over_no = int(m_ball.group(1))
                    ball_no = int(m_ball.group(2))
                except Exception:
                    continue
                if 1 <= ball_no <= 6 and over_no > latest_delivery_over:
                    latest_delivery_over = over_no
                continue
            m_head = re.match(r"^Over\s+(\d+)$", t, re.IGNORECASE)
            if m_head:
                try:
                    head_no = int(m_head.group(1))
                except Exception:
                    continue
                if head_no > latest_heading_over:
                    latest_heading_over = head_no
        if latest_delivery_over < 0 or latest_heading_over < 0:
            return False
        # Heading advanced beyond latest ball => next over selected, first ball not bowled yet.
        return latest_heading_over > latest_delivery_over

    def _has_over_complete_panel(self, lines):
        if not isinstance(lines, list):
            return False
        for token in lines:
            t = str(token).strip().upper()
            if t == "OVER COMPLETE":
                return True
            # Some scorer variants show sentence form, e.g. "X over is complete."
            if "OVER" in t and "COMPLETE" in t:
                return True
        return False

    def _has_new_over_panel(self, lines):
        if not isinstance(lines, list):
            return False
        for token in lines[:260]:
            t = str(token).strip().upper()
            if t == "NEW OVER":
                return True
        return False

    def _extract_previous_bowlers_modal_from_page(self, page):
        try:
            rows = (
                page.evaluate(
                    r"""
() => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const nameLike = (s) => /^[A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+$/.test(clean(s));
  const overLike = (s) => /^\d+(?:\.\d+)?$/.test(clean(s));
  const out = [];

  const all = Array.from(document.querySelectorAll('*'));
  let anchor = null;
  for (const el of all) {
    if (clean(el.textContent) === 'Previous bowlers') {
      anchor = el;
      break;
    }
  }
  if (!anchor) return [];

  const panel = anchor.closest('section,article,div,dialog') || anchor.parentElement || document.body;
  const nodes = Array.from(panel.querySelectorAll('tr,[role="row"],li,div'));
  for (const n of nodes) {
    const cells = Array.from(n.querySelectorAll('td,th,[role="cell"]'));
    const bits = (cells.length ? cells.map(c => clean(c.textContent || '')) : clean(n.innerText || '').split('\n').map(clean))
      .filter(Boolean);
    if (!bits.length) continue;
    if (/^(Previous bowlers|Have not bowled|Overs|New Over|Cancel|Start New Over|Actions)$/i.test(bits[0])) continue;
    const name = bits.find(x => nameLike(x)) || '';
    const overs = bits.find(x => overLike(x)) || '';
    if (!name || !overs) continue;
    const ariaChecked = String(n.getAttribute && n.getAttribute('aria-checked') || '').toLowerCase();
    const ariaSelected = String(n.getAttribute && n.getAttribute('aria-selected') || '').toLowerCase();
    const radioChecked = !!n.querySelector('input[type=\"radio\"]:checked,[role=\"radio\"][aria-checked=\"true\"]');
    const cls = String(n.className || '').toLowerCase();
    const selected = (
      ariaChecked === 'true' ||
      ariaSelected === 'true' ||
      radioChecked ||
      cls.includes('selected') ||
      cls.includes('active') ||
      cls.includes('current') ||
      cls.includes('highlight')
    );
    out.push({ name, overs, selected });
  }

  const byKey = new Map();
  for (const r of out) {
    const key = `${r.name}|${r.overs}`;
    const prev = byKey.get(key);
    if (!prev) {
      byKey.set(key, r);
      continue;
    }
    // Preserve selected=true if any duplicate row carries the radio/selected state.
    byKey.set(key, {
      name: r.name,
      overs: r.overs,
      selected: !!(prev.selected || r.selected),
    });
  }
  return Array.from(byKey.values());
}
"""
                )
                or []
            )
        except Exception:
            return []
        result = []
        if not isinstance(rows, list):
            return result
        for item in rows:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            overs = str(item.get("overs") or "").strip()
            if not name or not overs:
                continue
            result.append(
                {
                    "name": name,
                    "overs": overs,
                    "selected": bool(item.get("selected")),
                }
            )
        return result

    def _extract_highlighted_team_from_page(self, page, team_names):
        names = [str(x).strip() for x in (team_names or []) if str(x).strip()]
        try:
            result = (
                page.evaluate(
                    r"""
(names) => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const parseColor = (s) => {
    const m = String(s || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([0-9.]+))?\)/i);
    if (!m) return null;
    return { r:Number(m[1]), g:Number(m[2]), b:Number(m[3]), a:m[4]==null?1:Number(m[4]) };
  };
  const scoreNode = (node) => {
    let best = -999;
    let cur = node;
    for (let i = 0; cur && i < 6; i++, cur = cur.parentElement) {
      const cs = getComputedStyle(cur);
      const bg = parseColor(cs.backgroundColor);
      const fg = parseColor(cs.color);
      let score = 0;
      if (bg && bg.a > 0.01) score += (bg.b - ((bg.r + bg.g) / 2)) + (bg.a * 40);
      if (fg) {
        const lum = 0.2126 * fg.r + 0.7152 * fg.g + 0.0722 * fg.b;
        score += (255 - lum) / 9;
      }
      if (score > best) best = score;
    }
    return best;
  };

  const candidates = [];
  const wanted = Array.isArray(names) && names.length ? names.map(clean) : null;
  for (const el of Array.from(document.querySelectorAll('*'))) {
    const txt = clean(el.textContent);
    if (!txt) continue;
    if (wanted) {
      if (!wanted.includes(txt)) continue;
    } else {
      // Team cards are usually single/multi-word names without digits.
      if (/\d/.test(txt)) continue;
      if (!/^[A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)*$/.test(txt)) continue;
    }
    const s = scoreNode(el);
    candidates.push({ name: txt, score: s });
  }
  if (!candidates.length) return "";
  candidates.sort((a,b) => b.score - a.score);
  return candidates[0].name;
}
"""
                    ,
                    names,
                )
                or ""
            )
        except Exception:
            return ""
        return str(result or "").strip()

    def _candidate_batter_names_from_lines(self, lines, home_team_name="", away_team_name=""):
        names = []
        if not isinstance(lines, list):
            return names
        innings = self._extract_batters_from_scorer_lines(
            lines,
            home_team_name=home_team_name,
            away_team_name=away_team_name,
            front_bowler_line="",
            striker_name="",
            min_runs=0,
        )
        if not innings:
            return names
        first = innings[0] if isinstance(innings[0], dict) else {}
        batters = first.get("batters") if isinstance(first, dict) else []
        if not isinstance(batters, list):
            return names
        for line in batters[:2]:
            text = str(line or "").strip()
            m = re.match(r"^\*?\s*([A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+)\s+", text)
            if m:
                nm = m.group(1).strip()
                if nm not in names:
                    names.append(nm)
        return names

    def _extract_striker_name_by_candidate_highlight(self, page, candidate_names):
        if not candidate_names:
            return ""
        try:
            best = (
                page.evaluate(
                    r"""
(names) => {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const parseColor = (s) => {
    const m = String(s || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([0-9.]+))?\)/i);
    if (!m) return null;
    return { r:Number(m[1]), g:Number(m[2]), b:Number(m[3]), a:m[4]==null?1:Number(m[4]) };
  };
  const scoreNode = (node) => {
    if (!node) return -999;
    let score = -999;
    let cur = node;
    for (let depth = 0; cur && depth < 5; depth++, cur = cur.parentElement) {
      const cs = getComputedStyle(cur);
      const bg = parseColor(cs.backgroundColor);
      const fg = parseColor(cs.color);
      let s = 0;
      if (bg && bg.a > 0.01) {
        s += (bg.b - ((bg.r + bg.g) / 2)) + (bg.a * 40);
      }
      if (fg) {
        const lum = 0.2126 * fg.r + 0.7152 * fg.g + 0.0722 * fg.b;
        s += (255 - lum) / 9;
      }
      if (s > score) score = s;
    }
    return score;
  };

  let bestName = '';
  let bestScore = -999;
  for (const raw of names || []) {
    const name = clean(raw);
    if (!name) continue;
    const all = Array.from(document.querySelectorAll('*'));
    for (const el of all) {
      if (clean(el.textContent) !== name) continue;
      const s = scoreNode(el);
      if (s > bestScore) {
        bestScore = s;
        bestName = name;
      }
    }
  }
  return { name: bestName, score: bestScore };
}
"""
                    ,
                    candidate_names,
                )
                or {}
            )
        except Exception:
            return ""
        if not isinstance(best, dict):
            return ""
        name = str(best.get("name") or "").strip()
        score = best.get("score")
        try:
            score_num = float(score)
        except Exception:
            score_num = -999.0
        return name if name and score_num > -100 else ""

    def _guess_batting_team_from_scorer_top(self, lines, home_team_name, away_team_name):
        pairs = self._extract_score_pairs_from_scorer_lines(lines)
        if len(pairs) < 2:
            return home_team_name or away_team_name or ""

        def runs(token):
            t = str(token or "")
            if "/" not in t:
                return -1
            try:
                return int(t.split("/", 1)[1])
            except Exception:
                return -1

        a_name, a_score = pairs[0]
        b_name, b_score = pairs[1]
        a_runs = runs(a_score)
        b_runs = runs(b_score)
        if a_runs > b_runs:
            return a_name
        if b_runs > a_runs:
            return b_name
        return a_name

    def _extract_current_bowlers_from_lines(self, lines):
        if not isinstance(lines, list):
            return {}
        # No fallback mode: use only the first front-screen generic "Bowling" section.
        try:
            idx = lines.index("Bowling")
        except ValueError:
            return {}

        start_idx = idx + 1
        end_idx = len(lines)
        for j in range(start_idx, len(lines)):
            token = lines[j]
            if (
                token == "FIELDERS"
                or token.endswith(" Batting")
                or token == "Scorecard"
            ):
                end_idx = j
                break
        section = lines[start_idx:end_idx]
        current = self._pick_current_bowler_from_section(section)
        if not current:
            return {}
        return {"__generic__": current}

    def _extract_front_bowler_from_lines(self, lines):
        if not isinstance(lines, list):
            return ""

        for idx, line in enumerate(lines):
            if not (line == "Bowling" or line.endswith(" Bowling")):
                continue

            # Keep this wide enough to include full rows for all bowlers.
            window = lines[idx + 1 : idx + 140]
            if not window:
                continue

            # Skip modal-like blocks.
            joined_window = " ".join(window[:20]).lower()
            if "previous bowlers" in joined_window:
                continue

            # Require bowling column headers to confirm this is the front figures block.
            header_slice = [str(x).strip().upper() for x in window[:15]]
            header_set = set(header_slice)
            if not {"O", "M", "R", "W"}.issubset(header_set):
                continue

            entries = []
            for i in range(0, max(0, len(window) - 4)):
                name = str(window[i] or "").strip()
                o = str(window[i + 1] or "").strip()
                m = str(window[i + 2] or "").strip()
                r = str(window[i + 3] or "").strip()
                w = str(window[i + 4] or "").strip()
                if not re.match(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+$", name):
                    continue
                if not re.match(r"^\d+(?:\.\d+)?$", o):
                    continue
                if not re.match(r"^\d+$", m):
                    continue
                if not re.match(r"^\d+$", r):
                    continue
                if not re.match(r"^\d+$", w):
                    continue
                entries.append((name, o, m, r, w))

            if entries:
                # Prefer a partial over row as current bowler (e.g. 3.3).
                for name, o, m, r, w in entries:
                    if "." in o:
                        frac = o.split(".", 1)[1]
                        if frac and frac != "0":
                            return f"{name} {o} - {m} - {r} - {w}"
                name, o, m, r, w = entries[0]
                return f"{name} {o} - {m} - {r} - {w}"
        return ""

    def _extract_current_bowler_name_from_events_lines(self, lines):
        if not isinstance(lines, list):
            return ""
        # Examples we need to support:
        # "27.1 Brendan Murdoch to Chris Cox"
        # "Brendan Murdoch to Chris Cox"
        pattern = re.compile(
            r"^(?:\d+\.\d+\s+)?([A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+)\s+to\s+[A-Z]"
        )

        # Prefer the first delivery line inside the Events block.
        start_idx = 0
        for i, line in enumerate(lines):
            if str(line or "").strip().upper() == "EVENTS":
                start_idx = i + 1
                break

        for line in lines[start_idx:]:
            text = str(line or "").strip()
            m = pattern.match(text)
            if m:
                return m.group(1).strip()

        # Fallback: try full list in case "EVENTS" heading isn't present.
        for line in lines:
            text = str(line or "").strip()
            m = pattern.match(text)
            if m:
                return m.group(1).strip()
        return ""

    def _extract_striker_name_from_events_lines(self, lines):
        if not isinstance(lines, list):
            return ""
        # Examples:
        # "27.1 Brendan Murdoch to Chris Cox"
        # "Brendan Murdoch to Chris Cox"
        pattern = re.compile(
            r"^(?:\d+\.\d+\s+)?[A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+\s+to\s+([A-Z][A-Za-z'.`-]+(?:\s+[A-Z][A-Za-z'.`-]+)+)$"
        )

        start_idx = 0
        for i, line in enumerate(lines):
            if str(line or "").strip().upper() == "EVENTS":
                start_idx = i + 1
                break

        for line in lines[start_idx:]:
            text = str(line or "").strip()
            m = pattern.match(text)
            if m:
                return m.group(1).strip()

        for line in lines:
            text = str(line or "").strip()
            m = pattern.match(text)
            if m:
                return m.group(1).strip()
        return ""

    def _extract_front_bowling_figures_map(self, lines):
        result = {}
        if not isinstance(lines, list):
            return result
        start_idx = None
        for i, line in enumerate(lines):
            if line == "Bowling" or line.endswith(" Bowling"):
                start_idx = i
                break
        if start_idx is None:
            return result

        window = lines[start_idx + 1 : start_idx + 80]
        joined_window = " ".join(window[:25]).lower()
        if "previous bowlers" in joined_window:
            return result
        header_slice = [str(x).strip().upper() for x in window[:20]]
        if not {"O", "M", "R", "W"}.issubset(set(header_slice)):
            return result

        for i in range(0, max(0, len(window) - 4)):
            name = str(window[i] or "").strip()
            o = str(window[i + 1] or "").strip()
            m = str(window[i + 2] or "").strip()
            r = str(window[i + 3] or "").strip()
            w = str(window[i + 4] or "").strip()
            if not re.match(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+$", name):
                continue
            if not re.match(r"^\d+(?:\.\d+)?$", o):
                continue
            if not re.match(r"^\d+$", m):
                continue
            if not re.match(r"^\d+$", r):
                continue
            if not re.match(r"^\d+$", w):
                continue
            result[name] = f"{name} {o} - {m} - {r} - {w}"
        return result

    def _pick_current_bowler_from_section(self, section):
        if not isinstance(section, list):
            return ""

        entries = []
        i = 0
        while i + 4 < len(section):
            name = section[i]
            overs = section[i + 1]
            maidens = section[i + 2]
            runs = section[i + 3]
            wickets = section[i + 4]
            if not re.match(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+$", name or ""):
                i += 1
                continue
            if not re.match(r"^\d+(?:\.\d+)?$", overs or ""):
                i += 1
                continue
            if not re.match(r"^\d+$", maidens or ""):
                i += 1
                continue
            if not re.match(r"^\d+$", runs or ""):
                i += 1
                continue
            if not re.match(r"^\d+$", wickets or ""):
                i += 1
                continue
            entries.append(
                {
                    "name": name,
                    "overs": overs,
                    "maidens": maidens,
                    "runs": runs,
                    "wickets": wickets,
                }
            )
            i += 5

        if not entries:
            return ""

        in_over = []
        for e in entries:
            overs = e["overs"]
            if "." in overs:
                frac = overs.split(".", 1)[1]
                if frac and frac != "0":
                    in_over.append(e)
        # Prefer partial overs (e.g. 3.2). If none yet, use first row from
        # live figures table as the best current-bowler estimate.
        chosen = in_over[0] if in_over else entries[0]
        return (
            f"{chosen['name']} "
            f"{chosen['overs']} - {chosen['maidens']} - {chosen['runs']} - {chosen['wickets']}"
        )

    def _find_bowler_figures_by_name(self, lines, bowler_name):
        if not isinstance(lines, list) or not bowler_name:
            return ""
        target = bowler_name.strip().lower()
        for idx, line in enumerate(lines):
            if not line.endswith(" Bowling"):
                continue
            start_idx = idx + 1
            end_idx = len(lines)
            for j in range(start_idx, len(lines)):
                token = lines[j]
                if (
                    token == "FIELDERS"
                    or token.endswith(" Batting")
                    or token.endswith(" Bowling")
                    or token == "Scorecard"
                ):
                    end_idx = j
                    break
            section = lines[start_idx:end_idx]
            i = 0
            while i + 4 < len(section):
                name = str(section[i] or "").strip()
                overs = str(section[i + 1] or "").strip()
                maidens = str(section[i + 2] or "").strip()
                runs = str(section[i + 3] or "").strip()
                wickets = str(section[i + 4] or "").strip()
                if not re.match(r"^[A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+$", name):
                    i += 1
                    continue
                if not re.match(r"^\d+(?:\.\d+)?$", overs):
                    i += 1
                    continue
                if not re.match(r"^\d+$", maidens):
                    i += 1
                    continue
                if not re.match(r"^\d+$", runs):
                    i += 1
                    continue
                if not re.match(r"^\d+$", wickets):
                    i += 1
                    continue
                if name.lower() == target:
                    return f"{name} {overs} - {maidens} - {runs} - {wickets}"
                i += 5
        return ""

    def _paginate_public(self, path: str, api_key: str, tenant: str, max_pages: int = 8) -> dict:
        all_items = []
        cursor = None
        pages = 0
        while pages < max_pages:
            pages += 1
            sep = "&" if "?" in path else "?"
            full_path = f"{path}{sep}cursor={parse.quote(cursor)}" if cursor else path
            payload = self._get_json_public(full_path, api_key, tenant)
            items = self._extract_items(payload)
            all_items.extend(items)
            metadata = payload.get("metadata", {}) if isinstance(payload, dict) else {}
            has_more = bool(metadata.get("hasMore"))
            cursor = metadata.get("nextCursor")
            if not has_more or not cursor:
                break
        return {"data": all_items}

    def _extract_items(self, payload: dict, preferred_keys=None):
        preferred_keys = preferred_keys or []
        if not isinstance(payload, dict):
            return []
        data = payload.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in preferred_keys:
                val = data.get(key)
                if isinstance(val, list):
                    return val
            for _, val in data.items():
                if isinstance(val, list):
                    return val
        return []

    def _pick_active_or_latest(self, seasons):
        active = [s for s in seasons if isinstance(s, dict) and str(s.get("status", "")).upper() == "ACTIVE"]
        if active:
            return active[0]
        return seasons[0]

    def _extract_games_for_date(self, payload: dict, target_date: str, allowed_statuses=None):
        matches = []
        all_dates = set()
        allowed_statuses = {str(s).upper() for s in (allowed_statuses or [])}
        stack = [payload]
        while stack:
            current = stack.pop()
            if isinstance(current, dict):
                current_status = str(current.get("status") or "").upper()
                start_date = str(
                    current.get("startDate")
                    or current.get("date")
                    or current.get("startDateTime")
                    or ""
                )
                if start_date:
                    all_dates.add(start_date[:10])
                if (
                    start_date.startswith(target_date)
                    and ("homeTeam" in current or "awayTeam" in current or "participants" in current)
                ):
                    matches.append(current)

                schedule = current.get("schedule")
                if isinstance(schedule, list):
                    schedule_match = False
                    for item in schedule:
                        if isinstance(item, dict):
                            dt = str(item.get("dateTime") or "")
                            if dt:
                                all_dates.add(dt[:10])
                                if dt.startswith(target_date):
                                    schedule_match = True
                    status_match = True
                    if allowed_statuses:
                        status_match = current_status in allowed_statuses
                    if schedule_match and status_match and isinstance(current.get("teams"), list):
                        matches.append(current)

                for val in current.values():
                    if isinstance(val, (dict, list)):
                        stack.append(val)
            elif isinstance(current, list):
                for item in current:
                    if isinstance(item, (dict, list)):
                        stack.append(item)
        return matches, all_dates

    def _team_name(self, team):
        if isinstance(team, dict):
            name = team.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()
        return None

    def _fallback_team_names(self, game):
        participants = game.get("participants") if isinstance(game, dict) else None
        if isinstance(participants, list) and len(participants) >= 2:
            first = participants[0].get("name") if isinstance(participants[0], dict) else None
            second = participants[1].get("name") if isinstance(participants[1], dict) else None
            return first, second
        return None, None

    def _team_map_from_grade_games(self, payload):
        mapping = {}
        if isinstance(payload, dict):
            teams = payload.get("teams")
            if isinstance(teams, list):
                for t in teams:
                    if isinstance(t, dict):
                        tid = t.get("id")
                        name = t.get("name")
                        if tid and name:
                            mapping[str(tid)] = str(name)
        return mapping

    def _team_names_from_game_team_ids(self, game, team_map):
        if not isinstance(game, dict):
            return None, None
        teams = game.get("teams")
        if not isinstance(teams, list):
            return None, None
        home = None
        away = None
        for t in teams:
            if not isinstance(t, dict):
                continue
            tid = str(t.get("id") or "")
            if not tid:
                continue
            name = team_map.get(tid)
            if t.get("isHomeTeam") is True:
                home = name
            elif t.get("isHomeTeam") is False:
                away = name
        if not home or not away:
            ordered = []
            for t in teams:
                if isinstance(t, dict):
                    nm = team_map.get(str(t.get("id") or ""))
                    if nm:
                        ordered.append(nm)
            if not home and len(ordered) > 0:
                home = ordered[0]
            if not away and len(ordered) > 1:
                away = ordered[1]
        return home, away

    def _score_map_from_game(self, game):
        result = {}
        if not isinstance(game, dict):
            return result

        periods = game.get("periods")
        if not isinstance(periods, list):
            return result

        totals_by_team_id = {}
        wickets_by_team_id = {}
        overs_by_team_id = {}
        for period in periods:
            if not isinstance(period, dict):
                continue
            pteams = period.get("teams")
            if not isinstance(pteams, list):
                continue
            for pt in pteams:
                if not isinstance(pt, dict):
                    continue
                tid = str(pt.get("id") or "")
                if not tid:
                    continue
                stats = (((pt.get("outcome") or {}).get("statistics")) or [])
                if not isinstance(stats, list):
                    continue
                for stat in stats:
                    if not isinstance(stat, dict):
                        continue
                    stype = stat.get("type")
                    if stype == "TOTAL_SCORE":
                        try:
                            value = float(stat.get("value"))
                            totals_by_team_id[tid] = totals_by_team_id.get(tid, 0.0) + value
                        except (TypeError, ValueError):
                            pass
                    elif stype == "TOTAL_OUTS":
                        try:
                            value = float(stat.get("value"))
                            wickets_by_team_id[tid] = wickets_by_team_id.get(tid, 0.0) + value
                        except (TypeError, ValueError):
                            pass
                    elif stype == "TOTAL_OVERS":
                        try:
                            value = float(stat.get("value"))
                            overs_by_team_id[tid] = overs_by_team_id.get(tid, 0.0) + value
                        except (TypeError, ValueError):
                            pass

        all_ids = set(totals_by_team_id.keys()) | set(wickets_by_team_id.keys()) | set(overs_by_team_id.keys())
        for tid in all_ids:
            total = totals_by_team_id.get(tid)
            wickets = wickets_by_team_id.get(tid)
            overs = overs_by_team_id.get(tid)
            result[tid] = {"score": total, "wickets": wickets, "overs": overs}
        return result

    def _format_team_score(self, team_score):
        if not isinstance(team_score, dict):
            return "-"

        wickets = team_score.get("wickets")
        score = team_score.get("score")
        overs = team_score.get("overs")

        wk = "-" if wickets is None else str(int(wickets)) if abs(wickets - int(wickets)) < 1e-9 else f"{wickets:.1f}"
        sc = "-" if score is None else str(int(score)) if abs(score - int(score)) < 1e-9 else f"{score:.1f}"
        ov = "-" if overs is None else str(int(overs)) if abs(overs - int(overs)) < 1e-9 else f"{overs:.1f}"
        if wickets is not None and abs(wickets - 10) < 1e-9:
            return f"{sc} ({ov})"
        return f"{wk}/{sc} ({ov})"

    def _home_away_team_ids(self, game):
        home_id = None
        away_id = None
        if not isinstance(game, dict):
            return home_id, away_id
        teams = game.get("teams")
        if not isinstance(teams, list):
            return home_id, away_id
        for t in teams:
            if not isinstance(t, dict):
                continue
            tid = str(t.get("id") or "")
            if not tid:
                continue
            if t.get("isHomeTeam") is True:
                home_id = tid
            elif t.get("isHomeTeam") is False:
                away_id = tid
        if (not home_id or not away_id) and len(teams) >= 2:
            ids = [str(t.get("id") or "") for t in teams if isinstance(t, dict)]
            ids = [x for x in ids if x]
            if not home_id and len(ids) > 0:
                home_id = ids[0]
            if not away_id and len(ids) > 1:
                away_id = ids[1]
        return home_id, away_id

    def _winner_team_ids(self, game):
        winner_ids = set()
        if not isinstance(game, dict):
            return winner_ids
        teams = game.get("teams")
        if not isinstance(teams, list):
            return winner_ids
        for t in teams:
            if isinstance(t, dict) and str(t.get("outcome", "")).upper() == "WON":
                tid = str(t.get("id") or "")
                if tid:
                    winner_ids.add(tid)
        return winner_ids

    def _is_abandoned(self, game):
        if not isinstance(game, dict):
            return False
        status = str(game.get("status", "")).upper()
        if "ABANDON" in status:
            return True
        match = game.get("match")
        if isinstance(match, dict):
            match_status = str(match.get("status", "")).upper()
            if "ABANDON" in match_status:
                return True
        return False

    def _send(self, req: request.Request) -> dict:
        try:
            with request.urlopen(req, timeout=30, context=self._ssl_context()) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except error.HTTPError as http_err:
            body = http_err.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {http_err.code} {http_err.reason}\n{body}") from http_err
        except error.URLError as url_err:
            raise RuntimeError(f"Network error: {url_err.reason}") from url_err

    def _ssl_context(self):
        if self.ignore_ssl_var.get():
            return ssl._create_unverified_context()

        try:
            import certifi  # type: ignore

            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return ssl.create_default_context()

    def _set_output(self, text: str) -> None:
        self.after(0, lambda: self._replace_output(text))

    def _replace_output(self, text: str) -> None:
        self.output.delete("1.0", tk.END)
        self.output.insert(tk.END, text)

    def _set_saturday_output(self, result: dict, fixtures: list) -> None:
        existing_commentary = {}
        if isinstance(self._tv_state, dict):
            maybe_commentary = self._tv_state.get("commentary")
            if isinstance(maybe_commentary, dict):
                existing_commentary = maybe_commentary
        self._tv_state = {
            "updatedAt": datetime.now().isoformat(),
            "result": result if isinstance(result, dict) else {},
            "fixtures": fixtures if isinstance(fixtures, list) else [],
            "commentary": existing_commentary,
        }
        self.after(0, lambda: self._render_saturday_output(result, fixtures))
        self.after(0, lambda: self._process_commentary_from_fixtures(fixtures))

    def _render_saturday_output(self, result: dict, fixtures: list) -> None:
        self.output.delete("1.0", tk.END)
        season = result.get("currentSeason") or {}
        self.output.tag_configure("title", font=("Consolas", 13, "bold"))
        self.output.tag_configure("section", font=("Consolas", 11, "bold"))
        self.output.tag_configure("meta", foreground="#666666")
        self.output.tag_configure("label", foreground="#555555")
        self.output.tag_configure("winner", font=("Consolas", 10, "bold"))
        self.output.tag_configure("team", font=("Consolas", 11, "bold"))
        self.output.tag_configure("score", font=("Consolas", 11))
        self.output.tag_configure("subtle", foreground="#777777")

        self.output.insert(tk.END, "PlayHQ Match Summaries\n", ("title",))
        self.output.insert(
            tk.END,
            f"{result.get('date')}  |  {season.get('name', '-')} ({season.get('status', '-')})\n",
            ("meta",),
        )
        self.output.insert(
            tk.END,
            f"Fixtures: {result.get('fixturesFound', 0)}  |  Status filter: {', '.join(result.get('statusesIncluded', [])) or '-'}\n\n",
            ("meta",),
        )

        if not fixtures:
            self.output.insert(tk.END, "No fixtures found for this date.\n")
            dates = result.get("availableDates")
            if isinstance(dates, list) and dates:
                self.output.insert(tk.END, "Available dates:\n")
                for d in dates:
                    self.output.insert(tk.END, f"- {d}\n")
            return

        for row in fixtures:
            status_bits = []
            game_status = row.get("gameStatus")
            if game_status:
                status_bits.append(game_status)
            if row.get("abandoned"):
                status_bits.append("ABANDONED")
            elif row.get("resultLabel"):
                status_bits.append(row.get("resultLabel"))

            self.output.insert(tk.END, f"{row.get('grade', 'Grade')}\n", ("section",))
            self.output.insert(
                tk.END,
                f"{row.get('homeTeam', '?')} vs {row.get('awayTeam', '?')}\n",
            )
            if status_bits:
                self.output.insert(
                    tk.END,
                    f"{' | '.join(status_bits)}\n",
                    ("meta",),
                )
            self.output.insert(tk.END, "\n")

            if row.get("homeIsWinner"):
                self.output.insert(tk.END, f"{row.get('homeTeam', '?')}: ", ("winner",))
            else:
                self.output.insert(tk.END, f"{row.get('homeTeam', '?')}: ", ("team",))
            self.output.insert(tk.END, f"{row.get('homeScore', '-')}\n", ("score",))

            if row.get("awayIsWinner"):
                self.output.insert(tk.END, f"{row.get('awayTeam', '?')}: ", ("winner",))
            else:
                self.output.insert(tk.END, f"{row.get('awayTeam', '?')}: ", ("team",))
            self.output.insert(tk.END, f"{row.get('awayScore', '-')}\n", ("score",))

            source = str(row.get("liveSource") or "").strip()
            if source:
                self.output.insert(tk.END, f"Source: {source}\n", ("meta",))

            if row.get("homeScore") == "-" and row.get("awayScore") == "-":
                self.output.insert(tk.END, "No team totals yet\n", ("subtle",))

            innings_breakdown = self._ordered_innings_for_display(
                row.get("inningsBreakdown") or [],
                row.get("liveMeta") or {},
            )
            break_state = str(((row.get("liveMeta") or {}).get("breakState")) or "").strip()
            all_bowlers = row.get("allBowlers") if isinstance(row.get("allBowlers"), list) else []
            all_bowler_overs = (
                row.get("allBowlerOvers") if isinstance(row.get("allBowlerOvers"), list) else []
            )
            live_target = str(((row.get("liveMeta") or {}).get("target")) or "").strip()
            live_dls_par = str(((row.get("liveMeta") or {}).get("dlsPar")) or "").strip()
            live_over_limit = str(((row.get("liveMeta") or {}).get("overLimit")) or "").strip()
            new_over_panel = bool((row.get("liveMeta") or {}).get("newOverPanel"))
            all_bowler_lines = []
            seen_bowler_lines = set()
            for b in all_bowlers:
                aligned = self._align_bowler_entry(str(b))
                if aligned and aligned not in seen_bowler_lines:
                    seen_bowler_lines.add(aligned)
                    all_bowler_lines.append(aligned)
            if not all_bowler_lines:
                for b in all_bowler_overs:
                    text = str(b or "").strip()
                    if text and text not in seen_bowler_lines:
                        seen_bowler_lines.add(text)
                        all_bowler_lines.append(text)
            if innings_breakdown:
                self.output.insert(tk.END, "\n")
                for idx, inn in enumerate(innings_breakdown, start=1):
                    batting_team_name = inn.get("battingTeamName", "Unknown Team")
                    team_score_text = "-"
                    if batting_team_name == row.get("homeTeam"):
                        team_score_text = row.get("homeScore", "-")
                    elif batting_team_name == row.get("awayTeam"):
                        team_score_text = row.get("awayScore", "-")
                    crr = self._crr_from_formatted_score(team_score_text)
                    if live_target and live_dls_par:
                        target_suffix = f" | Target {live_target} - DLS Par {live_dls_par}"
                    elif live_target:
                        target_suffix = f" | Target {live_target}"
                    elif live_dls_par:
                        target_suffix = f" | DLS Par {live_dls_par}"
                    else:
                        target_suffix = ""
                    crr_suffix = f" | CRR {crr}" if crr else ""
                    self.output.insert(
                        tk.END,
                        f"Innings {idx} - {batting_team_name}{target_suffix}{crr_suffix}\n",
                        ("section",),
                    )

                    batters = inn.get("batters", [])
                    if batters:
                        for line in self._format_two_column_lines(batters):
                            self.output.insert(tk.END, f"  {line}\n")
                    else:
                        self.output.insert(tk.END, "  No batting scores yet\n", ("subtle",))

                    parsed_score = self._parse_formatted_score(team_score_text)
                    is_second_innings = bool(live_target)
                    bowler = inn.get("bestBowler")
                    if (
                        parsed_score
                        and is_second_innings
                        and parsed_score.get("isOverComplete")
                        and new_over_panel
                    ):
                        end_over = int(float(parsed_score.get("overs") or 0))
                        crr_now = self._crr_from_formatted_score(team_score_text)
                        rrr_now = self._rrr_for_state(
                            runs=parsed_score.get("runs"),
                            target=live_target,
                            overs=parsed_score.get("overs"),
                            over_limit=live_over_limit,
                        )
                        bits = [f"End Over {end_over}"]
                        if crr_now:
                            bits.append(f"CRR {crr_now}")
                        if rrr_now:
                            bits.append(f"RRR {rrr_now}")
                        self.output.insert(tk.END, "\n")
                        self.output.insert(tk.END, f"  {' | '.join(bits)}\n")
                    elif bowler and not (
                        idx == 1
                        and any(
                            " ".join(self._align_bowler_entry(str(bowler)).split()) == " ".join(str(x).split())
                            for x in all_bowler_lines
                        )
                    ):
                        self.output.insert(tk.END, "\n")
                        self.output.insert(tk.END, f"  {self._align_bowler_entry(bowler)}\n")

                    if idx == 1 and all_bowler_lines:
                        self.output.insert(tk.END, "\n")
                        if break_state:
                            self.output.insert(tk.END, f"  {break_state} Snapshot\n", ("meta",))
                        self.output.insert(tk.END, "  Bowlers\n", ("meta",))
                        for b in all_bowler_lines:
                            self.output.insert(tk.END, f"  {b}\n")

                    self.output.insert(tk.END, "\n")
            else:
                self.output.insert(tk.END, "\nNo player scores yet\n\n", ("subtle",))
                errors = row.get("liveErrors") or []
                if isinstance(errors, list) and errors:
                    self.output.insert(tk.END, "Live fetch details:\n", ("meta",))
                    for err in errors:
                        self.output.insert(tk.END, f"  - {err}\n", ("subtle",))
                    self.output.insert(tk.END, "\n")

            self.output.insert(tk.END, "\n")

    def _result_label(self, game):
        if not isinstance(game, dict):
            return None

        # Match-level status/result fields can vary by competition.
        status = str(game.get("status", "")).upper()
        match = game.get("match")
        match_status = str((match or {}).get("status", "")).upper() if isinstance(match, dict) else ""
        match_result = str((match or {}).get("result", "")).upper() if isinstance(match, dict) else ""

        combined = " ".join([status, match_status, match_result])
        if "NO_RESULT" in combined or "NO RESULT" in combined:
            return "NO RESULT"
        if "TIED" in combined or "TIE" in combined or "DRAW" in combined:
            return "TIED"

        # Team-level outcomes can also indicate draw/tie/no-result.
        outcomes = []
        teams = game.get("teams")
        if isinstance(teams, list):
            for t in teams:
                if isinstance(t, dict):
                    outcomes.append(str(t.get("outcome", "")).upper())

        outcomes_text = " ".join(outcomes)
        if "NO_RESULT" in outcomes_text or "NO RESULT" in outcomes_text:
            return "NO RESULT"
        if "DRAW" in outcomes_text or "TIE" in outcomes_text or "TIED" in outcomes_text:
            return "TIED"
        return None

    def _batters_over_runs_from_summary(self, payload, min_runs=21):
        result = {}
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return result

        appearance_lookup = {}
        appearances = data.get("appearances")
        if isinstance(appearances, list):
            for a in appearances:
                if not isinstance(a, dict):
                    continue
                aid = str(a.get("id") or "")
                if not aid:
                    continue
                first = str(a.get("firstName") or "").strip()
                last = str(a.get("lastName") or "").strip()
                full_name = (first + " " + last).strip() or "Unknown Player"
                appearance_lookup[aid] = {
                    "name": full_name,
                    "teamId": str(a.get("teamId") or ""),
                }

        periods = data.get("periods")
        if not isinstance(periods, list):
            return result

        by_team = {}
        for period in periods:
            if not isinstance(period, dict):
                continue
            teams = period.get("teams")
            if not isinstance(teams, list):
                continue
            for team in teams:
                if not isinstance(team, dict):
                    continue
                discipline = str(team.get("discipline") or "").upper()
                if discipline != "BATTING":
                    continue
                team_id = str(team.get("id") or "")
                if not team_id:
                    continue
                team_apps = team.get("appearances")
                if not isinstance(team_apps, list):
                    continue
                for app in team_apps:
                    if not isinstance(app, dict):
                        continue
                    app_id = str(app.get("id") or "")
                    if not app_id:
                        continue
                    runs = self._extract_runs_from_statistics(app.get("statistics"))
                    if runs is None:
                        continue
                    if runs < min_runs:
                        continue
                    player_info = appearance_lookup.get(app_id, {})
                    name = player_info.get("name") or "Unknown Player"
                    existing = by_team.get(team_id, [])
                    if (name, runs) not in existing:
                        existing.append((name, runs))
                    by_team[team_id] = existing

        for team_id, players in by_team.items():
            players_sorted = sorted(players, key=lambda x: x[1], reverse=True)
            result[team_id] = [f"{name} {runs}" for name, runs in players_sorted]
        return result

    def _extract_runs_from_statistics(self, stats):
        if not isinstance(stats, list):
            return None
        for stat in stats:
            if not isinstance(stat, dict):
                continue
            stype = str(stat.get("type") or "").upper()
            if stype in {"RUNS", "TOTAL_RUNS", "BATTER_RUNS"}:
                try:
                    return int(float(stat.get("value")))
                except (TypeError, ValueError):
                    return None
        return None

    def _innings_breakdown_from_summary(self, payload, min_runs=21):
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return []

        appearance_lookup = {}
        appearances = data.get("appearances")
        if isinstance(appearances, list):
            for a in appearances:
                if not isinstance(a, dict):
                    continue
                aid = str(a.get("id") or "")
                if not aid:
                    continue
                first = str(a.get("firstName") or "").strip()
                last = str(a.get("lastName") or "").strip()
                full_name = (first + " " + last).strip() or "Unknown Player"
                appearance_lookup[aid] = full_name

        team_name_lookup = {}
        teams = data.get("teams")
        if isinstance(teams, list):
            for t in teams:
                if isinstance(t, dict):
                    tid = str(t.get("id") or "")
                    name = str(t.get("name") or "").strip()
                    if tid:
                        team_name_lookup[tid] = name or "Unknown Team"

        periods = data.get("periods")
        if not isinstance(periods, list):
            return []

        def sequence_no(period):
            value = period.get("sequenceNo")
            try:
                return int(value)
            except Exception:
                return 9999

        ordered_periods = sorted(
            [p for p in periods if isinstance(p, dict)],
            key=sequence_no,
        )

        innings = []
        for period in ordered_periods:
            pteams = period.get("teams")
            if not isinstance(pteams, list):
                continue
            batting = None
            bowling = None
            for t in pteams:
                if not isinstance(t, dict):
                    continue
                disc = str(t.get("discipline") or "").upper()
                if disc == "BATTING":
                    batting = t
                elif disc == "BOWLING":
                    bowling = t
            if not batting:
                continue

            batting_team_id = str(batting.get("id") or "")
            batting_team_name = team_name_lookup.get(batting_team_id, "Unknown Team")

            batters = []
            batting_apps = batting.get("appearances")
            if isinstance(batting_apps, list):
                for app in batting_apps:
                    if not isinstance(app, dict):
                        continue
                    app_id = str(app.get("id") or "")
                    name = appearance_lookup.get(app_id, "Unknown Player")
                    runs = self._extract_runs_from_statistics(app.get("statistics"))
                    if runs is None or runs < min_runs:
                        continue
                    batters.append((name, runs))
            batters = sorted(batters, key=lambda x: x[1], reverse=True)
            batters_lines = [f"{name} {runs}" for name, runs in batters]

            best_bowler_line = ""
            if isinstance(bowling, dict):
                bowling_apps = bowling.get("appearances")
                best = None
                if isinstance(bowling_apps, list):
                    for app in bowling_apps:
                        if not isinstance(app, dict):
                            continue
                        app_id = str(app.get("id") or "")
                        name = appearance_lookup.get(app_id, "Unknown Player")
                        wickets, runs_conceded, overs = self._extract_bowler_figures(app.get("statistics"))
                        if wickets is None:
                            continue
                        candidate = (
                            -wickets,
                            runs_conceded if runs_conceded is not None else 9999,
                            -(overs or 0),
                        )
                        if best is None or candidate < best[0]:
                            best = (candidate, name, wickets, runs_conceded, overs)
                if best is not None:
                    _, name, wk, rn, ov = best
                    wk_txt = str(int(wk)) if abs(wk - int(wk)) < 1e-9 else f"{wk:.1f}"
                    rn_txt = str(int(rn)) if rn is not None and abs(rn - int(rn)) < 1e-9 else (
                        f"{rn:.1f}" if rn is not None else "-"
                    )
                    ov_txt = str(int(ov)) if ov is not None and abs(ov - int(ov)) < 1e-9 else (
                        f"{ov:.1f}" if ov is not None else "-"
                    )
                    best_bowler_line = f"{name} {wk_txt}/{rn_txt} ({ov_txt})"

            innings.append(
                {
                    "battingTeamName": batting_team_name,
                    "batters": batters_lines,
                    "bestBowler": best_bowler_line,
                }
            )

        return innings

    def _best_bowlers_from_summary(self, payload):
        result = {}
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return result

        appearance_lookup = {}
        appearances = data.get("appearances")
        if isinstance(appearances, list):
            for a in appearances:
                if not isinstance(a, dict):
                    continue
                aid = str(a.get("id") or "")
                if not aid:
                    continue
                first = str(a.get("firstName") or "").strip()
                last = str(a.get("lastName") or "").strip()
                full_name = (first + " " + last).strip() or "Unknown Player"
                appearance_lookup[aid] = {
                    "name": full_name,
                    "teamId": str(a.get("teamId") or ""),
                }

        periods = data.get("periods")
        if not isinstance(periods, list):
            return result

        best = {}
        for period in periods:
            if not isinstance(period, dict):
                continue
            teams = period.get("teams")
            if not isinstance(teams, list):
                continue
            for team in teams:
                if not isinstance(team, dict):
                    continue
                discipline = str(team.get("discipline") or "").upper()
                if discipline != "BOWLING":
                    continue
                team_id = str(team.get("id") or "")
                if not team_id:
                    continue
                team_apps = team.get("appearances")
                if not isinstance(team_apps, list):
                    continue
                for app in team_apps:
                    if not isinstance(app, dict):
                        continue
                    app_id = str(app.get("id") or "")
                    if not app_id:
                        continue
                    wickets, runs_conceded, overs = self._extract_bowler_figures(app.get("statistics"))
                    if wickets is None:
                        continue
                    player_info = appearance_lookup.get(app_id, {})
                    name = player_info.get("name") or "Unknown Player"

                    prev = best.get(team_id)
                    candidate_key = (-wickets, runs_conceded if runs_conceded is not None else 9999, -(overs or 0))
                    if prev is None or candidate_key < prev["sort_key"]:
                        best[team_id] = {
                            "name": name,
                            "wickets": wickets,
                            "runs": runs_conceded,
                            "overs": overs,
                            "sort_key": candidate_key,
                        }

        for team_id, info in best.items():
            wk = str(int(info["wickets"])) if info["wickets"] is not None else "-"
            rn = str(int(info["runs"])) if info["runs"] is not None else "-"
            ov = (
                str(int(info["overs"]))
                if info["overs"] is not None and abs(info["overs"] - int(info["overs"])) < 1e-9
                else (f"{info['overs']:.1f}" if info["overs"] is not None else "-")
            )
            result[team_id] = f"{info['name']} {wk}/{rn} ({ov})"
        return result

    def _score_map_from_summary(self, payload):
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return {}
        periods = data.get("periods")
        if not isinstance(periods, list):
            return {}
        return self._score_map_from_periods(periods)

    def _score_map_from_spectator(self, payload):
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return {}
        result_root = data.get("result")
        if not isinstance(result_root, dict):
            return {}

        team_maps = {}
        for side in ("home", "away"):
            side_root = result_root.get(side)
            if not isinstance(side_root, dict):
                continue
            periods = side_root.get("periods")
            if not isinstance(periods, list):
                continue
            for period in periods:
                if not isinstance(period, dict):
                    continue
                if str(period.get("role") or "").upper() != "BATTING":
                    continue
                period_key = (((period.get("period") or {}).get("value")) or "").upper()
                stats = period.get("statistics")
                if not isinstance(stats, list):
                    continue
                score = None
                wickets = None
                overs = None
                for stat in stats:
                    if not isinstance(stat, dict):
                        continue
                    stat_type = str((((stat.get("type") or {}).get("value")) or "")).upper()
                    count = stat.get("count")
                    if stat_type == "TOTAL_SCORE":
                        score = count
                    elif stat_type == "TOTAL_OUTS":
                        wickets = count
                    elif stat_type == "TOTAL_OVERS":
                        overs = count
                team_maps[side] = {"score": score, "wickets": wickets, "overs": overs}

        return team_maps

    def _innings_breakdown_from_spectator(self, payload, home_team_name, away_team_name, min_runs=0):
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return []

        game_root = data.get("game")
        if not isinstance(game_root, dict):
            return []

        teams = {}
        for side in ("home", "away"):
            side_stats = (game_root.get("statistics") or {}).get(side)
            if not isinstance(side_stats, dict):
                continue
            players = side_stats.get("players")
            if not isinstance(players, list):
                continue
            teams[side] = players

        innings = []
        result_root = data.get("result") or {}
        for side in ("home", "away"):
            side_result = result_root.get(side)
            if not isinstance(side_result, dict):
                continue
            periods = side_result.get("periods")
            if not isinstance(periods, list):
                continue
            for period in periods:
                if not isinstance(period, dict):
                    continue
                if str(period.get("role") or "").upper() != "BATTING":
                    continue
                period_key = str((((period.get("period") or {}).get("value")) or "")).upper()
                batting_team_name = home_team_name if side == "home" else away_team_name

                batters = []
                for player in teams.get(side, []):
                    if not isinstance(player, dict):
                        continue
                    name = str(player.get("name") or "").strip() or "Unknown Player"
                    player_periods = player.get("periodStatistics")
                    if not isinstance(player_periods, list):
                        continue
                    for player_period in player_periods:
                        if not isinstance(player_period, dict):
                            continue
                        player_period_key = str((((player_period.get("period") or {}).get("value")) or "")).upper()
                        if player_period_key != period_key:
                            continue
                        stats = player_period.get("statistics")
                        runs = self._extract_graphql_stat_count(stats, {"CURRENT_RUNS", "TOTAL_RUNS"})
                        if runs is None:
                            continue
                        if runs < min_runs:
                            continue
                        batters.append((name, runs))
                        break

                batters.sort(key=lambda x: x[1], reverse=True)
                batters_lines = [f"{name} {runs}" for name, runs in batters]
                innings.append(
                    {
                        "battingTeamName": batting_team_name,
                        "battingSide": side,
                        "periodKey": period_key,
                        "batters": batters_lines,
                        "bestBowler": "",
                    }
                )
        return innings

    def _spectator_live_meta(self, payload):
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return {}
        result_root = data.get("result") or {}
        if not isinstance(result_root, dict):
            return {}
        current_period = result_root.get("currentPeriod") or {}
        if not isinstance(current_period, dict):
            current_period = {}
        game_root = data.get("game") or {}
        if not isinstance(game_root, dict):
            game_root = {}
        toss_winner = ""
        toss_decision = ""
        toss_sources = [data.get("toss"), game_root.get("toss"), result_root.get("toss")]
        for src in toss_sources:
            if not isinstance(src, dict):
                continue
            if not toss_winner:
                for key in ("winnerTeamName", "winnerName", "winner", "winningTeamName"):
                    value = str(src.get(key) or "").strip()
                    if value:
                        toss_winner = value
                        break
            if not toss_decision:
                for key in ("decision", "electedTo", "choice"):
                    value = str(src.get(key) or "").strip().lower()
                    if value:
                        if value == "bowl":
                            value = "field"
                        toss_decision = value
                        break
        return {
            "currentPeriod": str(current_period.get("value") or "").upper(),
            "currentSide": str(current_period.get("primarySide") or "").lower(),
            "updatedAt": str(game_root.get("updatedAt") or ""),
            "tossWinner": toss_winner,
            "tossDecision": toss_decision,
        }

    def _ordered_innings_for_display(self, innings, live_meta):
        if not isinstance(innings, list):
            return []
        current_side = str((live_meta or {}).get("currentSide") or "").lower()
        current_period = str((live_meta or {}).get("currentPeriod") or "").upper()
        current_team = str((live_meta or {}).get("currentBattingTeam") or "").strip()

        def innings_sort_key(inn):
            if not isinstance(inn, dict):
                return (1, 1)
            is_current = (
                str(inn.get("battingSide") or "").lower() == current_side
                and str(inn.get("periodKey") or "").upper() == current_period
            )
            by_team = current_team and str(inn.get("battingTeamName") or "").strip() == current_team
            return (0 if (is_current or by_team) else 1, 0)

        return sorted(innings, key=innings_sort_key)

    def _format_two_column_lines(self, entries):
        if not isinstance(entries, list):
            return []
        clean_entries = [
            self._align_player_entry(str(entry))
            for entry in entries
            if str(entry).strip()
        ]
        if not clean_entries:
            return []
        left_width = 34
        lines = []
        for idx in range(0, len(clean_entries), 2):
            left = clean_entries[idx]
            right = clean_entries[idx + 1] if idx + 1 < len(clean_entries) else ""
            if right:
                lines.append(f"{left:<{left_width}} {right}")
            else:
                lines.append(left)
        return lines

    def _align_player_entry(self, entry, name_width=24, gap="   "):
        text = str(entry or "").strip()
        if not text:
            return ""
        m = re.match(r"^(\*\s*)?([A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+)\s+(.+)$", text)
        if not m:
            return text
        marker = "*" if m.group(1) else ""
        name = m.group(2).strip()
        tail = m.group(3).strip()
        prefix = "*" if marker else " "
        return f"{prefix}{name:<{name_width}}{gap}{tail}"

    def _align_bowler_entry(self, entry, name_width=24, gap="   "):
        text = str(entry or "").strip()
        if not text:
            return ""
        m = re.match(
            r"^([A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+)\s+(\d+(?:\.\d+)?)\s*-\s*(\d+)\s*-\s*(\d+)\s*-\s*(\d+)$",
            text,
        )
        if not m:
            return text
        name = m.group(1).strip()
        overs = m.group(2).strip()
        maidens = m.group(3).strip()
        runs = m.group(4).strip()
        wickets = m.group(5).strip()
        return (
            f"{name:<{name_width}}{gap}"
            f"{overs:>4} - {maidens:>2} - {runs:>3} - {wickets:>2}"
        )

    def _crr_from_formatted_score(self, score_text):
        parsed = self._parse_formatted_score(score_text)
        if not parsed:
            return ""
        runs = parsed.get("runs")
        overs = parsed.get("overs")
        if runs is None or overs is None or overs <= 0:
            return ""
        return f"{(runs / overs):.2f}"

    def _parse_formatted_score(self, score_text):
        if not isinstance(score_text, str):
            return None
        lead = score_text.split("(", 1)[0].strip()
        match = re.search(r"\((\d+(?:\.\d+)?)\)", score_text)
        if not match:
            return None
        try:
            overs = float(match.group(1))
        except Exception:
            return None
        if "/" in lead:
            try:
                runs = float(lead.split("/", 1)[1].strip())
            except Exception:
                return None
        else:
            try:
                runs = float(lead.strip())
            except Exception:
                return None
        overs_token = match.group(1)
        is_over_complete = False
        if "." not in overs_token:
            is_over_complete = True
        else:
            try:
                is_over_complete = float(overs_token.split(".", 1)[1]) == 0
            except Exception:
                is_over_complete = False
        return {"runs": runs, "overs": overs, "isOverComplete": is_over_complete}

    def _rrr_for_state(self, runs, target, overs, over_limit):
        try:
            runs_f = float(runs)
            target_f = float(target)
            overs_f = float(overs)
            limit_f = float(over_limit)
        except Exception:
            return ""
        remaining = limit_f - overs_f
        if remaining <= 0:
            return ""
        required = max(target_f - runs_f, 0.0)
        return f"{(required / remaining):.2f}"

    def _on_auto_refresh_toggle(self) -> None:
        if self.auto_refresh_var.get():
            self._schedule_auto_refresh_if_enabled()
        else:
            self._cancel_auto_refresh()

    def _schedule_auto_refresh_if_enabled(self) -> None:
        self._cancel_auto_refresh()
        if not self.auto_refresh_var.get():
            return
        self._auto_refresh_job = self.after(5000, self._auto_refresh_tick)

    def _auto_refresh_tick(self) -> None:
        self._auto_refresh_job = None
        if self.auto_refresh_var.get():
            self.fetch_saturday_teams()

    def _cancel_auto_refresh(self) -> None:
        if self._auto_refresh_job is not None:
            try:
                self.after_cancel(self._auto_refresh_job)
            except Exception:
                pass
            self._auto_refresh_job = None

    def _restart_tv_server(self) -> None:
        self._stop_tv_server()
        self._start_tv_server()

    def _start_tv_server(self) -> None:
        app = self

        class TVHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send_json(self, status_code, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_html(self, html):
                body = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = parse.urlparse(self.path).path
                app._record_viewer(self.client_address[0] if self.client_address else "")
                if path in ("/", "/tv"):
                    self._send_html(app._tv_html())
                    return
                if path == "/api/state":
                    self._send_json(200, app._tv_state_payload())
                    return
                if path == "/health":
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"error": "Not found"})

        try:
            server = ThreadingHTTPServer(("0.0.0.0", self._tv_server_port), TVHandler)
            server.daemon_threads = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self._tv_server = server
            self._tv_server_thread = thread
            self._set_tv_url_label()
        except Exception as exc:
            self._set_status(f"TV server failed: {exc}")
            self.tv_url_var.set("TV URL: failed to start")

    def _stop_tv_server(self) -> None:
        if self._tv_server is not None:
            try:
                self._tv_server.shutdown()
                self._tv_server.server_close()
            except Exception:
                pass
            self._tv_server = None
            self._tv_server_thread = None

    def _set_tv_url_label(self) -> None:
        ip = self._detect_lan_ip()
        self.tv_url_var.set(f"TV URL: http://{ip}:{self._tv_server_port}/tv")

    def _detect_lan_ip(self) -> str:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip:
                return ip
        except Exception:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"

    def _tv_state_payload(self):
        state = self._tv_state if isinstance(self._tv_state, dict) else {}
        fixtures = state.get("fixtures") if isinstance(state.get("fixtures"), list) else []
        result = state.get("result") if isinstance(state.get("result"), dict) else {}
        commentary = state.get("commentary") if isinstance(state.get("commentary"), dict) else {}
        active_viewers = self._active_viewer_count()
        return {
            "updatedAt": state.get("updatedAt") or "",
            "result": result,
            "fixtures": fixtures,
            "commentary": commentary,
            "viewers": {
                "active": int(active_viewers),
            },
        }

    def _record_viewer(self, ip: str) -> None:
        text = str(ip or "").strip()
        if not text:
            return
        now = time.time()
        with self._viewer_lock:
            self._viewer_last_seen[text] = now
            cutoff = now - 90.0
            stale = [k for k, ts in self._viewer_last_seen.items() if float(ts) < cutoff]
            for key in stale:
                self._viewer_last_seen.pop(key, None)

    def _active_viewer_count(self, ttl_seconds: float = 35.0) -> int:
        now = time.time()
        ttl = float(ttl_seconds)
        with self._viewer_lock:
            active = [k for k, ts in self._viewer_last_seen.items() if (now - float(ts)) <= ttl]
            return int(len(active))

    def _schedule_viewer_status_refresh(self) -> None:
        try:
            count = self._active_viewer_count()
            self.viewer_count_var.set(f"TV viewers: {count} active")
        except Exception:
            pass
        try:
            self.after(1000, self._schedule_viewer_status_refresh)
        except Exception:
            pass

    def _tv_html(self) -> str:
        return """<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>PlayHQ Live Scores</title>
  <style>
    :root { --bg:#061018; --panel:#0e1d2a; --text:#ecf4ff; --muted:#a8bfda; --accent:#59d3ff; }
    html, body { margin:0; padding:0; background: radial-gradient(circle at top, #0a2033 0%, var(--bg) 55%); color:var(--text); font-family: "Segoe UI", Tahoma, sans-serif; }
    .wrap { max-width: 1400px; margin: 0 auto; padding: 24px; }
    .card { background: rgba(14,29,42,.9); border:1px solid #1d3a52; border-radius:16px; padding:20px; margin-bottom:18px; }
    .card.delayOnly { padding:8px 12px; }
    .card.delayOnly .inning { margin-top:0; border-top:none; padding-top:0; }
    .grade { font-size:30px; font-weight:700; color:var(--accent); margin-bottom:8px; }
    .teams { font-size:28px; margin-bottom:10px; }
    .scores { display:grid; grid-template-columns: 1fr 1fr; gap:16px; margin-bottom:12px; }
    .scoreBox { background:#0a1824; border:1px solid #1f384f; border-radius:12px; padding:22px 26px; }
    .scoreLine { display:flex; align-items:baseline; gap:20px; flex-wrap:nowrap; white-space:nowrap; }
    .teamName { font-size:48px; font-weight:800; letter-spacing:0.4px; }
    .teamScore { font-size:48px; font-weight:800; letter-spacing:0.8px; line-height:1.05; }
    .overs { font-size:48px; color:var(--muted); letter-spacing:0.4px; }
    .target { font-size:38px; color:#ffd88a; letter-spacing:0.3px; }
    .inning { margin-top:10px; border-top:1px solid #1c3348; padding-top:10px; }
    .inningTitle { font-size:22px; color:var(--accent); margin-bottom:8px; }
    .rows { font-size:32px; line-height:1.5; white-space:pre-wrap; font-family: Consolas, "Courier New", monospace; }
    .rows.compact { font-size:28px; line-height:1.0; white-space:normal; }
    .rows.compact div { margin:0; padding:0; white-space:pre; }
    .rows.compact .delayHead { font-size:30px; line-height:0.88; margin:0 0 4px 0; padding:0; }
    .rows.compact .tableHead { font-size:28px; line-height:0.88; margin:0 0 -2px 0; padding:0; }
    .bowlerRow { white-space:pre; }
    .nowrap { white-space:nowrap; }
    .muted { color:var(--muted); }
    .status { font-size:20px; color:#83ffca; margin-bottom:8px; }
    .warn { background:#3a1c1c; border:1px solid #8e3d3d; color:#ffd9d9; padding:10px 12px; border-radius:10px; margin-bottom:10px; font-size:18px; }
    .source { font-size:16px; color:#9fb7d4; margin-top:8px; }
    .voicePanel {
      position: fixed;
      left: 14px;
      top: 12px;
      z-index: 9999;
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
      background: #0f2b40;
      border: 1px solid #2d668d;
      border-radius: 10px;
      padding: 6px 8px;
      color: #dff3ff;
    }
    .voicePanel select {
      background: #123149;
      color: #eaf6ff;
      border: 1px solid #4d95c7;
      border-radius: 6px;
      padding: 5px 8px;
      font-size: 13px;
      max-width: 200px;
    }
    .voicePanel button {
      background: #1f6ea3;
      color: #eaf6ff;
      border: 1px solid #4d95c7;
      border-radius: 6px;
      padding: 6px 10px;
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
    }
    .voicePanel button.off {
      background: #3a4a57;
      border-color: #6b7f8f;
      color: #d3dde6;
    }
    .voiceStatus {
      font-size: 13px;
      color: #b8d9ee;
      max-width: 58vw;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .viewerBadge {
      font-size: 12px;
      color: #e8f8ff;
      background: #1a4562;
      border: 1px solid #3b79a3;
      border-radius: 999px;
      padding: 2px 8px;
      white-space: nowrap;
    }
    .tvClock {
      position: fixed;
      top: 12px;
      right: 14px;
      background: #123149;
      border: 1px solid #2d668d;
      color: #dff3ff;
      border-radius: 10px;
      padding: 6px 10px;
      font-size: 18px;
      font-weight: 700;
      letter-spacing: 0.4px;
      z-index: 9999;
    }
    @media (max-width: 600px) {
      html, body {
        width: 100%;
        max-width: 100%;
        overflow-x: hidden;
      }
      .wrap {
        width: auto;
        max-width: none;
        margin: 0;
        padding: 104px 8px 12px;
      }
      .card {
        border-radius: 12px;
        padding: 10px;
        margin-bottom: 10px;
      }
      .grade {
        font-size: 20px;
        margin-bottom: 4px;
      }
      .teams {
        font-size: 17px;
        margin-bottom: 7px;
      }
      .scores {
        grid-template-columns: minmax(0, 1fr);
        gap: 7px;
        margin-bottom: 8px;
      }
      .scoreBox {
        min-width: 0;
        padding: 10px 12px;
      }
      .scoreLine {
        min-width: 0;
        gap: 5px 10px;
        flex-wrap: wrap;
        white-space: normal;
      }
      .teamName {
        min-width: 0;
        max-width: 100%;
        overflow-wrap: anywhere;
        font-size: 25px;
        line-height: 1.08;
      }
      .teamScore {
        font-size: 25px;
        line-height: 1.08;
      }
      .overs {
        font-size: 20px;
      }
      .target {
        font-size: 19px;
      }
      .inning {
        margin-top: 7px;
        padding-top: 7px;
      }
      .inningTitle {
        font-size: 17px;
        margin-bottom: 5px;
      }
      .rows {
        max-width: 100%;
        overflow-wrap: anywhere;
        font-size: 17px;
        line-height: 1.35;
      }
      .rows .bowlerRow {
        overflow: hidden;
        overflow-wrap: normal;
        white-space: pre;
        font-size: inherit;
        line-height: inherit;
        letter-spacing: normal;
      }
      .rows.compact {
        font-size: 16px;
        line-height: 1.2;
      }
      .rows.compact div {
        white-space: pre-wrap;
      }
      .rows.compact .delayHead {
        font-size: 18px;
        line-height: 1.15;
      }
      .rows.compact .tableHead {
        font-size: 15px;
        line-height: 1.15;
      }
      .status {
        font-size: 15px;
      }
      .warn {
        padding: 8px;
        font-size: 14px;
      }
      .source {
        font-size: 12px;
      }
      .voicePanel {
        left: 6px;
        right: 6px;
        top: 6px;
        display: grid;
        grid-template-columns: minmax(0, auto) minmax(0, 1fr) minmax(0, 1fr);
        gap: 5px;
        padding: 6px;
      }
      .voicePanel button,
      .voicePanel select {
        min-width: 0;
        width: 100%;
        max-width: 100%;
        padding: 5px 6px;
        font-size: 11px;
      }
      .viewerBadge {
        display: none;
      }
      .voiceStatus {
        grid-column: 1 / -1;
        max-width: none;
        font-size: 11px;
      }
      .tvClock {
        display: none;
      }
    }
  </style>
</head>
<body>
  <div id="voicePanel" class="voicePanel">
    <button id="voiceToggleBtn" class="off" type="button">Enable Phone Voice</button>
    <select id="phoneVoiceLang" title="Phone language"></select>
    <select id="phoneVoiceName" title="Phone voice"></select>
    <div id="viewerBadge" class="viewerBadge">Viewers: 0</div>
    <div id="voiceStatus" class="voiceStatus">Phone voice is off</div>
  </div>
  <div id="tvClock" class="tvClock">--:--:--</div>
  <div class="wrap">
    <div id="content"></div>
  </div>
  <script>
    function updateClock() {
      const now = new Date();
      let h = now.getHours() % 12;
      if (h === 0) h = 12;
      const hh = String(h);
      const mm = String(now.getMinutes()).padStart(2, '0');
      const el = document.getElementById('tvClock');
      if (el) el.textContent = `${hh}:${mm}`;
    }
    let lastUpdatedAt = '';
    let lastFetchOkAt = 0;
    let phoneVoiceEnabled = false;
    let lastCommentarySeqSeen = 0;
    let lastCommentarySeqSpoken = 0;
    let pendingCommentaryLine = '';
    let pendingCommentarySeq = 0;
    let availableVoices = [];
    let speechUnlocked = false;
    let selectedPhoneLang = '';
    let selectedPhoneVoiceName = '';
    let preferredAutoLang = 'en-AU';
    let currentCommentaryLang = 'en';

    function updateViewerBadge(viewers) {
      const el = document.getElementById('viewerBadge');
      if (!el) return;
      const data = (viewers && typeof viewers === 'object') ? viewers : {};
      const active = Number(data.active || 0);
      el.textContent = `Viewers: ${active}`;
    }

    function loadPhoneVoicePref() {
      try {
        return localStorage.getItem('playhq_phone_voice') === 'on';
      } catch (e) {
        return false;
      }
    }

    function savePhoneVoicePref(enabled) {
      try {
        localStorage.setItem('playhq_phone_voice', enabled ? 'on' : 'off');
      } catch (e) {
      }
    }

    function loadPhoneVoiceLangPref() {
      try {
        return String(localStorage.getItem('playhq_phone_voice_lang') || '').trim();
      } catch (e) {
        return '';
      }
    }

    function savePhoneVoiceLangPref(value) {
      try {
        localStorage.setItem('playhq_phone_voice_lang', String(value || ''));
      } catch (e) {
      }
    }

    function loadPhoneVoiceNamePref() {
      try {
        return String(localStorage.getItem('playhq_phone_voice_name') || '').trim();
      } catch (e) {
        return '';
      }
    }

    function savePhoneVoiceNamePref(value) {
      try {
        localStorage.setItem('playhq_phone_voice_name', String(value || ''));
      } catch (e) {
      }
    }

    function updateVoiceUi() {
      const btn = document.getElementById('voiceToggleBtn');
      const status = document.getElementById('voiceStatus');
      if (btn) {
        btn.textContent = phoneVoiceEnabled ? 'Phone Voice On' : 'Enable Phone Voice';
        if (phoneVoiceEnabled) btn.classList.remove('off');
        else btn.classList.add('off');
      }
      if (status) {
        if (phoneVoiceEnabled) {
          status.textContent = 'Phone voice is on';
        } else {
          status.textContent = 'Phone voice is off';
        }
      }
    }

    function updateVoiceStatusText(text) {
      const status = document.getElementById('voiceStatus');
      if (status) status.textContent = String(text || '');
    }

    function applyVoiceSelectorDefaults() {
      if (!availableVoices || !availableVoices.length) return;
      if (!selectedPhoneLang) {
        const desired = String(preferredAutoLang || '').trim();
        if (desired) {
          const hasDesired = availableVoices.some(v => String(v.lang || '').trim().toLowerCase() === desired.toLowerCase());
          if (hasDesired) {
            selectedPhoneLang = desired;
            return;
          }
        }
        const hasEnAu = availableVoices.some(v => /en[-_]au/i.test(String(v.lang || '')));
        if (hasEnAu) selectedPhoneLang = 'en-AU';
      }
    }

    function uniqueLangs(voices) {
      const set = new Set();
      for (const v of (Array.isArray(voices) ? voices : [])) {
        const lang = String(v && v.lang ? v.lang : '').trim();
        if (lang) set.add(lang);
      }
      return Array.from(set).sort();
    }

    function escHtml(value) {
      return String(value || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    function populatePhoneVoiceSelectors() {
      const langSel = document.getElementById('phoneVoiceLang');
      const voiceSel = document.getElementById('phoneVoiceName');
      if (!langSel || !voiceSel) return;
      const voices = availableVoices && availableVoices.length ? availableVoices : [];
      if (!voices.length) {
        langSel.innerHTML = '<option value="">Lang: Auto</option>';
        voiceSel.innerHTML = '<option value="">Voice: Auto</option>';
        updateVoiceStatusText('No browser voices reported on this device');
        return;
      }

      applyVoiceSelectorDefaults();
      const langs = uniqueLangs(voices);
      const langOptions = ['<option value="">Lang: Auto</option>']
        .concat(langs.map(l => `<option value="${escHtml(l)}">${escHtml(l)}</option>`))
        .join('');
      langSel.innerHTML = langOptions;
      langSel.value = selectedPhoneLang && langs.includes(selectedPhoneLang) ? selectedPhoneLang : '';
      if (selectedPhoneLang && langSel.value !== selectedPhoneLang) {
        selectedPhoneLang = '';
      }

      const filtered = selectedPhoneLang
        ? voices.filter(v => String(v.lang || '') === selectedPhoneLang)
        : voices.slice();
      const voiceOptions = ['<option value="">Voice: Auto</option>']
        .concat(filtered.map(v => {
          const nm = String(v.name || 'Voice');
          const lg = String(v.lang || '');
          return `<option value="${escHtml(nm)}">${escHtml(nm)}${lg ? ' (' + escHtml(lg) + ')' : ''}</option>`;
        }))
        .join('');
      voiceSel.innerHTML = voiceOptions;
      const voiceNames = new Set(filtered.map(v => String(v.name || '').trim()));
      voiceSel.value = (selectedPhoneVoiceName && voiceNames.has(selectedPhoneVoiceName))
        ? selectedPhoneVoiceName
        : '';
      if (selectedPhoneVoiceName && voiceSel.value !== selectedPhoneVoiceName) {
        selectedPhoneVoiceName = '';
      }
      updateVoiceStatusText(`Voices loaded: ${voices.length}`);
    }

    function pickVoice() {
      const voices = availableVoices && availableVoices.length ? availableVoices : (window.speechSynthesis ? window.speechSynthesis.getVoices() : []);
      if (!voices || !voices.length) return null;
      if (selectedPhoneVoiceName) {
        const exact = voices.find(v => String(v.name || '').trim() === selectedPhoneVoiceName);
        if (exact) return exact;
      }
      if (selectedPhoneLang) {
        const byLang = voices.find(v => String(v.lang || '').trim().toLowerCase() === selectedPhoneLang.toLowerCase());
        if (byLang) return byLang;
        // If the selected language has no explicit voice listing, leave voice unset
        // so browser/OS can choose best default for utter.lang.
        return null;
      }
      const enAu = voices.find(v => /en[-_]au/i.test(String(v.lang || '')));
      if (enAu) return enAu;
      const enAny = voices.find(v => /^en/i.test(String(v.lang || '')));
      if (enAny) return enAny;
      return voices[0];
    }

    function ensureVoicesLoaded() {
      if (!('speechSynthesis' in window)) return;
      availableVoices = window.speechSynthesis.getVoices() || [];
      populatePhoneVoiceSelectors();
      window.speechSynthesis.onvoiceschanged = () => {
        availableVoices = window.speechSynthesis.getVoices() || [];
        populatePhoneVoiceSelectors();
      };
    }

    function onPhoneLangChanged() {
      const langSel = document.getElementById('phoneVoiceLang');
      selectedPhoneLang = langSel ? String(langSel.value || '').trim() : '';
      savePhoneVoiceLangPref(selectedPhoneLang);
      selectedPhoneVoiceName = '';
      savePhoneVoiceNamePref('');
      populatePhoneVoiceSelectors();
      updateVoiceStatusText(selectedPhoneLang ? `Phone language set to ${selectedPhoneLang}` : 'Phone language set to auto');
    }

    function onPhoneVoiceChanged() {
      const voiceSel = document.getElementById('phoneVoiceName');
      selectedPhoneVoiceName = voiceSel ? String(voiceSel.value || '').trim() : '';
      savePhoneVoiceNamePref(selectedPhoneVoiceName);
      updateVoiceStatusText(selectedPhoneVoiceName ? `Phone voice set to ${selectedPhoneVoiceName}` : 'Phone voice set to auto');
    }

    function speakPhoneLine(text, forceSpeak) {
      if (!phoneVoiceEnabled && !forceSpeak) return false;
      if (!('speechSynthesis' in window)) {
        updateVoiceStatusText('Browser speech is not supported on this device');
        return false;
      }
      const line = String(text || '').trim();
      if (!line) return false;
      try {
        const utter = new SpeechSynthesisUtterance(line);
        const voice = pickVoice();
        if (voice) utter.voice = voice;
        if (selectedPhoneLang) utter.lang = selectedPhoneLang;
        else if (voice && voice.lang) utter.lang = String(voice.lang);
        utter.rate = 1.05;
        utter.pitch = 1.0;
        utter.volume = 1.0;
        utter.onstart = () => {
          speechUnlocked = true;
          const vn = voice && voice.name ? String(voice.name) : 'default';
          const vl = utter.lang || (voice && voice.lang ? String(voice.lang) : 'default');
          updateVoiceStatusText(`Speaking (${vn} / ${vl}): ${line}`);
        };
        utter.onend = () => updateVoiceStatusText('Phone voice is on');
        utter.onerror = () => updateVoiceStatusText('Speech blocked by browser; tap Enable Phone Voice again');
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(utter);
        return true;
      } catch (e) {
        updateVoiceStatusText('Unable to speak on this browser');
        return false;
      }
    }

    function unlockSpeechFromGesture() {
      if (!('speechSynthesis' in window)) return false;
      try {
        const unlockUtter = new SpeechSynthesisUtterance('Phone voice enabled');
        const voice = pickVoice();
        if (voice) unlockUtter.voice = voice;
        if (selectedPhoneLang) unlockUtter.lang = selectedPhoneLang;
        else if (voice && voice.lang) unlockUtter.lang = String(voice.lang);
        unlockUtter.rate = 1.0;
        unlockUtter.pitch = 1.0;
        unlockUtter.volume = 1.0;
        unlockUtter.onstart = () => { speechUnlocked = true; };
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(unlockUtter);
        return true;
      } catch (e) {
        return false;
      }
    }

    function handlePhoneCommentary(commentary) {
      const data = (commentary && typeof commentary === 'object') ? commentary : {};
      const langHint = String(data.lang || '').trim().toLowerCase();
      if (langHint === 'hi') {
        currentCommentaryLang = 'hi';
        preferredAutoLang = 'hi-IN';
      } else if (langHint === 'en') {
        currentCommentaryLang = 'en';
        preferredAutoLang = 'en-AU';
      }
      if (!loadPhoneVoiceLangPref() && !selectedPhoneLang) {
        applyVoiceSelectorDefaults();
        populatePhoneVoiceSelectors();
      }
      const seq = Number(data.seq || 0);
      const line = String(data.line || '').trim();
      if (!seq || !line) return;
      if (seq <= lastCommentarySeqSeen) return;
      lastCommentarySeqSeen = seq;
      pendingCommentarySeq = seq;
      pendingCommentaryLine = line;
      if (phoneVoiceEnabled && pendingCommentarySeq > lastCommentarySeqSpoken) {
        if (speakPhoneLine(pendingCommentaryLine)) {
          lastCommentarySeqSpoken = pendingCommentarySeq;
        }
      }
    }

    function togglePhoneVoice() {
      phoneVoiceEnabled = !phoneVoiceEnabled;
      savePhoneVoicePref(phoneVoiceEnabled);
      updateVoiceUi();
      if (phoneVoiceEnabled) {
        const unlocked = unlockSpeechFromGesture();
        if (!unlocked) {
          updateVoiceStatusText('Tap again to enable speech');
        }
      }
      if (phoneVoiceEnabled && pendingCommentarySeq > lastCommentarySeqSpoken && pendingCommentaryLine) {
        if (speakPhoneLine(pendingCommentaryLine, true)) {
          lastCommentarySeqSpoken = pendingCommentarySeq;
        }
      }
    }

    function initPhoneVoice() {
      phoneVoiceEnabled = loadPhoneVoicePref();
      selectedPhoneLang = loadPhoneVoiceLangPref();
      selectedPhoneVoiceName = loadPhoneVoiceNamePref();
      updateVoiceUi();
      ensureVoicesLoaded();
      const btn = document.getElementById('voiceToggleBtn');
      if (btn) btn.addEventListener('click', togglePhoneVoice);
      const langSel = document.getElementById('phoneVoiceLang');
      if (langSel) langSel.addEventListener('change', onPhoneLangChanged);
      const voiceSel = document.getElementById('phoneVoiceName');
      if (voiceSel) voiceSel.addEventListener('change', onPhoneVoiceChanged);
      if (!('speechSynthesis' in window)) {
        updateVoiceStatusText('Browser speech is not supported on this device');
      } else {
        updateVoiceStatusText('Tap Enable Phone Voice to allow speech');
      }
    }

    async function loadState() {
      try {
        const res = await fetch(`/api/state?ts=${Date.now()}`, {
          cache: 'no-store',
          headers: { 'cache-control': 'no-cache', 'pragma': 'no-cache' }
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const state = await res.json();
        lastFetchOkAt = Date.now();
        lastUpdatedAt = String(state.updatedAt || '');
        render(state);
        updateViewerBadge(state.viewers || {});
        handlePhoneCommentary(state.commentary || {});
      } catch (e) {
        const ageMs = lastFetchOkAt ? (Date.now() - lastFetchOkAt) : Number.MAX_SAFE_INTEGER;
        // Keep last good render for short outages only; show stale warning if old.
        if (!document.getElementById('content').innerHTML.trim() || ageMs > 15000) {
          const stamp = lastUpdatedAt ? `Last update: ${lastUpdatedAt}` : 'No recent update';
          document.getElementById('content').innerHTML = `<div class="card">Unable to load live data.<br><span class="muted">${stamp}</span></div>`;
        }
      }
    }
    function alignBatterEntry(x) {
      const s = String(x || '').trim();
      const m = s.match(/^(\\*\\s*)?([A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+)\\s+(.+)$/);
      if (!m) return s;
      const nameWidth = 24;
      const marker = m[1] ? '*' : '';
      const name = m[2];
      const tail = m[3];
      const prefix = marker ? '*' : ' ';
      return prefix + name.padEnd(nameWidth, ' ') + '   ' + tail;
    }
    function alignBowlerEntry(x) {
      const s = String(x || '').trim();
      const m = s.match(/^([A-Z][A-Za-z'.`-]+(?: [A-Z][A-Za-z'.`-]+)+)\\s+(\\d+(?:\\.\\d+)?)\\s*-\\s*(\\d+)\\s*-\\s*(\\d+)\\s*-\\s*(\\d+)$/);
      if (!m) return s;
      const nameWidth = 18;
      const name = m[1];
      const o = m[2];
      const mds = m[3];
      const r = m[4];
      const w = m[5];
      return name.padEnd(nameWidth, ' ') + '  ' + `${o}-${mds}-${r}-${w}`;
    }
    function bowlerTableHeaderLine() {
      const nameWidth = 18;
      return 'Bowler'.padEnd(nameWidth + 2, ' ') + 'O-M-R-W';
    }
    function parseScoreText(scoreText) {
      const s = String(scoreText || '').trim();
      const m = s.match(/^(.*?)(?:\\s*\\(([^)]+)\\))?$/);
      if (!m) return null;
      const lead = String(m[1] || '').trim();
      const ov = String(m[2] || '').trim();
      if (!lead || !ov || lead === '-' || ov === '-') return null;
      const parts = lead.split('/');
      if (parts.length < 2) return null;
      const runs = parseFloat(parts[1]);
      const overs = parseFloat(ov);
      if (!isFinite(runs) || !isFinite(overs) || overs <= 0) return null;
      const isOverComplete = !ov.includes('.') || ov.endsWith('.0');
      return { runs, overs, crr: (runs / overs).toFixed(2), isOverComplete };
    }
    function rrrFromState(runs, target, overs, overLimit) {
      const r = Number(runs), t = Number(target), o = Number(overs), l = Number(overLimit);
      if (!isFinite(r) || !isFinite(t) || !isFinite(o) || !isFinite(l)) return '';
      const rem = l - o;
      if (rem <= 0) return '';
      return (Math.max(t - r, 0) / rem).toFixed(2);
    }
    function uniqueNonEmpty(xs) {
      const seen = new Set();
      const out = [];
      for (const x of (Array.isArray(xs) ? xs : [])) {
        const s = String(x || '').trim();
        if (!s || seen.has(s)) continue;
        seen.add(s);
        out.push(s);
      }
      return out;
    }
    function row(x, className = ''){
      const cls = className ? ` class="${className}"` : '';
      return `<div${cls}>${x}</div>`;
    }
    function render(state) {
      const result = state.result || {};
      const fixtures = Array.isArray(state.fixtures) ? state.fixtures : [];
      if (!fixtures.length) {
        document.getElementById('content').innerHTML = '<div class="card">No fixtures found yet.</div>';
        return;
      }
        const html = fixtures.map(f => {
          const innings = Array.isArray(f.inningsBreakdown) ? f.inningsBreakdown : [];
          const allBowlers = Array.isArray(f.allBowlers) ? f.allBowlers : [];
          const allBowlerOvers = Array.isArray(f.allBowlerOvers) ? f.allBowlerOvers : [];
          const breakState = String((f.liveMeta || {}).breakState || '').trim();
          const isDelay = /DELAY/i.test(breakState);
          const liveErrors = Array.isArray(f.liveErrors) ? f.liveErrors : [];
          const fullBowlerLines = uniqueNonEmpty(allBowlers.map(b => alignBowlerEntry(String(b || ''))));
          const allBowlerLines = fullBowlerLines.length ? fullBowlerLines : uniqueNonEmpty(allBowlerOvers);
        const statusBits = [];
        if (f.gameStatus) statusBits.push(f.gameStatus);
        if (f.resultLabel) statusBits.push(f.resultLabel);
        if (f.abandoned) statusBits.push('ABANDONED');
        let warnHtml = '';
        if ((f.liveSource || '') !== 'chrome_dom' && (f.homeScore === '-' && f.awayScore === '-')) {
          warnHtml = `<div class="warn">Live feed not connected. Open PlayHQ match in Chrome debug on PC.</div>`;
        }
        if (liveErrors.some(e => String(e).includes('ECONNREFUSED 127.0.0.1:9222'))) {
          warnHtml = `<div class="warn">Chrome debug is not running. Start Chrome with --remote-debugging-port=9222.</div>`;
        }
        const inningHtml = innings.map((inn, idx) => {
          const batters = Array.isArray(inn.batters) ? inn.batters : [];
          const batRows = batters.length ? batters.map(b => row(alignBatterEntry(b))).join('') : row('<span class="muted">No batting scores yet</span>');
          const battingTeam = String(inn.battingTeamName || '').trim();
          let teamScore = '-';
          if (battingTeam && battingTeam === f.homeTeam) teamScore = f.homeScore || '-';
          else if (battingTeam && battingTeam === f.awayTeam) teamScore = f.awayScore || '-';
          const ps = parseScoreText(teamScore);
          const target = String((f.liveMeta || {}).target || '').trim();
          const overLimit = String((f.liveMeta || {}).overLimit || '').trim();
          const newOverPanel = !!((f.liveMeta || {}).newOverPanel);
          const isSecondInnings = !!target;
          let metricLine = '';
          if (ps && isSecondInnings && ps.isOverComplete && newOverPanel) {
            const bits = [`End Over ${Math.floor(ps.overs)}`];
            if (ps.crr) bits.push(`CRR ${ps.crr}`);
            const rrr = rrrFromState(ps.runs, target, ps.overs, overLimit);
            if (rrr) bits.push(`RRR ${rrr}`);
            metricLine = row('&nbsp;') + row(bits.join(' | '));
          } else if (inn.bestBowler && !(idx === 0 && allBowlerLines.length)) {
            metricLine = row('&nbsp;') + row(alignBowlerEntry(inn.bestBowler), 'bowlerRow');
          }
          const bowlingTitle = breakState ? `${breakState} Snapshot - Bowler` : 'Bowler';
          const allBowling = (idx === 0 && allBowlerLines.length)
            ? row('&nbsp;') + row(`<span class="muted">${bowlingTitle}</span>`) + allBowlerLines.map(b => row(b, 'bowlerRow')).join('')
            : '';
          return `<div class="inning"><div class="rows">${batRows}${metricLine}${allBowling}</div></div>`;
        }).join('');
        const delayHtml = (() => {
          if (!isDelay) return '';
          const title = breakState || 'Delay';
          const rows = allBowlerLines.length
            ? allBowlerLines.map(b => `<div class="bowlerRow">${b}</div>`).join('')
            : '<div><span class="muted">No bowler data yet</span></div>';
          return `
            <div class="inning">
              <div class="rows compact">
                <div class="delayHead muted">${title}</div>
                <div class="tableHead muted">${bowlerTableHeaderLine()}</div>
                ${rows}
              </div>
            </div>
          `;
        })();
        return `
          <div class="card${isDelay ? ' delayOnly' : ''}">
            ${warnHtml}
            ${isDelay ? delayHtml : (() => {
              const firstInnings = innings.length ? innings[0] : null;
              const meta = (f.liveMeta || {});
              const battingTeam = meta.currentBattingTeam || (firstInnings && firstInnings.battingTeamName ? firstInnings.battingTeamName : (f.homeTeam || '?'));
              const target = String(meta.target || '').trim();
              const dlsPar = String(meta.dlsPar || '').trim();
              let battingScore = '-';
              if (battingTeam === f.homeTeam) battingScore = f.homeScore || '-';
              else if (battingTeam === f.awayTeam) battingScore = f.awayScore || '-';
              let scoreOnly = battingScore;
              let oversOnly = '';
              const m = String(battingScore).match(/^(.*?)(?:\\s*\\(([^)]+)\\))?$/);
              if (m) {
                scoreOnly = (m[1] || '-').trim() || '-';
                oversOnly = (m[2] || '').trim();
              }
              const oversLine = oversOnly ? `<span class="overs">(${oversOnly})</span>` : '';
              let targetText = '';
              if (target && dlsPar) targetText = `Target ${target} - DLS Par ${dlsPar}`;
              else if (target) targetText = `Target ${target}`;
              else if (dlsPar) targetText = `DLS Par ${dlsPar}`;
              const targetLine = targetText ? `<span class="target">${targetText}</span>` : '';
              return `<div class="scores"><div class="scoreBox"><div class="scoreLine"><span class="teamName">${battingTeam} - </span><span class="teamScore">${scoreOnly}</span>${oversLine}${targetLine}</div></div></div>`;
            })()}
            ${isDelay ? '' : inningHtml}
          </div>
        `;
      }).join('');
      document.getElementById('content').innerHTML = html;
    }
    updateClock();
    setInterval(updateClock, 1000);
    initPhoneVoice();
    loadState();
    setInterval(loadState, 5000);
  </script>
</body>
</html>"""

    def _on_close(self) -> None:
        self._cancel_auto_refresh()
        self._stop_tv_server()
        self.voice_output.close()
        self.destroy()

    def _extract_graphql_stat_count(self, stats, types):
        if not isinstance(stats, list):
            return None
        allowed = {str(t).upper() for t in types}
        for stat in stats:
            if not isinstance(stat, dict):
                continue
            stat_type = str((((stat.get("type") or {}).get("value")) or "")).upper()
            if stat_type in allowed:
                count = stat.get("count")
                try:
                    return int(float(count))
                except (TypeError, ValueError):
                    return None
        return None

    def _extract_bowler_figures(self, stats):
        if not isinstance(stats, list):
            return None, None, None
        wickets = None
        runs = None
        overs = None
        for stat in stats:
            if not isinstance(stat, dict):
                continue
            stype = str(stat.get("type") or "").upper()
            value = stat.get("value")
            try:
                num = float(value)
            except (TypeError, ValueError):
                continue
            if stype == "WICKETS":
                wickets = num
            elif stype == "RUNS":
                runs = num
            elif stype == "OVERS":
                overs = num
        return wickets, runs, overs

    def _score_map_from_periods(self, periods):
        result = {}
        if not isinstance(periods, list):
            return result

        totals_by_team_id = {}
        wickets_by_team_id = {}
        overs_by_team_id = {}
        for period in periods:
            if not isinstance(period, dict):
                continue
            pteams = period.get("teams")
            if not isinstance(pteams, list):
                continue
            for pt in pteams:
                if not isinstance(pt, dict):
                    continue
                tid = str(pt.get("id") or "")
                if not tid:
                    continue
                stats = (((pt.get("outcome") or {}).get("statistics")) or pt.get("statistics") or [])
                if not isinstance(stats, list):
                    continue
                for stat in stats:
                    if not isinstance(stat, dict):
                        continue
                    stype = str(stat.get("type") or "").upper()
                    try:
                        value = float(stat.get("value"))
                    except (TypeError, ValueError):
                        continue
                    if stype == "TOTAL_SCORE":
                        totals_by_team_id[tid] = totals_by_team_id.get(tid, 0.0) + value
                    elif stype == "TOTAL_OUTS":
                        wickets_by_team_id[tid] = wickets_by_team_id.get(tid, 0.0) + value
                    elif stype == "TOTAL_OVERS":
                        overs_by_team_id[tid] = overs_by_team_id.get(tid, 0.0) + value

        all_ids = set(totals_by_team_id.keys()) | set(wickets_by_team_id.keys()) | set(overs_by_team_id.keys())
        for tid in all_ids:
            result[tid] = {
                "score": totals_by_team_id.get(tid),
                "wickets": wickets_by_team_id.get(tid),
                "overs": overs_by_team_id.get(tid),
            }
        return result


    def _set_status(self, text: str) -> None:
        self.after(0, lambda: self.status_var.set(text))


if __name__ == "__main__":
    app = PlayHQViewer()
    app.mainloop()


