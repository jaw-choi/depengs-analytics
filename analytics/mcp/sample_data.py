"""시연·테스트용 가짜 플레이테스트 데이터(실제 데이터 아님)
상황: 2026-12-10 현장 PC 1대에서 참가자 N명이 돌아가며 플레이. 가끔만 게임을 껐다 켬.
일부러 '노말 16스테이지 벽'을 넣어 두어서, 분석 도구가 그 벽을 찾아내는지 확인할 수 있다.
"""
from __future__ import annotations

import json
import random
import uuid
from datetime import datetime, timedelta


def generate_events(players: int = 30, seed: int = 7, day: str = "2026-12-10") -> list[dict]:
    rng = random.Random(seed)
    events: list[dict] = []
    inst = "pc-booth-1"
    t = datetime.fromisoformat(f"{day}T10:00:00")          # 한국 시간
    session = str(uuid.UUID(int=rng.getrandbits(128)))
    run_number = 0

    def add(name, value, when, run_id=None, props=None, ver="1.1.4"):
        events.append({
            "game_id": "penguin_defense", "event_name": name,
            "event_id": str(uuid.UUID(int=rng.getrandbits(128))),
            "installation_id": inst, "session_id": session, "app_version": ver, "value": value,
            "run_id": run_id, "props": json.dumps(props or {}), "dt": when.date().isoformat(),
            "event_time_utc": when - timedelta(hours=9), "event_time_kst": when, "event_date_kst": when.date(),
        })

    add("app_open", 0, t, props={"os_region": "KR", "screen_w": 1920, "screen_h": 1080})
    for p in range(players):
        if p > 0 and rng.random() < 0.3:                    # 30%만 사람 바뀔 때 게임 재시작
            session = str(uuid.UUID(int=rng.getrandbits(128)))
            add("app_open", 0, t, props={"os_region": "KR"})
        tries = rng.choices([1, 2, 3], weights=[5, 3, 2])[0]
        for k in range(tries):
            run_number += 1
            run_id = str(uuid.UUID(int=rng.getrandbits(128)))
            mode = "normal" if k == 0 or rng.random() < 0.7 else "hard"
            add("run_start", 0 if mode == "normal" else 1, t, run_id,
                {"mode_name": mode, "run_number": run_number, "run_in_session": k + 1})
            wall = 16 if mode == "normal" else 9            # 일부러 넣은 난이도 벽
            wave = min(wall + rng.choice([0, 0, 0, 1, 2]), max(1, int(rng.gauss(wall - 2, 4))))
            if rng.random() < 0.15:
                wave = rng.randint(1, 5)                    # 금방 그만두는 판
            stage_sec = rng.uniform(25, 40)
            for w in range(1, wave):
                add("wave_end", w, t + timedelta(seconds=stage_sec * w), run_id,
                    {"wave": w, "alive": rng.randint(0, 45), "gold": rng.randint(0, 300), "speed": rng.choice([1, 2])})
            end = t + timedelta(seconds=stage_sec * wave)
            result = "quit" if wave <= 5 and rng.random() < 0.5 else "defeat"
            add("run_summary", wave, end, run_id,
                {"result": result, "mode_name": mode, "run_number": run_number, "wave": wave,
                 "play_sec": int(stage_sec * wave), "score": wave * 100 + rng.randint(0, 99),
                 "merge_try": rng.randint(0, 12), "casino_enter": rng.randint(0, 3),
                 "sec_x2": rng.randint(0, int(stage_sec * wave)), "hotkeys": rng.randint(0, 40)})
            t = end + timedelta(seconds=rng.uniform(5, 25))  # 같은 사람: 바로 다시 시작
        t += timedelta(seconds=rng.uniform(90, 240))         # 사람 교대: 1.5~4분
    # 개발자 테스트 데이터(분석에서 빠져야 함)
    add("run_start", 0, t, "dev-run", {"mode_name": "normal"}, ver="1.1.4-dev")
    add("run_summary", 30, t + timedelta(minutes=5), "dev-run",
        {"result": "clear", "mode_name": "normal", "wave": 30, "play_sec": 300}, ver="1.1.4-dev")
    return events
