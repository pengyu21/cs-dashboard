# -*- coding: utf-8 -*-
"""
성형외과 상담 통합 대시보드 (셀레니움 수집 + 구글시트 DB + Tkinter GUI · 단일 파일)
================================================================================
바비톡 · 강남언니 · 네이버지도 · 여신티켓 · 온라인상담 · 온라인예약 · 카카오톡
→ 셀레니움이 채널을 순회하며 새 상담을 수집 → 저장(구글시트 또는 로컬)
→ '오늘 날짜 중 아직 확인 안 한' 상담을 한 화면에 모아 보여주는 토탈 대시보드.

실행 (추가 설치 불필요):
    python total.py

동작 모드:
    DEMO_MODE = True   → 셀레니움 없이 가짜 유입 생성(테스트용)
    DEMO_MODE = False  → 각 채널을 셀레니움으로 실제 수집(_scrape 구현 필요)

저장 백엔드:
    SHEET_URL 비어있음 → 로컬 SQLite (data/consultations.db)
    SHEET_URL 입력됨   → 구글시트 (service_account.json 으로 연결)
                         ※ 시트를 service account 이메일에 '편집자'로 공유해야 함

구조:
    [설정] · [모델] · [셀레니움] · [채널×7] · [데모] · [저장소] · [수집] · [화면]

새 채널 추가:  '채널' 영역에 클래스 하나(@register) 추가 + ENABLED 한 줄.
실제 연동:     각 채널의 LOGIN_URL/LIST_URL/_scrape() 채우기 → DEMO_MODE=False.
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Dict, List, Optional, Type

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent   # exe 옆 (DB·크롬프로필 등 쓰기용)
    BUNDLE_DIR = Path(sys._MEIPASS)                    # exe 안에 넣은 읽기전용 파일
else:
    BASE_DIR = BUNDLE_DIR = Path(__file__).resolve().parent

# ══════════════════════════════════════════════════════════════
# [설정]  운영 중 자주 바꾸는 값
# ══════════════════════════════════════════════════════════════
DEMO_MODE = False                      # True=가짜유입 / False=셀레니움 실제수집


# ── 비밀값 로딩 (secrets.json) ─────────────────────────────────
#   이 코드는 깃허브 공개 저장소로 자동 업데이트되므로 계정·비밀번호·토큰을
#   코드 안에 두지 않는다. 값은 secrets.json 에서만 읽는다.
#   찾는 순서: ① exe(또는 total.py) 옆  ② exe 안에 넣어둔 것
#   → 비밀번호가 바뀌면 exe 옆 secrets.json 만 고치면 되고 재빌드가 필요 없다.
def _load_secrets() -> dict:
    for p in (BASE_DIR / "secrets.json", BUNDLE_DIR / "secrets.json"):
        try:
            if p.exists():
                return json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[설정] {p} 읽기 실패: {e}")
    print("[설정] secrets.json 을 찾지 못했습니다 — 로그인·알림이 동작하지 않습니다.")
    return {}


SECRETS: Dict = _load_secrets()


def app_version() -> str:
    """실행 중인 코드의 버전.

    찾는 순서:
      ① app/version.json   — exe(런처)가 깃허브에서 받아둔 코드      → "1.0.1"
      ② version.json       — app/ 안에서 바로 실행된 경우
      ③ repo/version.json  — 개발 폴더에서 소스를 직접 실행한 경우   → "1.0.1(개발)"
    아무것도 없으면 "개발".
    """
    def read(p: Path) -> str:
        try:
            if p.exists():
                return json.loads(p.read_text(encoding="utf-8")).get("version", "")
        except Exception:
            pass
        return ""

    for p in (BASE_DIR / "app" / "version.json", BASE_DIR / "version.json"):
        v = read(p)
        if v:
            return v
    # 개발 PC 에서 total.py 를 직접 돌릴 때: 마지막으로 배포한 버전을 보여준다
    v = read(BASE_DIR / "repo" / "version.json")
    return f"{v}(개발)" if v else "개발"


def account(key: str) -> tuple:
    """secrets.json 의 accounts[key] → (아이디, 비밀번호). 없으면 빈 문자열."""
    a = SECRETS.get("accounts", {}).get(key) or {}
    return a.get("id", ""), a.get("pw", "")


# 구글시트 (비워두면 로컬 SQLite 사용). 예: https://docs.google.com/spreadsheets/d/XXXX/edit
SHEET_URL = ""
SHEET_TAB = "상담목록"
# service_account.json: exe 옆에 있으면 그걸 먼저 쓴다(키 교체 시 재빌드 불필요)
SERVICE_ACCOUNT_FILE = (BASE_DIR / "service_account.json"
                        if (BASE_DIR / "service_account.json").exists()
                        else BUNDLE_DIR / "service_account.json")

# 채널별 대시보드용 구글시트 (탭 이름 = 채널별 SHEET_TAB)
GSHEET_URL = SECRETS.get("gsheet_url", "")

# 웹 대시보드(Apps Script 웹앱) — GUI '웹 대시보드' 버튼이 브라우저로 연다
WEBAPP_URL = SECRETS.get("webapp_url", "")

DB_PATH = BASE_DIR / "data" / "consultations.db"           # 로컬 백엔드용
CHROME_PROFILE_DIR = BASE_DIR / "chrome_profiles"          # 채널별 로그인 유지
HEADLESS = True                        # 수집 시 브라우저 숨김(로그인 때는 자동으로 보임)

COLLECT_INTERVAL_SEC = 180             # 수집기 순회 주기(초) · runner.py 와 별개
GUI_REFRESH_SEC = 30                    # GUI가 시트를 다시 읽어 화면 갱신하는 주기(초)

# ── 텔레그램 알림 (새 상담 / 수집 실패) ──────────────────────────
#   @BotFather 로 봇 생성 → 토큰, 봇과 대화 후 @userinfobot 으로 Chat ID 확인.
#   여러 명이 받으려면 그룹에 봇 초대 후 그룹 chat_id 사용.
#   토큰이 비어있으면 알림 기능 전체가 조용히 꺼진다.
TELEGRAM_TOKEN = SECRETS.get("telegram_token", "")
TELEGRAM_CHAT_ID = SECRETS.get("telegram_chat_id", "")   # 그룹 'CS알림'
TELEGRAM_FAIL_RENOTIFY_MIN = 60        # 같은 채널 수집실패 재알림 최소 간격(분)

FONT = ("맑은 고딕", 10)
FONT_BOLD = ("맑은 고딕", 10, "bold")
FONT_TITLE = ("맑은 고딕", 16, "bold")

ENABLED: Dict[str, bool] = {
    "babitalk": True,
    "gangnamunni": True,
    "naver_map": True,
    "yeosin_ticket": True,
    "online_consult": True,
    "online_booking": True,
    "kakaotalk": True,
    # 퍼플영: 이 PC 의 secrets.json 에 계정과 인증번호 조회 키가 있을 때만 켠다.
    # (없는 PC 에서 매 사이클 '로그인 실패'·텔레그램 실패 알림이 나가지 않게)
    "purpleyoung": bool(account("purpleyoung")[0] and SECRETS.get("relay_key")),
}


# ══════════════════════════════════════════════════════════════
# [모델]  공통 상담 데이터 (채널마다 형식이 달라도 이걸로 통일)
# ══════════════════════════════════════════════════════════════
@dataclass
class Consultation:
    id: str                       # 전역 고유 ID  (예: "babitalk:12345")
    channel_key: str
    external_id: str
    customer_name: str
    contact: str = ""
    treatment: str = ""
    message: str = ""
    received_at: datetime = field(default_factory=datetime.now)
    status: str = "신규"
    confirmed: bool = False
    raw: dict = field(default_factory=dict)


# ══════════════════════════════════════════════════════════════
# [셀레니움]  채널별 프로필을 유지하는 드라이버
# ══════════════════════════════════════════════════════════════
# 상주 브라우저 원격 디버깅 포트: 다른 Chrome(다른 계정)과 안 겹치게 '전용 비표준 포트' 사용.
# 흔한 9222 를 쓰면 CS PC의 개인 Chrome(다른 네이버 계정)에 잘못 붙을 수 있어 피함.
# 콘솔이 못 찍는 글자 하나 때문에 수집이 틀어지지 않게 한다.
# 윈도우 기본 콘솔은 cp949 라 '—'(em dash)·이모지에서 UnicodeEncodeError 가 난다.
# 그 print 가 로그인 흐름 안에 있으면 예외가 위로 올라가 '진짜 실패 사유'를
# 인코딩 오류 문구로 덮어버린다(실측: 로그인 실패 사유가 통째로 사라졌다).
#   · encoding 은 건드리지 않는다 — utf-8 로 바꾸면 cp949 콘솔에서 한글이 깨진다.
#   · errors 만 'replace' 로 → 못 찍는 글자만 '?' 가 되고 한글은 그대로 나온다.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass

CHROME_DEBUG_PORT = 9764
COLLECTOR_LOCK_PORT = 9765      # 수집기 단일 실행 보장용(실제 통신은 안 함)


def acquire_collector_lock():
    """수집기 중복 실행 차단.
    성공하면 점유 소켓을 반환(프로세스가 살아있는 동안 들고 있어야 함),
    이미 다른 수집기가 돌고 있으면 None.
    ※ 락파일과 달리 강제 종료돼도 OS 가 포트를 회수하므로 찌꺼기가 남지 않는다."""
    s = socket.socket()
    try:                        # 윈도우: 남이 같은 포트를 가로채지 못하게
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    except (AttributeError, OSError):
        pass
    try:
        s.bind(("127.0.0.1", COLLECTOR_LOCK_PORT))
        s.listen(1)
        return s
    except OSError:             # 이미 점유됨 = 다른 수집기 실행 중
        s.close()
        return None


def collector_lock_held() -> bool:
    """다른 수집기가 이미 실행 중인지(UI 사전 확인용)."""
    s = acquire_collector_lock()
    if s is None:
        return True
    s.close()
    return False


# ── 잠금을 쥔 프로세스 찾기 ────────────────────────────────────
# '이미 실행 중'만 알려주면 작업 관리자에서 뭘 찾아야 할지 알 수 없다.
# 윈도우 기본 명령(netstat·tasklist·taskkill)만 써서 추가 의존성 없이
# '누가' 잡고 있는지 이름·PID 로 짚어주고, 원하면 그 자리에서 종료한다.
def _run_hidden(cmd: list, timeout: int = 10) -> str:
    """콘솔창 안 띄우고 외부 명령 실행 → stdout. 실패하면 빈 문자열."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           errors="replace", timeout=timeout,
                           creationflags=0x08000000)     # CREATE_NO_WINDOW
        return r.stdout or ""
    except Exception:
        return ""


def port_holder_pid(port: int) -> Optional[int]:
    """해당 TCP 포트를 듣고 있는 프로세스의 PID. 못 찾으면 None.
    netstat 한 줄 예시(상태 표기는 한글 윈도우에서도 영문):
        TCP    127.0.0.1:9765     0.0.0.0:0     LISTENING     12784
    """
    listen = other = None
    for line in _run_hidden(["netstat", "-ano", "-p", "TCP"]).splitlines():
        parts = line.split()
        # parts[1]=로컬주소 로만 비교한다(상대주소가 같은 포트인 연결은 무관)
        if len(parts) < 5 or not parts[1].endswith(f":{port}"):
            continue
        try:
            pid = int(parts[-1])
        except ValueError:
            continue
        if parts[-2].upper() == "LISTENING":
            return pid
        other = other or pid            # 상태 표기가 다른 환경 대비 폴백
    return listen or other


def process_name(pid: int) -> str:
    """PID → 실행 파일 이름('CSdashboard.exe'). 못 찾으면 빈 문자열."""
    out = _run_hidden(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"])
    m = re.match(r'"([^"]+)"', out.strip())
    return m.group(1) if m else ""


def collector_lock_holder() -> Optional[tuple]:
    """수집기 잠금 포트를 쥔 프로세스 (PID, 이름). 못 찾으면 None."""
    pid = port_holder_pid(COLLECTOR_LOCK_PORT)
    if pid is None:
        return None
    return pid, (process_name(pid) or "이름 확인 불가")


def kill_pid(pid: int) -> bool:
    """PID 강제 종료 후 잠금이 실제로 풀렸는지까지 확인.
    ※ /T(자식 트리)는 쓰지 않는다 — 수집기가 띄운 '로그인된 상주 크롬'까지
      같이 죽어서 다음 실행 때 전 채널 재로그인(캡챠 위험)이 걸린다."""
    _run_hidden(["taskkill", "/PID", str(pid), "/F"], timeout=15)
    for _ in range(20):                 # 포트가 OS 로 회수될 때까지 최대 5초
        if not collector_lock_held():
            return True
        time.sleep(0.25)
    return not collector_lock_held()


def app_exe_name() -> str:
    """지금 실행 중인 파일 이름(exe 면 'CSdashboard.exe', 소스 실행이면 'python.exe').
    안내 문구에 옛 exe 이름을 박아두면 작업 관리자에서 못 찾는다."""
    try:
        return Path(sys.executable).name
    except Exception:
        return "CSdashboard.exe"


def _build_chrome(opts):
    """크롬 드라이버 인스턴스 생성.

    드라이버 확보 순서:
      1) Selenium Manager(셀레니움 4.6+ 내장) — service 없이 Chrome() 호출하면
         설치된 크롬 버전에 맞는 드라이버를 ~/.cache/selenium 에 '버전별'로 캐시.
         이미 있으면 재다운로드/덮어쓰기를 안 하므로 '실행 중 exe 덮어쓰기 →
         WinError 5(액세스 거부)' 문제가 원천적으로 안 생긴다.
      2) 실패 시 webdriver_manager 폴백. 폴백 중 PermissionError(캐시 파일 잠김)면
         잠긴 .wdm 캐시를 지우고 1회 재시도한다.

    ⚠️ unhandledPromptBehavior='ignore' 를 반드시 준다(실측으로 확인한 문제).
       기본값은 'dismiss and notify' — alert 이 떠 있는 동안 들어온 첫 명령을
       크롬드라이버가 '알림창을 취소로 닫고' 예외로 되돌린다. 그래서
         · 우리가 '확인'을 누른 게 아니라 브라우저가 멋대로 '취소'를 누른 셈이 되고
         · 그 알림창 문구도 사라져(_pop_alert 로 확인해도 흔적이 없다)
           '로그인 폼을 찾지 못했습니다' 같은 엉뚱한 사유만 남는다.
       'ignore' 면 알림창이 그대로 살아있어 우리가 문구를 읽고 '확인'을 누른다.
    """
    from selenium import webdriver

    opts.set_capability("unhandledPromptBehavior", "ignore")

    try:                                   # 1) Selenium Manager (권장)
        return webdriver.Chrome(options=opts)
    except Exception as e:
        print(f"[driver] Selenium Manager 실패({type(e).__name__}) → webdriver_manager 폴백")

    from selenium.webdriver.chrome.service import Service
    from webdriver_manager.chrome import ChromeDriverManager
    try:                                   # 2) webdriver_manager
        return webdriver.Chrome(
            service=Service(ChromeDriverManager().install()), options=opts)
    except PermissionError:
        # 잠긴/손상된 .wdm 캐시 제거 후 1회 재시도(재다운로드).
        wdm = Path.home() / ".wdm"
        print(f"[driver] 캐시 잠김 → {wdm} 삭제 후 재시도")
        shutil.rmtree(wdm, ignore_errors=True)
        return webdriver.Chrome(
            service=Service(ChromeDriverManager().install()), options=opts)


def make_driver(channel_key: str, headless: bool = True,
                debugger_address: Optional[str] = None):
    """크롬 드라이버 생성. debugger_address 가 있으면 '이미 떠 있는 브라우저'에 연결."""
    from selenium import webdriver

    opts = webdriver.ChromeOptions()
    if debugger_address:            # 상주 브라우저에 연결(새 창 안 띄움)
        opts.add_experimental_option("debuggerAddress", debugger_address)
        return _build_chrome(opts)

    profile = CHROME_PROFILE_DIR / channel_key
    profile.mkdir(parents=True, exist_ok=True)
    opts.add_argument(f"--user-data-dir={profile}")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    if headless:
        opts.add_argument("--headless=new")
        opts.add_argument("--window-size=1920,1080")
    else:
        opts.add_argument("--start-maximized")
    return _build_chrome(opts)


def _port_open(host: str, port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _chrome_exe() -> Optional[str]:
    cands = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
             r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]
    local = os.environ.get("LOCALAPPDATA")      # 사용자 단위 설치(다른 PC에서 흔함)
    if local:
        cands.append(str(Path(local) / r"Google\Chrome\Application\chrome.exe"))
    for p in cands:
        if Path(p).exists():
            return p
    return shutil.which("chrome") or shutil.which("chrome.exe")


def ensure_persistent_chrome(port: int = CHROME_DEBUG_PORT,
                             headless: bool = False) -> bool:
    """
    원격 디버깅 크롬이 안 떠 있으면 main 프로필로 '한 번' 띄운다(detached).
    이미 떠 있으면 그대로 재사용. 성공 시 True.
    → 이후 모든 실행(runner once/연속)이 이 브라우저에 연결됨.
    """
    if _port_open("127.0.0.1", port):
        return True
    exe = _chrome_exe()
    if not exe:
        print("[hub] Chrome 실행파일을 못 찾음 → 일반 방식으로 실행")
        return False
    profile = CHROME_PROFILE_DIR / "main"
    profile.mkdir(parents=True, exist_ok=True)
    # ※ --disable-blink-features=AutomationControlled 는 상단 '지원되지 않는 플래그'
    #   경고바를 띄우므로 넣지 않음. navigator.webdriver 숨김은 start()의 CDP로 처리.
    args = [exe, f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check",
            "--disable-session-crashed-bubble", "--hide-crash-restore-bubble"]
    if headless:
        args += ["--headless=new", "--window-size=1920,1080"]
    else:
        args.append("--start-maximized")
    # DETACHED_PROCESS(0x8): 파이썬이 꺼져도 브라우저는 살아있게
    subprocess.Popen(args, creationflags=0x00000008,
                     close_fds=True)
    for _ in range(40):             # 포트 열릴 때까지 대기(최대 ~20초)
        if _port_open("127.0.0.1", port):
            print(f"[hub] 상주 브라우저 최초 실행(포트 {port})")
            return True
        time.sleep(0.5)
    print("[hub] 상주 브라우저 기동 대기 시간초과 → 일반 방식으로 실행")
    return False


def _cell_lines(el) -> List[str]:
    """셀 텍스트를 공백 제거된 줄 리스트로."""
    return [ln.strip() for ln in el.text.split("\n") if ln.strip()]


def _cell_lines_dom(driver, el) -> List[str]:
    """_cell_lines 의 '레이아웃 없이도 되는' 버전 — 줄 나눔을 지켜서 읽는다.

    왜 필요한가(실측): 셀레니움 .text 는 렌더링 결과(innerText)라, 탭이 뒤로
    가 있거나 레이아웃이 아직 안 잡히면 빈 문자열이 된다. 예전 코드는 그때
    textContent 로 폴백했는데 textContent 에는 줄 구분이 없어
    '대한민국' + '전미연' 이 '대한민국전미연' 으로 붙어버렸다
    (바비톡 고객정보 칸은 [국적, 이름] 두 줄을 전제로 첫 줄을 떼어낸다).
    → innerText 가 비면 텍스트 노드를 직접 훑어 '노드 하나 = 한 줄' 로 만든다."""
    try:
        txt = driver.execute_script("""
          var e = arguments[0], t = e.innerText;
          if (t && t.trim()) return t;
          var parts = [];
          (function walk(n) {
            for (var i = 0; i < n.childNodes.length; i++) {
              var c = n.childNodes[i];
              if (c.nodeType === 3) { var s = (c.textContent || '').trim();
                                      if (s) parts.push(s); }
              else if (c.nodeType === 1) walk(c);
            }
          })(e);
          return parts.join(String.fromCharCode(10));
        """, el)
    except Exception:
        txt = el.get_attribute("textContent") or ""
    return [ln.strip() for ln in (txt or "").split(chr(10)) if ln.strip()]


def _table_heads(driver, table_css: str) -> list:
    """표 머리글(th) 글자 목록 — 화면 구조 변경 감지용. 못 읽으면 빈 목록
    (빈 목록이면 check_page_changes 가 비교를 건너뛰지 않으니 호출부에서 그대로 둔다)."""
    try:
        return [t for t in (driver.execute_script(
            "var t=document.querySelector(arguments[0]);"
            "return t?[...t.querySelectorAll('th')].map(e=>e.innerText.trim()):[];",
            table_css) or []) if t]
    except Exception:
        return []


def _to_sheet_date(s: str):
    """다양한 날짜 포맷 → 시트가 날짜값으로 인식할 문자열.
    - 날짜+시각: 'YYYY-MM-DD HH:MM' 로 통일
    - ISO8601(+타임존): '2026-05-28T19:23:53+09:00' 도 처리
    - 날짜만: '2026-06-20' 은 그대로(날짜값 인식)
    못 맞추면 원문 유지."""
    s = (s or "").strip()
    # ⚠️ 2자리 연도('26-09-07 21:28')도 받는다 — 2026-09 바비톡 개편으로
    #    '신청일' 칸이 4자리에서 2자리 연도로 바뀌었다. %Y 를 먼저 시도하므로
    #    4자리와 섞여도 오해석되지 않는다('2026-…' 은 %y 로는 파싱되지 않는다).
    for fmt in ("%Y.%m.%d %H:%M", "%Y.%m.%d %H:%M:%S",    # 카카오 예약 '2026.11.12 16:08:53'
                "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S",
                "%y.%m.%d %H:%M", "%y-%m-%d %H:%M", "%y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d %H:%M")
        except (ValueError, TypeError):
            pass
    try:                                    # ISO8601(+09:00 등)
        return datetime.fromisoformat(s).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        pass
    m = re.match(                           # 한글 오전/오후: '2026. 7. 13 오후 6:38:17'
        r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\s*(오전|오후)\s*(\d{1,2}):(\d{2})", s)
    if m:
        y, mo, d, ap, h, mi = (int(m.group(1)), int(m.group(2)), int(m.group(3)),
                               m.group(4), int(m.group(5)), int(m.group(6)))
        if ap == "오후" and h != 12:
            h += 12
        elif ap == "오전" and h == 12:
            h = 0
        try:
            return datetime(y, mo, d, h, mi).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d", "%y-%m-%d"):    # 날짜만(2자리 연도 포함)
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            pass
    return s


# ══════════════════════════════════════════════════════════════
# [페이지 로드]  '앗, 이런!'(렌더러 크래시·메모리 부족) 자동 재접속
# ══════════════════════════════════════════════════════════════
# 실측(2026-09 네이버지도): 상주 브라우저의 탭 하나가 Out of Memory 로 죽으면
# 크롬이 그 자리에 오류 화면('앗, 이런! / 오류 코드: Out of Memory')을 그려둔다.
# driver.get() 은 그 화면을 '정상 로드'로 돌려주기 때문에 수집기는 계속 빈 화면을
# 긁다가 매 사이클 '시간 초과' 로 끝났고, 사람이 [새로고침] 을 눌러줄 때까지
# 영영 그 상태로 멈춰 있었다. → 오류 화면을 알아보고 스스로 다시 접속한다.

# 오류 화면에만 있는 표식(정상 사이트의 요소와 겹치지 않는 것만 쓴다)
_ERROR_PAGE_JS = r"""
var box = document.querySelector('#main-frame-error, #sad-tab, .neterror');
if (!box && location.protocol !== 'chrome-error:') return '';
var code = document.querySelector('.error-code, #error-code');
var t = (code && code.innerText) || (box && box.innerText) || document.title || '';
return String(t).replace(/\s+/g, ' ').trim().slice(0, 80) || '페이지 표시 실패';
"""

# 새로고침으로는 절대 안 풀리는 실패(탭이 없어졌거나 브라우저가 끊김)
_FATAL_NAV_HINTS = ("no such window", "target window already closed",
                    "web view not found", "invalid session id",
                    "session deleted", "not reachable", "disconnected")


def page_load_error(driver) -> str:
    """지금 탭이 크롬 오류/크래시 화면이면 짧은 사유, 정상이면 ""."""
    from selenium.common.exceptions import UnexpectedAlertPresentException
    try:
        return (driver.execute_script(_ERROR_PAGE_JS) or "").strip()
    except UnexpectedAlertPresentException:
        return ""                       # 알림창은 오류 화면이 아니다(호출부가 처리)
    except Exception as e:
        # 스크립트조차 안 돌아간다 = 렌더러가 죽어 있다(탭 크래시)
        low = f"{type(e).__name__} {e}".lower()
        if any(k in low for k in _FATAL_NAV_HINTS):
            raise
        return f"탭 응답 없음({type(e).__name__})"


def load_page(driver, url: str, tries: int = 3, label: str = "",
              on_retry=None) -> None:
    """url 로 이동한다. 크롬이 오류 화면('앗, 이런!' 등)을 띄우거나 로드가
    시간 초과되면 잠깐 쉬었다 스스로 다시 접속한다(사람이 누르던 [새로고침]).

    on_retry(i) 를 주면 매 재시도 직전에 부른다 — 허브는 여기서 마지막 한 번을
    '탭을 새로 열어' 시도한다(같은 탭·같은 렌더러로는 안 풀리는 경우 대비).
    끝내 못 열면 RuntimeError 를 올려 '페이지 오류'로 화면에 표시한다."""
    from selenium.common.exceptions import UnexpectedAlertPresentException

    tries = max(1, int(tries))
    who = f"[{label}] " if label else ""
    why = ""
    for i in range(1, tries + 1):
        try:
            driver.get(url)
            why = page_load_error(driver)
        except UnexpectedAlertPresentException:
            raise                       # 알림창 처리는 호출부(_accept_alert 등) 담당
        except Exception as e:
            low = f"{type(e).__name__} {e}".lower()
            if any(k in low for k in _FATAL_NAV_HINTS):
                raise                   # 새로고침으로 안 풀린다 → 그대로 올린다
            why = f"이동 실패({type(e).__name__})"
            try:                        # 반쯤 걸린 로드는 멈춰둔다(다음 명령 방해)
                driver.execute_script("window.stop()")
            except Exception:
                pass
        if not why:
            return
        print(f"{who}페이지를 표시하지 못했습니다({why}) — 재접속 {i}/{tries}")
        if i == tries:
            break
        time.sleep(min(2.0 * i, 5.0))   # 크래시 직후 바로 치면 또 죽는다
        if on_retry:
            try:
                on_retry(i)
            except Exception:
                pass
    raise RuntimeError(f"페이지를 표시하지 못했습니다 — {why} (재접속 {tries}회 실패)")


# ══════════════════════════════════════════════════════════════
# [브라우저 허브]  단일 브라우저 + 채널별 탭 상주 (세션 유지)
# ══════════════════════════════════════════════════════════════
class BrowserHub:
    """
    브라우저 1개를 계속 띄워두고 채널마다 탭 1개를 상주시킨다.
    수집 때마다 해당 탭을 완전 재로드(get) → 로그인 튕기면 재로그인 → 스크랩.

    안전장치:
      1) 프로필 1개(main) 공유 — 도메인이 달라 쿠키 안 섞임
      2) self.lock 으로 드라이버 접근 직렬화(브라우저 1개)
      3) 탭이 닫혀도(NoSuchWindowException) 자동 재생성
      4) set_page_load_timeout 으로 한 탭 hang 방지
      5) maybe_recycle 로 장시간 구동 시 브라우저 재시작(메모리 정리)
      6) collect 실패는 예외로 올려 호출부가 시트를 건드리지 않게 함
      7) 로그인 실패(캡챠 등) 시 그 채널을 LOGIN_BACKOFF_SEC 동안 '재로그인 시도'만 건너뜀
         → 반복 자동 로그인(계정 플래그 위험) 방지. 단, 매 사이클 로그인 상태는 확인해
           그 사이 수동 로그인이 됐으면 백오프를 즉시 풀고 수집(화면 바로 반영)한다.
      8) persistent=True(기본): 원격 디버깅 브라우저를 '최초 1회'만 띄우고
         이후 실행은 그 브라우저에 연결(재사용). 앱을 껐다 켜도 로그인 유지.
      9) 크롬 오류 화면('앗, 이런!'·렌더러 크래시)이면 스스로 다시 접속하고,
         마지막 한 번은 탭을 새로 열어서 시도(_goto → load_page)
     10) 탭 하나를 TAB_RECYCLE_AFTER_SEC 이상 쓰면 수집 전에 새 탭으로 교체
         (_recycle_tab) — 상주 브라우저는 통째로 재시작하지 못하므로 이게 유일한
         메모리 정리다. 이걸 안 해서 실제로 탭이 Out of Memory 로 죽었다.
    """
    PAGE_LOAD_TIMEOUT = 45
    # 크롬 오류 화면('앗, 이런!')·로드 실패 때 한 채널에서 다시 접속해 볼 횟수.
    # 마지막 한 번은 탭을 새로 열어서 한다(_goto).
    PAGE_RETRY = 3
    # 탭 하나를 최대 몇 초까지 쓰고 새 탭으로 갈아끼울지(메모리 정리).
    # 0 이면 끄기. 상주 브라우저는 며칠씩 떠 있으므로 이게 사실상 유일한 정리다.
    TAB_RECYCLE_AFTER_SEC = 90 * 60
    RECYCLE_AFTER_SEC = 6 * 3600
    LOGIN_BACKOFF_SEC = 10 * 60         # 로그인 실패 후 재시도 안 하는 시간(10분)
                                        # ※ 채널이 같은 이름의 값을 들고 있으면 그쪽 우선
                                        #   (바비톡처럼 '몇 분 뒤 재시도'가 정답인 사이트)
    # 한 사이클 안에서 '새로고침 → 로그인 → 정말 됐는지 확인' 을 몇 번까지 돌지.
    # 2 = 로그인해서 목록을 열었는데 여전히 미로그인이면 한 번 더 해본다.
    # ※ '제출했다가 거부당한' 실패는 이 횟수와 무관하게 즉시 중단한다(계정 잠김 방지).
    LOGIN_TRY_PER_CYCLE = 2

    def _backoff_sec(self, ch: "BaseChannel") -> float:
        """이 채널의 로그인 실패 대기시간. 채널이 정해두지 않았으면 공통값(10분).

        단, '로그인 버튼을 누르지도 못한' 실패(폼이 아직 안 그려짐, 화면 못 읽음 등)는
        사이트에 실패 기록이 남지 않는다 → 계정 잠김과 무관하므로 길게 쉴 이유가 없다.
        이때는 짧게(기본 30초) 쉬고 바로 다시 시도한다.
        (실측: 폼 못 찾음 하나로 5분 30초씩 세 번을 쉬어 복구에 18분이 걸렸다.)

        '제출은 했지만 거부 근거가 하나도 없는' 실패(login_stuck)도 마찬가지다.
        거부 alert 도 오류 문구도 없었다는 건 아이디/비번을 거절당한 게 아니라는
        뜻이고 → 사이트의 연속 실패 카운터와 무관하다. 이런 실패는 간헐적이라
        (바비톡: 몇 번 다시 하면 붙는다) 다시 해보는 것이 곧 복구다. 채널이
        LOGIN_BACKOFF_STUCK_SEC 를 켜 뒀을 때만 그만큼만 쉰다."""
        long_sec = float(getattr(ch, "LOGIN_BACKOFF_SEC", 0) or self.LOGIN_BACKOFF_SEC)
        if not getattr(ch, "login_attempted", True):
            short = float(getattr(ch, "LOGIN_BACKOFF_SHORT_SEC", 0) or 30)
            return min(short, long_sec)
        stuck = float(getattr(ch, "LOGIN_BACKOFF_STUCK_SEC", 0) or 0)
        if stuck and getattr(ch, "login_stuck", False):
            return min(stuck, long_sec)
        return long_sec

    def __init__(self, headless: bool = False, persistent: bool = True):
        self.headless = headless
        self.persistent = persistent    # True=상주 브라우저에 연결(최초 1회만 실행)
        self.attached = False           # 상주 브라우저에 붙었는지(=quit 시 닫지 않음)
        self.driver = None
        self.tabs: Dict[str, str] = {}      # channel_key -> window handle
        self._tab_born: Dict[str, float] = {}  # channel_key -> 탭을 연 시각(monotonic)
        self.lock = threading.Lock()
        self._started = 0.0
        self._backoff: Dict[str, float] = {}   # channel_key -> 이 시각까지 건너뜀(monotonic)

    def start(self) -> "BrowserHub":
        self.attached = False
        if self.persistent and ensure_persistent_chrome(CHROME_DEBUG_PORT, self.headless):
            self.driver = make_driver(
                "main", debugger_address=f"127.0.0.1:{CHROME_DEBUG_PORT}")
            self.attached = True
            self._prune_tabs()          # 이전 실행 잔여 탭 정리(중복 누적 방지)
        else:
            self.driver = make_driver("main", headless=self.headless)
        try:
            self.driver.set_page_load_timeout(self.PAGE_LOAD_TIMEOUT)
        except Exception:
            pass
        # 봇 탐지 완화(네이버 등): navigator.webdriver 숨김
        try:
            self.driver.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": "Object.defineProperty(navigator,'webdriver',"
                           "{get:()=>undefined})"})
        except Exception:
            pass
        self.tabs.clear()
        self._tab_born.clear()
        self._started = time.monotonic()
        return self

    def _prune_tabs(self) -> None:
        """상주 브라우저의 이전 실행 잔여 탭을 정리(1개만 남김) → 탭 중복 누적 방지."""
        try:
            handles = self.driver.window_handles
            if len(handles) <= 1:
                return
            for h in handles[1:]:
                try:
                    self.driver.switch_to.window(h)
                    self.driver.close()
                except Exception:
                    pass
            self.driver.switch_to.window(self.driver.window_handles[0])
        except Exception:
            pass

    def _accept_alert(self, wait: float = 0.0) -> None:
        """열린 JS alert(로그인 후 이용/세션 만료 등)을 닫음.
        wait>0 이면 그 시간만큼 '늦게 뜨는 alert'도 폴링해서 닫는다.
        (닫지 않으면 이후 모든 명령이 차단돼 다음 채널까지 실패함)"""
        from selenium.common.exceptions import NoAlertPresentException
        end = time.monotonic() + wait
        while True:
            try:
                self.driver.switch_to.alert.accept()   # 있으면 닫고 계속(연속 alert 대비)
                time.sleep(0.2)
            except NoAlertPresentException:
                if time.monotonic() >= end:
                    return
                time.sleep(0.2)
            except Exception:
                return

    def _sweep_alerts(self) -> None:
        """모든 탭을 돌며 열린 alert 을 '확인'으로 닫고 원래 탭으로 돌아온다.
        드라이버가 unhandledPromptBehavior='ignore' 라 알림창은 우리가 닫아야만
        사라진다 → 다른 탭에 알림창이 남아 그 탭 전환/조작이 계속 막히는 것을 막는다."""
        try:
            cur, handles = self.driver.current_window_handle, self.driver.window_handles
        except Exception:
            return
        for h in handles:
            try:
                self.driver.switch_to.window(h)
                self._accept_alert()
            except Exception:
                continue
        try:
            self.driver.switch_to.window(cur)
        except Exception:
            pass

    def _retry_on_alert(self, fn):
        """alert 때문에 막힌 호출은 alert 을 닫고 한 번 더 시도한다.
        세션 만료 안내는 페이지 로드가 끝난 '뒤에' 뜨기도 해서, 아무리 잘 닫아도
        is_logged_in()/login() 도중에 새로 뜰 수 있다. 그때 채널을 통째로
        실패시키지 않고 알림만 치우고 그대로 진행한다."""
        from selenium.common.exceptions import UnexpectedAlertPresentException
        try:
            return fn()
        except UnexpectedAlertPresentException:
            self._accept_alert(1.0)
            try:
                return fn()
            except UnexpectedAlertPresentException:
                self._sweep_alerts()        # 다른 탭에 남은 알림창까지 치우고 마지막 시도
                return fn()

    def _focus_tab(self, ch: "BaseChannel") -> bool:
        """이 채널 탭으로 포커스를 되돌린다(다른 탭을 만지다 튄 경우 대비).

        _sweep_alerts() 는 알림창을 치우려고 모든 탭을 순회한다 — 그 사이 포커스가
        네이버지도 탭 등으로 옮겨간 채 돌아오지 못하면, 이후 명령이 엉뚱한 탭에
        나가 '로그인이 안 됐는데 다음 탭으로 넘어간' 것처럼 보인다."""
        h = self.tabs.get(ch.key)
        try:
            if h and h in self.driver.window_handles:
                if self.driver.current_window_handle != h:
                    self.driver.switch_to.window(h)
                self._unhide_tab()
                return True
        except Exception:
            pass
        return False

    def _try_login(self, ch: "BaseChannel") -> bool:
        """로그인 1회 시도. '알림창에 막혔다고 login() 을 통째로 다시 돌리지' 않는다.

        예전엔 _retry_on_alert(ch.login) 으로 감쌌다. 그러면 로그인 도중 알림창이
        하나 뜨는 것만으로
          (1) 이미 눌린 '로그인'을 처음부터 다시 눌러 — 바비톡은 한 사이클 1회만
              누르도록 맞춰뒀는데도 최대 3회가 나갔다(5회면 5분 차단 → 자초),
          (2) 마지막 폴백인 _sweep_alerts() 가 모든 탭을 돌며 포커스를 네이버지도
              탭까지 옮겨, 정작 바비톡 로그인이 끝나기도 전에 화면이 넘어갔다.
        → 알림창에 막히면 그 탭에서 알림만 치우고, '클릭이 이미 통했는지'를
          먼저 확인한다. 제출 전이었을 때만 한 번 더 시도한다."""
        from selenium.common.exceptions import UnexpectedAlertPresentException
        try:
            return ch.login(self.driver)
        except UnexpectedAlertPresentException:
            self._accept_alert(1.0)
            self._focus_tab(ch)             # 알림 처리로 포커스가 튀었으면 되돌린다
            try:
                if ch.is_logged_in(self.driver):
                    ch.login_error = ""
                    print(f"[{ch.name}] 알림창 처리 중 로그인 완료 확인 — 그대로 진행")
                    return True
            except Exception:
                pass
            if getattr(ch, "login_attempted", True):
                # 이미 제출까지 갔다 → 다시 누르지 않는다(연속 실패 → 계정 잠김)
                ch.login_error = (ch.login_error
                                  or "로그인 제출 뒤 알림창으로 확인이 끊겼습니다")
                return False
            return ch.login(self.driver)    # 제출 전이었으면 한 번만 다시

    def _unhide_tab(self) -> None:
        """지금 탭이 '화면에 보이는 탭'인 것처럼 동작하게 한다.

        왜 필요한가(실측 — 바비톡 2026-09):
          러너는 브라우저를 뒤에 띄워두고 채널마다 탭 하나씩을 돌려 쓴다.
          그래서 대부분의 탭은 document.visibilityState 가 'hidden' 이고,
          크롬은 숨은 탭의 CSS 애니메이션을 아예 돌리지 않는다.
          바비톡 로그인 폼은 .form-group 이 opacity:0 에서 시작해
          opacityUp(0.5s) 으로 떠오르는데, 이게 멈춘 채 남아 아이디·비번·
          '로그인' 버튼이 전부 opacity:0 → is_displayed() 가 False →
          버튼을 정상적으로 못 눌러 form.requestSubmit() 폴백으로 빠지고,
          그건 React 핸들러를 거치지 않아 로그인 요청이 아예 나가지 않는다.
          그 결과가 '로그인 화면을 넘어가지 못했습니다(클릭 후에도 잔류)' 였다.
          사람이 창을 앞으로 꺼내 손으로 하면 늘 되던 이유도 이것 — 창이
          보이는 순간 애니메이션이 끝나 폼이 정상으로 돌아온다.
        지원하지 않는 크롬/드라이버면 조용히 넘어간다(아래 _settle_animations
        가 같은 문제를 한 번 더 막는다)."""
        try:
            self.driver.execute_cdp_cmd("Emulation.setFocusEmulationEnabled",
                                        {"enabled": True})
        except Exception:
            pass

    def _ensure_tab(self, ch: "BaseChannel") -> None:
        """채널 탭으로 전환. 없거나 닫혔으면 빈 창 재활용 또는 새 탭 생성."""
        h = self.tabs.get(ch.key)
        if h and h in self.driver.window_handles:
            self.driver.switch_to.window(h)
            self._tab_born.setdefault(ch.key, time.monotonic())
            self._unhide_tab()
            return
        used = set(self.tabs.values())
        free = [w for w in self.driver.window_handles if w not in used]
        if free:                                   # 최초 빈 창 등 재활용
            self.driver.switch_to.window(free[0])
        else:
            self.driver.switch_to.new_window("tab")
        self.tabs[ch.key] = self.driver.current_window_handle
        self._tab_born[ch.key] = time.monotonic()  # 탭 나이 초기화(메모리 정리 기준)
        self._unhide_tab()

    def _recreate_tab(self, ch: "BaseChannel") -> None:
        """채널 탭을 닫고 새 탭을 연다 — 새로고침으로 안 풀리는 상태 초기화용.

        driver.get() 새로고침은 같은 탭·같은 렌더러를 그대로 재사용한다. 그래서
        SPA 가 반쯤 죽었거나(이벤트 핸들러가 안 붙어 '로그인' 버튼이 영영 반응
        없음) 렌더러가 멈춘 경우엔 몇 번을 새로고침해도 같은 화면만 나온다.
        탭을 통째로 버리면 그 컨텍스트가 사라져 깨끗한 상태에서 다시 시작한다."""
        h = self.tabs.pop(ch.key, None)
        self._tab_born.pop(ch.key, None)
        try:
            if h and h in self.driver.window_handles:
                # 마지막 남은 탭을 닫으면 브라우저가 통째로 죽는다 → 새 탭 먼저
                if len(self.driver.window_handles) == 1:
                    self.driver.switch_to.new_window("tab")
                self.driver.switch_to.window(h)
                self.driver.close()
                rest = self.driver.window_handles
                if rest:
                    self.driver.switch_to.window(rest[0])   # 닫힌 창에서 빠져나온다
        except Exception:
            pass                                # 못 닫아도 아래에서 새 탭을 잡는다
        self._ensure_tab(ch)

    def _clear_site_data(self, ch: "BaseChannel") -> bool:
        """이 채널 사이트의 세션 흔적(쿠키·localStorage 등)만 지운다.

        새 탭을 열어도 프로필(쿠키·웹스토리지)은 그대로라 '만료된 세션'이
        그대로 따라온다. 바비톡은 이 상태에서 로그인 화면이 계속 잔류했다
        (남아 있는 토큰으로 SPA 가 배경 요청을 계속 쏘고, 그때마다 뜨는
         '로그인 기한이 만료되었습니다' 알림이 클릭을 먹는다).
        → 사람이 하듯 아예 로그아웃 상태에서 처음부터 로그인하게 만든다.

        ⚠️ 반드시 '도메인 한정' 수단만 쓴다. 브라우저 전체를 비우는
           Network.clearBrowserCookies 를 쓰면 같은 브라우저를 공유하는
           다른 채널(강남언니·네이버·카카오…)까지 통째로 로그아웃된다.
           · CDP Storage.clearDataForOrigin : 넘긴 origin 한 곳만
           · driver.delete_all_cookies()    : W3C 규격상 '현재 문서 도메인'만"""
        ok = False
        for origin in ch.session_origins():
            try:
                self.driver.execute_cdp_cmd("Storage.clearDataForOrigin", {
                    "origin": origin,
                    "storageTypes": ("cookies,local_storage,session_storage,"
                                     "indexeddb,websql,cache_storage,"
                                     "service_workers")})
                ok = True
            except Exception as e:
                print(f"[{ch.name}] 세션 삭제 실패({origin}) — {type(e).__name__}")
        for step in (lambda: self.driver.delete_all_cookies(),
                     lambda: self.driver.execute_script(
                         "try{localStorage.clear()}catch(e){}"
                         "try{sessionStorage.clear()}catch(e){}")):
            try:                            # 현재 탭이 그 사이트에 있을 때만 먹는다
                step()
            except Exception:
                pass                        # about:blank·알림창 등 — 위 CDP 로 충분
        if ok:
            print(f"[{ch.name}] 사이트 세션 삭제 완료 — 처음 로그인처럼 진행")
        return ok

    def _fresh_session_login(self, ch: "BaseChannel") -> bool:
        """마지막 수단 — 세션을 지우고 새 탭에서 '처음 로그인'처럼 한 번만.

        목록 페이지를 먼저 열지 않는 것이 핵심이다. 로그아웃 상태로 목록을
        열면 XHR 이 401/403 날 때마다 만료 알림이 쏟아지고, 그 알림이 곧이어
        누를 '로그인' 클릭을 먹어 다시 잔류로 끝난다. 곧장 로그인 페이지로
        간다(로그인 흐름이 알아서 LOGIN_URL 로 이동한다)."""
        self._clear_site_data(ch)           # 아직 이 사이트 탭에 있을 때 지운다
        self._recreate_tab(ch)
        return self._login_on_fresh_tab(ch)

    def _login_on_fresh_tab(self, ch: "BaseChannel") -> bool:
        """새 탭에서 '딱 한 라운드만' 로그인해 본다.

        새로고침 라운드(LOGIN_RESET_RETRY)는 방금 옛 탭에서 이미 다 써봤고
        효과가 없었다. 여기서 또 돌리면 한 사이클 제출 횟수만 늘어 사이트의
        '연속 실패 N회' 선에 가까워진다 → 새 탭에서는 한 번만 깔끔하게 시도한다."""
        old = getattr(ch, "LOGIN_RESET_RETRY", 0)
        try:
            ch.LOGIN_RESET_RETRY = 0
            return self._try_login(ch)
        finally:
            ch.LOGIN_RESET_RETRY = old

    def _recycle_tab(self, ch: "BaseChannel") -> None:
        """오래 쓴 탭은 수집 '전에' 미리 새 탭으로 갈아끼운다 — 메모리 정리.

        왜 필요한가(실측 2026-09 네이버지도):
          상주 브라우저는 며칠씩 떠 있고, 탭 7~8개가 2분마다 무거운 SPA 를 다시
          그린다. 크롬은 탭을 닫기 전까지 그 렌더러가 쥔 메모리를 돌려주지 않아
          결국 한 탭이 Out of Memory 로 죽었다('앗, 이런!' → 매 사이클 시간 초과).
          maybe_recycle() 은 상주 브라우저(attached)를 건너뛴다 — 우리 것이 아니라
          통째로 재시작하면 사람이 띄워둔 창까지 닫히기 때문. 그래서 브라우저는
          그대로 두고 '탭만' 조용히 바꾼다.
        로그인은 프로필 쿠키에 있으므로 새 탭에서도 그대로 유지된다. 어차피 매
        사이클 LIST_URL 을 새로 여니 사용자 눈에 보이는 차이도 없다."""
        ttl = float(getattr(self, "TAB_RECYCLE_AFTER_SEC", 0) or 0)
        if ttl <= 0:
            return
        born = self._tab_born.get(ch.key, 0.0)
        age = time.monotonic() - born if born else 0.0
        if not born or age < ttl:
            return
        print(f"[{ch.name}] 탭을 {int(age // 60)}분 사용 → 새 탭으로 교체(메모리 정리)")
        self._recreate_tab(ch)

    def _goto(self, ch: "BaseChannel", url: str) -> None:
        """채널 탭에서 url 로 이동 — 크롬 오류 화면이면 스스로 다시 접속한다.

        마지막 한 번은 탭을 새로 열어서 시도한다. 렌더러가 메모리 부족으로
        죽은 탭은 같은 탭에서 아무리 새로고침해도 또 죽는 일이 잦다(크래시한
        렌더러가 잡고 있던 메모리는 탭을 버려야 온전히 풀린다)."""
        def _before_retry(i: int) -> None:
            if i >= self.PAGE_RETRY - 1:           # 마지막 시도 = 새 탭에서
                print(f"[{ch.name}] 탭을 새로 열고 마지막으로 다시 접속")
                self._recreate_tab(ch)

        load_page(self.driver, url, tries=self.PAGE_RETRY,
                  label=ch.name, on_retry=_before_retry)

    def _open_list(self, ch: "BaseChannel") -> None:
        """목록 페이지를 완전 재로드하고, 늦게 뜨는 알림창/팝업까지 치운다."""
        self._goto(ch, ch.LIST_URL)                # 새로고침 대신 완전 재로드
        # 미로그인/세션만료 등 늦게 뜨는 alert까지 대기해서 닫음.
        # 채널이 더 긴 창을 요구하면(ALERT_SETTLE_SEC) 그만큼 기다린다.
        self._accept_alert(max(2.0, getattr(ch, "ALERT_SETTLE_SEC", 0.0)))
        ch.dismiss_popups(self.driver)

    def _login_fail(self, ch: "BaseChannel", why: str = "") -> RuntimeError:
        """로그인 실패 확정 — 백오프를 걸고 화면에 띄울 예외를 만든다."""
        wait_sec = self._backoff_sec(ch)
        self._backoff[ch.key] = time.monotonic() + wait_sec
        hint = f" | 수동 로그인: {ch.LOGIN_HELP}" if ch.LOGIN_HELP else ""
        why = why or getattr(ch, "login_error", "") or ""
        m, s = divmod(int(wait_sec), 60)
        when = (f"{m}분" + (f" {s}초" if s else "")) if m else f"{s}초"
        return RuntimeError(f"{ch.LOGIN_FAIL_PREFIX}자동 로그인 실패 — {when} 뒤 다시 시도"
                            + (f" ({why})" if why else "") + hint)

    def collect(self, ch: "BaseChannel") -> list:
        """탭 재로드 + 로그인 보장 + 스크랩. 실패 시 예외를 올린다(시트 보호).

        '로그아웃 상태면 → 새로고침 → 로그인 → 정말 됐는지 다시 확인' 을
        LOGIN_TRY_PER_CYCLE 번까지 한 사이클 안에서 돈다. 로그인했다고 넘어갔다가
        정작 목록이 안 열려 엉뚱한 스크랩 오류로 끝나는 일을 막는다.

        ⚠️ 단, '아이디/비번을 실제로 제출했는데 거부당한' 실패는 그 자리에서
           다시 시도하지 않는다(사이트의 연속 실패 카운터 → 계정 잠김).
           화면이 안 그려져 제출도 못 해본 실패만 곧장 새로고침해 다시 한다.

        백오프 중이어도 페이지를 열어 로그인 상태 '확인'은 한다:
          · 그 사이 수동 로그인이 됐으면 → 백오프 즉시 해제하고 수집(화면 바로 반영)
          · 아직 미로그인이면 → 재로그인은 '시도하지 않고' 남은 백오프만큼 건너뜀
            (반복 자동 로그인으로 계정이 플래그되는 것 방지)"""
        from selenium.common.exceptions import NoSuchWindowException

        ch.scrape_broke = False                    # 이번 사이클 판정(로그인 실패면 False 유지)
        with self.lock:
            self._accept_alert()                   # 이전 채널의 잔여 alert 정리(연쇄 차단 방지)
            try:
                # 탭 전환 자체가 알림창에 막힐 수 있다 → 치우고 재시도
                self._retry_on_alert(lambda: self._ensure_tab(ch))
            except NoSuchWindowException:
                self.tabs.pop(ch.key, None)
                self._ensure_tab(ch)

            self._recycle_tab(ch)                  # 오래된 탭이면 먼저 갈아끼운다
            self._open_list(ch)
            tries = 0                              # 실제로 login() 을 부른 횟수
            fresh_tab = False                      # '탭 새로 열고 재시도'를 이미 썼는지
            # 한 사이클에 login() 을 몇 번까지 부를지 — 채널이 정해두면 그쪽 우선.
            # (바비톡은 1: 연타가 곧 계정 차단이라 '한 사이클 한 번'이 원칙)
            max_try = int(getattr(ch, "LOGIN_TRY_PER_CYCLE", 0)
                          or self.LOGIN_TRY_PER_CYCLE)
            while not self._retry_on_alert(lambda: ch.is_logged_in(self.driver)):
                self._focus_tab(ch)                # 알림 순회로 튄 포커스 복구
                # 백오프 중이면 재로그인은 시도하지 않고 남은 시간만큼 건너뜀
                # (수동 로그인은 위 is_logged_in 통과로 이미 걸러졌으니 여기 안 옴)
                until = self._backoff.get(ch.key, 0.0)
                if until and time.monotonic() < until:
                    left = int(until - time.monotonic()) + 1
                    when = (f"약 {left // 60 + 1}분" if left >= 60 else f"{left}초")
                    raise RuntimeError(f"{ch.LOGIN_FAIL_PREFIX}로그인 실패 백오프 중"
                                       f" — {when} 후 재시도")
                if tries >= max_try:
                    # 로그인은 됐다는데 목록이 계속 미로그인 → 다음 사이클에 다시
                    raise self._login_fail(
                        ch, "로그인 후에도 목록이 미로그인 상태로 나옵니다")

                tries += 1
                print(f"[{ch.name}] 세션 만료 → 재로그인 ({tries}/{max_try})")
                try:
                    ok = self._try_login(ch)
                except Exception as e:
                    ok = False                     # 로그인 중 예외도 실패로 처리
                    ch.login_error = ch.login_error or classify_error(e).detail
                self._focus_tab(ch)                # 무슨 일이 있었든 이 채널 탭으로
                if ok:
                    self._open_list(ch)            # 목록을 다시 열고 위에서 재확인
                    continue
                # 제출까지 갔다가 거부당했으면(비번 오류·캡챠 등) 여기서 멈춘다.
                # 제출도 못 해본 실패(폼이 안 그려짐 등)만 새로고침하고 곧장 다시.
                if tries >= max_try or getattr(ch, "login_attempted", True):
                    # 마지막 수단 — 거부 근거가 하나도 없이 로그인 화면만 그대로였다면
                    # (login_stuck) 아이디/비번 문제가 아니라 탭/렌더러가 맛이 간 쪽이다.
                    # 새로고침은 채널이 이미 다 해봤으니, 탭을 통째로 버리고 새 탭에서
                    # 한 번만 더 해본다. 그래도 안 되면 그때 백오프.
                    # ⚠️ 거부(비번 오류·차단 alert)일 때는 login_stuck 이 False 라
                    #    이 길로 오지 않는다 → 연속 실패로 계정이 잠기는 일은 없다.
                    if getattr(ch, "login_stuck", False) and not fresh_tab:
                        fresh_tab = True
                        if getattr(ch, "CLEAR_SESSION_ON_STUCK", False):
                            # 새 탭만으로는 안 풀린다 — 프로필에 남은 만료 세션이
                            # 그대로 따라오기 때문. 그 사이트 것만 지우고 간다.
                            print(f"[{ch.name}] 로그인 화면 잔류 — 이 사이트 세션을 "
                                  f"지우고 새 탭에서 처음 로그인처럼 다시 시도")
                            ok = self._fresh_session_login(ch)
                        else:
                            print(f"[{ch.name}] 로그인 화면 잔류 — 탭을 닫고 "
                                  f"새 탭에서 마지막으로 다시 시도")
                            self._recreate_tab(ch)
                            self._open_list(ch)
                            ok = self._login_on_fresh_tab(ch)
                        self._focus_tab(ch)
                        if ok:
                            self._open_list(ch)    # 목록 다시 열고 위에서 재확인
                            continue
                    raise self._login_fail(ch)
                print(f"[{ch.name}] 로그인 화면이 준비되지 않음 "
                      f"({ch.login_error}) — 새로고침하고 곧장 다시 시도")
                self._open_list(ch)
            self._backoff.pop(ch.key, None)        # 로그인 정상(수동 포함) → 백오프 해제
            ch.scrape_broke = False
            try:
                return ch.scrape(self.driver)
            except Exception as e:
                # 로그인까지는 됐는데 목록 화면에서 막혔다 = 화면 구조 변경 가능성.
                # 연속으로 이어지면 check_scrape_breaks 가 텔레그램으로 알린다.
                ch.scrape_broke = True
                # 스크랩 '도중' 탭이 죽으면(메모리 부족 등) 기다리던 요소가 영영
                # 안 나타나 '시간 초과'로만 보인다 — 실제 사유를 붙여 올린다.
                # (다음 사이클의 _open_list 가 새 탭으로 다시 접속해 복구한다)
                try:
                    why = page_load_error(self.driver)
                except Exception:
                    why = ""
                if why:
                    raise RuntimeError(
                        f"페이지를 표시하지 못했습니다 — {why}"
                        f" (수집 중 탭이 죽었습니다 · 다음 사이클에 재접속)") from e
                raise

    def maybe_recycle(self) -> None:
        # 상주 브라우저(attached)는 우리가 소유하지 않으니 재시작하지 않음.
        if self.attached:
            return
        if self.driver and (time.monotonic() - self._started) > self.RECYCLE_AFTER_SEC:
            print("[hub] 장시간 구동 → 브라우저 재시작(메모리 정리)")
            self.quit()
            self.start()

    def quit(self) -> None:
        # 상주 브라우저에 '연결'만 한 경우엔 브라우저를 닫지 않음(재사용 위해 유지).
        if self.attached:
            self.driver = None
            self.tabs.clear()
            self._tab_born.clear()
            return
        try:
            if self.driver:
                self.driver.quit()
        except Exception:
            pass
        self.driver = None
        self.tabs.clear()
        self._tab_born.clear()


# ══════════════════════════════════════════════════════════════
# [채널]  베이스 + 자동 등록 레지스트리
# ══════════════════════════════════════════════════════════════
_REGISTRY: Dict[str, Type["BaseChannel"]] = {}


def register(cls: Type["BaseChannel"]) -> Type["BaseChannel"]:
    if not getattr(cls, "key", ""):
        raise ValueError(f"{cls.__name__}: 'key' 가 필요합니다.")
    _REGISTRY[cls.key] = cls
    return cls


class BaseChannel(ABC):
    key: str = ""
    name: str = ""
    color: str = "#888888"
    LOGIN_URL: str = ""     # 로그인 페이지
    LIST_URL: str = ""      # 상담 목록 페이지
    LOGIN_HELP: str = ""    # 로그인 실패 시 안내 문구(수동 로그인 방법 등)
    # 로그인 실패 메시지 앞머리. '로그인 필요 — ' 로 두면 대시보드 카드에
    # '로그인 실패' 대신 '로그인 필요' 로 뜬다(사람이 직접 로그인해야 하는 채널용).
    LOGIN_FAIL_PREFIX: str = ""
    login_error: str = ""   # 마지막 자동 로그인 실패 사유(화면·시트 '비고'에 표시)
    _lookup_note: str = ""  # 폼 조회가 막힌 이유(알림창 문구/예외명) — 사유 보고용
    # 이번 로그인에서 '제출(로그인 클릭)'까지 갔는가.
    # False = 사이트엔 아무 흔적도 안 남은 실패(폼이 아직 안 그려짐 등)
    #   → 오래 쉴 이유가 없다(짧은 백오프). 기본값은 안전하게 True(모르면 길게 쉼).
    login_attempted: bool = True
    # 로그인 확인 도중 '계정 거부' alert 을 봤는가(= 다시 눌러선 안 되는 실패).
    _login_rejected: bool = False
    # 거부 근거(alert·오류문구)가 하나도 없는데 로그인 화면만 그대로였는가.
    # True = 아이디/비번을 거절당한 게 아니라 화면·탭이 맛이 간 쪽에 가깝다
    #   → Hub 가 탭을 통째로 버리고 새 탭에서 마지막으로 한 번 더 해본다.
    # 거부(비번 오류·캡챠·차단 alert)일 때는 절대 True 가 되지 않는다 → 계정 잠김 방지.
    login_stuck: bool = False
    # 위 login_stuck 상황에서 '이 사이트 세션을 지우고 처음부터' 로그인할지.
    # 기본은 끔 — 네이버·카카오처럼 기기/신뢰 쿠키가 사라지면 오히려 추가
    # 인증(캡챠·2단계)이 걸리는 사이트가 있어서, 채널이 스스로 켜게 둔다.
    CLEAR_SESSION_ON_STUCK: bool = False
    # 세션을 지울 때 함께 비울 origin(로그인/목록 주소 외에 API 도메인 등).
    EXTRA_SESSION_ORIGINS: List[str] = []

    def session_origins(self) -> List[str]:
        """이 사이트의 세션이 저장되는 origin 목록(중복 제거).
        여기 적힌 곳'만' 지운다 — 다른 채널 로그인은 절대 건드리지 않는다."""
        out: List[str] = []
        for u in (self.LOGIN_URL, self.LIST_URL, *self.EXTRA_SESSION_ORIGINS):
            m = re.match(r"https?://[^/]+", u or "")
            if m and m.group(0) not in out:
                out.append(m.group(0))
        return out

    # ── 팝업 닫기 ─────────────────────────────────────────────
    # ⚠️ 페이지 본문은 절대 클릭하지 않는다. '진짜 오버레이(모달/알림/드로어)'가
    #    떠 있을 때만, 그 오버레이 컨테이너 '내부'의 닫기(X) 버튼만 클릭한다.
    #    (예전엔 '확인'/'닫기' 텍스트를 페이지 전역에서 클릭해 표의 '확인' 칩까지
    #     눌러버리는 사고가 있었음 → 텍스트 전역 클릭 제거)
    POPUP_ROOT_SELECTORS = [
        ".ant-modal-wrap", ".ant-modal-root",
        ".ant-notification", ".ant-drawer",
        ".MuiDialog-root", ".MuiModal-root",
        "[role='dialog']", "[role='alertdialog']",
    ]
    # 오버레이 '내부'에서만 찾는 닫기 버튼
    POPUP_CLOSE_SELECTORS = [
        ".ant-modal-close", ".ant-modal-close-x",
        ".ant-notification-notice-close", ".ant-drawer-close",
        "button[aria-label='Close']", "[aria-label='close']", "[aria-label='닫기']",
    ]
    # 오버레이 '내부'에서만 찾는 텍스트 닫기(공지/광고 전용, 본문엔 없는 문구)
    POPUP_CLOSE_TEXTS = [
        "오늘 하루 보지 않기", "오늘 하루 그만보기", "다시 보지 않기", "그만 보기",
    ]
    EXTRA_POPUP_SELECTORS: List[str] = []

    def __init__(self, credentials: Optional[dict] = None):
        self.credentials = credentials or {}
        # 시트 1행에 추가로 쓸 셀(예: 잔액) {"E1": "...", "F1": "..."}. scrape 중 채움.
        self.header_cells: Dict[str, str] = {}
        self.login_error = ""       # 자동 로그인 실패 사유(어디서 막혔는지 남긴다)
        self._lookup_note = ""      # 폼 조회가 막힌 이유(알림창/예외)
        self.login_attempted = True  # '제출까지 갔는지' — 실패 시 백오프 길이를 가른다
        self._login_rejected = False  # 확인 중 '계정 거부' alert 을 봤는지
        self.login_stuck = False     # 거부 근거 없이 로그인 화면만 그대로였는지
        # ── 사이트 개편 감지용(아래 check_page_changes) ──────────
        # scrape 도중 '화면의 뼈대'(표 머리글·메뉴 이름·있어야 할 요소)를 여기
        # 적어두면, 러너가 지난 사이클의 지문과 비교해 달라진 것만 알려준다.
        # 비워두면 그 채널은 감시 대상이 아니다(채널마다 하나씩 붙여 나가면 된다).
        self.signature: Dict[str, object] = {}
        # 이번에 화면에서 본 '데이터 행'의 지문(수집 대상이었는지와 무관).
        # '새 행은 계속 들어오는데 수집은 0건' 을 잡는 데 쓴다.
        self.row_keys: List[str] = []

    # 외부 진입점: 데모면 가짜, 아니면 셀레니움 수집
    def collect(self) -> List[Consultation]:
        if DEMO_MODE:
            return _generate_demo(self)
        driver = make_driver(self.key, headless=HEADLESS)
        try:
            self.dismiss_popups(driver)
            if not self.is_logged_in(driver):
                print(f"[{self.name}] 세션 없음 — 자동 로그인 시도")
                if not self.login(driver):
                    print(f"[{self.name}] 자동 로그인 미지원/실패 — 건너뜀")
                    return []
                print(f"[{self.name}] 자동 로그인 성공")
            self.dismiss_popups(driver)
            return self._scrape(driver)
        finally:
            driver.quit()

    def is_logged_in(self, driver) -> bool:
        """로그인 상태 확인. 채널마다 override (기본 True)."""
        return True

    def login(self, driver) -> bool:
        """저장된 계정으로 자동 로그인. 구현한 채널만 True 반환(미구현=수동 필요)."""
        return False

    # ══════════════════════════════════════════════════════════
    # [자동 로그인 공통부]  '로그인 버튼을 확실히 누르는' 단계
    # ══════════════════════════════════════════════════════════
    # 세션이 만료되면 Hub 가 login() 을 부른다. 그런데 셀레니움은
    #   · 버튼을 못 찾으면 → 예외로 login() 이 그대로 끝나고
    #   · disabled(폼 검증 미반영) 버튼을 클릭하면 → '조용히' 아무 일도 안 한다
    # 둘 다 '아이디·비번만 채워진 화면'을 남기고 10분 백오프('로그인 대기')로 갔다.
    # → 아래 공통부로 [입력 반영 확인 → 활성화 대기 → 클릭 폴백 → 재클릭] 을 보장한다.
    # 채널별로 다른 건 셀렉터/URL표식 클래스 변수와 hook override 로 맞춘다.
    ID_SELECTORS: tuple = ("input[name='id']", "input[name='userId']",
                           "input[name='username']", "form input[type='text']")
    PW_SELECTORS: tuple = ("input[type='password']",)
    EXTRA_LOGIN_BUTTONS: tuple = ()      # 채널 고유 버튼(가장 먼저 시도)
    LOGIN_BUTTON_SELECTORS: tuple = (    # 공통 후보(위에서부터)
        ("xpath", "//button[@type='submit'][contains(.,'로그인')]"),
        ("xpath", "//button[@type='submit']"),
        ("css", "input[type='submit']"),
        ("xpath", "//button[contains(normalize-space(.),'로그인')]"),
        ("xpath", "//*[@role='button'][contains(normalize-space(.),'로그인')]"),
    )
    LOGIN_URL_MARK = "/login"   # URL 에 이 문구가 있으면 '아직 로그인 화면'
    LOGIN_SUBMIT_RETRY = 3      # 클릭이 씹혀 폼이 남을 때 재클릭 횟수
    LOGIN_WAIT_SEC = 15         # 클릭 후 로그인 완료까지 대기(초)
    LOGIN_CONFIRM_POLL_SEC = 0.6  # '정말 로그인됐나' 확인 폴링 간격(초)
    LOGIN_CONFIRM_SWEEP_SEC = 3.0  # 확인 도중 공지 팝업을 걷어내는 간격(초)
    POST_SUBMIT_ALERT_SEC = 0.0  # 클릭 직후 '결과 alert' 을 먼저 읽는 시간(초)
                                 # >0 이면 로그인 결과를 alert 으로만 알려주는 사이트용
    # 이 문구가 alert 에 들어 있으면 '계정 거부' — 재클릭해도 소용없고,
    # 오히려 사이트의 '연속 실패 횟수'만 채워 계정이 잠긴다 → 즉시 중단한다.
    # ※ 너무 흔한 말('않습니다','잠')은 넣지 않는다 — 멀쩡한 안내까지 거부로 오인한다.
    REJECT_ALERT_WORDS = ("잘못된", "일치하지", "제한", "차단", "잠겼", "잠금",
                          "비밀번호를", "다시 입력", "실패")
    FILL_WITH_KEYS = False      # True=실제 키 입력을 먼저(값 주입이 막히는 폼)
    FILL_PAUSE_SEC = 0.4        # 한 칸 입력 후 쉬는 시간(봇 탐지 완화용으로 늘림)
    # 폼이 아직 안 그려졌을 때: '새로고침 → 다시 보기'를 이만큼 반복한다.
    # 클릭(제출)은 하지 않으므로 사이트의 '연속 로그인 실패' 카운터와 무관하다
    # → 몇 번 더 새로고침해도 계정이 잠기지 않는다.
    LOGIN_PAGE_RETRY = 3
    LOGIN_RELOAD_WAIT_SEC = 1.5     # 새로고침 전에 잠깐 쉼(렌더 여유)
    # 눌렀는데도 로그인 화면이 그대로일 때: '새로고침 → 폼 다시 채우기 → 다시 클릭'
    # 을 이만큼 더 돈다(0 = 하지 않음, 예전 동작).
    # 여기까지 오는 실패는 '거부 alert 도 오류 문구도 없는' 경우뿐이다
    # (거부는 그 전에 이미 중단된다) → 사이트가 아이디/비번을 거절한 게 아니라
    # 클릭이 팝업에 먹혔거나 버튼이 끝내 활성화되지 않은 것 = 제출이 서버까지
    # 가지도 않았을 가능성이 크다. 그래서 재시도해도 '연속 실패 카운터'와 무관하다.
    LOGIN_RESET_RETRY = 0
    # 제출을 '한 번도 못 해본' 실패(폼/버튼 못 찾음 등)는 사이트에 아무 흔적이 없다
    # → 길게 쉴 이유가 없다. 이만큼만 쉬고 바로 다시 시도한다.
    LOGIN_BACKOFF_SHORT_SEC = 30
    # 제출은 했지만 '거부 근거가 하나도 없는' 실패(login_stuck)의 대기시간.
    # 0 = 쓰지 않음(= LOGIN_BACKOFF_SEC 그대로). 채널이 켤 때만 짧아진다.
    # 긴 백오프는 '연속 실패 N회 → 계정 차단'을 피하려는 값인데, 거부 alert 도
    # 오류 문구도 없었다면 사이트의 실패 카운터는 올라가지 않았다 → 그만큼
    # 오래 쉴 이유가 없다. 다만 캡챠/기기인증이 걸리는 사이트(네이버·카카오)는
    # 이 판단이 위험할 수 있어 기본은 끈 채로 둔다.
    LOGIN_BACKOFF_STUCK_SEC = 0

    def _first_visible(self, driver, selectors):
        """CSS selectors 중 화면에 보이는 첫 요소. 없으면 None.

        ⚠️ alert 이 떠 있으면 find_elements 가 예외를 낸다(바비톡: 401 마다 만료
           alert 이 연달아 쌓임). 드라이버를 unhandledPromptBehavior='ignore' 로
           띄우므로 알림창은 우리가 닫지 않는 한 그대로 살아있다 →
           같은 셀렉터를 다시 조회해도 계속 막힌다.
           → 막히면 '확인'을 눌러(=_pop_alert) 치운 뒤 다시 조회한다.
             (사람이 하는 것과 같은 순서: 만료 팝업 확인 → 그다음 폼 조작)
           왜 '문구를 기록'하나: 예전엔 예외를 통째로 삼켜서, 폼이 화면에 멀쩡히
           있는데도 '폼을 찾지 못했습니다'라는 거짓 사유만 남았다."""
        from selenium.webdriver.common.by import By
        self._lookup_note = ""
        for sel in selectors:
            for _ in range(6):          # 연달아 쌓인 alert 개수만큼만 재시도
                try:
                    for e in driver.find_elements(By.CSS_SELECTOR, sel):
                        if e.is_displayed():
                            return e
                    break               # 정상 조회 — 이 셀렉터엔 없음
                except Exception as ex:
                    # 알림창에 막힌 것이면 '확인'을 눌러 치우고 재조회.
                    msg = self._pop_alert(driver, 0.3)
                    self._lookup_note = (f"알림창 '{' '.join(msg.split())[:60]}'" if msg
                                         else f"{type(ex).__name__}")
                    time.sleep(0.2)
        # 셀레니움이 '없다'고 해도 브라우저에 직접 물어본다(마지막 그물).
        el = self._visible_by_js(driver, tuple(("css", s) for s in selectors))
        if el is not None:
            self._lookup_note = "is_displayed()=False (브라우저 판정으로 찾음)"
            print(f"[{self.name}] is_displayed() 로는 못 찾은 칸을 "
                  f"브라우저 판정(JS)으로 찾았습니다 — 그대로 진행")
        return el

    @staticmethod
    def _visible_by_js(driver, pairs):
        """브라우저에게 직접 물어 '보이는 첫 요소'를 받아온다. 없으면 None.
        pairs = (("css"|"xpath", 셀렉터), ...) — 위에서부터 순서대로 본다.

        왜 필요한가(실측): 바비톡 /login 에서 셀레니움 is_displayed() 만 False 로
        나와 '로그인 폼을 찾지 못했습니다'로 죽는 일이 있었다. 같은 순간에 찍힌
        진단 문구는 '입력칸 2개(보임 2) · 보이는칸[text/ID/form-control ,
        password/비밀번호/form-control]' — 화면엔 멀쩡히 있었다는 뜻이다.
        (렌더 타이밍·오버레이·애니메이션 등으로 is_displayed() 가 틀릴 수 있다.)
        → 사람 눈과 같은 기준(레이아웃 상자가 있고 숨김 스타일이 아님)으로 다시 본다.
          position:fixed 는 offsetParent 가 null 이라 예외 처리한다."""
        try:
            return driver.execute_script("""
              var pairs = arguments[0];
              function vis(e){
                if(!e) return false;
                var st = window.getComputedStyle(e);
                if(st.visibility === 'hidden' || st.display === 'none') return false;
                if(e.offsetParent === null && st.position !== 'fixed') return false;
                var r = e.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              }
              for (var i=0;i<pairs.length;i++){
                var how = pairs[i][0], sel = pairs[i][1], els = [];
                try {
                  if (how === 'xpath'){
                    var it = document.evaluate(sel, document, null, 7, null);
                    for (var k=0;k<it.snapshotLength;k++) els.push(it.snapshotItem(k));
                  } else {
                    els = Array.prototype.slice.call(document.querySelectorAll(sel));
                  }
                } catch(err) { continue; }
                for (var j=0;j<els.length;j++) if (vis(els[j])) return els[j];
              }
              return null;
            """, [list(p) for p in pairs])
        except Exception:
            return None

    @staticmethod
    def _page_hint(driver) -> str:
        """실패 사유에 붙일 현재 화면 요약 — 다른 PC 에서 난 실패를 로그만 보고
        따라갈 수 있게 한다(어떤 화면이었는지, 입력칸이 정말 없었는지).

        ⚠️ '입력칸 2개(보임 2)' 처럼 개수만 남기면 아무 것도 진단할 수 없다.
           (실제로 '폼을 못 찾았다'면서 '보임 2' 라고 적힌 알림이 왔는데,
            그 2개가 우리 셀렉터에 안 걸리는 칸인지 알림창에 막혔던 것인지
            구분이 안 됐다.) → 보이는 입력칸의 type/placeholder/class 를 함께 남긴다.

        ⚠️ '보임' 을 offsetParent 하나로 세면 안 된다 — visibility:hidden / 크기 0 인
           칸도 '보임' 으로 세어져(실측 확인) '화면엔 멀쩡한데 왜 못 찾지?' 하는
           엉뚱한 진단으로 이어진다. → 숨김 스타일·상자 크기까지 본 '진짜보임' 을
           따로 센다. 둘이 다르면 그게 곧 원인(그려지다 만 화면)이다."""
        try:
            n = driver.execute_script(
                "var a=document.querySelectorAll('input');"
                "function laid(e){return e.offsetParent!==null"
                "  || getComputedStyle(e).position==='fixed';}"
                "function real(e){var s=getComputedStyle(e);"
                "  if(s.visibility==='hidden'||s.display==='none') return false;"
                "  var r=e.getBoundingClientRect();"
                "  return laid(e) && r.width>0 && r.height>0;}"
                "var vis=Array.prototype.filter.call(a,laid);"
                "var hard=Array.prototype.filter.call(a,real);"
                "return [a.length, vis.length, document.readyState,"
                " vis.slice(0,4).map(function(e){"
                "   return (e.getAttribute('type')||'(type없음)')"
                "     +'/'+(e.placeholder||e.name||e.id||'-')"
                "     +'/'+String(e.className||'-').slice(0,20)"
                "     +(real(e)?'':'/숨김');}).join(' , '), hard.length];")
            return (f"url={(driver.current_url or '')[:60]} · "
                    f"입력칸 {n[0]}개(보임 {n[1]}/진짜보임 {n[4]}) · {n[2]}"
                    + (f" · 보이는칸[{n[3]}]" if n[3] else ""))
        except Exception as e:
            return f"화면 상태도 읽지 못함({type(e).__name__})"

    @staticmethod
    def _react_fill(driver, el, value) -> None:
        """React 컨트롤드 인풋에 값 주입(send_keys 가 값 등록 안 되는 폼 대응).
        네이티브 value setter로 값 설정 + input/change 이벤트 발생 → React 상태 반영."""
        try:
            el.click()
        except Exception:
            pass
        driver.execute_script(
            "var d=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value');"
            "d.set.call(arguments[0], arguments[1]);"
            "arguments[0].dispatchEvent(new Event('input',{bubbles:true}));"
            "arguments[0].dispatchEvent(new Event('change',{bubbles:true}));",
            el, value)

    @staticmethod
    def _key_fill(driver, el, value) -> None:
        """실제 키 입력으로 채운다(키 이벤트로만 폼 검증을 하는 화면 대응)."""
        try:
            el.click()
        except Exception:
            pass
        el.clear()
        el.send_keys(value)

    # 세션이 만료되면 alert 이 '페이지 로드가 끝난 뒤' 늦게 뜨는 사이트가 있다.
    # (바비톡: /ask 로드 0.5초 → 0.8초에 '로그인 기한이 만료되었습니다' alert)
    # 그 창이 열려 있는 동안은 셀레니움 명령이 전부 막히므로 채널별로 더 기다린다.
    ALERT_SETTLE_SEC = 0.0

    @staticmethod
    def _pop_alert(driver, wait: float = 0.0) -> str:
        """열려 있는 JS alert 을 '전부' 닫고 첫 문구를 반환. 없으면 ''.
        wait>0 이면 그동안 늦게 뜨는 alert 도 폴링해서 닫는다.

        ⚠️ 닫지 않으면 이후 모든 셀레니움 명령이 UnexpectedAlertPresentException 으로
           막힌다. 게다가 chromedriver 기본값이 'dismiss and notify' 라 그 다음 명령이
           alert 을 '취소'로 닫아버린다 — 즉 우리가 확인을 누른 게 아니라 브라우저가
           멋대로 취소한 셈이 되고, 예외까지 올라가 그 채널이 통째로 실패한다.
        만료 안내는 XHR 이 401 날 때마다 뜨므로 연속으로 여러 개가 쌓일 수 있다."""
        first = ""
        end = time.monotonic() + max(0.0, wait)
        while True:
            try:
                al = driver.switch_to.alert
                msg = (al.text or "").strip()
                al.accept()
                first = first or (msg or "알림창")
                time.sleep(0.25)
                continue                    # 뒤에 쌓인 alert 이 또 있는지 계속 확인
            except Exception:
                pass                        # 지금은 없음 → 남은 시간만큼 더 지켜본다
            if time.monotonic() >= end:
                return first
            time.sleep(0.2)

    def _at_login_page(self, driver) -> bool:
        """아직 로그인 화면인지(URL 표식 기준). 판별이 다른 채널은 override."""
        try:
            return self.LOGIN_URL_MARK.lower() in (driver.current_url or "").lower()
        except Exception:
            return True                 # URL 조차 못 읽으면 넘어가지 못한 것으로 본다

    def _logged_in_now(self, driver) -> bool:
        """'지금 이 순간' 로그인돼 있는가 — 기다리지 않는 즉답 판정.

        is_logged_in() 은 SPA 정착을 십수 초 기다리므로 폴링에 쓸 수 없다.
        기본 판정 = 로그인 화면을 벗어났고(URL 표식) + 비밀번호 칸이 안 남아 있다.
        '주소만 먼저 바뀌고 폼은 그대로'인 SPA 를 성공으로 오판하지 않으려는 것.
        더 확실한 표식이 있는 채널은 override 한다."""
        if self._at_login_page(driver):
            return False
        try:
            return self._first_visible(driver, self.PW_SELECTORS) is None
        except Exception:
            return False

    def _login_confirmed(self, driver, timeout: float = 0.0) -> bool:
        """로그인이 '정말' 됐는지 확인될 때까지 지켜본다(확인되면 True).

        왜 필요한가(실측 — 바비톡): 로그인 화면에 공지/안내 팝업이 순식간에 뜬다.
        예전엔 클릭 뒤 'URL 에서 /login 이 사라졌나' 하나만 봤기 때문에,
        팝업이 전환을 잠깐 가리기만 해도 '넘어가지 못했다'로 끝나 5분 30초
        백오프를 탔다. 반대로 주소만 먼저 바뀌는 순간엔 아직 폼이 남아 있는데도
        성공으로 보고 다음 순서(네이버지도 탭)로 넘어가 버렸다.
        → 매 라운드 [알림창 확인 → 팝업 닫기 → 즉답 판정] 을 돌려서
          '로그인됐다'가 확인될 때까지는 이 탭을 떠나지 않는다.

        도중에 '계정 거부' alert(비번 오류 등)이 뜨면 즉시 멈추고
        self._login_rejected 를 세운다 — 더 눌러봐야 계정만 잠긴다."""
        self._login_rejected = False
        end = time.monotonic() + max(0.0, timeout or self.LOGIN_WAIT_SEC)
        next_sweep = 0.0                # 팝업 청소는 몇 초에 한 번만(과도한 클릭 방지)
        while True:
            msg = self._pop_alert(driver)
            if msg and self._note_alert(msg):       # 거부 alert → 확인 중단
                self._login_rejected = True
                return False
            if time.monotonic() >= next_sweep:
                try:
                    self.dismiss_popups(driver)     # 전환을 가리는 공지 팝업 제거
                except Exception:
                    pass
                # 네이버·카카오는 사람이 캡챠/앱승인을 푸는 동안(최대 150초) 여기 머문다.
                # 그 시간 내내 오버레이를 훑어 누르지 않도록 간격을 둔다.
                next_sweep = time.monotonic() + self.LOGIN_CONFIRM_SWEEP_SEC
            try:
                if self._logged_in_now(driver):
                    return True
            except Exception:
                pass
            if time.monotonic() >= end:
                return False
            time.sleep(self.LOGIN_CONFIRM_POLL_SEC)

    def _goto_login_page(self, driver) -> None:
        """로그인 화면으로 이동. 홈에서 '로그인'을 눌러야 하는 채널은 override."""
        load_page(driver, self.LOGIN_URL, label=self.name)

    def _prepare_submit(self, driver) -> None:
        """제출 직전 채널별 추가 처리(자동로그인/로그인상태유지 체크 등)."""
        return

    def _id_input_near_pw(self, driver):
        """비번칸을 기준으로 '그 앞의 보이는 입력칸'을 아이디 칸으로 본다. 없으면 None.

        왜 필요한가: ID_SELECTORS 는 placeholder('ID')·class('form-control') 같은
        '사이트가 언제든 바꿀 수 있는 표식'에 의존한다. 하나만 바뀌어도 아이디 칸을
        못 찾아 '폼을 찾지 못했습니다'로 죽는다(비번칸은 type=password 라 안 죽는다
        → 매번 아이디 칸만 문제가 된다). 로그인 폼의 '비번칸 바로 위가 아이디 칸'
        이라는 구조는 사이트가 개편돼도 잘 안 바뀌므로 이걸 마지막 그물로 쓴다.
        체크박스(로그인 유지)·숨은 칸·검색창은 제외한다."""
        try:
            return driver.execute_script("""
              var all=Array.prototype.slice.call(document.querySelectorAll('input'));
              var pw=null;
              for (var i=0;i<all.length;i++){
                if(all[i].type==='password' && all[i].offsetParent!==null){pw=all[i];break;}}
              if(!pw) return null;
              var scope = pw.form || document;
              var cands = Array.prototype.filter.call(scope.querySelectorAll('input'),
                function(e){ return e!==pw && e.offsetParent!==null
                  && !/^(password|checkbox|radio|hidden|submit|button|file|image)$/
                       .test(e.type); });
              var before = cands.filter(function(e){
                return pw.compareDocumentPosition(e)
                       & Node.DOCUMENT_POSITION_PRECEDING; });
              return (before.length ? before[before.length-1] : cands[0]) || null;
            """)
        except Exception:
            return None

    def _find_login_inputs(self, driver):
        """(아이디칸, 비번칸) 을 찾는다. 못 찾으면 해당 자리에 None.

        순서: 알림창 치우기('확인') → 셀렉터 조회 → 아이디 칸은 구조 기반 폴백.
        알림창은 401 마다 늦게 또 뜨므로 라운드마다 다시 치운다."""
        blocked = self._pop_alert(driver, 1.0)
        id_in = self._first_visible(driver, self.ID_SELECTORS)
        note = self._lookup_note
        pw = self._first_visible(driver, self.PW_SELECTORS)
        note = note or self._lookup_note
        if id_in is None and pw is not None:
            id_in = self._id_input_near_pw(driver)      # 표식이 바뀐 경우의 마지막 그물
            if id_in is not None:
                print(f"[{self.name}] 아이디 칸을 셀렉터로 못 찾아 "
                      f"'비번칸 기준 폴백'으로 찾았습니다 — 셀렉터 갱신 필요")
        return id_in, pw, (blocked or note)

    @staticmethod
    def _settle_animations(driver) -> int:
        """진행 중·정지된 진입 애니메이션을 즉시 끝내 '다 그려진' 화면으로 만든다.

        두 가지를 한꺼번에 막는다.
          1) 숨은 탭이라 애니메이션이 영영 안 돌아 폼이 opacity:0 으로 남는 것
             (바비톡 자동 로그인이 계속 실패하던 원인 — Hub._unhide_tab 주석 참고)
          2) 보이는 탭이어도 로드 직후 0.5~3초 동안은 아직 떠오르는 중이라
             그 사이에 폼을 만지면 똑같이 is_displayed()=False 로 보이는 것
        finish() 는 애니메이션을 '최종 상태'로 보내므로 화면이 깨지지 않는다
        (opacity 0 → 1 로 끝난 모습 그대로). 지원 안 하는 브라우저면 0 반환."""
        try:
            return int(driver.execute_script(
                "var a=document.getAnimations?document.getAnimations():[];"
                "a.forEach(function(x){try{x.finish()}catch(e){}});"
                "return a.length;") or 0)
        except Exception:
            return 0                    # 알림창에 막힘 등 — 호출부가 알아서 재시도

    def _fill_login_form(self, driver) -> bool:
        """아이디/비번을 '값이 실제로 들어간 상태'로 만든다. 실패 시 False.
        값 주입 후 value 를 다시 읽어 확인하고, 반영이 안 됐으면 반대 방식으로 폴백한다."""
        self._settle_animations(driver)     # 떠오르는 중인 폼을 먼저 앉힌다
        # ⚠️ '못 찾음'을 곧이곧대로 믿지 말 것. 만료 alert 이 떠 있어 명령이 막힌
        #    경우도 None 이 된다(폼은 화면에 멀쩡히 있는데도). 알림창을 확인으로
        #    치우고 다시 보는 것을 3라운드 반복한다 — 만료 안내는 XHR 401 마다
        #    새로 뜨기 때문에 '한 번 치우고 한 번 보기'로는 계속 어긋날 수 있다.
        why = ""
        for _ in range(3):
            id_in, pw, note = self._find_login_inputs(driver)
            why = note or why
            if id_in is not None and pw is not None:
                break
            time.sleep(0.8)
        if id_in is None or pw is None:
            missing = ("아이디·비번 칸" if id_in is None and pw is None
                       else "아이디 칸" if id_in is None else "비번 칸")
            self.login_error = (f"로그인 폼({missing})을 찾지 못했습니다 "
                                f"({self._page_hint(driver)}"
                                + (f" · 막힌이유={' '.join(why.split())[:60]}" if why else "")
                                + ")")
            return False
        first, second = ((self._key_fill, self._react_fill) if self.FILL_WITH_KEYS
                         else (self._react_fill, self._key_fill))
        for el, val in ((id_in, self.USER_ID), (pw, self.USER_PW)):
            for fill in (first, second):
                try:
                    fill(driver, el, val)
                except Exception:
                    pass
                time.sleep(self.FILL_PAUSE_SEC)
                if (el.get_attribute("value") or "") == val:
                    break               # 값이 들어갔으면 폴백은 하지 않는다
        if not ((id_in.get_attribute("value") or "")
                and (pw.get_attribute("value") or "")):
            self.login_error = "아이디/비번 입력이 폼에 반영되지 않았습니다"
            return False
        return True

    def _retype_with_keys(self, driver) -> None:
        """아이디/비번을 실제 키 입력으로 다시 친다.
        keyup 등 '키 이벤트'로만 폼 검증을 하는 화면에서 제출 버튼이 계속
        비활성으로 남는 것을 푼다(값 주입만으론 안 풀린다)."""
        for sels, val in ((self.ID_SELECTORS, self.USER_ID),
                          (self.PW_SELECTORS, self.USER_PW)):
            el = self._first_visible(driver, sels)
            if el is None:
                continue
            try:
                self._key_fill(driver, el, val)
                time.sleep(0.3)
            except Exception:
                pass

    def _login_button(self, driver):
        """화면에 보이는 '로그인' 제출 버튼. 없으면 None.
        채널 고유 버튼(EXTRA_LOGIN_BUTTONS)을 먼저, 그다음 공통 후보를 본다."""
        from selenium.webdriver.common.by import By
        by_map = {"css": By.CSS_SELECTOR, "xpath": By.XPATH}
        for how, sel in tuple(self.EXTRA_LOGIN_BUTTONS) + tuple(self.LOGIN_BUTTON_SELECTORS):
            for _ in range(3):
                try:
                    for e in driver.find_elements(by_map[how], sel):
                        if e.is_displayed():
                            return e
                    break
                except Exception:
                    # 알림창에 막힌 것이면 '확인'을 눌러 치우고 재조회
                    # (치우지 않으면 버튼이 멀쩡히 있는데도 '버튼을 찾지 못했습니다'가 된다)
                    self._pop_alert(driver, 0.3)
        # 입력칸과 같은 이유로, is_displayed() 가 틀린 경우를 대비한 마지막 그물
        return self._visible_by_js(
            driver, tuple(self.EXTRA_LOGIN_BUTTONS) + tuple(self.LOGIN_BUTTON_SELECTORS))

    def _submit_login(self, driver) -> bool:
        """'로그인' 버튼을 실제로 누른다(눌렀으면 True).
        비활성 버튼은 활성화 대기 → 실제 키 재입력으로 유도하고,
        클릭은 일반 → JS → 비번칸 Enter → form 직접 제출 순으로 폴백한다."""
        from selenium.webdriver.common.keys import Keys

        # 버튼을 찾기 전에 한 번 더 — 입력하는 사이에 새 애니메이션이 걸릴 수 있다.
        # 여기서 놓치면 버튼이 opacity:0 이라 is_displayed()=False → 정상 클릭 대신
        # form.requestSubmit() 폴백으로 빠지고, 그건 로그인 요청을 보내지 않는다.
        self._settle_animations(driver)
        btn = self._login_button(driver)
        for _ in range(10):             # 비활성 버튼은 활성화될 때까지 최대 5초 대기
            if btn is None or btn.is_enabled():
                break
            time.sleep(0.5)
            btn = self._login_button(driver)

        # 여전히 비활성 → 값 주입만으론 폼 검증이 안 걸린 것(키 이벤트로 검증하는 폼)
        if btn is not None and not btn.is_enabled():
            self._retype_with_keys(driver)
            for _ in range(6):
                btn = self._login_button(driver)
                if btn is None or btn.is_enabled():
                    break
                time.sleep(0.5)

        if btn is not None and btn.is_enabled():
            try:
                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center'});", btn)
            except Exception:
                pass
            for click in (lambda: btn.click(),
                          lambda: driver.execute_script("arguments[0].click();", btn)):
                try:
                    click()
                    return True
                except Exception:
                    continue

        # 버튼이 없거나 비활성/클릭 불가 → 비번칸 Enter → 폼 직접 제출
        pw = self._first_visible(driver, self.PW_SELECTORS)
        if pw is not None:
            try:
                pw.send_keys(Keys.ENTER)
                return True
            except Exception:
                pass
            try:
                driver.execute_script(
                    "var f=arguments[0].form;"
                    "if(f){f.requestSubmit?f.requestSubmit():f.submit();}", pw)
                return True
            except Exception:
                pass
        self.login_error = ("로그인 버튼이 계속 비활성 상태입니다" if btn is not None
                            else "로그인 버튼을 찾지 못했습니다")
        return False

    def _note_alert(self, msg: str) -> bool:
        """클릭 후 뜬 alert 을 실패 사유로 기록. '계정 거부'면 True(=중단하라)."""
        if not msg:
            return False
        self.login_error = " ".join(msg.split())[:120]      # 여러 줄 → 한 줄
        print(f"[{self.name}] 로그인 알림창: {self.login_error}")
        if self._is_reject_alert(self.login_error):
            print(f"[{self.name}] 로그인 거부 — 재클릭하지 않습니다(계정 잠김 방지)")
            return True
        return False

    def _is_reject_alert(self, msg: str) -> bool:
        """alert 문구가 '계정 거부'인가(= 다시 눌러도 안 되는 실패인가).

        세션 만료 안내('로그인 기한이 만료되었습니다')처럼 '다시 로그인하면 되는'
        알림과 구분해야 한다. 만료 안내는 재클릭이 정답이지만, 아이디/비번 거부는
        재클릭이 사이트의 연속 실패 카운터만 올려 계정을 잠근다."""
        t = " ".join((msg or "").split())
        if not t or "만료" in t:            # 만료 안내는 거부가 아니다
            return False
        return any(w in t for w in self.REJECT_ALERT_WORDS)

    def _login_error_text(self, driver) -> str:
        """폼에 떠 있는 오류 문구(비번 불일치 등). 없으면 ''.
        오류가 있는데 계속 누르면 계정이 잠기므로 재시도를 멈추는 근거로 쓴다."""
        from selenium.webdriver.common.by import By
        for sel in (".MuiFormHelperText-root.Mui-error", ".Mui-error",
                    ".ant-form-item-explain-error", ".invalid-feedback",
                    ".error-message", "[class*='Toastify__toast-body']"):
            try:
                for e in driver.find_elements(By.CSS_SELECTOR, sel):
                    if e.is_displayed() and (e.text or "").strip():
                        return e.text.strip()[:80]
            except Exception:
                continue
        return ""

    def _open_login_page(self, driver) -> bool:
        """로그인 화면을 열고(=새로고침 포함) 폼이 그려질 때까지 기다린다.
        반환 True = '이미 로그인돼 있다'(로그인 화면이 우리를 튕겨냈다)."""
        from selenium.webdriver.support.ui import WebDriverWait

        # ⚠️ 순서 주의 — alert 을 '이동보다 먼저' 치운다.
        #    예전엔 _goto_login_page() 가 먼저였는데, 세션 만료 alert 이 떠 있으면
        #    그 안의 driver.get() 이 UnexpectedAlertPresentException 으로 터져
        #    login() 이 통째로 실패(=10분 백오프)했다. 정작 로그인 화면은 멀쩡한데
        #    '자동 로그인 실패'로 넘어가던 원인.
        self._pop_alert(driver)
        try:
            self._goto_login_page(driver)
        except Exception:               # 이동 도중 alert 이 튀어나온 경우 — 치우고 재시도
            self._pop_alert(driver, 1.0)
            self._goto_login_page(driver)
        self._pop_alert(driver, self.ALERT_SETTLE_SEC)   # 이동 뒤 늦게 뜨는 것까지
        try:                                # 로그인 폼이 그려질 때까지 대기
            WebDriverWait(driver, 20).until(
                lambda d: self._first_visible(d, self.PW_SELECTORS) is not None
                or not self._at_login_page(d))
        except Exception:
            pass
        return (not self._at_login_page(driver)
                and self._first_visible(driver, self.PW_SELECTORS) is None)

    def _fill_or_reload(self, driver) -> str:
        """폼을 채운다. 아직 안 그려졌으면 '새로고침 후 다시' 를 몇 번 더 해본다.
        반환: "ok"(채움) / "already"(그 사이 로그인돼 있었음) / "fail"(끝내 못 채움).

        왜 이렇게: 폼을 못 찾았다고 곧장 실패로 끝내면, 화면이 조금 늦게 그려졌을
        뿐인데도 백오프(수 분)를 타고 그만큼 수집이 멈춘다. 사람이라면 그냥
        새로고침 한 번 더 하고 진행한다 — 클릭(제출)은 안 하므로 계정도 안전하다."""
        for attempt in range(1, self.LOGIN_PAGE_RETRY + 1):
            if self._fill_login_form(driver):
                self.login_error = ""       # 앞선 시도의 사유는 지운다(해결됨)
                return "ok"
            if attempt >= self.LOGIN_PAGE_RETRY:
                return "fail"
            print(f"[{self.name}] 로그인 폼 준비 안 됨 — 새로고침 후 재시도 "
                  f"({attempt}/{self.LOGIN_PAGE_RETRY - 1}) · {self.login_error}")
            time.sleep(self.LOGIN_RELOAD_WAIT_SEC)
            try:
                if self._open_login_page(driver):
                    return "already"        # 새로고침해 보니 이미 로그인 상태
            except Exception as e:
                self.login_error = f"로그인 화면 새로고침 실패({type(e).__name__})"
        return "fail"

    def _submit_once(self, driver, i: int = 1):
        """폼을 채우고 '로그인'을 한 번 눌러 결과까지 지켜본다.

        반환 True  = 로그인됨(확인 완료)
             False = '다시 눌러선 안 되는' 실패 — 거부 alert·폼 오류문구·입력 불가
             None  = 판단 불가 — 눌렀는데 화면이 그대로다(거부 근거는 하나도 없음).
                     다시 누를지, 새로고침하고 처음부터 할지는 부르는 쪽이 정한다."""
        filled = self._fill_or_reload(driver)
        if filled == "already":
            print(f"[{self.name}] 새로고침해 보니 이미 로그인 상태 — 그대로 진행")
            self.login_error = ""
            return True
        if filled != "ok":
            print(f"[{self.name}] 로그인 입력 실패 — {self.login_error}")
            return False
        # 누르기 직전에 오버레이를 한 번 걷어낸다 — 공지 팝업이 '로그인' 버튼을
        # 덮고 있으면 클릭이 팝업에 먹혀 폼만 남고(=클릭이 씹힌 것처럼 보임)
        # 그대로 '넘어가지 못했습니다'로 끝난다.
        try:
            self.dismiss_popups(driver)
        except Exception:
            pass
        self._prepare_submit(driver)
        if not self._submit_login(driver):
            print(f"[{self.name}] 로그인 클릭 실패 — {self.login_error}")
            return False
        self.login_attempted = True         # 여기서부터는 사이트에 흔적이 남는다
        print(f"[{self.name}] '로그인' 클릭 {i}/{self.LOGIN_SUBMIT_RETRY} — 결과 대기")
        # ⚠️ 순서 주의 — 결과 alert 을 '기다리기보다 먼저' 읽는다.
        #    chromedriver 기본값(dismiss and notify)은 alert 이 떠 있는 동안
        #    들어온 첫 명령으로 그 alert 을 '닫아버리고' 예외를 낸다.
        #    예전엔 아래 WebDriverWait 안의 _at_login_page() 가 그 첫 명령이었고,
        #    거기서 예외를 삼켜(True 반환) 버려서 — 바비톡처럼 로그인 결과를
        #    alert 으로만 알려주는 사이트는 실패 사유가 통째로 사라졌다.
        #    그 결과 '클릭이 씹혔나 보다'로 오판해 재클릭 → 사이트의 연속 실패
        #    카운터를 우리 손으로 채워 계정이 잠기는 악순환이 돌았다.
        if self._note_alert(self._pop_alert(driver, self.POST_SUBMIT_ALERT_SEC)):
            return False                    # 거부 alert → 재클릭 금지
        # 로그인 '완료'를 확인할 때까지 이 화면을 떠나지 않는다.
        # (주소만 보지 않고 폼 잔류까지 본다 + 매 라운드 알림창/팝업을 치운다)
        if self._login_confirmed(driver, self.LOGIN_WAIT_SEC):
            # 통과했으면 도중에 기록해둔 알림(만료 안내 등)은 실패 사유가 아니다
            self.login_error = ""
            print(f"[{self.name}] 자동 로그인 성공(로그인 상태 확인됨)")
            return True
        if self._login_rejected:            # 확인 중 거부 alert → 재클릭 금지
            return False
        err = self._login_error_text(driver)
        if err:                             # 비번 오류 등 — 더 눌러도 잠기기만 한다
            self.login_error = err
            print(f"[{self.name}] 로그인 거부: {err}")
            return False
        return None                         # 거부 근거 없음 · 화면만 그대로

    def _do_login_flow(self, driver) -> bool:
        """공통 자동 로그인: 이동 → 입력(안 되면 새로고침 재시도) → 클릭(폴백)
        → 결과 확인 → 재클릭 → 그래도 화면이 그대로면 새로고침하고 처음부터."""
        self.login_error = ""
        self.login_attempted = False        # 아직 '제출'은 안 했다(짧은 백오프 판단용)
        self.login_stuck = False            # 거부인지 '화면만 그대로'인지 아직 모른다
        if self._open_login_page(driver):
            return True                     # 이미 로그인됨(로그인 페이지가 튕겨냄)

        # 계정이 비어 있으면 여기서 끊는다 — 빈 값을 폼에 쳐 봐야 실패하고,
        # 그 실패는 '아이디/비번 입력이 폼에 반영되지 않았습니다'로 나와서
        # 화면이 바뀐 것처럼 보인다(실측: 여신티켓 추가 직후 secrets.json 을
        # 못 받은 PC 에서 이 문구만 보고 사이트 개편을 의심했다).
        # 어느 PC 의 secrets.json 이 문제인지까지 적어야 바로 고칠 수 있다.
        if not (self.USER_ID and self.USER_PW):
            self.login_error = (
                f"secrets.json 에 '{self.key}' 계정이 없습니다 "
                f"(이 PC: {socket.gethostname()}) — exe 옆 secrets.json 이 있으면 "
                f"exe 안의 것보다 그게 먼저 읽힙니다")
            return False

        for r in range(self.LOGIN_RESET_RETRY + 1):
            if r:
                # 여기 오는 건 '거부당한 근거가 하나도 없는데 화면만 그대로'일 때뿐이다
                # (거부 alert·폼 오류문구는 _submit_once 가 이미 False 로 끊는다).
                # 곧 아이디/비번을 거절당한 게 아니라 클릭이 팝업에 먹혔거나 SPA 가
                # 반쯤 죽은 것 → 사람이 하듯 새로고침해 폼을 새로 그리고 다시 친다.
                # (예전엔 여기서 그냥 포기해 5분 30초를 통째로 쉬었다)
                print(f"[{self.name}] 로그인 화면 잔류 — 새로고침 후 처음부터 다시 "
                      f"({r}/{self.LOGIN_RESET_RETRY})")
                time.sleep(self.LOGIN_RELOAD_WAIT_SEC)
                try:
                    if self._open_login_page(driver):
                        print(f"[{self.name}] 새로고침해 보니 이미 로그인 상태 — 그대로 진행")
                        self.login_error = ""
                        return True
                except Exception as e:
                    self.login_error = f"로그인 화면 새로고침 실패({type(e).__name__})"
                    return False
                self.login_error = ""       # 앞 라운드 사유는 지운다(새로 판단한다)

            for i in range(1, self.LOGIN_SUBMIT_RETRY + 1):
                res = self._submit_once(driver, i)
                if res is not None:
                    return res
                if i < self.LOGIN_SUBMIT_RETRY:
                    time.sleep(2)           # 클릭이 씹힌 경우 → 재클릭

        # 여기까지 왔다 = 거부 alert 도 오류 문구도 없이 화면만 그대로.
        # 새로고침·재클릭을 다 써봤으니 남은 건 '탭 자체를 새로 여는' 것뿐이다
        # → Hub 가 이 표시를 보고 마지막으로 한 번 더 해준다(_recreate_tab).
        self.login_stuck = True
        self.login_error = (self.login_error
                            or "로그인 화면을 넘어가지 못했습니다(클릭 후에도 잔류)")
        return False

    def dismiss_popups(self, driver) -> None:
        """
        떠 있는 '오버레이(모달/알림/드로어)' 가 있을 때만, 그 컨테이너 내부의
        닫기(X) 버튼만 클릭한다. 오버레이가 없으면 아무것도 하지 않는다.
        → 페이지 본문/표 요소는 절대 클릭하지 않는다(읽기 전용 스크랩 보장).
        """
        from selenium.webdriver.common.by import By

        close_sels = self.POPUP_CLOSE_SELECTORS + self.EXTRA_POPUP_SELECTORS
        for _ in range(2):                       # 겹친 오버레이 대비 2회
            # 1) 실제로 떠 있는 오버레이 컨테이너만 수집
            roots = []
            for rsel in self.POPUP_ROOT_SELECTORS:
                try:
                    roots += [r for r in driver.find_elements(By.CSS_SELECTOR, rsel)
                              if r.is_displayed()]
                except Exception:
                    pass
            if not roots:
                return                           # 오버레이 없음 → 클릭 안 함

            clicked = False
            for root in roots:
                for sel in close_sels:           # 오버레이 '내부' 닫기 버튼만
                    try:
                        for el in root.find_elements(By.CSS_SELECTOR, sel):
                            if el.is_displayed():
                                try:
                                    el.click()
                                except Exception:
                                    driver.execute_script("arguments[0].click();", el)
                                clicked = True
                    except Exception:
                        pass
                for txt in self.POPUP_CLOSE_TEXTS:   # 오버레이 '내부' 텍스트만
                    try:
                        for el in root.find_elements(
                                By.XPATH, f".//*[normalize-space()='{txt}']"):
                            if el.is_displayed():
                                el.click()
                                clicked = True
                    except Exception:
                        pass
            if not clicked:
                return

    @abstractmethod
    def _scrape(self, driver) -> List[Consultation]:
        """LIST_URL 을 열어 상담 목록을 긁어 Consultation 리스트로 반환."""
        raise NotImplementedError

    # BrowserHub 진입점: 현재 탭에서 스크랩. 기본은 레거시 _scrape 위임.
    # 대시보드 채널은 dict 리스트를 반환하도록 override.
    def scrape(self, driver) -> list:
        return self._scrape(driver)

    # 시트 기록용(override): 스크랩 dict → 시트 행(list), 기록 후 서식 처리
    SHEET_TAB: str = ""
    SHEET_START: str = "A1"
    SHEET_CLEAR: str = ""
    # 같은 탭 안에 '본 목록과 다른 모양의 블록'을 하나 더 쓸 때 비울 범위들.
    # (예: 강남언니 탭의 Q&A 블록 M3:Q1000 — 본 목록 B3:K1000 과 안 겹친다)
    SHEET_CLEAR_EXTRA: tuple = ()
    # 사이트 화면에 잔액이 없어 스크랩할 수 없는 채널용 — 사람이 채널 탭의
    # 이 셀에 잔액을 적어두면 대시보드 '잔액' 열에 그대로 실어준다.
    # (스크랩으로 잔액을 얻는 채널은 header_cells['E1'] 을 쓰므로 빈 값으로 둔다)
    BALANCE_CELL: str = ""

    def to_sheet_rows(self, items: list) -> list:
        return []

    def extra_sheet_data(self, items: list) -> list:
        """같은 batch_update 에 함께 실을 추가 블록.
        [{"range": "M3", "values": [[...], ...]}, ...] 형태. 기본은 없음.
        ※ 쓰기 호출 수를 늘리지 않으려고 별도 update 가 아니라 batch 에 합친다."""
        return []

    def after_write(self, ws) -> None:
        pass

    # 대시보드 통합용: 각 미확인 건 → [이름, 내용, 시각, 연락처] (override)
    def dashboard_rows(self, items: list) -> list:
        return []

    def make_id(self, external_id: str) -> str:
        return f"{self.key}:{external_id}"


# ── 채널 정의 (URL/선택자는 실제 사이트에 맞게 채우기) ────────
@register
class BabitalkChannel(BaseChannel):
    key, name, color = "babitalk", "바비톡", "#FF6B9D"
    LOGIN_URL = "https://client.babitalk.com/login"
    LIST_URL = "https://client.babitalk.com/ask"
    USER_ID, USER_PW = account("babitalk")

    # 시트 매핑: /ask 테이블 → '바비톡' 탭 B~Q (16칸, 순서 동일)
    #   B CS현황 C 고객정보 D 연락처 E 이벤트명/의사명 F 유입경로 G 플랫폼종류
    #   H EID I 상담요청시각 J 부위/시술 K 고객코멘트 L 문자발송 M 상담신청단가
    #   N 소진 O CS메모 P 신청일시(날짜서식) Q 비고
    #
    # ⚠️ 표의 열 번호를 고정으로 쓰지 않는다 — 머리글 이름으로 찾는다.
    #    (2026-08 실측) 사이트가 '예약 관리' 열을 th8 자리에 새로 끼워 넣어 표가
    #    16칸 → 17칸이 되면서 그 뒤 열이 전부 한 칸씩 밀렸다. 고정 번호를 쓰던
    #    예전 코드는 CS메모(실제 td14) 대신 '소진'(td13, 금액)을 읽었고 —
    #    금액은 늘 값이 있으니 — 모든 행을 '메모 있음'으로 보고 걸러, 메모가
    #    비어 있는 신규를 한 건도 못 잡았다(수집 0건). 열이 또 늘어나도 버티도록
    #    매 수집마다 thead 를 읽어 매핑을 만든다.
    SHEET_TAB = "바비톡"
    SHEET_START = "B3"
    SHEET_CLEAR = "B3:Q1000"
    # 표의 데이터 행 셀렉터. ⚠️ 클래스 이름을 박아두지 않는다.
    #   (2026-09 실측) 사이트가 /ask 표를 MUI 에서 Tailwind + CSS모듈 자체
    #   컴포넌트로 갈아엎으면서 'tbody.MuiTableBody-root' 가 통째로 사라졌다.
    #   표는 16행 멀쩡히 그려지는데 이 셀렉터만 영영 안 잡혀, 로그인 확인(12초)과
    #   스크랩(20초) 대기를 다 쓰고 TimeoutException(빈 메시지)으로 끝났다
    #   → 매 사이클 '수집 실패(시간 초과)'. 화면에 표는 하나뿐이라 tbody tr 로
    #   충분하고, 다음 개편에서 클래스가 또 바뀌어도 버틴다.
    ROW_SEL = "tbody tr"
    N_COLS = 16                      # B~Q (시트 칸 수 — 표가 늘어도 이건 그대로)
    MIN_COLS = 14                    # 이보다 적으면 데이터행 아님(그룹행/빈행) → 스킵
    NAME_COL = 1                     # cols 내 '고객정보' 인덱스. 셀 첫 줄=국적(국기 라벨)
    DATE_COL = 14                    # cols 내 '신청일'(옛 '신청일시') 인덱스(→ 시트 P열)
    CSMEMO_COL = 13                  # cols 내 'CS메모' 인덱스(→ 시트 O열)
    # material-symbols 아이콘의 리거처 글자(아이콘인데 텍스트로 읽힌다) 제거.
    # CS현황 칸이 대표적: 실제 값 '확인'·'미내원' 사이에 화살표 아이콘 이름이 섞여
    # 시트 B열에 '확인 arrow_drop_down ... 미내원' 처럼 찍혔다.
    NOISE = {"arrow_right", "arrow_drop_down", "arrow_drop_up",
             "keyboard_arrow_right", "keyboard_arrow_left",
             "keyboard_arrow_down", "keyboard_arrow_up",
             "expand_more", "expand_less", "more_vert", "help"}
    _last_tdx: tuple = ()            # 직전 열 매핑(바뀔 때만 로그)

    # 시트 칸(B~Q) 순서대로의 머리글 이름. 공백을 지운 뒤 '앞부분 일치'로 찾는다
    # ('고객 코멘트 (클릭 시 전체보기)', 'EID help' 처럼 꼬리가 붙어 있어서).
    # 여기 없는 열(예: 새로 생긴 '예약 관리')은 시트에 넣지 않는다 → 기존 시트
    # 서식·수식·웹앱이 그대로 동작한다.
    # ⚠️ '신청일시' 가 아니라 '신청일' 로 찾는다 — 2026-09 개편에서 머리글이
    #    '신청일' 로 짧아졌다. 앞부분 일치라 옛 '신청일시' 화면에도 그대로 맞는다.
    #    'EID' 는 열 자체가 없어져(번호가 '이벤트명/의사명' 칸 첫 줄로 들어왔다)
    #    -1 = 시트 빈칸이 되므로, 아래 _split_eid 가 다시 갈라 넣는다.
    SHEET_COLS = ("CS현황", "고객 정보", "연락처", "이벤트명/의사명", "유입경로",
                  "플랫폼 종류", "EID", "상담요청시각", "부위/시술", "고객 코멘트",
                  "문자발송", "상담 신청 단가", "소진", "CS메모", "신청일", "비고")
    # 머리글을 못 읽었을 때 쓸 표 열 번호(2026-09 실측 17칸 화면 기준).
    #   0 CS현황 1 신청일 2 고객정보 3 연락처 4 유입경로 5 이벤트명/의사명
    #   6 플랫폼종류 7 예약관리 8 부위/시술 9 고객코멘트 10 상담요청시각
    #   11 상담신청단가 12 소진 13 비고 14 고객관리 15 문자발송 16 CS메모
    # (시트에 안 넣는 '예약관리'·'고객관리' 와 없어진 'EID'(-1)는 제외)
    FALLBACK_TD = (0, 2, 3, 5, 4, 6, -1, 10, 8, 9, 15, 11, 12, 16, 1, 13)
    EID_COL = 6                      # cols 내 'EID' 인덱스(→ 시트 H열)
    EVENT_COL = 3                    # cols 내 '이벤트명/의사명' 인덱스(→ 시트 E열)

    def is_logged_in(self, driver) -> bool:
        """현재 탭 기준 판별(네비게이션은 Hub가 수행). SPA 정착까지 대기."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        try:
            WebDriverWait(driver, 12).until(lambda d:
                "/login" in d.current_url
                or d.find_elements(By.CSS_SELECTOR, "input[placeholder='ID']")
                or d.find_elements(By.CSS_SELECTOR, self.ROW_SEL))
        except Exception:
            pass
        return ("/login" not in driver.current_url
                and not driver.find_elements(By.CSS_SELECTOR, "input[placeholder='ID']"))

    # 로그인 폼/버튼 셀렉터 — 공통부(BaseChannel)가 이 값으로 폼을 찾는다
    ID_SELECTORS = ("input.form-control[placeholder='ID']",
                    "input[placeholder='ID']",
                    "input[name='id']", "input[name='userId']",
                    "input[name='username']",
                    "form input[type='text']")
    PW_SELECTORS = ("input.form-control[type='password']",
                    "input[type='password']")
    # 세션이 만료된 채 /ask 를 열면 로드가 끝난 '뒤'(실측 약 0.3초 후)
    # '로그인 기한이 만료되었습니다. 다시 로그인해주세요.' alert 이 뜬다.
    # XHR 이 401 날 때마다 뜨므로 여러 개가 연달아 쌓이기도 한다 → 넉넉히 지켜본다.
    ALERT_SETTLE_SEC = 4.0

    # ── 바비톡은 '사람처럼' 한 번만 누른다 ────────────────────────────
    # 바비톡은 로그인 결과를 오직 JS alert 으로만 알려주고(폼에 오류 문구가 없다),
    # 실패가 5회 쌓이면 5분간 로그인을 막는다. 실측한 alert 문구:
    #   '잘못된 아이디 또는 비밀번호입니다.
    #    5회 이상 불일치 할 경우, 5분간 로그인이 제한됩니다.'
    # 예전엔 이 alert 을 읽지 못해 '클릭이 씹혔다'고 오판하고 한 번에 3연타 →
    # 두 사이클이면 5회를 넘겨 스스로 차단을 만들고, 차단 때문에 또 실패하는
    # 악순환에 빠졌다(비밀번호는 멀쩡한데도). 사람이 손으로 할 땐 한 번 누르고
    # 안 되면 몇 분 뒤 다시 누르므로 걸리지 않는다 → 그 방식을 그대로 따른다.
    LOGIN_SUBMIT_RETRY = 1       # 연타 금지: 한 사이클에 클릭 1회만
    LOGIN_TRY_PER_CYCLE = 1      # Hub 도 한 사이클에 login() 을 한 번만 부른다
                                 # (공통값 2 로 두면 '클릭 1회' 원칙이 Hub 에서 깨진다)
    # 눌렀는데 거부 alert 도 오류 문구도 없이 로그인 화면만 그대로일 때
    # (= 공지 팝업에 클릭이 먹혔거나 버튼이 끝내 활성화되지 않은 것) 새로고침하고
    # 처음부터 한 번 더. 예전엔 이 상황에서 곧장 5분 30초를 쉬어, 로그아웃되면
    # 사람이 손으로 로그인해 줄 때까지 수집이 계속 밀렸다.
    # 이걸 켜도 한 사이클 최대 제출은 2회 → 사이트의 '5회 연속 실패' 선 아래다.
    # (아이디/비번이 실제로 틀리면 첫 alert 에서 바로 멈추므로 2회까지 가지 않는다)
    LOGIN_RESET_RETRY = 1
    POST_SUBMIT_ALERT_SEC = 3.0  # 클릭 직후 결과 alert 을 먼저 읽는다
    # 클릭 뒤 '정말 로그인됐나' 를 지켜보는 시간. 로그인 직후 공지 팝업이 뜨고
    # SPA 가 화면을 새로 그리느라 전환이 늦다 → 넉넉히 본다(그동안 팝업은 계속 치움).
    LOGIN_WAIT_SEC = 25
    LOGIN_BACKOFF_SEC = 5.5 * 60  # 실패 시 5분 30초 쉬었다 재시도(차단 5분 + 여유)
    # 세션이 만료된 뒤 자동 로그인이 '클릭 후에도 로그인 화면 잔류'로 계속
    # 실패했다(사람이 손으로 하면 잘 된다). 새 탭을 열어도 프로필에 남은 만료
    # 토큰이 따라와 SPA 가 배경 요청을 계속 쏘고, 그때마다 뜨는 만료 알림이
    # 클릭을 먹는 것이 원인. → 마지막 시도만은 이 사이트 세션을 통째로 지우고
    # 로그아웃 상태에서 처음 로그인하듯 간다. 제출 횟수는 그대로(한 사이클 2회)라
    # 사이트의 '5회 연속 실패' 선에는 닿지 않는다.
    CLEAR_SESSION_ON_STUCK = True
    # 로그인 토큰은 client-api 도메인에서도 관리된다 → 같이 비운다.
    EXTRA_SESSION_ORIGINS = ["https://client-api.babitalk.com",
                             "https://babitalk.com"]

    def _logged_in_now(self, driver) -> bool:
        """대기 없는 즉답 판정 — is_logged_in() 과 같은 기준(주소 + 로그인 폼 잔류).

        폴링에 is_logged_in() 을 쓰면 그 안의 WebDriverWait(12초)가 매 라운드
        통째로 걸려 확인 시간을 다 잡아먹는다 → 여기선 기다리지 않고 즉답한다."""
        from selenium.webdriver.common.by import By
        try:
            if "/login" in (driver.current_url or ""):
                return False
            return not (driver.find_elements(By.CSS_SELECTOR, "input[placeholder='ID']")
                        or driver.find_elements(By.CSS_SELECTOR, "input[type='password']"))
        except Exception:
            return False        # alert 에 막힌 것 — 다음 라운드에서 치우고 다시 본다

    # 로그인 확인 직후 '세션이 저장될 틈'을 준다.
    #   (실측) 바비톡은 로그인 응답을 받고 화면을 먼저 넘긴 '뒤에' 토큰을 저장한다.
    #   화면이 넘어간 순간을 성공으로 보고 곧장 /ask 를 하드 로드하면, 저장이
    #   끝나기 전에 문서가 통째로 갈아엎여 토큰이 사라진다 → 다시 로그인 화면.
    LOGIN_SETTLE_SEC = 2.5
    # 로그인 뒤 목록(/ask)이 '정말' 로그인 상태로 열리는지 지켜보는 시간.
    LIST_VERIFY_SEC = 15
    # 목록에서 '로그인 상태'가 이만큼 연달아 유지돼야 성공으로 친다.
    #   /ask 를 열면 로그아웃이어도 잠깐은 로그인 화면이 아니다(SPA 가 /login 으로
    #   되돌리기 전). 한 번만 보고 판단하면 그 찰나를 성공으로 오판한다.
    LIST_VERIFY_STABLE = 4          # × LIST_VERIFY_POLL_SEC = 약 2.4초 유지
    LIST_VERIFY_POLL_SEC = 0.6
    # '거부 근거 없이 세션만 안 붙은' 실패의 대기시간(초).
    #   LOGIN_BACKOFF_SEC(5분 30초)은 '아이디/비번 5회 불일치 → 5분 차단'에 맞춘
    #   값이다. 여기 오는 실패는 거부 alert 이 없었다 = 사이트의 불일치 카운터가
    #   올라가지 않았다 → 5분 30초를 쉴 이유가 없다. 짧게 쉬고 다음 사이클에 다시
    #   한다(간헐적으로 성공하는 실패라 재시도 자체가 가장 효과적인 복구다).
    LOGIN_BACKOFF_STUCK_SEC = 60

    def login(self, driver) -> bool:
        """저장된 계정으로 자동 로그인(세션 만료 시 Hub 가 호출).
        채우고 → 한 번 누르고 → alert 으로 결과 확인 → '로그인됐다'가 확인될
        때까지 이 탭에서 지켜본다 → 마지막으로 목록까지 열어 세션을 확인한다.
        거부면 그대로 멈추고, Hub 가 LOGIN_BACKOFF_SEC(5분 30초) 뒤에 다시 부른다."""
        if not self._do_login_flow(driver):
            return False
        return self._verify_on_list(driver)

    def _verify_on_list(self, driver) -> bool:
        """로그인 직후 목록(/ask)까지 열어 '세션이 진짜 붙었는지' 확인한다.

        왜 필요한가(실측 — 바비톡 2026-09):
          _do_login_flow 의 성공 판정은 '로그인 화면을 벗어났고 비번칸이 없다'
          하나뿐이다. 그런데 바비톡은 로그인 응답 직후 화면부터 넘기고 토큰은
          그 뒤에 저장한다 → 넘어간 찰나를 성공으로 보고 곧바로 Hub 가 /ask 를
          하드 로드하면 토큰이 저장되기 전에 문서가 날아가 로그아웃으로 돌아온다.
          그 결과가 '로그인 후에도 목록이 미로그인 상태로 나옵니다' 였다.

        이 실패가 특히 나빴던 이유 — Hub.collect() 는 login() 이 True 를 주면
        '로그인은 됐다'고 믿는다. 그래서 세션을 지우고 새 탭에서 다시 하는
        복구 경로(login_stuck → _fresh_session_login)로 아예 들어가지 못한 채
        곧장 5분 30초 백오프를 탔고, 다음 사이클에도 똑같은 레이스가 반복돼
        스스로는 영영 못 빠져나왔다(사람이 손으로 로그인해 줘야 풀렸다).
        → 여기서 목록까지 확인해 '아니다'를 잡아내고 login_stuck 을 세워
          복구 경로로 넘긴다."""
        time.sleep(self.LOGIN_SETTLE_SEC)       # 토큰이 저장될 틈을 준다
        for attempt in (1, 2):                  # 이동이 alert 에 막히면 치우고 한 번 더
            try:
                load_page(driver, self.LIST_URL, tries=2, label=self.name)
                break
            except Exception as e:
                if attempt == 2:
                    self.login_stuck = True
                    self.login_error = f"로그인 뒤 목록 이동 실패({type(e).__name__})"
                    return False
                self._pop_alert(driver, 1.0)
        self._pop_alert(driver, self.ALERT_SETTLE_SEC)
        try:
            self.dismiss_popups(driver)
        except Exception:
            pass

        stable = 0
        end = time.monotonic() + self.LIST_VERIFY_SEC
        while True:
            self._pop_alert(driver)             # 401 마다 새로 뜨는 만료 안내를 치운다
            stable = stable + 1 if self._logged_in_now(driver) else 0
            if stable >= self.LIST_VERIFY_STABLE:
                self.login_error = ""
                print(f"[{self.name}] 목록까지 로그인 상태 확인 — 수집 진행")
                return True
            if time.monotonic() >= end:
                break
            time.sleep(self.LIST_VERIFY_POLL_SEC)

        # 로그인 화면은 넘어갔는데 목록은 로그아웃 = 세션이 붙지 않았다.
        # 거부 alert 이 없었으니 아이디/비번 문제가 아니다 → Hub 가 세션을 지우고
        # 새 탭에서 한 번 더 하게 한다(login_stuck).
        self.login_stuck = True
        self.login_error = ("로그인은 통과했지만 목록이 로그아웃 상태 "
                            f"— 세션이 저장되지 않았습니다 · {self._page_hint(driver)}")
        print(f"[{self.name}] {self.login_error}")
        return False


    @staticmethod
    def _memo_text(driver, td) -> str:
        """CS메모 셀에서 아이콘('+' add 등)만 뺀 '실제 메모 텍스트'를 반환.
        미작성(신규) 셀은 add 아이콘만 있어 ''(빈값)이 된다 → 이게 신규 판정 기준.

        ⚠️ 실제 DOM: 메모 텍스트도 '<button>' 안(<div>)에 들어있다.
           · 빈 셀:  <button><span class=material-symbols-rounded>add</span>…</button>
           · 메모有: <button><div>실제 메모…</div><span class=MuiTouchRipple/></button>
           예전엔 button 을 통째로 제거해서 메모 텍스트까지 날아가 '전부 신규'로
           오분류됐다. → button 은 남기고 '아이콘 span·ripple'만 제거한다."""
        try:
            txt = driver.execute_script(
                "var c=arguments[0].cloneNode(true);"
                "c.querySelectorAll('svg,[class*=material-symbols],"
                "[class*=material-icons],[class*=MuiTouchRipple],i')"
                ".forEach(function(e){e.remove();});"
                "return (c.textContent||'').trim();", td)
        except Exception:
            txt = td.get_attribute("textContent") or ""
        # 아이콘 잔여 리거처 토큰('add','+' 등) 제거 후 남는 순수 텍스트만
        return " ".join(t for t in (txt or "").split()
                        if t not in ("add", "+", "arrow_right", "note_add", "edit"))

    # 머리글에 같이 읽히는 아이콘 리거처(정렬 화살표·도움말 등).
    # 공백을 지우고 나면 이름에 눌어붙는다:
    #   '신청일 keyboard_arrow_up keyboard_arrow_down' → '신청일keyboard_arrow_up…'
    HEAD_ICONS = ("keyboard_arrow_up", "keyboard_arrow_down",
                  "keyboard_arrow_left", "keyboard_arrow_right",
                  "arrow_drop_up", "arrow_drop_down", "arrow_upward",
                  "arrow_downward", "unfold_more", "swap_vert",
                  "expand_more", "expand_less", "help")

    @classmethod
    def _norm_head(cls, s: str) -> str:
        """머리글 비교용 정규화 — 공백 제거 + 아이콘 글자 제거.

        (2026-09 실측) '신청일' 열이 정렬 가능해지면서 머리글이
        '신청일keyboard_arrow_upkeyboard_arrow_down' 으로 읽혔다. 아이콘을 떼지
        않으면 이름이 어디에도 매치되지 않아 열 매핑이 통째로 폴백으로 떨어지고,
        개편감지 지문도 매 사이클 흔들려 헛알림이 나간다."""
        t = re.sub(r"\s+", "", s or "")
        for w in cls.HEAD_ICONS:
            t = t.replace(w, "")
        return t

    def _td_index(self, driver) -> List[int]:
        """시트 칸(B~Q) 순서 → 실제 표의 td 번호. 머리글을 못 읽으면 FALLBACK_TD.

        사이트가 열을 끼워 넣어도(2026-08 '예약 관리') 이름으로 찾으므로 밀리지
        않는다. 이름을 못 찾은 칸은 -1(=시트에 빈칸)로 둔다."""
        from selenium.webdriver.common.by import By
        try:
            heads = [self._norm_head(t.text or t.get_attribute("textContent"))
                     for t in driver.find_elements(By.CSS_SELECTOR, "thead th")]
        except Exception:
            heads = []
        # 개편 감지용 지문 — 머리글이 늘거나 줄거나 순서가 바뀌면 알림이 간다.
        # ⚠️ 못 읽은 사이클(렌더 지연 등)에는 '갱신하지 않는다'. 빈 값으로 덮으면
        #    '머리글이 전부 없어졌다'는 오알림이 나간다. 진짜로 못 읽는 상황은
        #    아래 폴백 경고와 칸 모양 검사(_check_shapes)가 따로 잡는다.
        if [h for h in heads if h]:
            self.signature["표 머리글"] = [h for h in heads if h]
        idx = []
        for want in self.SHEET_COLS:
            w = self._norm_head(want)
            idx.append(next((i for i, h in enumerate(heads) if h.startswith(w)), -1))
        # 판정·식별에 꼭 필요한 세 칸을 못 찾았으면 머리글 해석 실패로 보고 폴백.
        # (여기서 CS메모를 엉뚱한 칸으로 잡으면 신규를 통째로 놓친다 — 실제 사고)
        if any(idx[k] < 0 for k in (self.NAME_COL, self.CSMEMO_COL, self.DATE_COL)):
            print(f"[{self.name}] 표 머리글을 못 읽음 → 기본 열 번호로 진행")
            return list(self.FALLBACK_TD)
        if tuple(idx) != self._last_tdx:
            self._last_tdx = tuple(idx)
            print(f"[{self.name}] 표 열 매핑: {idx}")
        return idx

    # ── 칸 모양 검사 ───────────────────────────────────────────
    # 머리글 매핑이 어긋났을 때(머리글 이름까지 바뀐 개편 등) '값의 생김새'로
    # 한 번 더 잡는다. 밀린 채로 시트를 덮어쓰면 되돌리기 어려우므로,
    # 어긋나면 수집을 실패시켜 시트를 지키고 텔레그램으로 사유를 알린다.
    #   (cols 인덱스, 사람이 읽는 이름, 판정 함수 이름)
    SHAPE_CHECKS = ((2, "연락처", "_looks_phone"),
                    (14, "신청일시", "_looks_datetime"))
    SHAPE_MIN_SAMPLES = 3        # 이만큼 값이 있어야 판정(행이 적으면 판정 보류)

    @staticmethod
    def _looks_phone(v: str) -> bool:
        # 마스킹된 번호(010-****-1234)도 통과하도록 '숫자 개수'로만 본다
        return len(re.sub("[^0-9]", "", v)) >= 6

    @staticmethod
    def _looks_datetime(v: str) -> bool:
        # 연도는 2자리('26-09-07')·4자리('2026-09-07') 둘 다 정상으로 본다
        # — 2026-09 개편으로 '신청일' 칸이 2자리 연도로 바뀌었다. 4자리만
        #   받으면 멀쩡한 화면을 '열이 밀렸다'고 오판해 수집을 실패시킨다.
        return bool(re.match(r"[0-9]{2}(?:[0-9]{2})?[-./][0-9]{1,2}[-./][0-9]{1,2}",
                             v.strip()))

    def _split_eid(self, cols: List[str]) -> None:
        """이벤트 번호를 '이벤트명/의사명' 칸에서 떼어 EID 칸(시트 H열)에 넣는다.

        (2026-09 개편) 독립된 'EID' 열이 사라지고 그 번호가 이벤트명 칸의
        첫 줄로 들어왔다: ['53608', '별성형외과 코성형'] → '53608 별성형외과 코성형'.
        그대로 두면 시트 H열(EID)은 영영 비고 E열(이벤트명)은 번호로 오염된다.
        · 의사상담처럼 번호가 없는 행('홍용택 대표원장')은 건드리지 않는다.
        · 이벤트명이 숫자로 시작하는 경우('3D 코성형')와 헷갈리지 않도록
          '4자리 이상 숫자만으로 된 첫 낱말' 일 때만 뗀다.
        · EID 열이 살아 있는(옛) 화면에서는 이미 값이 있으므로 아무 일도 안 한다."""
        if cols[self.EID_COL].strip():
            return
        head, _, rest = cols[self.EVENT_COL].strip().partition(" ")
        if rest.strip() and head.isdigit() and len(head) >= 4:
            cols[self.EID_COL], cols[self.EVENT_COL] = head, rest.strip()

    def _check_shapes(self, rows: List[List[str]]) -> None:
        """수집 대상 여부와 무관하게 '모든 데이터 행'을 놓고 칸이 밀렸는지 본다.
        절반 넘게 모양이 어긋나면 예외 → Hub/러너가 시트를 건드리지 않는다."""
        for ci, label, fname in self.SHAPE_CHECKS:
            vals = [r[ci].strip() for r in rows if ci < len(r) and r[ci].strip()]
            if len(vals) < self.SHAPE_MIN_SAMPLES:
                continue
            ok = sum(1 for v in vals if getattr(self, fname)(v))
            if ok * 2 <= len(vals):          # 절반 이하만 정상 = 밀린 것으로 본다
                raise RuntimeError(
                    f"표의 '{label}' 칸 내용이 예상과 다릅니다"
                    f"({len(vals)}건 중 {ok}건만 정상, 예: {vals[0][:30]!r}) · "
                    f"사이트 열 구성이 바뀐 것 같습니다. 시트는 건드리지 않았습니다.")

    def scrape(self, driver) -> List[dict]:
        """/ask 테이블에서 CS메모(O열) 비어있는 신규(=CS 미확인)만 B~Q로 추출. 실패 시 예외."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        WebDriverWait(driver, 20).until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, self.ROW_SEL)))
        time.sleep(1.2)

        tdx = self._td_index(driver)            # 시트 칸 → 표 td 번호
        rows = driver.find_elements(By.CSS_SELECTOR, self.ROW_SEL)
        out, all_rows = [], []                  # all_rows: 모양 검사·행 지문용(전체)
        for row in rows:
            tds = row.find_elements(By.TAG_NAME, "td")
            if len(tds) < self.MIN_COLS:        # 데이터 행이 아니면(빈행/그룹행) 스킵
                continue
            cols = []
            for si, ti in enumerate(tdx):       # 셀이 모자라도 빈칸으로 안전 처리
                if 0 <= ti < len(tds):
                    # 줄 나눔을 지켜 읽는다 — 고객정보 칸의 [국적, 이름] 분리가
                    # 여기에 걸려 있어, 붙어서 읽히면 이름에 국적이 남는다.
                    lines = [l for l in _cell_lines_dom(driver, tds[ti])
                             if l not in self.NOISE]
                    # 고객정보 셀은 [국적, 이름] 두 줄(국기 라벨 '대한민국' 등이 첫 줄).
                    # 첫 줄(국적)을 떼고 이름만 남긴다 — 국적이 무엇이든(외국인 포함) 동작.
                    if si == self.NAME_COL and len(lines) >= 2:
                        lines = lines[1:]
                    cols.append(" ".join(lines))
                else:
                    cols.append("")
            self._split_eid(cols)
            # 실데이터 아닌 빈 행(고객정보·이벤트명 둘 다 없음) → 스킵
            if not cols[1].strip() and not cols[3].strip():
                continue
            all_rows.append(cols)               # 걸러지기 전 '표에 보인 모든 행'
            # CS메모칸: 미작성(신규)이면 '+' 버튼만 있으므로, 버튼/아이콘을 뺀
            # '실제 메모 텍스트'로 다시 채워 판정·기록한다(시트 O열도 깨끗해짐).
            memo_td = tdx[self.CSMEMO_COL]
            if not (0 <= memo_td < len(tds)):
                continue                        # 메모칸이 없으면 신규 여부를 판정할 수 없다
            cols[self.CSMEMO_COL] = self._memo_text(driver, tds[memo_td])
            # 신규 = CS메모 비어있음(=CS 미확인). 실제 메모 있으면 제외.
            if cols[self.CSMEMO_COL].strip():
                continue
            out.append({"cols": cols})

        # 걸러진 뒤가 아니라 '표에 보인 전부'로 검사한다 — 이번 사고처럼 전부
        # 걸러져 0건이 되면, 결과만 봐서는 밀렸는지 한가한지 구분할 수 없다.
        self._check_shapes(all_rows)
        self.row_keys = [f"{c[1]}|{c[14]}" for c in all_rows]

        # 충전잔액(E1) — money-box-container(고정 클래스)의 '원' 금액.
        # ※ 사이드바가 접혀 화면에 안 보이면 .text 가 빈 값이라, textContent(숨김 여부
        #   무관)로 읽고 정규식으로 금액 추출. 못 잡으면 이전 값 유지(빈 값으로 안 덮음).
        try:
            from selenium.webdriver.support.ui import WebDriverWait
            def _bal(d):
                for b in d.find_elements(By.CSS_SELECTOR, "[class*='money-box-container']"):
                    t = b.get_attribute("textContent") or ""
                    m = re.search(r"[\d][\d,]*\s*원", t)
                    if m:
                        return m.group(0).strip()
                return None
            v = WebDriverWait(driver, 8).until(_bal)
            if v:
                self.header_cells["E1"] = v
        except Exception:
            pass
        return out

    def to_sheet_rows(self, items: list) -> list:
        rows = []
        for it in items:
            c = list(it["cols"])
            c[self.DATE_COL] = _to_sheet_date(c[self.DATE_COL])   # 신청일시 → 날짜값
            rows.append(c)
        return rows

    def dashboard_rows(self, items: list) -> list:
        # [이름=고객정보, 내용=이벤트명, 시각=신청일시, 연락처]
        return [[it["cols"][1], it["cols"][3],
                 _to_sheet_date(it["cols"][14]), it["cols"][2]] for it in items]

    def after_write(self, ws) -> None:
        # 헤더 마지막에 신청일시/비고 추가 + P열(신청일시) 날짜 표시서식
        ws.update(values=[["신청일시", "비고"]], range_name="P2")
        ws.format("P3:P1000", {"numberFormat": {"type": "DATE_TIME",
                                                "pattern": "yyyy-mm-dd hh:mm"}})

    def _scrape(self, driver):
        return []


@register
class GangnamUnniChannel(BaseChannel):
    key, name, color = "gangnamunni", "강남언니", "#00B5A0"
    LOGIN_URL = "https://partner.gangnamunni.com/login"
    LIST_URL = "https://partner.gangnamunni.com/consultation"
    USER_ID, USER_PW = account("gangnamunni")

    # 시트 매핑 (강남언니 탭: B신청일시 C고객정보 D연락처 E상담경로
    #            F결제상담상태 G시술일정 H집도의 I메모 J문자)
    SHEET_TAB = "강남언니"
    SHEET_START = "B3"
    SHEET_CLEAR = "B3:K1000"
    TARGET_STATUS = "신규상담"
    NOISE = {"채팅창으로 이동", "내원일 입력", "시술일 입력",
             "내원예약취소", "시술예정", "내원예약"}

    # ── Q&A(이벤트 문의) ──────────────────────────────────────
    # 상담목록과 같은 파트너 사이트의 별도 페이지. '답변 상태 = 미답변' 만 미확인으로 본다.
    # 시트는 같은 '강남언니' 탭을 쓰되, 상담 블록(B3:K1000)과 절대 겹치지 않는
    # M열 이후에 별도 블록으로 적는다. → 기존 시트/수식/Code.gs 와 충돌 없음.
    #   (M열이 이미 쓰이고 있다면 아래 3개 상수만 다른 열로 바꾸면 된다)
    QNA_URL = "https://partner.gangnamunni.com/service-offer/qna"
    QNA_UNANSWERED = "미답변"
    QNA_START = "M3"
    QNA_CLEAR = "M3:Q1000"
    QNA_HEADER_CELL = "M2"
    QNA_HEADERS = ["작성일", "이벤트id", "이벤트명", "내용", "답변상태"]
    # 내용 칸에 같이 들어오는 버튼 라벨(질문 본문이 아님)
    QNA_NOISE = {"답변달기", "답변하기", "답변수정", "답변 달기"}
    # 대시보드 '내용' 앞에 붙는 표식. Index.html 이 이걸로 Q&A 행을 구분한다.
    QNA_MARK = "[Q&A] "

    # ── 채팅상담 ──────────────────────────────────────────────
    # 매 사이클 상담목록 → Q&A → 채팅 순으로 다 본다.
    # (예전엔 사이드바 뱃지 숫자로 걸렀는데, 사이트에서 그 뱃지가 없어지면서
    #  채팅 수집이 조용히 꺼져 있었다 — scrape() 아래쪽 주석 참고)
    CHAT_URL = "https://partner.gangnamunni.com/chats-new"
    # '답변안한 메시지' 체크박스. 띄어쓰기 변동에 대비해 공백을 지우고 앞부분만 본다.
    CHAT_FILTER = "답변안한"
    # 대시보드 '내용' 앞에 붙는 표식(Q&A 와 같은 방식) — Index.html 이 이걸로 구분한다.
    CHAT_MARK = "[채팅] "
    # 카드 안에 같이 잡히는 상태 꼬리표(이름·본문이 아님)
    CHAT_TAGS = {"대기", "진행", "완료", "예약완료", "예약 완료", "상담완료", "상담 완료"}
    # 시트 블록: 같은 '강남언니' 탭의 S열 이후. 상담(B3:K1000)·Q&A(M3:Q1000) 와 안 겹친다.
    CHAT_START = "S3"
    CHAT_CLEAR = "S3:W1000"
    CHAT_HEADER_CELL = "S2"
    CHAT_HEADERS = ["시각", "이름", "연락처", "내용", "상태"]
    # 부가 블록은 매 사이클 통째로 비우고 다시 쓴다(지난 사이클 잔재 방지)
    SHEET_CLEAR_EXTRA = (QNA_CLEAR, CHAT_CLEAR)

    # ── 메모칸 자동입력 걸러내기 ──────────────────────────────
    # (2026-08 실측) 강남언니가 상담 메모칸을 시스템 텍스트로 미리 채우도록
    # 바꿨다. '메모하기' 버튼만 있던 빈 칸이 이제 이렇게 보인다:
    #     희망일1: 2026/09/07 09:00
    #     희망일2: 2026/09/07 09:30
    #     [선택한 옵션]
    #     별성형외과_루나코주사 이벤트
    #     옵션가: ₩1,089,000
    # → '메모칸에 글자가 있으면 CS가 본 것' 이라는 판정이 모든 행에 걸려
    #   신규가 계속 0건이 됐다(바비톡 열 밀림과 같은 조용한 오작동).
    # 사람이 쓴 메모는 항상 이 자동 줄들 사이/위에 섞여 들어오므로,
    # 자동 줄만 걷어내고 남은 게 있으면 '처리됨' 으로 본다.
    # ⚠️ 콜론을 '있어도 되고 없어도 되게' 둔다 — 콜론이 필수였을 때는 사이트가
    #    '희망일1 2026/09/07 09:00' 처럼 콜론 없이 찍기만 해도 이 줄이 사람 메모로
    #    인정돼, 아무도 손대지 않은 신규 행이 통째로 '처리됨' 으로 빠졌다.
    #    '희망일 변경 요청' 같은 사람 메모까지 같이 걷힐 수 있지만, 그때는 행이
    #    미확인에 남는(=눈에 보이는) 방향으로 틀리므로 이쪽이 안전하다.
    # '옵션가:' 는 원래 MEMO_AUTO_TAIL 아래에 있어 안 걸러도 됐지만, 꼬리 판정이
    # 깨졌을 때를 대비한 2차 방어로 같이 둔다.
    _RE_MEMO_AUTO = re.compile(
        r"^(희망일\s*\d*\s*[:：]?|옵션가\s*[:：]?|메모하기$)")
    MEMO_AUTO_TAIL = "[선택한 옵션]"     # 이 줄부터 끝까지는 이벤트명·옵션가(자동)
    # ⚠️ '… (2026.09.22 23:34 - 시스템 기록)' 형태의 자동 기록은 예전엔 여기서
    #    같이 걷어냈다. 그런데 '[예약취소] 일정에 맞출 수 없어요 (… - 시스템 기록)'
    #    처럼 고객 취소 사유가 이 형식으로 남는데, 그 줄까지 지우면 메모칸이 빈
    #    것으로 읽혀 취소된 건이 미확인 목록에 계속 떠 있었다(2026-09 실측).
    #    → 메모칸에 이 기록이 남아 있으면 '확인된 건' 으로 본다.
    #    희망일·[선택한 옵션] 은 신규 행에도 항상 자동으로 붙으므로 그대로 걷어낸다
    #    (안 걷어내면 전 행이 '처리됨' 이 되어 신규가 0건이 된다 — 위 주석 참고).

    # 이 상태의 행은 메모가 비어 있어도 미상담으로 세지 않는다.
    # '내원안함' = 예약이 이미 취소·무산된 건이라 CS 가 응대할 대상이 아니다
    # (메모칸에는 시스템이 남긴 '[예약취소] …' 기록만 있는 경우가 많다).
    # 비교 전에 공백을 지우므로 '내원 안함' 처럼 띄어쓰기가 바뀌어도 걸린다.
    SKIP_STATUS = {"내원안함"}

    _RE_CHAT_PHONE = re.compile(r"01[016-9][-\s]?\d{3,4}[-\s]?\d{4}")
    _RE_CHAT_WHEN = re.compile(
        r"(오늘|어제|그제|그저께|오전|오후)|\d{1,2}:\d{2}"
        r"|\d{2,4}[.\-/]\s?\d{1,2}[.\-/]\s?\d{1,2}")
    # 채팅 카드 미리보기의 보낸 사람 — '나 : …' = 병원(우리)이 마지막에 보냄.
    # 고객이 보낸 건 '고객 : …' 으로 찍힌다.
    _RE_CHAT_MINE = re.compile(r"^\s*나\s*[:：]")

    def is_logged_in(self, driver) -> bool:
        """현재 탭 기준 판별(네비게이션은 Hub가 이미 함). SPA 정착까지 대기."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        try:
            WebDriverWait(driver, 12).until(lambda d:
                "/login" in d.current_url
                or d.find_elements(By.ID, "loginId")
                or d.find_elements(
                    By.CSS_SELECTOR, "tbody.ant-table-tbody tr.ant-table-row"))
        except Exception:
            pass
        return ("/login" not in driver.current_url
                and not driver.find_elements(By.ID, "loginId"))

    # 로그인 폼(login_gangnamunni.py 에서 확인) — 공통부가 이 값으로 폼을 찾는다.
    # emotion 해시 클래스가 전역이라 폼 행 div가 아닌 '로그인' span 을 가진
    # submit 버튼을 먼저 노린다(EXTRA_LOGIN_BUTTONS = 최우선 후보).
    ID_SELECTORS = ("#loginId", "input[name='loginId']")
    PW_SELECTORS = ("#loginPw", "input[type='password']")
    EXTRA_LOGIN_BUTTONS = (
        ("xpath", "//button[@type='submit'][.//span[text()='로그인']]"),
    )
    FILL_WITH_KEYS = True       # 기존 동작 유지(실제 키 입력이 검증된 방식)
    FILL_PAUSE_SEC = 1.5        # 기존 흐름의 느린 입력 페이스 유지(봇 탐지 완화)
    # 같은 화면에 '로그인'을 3연타(기본값)하던 것을 1회로 줄이고, 대신 새로고침해
    # 폼을 새로 그린 뒤 다시 치는 라운드를 준다.
    # 여기 오는 실패는 거부 근거가 하나도 없는 경우뿐이라(_do_login_flow 주석)
    # 버튼을 더 눌러도 같은 화면만 나온다 — 실제로 이 채널은 새로고침을 한 번도
    # 안 하고 3연타 후 곧장 10분을 쉬어서, 로그아웃되면 사람이 손댈 때까지
    # 수집이 계속 밀렸다. 바비톡이 v1.0.16 에서 받은 처방과 같다.
    # 한 사이클 최대 제출: 2회(새로고침 라운드) + 1회(새 탭) = 3회 — 기존 3연타와 동일.
    LOGIN_SUBMIT_RETRY = 1
    LOGIN_RESET_RETRY = 1

    def login(self, driver) -> bool:
        """저장된 계정으로 자동 로그인 — 클릭 단계는 BaseChannel 공통부가 처리
        (버튼 활성화 대기 · 클릭 폴백 · 재클릭)."""
        return self._do_login_flow(driver)

    def _set_page_size(self, driver, size: str = "100") -> None:
        """페이지당 표시 개수를 size로 변경(기본 10 → 100). ant-dropdown-trigger 사용.
        실패해도 기본 개수로 진행(예외 안 냄)."""
        from selenium.webdriver.common.by import By
        try:
            trigger = None
            for b in driver.find_elements(By.CSS_SELECTOR, "button.ant-dropdown-trigger"):
                if b.is_displayed() and b.text.strip() in ("10", "25", "50", "100"):
                    trigger = b
                    break
            if not trigger or trigger.text.strip() == size:
                return
            driver.execute_script("arguments[0].scrollIntoView({block:'center'})", trigger)
            trigger.click()
            time.sleep(1)
            for i in driver.find_elements(By.CSS_SELECTOR, ".ant-dropdown-menu-item"):
                if i.is_displayed() and i.text.strip() == size:
                    driver.execute_script("arguments[0].click();", i)
                    break
            time.sleep(2)      # 재조회 대기
        except Exception:
            pass

    def _human_memo(self, driver, td) -> str:
        """메모칸(td#8)에서 '모든 행에 늘 붙는 자동입력'만 걷어내고 남은 내용을 돌려준다.

        걷어내는 것(신규 행에도 항상 들어있어 판정에 쓸 수 없는 값):
          · '희망일1: …' 같은 희망 예약일 줄
          · '[선택한 옵션]' 아래의 이벤트명·옵션가 블록(항상 맨 끝에 붙는다)
          · 빈 칸일 때 뜨는 '메모하기' 버튼 라벨

        남기는 것:
          · CS가 직접 쓴 메모
          · '[예약취소] … (2026.09.22 23:34 - 시스템 기록)' 같은 상태 변경 기록.
            이건 실제로 무슨 일이 있었을 때만 찍히므로(신규 행엔 없다) 남아 있으면
            이미 확인·정리된 건으로 본다.

        남은 게 있으면 → 신규(미확인)에서 제외한다."""
        out = []
        for line in _cell_lines_dom(driver, td):
            # ⚠️ 완전일치가 아니라 startswith — '[선택한 옵션] 루나코주사 이벤트'
            #    처럼 꼬리표와 이벤트명이 한 줄로 붙어 오면 완전일치는 못 끊고,
            #    이벤트명이 사람 메모로 인정돼 신규 행이 빠진다.
            if line.strip().startswith(self.MEMO_AUTO_TAIL):
                break                            # 이 아래는 전부 자동 블록
            if self._RE_MEMO_AUTO.match(line):
                continue
            if line.strip():
                out.append(line.strip())
        return " ".join(out)

    def scrape(self, driver) -> List[dict]:
        """/consultation 테이블에서 사람이 쓴 메모가 없는 신규(=CS 미확인)만. 실패 시 예외."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        # 목록 로딩 대기 — 못 뜨면 예외가 올라가 Hub→러너가 시트를 건드리지 않음
        WebDriverWait(driver, 20).until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, "tbody.ant-table-tbody tr.ant-table-row")))
        # 기본 10건만 봄(100건은 느려서 되돌림). 새 상담은 최신순 맨 위에 떠서 잡힘.
        # 필요시 self._set_page_size(driver, "100") 로 확대 가능.
        time.sleep(1.2)

        # ── 개편 감지용 지문 ─────────────────────────────────
        # 상담표 머리글 + 사이드바 메뉴 이름. 메뉴가 사라지거나 이름이 바뀌면
        # (이번 '채팅상담 뱃지 삭제' 같은 개편) 그날 바로 알림이 간다.
        # ⚠️ 빈 값이면 갱신하지 않는다 — 못 읽은 사이클에 '전부 없어졌다'는
        #    오알림이 나가는 것을 막는다(바비톡 쪽과 같은 이유).
        _heads = [re.sub("[ .]+", "", t.get_attribute("textContent") or "")
                  for t in driver.find_elements(
                      By.CSS_SELECTOR, "thead.ant-table-thead th")
                  if (t.get_attribute("textContent") or "").strip()]
        if _heads:
            self.signature["상담표 머리글"] = _heads
        try:
            # ⚠️ 숫자가 든 줄은 뺀다 — 사이드바 맨 위 잔액('1,911,070 원')이나
            #    뱃지 숫자가 섞이면 값이 바뀔 때마다 '메뉴가 바뀌었다'고 오알림이
            #    간다. 메뉴 이름에는 숫자가 없다.
            _menu = driver.execute_script(
                "var a=document.querySelector('aside')||document.querySelector('nav');"
                "if(!a) return [];"
                "return (a.innerText||'').split(String.fromCharCode(10))"
                "  .map(function(x){return x.trim();})"
                "  .filter(function(x){return x && x.length<20"
                "                       && !/[0-9]/.test(x);});") or []
            if _menu:
                self.signature["사이드바 메뉴"] = _menu
        except Exception:
            pass

        rows = driver.find_elements(
            By.CSS_SELECTOR,
            "tbody.ant-table-tbody tr.ant-table-row.ant-table-row-level-0")
        # 표에 보인 모든 행의 지문(신규 여부와 무관) — '새 행은 들어오는데
        # 수집은 계속 0건' 을 러너가 알아채는 데 쓴다(check_silent_zero).
        self.row_keys = [k for k in
                         (r.get_attribute("data-row-key") for r in rows) if k]
        out = []
        for row in rows:
            tds = row.find_elements(By.TAG_NAME, "td")
            if len(tds) < 9:                     # 메모(td#8)까지 필요
                continue
            # 신규 = 메모칸에 '사람이 쓴 메모'가 아직 없는 상태.
            #   시스템 자동입력(희망일·선택한 옵션·예약취소 기록)은 빼고 본다.
            #   → _human_memo 주석 참고. 안 그러면 전 행이 '처리됨' 이 된다.
            # ⚠️ 셀 글자는 반드시 _cell_lines_dom 으로 읽는다(2026-10 실측).
            #    셀레니움 .text 는 '화면에 보이는 글자'만 돌려줘서, 표가 창 아래로
            #    잘린 행(위 2행 빼고 전부)은 모든 칸이 '' 로 읽혔다. 그러면 메모칸도
            #    빈 것으로 보여 이미 메모가 있는 행까지 이름·내용 없는 빈 행으로
            #    미확인에 올라갔다.
            memo = self._human_memo(driver, tds[8])
            if memo:                             # 사람이 쓴 메모가 있으면 → 제외
                continue
            # 상태 칸은 '전화/채팅완료 ▶ 내원완료 ▶ 시술예약취소' 처럼 지나온
            # 단계가 누적돼 보인다.
            #   · 판정(SKIP_STATUS)은 지금까지와 똑같이 '첫 줄 완전일치' 로 둔다.
            #     취소 라벨을 칸 전체 부분일치로 걸러보려 했지만, NOISE 목록에
            #     '내원예약취소' 가 이미 '버튼 라벨' 로 등록돼 있다 — 이 문자열이
            #     상태 칸에서도 버튼으로 뜨면 살아있는 행이 전부 빠진다(조용한 0건).
            #     상태 칸 원문을 확인하기 전에는 판정에 쓰지 않는다.
            #   · 대신 시트 F열에는 칸 전체를 적어 둔다. 실제 신규 상담이 들어왔을
            #     때 F열만 보면 각 단계가 어떤 문자열로 오는지 알 수 있고, 그때
            #     근거를 갖고 판정 기준을 정하면 된다. 판정에는 영향이 없다.
            status_lines = _cell_lines_dom(driver, tds[4])
            status = (status_lines or [""])[0]            # 판정용(기존과 동일)
            if status.replace(" ", "") in self.SKIP_STATUS:   # 내원안함 등 → 제외
                continue

            applied = " ".join(_cell_lines_dom(driver, tds[0]))
            try:
                name = " ".join(_cell_lines_dom(driver, row.find_element(
                    By.CSS_SELECTOR, "[data-testid='consultation-txt-name']")))
            except Exception:
                name = ""
            info = _cell_lines_dom(driver, tds[1])
            birth = info[-1] if info else ""              # 예: '여 / 2007'
            customer = f"{name} ({birth})" if name else birth
            contact = (_cell_lines_dom(driver, tds[2]) or [""])[0]
            route = " / ".join(l for l in _cell_lines_dom(driver, tds[3])
                               if l not in self.NOISE)
            sisul = " ".join(l for l in _cell_lines_dom(driver, tds[6])
                             if l not in self.NOISE) \
                if len(tds) > 6 else ""
            doctor = " ".join(_cell_lines_dom(driver, tds[7])) if len(tds) > 7 else ""
            sms = " ".join(_cell_lines_dom(driver, tds[9])) if len(tds) > 9 else ""

            out.append({"kind": "consult",
                        "applied": applied, "customer": customer,
                        "contact": contact, "route": route,
                        # 시트 F열: 단계 전체(판정에는 status 첫 줄만 쓴다)
                        "status": " / ".join(status_lines),
                        "sisul": sisul, "doctor": doctor, "memo": memo, "sms": sms,
                        "row_key": row.get_attribute("data-row-key")})

        # 충전잔액(E1) + 노출 잔여기간(F1) — css 해시 대신 안정 클래스로.
        # .text(보이는 텍스트)가 비면 textContent(숨김 무관)로 폴백. 못 잡으면 이전 값 유지.
        def _txt(el):
            return (el.text or el.get_attribute("textContent") or "").strip()
        e1_ok = False
        try:
            v = _txt(driver.find_element(
                By.CSS_SELECTOR,
                "span.ant-typography-ellipsis-single-line.flex-1.text-left"))
            if v:
                self.header_cells["E1"] = v
                e1_ok = True
        except Exception:
            pass
        # F1('약 6일 후 미노출')은 잔액이 임계 아래로 떨어져야 화면에 뜨는 경고다.
        # 충전해서 문구가 사라졌는데 이전 값을 그대로 두면 시트·대시보드에 유령
        # 문구가 계속 걸린다 → '없음'도 값으로 보고 지운다. 다만 페이지 자체를
        # 못 읽은 사이클(E1도 실패)에 지우면 멀쩡한 값을 날리므로 E1 을 읽었을 때만.
        try:
            v = _txt(driver.find_element(
                By.XPATH, "//span[contains(@class,'ant-typography') "
                          "and contains(@class,'!text-white')]"))
        except Exception:
            v = ""
        if v:
            self.header_cells["F1"] = v
        elif e1_ok:
            self.header_cells["F1"] = ""

        # ── Q&A(미답변)도 같은 탭에서 이어서 수집 ────────────────
        # 잔액(E1/F1)은 위에서 이미 읽었으므로 이제 페이지를 옮겨도 안전하다.
        # Q&A 쪽이 깨져도 상담목록 결과는 살린다(전체를 실패로 만들지 않음).
        # 다음 사이클에 BrowserHub 가 LIST_URL 로 다시 이동시키므로 되돌릴 필요 없음.
        try:
            out.extend(self.scrape_qna(driver))
        except Exception as e:
            print(f"[{self.name}] Q&A 수집 건너뜀: {classify_error(e).detail}")

        # ── 채팅상담: 매 사이클 확인 ──────────────────────────────
        # 예전엔 사이드바 '채팅상담' 뒤 뱃지 숫자가 1 이상일 때만 /chats-new 를
        # 열었다(페이지 이동 1번 절약). 그런데 (2026-08 실측) 사이트 개편으로
        # 채팅상담 메뉴에서 숫자 뱃지가 사라졌다 — 남아 있는 뱃지는 '알림'의
        # 것(ant-badge-dot, title=미확인 알림 수)이고 채팅과 무관하다.
        # → 뱃지가 늘 0 으로 읽혀 채팅 수집이 통째로 꺼져 있었다.
        # 이제 뱃지를 보지 않고 상담목록 · Q&A · 채팅 셋을 매번 다 본다.
        # (여기가 마지막이라 탭이 /chats-new 에 남지만, 다음 사이클에 Hub 가
        #  LIST_URL 로 다시 열므로 되돌릴 필요 없다)
        try:
            out.extend(self.scrape_chats(driver))
        except Exception as e:
            print(f"[{self.name}] 채팅상담 수집 건너뜀: {classify_error(e).detail}")
        return out

    # ── 채팅상담 페이지 ────────────────────────────────────────
    def _check_unanswered(self, driver) -> bool:
        """'답변안한 메시지' 체크박스를 TRUE 로 만든다(이미 켜져 있으면 그대로).

        이 필터가 안 걸리면 전체 대화(수백 건)가 딸려오므로, 실패하면 False 를
        돌려 호출부가 채팅 수집 자체를 포기하게 한다."""
        from selenium.webdriver.common.by import By

        def labeled(el):
            """el 위쪽 4단계 안에 '답변안한' 글자가 있는 조상을 반환."""
            node = el
            for _ in range(4):
                try:
                    node = node.find_element(By.XPATH, "..")
                except Exception:
                    return None
                if self.CHAT_FILTER in (node.text or "").replace(" ", ""):
                    return node
            return None

        box = wrap = None
        for b in driver.find_elements(By.CSS_SELECTOR, "input[type='checkbox']"):
            w = labeled(b)
            if w is not None:
                box, wrap = b, w
                break

        # 커스텀 체크박스(input 없음 / input 은 숨고 겉모양만 바뀜)도 있으므로
        # input.checked 하나만 믿지 않고 aria-checked · 'checked' 클래스까지 본다.
        # ⚠️ (2026-10 실측) 예전엔 input 을 못 찾으면 상태 확인 없이 글자를
        #    눌렀다 → 이미 켜져 있던 필터가 '꺼지고' 전체 대화가 미확인으로
        #    쏟아졌다(우리가 마지막에 답한 '나 : …' 대화 10건).
        def is_on() -> Optional[bool]:
            try:
                return driver.execute_script("""
                  const KEY = arguments[0], box = arguments[1];
                  const on = e => !!e && (
                    e.checked === true ||
                    e.getAttribute('aria-checked') === 'true' ||
                    /(^|[\\s_-])(is-)?checked(\\b|_)/i.test(e.className || '') ||
                    e.getAttribute('data-state') === 'checked');
                  if (box) {
                    if (box.checked) return true;
                    for (let n = box, i = 0; n && i < 4; n = n.parentElement, i++)
                      if (on(n)) return true;
                    return false;
                  }
                  // input 이 없으면 글자 주변(위 4단계 · 형제)에서 체크 표시를 찾는다
                  const lab = [...document.querySelectorAll('*')].find(e =>
                    [...e.childNodes].some(c => c.nodeType === 3 &&
                      c.textContent.replace(/\\s/g, '').includes(KEY)));
                  if (!lab) return null;
                  for (let n = lab, i = 0; n && i < 4; n = n.parentElement, i++) {
                    if (on(n)) return true;
                    for (const c of n.querySelectorAll(
                        '[role=checkbox],[aria-checked],[class*=heck]'))
                      if (on(c)) return true;
                  }
                  return false;
                """, self.CHAT_FILTER, box)
            except Exception:
                return None

        if is_on():
            return True

        # 누를 대상: 라벨(있으면) → 감싼 요소 → 체크박스 자체(JS)
        targets = []
        if wrap is not None:
            try:
                targets.append(box.find_element(By.XPATH, "ancestor::label[1]"))
            except Exception:
                pass
            targets.append(wrap)
        else:
            # input 이 없는 커스텀 UI → 글자 요소를 직접 누른다
            targets += [e for e in driver.find_elements(
                By.XPATH, f"//*[contains(text(),'{self.CHAT_FILTER}')]")
                if e.is_displayed()][:1]

        for t in targets:
            for click in (lambda: t.click(),
                          lambda: driver.execute_script("arguments[0].click();", t)):
                try:
                    driver.execute_script(
                        "arguments[0].scrollIntoView({block:'center'})", t)
                    click()
                except Exception:
                    continue
                time.sleep(1.0)
                state = is_on()
                if state:
                    return True
                if state is None:
                    # 상태를 읽을 수 없는 UI → 켜졌다고 가정하되, 잘못 껐을 때를
                    # 대비해 scrape_chats 가 '나 :' 대화를 한 번 더 걸러낸다.
                    return True
                # 확실히 꺼져 있음 → 다음 후보로(한 번 더 누르면 다시 꺼질 수 있어
                # 같은 대상을 두 방식으로 연달아 누르지 않는다)
                break
        return False

    def scrape_chats(self, driver) -> List[dict]:
        """/chats-new 에서 '답변안한 메시지'만 남기고 남은 대화 카드를 읽는다."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        load_page(driver, self.CHAT_URL, label=self.name)
        self.dismiss_popups(driver)
        WebDriverWait(driver, 20).until(EC.presence_of_element_located(
            (By.XPATH, f"//*[contains(text(),'{self.CHAT_FILTER}')]")))
        time.sleep(1.2)

        # 개편 감지용 지문 — '답변안한 메시지' 필터가 사라지면 바로 알린다
        # (이 필터가 없으면 채팅 수집은 통째로 포기하게 되어 있다).
        self.signature["채팅 필터"] = (
            "있음" if driver.find_elements(
                By.XPATH, f"//*[contains(text(),'{self.CHAT_FILTER}')]") else "없음")

        if not self._check_unanswered(driver):
            # 필터 없이 읽으면 전체 대화가 미확인으로 쏟아진다 → 이번 사이클은 포기
            raise RuntimeError("'답변안한 메시지' 체크박스를 켜지 못했습니다")
        time.sleep(1.5)                     # 목록 재조회 대기

        # 카드 DOM(클래스 해시)이 자주 바뀌므로 '전화번호 + 시각을 함께 가진
        # 가장 작은 요소' 를 카드로 본다. 숨은 요소는 innerText 가 '' 라 빠진다.
        cards = driver.execute_script("""
          const PHONE = /01[016-9][-\\s]?\\d{3,4}[-\\s]?\\d{4}/;
          const WHEN  = /(오늘|어제|그제|그저께|오전|오후)|\\d{1,2}:\\d{2}/;
          const hit = e => {
            const t = e.innerText || "";
            return t.length < 400 && PHONE.test(t) && WHEN.test(t);
          };
          const out = [];
          for (const e of document.querySelectorAll('li,a,div')) {
            if (!hit(e) || [...e.children].some(hit)) continue;
            const t = e.innerText.trim();
            if (!out.includes(t)) out.push(t);
          }
          return out;
        """) or []

        out, replied = [], 0
        for text in cards:
            it = self._parse_chat_card(text)
            if not it:
                continue
            # 2차 방어: 마지막 메시지가 우리 쪽('나 : …')이면 이미 답한 대화다.
            # 필터가 풀리거나 목록 재조회가 늦어도 이런 대화는 미확인에 안 올린다.
            if self._RE_CHAT_MINE.match(it["message"]):
                replied += 1
                continue
            out.append(it)
        print(f"[{self.name}] 채팅상담 미응대 {len(out)}건"
              + (f" (답변한 대화 {replied}건 제외)" if replied else ""))
        return out

    def _parse_chat_card(self, text: str) -> Optional[dict]:
        """카드 텍스트 → {이름, 연락처, 내용, 시각}. 전화번호가 없으면 카드가 아님.

        카드 예)  유성근 / 오늘 오후 4:28 / 01077551716 / 고객 : 안녕하세요 / 대기
        줄 순서가 바뀌어도 되게 '무엇처럼 보이는 줄인지'로 나눈다."""
        lines = [l.strip() for l in (text or "").split("\n") if l.strip()]
        phone, when, status, rest = "", "", "", []
        for l in lines:
            m = self._RE_CHAT_PHONE.search(l)
            if m and not phone:
                phone = m.group(0)
                if not l.replace(m.group(0), "").strip():
                    continue                    # 전화번호만 있는 줄
            if l.replace(" ", "") in {t.replace(" ", "") for t in self.CHAT_TAGS}:
                status = status or l
                continue
            if not when and self._RE_CHAT_WHEN.search(l) and len(l) <= 20:
                when = l
                continue
            rest.append(l)
        if not phone:
            return None
        name = rest[0] if rest else ""
        msg = " ".join(rest[1:]).strip()
        return {"kind": "chat", "name": name, "contact": self._fmt_phone(phone),
                "message": msg, "status": status,
                "when": self._chat_datetime(when)}

    @staticmethod
    def _fmt_phone(s: str) -> str:
        """'01077551716' → '010-7755-1716'.
        하이픈이 없으면 시트가 숫자로 읽어 앞의 0을 지운다(→ 1077551716).
        상담목록 연락처 표기와도 같은 모양이 된다."""
        d = re.sub(r"\D", "", s or "")
        if len(d) == 11:
            return f"{d[:3]}-{d[3:7]}-{d[7:]}"
        if len(d) == 10:
            return f"{d[:3]}-{d[3:6]}-{d[6:]}"
        return (s or "").strip()

    @staticmethod
    def _chat_datetime(s: str) -> str:
        """채팅 목록의 시각 표기 → 시트 날짜 문자열.
            '오늘 오후 4:28'  → '2026-08-13 16:28'
            '어제 오전 9:05'  → '2026-08-12 09:05'
            '08-05 오전 9:34' → '2026-08-05 09:34'   (연도 없음 = 올해, 미래면 작년)
        ※ 날짜(월-일)와 오전/오후가 함께 오므로 '오전/오후가 있으면 오늘' 로 보면
          지난 대화가 전부 오늘 날짜로 찍힌다 → 날짜부터 먼저 읽는다."""
        s = re.sub(r"\s+", " ", (s or "").strip())
        now = datetime.now()

        h = mi = None                                   # 시:분(오전/오후 반영)
        m = re.search(r"(오전|오후)?\s*(\d{1,2}):(\d{2})", s)
        if m:
            h, mi = int(m.group(2)), int(m.group(3))
            if m.group(1) == "오후" and h != 12:
                h += 12
            elif m.group(1) == "오전" and h == 12:
                h = 0

        day = None
        m = re.search(r"(\d{4})[.\-/]\s?(\d{1,2})[.\-/]\s?(\d{1,2})", s)     # 2026.08.11
        if m:
            day = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        elif re.search(r"(\d{2})\.\s?(\d{1,2})\.\s?(\d{1,2})", s):           # 26.08.11
            m = re.search(r"(\d{2})\.\s?(\d{1,2})\.\s?(\d{1,2})", s)
            day = date(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)))
        else:
            m = re.search(r"(?<!\d)(\d{1,2})[-./](\d{1,2})(?!\d)", s)        # 08-05
            if m:
                try:
                    day = date(now.year, int(m.group(1)), int(m.group(2)))
                    if day > now.date():          # 아직 안 온 날짜 = 작년 대화
                        day = date(now.year - 1, day.month, day.day)
                except ValueError:
                    day = None
            else:
                for k, v in (("오늘", 0), ("어제", 1), ("그제", 2), ("그저께", 2)):
                    if k in s:
                        day = (now - timedelta(days=v)).date()
                        break
                if day is None and h is not None:
                    day = now.date()              # 시각만 있으면 오늘로 본다
        if day is None:
            return _to_sheet_date(s)
        if h is None:
            return day.strftime("%Y-%m-%d")
        return datetime(day.year, day.month, day.day, h, mi).strftime("%Y-%m-%d %H:%M")

    # ── Q&A 페이지 ────────────────────────────────────────────
    @staticmethod
    def _qna_date(s: str):
        """Q&A 목록의 작성일 '26.07.29' → '2026-07-29'. 다른 형식은 공통 변환에 맡김."""
        s = (s or "").strip()
        m = re.fullmatch(r"(\d{2})\.(\d{2})\.(\d{2})", s)
        if m:
            return f"20{m.group(1)}-{m.group(2)}-{m.group(3)}"
        return _to_sheet_date(s)

    def _qna_col_index(self, driver) -> dict:
        """표 머리글(th) 텍스트 → 열 번호. 열 순서가 바뀌어도 따라가도록.
        공백·마침표를 지운 키('No', '이벤트id', '이벤트명', '작성일', '내용', '답변상태')."""
        from selenium.webdriver.common.by import By
        idx = {}
        for i, th in enumerate(driver.find_elements(
                By.CSS_SELECTOR, "thead.ant-table-thead th")):
            k = re.sub(r"[\s.]+", "", th.get_attribute("textContent") or "")
            if k:
                idx.setdefault(k, i)
        return idx

    def _set_qna_filter(self, driver, label: str) -> bool:
        """'답변 상태' 셀렉트(antd Select)를 label 로 바꾼다. 성공 시 True.
        실패해도 예외를 내지 않는다 — 아래에서 행 텍스트로 한 번 더 거르기 때문."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        sel = None
        try:
            for s in driver.find_elements(By.CSS_SELECTOR, ".ant-select-selector"):
                if s.is_displayed():
                    sel = s
                    break
            if sel is None:
                return False
            if (sel.text or "").strip() == label:
                return True
            driver.execute_script("arguments[0].scrollIntoView({block:'center'})", sel)
            sel.click()
            time.sleep(0.8)
            for opt in driver.find_elements(
                    By.CSS_SELECTOR, ".ant-select-dropdown .ant-select-item-option"):
                if opt.is_displayed() and (opt.text or "").strip() == label:
                    driver.execute_script("arguments[0].click();", opt)
                    time.sleep(1.5)                 # 재조회 대기
                    return True
            sel.send_keys(Keys.ESCAPE)              # 옵션 못 찾음 → 드롭다운만 닫기
        except Exception:
            pass
        return False

    def scrape_qna(self, driver) -> List[dict]:
        """/service-offer/qna 에서 답변 상태가 '미답변'인 문의만 반환."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        load_page(driver, self.QNA_URL, label=self.name)
        self.dismiss_popups(driver)
        # 빈 목록이면 tr.ant-table-placeholder 가 뜬다 → tr 로 기다려야 20초를 안 버린다
        WebDriverWait(driver, 20).until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, "tbody.ant-table-tbody tr")))
        time.sleep(1.0)

        # 상태 필터를 '미답변'으로 좁힌다. 성공했을 때만 100건 보기로 넓힌다
        # (전체 목록을 100건으로 펴면 느리다 — 상담목록에서 되돌린 이유와 같음).
        if self._set_qna_filter(driver, self.QNA_UNANSWERED):
            self._set_page_size(driver, "100")

        idx = self._qna_col_index(driver)
        if idx:
            self.signature["Q&A 머리글"] = list(idx)  # 개편 감지용(빈값이면 유지)
        FALLBACK = {"No": 0, "이벤트id": 1, "이벤트명": 2,
                    "작성일": 3, "내용": 4, "답변상태": 5}

        def cell(tds, key):
            i = idx.get(key, FALLBACK.get(key))
            return tds[i] if (i is not None and i < len(tds)) else None

        def lines(tds, key):
            el = cell(tds, key)
            return _cell_lines_dom(driver, el) if el is not None else []

        out = []
        for row in driver.find_elements(
                By.CSS_SELECTOR, "tbody.ant-table-tbody tr.ant-table-row"):
            tds = row.find_elements(By.TAG_NAME, "td")
            if len(tds) < 4:
                continue
            st_el = cell(tds, "답변상태") or tds[-1]
            # '답변완료' 에는 '미답변' 이 안 들어가므로 부분일치로 판별해도 안전
            if self.QNA_UNANSWERED not in " ".join(_cell_lines_dom(driver, st_el)):
                continue
            # 내용 칸에는 질문 + '답변달기' 버튼(미답변) 이 같이 들어온다
            question = " ".join(l for l in lines(tds, "내용")
                                if l not in self.QNA_NOISE)
            out.append({
                "kind": "qna",
                "no": " ".join(lines(tds, "No")),
                "event_id": " ".join(lines(tds, "이벤트id")),
                # 이벤트명 칸엔 썸네일도 있어 여러 줄로 잡힐 수 있다 → 한 줄로 합침
                "event": " ".join(lines(tds, "이벤트명")),
                "date": self._qna_date(" ".join(lines(tds, "작성일"))),
                "question": question,
            })
        return out

    def to_sheet_rows(self, items: list) -> list:
        # 상담 건만 B3:K1000 에. Q&A 는 모양이 달라 extra_sheet_data 로 따로 나간다.
        # 채팅상담은 시트에 열을 늘리지 않고 대시보드에만 올린다.
        return [[_to_sheet_date(it["applied"]), it["customer"], it["contact"],
                 it["route"], it["status"], it["sisul"], it["doctor"],
                 it["memo"], it["sms"]]
                for it in items if it.get("kind") not in ("qna", "chat")]

    def extra_sheet_data(self, items: list) -> list:
        # Q&A(M열) · 채팅상담(S열) 을 각각 별도 블록으로. 둘 다 상담 블록과 안 겹친다.
        out = []
        qs = [it for it in items if it.get("kind") == "qna"]
        if qs:
            out.append({"range": self.QNA_START,
                        "values": [[it["date"], it["event_id"], it["event"],
                                    it["question"], self.QNA_UNANSWERED]
                                   for it in qs]})
        cs = [it for it in items if it.get("kind") == "chat"]
        if cs:
            out.append({"range": self.CHAT_START,
                        "values": [[it["when"], it["name"], it["contact"],
                                    it["message"], it["status"]] for it in cs]})
        return out

    def dashboard_rows(self, items: list) -> list:
        # 상담: [이름=고객정보, 내용=상담경로, 시각=신청일시, 연락처]
        # Q&A : [이름=이벤트명(줄임), 내용='[Q&A] 질문', 시각=작성일, 연락처=없음]
        # 채팅: [이름, 내용='[채팅] 마지막 메시지', 시각, 연락처]
        #   → 열 구조(5칸)는 그대로 두고 '내용' 앞의 표식으로만 구분한다.
        #     (시트/Code.gs/GUI 어디도 안 바꿔도 되게)
        rows = []
        for it in items:
            if it.get("kind") == "qna":
                ev = it["event"]
                rows.append([(ev[:18] + "…") if len(ev) > 19 else (ev or "Q&A"),
                             self.QNA_MARK + it["question"], it["date"], ""])
            elif it.get("kind") == "chat":
                # 채팅: [이름=상대 이름, 내용='[채팅] 마지막 메시지',
                #        시각=마지막 메시지 시각, 연락처=전화번호]
                rows.append([it["name"] or "채팅상담",
                             self.CHAT_MARK + (it["message"] or "(내용 없음)"),
                             it["when"], it["contact"]])
            else:
                rows.append([it["customer"], it["route"],
                             _to_sheet_date(it["applied"]), it["contact"]])
        return rows

    def after_write(self, ws) -> None:
        # B열(신청일시) 날짜 표시서식
        ws.format(f"{self.SHEET_START}:B1000",
                  {"numberFormat": {"type": "DATE_TIME",
                                    "pattern": "yyyy.mm.dd hh:mm"}})
        # Q&A 블록 머리글(M2~) — 상담 블록과 떨어져 있어 기존 열을 안 건드린다
        ws.update(values=[self.QNA_HEADERS], range_name=self.QNA_HEADER_CELL)
        # 채팅상담 블록 머리글(S2~) + 시각 열 날짜 표시서식
        ws.update(values=[self.CHAT_HEADERS], range_name=self.CHAT_HEADER_CELL)
        ws.format(f"{self.CHAT_START}:S1000",
                  {"numberFormat": {"type": "DATE_TIME",
                                    "pattern": "yyyy.mm.dd hh:mm"}})

    def _scrape(self, driver):
        return []


@register
class NaverMapChannel(BaseChannel):
    key, name, color = "naver_map", "네이버지도", "#03C75A"
    LOGIN_URL = "https://new.smartplace.naver.com/"
    # 2026-12-11 예약 단위를 1시간→30분으로 바꾸며 새 예약 업체(1528845)로 이관.
    # 기존 업체(762603)는 '예약받기 중지'만 했고 이미 잡힌 예약이 남아 있어서,
    # 남은 건의 CS메모 누락도 잡도록 두 업체를 다 본다. 맨 앞 = 현재 업체.
    BOOKING_BIZ_IDS = ("1528845", "762603")
    BOOKING_BIZ_ID = BOOKING_BIZ_IDS[0]
    # 예약 API를 같은 오리진에서 fetch 하려고 LIST_URL 을 예약목록 페이지로 둠
    LIST_URL = (f"https://partner.booking.naver.com/bizes/{BOOKING_BIZ_ID}"
                "/booking-list-view")
    USER_ID, USER_PW = account("naver_map")
    CAPTCHA_WAIT = 150      # 캡챠/추가인증이 뜨면 사람이 풀 수 있게 대기(초)
    LOGIN_HELP = "python naver_login.py 실행 후 캡챠 직접 풀기"

    # 시트 매핑 (네이버지도 탭: B신청일시 C고객명 D연락처 E예약일 F시술/상품
    #            G유입경로 H예약번호). 필터 = CS메모(ownerCommentBody) 비어있는 신규만.
    SHEET_TAB = "네이버지도"
    SHEET_START = "B3"
    SHEET_CLEAR = "B3:K1000"
    SHEET_HEADERS = ["No", "신청일시", "고객명", "연락처", "예약일",
                     "시술/상품", "유입경로", "예약번호"]   # A~H
    # 잔액은 네이버 예약 화면에서 긁을 수 없어 사람이 '네이버지도' 탭 E1 에
    # 적어둔다. SHEET_CLEAR(B3:K1000)·SHEET_START(B3) 밖이라 수집이 덮지 않는다.
    BALANCE_CELL = "E1"
    WINDOW_DAYS = 90        # 신청일(REGDATE) 조회 범위: 오늘 기준 과거 N일

    def is_logged_in(self, driver) -> bool:
        """
        미로그인 판별: nid로 튕기거나 #id 폼이 보이거나 헤더에 '로그인' 버튼이 보이면 False.
        (place 페이지는 공개라 URL만으론 판별 불가 → 헤더 로그인버튼으로 판별)
        """
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        if "nid.naver.com" in driver.current_url:
            return False
        try:                                   # 헤더 렌더까지 대기
            WebDriverWait(driver, 8).until(lambda d:
                d.find_elements(By.CSS_SELECTOR, "[class*='Header_account']")
                or d.find_elements(By.ID, "id"))
        except Exception:
            pass
        if driver.find_elements(By.ID, "id"):
            return False
        login_btns = driver.find_elements(
            By.XPATH, "//a[normalize-space()='로그인']|//button[normalize-space()='로그인']")
        return not any(b.is_displayed() for b in login_btns)

    def _paste(self, driver, el, text):
        """네이버 봇 탐지 완화: 클립보드 붙여넣기(빠른 send_keys보다 덜 걸림).
        붙여넣기가 막히면(클립보드 접근 불가 등) 값이 조용히 안 들어가므로,
        value 를 확인해 비어 있으면 타이핑으로 폴백한다."""
        from selenium.webdriver.common.keys import Keys
        el.click(); el.clear()
        try:
            import pyperclip
            pyperclip.copy(text)
            el.send_keys(Keys.CONTROL, "v")
            time.sleep(0.3)
        except Exception:
            pass
        if (el.get_attribute("value") or "") != text:
            el.clear(); el.send_keys(text)

    # 로그인 화면 판별은 URL 이 nid(네이버 로그인 도메인)인지로 본다.
    # 재시도는 1회만 — 캡챠가 뜬 상태에서 반복 제출하면 계정이 잠긴다.
    ID_SELECTORS = ("#id", "input[name='id']")
    PW_SELECTORS = ("#pw", "input[name='pw']")
    LOGIN_URL_MARK = "nid.naver.com"
    LOGIN_SUBMIT_RETRY = 1
    LOGIN_WAIT_SEC = CAPTCHA_WAIT       # 캡챠/추가인증을 사람이 풀 시간까지 대기

    def _goto_login_page(self, driver) -> None:
        """홈 오른쪽 상단 '로그인' 클릭 → nid 로그인 페이지(막히면 직접 이동)."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        load_page(driver, self.LOGIN_URL, label=self.name)
        try:
            WebDriverWait(driver, 20).until(EC.element_to_be_clickable(
                (By.XPATH, "//a[normalize-space()='로그인']"))).click()
        except Exception:
            load_page(driver, "https://nid.naver.com/nidlogin.login",
                      label=self.name)

    def _fill_login_form(self, driver) -> bool:
        """네이버는 값 주입·빠른 타이핑이 봇으로 걸리므로 클립보드 붙여넣기를 쓴다."""
        id_in, pw_in, why = self._find_login_inputs(driver)
        if id_in is None or pw_in is None:
            self.login_error = (f"로그인 폼(아이디/비번 칸)을 찾지 못했습니다 "
                                f"({self._page_hint(driver)}"
                                + (f" · 막힌이유={' '.join(why.split())[:60]}" if why else "")
                                + ")")
            return False
        self._paste(driver, id_in, self.USER_ID)
        time.sleep(2)
        self._paste(driver, pw_in, self.USER_PW)
        time.sleep(1)
        if not ((id_in.get_attribute("value") or "")
                and (pw_in.get_attribute("value") or "")):
            self.login_error = "아이디/비번 입력이 폼에 반영되지 않았습니다"
            return False
        return True

    def _prepare_submit(self, driver) -> None:
        """로그인 상태 유지 ON (실제 체크박스 #nvlong, 클릭 프록시 div#keep).
        세션을 오래 유지해 재로그인(=캡챠 위험) 자체를 줄인다."""
        from selenium.webdriver.common.by import By
        try:
            nvlong = driver.find_element(By.ID, "nvlong")
            if not nvlong.is_selected():
                driver.find_element(By.ID, "keep").click()
        except Exception:
            pass

    def login(self, driver) -> bool:
        """홈 '로그인' 클릭 → nid 폼에 계정 붙여넣기 → 로그인상태유지 ON → 제출.
        제출 버튼 클릭은 공통부가 폴백까지 처리한다. 캡챠/추가인증이 뜨면
        headed 창에서 사람이 풀 시간을 CAPTCHA_WAIT 만큼 준다."""
        ok = self._do_login_flow(driver)
        if not ok:
            print(f"[{self.name}] 로그인 미완료(캡챠/추가인증 가능) — 수동 로그인 필요")
        return ok

    @staticmethod
    def _fmt_phone(p: str) -> str:
        d = "".join(ch for ch in (p or "") if ch.isdigit())
        if len(d) == 11:
            return f"{d[:3]}-{d[3:7]}-{d[7:]}"
        if len(d) == 10:
            return f"{d[:3]}-{d[3:6]}-{d[6:]}"
        return p or ""

    def scrape(self, driver) -> List[dict]:
        """
        네이버 예약 목록 API를 로그인 세션으로 호출 → CS메모(ownerCommentBody)가
        비어있는(=CS 미확인 신규) 예약만 반환. HTML 스크랩이 아니라 JSON API 사용.
        (BrowserHub 가 LIST_URL=예약목록 페이지를 이미 열어둬서 same-origin fetch 가능)
        """
        import json
        # 신청일(REGDATE) 기준 최근 N일 조회 → '신규 유입' 정확도↑.
        # 신청일은 미래가 없으므로 끝날짜=내일(오늘 신청분 tz 안전 포함).
        start = (datetime.now() - timedelta(days=self.WINDOW_DAYS)
                 ).strftime("%Y-%m-%dT00:00:00.000Z")
        end = (datetime.now() + timedelta(days=1)
               ).strftime("%Y-%m-%dT00:00:00.000Z")
        driver.set_script_timeout(30)
        data = []
        for biz in self.BOOKING_BIZ_IDS:       # 한 업체라도 실패하면 예외 → 시트 보호
            api = (f"https://partner.booking.naver.com/api/businesses/"
                   f"{biz}/bookings?bizItemTypes=STANDARD"
                   f"&bookingStatusCodes=&dateFilter=REGDATE"
                   f"&startDateTime={start}&endDateTime={end}&page=0&size=300")
            txt = driver.execute_async_script("""
                const cb = arguments[arguments.length - 1];
                fetch(arguments[0], {credentials: 'include'})
                  .then(r => r.text()).then(t => cb(t)).catch(e => cb('ERR:' + e));
            """, api)
            part = json.loads(txt)             # 형식 오류/미로그인 응답이면 예외
            if not isinstance(part, list):
                raise RuntimeError(f"예약 API({biz}) 응답이 목록이 아님: "
                                   f"{str(part)[:120]}")
            data += part

        if data:                                # 비어 있으면 이전 지문 유지
            need = ["bookingId", "regDateTime", "name", "phone", "startDate"]
            self.signature["예약 API 필드"] = [k for k in need
                                              if any(k in r for r in data)]
        self.row_keys = [str(r.get("bookingId", "")) for r in data
                         if not r.get("cancelledDateTime")]
        out = []
        for r in data:
            if (r.get("ownerCommentBody") or "").strip():   # CS메모 있으면 = 확인함 → 제외
                continue
            if r.get("cancelledDateTime"):                  # 취소된 예약 → 제외
                continue
            out.append({
                "reg": r.get("regDateTime", ""),
                "name": r.get("name", ""),
                "phone": self._fmt_phone(r.get("phone", "")),
                "useDate": r.get("startDate", ""),
                "item": r.get("bizItemName", "") or r.get("serviceName", ""),
                "area": r.get("areaName", ""),
                "bookingId": r.get("bookingId", ""),
            })
        out.sort(key=lambda x: x["reg"], reverse=True)      # 신청 최신순
        return out

    def to_sheet_rows(self, items: list) -> list:
        return [[_to_sheet_date(it["reg"]), it["name"], it["phone"],
                 _to_sheet_date(it["useDate"]), it["item"], it["area"],
                 str(it["bookingId"])] for it in items]

    def dashboard_rows(self, items: list) -> list:
        # [이름, 내용=시술/상품, 시각=신청일시, 연락처]
        return [[it["name"], it["item"], _to_sheet_date(it["reg"]), it["phone"]]
                for it in items]

    def after_write(self, ws) -> None:
        # A열은 사용자 수식이므로 건드리지 않음 → 헤더도 B2부터만.
        # + 날짜서식(B 신청일시=날짜+시각, E 예약일=날짜)
        ws.update(values=[self.SHEET_HEADERS[1:]], range_name="B2")
        ws.format("B3:B1000", {"numberFormat": {"type": "DATE_TIME",
                                                "pattern": "yyyy-mm-dd hh:mm"}})
        ws.format("E3:E1000", {"numberFormat": {"type": "DATE",
                                                "pattern": "yyyy-mm-dd"}})

    def _scrape(self, driver):
        return []


@register
class YeosinTicketChannel(BaseChannel):
    key, name, color = "yeosin_ticket", "여신티켓", "#FF4757"
    LOGIN_URL = "https://plus.yeoshin.co.kr/login"
    # 로그인 성공 시 /dashboard 로 이동한다. 목록은 좌측 '상담 신청 관리'.
    # ?statuses=WAIT = '신청접수'만. 사이트가 서버에서 걸러주므로 전체를 훑어
    # 거를 필요가 없다 — 클릭해야만 열리는 상세(개인정보)를 신청접수 건에만
    # 열게 되어 사이트에 남는 '개인정보 조회 이력'도 최소가 된다.
    LIST_URL = ("https://plus.yeoshin.co.kr/customerManagement/consultations"
                "?statuses=WAIT")
    WAIT_STATUS = "신청접수"
    USER_ID, USER_PW = account("yeosin_ticket")

    # 로그인 폼 — React 화면이라 <form> 태그가 아예 없다.
    #   · 그래서 공통 후보(button[type='submit'] · input[type='submit'])로는
    #     로그인 버튼을 영영 못 찾는다 → EXTRA_LOGIN_BUTTONS 로 직접 지정한다.
    #   · 페이지 상단 홍보영역에도 '로그인' 글자가 있어 텍스트만으로 잡으면
    #     엉뚱한 걸 누른다 → 버튼 클래스(ys-btn)를 함께 본다.
    #   · 버튼은 두 칸이 다 차기 전까지 disabled 다(공통부의 '활성화 대기'가 푼다).
    ID_SELECTORS = ("#login_id", "input[placeholder='아이디 입력']")
    PW_SELECTORS = ("#login_password", "input[type='password']")
    EXTRA_LOGIN_BUTTONS = (
        ("xpath", "//button[contains(@class,'ys-btn')][normalize-space(.)='로그인']"),
    )
    LOGIN_URL_MARK = "/login"
    FILL_WITH_KEYS = True       # React 제어 입력 — 값 주입만으론 폼 검증이 안 풀린다
    # 로그인 결과를 alert 으로 알려준다 → 클릭 직후 먼저 읽는다.
    # (안 읽으면 다음 셀레니움 명령이 UnexpectedAlertPresentException 으로 죽어
    #  '수집 오류'만 남고 진짜 사유가 사라진다 — 실측)
    POST_SUBMIT_ALERT_SEC = 3.0
    # ⚠️ '인증번호'를 거부어에 넣는 이유: 처음 보는 PC 에서 로그인하면
    #    '인증번호를 문자로 보내드렸어요!' alert 이 뜨고 문자 인증을 요구한다.
    #    자동화로는 통과할 수 없는데, 여기서 재클릭하면 그때마다 담당자 휴대폰으로
    #    문자가 또 간다. 거부와 똑같이 즉시 중단해 문자 폭탄을 막는다.
    REJECT_ALERT_WORDS = BaseChannel.REJECT_ALERT_WORDS + ("인증번호",)
    LOGIN_HELP = ("그 PC 브라우저에서 여신티켓에 사람이 직접 한 번 로그인해 "
                  "문자 인증번호를 입력해 두세요(처음 쓰는 PC 에서만 요구합니다)")

    def is_logged_in(self, driver) -> bool:
        """좌측 관리자 메뉴가 그려져 있으면 로그인 상태.

        주소만으로는 판정할 수 없다(실측): 미로그인으로 루트(/)를 열면 홍보용
        랜딩이 뜨는데 주소에 'login'이 없어 '로그인됨'으로 오판했다.
        → 로그인해야만 나오는 메뉴 링크의 존재로 확인한다.
        """
        from selenium.webdriver.common.by import By
        if "/login" in (driver.current_url or "").lower():
            return False
        try:
            return bool(driver.find_elements(
                By.CSS_SELECTOR, "a[href*='/customerManagement/']"))
        except Exception:
            return False

    def login(self, driver) -> bool:
        return self._do_login_flow(driver)

    # ── 시트 매핑: 목록 표 → '여신티켓' 탭 B~Q (16칸, 순서 동일) ──
    #   B 신청일시 C 신청경로 D 신청타입 E 신청상태 F 내원일시 G 이벤트타입
    #   H 관심이벤트 I 관심시술옵션 J 병원메모 K 신청자 L 거주국가
    #   M 신청메신저정보 N 신청사용언어 O 채팅메신저정보 P 과금액 Q 비고
    #   A(No)·R(채널)은 사용자 수식이라 건드리지 않는다.
    SHEET_TAB = "여신티켓"
    SHEET_START = "B3"
    SHEET_CLEAR = "B3:Q1000"
    # 시트 B~Q 순서대로의 사이트 머리글 이름.
    # ⚠️ 열 번호를 고정으로 쓰지 않는다 — 머리글 이름으로 찾는다.
    #    (바비톡이 표에 열 하나를 끼워 넣어 그 뒤가 전부 한 칸씩 밀렸던 사고와
    #     같은 이유. 여기도 사이트가 언제든 열을 늘릴 수 있다.)
    SHEET_COLS = ("신청 일시", "신청 경로", "신청 타입", "신청 상태", "내원 일시",
                  "이벤트 타입", "관심 이벤트", "관심 시술 옵션", "병원 메모",
                  "신청자", "거주 국가", "신청 메신저 정보", "신청 사용언어",
                  "채팅 메신저 정보", "과금액(원)", "비고")
    DETAIL_WAIT_SEC = 8         # 행 클릭 후 상세 패널이 그 행으로 바뀔 때까지 대기
    DETAIL_CLICK_TRY = 3        # 패널이 안 열릴 때 다시 눌러보는 횟수
    GRID_WAIT_SEC = 20          # 목록(React)이 그려질 때까지 기다리는 시간
    PAGE_SIZE_SELECT = "select.ys-form-select-base"   # 한 페이지 표시 건수
    PAGE_SIZE = "200"           # 선택 가능한 최대값(10·20·30·40·50·100·200)
    # 잔액은 상담 목록과 다른 화면에 있다 → 수집을 끝낸 뒤 이동.
    # 잔여 상담포인트(CPA)·잔여 애드포인트(CPM) 두 개를 읽어
    # E1 에 '상담 340,000원 / 애드 0원' 으로 쓴다(대시보드 카드가 두 줄로 나눠 보여줌).
    # 광고 관리 화면을 먼저 보고, 못 찾으면 예전 현황 화면에서 한 번 더 찾는다.
    BALANCE_URLS = ("https://plus.yeoshin.co.kr/advertiseManagement/advertisements/management",
                    "https://plus.yeoshin.co.kr/advertiseManagement/advertisements/status")
    BALANCE_LABELS = (("상담", "잔여 상담포인트"), ("애드", "잔여 애드포인트"))

    @staticmethod
    def _flat(el) -> str:
        """셀 텍스트를 한 줄로(줄바꿈 → 공백).
        '2026.08.30\n22:34' → '2026.08.30 22:34'"""
        return " ".join((el.text or "").split())

    def _find_grid(self, driver):
        """목록 그리드 → (헤더셀 리스트, 행 래퍼 리스트). 못 찾으면 ([], []).

        <table> 이 아니라 CSS Grid 다: 컨테이너 하나 아래에 헤더 셀들이 직계
        자식으로 깔리고, 데이터 행은 'col-span-full' 을 단 래퍼 하나로 묶여
        그 안에 다시 셀이 들어간다. 이 표식(col-span-full)으로 둘을 가른다.

        ※ BrowserHub 는 페이지를 연 지 2초쯤 뒤에 곧바로 scrape 를 부른다.
        React 가 아직 표를 그리는 중일 수 있으므로 '한 번 보고 없으면 포기'가
        아니라 GRID_WAIT_SEC 동안 기다린다(실측: 화면은 멀쩡한데 수집기에서만
        상세가 안 열려 이름·연락처가 마스킹된 채 기록됐다).
        """
        from selenium.webdriver.common.by import By
        end = time.time() + self.GRID_WAIT_SEC
        while True:
            for g in driver.find_elements(By.CSS_SELECTOR, "div.grid"):
                if "grid-cols-[" not in (g.get_attribute("class") or ""):
                    continue
                kids = g.find_elements(By.XPATH, "./*")
                hdr = [k for k in kids
                       if "col-span-full" not in (k.get_attribute("class") or "")]
                rows = [k for k in kids
                        if "col-span-full" in (k.get_attribute("class") or "")]
                if len(hdr) >= 10 and any(self._flat(h) == "신청 일시" for h in hdr):
                    return hdr, rows
            if time.time() >= end:
                return [], []
            time.sleep(0.5)

    def _panel_value(self, driver, label: str) -> str:
        """상세 패널에서 <label>이름</label> 바로 뒤 값 텍스트. 없으면 ''.

        ※ 반드시 label 태그로 찾을 것 — 목록 머리글에도 '신청자' 라는 같은
          글자의 div 가 있어서 text() 로만 찾으면 머리글을 집는다.
        """
        from selenium.webdriver.common.by import By
        try:
            els = driver.find_elements(
                By.XPATH,
                "//label[normalize-space()='%s']/following-sibling::*[1]" % label)
            return self._flat(els[0]) if els else ""
        except Exception:
            return ""

    @staticmethod
    def _fmt_phone(p: str) -> str:
        """'+82 010-7510-1550' → '010-7510-1550'. 국가번호를 떼고 하이픈을 맞춘다."""
        p = (p or "").strip()
        d = "".join(ch for ch in p if ch.isdigit())
        if p.startswith("+82"):
            d = d[2:]                       # 국가번호 82 제거
            if d and not d.startswith("0"):
                d = "0" + d
        if len(d) == 11:
            return "%s-%s-%s" % (d[:3], d[3:7], d[7:])
        if len(d) == 10:
            return "%s-%s-%s" % (d[:3], d[3:6], d[6:])
        return p

    def _open_detail(self, driver, row, reg: str) -> tuple:
        """행을 클릭해 상세 패널을 열고 (이름, 연락처) 를 읽는다. 실패 시 ('','').

        왜 클릭이 필요한가: 목록의 '신청자' 칸은 마스킹돼 있다
        ('이*미 / +82 010****1550'). 원문은 상세 패널에만 나온다.
        ※ 상세를 여는 것은 사이트에 '개인정보 조회 이력'으로 남는다
          → 그래서 신청접수(아직 연락 안 한 건)만 연다.

        패널은 URL 이 바뀌지 않고 제자리에서 내용만 갈린다. 앞 행의 값을
        그대로 읽는 사고를 막으려고, 패널의 '신청 일시'가 이 행의 것과
        같아질 때까지 기다린 뒤에 읽는다.
        """
        # 한 번 눌러서 안 열리면 다시 누른다 — React 가 아직 클릭 핸들러를 붙이기
        # 전이면 첫 클릭이 그냥 삼켜진다(수집기는 화면 로드 직후 바로 부른다).
        # 목록을 여는 것뿐이라 여러 번 눌러도 사이트에 남기는 흔적은 같다.
        for _ in range(self.DETAIL_CLICK_TRY):
            try:
                driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center'});"
                    "arguments[0].click();", row)
            except Exception:
                try:
                    row.click()
                except Exception:
                    pass
            end = time.time() + self.DETAIL_WAIT_SEC
            while time.time() < end:
                if self._panel_value(driver, "신청 일시") == reg:
                    break
                time.sleep(0.3)
            else:
                continue                # 안 열렸다 → 다시 눌러본다
            break
        else:
            return "", ""               # 끝내 안 열림 → 마스킹값으로 폴백
        # '대한민국 / 이혜미 / +82 010-7510-1550' → (이름, 연락처)
        parts = [x.strip() for x in self._panel_value(driver, "신청자").split("/")]
        parts = [x for x in parts if x]
        if len(parts) < 2:              # 국가만 있거나 형식이 바뀐 경우
            return "", ""
        return parts[-2], self._fmt_phone(parts[-1])

    def _expand_page_size(self, driver) -> None:
        """한 페이지 표시 건수를 최대(200)로 올린다.

        기본값이 10건이라 그대로 두면 신청접수가 11건째부터 2페이지로 밀려
        조용히 빠진다. size·limit·pageSize 같은 URL 파라미터는 모두 무시당해서
        (실측) 화면의 선택상자를 직접 바꾼다 — 목록 표시 방식만 바꾸는
        읽기 전용 조작이라 고객 데이터는 건드리지 않는다.
        여기서 실패해도 아래 '총 N건' 대조가 누락을 잡아낸다.
        """
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import Select
        try:
            els = driver.find_elements(By.CSS_SELECTOR, self.PAGE_SIZE_SELECT)
            if not els:
                return
            sel = Select(els[0])
            if (sel.first_selected_option.get_attribute("value") or "") == self.PAGE_SIZE:
                return
            sel.select_by_value(self.PAGE_SIZE)
            time.sleep(2)                   # 목록이 다시 그려질 때까지
        except Exception:
            pass

    def _total_count(self, driver) -> Optional[int]:
        """목록 위의 '총 9건' → 9. 못 읽으면 None."""
        from selenium.webdriver.common.by import By
        for el in driver.find_elements(
                By.XPATH, "//*[starts-with(normalize-space(.), '총 ')]"):
            m = re.fullmatch(r"총\s*([\d,]+)건", " ".join((el.text or "").split()))
            if m:
                return int(m.group(1).replace(",", ""))
        return None

    def scrape(self, driver) -> List[dict]:
        """'상담 신청 관리'에서 신청 상태가 '신청접수'인 건만 수집.

        BrowserHub 가 LIST_URL(?statuses=WAIT)로 이미 열어두므로 서버가 걸러준
        목록을 읽는다. 다만 필터가 안 먹은 화면(파라미터 무시·초기화)을 그대로
        믿으면 처리 끝난 건까지 신규로 올라가므로 행마다 상태를 다시 본다.
        """
        from selenium.webdriver.common.by import By

        self._expand_page_size(driver)      # ※ 목록이 다시 그려지므로 반드시 먼저
        hdr, rows = self._find_grid(driver)
        if not hdr:
            raise RuntimeError("상담 신청 목록의 열 구성이 바뀐 것 같습니다"
                               " (머리글 '신청 일시'를 찾지 못함)")
        names = [self._flat(h) for h in hdr]
        self.signature["상담표 머리글"] = [n for n in names if n]   # 개편 감지용
        idx = {n: i for i, n in enumerate(names) if n}
        missing = [c for c in self.SHEET_COLS if c not in idx]
        if missing:
            raise RuntimeError("상담 신청 목록의 열 구성이 바뀐 것 같습니다"
                               " (없는 머리글: %s)" % ", ".join(missing))

        # 페이지가 나뉘어 뒷장을 못 읽었다면 '수집 0건'처럼 조용히 넘어가면 안 된다
        # — 놓친 건은 대시보드에 영영 안 뜨고 시트에서도 지워진다. 예외로 알린다.
        n = self._total_count(driver)
        if n is not None and len(rows) < n:
            raise RuntimeError("목록이 여러 쪽으로 나뉘어 %d건 중 %d건만 읽었습니다"
                               % (n, len(rows)))

        out, masked_n = [], 0
        self.row_keys = []
        for row in rows:
            cells = row.find_elements(By.XPATH, "./*")
            if len(cells) < len(names):
                continue                        # 빈 행/안내 행
            vals = {n: self._flat(cells[i]) for n, i in idx.items()}
            self.row_keys.append("|".join(vals.get(c, "") for c in self.SHEET_COLS[:3]))
            if vals.get("신청 상태") != self.WAIT_STATUS:
                continue                        # 필터가 안 먹은 화면 대비(2차 확인)
            reg = vals.get("신청 일시", "")
            name, phone = self._open_detail(driver, row, reg)
            item = {c: vals.get(c, "") for c in self.SHEET_COLS}
            item["reg"] = reg
            item["name"], item["phone"] = name, phone
            if not (name and phone):
                masked_n += 1           # 상세를 못 열어 원문을 못 얻은 건수
            out.append(item)

        # 마스킹된 값은 아예 기록하지 않는다.
        #   · '이*미 / 010****1550' 은 CS 가 전화를 걸 수 없어 쓸모가 없고,
        #   · 나중에 마스킹이 풀리면 이름·연락처가 바뀌어 지문(_row_fingerprint)이
        #     달라지므로 같은 상담이 '새 상담'으로 텔레그램에 또 알려진다.
        # 그래서 한 건이라도 못 풀면 이번 사이클을 실패로 끊는다 — 시트는
        # 그대로 유지되고(write_channel_sheet 은 성공했을 때만 불린다) 다음
        # 사이클에 다시 시도한다. 반쯤 맞는 기록을 남기는 것보다 낫다.
        if masked_n:
            raise RuntimeError(
                f"상세(고객 정보)를 열지 못해 이름·연락처가 가려진 건이 {masked_n}건 "
                f"있습니다 — 마스킹된 값은 기록하지 않고 다음 사이클에 다시 시도합니다")

        out.sort(key=lambda x: x["reg"], reverse=True)      # 신청 최신순

        # 잔액은 여기서 마지막에 읽는다 — 페이지를 옮기므로 목록 수집이 모두
        # 끝난 뒤여야 한다. 실패해도 상담 수집 결과는 그대로 살린다
        # (시트·대시보드의 잔액은 이전 값이 유지된다).
        try:
            self._read_balance(driver)
        except Exception as e:
            print(f"[{self.name}] 잔여 상담포인트를 읽지 못했습니다"
                  f"(이전 값 유지): {classify_error(e).detail}")
        return out

    def _read_balance(self, driver) -> None:
        """'광고 관리' 화면의 잔여 상담포인트·잔여 애드포인트 → header_cells['E1'].

        E1 은 채널 탭의 잔액 칸이자 대시보드 '잔액' 열로 나가는 값이다.
        두 값을 '상담 340,000원 / 애드 0원' 한 칸에 담는다 — 대시보드(Index.html)가
        ' / ' 로 나눠 카드에 두 줄로 보여준다. 상담포인트를 못 읽으면 쓰지 않는다
        (이전 값 유지). 애드포인트만 못 읽으면 상담포인트만 쓴다.
        ※ 상담 목록과 다른 페이지라 여기서 화면을 옮긴다. 다음 사이클에
          BrowserHub 가 LIST_URL 로 다시 열어주므로 되돌릴 필요는 없다.
        """
        from selenium.webdriver.support.ui import WebDriverWait

        # 라벨 글자('잔여 상담포인트')가 있는 요소 뒤로 처음 나오는 'n원' 이 그 값.
        # 화면마다 태그 구조가 조금씩 달라(div+p / 버튼이 옆에 붙은 모양) 구조 대신 순서로 찾는다.
        js = """
        const labels = arguments[0], out = {};
        const all = Array.from(document.querySelectorAll('body *'));
        for (const lab of labels) {
          const i = all.findIndex(e => Array.from(e.childNodes).some(
            n => n.nodeType === 3 && n.textContent.trim().indexOf(lab) === 0));
          if (i < 0) continue;
          for (let j = i + 1; j < Math.min(all.length, i + 40); j++) {
            const t = (all[j].textContent || '').trim();
            if (/^[0-9][0-9,]*\\s*원$/.test(t)) { out[lab] = t.replace(/\\s+/g, ''); break; }
          }
        }
        return out;"""
        labels = [lab for _, lab in self.BALANCE_LABELS]
        main_label = self.BALANCE_LABELS[0][1]

        found = {}
        for url in self.BALANCE_URLS:
            load_page(driver, url, label=self.name)
            self.dismiss_popups(driver)
            try:
                found = WebDriverWait(driver, 15).until(
                    lambda d: (lambda r: r if r and r.get(main_label) else None)(
                        d.execute_script(js, labels)))
            except Exception:
                found = {}
            if found.get(main_label):
                break

        parts = [f"{short} {found[lab]}" for short, lab in self.BALANCE_LABELS if found.get(lab)]
        if found.get(main_label):
            self.header_cells["E1"] = " / ".join(parts)

    def to_sheet_rows(self, items: list) -> list:
        cols = self.SHEET_COLS
        i_reg, i_visit = cols.index("신청 일시"), cols.index("내원 일시")
        i_who = cols.index("신청자")
        rows = []
        for it in items:
            r = [it.get(c, "") for c in cols]
            r[i_reg] = _to_sheet_date(r[i_reg])
            r[i_visit] = _to_sheet_date(r[i_visit])
            # 신청자 칸만 마스킹 해제값으로 갈아 끼운다
            # (목록칸은 '이*미 +82 010****1550' 이라 그대로 쓰면 쓸모가 없다)
            r[i_who] = "\n".join(x for x in (it.get("name", ""),
                                             it.get("phone", "")) if x)
            rows.append(r)
        return rows

    def dashboard_rows(self, items: list) -> list:
        # [이름, 내용=관심 시술/이벤트, 시각=신청일시, 연락처]
        return [[it.get("name", ""),
                 it.get("관심 시술 옵션") or it.get("관심 이벤트", ""),
                 _to_sheet_date(it.get("reg", "")),
                 it.get("phone", "")] for it in items]

    def after_write(self, ws) -> None:
        # 머리글은 사용자가 이미 만들어 둔 것을 그대로 둔다(덮지 않는다).
        # 날짜 서식만 맞춘다 — B 신청일시, F 내원일시.
        ws.format("B3:B1000", {"numberFormat": {"type": "DATE_TIME",
                                                "pattern": "yyyy-mm-dd hh:mm"}})
        ws.format("F3:F1000", {"numberFormat": {"type": "DATE_TIME",
                                                "pattern": "yyyy-mm-dd hh:mm"}})

    def _scrape(self, driver):
        return []


class ByulstarBase(BaseChannel):
    """byulstar 자사 관리자 공통 로그인(온라인상담/온라인예약 공유). LIST_URL·scrape는 하위에서."""
    LOGIN_URL = "https://www.byulstar.com/manager/login.php"
    USER_ID, USER_PW = account("byulstar")

    def is_logged_in(self, driver) -> bool:
        # 미로그인 시 '로그인 후 이용' alert → 닫고 login.php 로 튕김
        from selenium.common.exceptions import NoAlertPresentException
        try:
            driver.switch_to.alert.accept()
            return False                       # alert = 미로그인
        except NoAlertPresentException:
            pass
        except Exception:
            pass
        return "login" not in driver.current_url.lower()

    # 로그인 폼(login.php) — 공통부가 이 값으로 폼/버튼을 찾는다.
    # URL 표식은 'login'(login.php) — 로그인 후엔 counsel_list.php 등으로 나간다.
    ID_SELECTORS = ("#mId", "input[name='mId']")
    PW_SELECTORS = ("#mPw", "input[name='mPw']", "input[type='password']")
    EXTRA_LOGIN_BUTTONS = (("css", "input[value='LOGIN']"),)
    LOGIN_URL_MARK = "login"
    FILL_WITH_KEYS = True       # 평범한 PHP 폼 — 실제 키 입력이 확실하다

    def _prepare_submit(self, driver) -> None:
        """자동로그인 체크(세션 유지) — 재로그인 자체를 줄인다."""
        from selenium.webdriver.common.by import By
        try:
            chk = driver.find_element(By.CSS_SELECTOR, "input[name='autologin']")
            if not chk.is_selected():
                chk.click()
        except Exception:
            pass

    def login(self, driver) -> bool:
        """byulstar 관리자 자동 로그인(온라인상담·온라인예약 공용 세션).
        LOGIN 버튼 클릭은 공통부가 폴백까지 처리한다."""
        return self._do_login_flow(driver)

    @staticmethod
    def select_value(row) -> str:
        """행 안의 첫 select 선택값 반환(확인유무/신규구분 등 상태 드롭다운)."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import Select
        try:
            s = row.find_elements(By.TAG_NAME, "select")
            if s:
                return Select(s[0]).first_selected_option.text.strip()
        except Exception:
            pass
        return ""


@register
class OnlineConsultChannel(ByulstarBase):
    key, name, color = "online_consult", "온라인상담", "#1E90FF"
    LIST_URL = "https://www.byulstar.com/manager/main/counsel/counsel_list.php"

    # 시트 매핑: counsel_list td#0~#10 → '온라인상담' 탭 B~L (헤더 순서 동일)
    #   B번호 C답변여부 D신규구분 E상담분야 F제목 G작성자 H연락가능한시간
    #   I등록일 J답변일 K선택삭제 L ip
    # 필터: 신규구분(td.newbi select)의 선택값이 '미분류'인 행만(=CS 미분류/미확인).
    SHEET_TAB = "온라인상담"
    SHEET_START = "B3"
    SHEET_CLEAR = "B3:L1000"
    TARGET_NEWBI = "미분류"

    @staticmethod
    def _newbi_value(driver, row) -> str:
        """행의 신규구분 select 선택값(미분류/신규/불량 등) 반환."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import Select
        try:
            for s in row.find_elements(By.CSS_SELECTOR, "td.newbi select, select"):
                if s.tag_name == "select":
                    return Select(s).first_selected_option.text.strip()
        except Exception:
            pass
        try:                                   # JS 폴백
            return driver.execute_script(
                "var s=arguments[0].querySelector('select');"
                "return s?s.options[s.selectedIndex].text.trim():'';", row) or ""
        except Exception:
            return ""

    def scrape(self, driver) -> List[dict]:
        """counsel_list 에서 신규구분이 '미분류'인 행만 B~L로 추출. 실패 시 예외(시트 보호)."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        WebDriverWait(driver, 20).until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, "#AllCheckFrm > table > tbody > tr")))
        time.sleep(1)

        rows = driver.find_elements(By.CSS_SELECTOR, "#AllCheckFrm > table > tbody > tr")
        self.signature["목록 머리글"] = _table_heads(driver, "#AllCheckFrm > table")
        self.row_keys = []
        out = []
        for row in rows:
            tds = row.find_elements(By.TAG_NAME, "td")
            if len(tds) < 11:
                continue
            self.row_keys.append(tds[0].text.strip())
            newbi = self._newbi_value(driver, row)
            if newbi != self.TARGET_NEWBI:          # '미분류' 아닌 행 제외
                continue
            out.append({
                "no": tds[0].text.strip(),
                "answered": tds[1].text.strip(),
                "newbi": newbi,
                "field": tds[3].text.strip(),
                "title": " ".join(_cell_lines(tds[4])),
                "writer": tds[5].text.strip(),
                "contact_time": tds[6].text.strip(),
                "reg": tds[7].text.strip(),
                "ans": tds[8].text.strip(),
                "del": tds[9].text.strip(),
                "ip": tds[10].text.strip(),
            })
        return out

    def to_sheet_rows(self, items: list) -> list:
        return [[it["no"], it["answered"], it["newbi"], it["field"], it["title"],
                 it["writer"], it["contact_time"], _to_sheet_date(it["reg"]),
                 _to_sheet_date(it["ans"]), it["del"], it["ip"]] for it in items]

    def dashboard_rows(self, items: list) -> list:
        # [이름=작성자, 내용=제목, 시각=등록일, 연락처=제목에서 추출]
        out = []
        for it in items:
            m = re.search(r"01[016789][-\s]?\d{3,4}[-\s]?\d{4}", it["title"])
            out.append([it["writer"], it["title"], _to_sheet_date(it["reg"]),
                        m.group(0) if m else ""])
        return out

    def after_write(self, ws) -> None:
        # I 등록일 / J 답변일 날짜 표시서식
        for col in ("I", "J"):
            ws.format(f"{col}3:{col}1000",
                      {"numberFormat": {"type": "DATE_TIME",
                                        "pattern": "yyyy-mm-dd hh:mm"}})

    def _scrape(self, driver):
        return []


@register
class OnlineBookingChannel(ByulstarBase):
    key, name, color = "online_booking", "온라인예약", "#FF9500"
    LIST_URL = "https://www.byulstar.com/manager/online/list.php"

    # 시트 매핑: list_table td#0~#9 → '온라인예약' 탭 B~K (헤더 순서 동일)
    #   B번호 C확인유무 D신규구분 E이름 F연락처 G상담부위 H희망예약시간
    #   I등록기기 J등록일 K선택삭제
    # 필터: 확인유무(td#1 select)의 선택값이 '미확인'인 행만.
    SHEET_TAB = "온라인예약"
    SHEET_START = "B3"
    SHEET_CLEAR = "B3:K1000"
    TARGET_CONFIRM = "미확인"

    def scrape(self, driver) -> List[dict]:
        """online/list.php 에서 확인유무가 '미확인'인 행만 B~K로 추출. 실패 시 예외(시트 보호)."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        WebDriverWait(driver, 20).until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, "table.list_table tbody tr")))
        time.sleep(1)

        rows = driver.find_elements(By.CSS_SELECTOR, "table.list_table tbody tr")
        self.signature["목록 머리글"] = _table_heads(driver, "table.list_table")
        self.row_keys = []
        out = []
        for row in rows:
            tds = row.find_elements(By.TAG_NAME, "td")
            if len(tds) < 10:                       # 헤더행/빈행 제외
                continue
            self.row_keys.append(tds[0].text.strip())
            confirm = self.select_value(row)         # td#1 확인유무 select 선택값
            if confirm != self.TARGET_CONFIRM:       # '미확인' 아닌 행 제외
                continue
            out.append({
                "no": tds[0].text.strip(),
                "confirm": confirm,
                "newbi": tds[2].text.strip(),
                "name": tds[3].text.strip(),
                "phone": tds[4].text.strip(),
                "area": tds[5].text.strip(),
                "want_time": tds[6].text.strip(),
                "device": tds[7].text.strip(),
                "reg": tds[8].text.strip(),
                "del": tds[9].text.strip(),
            })
        return out

    def to_sheet_rows(self, items: list) -> list:
        return [[it["no"], it["confirm"], it["newbi"], it["name"], it["phone"],
                 it["area"], _to_sheet_date(it["want_time"]), it["device"],
                 _to_sheet_date(it["reg"]), it["del"]] for it in items]

    def dashboard_rows(self, items: list) -> list:
        # [이름, 내용=상담부위, 시각=등록일, 연락처]
        return [[it["name"], it["area"], _to_sheet_date(it["reg"]), it["phone"]]
                for it in items]

    def after_write(self, ws) -> None:
        # H 희망예약시간 / J 등록일 날짜 표시서식
        for col in ("H", "J"):
            ws.format(f"{col}3:{col}1000",
                      {"numberFormat": {"type": "DATE_TIME",
                                        "pattern": "yyyy-mm-dd hh:mm"}})

    def _scrape(self, driver):
        return []


@register
class PurpleYoungChannel(BaseChannel):
    """퍼플영 파트너센터 — 상담 신청자 관리에서 '미확인' + 메모 0건만.

    로그인은 아이디/비번 뒤에 '인증번호' 2단계가 붙는다. 번호는 카톡(알림에 번호가
    안 보임) 대신 '카카오톡 수신이 불가하신가요?' → 메일로 받는다. 메일은
    psask@byuls.com(공유 메일)로 와서 웹앱 계정(ysg@byuls.com) Gmail 에도 들어오고,
    웹앱 ?relay=purplemail 이 그 메일에서 번호를 꺼내 준다(appsscript/퍼플영인증.js).
    → 사람 손 없이 로그인된다. 세션은 크롬 프로필에 남아 인증은 가끔만 필요하다.

    secrets.json 에 필요: accounts.purpleyoung(id/pw), webapp_url, relay_key
    """
    key, name, color = "purpleyoung", "퍼플영", "#7E22CE"
    LOGIN_URL = "https://partner.purpleyoung.com/login"
    LIST_URL = "https://partner.purpleyoung.com/event-applications"
    USER_ID, USER_PW = account("purpleyoung")
    # 한 번 시도할 때마다 인증 메일이 나간다 → 한 사이클에 한 번만
    LOGIN_TRY_PER_CYCLE = 1
    CODE_WAIT_SEC = 150          # 인증번호 유효 약 2분

    SHEET_TAB = "퍼플영"
    SHEET_START = "B3"
    SHEET_CLEAR = "B3:I1000"
    # B이벤트명 C선택한옵션 D이름 E휴대폰번호 F희망연락수단 G신청일시 H상담상태 I메모

    # ── 사람처럼 천천히(너무 빠르면 어색하고 차단 위험) ──────────────
    @staticmethod
    def _pause(a=0.8, b=1.6):
        time.sleep(random.uniform(a, b))

    @staticmethod
    def _fill(box, text) -> bool:
        """통째로 넣고 값이 정확히 들어갔는지 확인(최대 3번). 클립보드는 안 쓴다."""
        from selenium.webdriver.common.keys import Keys
        for _ in range(3):
            box.send_keys(Keys.CONTROL, "a")
            box.send_keys(Keys.DELETE)
            box.send_keys(text)
            time.sleep(0.3)
            if (box.get_attribute("value") or "") == text:
                return True
        return False

    @staticmethod
    def _visible(driver, by, sel):
        return [e for e in driver.find_elements(by, sel) if e.is_displayed()]

    def _click_text(self, driver, *texts) -> bool:
        from selenium.webdriver.common.by import By
        for t in texts:
            for xp in (f"//button[normalize-space(.)='{t}']",
                       f"//*[@role='button' or self::a or self::div or self::span]"
                       f"[normalize-space(.)='{t}']"):
                els = self._visible(driver, By.XPATH, xp)
                if els:
                    driver.execute_script("arguments[0].click();", els[-1])
                    return True
        return False

    @staticmethod
    def _body_text(driver) -> str:
        from selenium.webdriver.common.by import By
        try:
            return driver.find_element(By.TAG_NAME, "body").text or ""
        except Exception:
            return ""

    def _on_code_page(self, driver) -> bool:
        return "인증번호 입력" in self._body_text(driver)

    def is_logged_in(self, driver) -> bool:
        return "/login" not in driver.current_url and not self._on_code_page(driver)

    def _settle(self, driver, a=1.5, b=3.0, timeout=30) -> None:
        """페이지 로딩이 끝날 때까지(최대 timeout 초) 기다린 뒤 a~b 초 더 쉰다.
        인터넷이 느릴 때 반쯤 그려진 화면을 읽지 않게 한다."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                if driver.execute_script("return document.readyState") == "complete":
                    break
            except Exception:
                pass
            time.sleep(0.5)
        self._pause(a, b)

    # ── 인증번호: 웹앱이 Gmail 에서 찾아 준다 ────────────────────
    def _mail_code(self, since: float) -> str:
        key = SECRETS.get("relay_key", "")
        if not (WEBAPP_URL and key):
            return ""
        import requests
        try:
            r = requests.get(WEBAPP_URL, timeout=20, params={
                "relay": "purplemail", "key": key, "since": int(since)})
            t = (r.text or "").strip()
        except Exception as e:
            print(f"[{self.name}] 인증번호 조회 오류: {e}")
            return ""
        if t.startswith("OK "):
            return re.sub(r"\D", "", t[3:])
        if t != "WAIT":
            print(f"[{self.name}] 인증번호 조회 응답: {t[:100]}")
        return ""

    def _wait_code(self, since: float) -> str:
        end = time.time() + self.CODE_WAIT_SEC
        while time.time() < end:
            c = self._mail_code(since)
            if c:
                return c
            time.sleep(5)
        return ""

    # ── 텔레그램 인증 카드(카카오 추가인증과 같은 모양) ──────────────
    # 수집기가 인증메일을 요청한 순간 카드 1장을 보내고, 그 메시지를 고쳐 가며
    # 요청 → 번호 수신 → 로그인 완료를 이어 적는다. 카드 없이 인증메일이 왔다면
    # 사람이 직접 로그인한 것이다(누가 요청했는지 구분용).
    def _card_step(self, icon: str, text: str) -> None:
        self._card_steps = (getattr(self, "_card_steps", None) or []) + [
            f"{icon} <code>{time.strftime('%H:%M:%S')}</code> {text}"]
        self._card_send()

    def _card_send(self, tail: str = "") -> None:
        if not telegram_enabled():
            return
        text = ("🔐 <b>퍼플영 로그인 인증</b> · 수집기가 요청\n\n"
                + "\n".join(getattr(self, "_card_steps", None) or [])
                + (f"\n\n{tail}" if tail else "") + _collector_footer())
        try:
            if not edit_telegram(getattr(self, "_card_msg", 0), text):
                self._card_msg = send_telegram_id(text)
        except Exception as e:
            print(f"[{self.name}] 텔레그램 인증 카드 오류: {e}")

    def _card_fail(self, why: str) -> bool:
        """로그인 실패 사유를 남기고, 카드가 이미 나갔으면 실패로 마무리한다."""
        self.login_error = why
        if getattr(self, "_card_msg", 0):
            self._card_step("❌", _esc_html(why))
            spent = int(time.time() - self._card_t0)
            self._card_send(f"⚠️ 인증 실패 — 다음 사이클에 다시 시도합니다 "
                            f"(요청부터 {spent // 60}분 {spent % 60}초)")
        return False

    def login(self, driver) -> bool:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        self._card_msg, self._card_steps = 0, []
        self.login_attempted = False
        self.login_error = ""
        if not (self.USER_ID and self.USER_PW):
            self.login_error = "secrets.json 에 퍼플영 계정(accounts.purpleyoung)이 없습니다"
            return False
        if not (WEBAPP_URL and SECRETS.get("relay_key")):
            self.login_error = "secrets.json 에 webapp_url / relay_key 가 없습니다(인증번호 조회용)"
            return False

        driver.get(self.LOGIN_URL)
        try:
            pw_box = WebDriverWait(driver, 20).until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, "input[type='password']")))
        except Exception:
            if self.is_logged_in(driver):          # 이미 로그인돼 있어 튕겨 나감
                return True
            self.login_error = "로그인 화면이 열리지 않았습니다"
            return False
        ids = self._visible(driver, By.CSS_SELECTOR,
                            "input[type='text'], input[type='email'], input:not([type])")
        if not ids:
            self.login_error = "아이디 입력칸을 찾지 못했습니다"
            return False
        self._pause(1.0, 2.0)
        for box, val in ((ids[0], self.USER_ID), (pw_box, self.USER_PW)):
            box.click()
            self._pause(0.3, 0.6)
            if not self._fill(box, val):
                self.login_error = "아이디/비밀번호 입력이 반영되지 않았습니다"
                return False
            self._pause(0.6, 1.2)
        self._pause(0.8, 1.5)
        self.login_attempted = True
        if not self._click_text(driver, "로그인"):
            pw_box.send_keys(Keys.ENTER)

        try:
            WebDriverWait(driver, 15).until(
                lambda d: self._on_code_page(d) or self.is_logged_in(d))
        except Exception:
            self.login_error = "로그인 버튼 뒤 화면이 바뀌지 않았습니다(아이디/비번 확인)"
            return False
        if self.is_logged_in(driver):
            return True

        # 인증번호 — 카톡 대신 메일로 받는다
        since = time.time() - 30                   # PC·구글 시계 차이 여유
        links = self._visible(
            driver, By.XPATH,
            "//*[contains(normalize-space(.), '카카오톡 수신이 불가')]"
            "[not(.//*[contains(normalize-space(.), '카카오톡 수신이 불가')])]")
        if not links:
            self.login_error = "'카카오톡 수신이 불가하신가요?' 링크를 찾지 못했습니다"
            return False
        self._pause(1.5, 2.5)
        driver.execute_script("arguments[0].click();", links[-1])
        self._pause(1.5, 2.5)
        if self._click_text(driver, "확인", "발송", "메일 발송", "보내기"):
            self._pause(1.2, 2.0)
        print(f"[{self.name}] 인증번호 메일 요청 — Gmail 에서 번호를 기다립니다")
        self._card_t0 = time.time()
        self._card_step("📨", "이메일로 인증번호 요청")
        code = self._wait_code(since)
        if not code:
            return self._card_fail(f"{self.CODE_WAIT_SEC}초 안에 인증 메일 번호를 받지 못했습니다")
        self._card_step("📩", f"인증번호 <b>{_esc_html(code)}</b> 메일 수신 "
                              f"(요청 {int(time.time() - self._card_t0)}초 뒤)")

        boxes = [e for e in self._visible(driver, By.CSS_SELECTOR, "input")
                 if (e.get_attribute("type") or "text") in ("text", "tel", "number")]
        if not boxes:
            return self._card_fail("인증번호 입력칸을 찾지 못했습니다")
        box = boxes[-1]
        self._pause(1.0, 2.0)
        box.click()
        self._pause(0.3, 0.6)
        if not self._fill(box, code):
            return self._card_fail("인증번호 입력이 반영되지 않았습니다")
        self._pause(0.8, 1.5)
        if not self._click_text(driver, "확인"):
            box.send_keys(Keys.ENTER)
        try:
            WebDriverWait(driver, 15).until(lambda d: self.is_logged_in(d))
        except Exception:
            return self._card_fail("인증번호 확인 뒤 넘어가지 않았습니다(번호 만료/불일치)")
        print(f"[{self.name}] 인증 완료 — 로그인됨")
        self._card_step("🔓", "번호 입력 → 로그인 완료")
        spent = int(time.time() - self._card_t0)
        self._card_send(f"✅ 인증 완료 — 수집을 계속합니다 (요청부터 {spent // 60}분 {spent % 60}초)")
        self._settle(driver, 3.0, 5.0)           # 로그인 직후 바로 목록으로 뛰지 않게
        return True

    # ── 상담 신청자 관리 ─────────────────────────────────────────
    _JS_TABLE = r"""
    const t = [...document.querySelectorAll('table')]
      .find(t => /상담\s*상태/.test(t.innerText) && /메모/.test(t.innerText));
    if (!t) return null;
    const hs = [...t.querySelectorAll('thead th, thead td')].map(e => e.innerText.trim());
    const rows = [...t.querySelectorAll('tbody tr')].map(
      tr => [...tr.querySelectorAll('td')].map(td => td.innerText.trim()));
    return [hs, rows];
    """

    @staticmethod
    def _kdate(s: str) -> str:
        """'2026-12-08 오후 03:18' → '2026-12-08 15:18'. 못 읽으면 원문."""
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})\s*(오전|오후)\s*(\d{1,2}):(\d{2})", s or "")
        if not m:
            return _to_sheet_date(s)
        h = int(m.group(5))
        if m.group(4) == "오후" and h != 12:
            h += 12
        elif m.group(4) == "오전" and h == 12:
            h = 0
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)} {h:02d}:{m.group(6)}"

    def scrape(self, driver) -> List[dict]:
        """'상담 상태'가 미확인이면서 '메모'가 0건인 행만. 표를 못 찾으면 예외(시트 보호)."""
        self._settle(driver, 1.5, 3.0)
        end = time.time() + 45                  # 느린 인터넷 대비 넉넉히
        got = None
        while time.time() < end:
            got = driver.execute_script(self._JS_TABLE)
            if got and got[0]:
                break
            time.sleep(1)
        if not got or not got[0]:
            raise RuntimeError("상담 신청자 표를 45초 안에 찾지 못했습니다(화면 구조 변경?)")
        # 행이 다 그려질 때까지 — 2초 간격으로 두 번 같은 행 수가 나와야 읽는다
        prev_n = -1
        for _ in range(10):
            time.sleep(2)
            got = driver.execute_script(self._JS_TABLE) or got
            if len(got[1]) == prev_n:
                break
            prev_n = len(got[1])
        headers, rows = got
        norm = [re.sub(r"\s", "", h) for h in headers]
        self.signature["상담표 머리글"] = [h for h in headers if h]

        def col(*keys):
            for i, h in enumerate(norm):
                if any(k in h for k in keys):
                    return i
            return -1
        ix = {k: col(*v) for k, v in {
            "event": ("이벤트명",), "option": ("옵션",), "name": ("이름",),
            "phone": ("휴대폰", "연락처"), "contact": ("희망연락",),
            "applied": ("신청일시",), "status": ("상담상태",), "memo": ("메모",)}.items()}
        if ix["status"] < 0 or ix["memo"] < 0:
            raise RuntimeError(f"'상담 상태'/'메모' 열을 찾지 못했습니다 — 머리글: {headers}")

        out = []
        self.row_keys = []
        for r in rows:
            if len(r) <= max(ix.values()):
                continue                            # '데이터 없음' 안내행 등
            get = lambda k: (r[ix[k]] if ix[k] >= 0 else "").strip()
            self.row_keys.append(f"{get('name')}|{get('applied')}")
            status = get("status").split("\n")[0].strip()    # '미확인\n\n상태 변경'
            memo_n = re.sub(r"\D", "", get("memo")) or "0"
            if status != "미확인" or memo_n != "0":
                continue
            out.append({
                "event": get("event"), "option": get("option"), "name": get("name"),
                "phone": get("phone"), "contact": get("contact"),
                "applied": self._kdate(get("applied")), "status": status,
                "memo": get("memo"),
            })
        return out

    def to_sheet_rows(self, items: list) -> list:
        return [[it["event"], it["option"], it["name"], it["phone"], it["contact"],
                 it["applied"], it["status"], it["memo"]] for it in items]

    def dashboard_rows(self, items: list) -> list:
        # [이름, 내용=이벤트명(옵션), 시각=신청일시, 연락처]
        return [[it["name"],
                 it["event"] + (f" ({it['option']})" if it["option"] else ""),
                 it["applied"], it["phone"]] for it in items]

    def after_write(self, ws) -> None:
        ws.format("G3:G1000", {"numberFormat": {"type": "DATE_TIME",
                                                "pattern": "yyyy-mm-dd hh:mm"}})

    def _scrape(self, driver):
        return []


class AdminAuthRequired(RuntimeError):
    """카카오비즈니스 '관리자 추가인증'(인증번호) 화면에 막힘.
    메시지는 '로그인 필요 — ' 로 시작해 classify_error 가 그대로 '로그인 필요'로 분류한다."""


@register
class KakaoTalkChannel(BaseChannel):
    key, name, color = "kakaotalk", "카카오톡", "#F5C400"
    LOGIN_URL = "https://center-pf.kakao.com/_hxlKxcxd/dashboard"
    LIST_URL = "https://business.kakao.com/_hxlKxcxd/chats"       # 채팅 목록
    USER_ID, USER_PW = account("kakaotalk")
    CAPTCHA_WAIT = 150      # 2단계 인증(앱 승인)을 사람이 처리할 시간
    LOGIN_SUBMIT_RETRY = 3  # 로그인 폼이 그대로 다시 뜰 때 submit 재시도 횟수
    LOGIN_HELP = "python kakao_login.py 실행 후 카카오톡 앱에서 2단계 인증 승인"
    # 카카오는 세션이 하루 안에 끊겨 사람이 자주 다시 로그인해야 한다 →
    # 자동 로그인이 안 되면 카드에 '로그인 필요' 로 띄운다.
    LOGIN_FAIL_PREFIX = "로그인 필요 — "
    # '카카오비즈니스 관리자 추가인증'(휴대폰 인증번호) 화면 문구.
    # 수집 PC 앞에 사람이 없어도 풀 수 있게 '텔레그램 원격 인증'을 쓴다
    # (_resolve_admin_auth):
    #   1) 이 화면을 처음 만나면 '인증번호 보내기'를 자동으로 누르고 텔레그램에 알림
    #   2) 번호는 둘 중 먼저 오는 것으로 입력한다
    #      · 휴대폰 자동전달: Automate 앱이 카톡 알림 → 웹앱 → 시트 '카카오인증' A1
    #      · 텔레그램: 사람이 알림에 '답장'으로 번호를 보냄
    #   3) ADMIN_AUTH_WAIT 안에 안 오면 포기 → 처음 ADMIN_AUTH_AUTO_MAX 번은
    #      ADMIN_AUTH_AUTO_GAP_MIN 간격, 그 뒤로는 ADMIN_AUTH_SLOW_GAP_MIN 간격으로
    #      풀릴 때까지 계속 자동 재시도. 텔레그램 /kakao 는 간격과 상관없이 바로 발송.
    # ⚠️ 2026-12-11 사고: 휴대폰 자동전달 앱이 멈춘 채 저녁에 막혀 3회 만에 자동 시도를
    #    접었고, 다음 날 아침 사람이 직접 풀 때까지 12시간 넘게 수집이 멈췄다.
    #    → 멈추지 않고 1시간마다 다시 시도하고(앱이 살아나면 그때 풀림),
    #      자동전달이 안 오면 90초 만에 팀원에게 할 일을 알린다.
    ADMIN_AUTH_TEXT = "관리자 추가인증"
    ADMIN_AUTH_WAIT = 300           # 번호 답장을 기다리는 최대 시간(초). 이동안 다른 채널 수집은 멈춘다
    ADMIN_AUTH_AUTO_MAX = 3         # 짧은 간격으로 자동 발송할 횟수
    ADMIN_AUTH_AUTO_GAP_MIN = 15    # 그 사이 간격(분)
    ADMIN_AUTH_SLOW_GAP_MIN = 60    # 그다음 간격(분) — ADMIN_AUTH_SLOW_UNTIL 회째까지
    ADMIN_AUTH_SLOW_UNTIL = 6
    ADMIN_AUTH_LONG_GAP_MIN = 120   # 그 뒤로 계속 자동 발송하는 간격(분)
    # 카카오의 발송 제한·잠김을 피하는 안전장치(자동·/kakao 합산):
    #   밤새 막혀도 12시간에 약 10회 → 24시간 한도 안에서 멈추지 않고 돈다.
    ADMIN_AUTH_DAY_MAX = 12         # 24시간 동안 인증번호 발송 최대 횟수
    ADMIN_AUTH_MIN_GAP_SEC = 60     # 발송 사이 최소 간격(초) — /kakao 연타 방지
    ADMIN_AUTH_BAD_MAX = 3          # 한 번 받은 번호로 입력 실패 최대 횟수(틀린 번호 연타 방지)
    # 자동전달은 보통 발송 몇 초 뒤 온다 → 이만큼 지나도 안 오면 '자동전달 고장'으로 보고
    # 팀원 대응 알림을 보낸다(한 번 막힌 동안 한 번만).
    ADMIN_AUTH_RELAY_ALERT_SEC = 90
    _AUTH_SEND_WORDS = ("보내기", "받기", "요청", "발송", "전송")
    _AUTH_OK_WORDS = ("확인", "인증하기", "인증완료", "완료", "다음", "인증")
    # 세션 만료 시 뜨는 '로그인할 카카오계정 선택'(간편로그인) 목록의 계정 항목
    ACCOUNT_PICK_SEL = "ul.list_easy a.wrap_profile"
    ACCOUNT_PICK_RETRY = 6  # 계정 클릭이 씹힐 때 재클릭 횟수(내 계정 클릭이라 위험 없음)

    # 시트 매핑: a.link_chat 블록 → '카카오톡' 탭
    #   B 카톡이름(span.txt_name) C 내용(p.txt_info) D 시각(span.txt_date) E 개수(span.num_round)
    # 필터: num_round >= 1(안 읽은 채팅)만.
    SHEET_TAB = "카카오톡"
    SHEET_START = "B3"
    SHEET_CLEAR = "B3:F1000"

    # ── 카카오 예약(예약하기 파트너센터) ──────────────────────────
    # 채팅 목록 다음 단계로 매 사이클 확인한다(강남언니 Q&A 와 같은 방식).
    # 예약상태 '예약신청' = 확정대기 = CS 가 아직 확정/거절하지 않은 건.
    # 예약신청일시는 상세 팝업을 열 필요 없이 목록 표의 오른쪽 열에 이미 있다
    # (가로 스크롤로 가려져 있을 뿐) → 표 머리글 이름으로 열을 찾아 읽는다.
    # ⚠️ /booking/reservation 을 바로 열면 파트너가 안 정해져 /booking 첫 화면으로
    #    튕긴다 → 사이트 왼쪽 메뉴와 같은 redirect 주소로 파트너(319756)를 지정해 연다.
    BOOKING_URL = ("https://business.kakao.com/booking/redirect"
                   "?partnerId=319756&redirectUri=%2Freservation")
    BOOKING_STATUS = "예약신청"
    # 대시보드 '내용' 앞 표식 — Index.html SUBKINDS 가 이걸로 '카카오 예약' 꼬리표를 단다.
    BOOKING_MARK = "[예약] "
    # 시트 블록: 같은 '카카오톡' 탭의 H열 이후. 채팅 블록(B3:F1000)과 안 겹친다.
    BOOKING_START = "H3"
    BOOKING_CLEAR = "H3:L1000"
    BOOKING_HEADER_CELL = "H2"
    BOOKING_HEADERS = ["예약신청일시", "예약자명", "상품명", "연락처", "예약번호"]
    SHEET_CLEAR_EXTRA = (BOOKING_CLEAR,)

    @staticmethod
    def _at_login(driver) -> bool:
        u = driver.current_url
        return "accounts.kakao.com" in u or "/login" in u.lower()

    def _at_admin_auth(self, driver) -> bool:
        """'카카오비즈니스 관리자 추가인증' 화면인지(본문 글자로 판별)."""
        try:
            body = driver.execute_script(
                "return document.body ? document.body.innerText : '';") or ""
        except Exception:
            return False
        return self.ADMIN_AUTH_TEXT.replace(" ", "") in body.replace(" ", "")

    def _admin_auth_error(self, driver) -> RuntimeError:
        how = ("텔레그램에 /kakao 를 보내면 인증번호를 다시 요청합니다"
               if telegram_enabled() else "그 PC 브라우저에서 직접 인증해 주세요")
        return AdminAuthRequired(
            "로그인 필요 — 카카오비즈니스 관리자 추가인증(인증번호) 화면입니다. "
            f"{how} (현재 주소: {driver.current_url[:80]})")

    # ── 관리자 추가인증 원격 처리(텔레그램) ─────────────────────────
    # 화면 구조를 미리 알 수 없어 '보이는 버튼·입력칸의 글자'로 찾는다.
    # 못 찾으면 화면 캡처와 버튼 목록을 텔레그램으로 보내 사람이 바로 보게 한다.
    _VISIBLE_JS = r"""
var sel = arguments[0], out = [];
document.querySelectorAll(sel).forEach(function(e){
  var r = e.getBoundingClientRect();
  if (r.width < 1 || r.height < 1) return;
  var st = getComputedStyle(e);
  if (st.visibility === 'hidden' || st.display === 'none') return;
  var t = (e.innerText || e.value || '').replace(/\s+/g, '');
  var hint = [e.placeholder, e.name, e.id, e.getAttribute('aria-label'),
              e.getAttribute('title')].join(' ').toLowerCase();
  out.push([e, t, !!e.disabled || e.getAttribute('aria-disabled') === 'true',
            (e.type || '').toLowerCase(), hint, !!e.readOnly]);
});
return out;
"""
    _BTN_SEL = "button,a,[role=button],input[type=button],input[type=submit],label"

    def _visible(self, driver, sel: str) -> list:
        try:
            return driver.execute_script(self._VISIBLE_JS, sel) or []
        except Exception:
            return []

    def _in_any_frame(self, driver, finder):
        """본문 → iframe 순서로 finder(driver) 를 돌려 처음 찾은 결과를 준다.
        찾은 iframe 에 들어가 있는 상태로 돌아온다(호출한 쪽이 default_content 로 복귀)."""
        from selenium.webdriver.common.by import By
        driver.switch_to.default_content()
        hit = finder(driver)
        if hit:
            return hit
        for fr in driver.find_elements(By.TAG_NAME, "iframe"):
            try:
                driver.switch_to.default_content()
                driver.switch_to.frame(fr)
                hit = finder(driver)
                if hit:
                    return hit
            except Exception:
                continue
        driver.switch_to.default_content()
        return None

    def _find_send_btn(self, driver):
        best, score = None, -1
        for el, t, dis, *_ in self._visible(driver, self._BTN_SEL):
            if dis or not ("인증" in t or "번호" in t or "카카오톡" in t):
                continue
            if not any(w in t for w in self._AUTH_SEND_WORDS):
                continue
            s = 2 if "카카오톡" in t or "톡" in t else 1
            if s > score:
                best, score = el, s
        return best

    def _find_code_input(self, driver):
        cands = [r for r in self._visible(driver, "input")
                 if r[3] in ("", "text", "tel", "number", "password")
                 and not r[2] and not r[5]]
        for r in cands:
            if any(k in r[4] for k in ("인증", "code", "auth", "번호", "otp")):
                return r[0]
        return cands[0][0] if len(cands) == 1 else None

    def _find_ok_btn(self, driver):
        rows = [r for r in self._visible(driver, self._BTN_SEL) if not r[2]]
        for w in self._AUTH_OK_WORDS:               # 정확히 같은 글자 우선
            for el, t, *_ in rows:
                if t == w:
                    return el
        for el, t, *_ in rows:                      # '확인' 이 들어간 버튼(발송 버튼 제외)
            if "확인" in t and not any(w in t for w in self._AUTH_SEND_WORDS):
                return el
        return None

    @staticmethod
    def _take_alert(driver) -> str:
        """브라우저 알림창이 떠 있으면 글자를 읽고 닫는다."""
        try:
            a = driver.switch_to.alert
            txt = a.text or ""
            a.accept()
            return txt
        except Exception:
            return ""

    def _auth_debug(self, driver) -> str:
        """텔레그램 보고용: 지금 화면에 보이는 버튼/입력칸 글자 요약."""
        try:
            driver.switch_to.default_content()
            btns = [t for _, t, *_ in self._visible(driver, self._BTN_SEL) if t][:15]
            ins = [h.strip() for *_, h, _ in self._visible(driver, "input")][:5]
            return f"버튼: {', '.join(btns) or '-'}\n입력칸: {', '.join(ins) or '-'}"
        except Exception as e:
            return f"(화면 읽기 실패: {e})"

    def _auth_report(self, driver, title: str) -> None:
        """실패 보고: 글 + 화면 캡처."""
        body = f"{title}\n<code>{_esc_html(self._auth_debug(driver))}</code>"
        send_telegram(body)
        try:
            send_telegram_photo(driver.get_screenshot_as_png(), "카카오 추가인증 화면")
        except Exception:
            pass

    # 실제 화면(2026-12 확인):
    #   ① '인증번호 발송' 버튼 → ② '인증번호 6자리' 입력칸(제한시간 표시)
    #   → ③ 번호를 넣으면 카카오가 확인(✔)한 뒤 '완료' 버튼이 켜짐
    #   → ④ 페이지 안 팝업 '관리자 추가인증이 완료되었습니다.' + '확인' 버튼
    #   ④ 팝업 뒤에도 제목 '관리자 추가인증' 이 그대로 보이므로, 팝업 문구로 성공을 판단한다.
    AUTH_DONE_TEXT = "추가인증이완료"

    def _body_text(self, driver) -> str:
        try:
            driver.switch_to.default_content()
            return (driver.execute_script(
                "return document.body ? document.body.innerText : '';") or "").replace(" ", "")
        except Exception:
            return ""

    # 카카오 예약/내 채팅 쪽은 바로 발송 화면이 아니라 안내 화면이 먼저 뜬다(2026-12 확인):
    #   '관리자 추가인증을 해주세요.' + 노란 [관리자 추가인증] · [인증 설정 변경]
    #   → [관리자 추가인증] 을 눌러야 '인증번호 전송' 화면이 나온다.
    #   ⚠️ [인증 설정 변경] 은 추가인증을 OFF 로 바꾸는 버튼 — 절대 누르지 않는다.
    AUTH_ENTRY_TEXT = "관리자추가인증"

    def _find_entry_btn(self, driver):
        for el, t, dis, *_ in self._visible(driver, self._BTN_SEL):
            if not dis and t == self.AUTH_ENTRY_TEXT:
                return el
        return None

    def _open_auth_entry(self, driver) -> bool:
        """안내 화면의 [관리자 추가인증] 을 눌러 발송 화면으로 넘어간다(눌렀으면 True).
        새 창(팝업)으로 열리면 그 창으로 옮겨 간다 — 끝나면 _auth_back_main 으로 복귀."""
        if not getattr(self, "_auth_main", None):
            self._auth_main = driver.current_window_handle
        before = set(driver.window_handles)
        btn = self._in_any_frame(driver, self._find_entry_btn)
        if not (btn and self._safe_click(driver, btn)):
            driver.switch_to.default_content()
            return False
        self._alog("안내 화면 → [관리자 추가인증] 누름")
        end = time.monotonic() + 10
        while time.monotonic() < end:
            time.sleep(1.0)
            new = [h for h in driver.window_handles if h not in before]
            if new:
                self._auth_popup = new[-1]
                driver.switch_to.window(new[-1])
                self._alog("인증 창(새 창)으로 이동")
                time.sleep(2.0)
                break
            driver.switch_to.default_content()
            if self._in_any_frame(driver, self._find_send_btn):
                break
        driver.switch_to.default_content()
        return True

    def _auth_back_main(self, driver) -> None:
        """인증용 새 창을 열었으면 닫고(아직 열려 있으면) 원래 창으로 돌아간다.
        ⚠️ 다른 채널 탭이 같은 브라우저에 있으므로 우리가 연 팝업 하나만 닫는다."""
        main = getattr(self, "_auth_main", None)
        popup = getattr(self, "_auth_popup", None)
        self._auth_main = self._auth_popup = None
        if not main:
            return
        try:
            handles = driver.window_handles
            if popup and popup in handles and popup != main:
                driver.switch_to.window(popup)
                driver.close()
            if main in handles:
                driver.switch_to.window(main)
        except Exception:
            try:
                driver.switch_to.window(main)
            except Exception:
                pass

    def _find_send_or_entry(self, driver):
        """발송 버튼을 찾고, 없으면 안내 화면의 [관리자 추가인증] 을 먼저 누른 뒤 다시 찾는다."""
        btn = self._in_any_frame(driver, self._find_send_btn)
        if not btn and self._open_auth_entry(driver):
            btn = self._in_any_frame(driver, self._find_send_btn)
        return btn

    def _click_send(self, driver) -> bool:
        """'인증번호 발송/전송' 누르기. 안내 화면이면 [관리자 추가인증] 부터 누른다.
        이미 눌러서 버튼이 사라진 상태(입력 단계·시간 초과)면
        새로고침해 첫 화면으로 되돌린 뒤 한 번 더 찾는다."""
        btn = self._find_send_or_entry(driver)
        if not btn:
            driver.switch_to.default_content()
            try:
                driver.refresh()
                time.sleep(4.0)
            except Exception:
                return False
            btn = self._find_send_or_entry(driver)
        if not btn:
            driver.switch_to.default_content()
            return False
        ok = self._safe_click(driver, btn)
        time.sleep(2.0)
        self._take_alert(driver)                    # '발송되었습니다' 류 알림창
        driver.switch_to.default_content()
        return ok

    def _click_text_btn(self, driver, word: str) -> bool:
        """글자가 정확히 word 인 보이는(켜진) 버튼 클릭."""
        for el, t, dis, *_ in self._visible(driver, self._BTN_SEL):
            if t == word and not dis:
                return self._safe_click(driver, el)
        return False

    def _enter_code(self, driver, code: str) -> tuple:
        """번호 입력 → 완료 → 완료 팝업 '확인'. (성공여부, 사유)"""
        from selenium.webdriver.common.keys import Keys
        inp = self._in_any_frame(driver, self._find_code_input)
        if not inp:
            driver.switch_to.default_content()
            return False, "인증번호 입력칸을 찾지 못했습니다"
        try:
            # 리액트 입력칸이라 clear() 만으로는 값이 안 지워질 수 있다 → 전체선택 후 지움
            inp.send_keys(Keys.CONTROL, "a")
            inp.send_keys(Keys.DELETE)
            inp.send_keys(code)
        except Exception as e:
            driver.switch_to.default_content()
            return False, f"번호 입력 실패: {e}"
        # 카카오가 번호를 확인(✔)해야 '완료'가 켜진다 → 켜질 때까지 잠깐 기다림
        ok_btn = None
        end = time.monotonic() + 10
        while time.monotonic() < end:
            ok_btn = self._find_ok_btn(driver)      # 입력칸과 같은 프레임에서 찾는다
            if ok_btn:
                break
            time.sleep(0.5)
        if not (ok_btn and self._safe_click(driver, ok_btn)):
            try:
                inp.send_keys(Keys.ENTER)
            except Exception:
                pass
        time.sleep(1.5)
        msg = self._take_alert(driver)
        driver.switch_to.default_content()
        end = time.monotonic() + 15
        while time.monotonic() < end:
            if self.AUTH_DONE_TEXT in self._body_text(driver):
                # ④ 완료 팝업 → '확인' 을 눌러 닫는다(못 눌러도 인증 자체는 끝난 상태)
                if not self._click_text_btn(driver, "확인"):
                    self._in_any_frame(driver, lambda d: self._click_text_btn(d, "확인"))
                    driver.switch_to.default_content()
                time.sleep(2.0)
                return True, ""
            if not self._at_admin_auth(driver):
                return True, ""
            time.sleep(1.0)
            msg = msg or self._take_alert(driver)
        return False, msg or "완료를 눌렀지만 추가인증이 끝나지 않았습니다(번호 오류 또는 시간 초과)"

    # ── 텔레그램 기록 ─────────────────────────────────────────
    # 쉬는 동안에도 '잘 됐는지/어디서 막혔는지'를 텔레그램만 보고 알 수 있게
    # 단계마다 시각을 남기고, 끝(성공·실패·중단)날 때 시간순 기록을 함께 보낸다.
    def _alog(self, text: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {text}"
        self._auth_log = (getattr(self, "_auth_log", None) or []) + [line]
        print(f"[{self.name}] 추가인증 · {text}")

    def _alog_text(self) -> str:
        lines = getattr(self, "_auth_log", None) or []
        return ("\n\n<b>진행 기록</b>\n<code>" + _esc_html("\n".join(lines[-20:]))
                + "</code>") if lines else ""

    def _auth_attempts(self) -> str:
        return (f"자동 시도 {self._auth_auto_n}회째 · "
                f"24시간 발송 {self._auth_sends_24h()}/{self.ADMIN_AUTH_DAY_MAX}")

    def _auth_gap_min(self) -> int:
        """다음 자동 발송까지 간격(분): 처음 몇 번은 짧게, 갈수록 길게(멈추지는 않음)."""
        n = self._auth_auto_n
        if n < self.ADMIN_AUTH_AUTO_MAX:
            return self.ADMIN_AUTH_AUTO_GAP_MIN
        if n < self.ADMIN_AUTH_SLOW_UNTIL:
            return self.ADMIN_AUTH_SLOW_GAP_MIN
        return self.ADMIN_AUTH_LONG_GAP_MIN

    # ── 발송 횟수 안전장치(카카오 쪽 발송 제한·계정 잠김 방지) ─────────
    # 자동·/kakao 를 모두 합쳐 센다. '막힘'이 풀려도 초기화하지 않는다(24시간 기준).
    def _auth_sends_24h(self) -> int:
        cut = time.time() - 24 * 3600
        self._auth_sends = [t for t in (getattr(self, "_auth_sends", None) or []) if t > cut]
        return len(self._auth_sends)

    def _auth_send_block(self) -> str:
        """지금 인증번호를 보내면 안 되는 이유(보내도 되면 빈 문자열)."""
        if self._auth_sends_24h() >= self.ADMIN_AUTH_DAY_MAX:
            nxt = time.strftime("%H:%M", time.localtime(min(self._auth_sends) + 24 * 3600))
            return (f"24시간 발송 한도 {self.ADMIN_AUTH_DAY_MAX}회에 도달 — "
                    f"{nxt} 이후 다시 보낼 수 있습니다")
        last = max(self._auth_sends) if self._auth_sends else 0
        gap = time.time() - last
        if gap < self.ADMIN_AUTH_MIN_GAP_SEC:
            return (f"방금 보냈습니다 — {int(self.ADMIN_AUTH_MIN_GAP_SEC - gap) + 1}초 뒤에 "
                    "다시 요청해 주세요")
        return ""

    def _auth_gap_left(self) -> float:
        """발송 최소 간격(1분)까지 남은 초. 지났으면 0."""
        last = max(getattr(self, "_auth_sends", None) or [0])
        return max(0.0, self.ADMIN_AUTH_MIN_GAP_SEC - (time.time() - last))

    def _auth_stopped(self) -> str:
        """지금 멈춰 있는 수집 이름. 예약에서 막힌 것이면 채팅은 이미 읽은 뒤다."""
        return ("카카오 예약" if getattr(self, "_auth_where", "") == "카카오 예약"
                else "카카오톡·카카오 예약")

    def _auth_click_send(self, driver) -> str:
        """안전장치를 거쳐 '인증번호 발송'을 누른다. '' = 보냄, 그 밖엔 못 보낸 이유."""
        why = self._auth_send_block()
        if why:
            return why
        if not self._click_send(driver):
            return "'인증번호 발송' 버튼을 찾지 못했습니다"
        self._auth_sends.append(time.time())
        return ""

    # 팀원 누구나 할 수 있는 대응 방법(카드·자동전달 고장 알림에 같이 붙인다)
    _TEAM_GUIDE = ("<b>👥 팀원 대응 방법</b>\n"
                   "① 카카오 인증 휴대폰 주인에게 '카카오비즈니스 인증번호'를 받는다\n"
                   "② 그 6자리 번호를 <b>이 메시지에 답장</b>으로 보낸다\n"
                   "③ 번호가 오래됐거나 시간이 지났으면 /kakao 로 새 번호를 요청한 뒤 ①부터")

    # ── 텔레그램 인증 알림 한 장 ───────────────────────────────
    # '필요' 알림 하나만 보내고, 그 메시지를 고쳐 가며 발송 → 번호 수신 → 완료를 이어 적는다.
    def _auth_card(self, guide: bool, tail: str = "") -> str:
        where = getattr(self, "_auth_where", "")
        head = "🔐 <b>카카오 관리자 추가인증 필요</b>" + (f" · {where}" if where else "")
        steps = getattr(self, "_auth_steps", None) or []
        body = "\n".join(steps)
        if guide:
            wait_min = self.ADMIN_AUTH_WAIT // 60
            body += ("\n\n휴대폰 자동전달(Automate 앱)이 켜져 있으면 1분 안에 자동으로 처리됩니다.\n"
                     f"안 되면 아래처럼 해 주세요 ({wait_min}분 안 · {self._auth_attempts()})\n\n"
                     + self._TEAM_GUIDE)
        return head + "\n\n" + body + (f"\n\n{tail}" if tail else "") + _collector_footer()

    def _auth_step(self, icon: str, text: str) -> None:
        self._auth_steps = (getattr(self, "_auth_steps", None) or []) + [
            f"{icon} <code>{time.strftime('%H:%M:%S')}</code> {text}"]

    def _auth_card_update(self, guide: bool, tail: str = "") -> None:
        """카드 메시지를 고친다. 고치지 못하면(메시지 없음·오류) 새로 보낸다."""
        text = self._auth_card(guide, tail)
        if not edit_telegram(getattr(self, "_auth_msg", 0), text):
            self._auth_msg = send_telegram_id(text)

    def _resolve_admin_auth(self, driver, where: str = "") -> bool:
        """관리자 추가인증 화면을 휴대폰 자동전달/텔레그램 답장으로 푼다. 풀었으면 True.
        예상 못 한 오류도 텔레그램에 남기고 False(=기존처럼 '로그인 필요')로 끝낸다.
        인증용 새 창을 열었으면 성공·실패와 상관없이 닫고 원래 창으로 돌아온다."""
        self._auth_where = where
        try:
            return self._resolve_admin_auth_inner(driver)
        except Exception as e:
            self._alog(f"오류: {e.__class__.__name__}: {str(e)[:120]}")
            try:
                self._auth_report(driver, "💥 <b>카카오 추가인증 처리 중 오류</b>"
                                          + self._alog_text())
            except Exception:
                send_telegram("💥 <b>카카오 추가인증 처리 중 오류</b>" + self._alog_text())
            try:
                driver.switch_to.default_content()
            except Exception:
                pass
            return False
        finally:
            self._auth_back_main(driver)

    def _resolve_admin_auth_inner(self, driver) -> bool:
        """같은 '막힘' 동안 처음 ADMIN_AUTH_AUTO_MAX 번은 AUTO_GAP_MIN 간격, 그 뒤로는
        SLOW_GAP_MIN 간격으로 풀릴 때까지 계속 자동 발송한다.
        텔레그램 /kakao 가 오면(이 채널을 도는 매 사이클에 확인) 간격과 상관없이 바로 발송한다."""
        self._auth_hit = True
        if not telegram_enabled():
            return False
        now = time.time()
        if not getattr(self, "_auth_since", 0):
            self._auth_since = now                  # 이번 '막힘'이 시작된 시각
            self._auth_auto_n = 0                   # 이번 막힘에서 자동 발송한 횟수
            self._auth_last_send = 0.0
            self._auth_relay_warned = False         # '자동전달 안 옴' 팀원 알림을 보냈는지
            self._auth_log = []
            telegram_auth_replies(now)              # 쌓여 있던 옛 메시지는 버린다
            self._alog("추가인증 화면 감지")
        # 멈추지 않는다 — 처음 몇 번은 짧은 간격, 갈수록 긴 간격으로 계속 자동 발송
        auto_ok = now - self._auth_last_send >= self._auth_gap_min() * 60
        if not auto_ok:
            wants = [k for k, _ in telegram_auth_replies(self._auth_since) if k == "resend"]
            if not wants:
                return False
            self._alog("텔레그램 /kakao 요청 받음")
        # 채팅 인증 직후 예약도 인증을 요구하면 최소 간격(1분)에 걸린다. 예전엔 여기서 포기하고
        # 다음 채널로 넘어가 예약이 15분 멈췄다(2026-12-28) → 남은 시간만 기다렸다 이어서 보낸다.
        left = self._auth_gap_left()
        if left > 0 and self._auth_sends_24h() < self.ADMIN_AUTH_DAY_MAX:
            self._alog(f"방금 번호를 보내서 {int(left) + 1}초 기다린 뒤 발송")
            time.sleep(left + 1)
            if not self._at_admin_auth(driver):     # 기다리는 사이 풀렸음
                self._alog("기다리는 사이 화면이 넘어감")
                self._auth_since = 0
                return True
            now = time.time()
        # 24시간 발송 한도(안전장치)에 걸리면 보내지 않는다.
        blocked = self._auth_send_block()
        if blocked:
            if not auto_ok:                         # /kakao 에는 이유를 답해 준다
                send_telegram(f"⛔ 인증번호를 보내지 않았습니다 — {blocked}" + _collector_footer())
            elif not getattr(self, "_auth_cap_warned", False):
                self._auth_cap_warned = True        # 자동 시도는 한 번만 알린다
                send_telegram(f"⛔ <b>카카오 인증번호 자동 발송을 잠시 멈춥니다</b>\n{blocked}.\n"
                              "카카오 계정이 잠기지 않게 하는 안전장치입니다. "
                              f"그 전까지 {self._auth_stopped()} 수집은 멈춰 있습니다."
                              + _collector_footer())
            self._auth_last_send = now              # 매 사이클 다시 검사하지 않게
            return False
        self._auth_cap_warned = False
        if auto_ok:
            self._auth_auto_n += 1
            self._alog(f"자동 시도 {self._auth_auto_n}회째 시작")
        self._auth_last_send = now
        # 진행 기록은 최근 시도 위주로만(밤새 쌓여 알림이 길어지지 않게)
        self._auth_log = self._auth_log[-12:]

        why = self._auth_click_send(driver)
        if why:
            self._alog(why)
            self._auth_report(driver, f"⚠️ <b>카카오 추가인증</b> — {_esc_html(why)}. "
                                      "화면을 확인해 주세요." + self._alog_text())
            return False
        self._alog("'인증번호 발송' 누름")
        wait_min = self.ADMIN_AUTH_WAIT // 60
        self._auth_steps = []
        self._auth_step("📨", "카카오톡으로 인증번호 발송")
        self._auth_msg = send_telegram_id(self._auth_card(guide=True))

        since = time.time() - 5
        sent_at = time.monotonic()
        end = sent_at + self.ADMIN_AUTH_WAIT
        bad = 0                                     # 이번 번호로 입력 실패한 횟수
        while time.monotonic() < end:
            left = max(1, min(8, int(end - time.monotonic())))
            got = [(k, v, "텔레그램") for k, v in telegram_auth_replies(since, wait=left)]
            relay = kakao_relay_code(since)         # 휴대폰 자동전달(웹앱 → 시트)
            if relay:
                got = [("code", relay, "휴대폰 자동전달")] + got
            for kind, val, src in got:
                if kind == "resend":
                    self._alog("텔레그램 /kakao 요청 받음")
                    why = self._auth_click_send(driver)
                    if not why:
                        self._alog("'인증번호 발송' 다시 누름")
                        self._auth_step("📨", "인증번호 다시 발송(/kakao)")
                        self._auth_card_update(guide=True)
                        send_telegram("📨 인증번호를 다시 보냈습니다. 새 번호를 답장해 주세요.")
                        sent_at = time.monotonic()
                        end = sent_at + self.ADMIN_AUTH_WAIT
                        bad = 0
                    elif "버튼" in why:
                        self._alog("재발송 버튼 못 찾음")
                        self._auth_report(driver, "⚠️ <b>카카오 추가인증</b> — /kakao 를 받았지만 "
                                                  "'인증번호 발송' 버튼을 찾지 못했습니다."
                                                  + self._alog_text())
                    else:
                        self._alog(f"재발송 안 함: {why}")
                        send_telegram(f"⛔ 인증번호를 다시 보내지 않았습니다 — {why}")
                    continue
                if bad >= self.ADMIN_AUTH_BAD_MAX:
                    # 틀린 번호를 계속 넣으면 카카오가 잠글 수 있다 → 새 번호를 받기 전엔 안 넣는다
                    self._alog(f"번호 무시(입력 실패 {bad}회 — 새 번호 필요)")
                    send_telegram(f"⛔ 번호 입력이 {bad}번 실패해서 더 넣지 않습니다. "
                                  "/kakao 로 새 번호를 받은 뒤 답장해 주세요.")
                    continue
                took = int(time.monotonic() - sent_at)
                self._alog(f"번호 수신({src}, 발송 {took}초 뒤) → 입력")
                self._auth_step("📩", f"인증번호 <b>{_esc_html(val)}</b> 정상 수신 "
                                      f"({src} · 발송 {took}초 뒤)")
                ok, why = self._enter_code(driver, val)
                if ok or not self._at_admin_auth(driver):
                    self._alog("완료 → 확인 팝업 → 인증 끝")
                    spent = int(time.time() - self._auth_since)
                    self._auth_step("🔓", "번호 입력 → 로그인 완료")
                    self._auth_card_update(
                        guide=False,
                        tail=f"✅ <b>인증 완료</b> — 수집을 계속합니다 "
                             f"(감지부터 {spent // 60}분 {spent % 60}초)")
                    self._auth_since = 0
                    return True
                bad += 1
                self._alog(f"인증 실패({bad}/{self.ADMIN_AUTH_BAD_MAX}): {why}")
                self._auth_step("❌", f"입력 실패: {_esc_html(why)}")
                self._auth_card_update(guide=True)
                self._auth_report(driver, f"❌ <b>인증 실패</b> — {_esc_html(why)}\n"
                                          "번호를 다시 답장하거나 /kakao 로 재발송해 주세요."
                                          + self._alog_text())
            if not self._at_admin_auth(driver):     # 누군가 그 PC 에서 직접 풀었음
                self._alog("화면이 넘어감(직접 인증된 것으로 보임)")
                self._auth_step("🔓", "화면이 넘어감(직접 인증된 것으로 보임)")
                self._auth_card_update(guide=False, tail="✅ <b>인증 완료</b> — 수집을 계속합니다")
                self._auth_since = 0
                return True
            # 자동전달은 보통 몇 초 안에 온다 → 90초가 지나도 안 오면 휴대폰 앱 고장으로 보고
            # 팀원에게 바로 알린다(소리 나는 새 메시지 · 막힌 동안 한 번만).
            if (not self._auth_relay_warned
                    and time.monotonic() - sent_at >= self.ADMIN_AUTH_RELAY_ALERT_SEC):
                self._auth_relay_warned = True
                self._alog("휴대폰 자동전달이 안 옴 → 팀원 대응 알림")
                self._auth_step("📵", "휴대폰 자동전달이 오지 않음")
                self._auth_card_update(guide=True)
                left_min = max(1, int(end - time.monotonic()) // 60)
                send_telegram("📵 <b>카카오 인증번호 자동전달이 오지 않습니다</b>\n"
                              "인증 휴대폰의 Automate 앱이 멈췄을 수 있습니다 "
                              "(휴대폰 전원·인터넷·Automate 실행 중인지 확인).\n"
                              f"그동안 {self._auth_stopped()} 수집이 멈춰 있습니다. "
                              f"약 {left_min}분 안에 아래처럼 해 주세요.\n\n"
                              + self._TEAM_GUIDE.replace("이 메시지에 답장",
                                                         "위 🔐 인증 알림에 답장")
                              + _collector_footer())
        self._alog(f"{wait_min}분 동안 번호가 안 옴 → 대기 중단")
        # 새 메시지를 또 보내지 않고 카드에 이어 적는다(밤새 알림이 쌓이지 않게).
        # 다음 자동 시도 때 새 카드가 소리와 함께 다시 온다.
        nxt = time.strftime("%H:%M", time.localtime(
            self._auth_last_send + self._auth_gap_min() * 60))
        self._auth_step("⏰", f"{wait_min}분 동안 번호가 안 와서 멈춤")
        self._auth_card_update(
            guide=False,
            tail=(f"⏸ <b>{nxt}쯤 자동으로 다시 시도합니다</b> ({self._auth_attempts()} 끝). "
                  f"그 전까지 {self._auth_stopped()} 수집은 멈춰 있습니다.\n"
                  "바로 하려면 /kakao 를 보낸 뒤 새 인증 알림에 번호를 답장해 주세요."))
        return False

    def is_logged_in(self, driver) -> bool:
        """URL 이 로그인 화면이 아니고, 로그인 폼·계정 선택 목록도 화면에 없어야 로그인 상태.
        center-pf → accounts 리디렉션이 늦게 걸려 URL 만으로 보면 '로그인됨' 오판이 난다."""
        if self._at_login(driver):
            return False
        try:
            return not (self._at_login_form(driver) or self._account_rows(driver))
        except Exception:
            return True

    def _wait_logged_in(self, driver, secs: float) -> bool:
        """secs 안에 로그인이 끝나면 True. 리디렉션 도중 한 번 True 로 보이는 경우가 있어
        1초 뒤 한 번 더 확인해 두 번 연속 참일 때만 인정한다."""
        end = time.monotonic() + secs
        while True:
            if self.is_logged_in(driver):
                time.sleep(1.0)
                if self.is_logged_in(driver):
                    return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.5)

    def _click_ico_check(self, driver) -> None:
        """보이는 ico_check 체크박스 클릭(간편로그인 저장 / 2차인증 안 함)."""
        from selenium.webdriver.common.by import By
        try:
            for s in driver.find_elements(By.CSS_SELECTOR, "span.ico_comm.ico_check"):
                if s.is_displayed():
                    s.click()
                    return
        except Exception:
            pass

    @staticmethod
    def _login_form_id(driver):
        """로그인 폼의 아이디 입력칸(보이는 것)을 반환. 없으면 None.
        2단계 인증 화면도 accounts.kakao.com 이라 URL 만으로는 구분이 안 되므로,
        '아이디 칸이 있다 = 아직 로그인 폼' 으로 판별한다."""
        from selenium.webdriver.common.by import By
        for e in driver.find_elements(By.CSS_SELECTOR, "input[name='loginId']"):
            if e.is_displayed():
                return e
        return None

    @staticmethod
    def _pw_field(driver):
        """보이는 비밀번호 입력칸. 계정 선택 후에는 비번 칸만 뜨는 화면도 있다."""
        from selenium.webdriver.common.by import By
        for e in driver.find_elements(By.CSS_SELECTOR, "input[name='password']"):
            if e.is_displayed():
                return e
        return None

    def _at_login_form(self, driver) -> bool:
        """아이디/비번 입력 화면(둘 중 하나라도 보이면)."""
        return (self._login_form_id(driver) is not None
                or self._pw_field(driver) is not None)

    @staticmethod
    def _safe_click(driver, el) -> bool:
        try:
            el.click()
            return True
        except Exception:
            try:
                driver.execute_script("arguments[0].click();", el)
                return True
            except Exception:
                return False

    def _account_rows(self, driver) -> list:
        """'로그인할 카카오계정 선택'(간편로그인) 화면의 계정 항목들. 없으면 빈 리스트."""
        from selenium.webdriver.common.by import By
        return [a for a in driver.find_elements(By.CSS_SELECTOR, self.ACCOUNT_PICK_SEL)
                if a.is_displayed()]

    def _acct_match(self, shown: str) -> bool:
        """계정 목록에 표시된 아이디가 USER_ID 와 같은 계정인지.
        카카오가 abcd12**@example.com 처럼 일부를 가려 보여주는 경우도 맞춘다."""
        want = (self.USER_ID or "").strip().lower()
        shown = (shown or "").strip().lower()
        if not want or not shown:
            return False
        if shown == want:
            return True
        return (len(shown) == len(want)
                and all(c in ("*", "•") or c == w for c, w in zip(shown, want)))

    def _pick_saved_account(self, driver) -> bool:
        """세션 만료 후 뜨는 '로그인할 카카오계정 선택' 화면에서 USER_ID 계정을 클릭.
        클릭했으면 True. 그 화면이 아니거나 목록에 USER_ID 가 없으면 False —
        '새로운 계정으로 로그인'은 누르지 않는다(USER_ID 계정으로만 접속)."""
        from selenium.webdriver.support.ui import WebDriverWait

        if not self._account_rows(driver):
            return False
        time.sleep(1.5)     # 목록이 DOM 에 뜬 직후엔 아직 클릭 이벤트가 안 붙어 씹힌다
        rows = self._account_rows(driver)
        if not rows:
            return False

        target, shown = None, ""
        listed = []
        for a in rows:
            t = self._blk_text(a, "span.tit_profile")
            listed.append(t)
            if self._acct_match(t):
                target, shown = a, t
                break

        if target is None:                      # 다른 계정은 절대 누르지 않는다
            print(f"[{self.name}] 계정 목록에 {self.USER_ID} 가 없습니다 "
                  f"(목록: {', '.join(x for x in listed if x) or '없음'}) — "
                  f"직접 로그인해 주세요.")
            return False

        print(f"[{self.name}] 간편로그인 계정 선택: {shown}")
        self._safe_click(driver, target)

        try:            # 화면 전환(로그인 완료 / 비번 입력 / 2단계 인증)까지 대기
            WebDriverWait(driver, 20).until(lambda d: not self._account_rows(d))
        except Exception:
            pass
        time.sleep(1.5)
        return True

    def _clear_account_picker(self, driver) -> bool:
        """계정 선택 화면이 사라질 때까지 내 계정을 눌러본다. 로그인까지 됐으면 True.
        (내 계정을 누르는 것뿐이라 반복해도 계정 잠금 위험이 없어 비번 submit 보다
         재시도를 넉넉히 준다 — 첫 클릭이 씹히는 경우가 잦다.)"""
        for i in range(1, self.ACCOUNT_PICK_RETRY + 1):
            if not self._account_rows(driver):
                return self.is_logged_in(driver)
            if i > 1:
                print(f"[{self.name}] 계정 선택 화면 잔류 — 다시 선택 "
                      f"{i}/{self.ACCOUNT_PICK_RETRY}")
            if not self._pick_saved_account(driver):
                return False        # 목록에 내 계정이 없음 — 더 눌러봐야 소용없다
            if self._wait_logged_in(driver, 10):
                return True
        return False

    @staticmethod
    def _login_error(driver) -> str:
        """로그인 폼에 떠 있는 오류 문구(비밀번호 불일치 등). 없으면 빈 문자열.
        오류가 있는데 submit 을 반복하면 계정이 잠기므로 재시도를 멈추는 근거로 쓴다."""
        from selenium.webdriver.common.by import By
        for sel in ("div.desc_error", "p.desc_error", "div.error_msg", "span.txt_error"):
            for e in driver.find_elements(By.CSS_SELECTOR, sel):
                if e.is_displayed() and e.text.strip():
                    return e.text.strip()
        return ""

    def _submit_login(self, driver) -> bool:
        """'로그인'(button.btn_g.highlight.submit) 클릭.
        일반 클릭이 막히면 JS 클릭 → form.submit() 순으로 폴백한다."""
        from selenium.webdriver.common.by import By
        for by, sel in (
                (By.CSS_SELECTOR, "div.confirm_btn button[type='submit']"),
                (By.CSS_SELECTOR, "button.btn_g.highlight.submit"),
                (By.XPATH, "//button[@type='submit'][normalize-space()='로그인']")):
            for b in driver.find_elements(by, sel):
                if not b.is_displayed():
                    continue
                try:
                    b.click()
                    return True
                except Exception:
                    try:
                        driver.execute_script("arguments[0].click();", b)
                        return True
                    except Exception:
                        pass
        try:                                    # 버튼을 못 찾으면 폼을 직접 제출
            driver.execute_script(
                "document.querySelector(\"input[name='loginId']\").form.submit();")
            return True
        except Exception:
            return False

    def _fill_credentials(self, driver, id_in=None) -> None:
        """아이디/비번 칸이 비어 있을 때만 채운다.
        간편로그인으로 이미 채워진 화면(로그인 버튼만 누르면 되는 상태)은 건드리지 않는다."""
        id_in = id_in or self._login_form_id(driver)
        if id_in is not None and not (id_in.get_attribute("value") or "").strip():
            id_in.clear(); id_in.send_keys(self.USER_ID)
            time.sleep(0.8)
        pw = self._pw_field(driver)             # 계정 선택 후엔 비번 칸만 뜨기도 한다
        if pw is not None and not (pw.get_attribute("value") or ""):
            pw.clear(); pw.send_keys(self.USER_PW)
            time.sleep(0.5)

    def login(self, driver) -> bool:
        """
        세션 만료 시 '로그인할 카카오계정 선택'(간편로그인) 화면이 먼저 뜨는데, 이때는
        아이디 입력칸이 없으므로 목록에서 USER_ID 계정을 눌러 넘긴다. 목록에 USER_ID 가
        없으면 '새로운 계정으로 로그인'을 누르지 않고 중단한다(USER_ID 로만 접속).

        이어서 카카오계정 로그인 → 2단계 인증이 뜨면 로그로 알리고 '이 기기에서 2차 인증 안 함'
        체크 + '확인' 후, 사람이 카카오톡 앱에서 승인할 때까지 대기(CAPTCHA_WAIT).
        (name 기반 셀렉터 사용 — loginId--1 등 --N 접미사 id는 자동생성이라 불안정)

        submit 이 씹혀 로그인 폼이 그대로 남는 경우가 잦아서, 폼이 다시 보이면
        (아이디/비번이 이미 채워진 화면 포함) '로그인' 버튼만 다시 눌러 넘긴다.
        """
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait

        # → accounts.kakao.com/login 리디렉션
        load_page(driver, self.LOGIN_URL, label=self.name)
        try:            # 로그인 폼이든 계정 선택 목록이든 '로그인 화면'이 뜰 때까지 대기.
                        # 리디렉션이 늦어 URL 이 아직 center-pf 인 순간에 '로그인됨'으로
                        # 단정하면 계정을 누르지도 않고 성공 처리돼 버린다.
            WebDriverWait(driver, 20).until(
                lambda d: self._at_login_form(d) or self._account_rows(d))
        except Exception:
            pass

        if not (self._at_login_form(driver) or self._account_rows(driver)):
            return self.is_logged_in(driver)    # 로그인 화면이 안 뜸 = 세션 살아있음

        # ── 세션 만료 후 '로그인할 카카오계정 선택' 화면이면 내 계정을 눌러 넘긴다 ──
        if self._account_rows(driver):
            if self._clear_account_picker(driver):
                return True                     # 비번 없이 바로 통과(간편로그인)
            if self._account_rows(driver):      # 아직 목록 = 내 계정을 못 눌렀다
                print(f"[{self.name}] 계정 선택 화면을 넘기지 못했습니다.")
                return False

        id_in = self._login_form_id(driver)
        if id_in is not None or self._pw_field(driver) is not None:
            self._fill_credentials(driver, id_in)   # 비어 있는 칸만 채움

            # 간편로그인 정보 저장 체크(세션 유지)
            try:
                box = driver.find_element(By.CSS_SELECTOR, "input[name='saveSignedIn']")
                if not box.is_selected():
                    self._click_ico_check(driver)
            except Exception:
                pass

            self._submit_login(driver)
            if self._wait_logged_in(driver, 8):  # 2차 인증 없이 통과
                return True

        # ── 로그인 폼/계정 선택이 그대로 남은 경우: 다시 눌러 넘긴다 ──
        for i in range(1, self.LOGIN_SUBMIT_RETRY + 1):
            if self._account_rows(driver):      # 계정 선택 화면으로 되돌아옴
                print(f"[{self.name}] 계정 선택 화면 재출현 {i}/{self.LOGIN_SUBMIT_RETRY}")
                if self._clear_account_picker(driver):
                    return True
                if self._account_rows(driver):
                    print(f"[{self.name}] 계정 선택 화면을 넘기지 못했습니다.")
                    return False
                continue
            f = self._login_form_id(driver)
            if f is None and self._pw_field(driver) is None:
                break                           # 폼이 사라짐 = 2단계 인증 화면으로 넘어감
            err = self._login_error(driver)
            if err:                             # 비번 오류 등 — 더 눌러도 잠기기만 한다
                print(f"[{self.name}] 로그인 실패: {err}")
                return False
            acc = (f.get_attribute("value") or "").strip() if f is not None else ""
            print(f"[{self.name}] 로그인 폼 잔류 — '로그인' 재클릭 {i}/"
                  f"{self.LOGIN_SUBMIT_RETRY} (계정: {acc or self.USER_ID})")
            self._fill_credentials(driver, f)   # 비어 있을 때만 채움
            if not self._submit_login(driver):
                print(f"[{self.name}] 로그인 버튼을 찾지 못했습니다.")
                return False
            if self._wait_logged_in(driver, 8):
                return True

        if self.is_logged_in(driver):
            return True
        if self._at_login_form(driver):         # 아직도 폼 → 2FA 대기는 무의미
            print(f"[{self.name}] 로그인 폼을 넘기지 못했습니다: "
                  f"{self._login_error(driver) or '원인 불명'}")
            return False

        # ── 2단계 인증 화면 ──
        print(f"[{self.name}] ⚠️ 2단계 인증 필요 — 카카오톡 앱에서 승인해 주세요.")
        self._click_ico_check(driver)           # '이 기기에서 2차 인증 안 함' 체크
        print(f"[{self.name}] '2차 인증 안 함' 체크 + 확인 · 수동 인증(앱 승인) 대기중...")
        try:                                    # '확인' 클릭
            for b in driver.find_elements(
                    By.XPATH, "//button[normalize-space()='확인']"
                              "|//*[@type='submit'][normalize-space()='확인']"):
                if b.is_displayed():
                    b.click()
                    break
        except Exception:
            pass
        # 앱 승인 완료(=로그인화면 벗어남)까지 대기
        if not self._wait_logged_in(driver, self.CAPTCHA_WAIT):
            print(f"[{self.name}] 2단계 인증 미완료(시간초과). 다시 실행해 주세요.")
            return False
        return True

    @staticmethod
    def _blk_text(blk, sel: str) -> str:
        from selenium.webdriver.common.by import By
        e = blk.find_elements(By.CSS_SELECTOR, sel)
        return e[0].text.strip() if e else ""

    def _unread(self, blk) -> int:
        """span.num_round(안 읽은 개수). 없으면 0."""
        from selenium.webdriver.common.by import By
        e = blk.find_elements(By.CSS_SELECTOR, "span.num_round")
        if not e:
            return 0
        digits = "".join(c for c in e[0].text if c.isdigit())
        return int(digits) if digits else 0

    def scrape(self, driver) -> List[dict]:
        """추가인증에 막히면 텔레그램으로 풀고 한 번 더 읽는다."""
        self._auth_hit = False
        done = False
        try:
            try:
                out = self._scrape_chats(driver)
            except AdminAuthRequired:
                if not self._resolve_admin_auth(driver, "카카오톡 채팅"):
                    raise
                load_page(driver, self.LIST_URL, label=self.name)
                out = self._scrape_chats(driver)
            done = True
            return out
        finally:
            # 채팅 목록을 실제로 읽었고, 이번 사이클에 추가인증을 한 번도 안 만났을 때만
            # '막힘' 상태 해제 → 다음에 또 막히면 다시 자동 발송부터 시작.
            # ⚠️ 예전엔 다른 오류(브라우저 끊김 등)로 끝난 사이클에도 해제돼
            #    시도 횟수가 1회째부터 다시 세어졌다(2026-12-11 19:45 → 19:55).
            if done and not self._auth_hit:
                if getattr(self, "_auth_since", 0):
                    # 막혀 있다가 이번엔 추가인증 화면이 안 나옴 = 누군가 직접 풀었음
                    self._alog("추가인증 화면이 사라짐(직접 처리된 것으로 보임)")
                    send_telegram("✅ 카카오 추가인증 화면이 사라져 수집이 정상으로 "
                                  "돌아왔습니다." + self._alog_text())
                self._auth_since = 0

    def _scrape_chats(self, driver) -> List[dict]:
        """채팅 목록에서 안 읽은(num_round>=1) 채팅만 추출. 실패 시 예외(시트 보호)."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        self.header_cells["F1"] = ""            # 지난 사이클의 예약 경고는 매번 새로 판단
        try:
            WebDriverWait(driver, 20).until(
                lambda d: d.find_elements(By.CSS_SELECTOR, "a.link_chat")
                or self._at_admin_auth(d))
        except Exception as e:
            if self._at_admin_auth(driver):
                raise self._admin_auth_error(driver) from e
            # 추가 인증·안내 화면에 막히면 accounts.kakao.com 이 아니라 '로그인됨'으로
            # 보이고, 여기서 빈 메시지의 '시간 초과'로만 끝났다 → 어디에 걸렸는지 남긴다.
            raise RuntimeError(
                f"채팅 목록이 20초 안에 안 열렸습니다 — 추가 인증/안내 화면일 수 있습니다 "
                f"(현재 주소: {driver.current_url} · 제목: {driver.title[:40]})") from e
        if self._at_admin_auth(driver):
            raise self._admin_auth_error(driver)
        time.sleep(1.5)

        out = []
        blks = driver.find_elements(By.CSS_SELECTOR, "a.link_chat")
        if blks:
            parts = []
            for label, sel in (("이름", "span.txt_name"), ("내용", "p.txt_info"),
                               ("날짜", "span.txt_date")):
                if any(b.find_elements(By.CSS_SELECTOR, sel) for b in blks[:5]):
                    parts.append(label)
            self.signature["채팅 목록 구성"] = parts
        # ※ 채팅은 row_keys(조용한 0건 감시)를 두지 않는다 — 직원이 수집 전에
        #   바로 읽는 일이 잦아 '새 채팅은 있는데 0건' 이 정상적으로 자주 생긴다.
        for blk in blks:
            n = self._unread(blk)
            if n < 1:                           # 안 읽은 채팅만
                continue
            out.append({
                "name": self._blk_text(blk, "span.txt_name"),
                "info": self._blk_text(blk, "p.txt_info"),
                "date": self._blk_text(blk, "span.txt_date"),
                "num": n,
            })

        # ── 카카오 예약(확정대기)도 같은 탭에서 이어서 수집 ──────────
        # 예약 쪽이 깨져도 채팅 결과는 살린다(전체를 실패로 만들지 않음).
        # 다음 사이클에 BrowserHub 가 LIST_URL 로 다시 열므로 되돌릴 필요 없다.
        # ⚠️ 예전엔 실패를 로그에만 찍고 넘어가 예약 건이 대시보드에서 소리 없이
        #    사라졌다(예약하기 쪽만 추가 인증이 걸렸을 때). 이제는
        #    · 지난번에 읽은 예약 건을 그대로 유지하고
        #    · 비고(F1)에 사유를 띄워 웹앱 타일에서 바로 보이게 한다.
        try:
            books = self.scrape_bookings(driver)
            self._last_bookings = books
            out.extend(books)
        except Exception as e:
            err = classify_error(e)
            print(f"[{self.name}] 카카오 예약 수집 실패(지난 값 유지): {err.detail}")
            keep = getattr(self, "_last_bookings", None) or []
            # 세션 만료(관리자 추가인증·로그인 화면)면 비고를 '로그인 필요' 로 시작한다
            # → 웹앱 카카오톡 카드에 '⚠️ 로그인 필요' 표식이 뜬다(Index.html).
            if err.kind == "로그인 필요":
                note = ("⚠️ 로그인 필요 — 카카오 예약 세션 만료(관리자 추가인증). "
                        + ("텔레그램에 /kakao 를 보내면 인증번호를 다시 요청합니다"
                           if telegram_enabled() else "직접 로그인해 주세요"))
            else:
                note = f"⚠️ 카카오 예약 확인 불가({err.kind}) — 예약하기 재로그인/추가인증 필요"
            self.header_cells["F1"] = note + (f" · 지난 {len(keep)}건 표시중" if keep else "")
            out.extend(keep)
        return out

    # ── 카카오 예약 페이지 ─────────────────────────────────────
    # 표 머리글(공백 제거) → 열 번호, 행 칸 글자, '확정대기' 숫자를 한 번에 읽는다.
    # 칸 글자는 textContent 로 읽는다 — 가로 스크롤로 가려진 열(예약신청일시 등)도
    # 빠짐없이 읽기 위해서(셀레니움 .text 는 화면에 보이는 글자만 준다).
    # 예약자명 칸엔 '톡보내기' 버튼이 같이 있어 .txt_lineclamp 를 우선 본다.
    _BOOKING_JS = r"""
var t = document.querySelector('.table_reserve table') ||
        document.querySelector('table.tbl_comm');
var pend = null;
document.querySelectorAll('.list_status .link_status').forEach(function(a){
  var k = a.querySelector('.tit_status'), v = a.querySelector('.txt_status');
  if (k && v && k.textContent.replace(/\s+/g,'') === '확정대기')
    pend = parseInt(v.textContent.replace(/[^0-9]/g,''), 10);
});
if (!t) return {heads: [], rows: [], pend: pend};
var clean = function(s){ return (s || '').replace(/\s+/g,' ').trim(); };
var heads = Array.prototype.map.call(t.querySelectorAll('thead th'),
  function(th){ return th.textContent.replace(/\s+/g,''); });
var rows = Array.prototype.map.call(t.querySelectorAll('tbody tr'), function(tr){
  return Array.prototype.map.call(tr.children, function(td){
    var c = td.querySelector('.txt_lineclamp') || td;
    return clean(c.textContent);
  });
});
return {heads: heads, rows: rows, pend: pend};
"""

    def _read_bookings(self, driver) -> tuple:
        """현재 화면의 예약 표에서 '예약신청' 행만 → ([dict], 확정대기 숫자|None)."""
        res = driver.execute_script(self._BOOKING_JS) or {}
        heads = res.get("heads") or []
        if heads:
            self.signature["예약 머리글"] = heads   # 개편 감지용(빈값이면 유지)
        idx = {}
        for i, h in enumerate(heads):
            if h:
                idx.setdefault(h, i)
        # 머리글을 못 읽었을 때만 쓰는 기본 위치(2026-11 실측 순서)
        FALLBACK = {"예약상태": 1, "예약자명": 2, "예약자연락처": 3, "예약번호": 4,
                    "이용자명": 6, "이용자연락처": 7, "상품명": 12, "예약신청일시": 17}

        def col(cells, key):
            i = idx.get(key, FALLBACK.get(key))
            return cells[i] if (i is not None and i < len(cells)) else ""

        out = []
        for cells in res.get("rows") or []:
            if col(cells, "예약상태").replace(" ", "") != self.BOOKING_STATUS:
                continue
            out.append({
                "kind": "booking",
                "name": col(cells, "예약자명") or col(cells, "이용자명"),
                "product": col(cells, "상품명"),
                "applied": col(cells, "예약신청일시"),
                "contact": col(cells, "예약자연락처") or col(cells, "이용자연락처"),
                "resv_no": col(cells, "예약번호"),
            })
        return out, res.get("pend")

    def _click_pending_tab(self, driver) -> bool:
        """상단 '확정대기' 숫자를 눌러 목록을 확정대기 건으로 좁힌다(되면 True)."""
        from selenium.webdriver.common.by import By
        for a in driver.find_elements(By.CSS_SELECTOR, ".list_status a.link_status"):
            if "확정대기" in (a.get_attribute("textContent") or "").replace(" ", ""):
                try:
                    driver.execute_script("arguments[0].click();", a)
                    time.sleep(2.0)
                    return True
                except Exception:
                    return False
        return False

    def scrape_bookings(self, driver) -> List[dict]:
        """추가인증에 막히면 텔레그램으로 풀고 한 번 더 읽는다."""
        try:
            return self._scrape_bookings_once(driver)
        except AdminAuthRequired:
            if not self._resolve_admin_auth(driver, "카카오 예약"):
                raise
            return self._scrape_bookings_once(driver)

    def _scrape_bookings_once(self, driver) -> List[dict]:
        """카카오 예약 목록에서 예약상태 '예약신청'(=확정대기)인 건만 반환."""
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        load_page(driver, self.BOOKING_URL, label=self.name)
        if self._at_login(driver):
            # 예약하기만 세션이 따로 끊긴 경우: '계정 선택' 화면이면 내 계정만 눌러본다.
            # (비번 제출·2단계 인증 대기는 하지 않는다 — 채팅 수집까지 멈추면 안 되므로)
            try:
                WebDriverWait(driver, 8).until(
                    lambda d: self._account_rows(d) or self._at_login_form(d))
            except Exception:
                pass
            if self._account_rows(driver) and self._clear_account_picker(driver):
                print(f"[{self.name}] 카카오 예약: 계정 선택으로 재로그인 → 다시 열기")
                load_page(driver, self.BOOKING_URL, label=self.name)
            if self._at_login(driver):
                raise RuntimeError(
                    "로그인 필요 — 카카오 예약 페이지가 로그인(추가 인증) 화면으로 넘어갔습니다"
                    f" (현재 주소: {driver.current_url[:80]})")
        try:            # redirect → /reservation 으로 넘어가 표가 뜰 때까지
            WebDriverWait(driver, 20).until(
                lambda d: d.find_elements(
                    By.CSS_SELECTOR, ".list_status .txt_status, .table_reserve table")
                or self._at_admin_auth(d))
        except Exception:
            if self._at_admin_auth(driver):
                raise self._admin_auth_error(driver)
            raise RuntimeError(f"예약 목록이 안 열렸습니다 — 추가 인증/안내 화면일 수 있습니다"
                               f"(현재 주소: {driver.current_url[:80]} · "
                               f"제목: {driver.title[:40]})")
        if self._at_admin_auth(driver):
            raise self._admin_auth_error(driver)
        # 표·숫자는 비동기로 채워진다 → 확정대기 숫자만큼 행이 뜰 때까지 잠깐 기다림
        items, pend = [], None
        end = time.monotonic() + 10
        while True:
            time.sleep(1.0)
            items, pend = self._read_bookings(driver)
            if pend is not None and len(items) >= pend:
                break
            if time.monotonic() >= end:
                break

        # 기본 조회는 '최근 한주'·'전체 상태'·1페이지다. 확정대기 숫자보다 적게 잡혔으면
        # (오래된 신청이거나 다음 페이지로 밀림) '확정대기' 를 눌러 한 번 더 읽는다.
        if pend and len(items) < pend and self._click_pending_tab(driver):
            more, _ = self._read_bookings(driver)
            seen = {it["resv_no"] for it in items}
            items += [it for it in more if it["resv_no"] not in seen]
        if pend is not None and len(items) < pend:
            print(f"[{self.name}] 카카오 예약: 확정대기 {pend}건 중 {len(items)}건만 "
                  f"목록에서 찾았습니다(조회기간/페이지 확인 필요)")
        return items

    def to_sheet_rows(self, items: list) -> list:
        # B이름 C내용 D시각 E개수 (채팅만 — 예약은 extra_sheet_data 로 H열에)
        return [[it["name"], it["info"], it["date"], it["num"]]
                for it in items if it.get("kind") != "booking"]

    def extra_sheet_data(self, items: list) -> list:
        bs = [it for it in items if it.get("kind") == "booking"]
        if not bs:
            return []
        return [{"range": self.BOOKING_START,
                 "values": [[_to_sheet_date(it["applied"]), it["name"], it["product"],
                             it["contact"], it["resv_no"]] for it in bs]}]

    def after_write(self, ws) -> None:
        # 예약 블록 머리글(H2~) + 신청일시 열 날짜 표시서식
        ws.update(values=[self.BOOKING_HEADERS], range_name=self.BOOKING_HEADER_CELL)
        ws.format(f"{self.BOOKING_START}:H1000",
                  {"numberFormat": {"type": "DATE_TIME",
                                    "pattern": "yyyy.mm.dd hh:mm"}})

    def dashboard_rows(self, items: list) -> list:
        # 채팅: [이름=카톡이름, 내용, 시각(상대표시), 연락처=없음]
        # 한 사람이 여러 톡을 보내도 '채팅방 1개 = 상담 1건'이므로 타일 숫자는 그대로 두고,
        # 안 읽은 메시지 수(span.num_round)는 내용 앞에 붙여 상세에서 보이게 한다.
        # 예약: [이름=예약자명, 내용='[예약] 상품명', 시각=예약신청일시, 연락처]
        out = []
        for it in items:
            if it.get("kind") == "booking":
                out.append([it["name"] or "카카오 예약",
                            self.BOOKING_MARK + (it["product"] or "(상품명 없음)"),
                            _to_sheet_date(it["applied"]), it["contact"]])
                continue
            n = it.get("num", 0)
            info = f"{it['info']} ({n})" if n > 1 else it["info"]
            out.append([it["name"], info, it["date"], ""])
        return out

    def _scrape(self, driver):
        return []


def build_enabled_channels() -> List[BaseChannel]:
    return [cls() for key, cls in _REGISTRY.items() if ENABLED.get(key, True)]


def channel_meta() -> Dict[str, dict]:
    return {k: {"name": c.name, "color": c.color} for k, c in _REGISTRY.items()}


def channel_name(key: str) -> str:
    c = _REGISTRY.get(key)
    return c.name if c else key


# ══════════════════════════════════════════════════════════════
# [데모]  연동 전 테스트용 가짜 유입
# ══════════════════════════════════════════════════════════════
_NAMES = ["김민지", "이서연", "박지우", "최수빈", "정하은",
          "강예린", "조은서", "윤채원", "임지호", "한소희", "익명"]
_TREATMENTS = ["쌍꺼풀", "눈매교정", "코성형", "안면윤곽", "지방흡입",
               "가슴성형", "보톡스", "필러", "리프팅", "눈밑지방재배치"]
_MESSAGES = ["상담 가능한 시간 문의드려요.", "비용이 대략 어느 정도인가요?",
             "회복 기간은 얼마나 걸리나요?", "예약하고 싶습니다.",
             "상담만 먼저 받아볼 수 있을까요?", "견적 부탁드립니다.",
             "후기 보고 연락드려요!", "주말에도 상담 되나요?"]


def _generate_demo(channel: BaseChannel) -> List[Consultation]:
    n = random.choices([0, 1, 2], weights=[5, 3, 2])[0]
    if n == 0:
        return []
    base = int(datetime.now().timestamp() * 1000) % 100_000_000
    out = []
    for i in range(n):
        ext = str(base + i)
        out.append(Consultation(
            id=channel.make_id(ext),
            channel_key=channel.key,
            external_id=ext,
            customer_name=random.choice(_NAMES),
            contact="010-****-" + f"{random.randint(0, 9999):04d}",
            treatment=random.choice(_TREATMENTS),
            message=random.choice(_MESSAGES),
            received_at=datetime.now() - timedelta(minutes=random.randint(0, 120)),
        ))
    return out


# ══════════════════════════════════════════════════════════════
# [저장소]  공통 인터페이스 + 로컬(SQLite) / 구글시트(gspread)
# ══════════════════════════════════════════════════════════════
# 두 백엔드 모두 아래 dict 형태로 반환:
#   {id, channel_key, customer_name, contact, treatment, message,
#    received_at(iso str), status, confirmed(bool)}
class LocalStore:
    def __init__(self):
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        with self._c() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS consultations (
                id TEXT PRIMARY KEY, channel_key TEXT, customer_name TEXT,
                contact TEXT, treatment TEXT, message TEXT, received_at TEXT,
                status TEXT, confirmed INTEGER DEFAULT 0, raw TEXT)""")

    def _c(self):
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        return conn

    def name(self) -> str:
        return "로컬(SQLite)"

    def upsert(self, items: List[Consultation]) -> int:
        new = 0
        with self._c() as c:
            for it in items:
                if c.execute("SELECT 1 FROM consultations WHERE id=?", (it.id,)).fetchone():
                    continue
                c.execute("""INSERT INTO consultations
                    (id, channel_key, customer_name, contact, treatment, message,
                     received_at, status, confirmed, raw)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (it.id, it.channel_key, it.customer_name, it.contact,
                     it.treatment, it.message, it.received_at.isoformat(),
                     it.status, int(it.confirmed),
                     json.dumps(it.raw, ensure_ascii=False)))
                new += 1
        return new

    def fetch_all(self) -> List[dict]:
        with self._c() as c:
            rows = c.execute("SELECT * FROM consultations ORDER BY received_at DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["confirmed"] = bool(d["confirmed"])
            out.append(d)
        return out

    def mark_confirmed(self, ids: List[str]) -> None:
        if not ids:
            return
        with self._c() as c:
            c.executemany("UPDATE consultations SET confirmed=1 WHERE id=?",
                          [(i,) for i in ids])


class SheetStore:
    HEADER = ["id", "채널", "고객명", "연락처", "관심시술", "내용",
              "유입시각", "상태", "확인"]

    def __init__(self):
        self._ws = None

    def name(self) -> str:
        return "구글시트"

    def _worksheet(self):
        if self._ws is not None:
            return self._ws
        import gspread
        gc = gspread.service_account(filename=str(SERVICE_ACCOUNT_FILE))
        sh = gc.open_by_url(SHEET_URL)
        try:
            ws = sh.worksheet(SHEET_TAB)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(SHEET_TAB, rows=2000, cols=len(self.HEADER))
            ws.append_row(self.HEADER)
        if ws.row_values(1) != self.HEADER:
            ws.update("A1", [self.HEADER])
        self._ws = ws
        return ws

    def upsert(self, items: List[Consultation]) -> int:
        ws = self._worksheet()
        existing = set(ws.col_values(1)[1:])  # id 열(헤더 제외)
        rows = []
        for it in items:
            if it.id in existing:
                continue
            rows.append([it.id, channel_name(it.channel_key), it.customer_name,
                         it.contact, it.treatment, it.message,
                         it.received_at.isoformat(timespec="minutes"),
                         it.status, ""])
        if rows:
            ws.append_rows(rows, value_input_option="USER_ENTERED")
        return len(rows)

    def fetch_all(self) -> List[dict]:
        ws = self._worksheet()
        recs = ws.get_all_records(expected_headers=self.HEADER)
        out = []
        for r in recs:
            rid = str(r.get("id", "")).strip()
            if not rid:
                continue
            out.append({
                "id": rid,
                "channel_key": rid.split(":")[0],
                "customer_name": r.get("고객명", ""),
                "contact": r.get("연락처", ""),
                "treatment": r.get("관심시술", ""),
                "message": r.get("내용", ""),
                "received_at": str(r.get("유입시각", "")),
                "status": r.get("상태", "신규"),
                "confirmed": bool(str(r.get("확인", "")).strip()),
            })
        out.sort(key=lambda d: d["received_at"], reverse=True)
        return out

    def mark_confirmed(self, ids: List[str]) -> None:
        if not ids:
            return
        ws = self._worksheet()
        col_ids = ws.col_values(1)
        confirm_col = self.HEADER.index("확인") + 1
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        idset = set(ids)
        for i, v in enumerate(col_ids):
            if v in idset:
                ws.update_cell(i + 1, confirm_col, stamp)


def get_store():
    """SHEET_URL 이 있으면 구글시트, 없으면 로컬."""
    if SHEET_URL.strip():
        return SheetStore()
    return LocalStore()


# ══════════════════════════════════════════════════════════════
# [수집]  채널 순회
# ══════════════════════════════════════════════════════════════
def collect_all(store) -> int:
    """활성 채널을 순회하며 수집·저장. 새로 추가된 건수 반환."""
    total = 0
    for ch in build_enabled_channels():
        try:
            items = ch.collect()
            total += store.upsert(items)
        except Exception as e:               # 한 채널 실패가 전체를 막지 않게
            print(f"[{ch.name}] 수집 오류: {e}")
    return total


# ══════════════════════════════════════════════════════════════
# [대시보드 기록]  채널 스크랩 결과 → 채널별 구글시트 탭
# ══════════════════════════════════════════════════════════════
# 일시적 오류로 보고 재시도할 HTTP 코드(429=분당 쓰기 쿼터 초과)
_SHEET_RETRY_CODES = (429, 500, 502, 503)
_FORMATTED_ONCE: set = set()        # 서식/헤더를 이미 적용한 채널 key


def _api_code(e) -> Optional[int]:
    """gspread APIError 에서 HTTP 상태코드 추출(버전별 차이 흡수)."""
    v = getattr(e, "code", None)
    if isinstance(v, int):
        return v
    try:
        return int(e.response.status_code)
    except Exception:
        pass
    m = re.search(r"'code':\s*(\d+)", str(e))
    return int(m.group(1)) if m else None


def _sheet_call(fn, *a, tries: int = 6, **kw):
    """구글시트 API 호출 래퍼.
    429(분당 쓰기 60회 초과) 같은 일시적 오류는 지수 백오프로 재시도한다.
    ※ 이게 없으면 쿼터 한 번 초과에 수집기가 통째로 죽는다."""
    import gspread
    delay = 5.0
    for i in range(tries):
        try:
            return fn(*a, **kw)
        except gspread.exceptions.APIError as e:
            code = _api_code(e)
            if code not in _SHEET_RETRY_CODES or i == tries - 1:
                raise
            print(f"[시트] API {code} — {delay:.0f}초 후 재시도 ({i + 1}/{tries})")
            sys.stdout.flush()
            time.sleep(delay)
            delay = min(delay * 2, 90)


def _apply_format_once(ch: "BaseChannel", ws) -> None:
    """헤더·날짜서식은 매번 바뀌지 않으므로 프로세스당 1회만 적용한다.
    (채널당 1~3회 쓰기 × 6채널 = 사이클마다 최대 18회를 아낀다)"""
    if ch.key in _FORMATTED_ONCE:
        return
    try:
        _sheet_call(ch.after_write, ws)
        _FORMATTED_ONCE.add(ch.key)
    except Exception as e:
        print(f"[{ch.name}] 서식 적용 오류(무시하고 진행): {e}")


def write_channel_sheet(ch: "BaseChannel", items: list) -> int:
    """
    스크랩 성공분(items)만 시트에 기록.
    ※ 반드시 hub.collect(ch) 가 성공(예외 없이 반환)했을 때만 호출할 것.
      실패는 예외로 걸러져 이 함수까지 오지 않으므로, 여기서 clear 해도
      '실패로 시트가 비워지는' 사고가 안 난다. (items=[] 는 '신규상담 0건'
      이라는 정상 결과 → 시트를 정상적으로 비움)
    """
    import gspread
    gc = gspread.service_account(filename=str(SERVICE_ACCOUNT_FILE))
    ws = gc.open_by_url(GSHEET_URL).worksheet(ch.SHEET_TAB)

    rows = ch.to_sheet_rows(items)
    extra = ch.extra_sheet_data(items)          # 같은 탭의 부가 블록(예: 강남언니 Q&A)
    # 부가 블록은 이번에 쓸 게 없어도 '지난 사이클 잔재'를 남기면 안 되므로 항상 비운다.
    clears = [r for r in ([ch.SHEET_CLEAR] + list(ch.SHEET_CLEAR_EXTRA)) if r]
    if clears:
        _sheet_call(ws.batch_clear, clears)

    # 값 쓰기를 한 번의 batch_update 로 묶는다.
    # (예전엔 rows / A1 / 잔액셀을 따로 호출해 채널당 3~4회를 썼다 →
    #  6채널이면 분당 쓰기 60회 한도를 쉽게 넘겨 429 로 수집기가 죽었다)
    data = []
    if rows:
        data.append({"range": ch.SHEET_START, "values": rows})
    data.extend(extra)
    data.append({"range": "A1", "values": [[_now_stamp()]]})   # A2 수식은 안 건드림
    for cell, val in (ch.header_cells or {}).items():          # 잔액 등
        data.append({"range": cell, "values": [[val]]})
    _sheet_call(ws.batch_update, data, value_input_option="USER_ENTERED")

    _apply_format_once(ch, ws)      # 헤더·날짜서식은 프로세스당 1회만
    return len(rows) + sum(len(d.get("values") or []) for d in extra)


_KOR_DOW = ["월", "화", "수", "목", "금", "토", "일"]


def _now_stamp() -> str:
    """'2026-07-10 (금) 14:30:05 업데이트 완료 · PC이름' 형식의 현재시각 문자열.
    ※ PC 이름을 붙여야 여러 대에서 돌 때 '누가 썼는지'를 시트만 보고 알 수 있다."""
    dt = datetime.now()
    return (f"{dt:%Y-%m-%d} ({_KOR_DOW[dt.weekday()]}) {dt:%H:%M:%S} 업데이트 완료"
            f" · {socket.gethostname()}")


# ══════════════════════════════════════════════════════════════
# [실패 분류]  '실패' 한 단어 대신 사유를 시트·GUI·웹앱에 그대로 전달
# ══════════════════════════════════════════════════════════════
@dataclass
class CollectError:
    """수집 실패 1건.
    kind   = 짧은 사유. 시트 '미확인' 열에 들어가 화면에 그대로 표시된다.
    detail = 예외 원문(1줄). 시트 '비고' 열 + 툴팁용."""
    kind: str
    detail: str


# (판정 키워드, 표시 사유) — 위에서부터 먼저 맞는 규칙을 쓴다
_ERROR_RULES = [
    # 사람이 직접 로그인/추가인증해야 하는 경우(카카오 관리자 추가인증 등).
    # 대시보드 카드에 '로그인 필요' 로 그대로 뜬다 — 다른 로그인 규칙보다 먼저 본다.
    (("로그인 필요",), "로그인 필요"),
    (("quota exceeded", "rate_limit_exceeded", "resource_exhausted"), "시트 쿼터 초과"),
    # 칸 모양 검사(_check_shapes)에 걸린 경우 — '수집 오류'로 뭉뚱그리면
    # 시트만 보고는 사이트가 바뀐 건지 일시 오류인지 알 수 없다.
    (("열 구성이 바뀐", "칸 내용이 예상과",
      "체크박스를 켜지 못"), "화면 바뀜"),
    (("백오프",), "로그인 대기"),
    (("자동 로그인", "로그인 실패", "login"), "로그인 실패"),
    # 크롬 오류 화면('앗, 이런!'·렌더러 크래시·메모리 부족) → 자동 재접속까지
    # 했는데도 못 연 경우. '시간 초과'로 뭉뚱그리면 사이트가 느린 건지 탭이
    # 죽은 건지 화면만 보고는 구분이 안 된다.
    (("페이지를 표시하지 못", "탭 응답 없음", "tab crashed",
      "chrome-error", "out of memory"), "페이지 오류"),
    (("timeout", "timed out", "시간초과"), "시간 초과"),
    (("no such window", "target window already closed",
      "web view not found"), "탭 닫힘"),
    (("invalid session id", "session deleted", "not reachable",
      "disconnected", "session not created"), "브라우저 끊김"),
    (("unexpected alert", "alert"), "알림창 차단"),
    (("no such element", "unable to locate element",
      "stale element"), "추출 불가"),
]


def classify_error(exc: BaseException) -> CollectError:
    """예외 → (짧은 사유, 원문). 어디에 걸렸는지 화면만 보고 알 수 있게 한다.

    ⚠️ 예외 '클래스 이름'까지 보고 판정한다. 셀레니움 TimeoutException 은
       str(e) 가 'Message: ' 한 줄뿐이라 본문만 보면 어떤 규칙에도 안 걸려
       '수집 오류 / 내용 없음' 으로 나왔다 — 사이트가 개편돼 목록이 안 뜨는,
       가장 흔하고 가장 중요한 실패가 하필 제일 안 보였다."""
    cls = exc.__class__.__name__
    raw = (str(exc) or "").strip()
    # 셀레니움은 내용 없이 'Message:' 만 담아 오기도 한다 → 그럴 땐 본문으로 안 친다
    msg = raw if raw.replace("Message:", "").strip() else ""
    low = f"{cls} {msg}".lower()
    kind = "수집 오류"
    for keys, label in _ERROR_RULES:
        if any(k in low for k in keys):
            kind = label
            break
    body = msg.splitlines()[0][:180] if msg else "화면에서 기다리던 요소가 나타나지 않았습니다"
    return CollectError(kind, f"{cls}: {body}")


# ══════════════════════════════════════════════════════════════
# [다중 PC 잠금]  구글시트 하트비트로 '수집기는 전체에서 한 대만'
# ══════════════════════════════════════════════════════════════
# 포트 잠금(acquire_collector_lock)은 같은 PC 안에서만 유효하다.
# 여러 PC가 같은 시트를 쓰면 서로의 결과를 '실패'로 덮어쓰므로,
# 시트 자체에 소유자와 하트비트를 남겨 한 대만 돌게 한다.
#   H1 = 소유자 'PC이름|PID'      H2 = 하트비트 '2026-07-21 14:30:05'
# ※ write_dashboard 가 A1:F1000 만 지우므로 H 열은 안전하다.
# 집계 출력 탭. 옛 빌드/외부 프로그램이 하드코딩한 '대시보드' 를 피해 별도 탭에 쓴다.
# → 그쪽이 계속 '대시보드' 를 덮어써도 이 탭은 오염되지 않는다.
#   Code.gs 의 TAB 상수도 반드시 같은 값이어야 한다.
DASHBOARD_TAB = "대시보드2"

_LAST_WRITTEN_STAMP = ""        # write_dashboard 가 마지막으로 쓴 D1 값(외부 writer 탐지용)
SHEET_LOCK_OWNER_CELL = "H1"
SHEET_LOCK_BEAT_CELL = "H2"
# H3 = 지금 수집 중인 코드의 버전. 하트비트와 함께 갱신하므로 '실제로 돌고 있는
# 버전'이 그대로 남는다 → 웹앱(Index.html)이 이 값을 읽어 화면에 표시한다.
# (PC 마다 업데이트가 늦게 반영될 수 있어, 화면에서 바로 확인할 수단이 필요하다)
SHEET_LOCK_VER_CELL = "H3"
# 하트비트가 이보다 오래되면 그 PC 는 죽은 것으로 보고 잠금을 인계한다.
# 하트비트를 수집 사이클과 분리해 HEARTBEAT_SEC(45초)마다 독립적으로 찍으므로,
# 살아있는 수집기는 이 안에 반드시 여러 번 갱신한다 → 짧게 잡아도 오인 종료 없음.
# (예전엔 사이클당 1회만 찍어 간격이 최대 300초까지 벌어져 420초로 크게 잡아야 했다)
SHEET_LOCK_STALE_SEC = 180      # 3분. 다른 PC 종료 후 인계 대기시간(구 420초→180초)
HEARTBEAT_SEC = 45              # 하트비트 갱신 주기(초). 사이클과 무관하게 백그라운드로 찍음


def _machine_id() -> str:
    return f"{socket.gethostname()}|{os.getpid()}"


def _beat_age_sec(beat: str) -> Optional[int]:
    """하트비트 문자열 → 몇 초 전인지. 못 읽으면 None(=판단 불가)."""
    try:
        dt = datetime.strptime((beat or "").strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return int((datetime.now() - dt).total_seconds())


def _dash_ws(sh):
    """집계 탭을 얻는다. 없으면 만든다(첫 실행/탭 이름 변경 대비)."""
    import gspread
    try:
        return sh.worksheet(DASHBOARD_TAB)
    except gspread.WorksheetNotFound:
        return sh.add_worksheet(title=DASHBOARD_TAB, rows=1000, cols=12)


def _lock_ws():
    import gspread
    gc = gspread.service_account(filename=str(SERVICE_ACCOUNT_FILE))
    return _dash_ws(gc.open_by_url(GSHEET_URL))


def _read_lock(ws) -> tuple:
    rows = ws.get(f"{SHEET_LOCK_OWNER_CELL}:{SHEET_LOCK_BEAT_CELL}")
    rows = (list(rows) + [[], []])[:2]
    owner = (rows[0][0] if rows[0] else "").strip()
    beat = (rows[1][0] if rows[1] else "").strip()
    return owner, beat


def _write_lock(ws, owner: str) -> None:
    """H1 소유자 · H2 하트비트 · H3 실행 중인 버전을 한 번에 기록.
    (버전을 같이 남겨야 웹앱에서 '이 PC 가 어떤 버전으로 돌고 있는지' 보인다)"""
    _sheet_call(ws.update,
                values=[[owner], [f"{datetime.now():%Y-%m-%d %H:%M:%S}"],
                        [app_version()]],
                range_name=f"{SHEET_LOCK_OWNER_CELL}:{SHEET_LOCK_VER_CELL}",
                value_input_option="RAW")


def sheet_lock_blocker() -> Optional[str]:
    """다른 PC가 잠금을 쥐고 있으면 그 소유자 문자열, 아니면 None.
    같은 PC 이름의 잠금은 '죽은 흔적'이므로 막지 않는다 —
    포트 잠금(9765)이 이 PC 안에 수집기가 하나뿐임을 이미 보장한다.
    (GUI 가 시작 전에 확인하는 용도로도 쓴다)"""
    try:
        owner, beat = _read_lock(_lock_ws())
    except Exception:
        return None                     # 시트를 못 읽으면 막지 않음(수집기가 알아서 실패)
    me = _machine_id()
    if not owner or owner == me:
        return None
    if owner.split("|")[0] == socket.gethostname():
        return None                     # 같은 PC의 잔여 잠금 → 회수 대상
    age = _beat_age_sec(beat)
    if age is None or age >= SHEET_LOCK_STALE_SEC:
        return None                     # 하트비트 끊김 → 그 PC 는 죽었다고 보고 인계
    return f"{owner} (하트비트 {age}초 전)"


def claim_sheet_lock() -> tuple:
    """수집기 시작 시 1회. (획득여부, 소유자문자열)."""
    blocker = sheet_lock_blocker()
    if blocker:
        return False, blocker
    ws = _lock_ws()
    me = _machine_id()
    _write_lock(ws, me)
    time.sleep(3)                       # 동시 진입 시 늦게 쓴 쪽이 이기도록 재확인
    owner2, _ = _read_lock(ws)
    return (owner2 == me), owner2


def refresh_sheet_lock() -> tuple:
    """매 사이클 하트비트 갱신. 다른 PC가 가져갔으면 (False, 소유자)."""
    ws = _lock_ws()
    owner, _ = _read_lock(ws)
    me = _machine_id()
    if owner and owner != me:
        return False, owner
    _write_lock(ws, me)
    return True, me


def release_sheet_lock() -> None:
    """이 PC 가 쥔 잠금을 반납한다(다른 PC 잠금은 건드리지 않음).
    ※ PID 가 아니라 PC 이름으로 비교한다 — GUI 가 수집기를 terminate() 로 끄면
      자식의 finally 가 안 돌아 잠금이 남는데, 그걸 GUI 가 대신 반납해야
      다른 PC 가 7분(SHEET_LOCK_STALE_SEC)을 기다리지 않는다."""
    try:
        ws = _lock_ws()
        owner, _ = _read_lock(ws)
        if owner and owner.split("|")[0] == socket.gethostname():
            ws.update(values=[[""], [""]],
                      range_name=f"{SHEET_LOCK_OWNER_CELL}:{SHEET_LOCK_BEAT_CELL}",
                      value_input_option="RAW")
    except Exception:
        pass


def beat_sheet_lock() -> bool:
    """하트비트(H1 소유자 + H2 시각)를 1회 갱신. 내가 소유자일 때만 쓴다.
    다른 PC 가 소유자로 바뀌었으면 False(=인계됨) → 호출부가 하트비트를 멈춘다."""
    ws = _lock_ws()
    owner, _ = _read_lock(ws)
    me = _machine_id()
    # 남이 가져갔으면(같은 PC 이름의 잔여 잠금은 내 것으로 회수) 중단
    if owner and owner != me and owner.split("|")[0] != socket.gethostname():
        return False
    _write_lock(ws, me)
    return True


def start_heartbeat() -> threading.Event:
    """백그라운드에서 HEARTBEAT_SEC 마다 하트비트를 갱신하는 스레드 시작.

    수집 순회(one_cycle)가 오래 걸려도 하트비트는 이 스레드가 계속 찍으므로,
    다른 PC 는 이 수집기가 '살아있음'을 정확히 안다 → SHEET_LOCK_STALE_SEC 를
    짧게(3분) 잡아도 라이브 수집기가 오인 종료되지 않는다.
    반환된 Event 의 .set() 을 호출하면 다음 주기에 스레드가 멈춘다."""
    stop = threading.Event()

    def loop():
        # stop.wait(t): t초 대기하다 stop 이 set 되면 True 반환 → 즉시 종료
        while not stop.wait(HEARTBEAT_SEC):
            try:
                if not beat_sheet_lock():
                    print("[하트비트] 잠금이 다른 PC로 인계됨 → 하트비트 중단")
                    sys.stdout.flush()
                    return
            except Exception:
                pass                    # 일시적 시트 오류는 무시(다음 주기 재시도)

    threading.Thread(target=loop, daemon=True).start()
    return stop


# 대시보드에 표시할 채널 순서
DASHBOARD_ORDER = ["gangnamunni", "babitalk", "yeosin_ticket", "naver_map",
                   "online_consult", "online_booking", "kakaotalk", "purpleyoung"]


INSTA_TAB = "인스타"          # 시트 탭 이름 — IMPORTRANGE 로 채워지는 원본
# 화면(대시보드·웹앱)에 보일 이름. 탭 이름과 다르다 — 탭을 건드리면 IMPORTRANGE 가
# 깨지므로 표시 이름만 따로 둔다. 웹앱 Index.html 의 CH/URLS/ICO 키와 같아야 한다.
INSTA_NAME = "인스타_잠재고객"


def read_instagram_rows(sh) -> list:
    """'인스타' 탭(IMPORTRANGE로 채워짐)에서 미연락 건만 읽어 대시보드 상세행으로.
    구조(2행 헤더, 3행부터): A=No B=이름 C=신청시각 D=원하는부위 E=연락처
                          F=연락여부(FALSE/TRUE) G=날짜 H=채널
    반환: [[이름, 신청항목, 시각(G열), 연락처], ...]  (F=FALSE & 이름 있음)
    """
    ws = sh.worksheet(INSTA_TAB)
    rows = []
    for r in ws.get("A3:H1000"):
        r = (list(r) + [""] * 8)[:8]          # 뒤쪽 빈 셀 패딩
        name = (r[1] or "").strip()           # B
        contacted = (r[5] or "").strip().upper()  # F
        if not name or contacted != "FALSE":  # 빈 행·이미 연락(TRUE) 제외
            continue
        rows.append([name,                    # 이름
                     (r[3] or "").strip(),     # D 신청항목
                     _to_sheet_date((r[6] or "").strip()),  # G 날짜
                     (r[4] or "").strip()])    # E 연락처
    return rows


# ══════════════════════════════════════════════════════════════
# [텔레그램 알림]  새 상담 / 수집 실패를 push. 이미 알린 건은 파일로 기억.
# ══════════════════════════════════════════════════════════════
NOTIFY_PATH = BASE_DIR / "notified.json"      # 이미 알린 지문 저장(중복 알림 방지)
_NOTIFY_KEEP_SEC = 7 * 24 * 3600              # 이 기간 지난 지문은 정리(파일 비대 방지)


def telegram_enabled() -> bool:
    return bool(TELEGRAM_TOKEN.strip() and TELEGRAM_CHAT_ID.strip())


def send_telegram(text: str) -> bool:
    """텔레그램 메시지 전송. 실패해도 수집을 막지 않도록 예외를 삼킨다."""
    return bool(send_telegram_id(text))


def send_telegram_id(text: str) -> int:
    """send_telegram 과 같지만 보낸 메시지 번호를 돌려준다(나중에 고쳐 쓰기용). 실패면 0."""
    if not telegram_enabled():
        return 0
    import requests
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        r = requests.post(url, timeout=10, data={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        })
        if r.status_code != 200:
            print(f"[텔레그램] 전송 실패 {r.status_code}: {r.text[:150]}")
            return 0
        return int((r.json().get("result") or {}).get("message_id") or 0) or -1
    except Exception as e:
        print(f"[텔레그램] 전송 오류: {e}")
        return 0


def edit_telegram(msg_id: int, text: str) -> bool:
    """이미 보낸 메시지 내용을 바꾼다. 실패해도 예외를 삼킨다."""
    if not (telegram_enabled() and msg_id and msg_id > 0):
        return False
    import requests
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/editMessageText"
    try:
        r = requests.post(url, timeout=10, data={
            "chat_id": TELEGRAM_CHAT_ID,
            "message_id": msg_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        })
        if r.status_code != 200 and "not modified" not in r.text:
            print(f"[텔레그램] 수정 실패 {r.status_code}: {r.text[:150]}")
            return False
        return True
    except Exception as e:
        print(f"[텔레그램] 수정 오류: {e}")
        return False


def send_telegram_photo(png: bytes, caption: str = "") -> bool:
    """화면 캡처 전송(카카오 추가인증 실패 보고용). 실패해도 예외를 삼킨다."""
    if not telegram_enabled():
        return False
    import requests
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    try:
        r = requests.post(url, timeout=20,
                          data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption},
                          files={"photo": ("screen.png", png, "image/png")})
        return r.status_code == 200
    except Exception as e:
        print(f"[텔레그램] 사진 전송 오류: {e}")
        return False


# ── 텔레그램 → 수집기 (카카오 추가인증 번호 받기) ─────────────────
# 봇은 그룹에서 '봇 메시지에 단 답장'과 '/명령'만 받는다(개인정보 모드).
# 그래서 인증번호는 '알림에 답장' 또는 '/code 123456' 으로 받는다.
# 이 봇의 getUpdates 를 쓰는 곳은 여기뿐이다(웹훅 없음).
_TG_OFFSET = 0


def telegram_auth_replies(since: float, wait: int = 0) -> list:
    """since(유닉스 시각) 이후 알림방에 온 메시지 중 인증 관련만 →
    [('code', '123456') | ('resend', '')]. wait 초 동안 새 메시지를 기다린다."""
    global _TG_OFFSET
    if not telegram_enabled():
        return []
    import requests
    try:
        r = requests.get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates",
                         timeout=wait + 10,
                         params={"offset": _TG_OFFSET, "timeout": wait,
                                 "allowed_updates": json.dumps(["message"])})
        ups = r.json().get("result", []) if r.status_code == 200 else []
    except Exception as e:
        print(f"[텔레그램] 답장 확인 오류: {e}")
        if wait:
            time.sleep(min(wait, 5))            # 네트워크 오류 때 헛돌지 않게
        return []
    out = []
    for u in ups:
        _TG_OFFSET = max(_TG_OFFSET, u.get("update_id", 0) + 1)
        m = u.get("message") or {}
        if str((m.get("chat") or {}).get("id")) != str(TELEGRAM_CHAT_ID).strip():
            continue                            # 알림방 밖의 메시지는 무시
        if m.get("date", 0) < since:
            continue
        text = (m.get("text") or "").strip()
        cmd = re.match(r"^/(\w+)(?:@\w+)?\s*(.*)$", text, re.S)
        digits = re.sub(r"[\s-]", "", cmd.group(2) if cmd else text)
        if cmd and cmd.group(1).lower() not in ("kakao", "code"):
            continue
        if re.fullmatch(r"\d{4,8}", digits):
            if cmd or (m.get("reply_to_message") or {}).get("from", {}).get("is_bot") \
                    or text.replace(" ", "").replace("-", "").isdigit():
                out.append(("code", digits))
        elif cmd and cmd.group(1).lower() == "kakao" and not cmd.group(2).strip():
            out.append(("resend", ""))
    return out


KAKAO_RELAY_TAB = "카카오인증"     # appsscript/카카오인증.js 의 KAKAO_RELAY_TAB 과 같아야 함
_RELAY_WS = None


def kakao_relay_code(since: float) -> str:
    """휴대폰 자동전달(웹앱 중계)이 시트에 적어둔 인증번호. since 이후 것만, 읽으면 지운다.
    탭이 없거나(아직 한 번도 안 옴) 오류면 빈 문자열."""
    global _RELAY_WS
    try:
        if _RELAY_WS is None:
            import gspread
            gc = gspread.service_account(filename=str(SERVICE_ACCOUNT_FILE))
            _RELAY_WS = gc.open_by_url(GSHEET_URL).worksheet(KAKAO_RELAY_TAB)
        row = (_RELAY_WS.get("A1:B1") or [[]])[0]
    except Exception as e:
        if "WorksheetNotFound" not in e.__class__.__name__:
            print(f"[카카오 중계] 시트 읽기 오류: {e.__class__.__name__}: {str(e)[:100]}")
            _RELAY_WS = None                    # 다음에 다시 연결
        return ""
    code = re.sub(r"\D", "", str(row[0])) if row else ""
    try:
        at = float(row[1]) if len(row) > 1 else 0
    except ValueError:
        at = 0
    if not code or at < since:
        return ""
    try:
        _RELAY_WS.batch_clear(["A1"])           # 같은 번호를 두 번 쓰지 않게
    except Exception:
        pass
    return code


def _load_notify_state() -> dict:
    """{'seen': {지문: 마지막본시각}, 'fail': {채널: 마지막알림시각}}"""
    try:
        d = json.loads(NOTIFY_PATH.read_text(encoding="utf-8"))
        d.setdefault("seen", {})
        d.setdefault("fail", {})
        d.setdefault("prev_unread", 0)
        return d
    except Exception:
        return {"seen": {}, "fail": {}, "prev_unread": 0, "_fresh": True}   # 파일 없음 = 첫 실행


def _save_notify_state(state: dict) -> None:
    now = time.time()
    # 오래된 지문 정리
    state["seen"] = {k: v for k, v in state.get("seen", {}).items()
                     if now - v < _NOTIFY_KEEP_SEC}
    state.pop("_fresh", None)
    try:
        NOTIFY_PATH.write_text(json.dumps(state, ensure_ascii=False),
                               encoding="utf-8")
    except Exception as e:
        print(f"[텔레그램] 상태 저장 오류: {e}")


def _esc_html(s: str) -> str:
    """텔레그램 parse_mode=HTML 로 보낼 본문 escape.
    예외 원문에 '<' 가 섞이면 메시지 전체가 거부돼 알림이 통째로 사라진다."""
    return (str(s or "").replace("&", "&amp;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def _fmt_dur(sec: float) -> str:
    """경과 초 → '3분' / '1시간 20분' / '1일 3시간'."""
    m = int(max(0, sec) // 60)
    if m < 1:
        return "1분 미만"
    d, h, mm = m // 1440, (m % 1440) // 60, m % 60
    p = []
    if d:
        p.append(f"{d}일")
    if h:
        p.append(f"{h}시간")
    if mm or not p:
        p.append(f"{mm}분")
    return " ".join(p)


def _fail_rec(v) -> dict:
    """state['fail'] 값 정규화 → {first, last, reason}.
    first  = 처음 실패를 알린 시각(복구까지 걸린 시간 계산용)
    last   = 마지막으로 알린 시각(재알림 간격용)
    ※ 옛 형식(숫자 = 마지막 알림 시각)도 그대로 받아들인다. 버전이 섞여 돌아도
      notified.json 때문에 알림이 죽으면 안 된다."""
    if isinstance(v, dict):
        def num(k):
            try:
                return float(v.get(k) or 0)
            except (TypeError, ValueError):
                return 0.0
        return {"first": num("first"), "last": num("last"),
                "reason": str(v.get("reason") or "")}
    try:
        t = float(v)
    except (TypeError, ValueError):
        t = 0.0
    return {"first": t, "last": t, "reason": ""}


def _row_fingerprint(row: list) -> str:
    """상세행 [채널, 이름, 내용, 시각, 연락처] → 안정적 지문.
    시각은 카카오톡 상대표시('오전 11:10')처럼 바뀌므로 제외한다."""
    ch, name, info, _t, contact = (list(row) + [""] * 5)[:5]
    return "|".join(str(x).strip() for x in (ch, name, contact, info))


def _collector_footer() -> str:
    """알림 하단에 붙일 '🖥 PC · 작동 중 · N분 전' 문구.
    시트 D1 스탬프에서 수집 PC와 경과 시간을 뽑아 대시보드와 같은 표기를 쓴다."""
    try:
        stamp = read_dashboard_data().get("updated", "")
    except Exception:
        stamp = ""
    host = socket.gethostname()
    if " · " in stamp:                      # '… 완료 · DESKTOP-QDP5L4A'
        host = stamp.rsplit(" · ", 1)[1].strip() or host
    mins = _stamp_minutes_ago(stamp)
    when = "방금" if mins == 0 else (f"{mins}분 전" if mins is not None else "시각 미상")
    return f"\n\n<i>🖥 {host} · 작동 중 · {when}</i>"


def notify_new_and_failures(detail_rows: list, failed: list,
                            total_unread: int = None) -> None:
    """detail_rows: [[채널,이름,내용,시각,연락처], ...] (헤더 제외)
       failed: [(채널명, 사유), ...]
       total_unread: 전체 미확인 건수(메시지에 표기). None 이면 detail_rows 수로 대체.
    새 상담 → 건별 알림, 수집 실패 → 채널별 재알림 간격 두고 알림."""
    if total_unread is None:
        total_unread = len(detail_rows)
    if not telegram_enabled():
        return
    state = _load_notify_state()
    seen = state["seen"]
    fresh = state.get("_fresh", False)      # 첫 실행이면 폭탄 방지: 알리지 않고 학습만
    now = time.time()

    # ── 새 상담 ──
    new_rows = []
    for row in detail_rows:
        fp = _row_fingerprint(row)
        if fp not in seen:
            new_rows.append(row)
        seen[fp] = now                      # 봤으므로 갱신(재알림 방지)

    if new_rows and not fresh:
        # 채널별로 묶어서 한 메시지에(알림 폭탄 방지)
        from collections import defaultdict
        by_ch = defaultdict(list)
        for ch, name, info, t, contact in (
                (r + [""] * 5)[:5] for r in new_rows):
            by_ch[ch].append((name, info, t, contact))
        # 헤더: 새 상담 N건 + 전체 미확인 M건
        lines = [f"🔔 <b>새 상담 {len(new_rows)}건</b> · 전체 미확인 {total_unread}건"]
        for ch, rows in by_ch.items():
            lines.append(f"\n<b>[{ch}]</b> {len(rows)}건")
            for name, info, t, contact in rows[:10]:   # 채널당 최대 10건 표기
                c = f"\n   📞 {contact}" if contact else ""
                tt = f" · {t}" if t else ""
                lines.append(f"• <b>{name}</b>{tt}\n   💬 {info}{c}")
            if len(rows) > 10:
                lines.append(f"… 외 {len(rows) - 10}건")
        send_telegram("\n".join(lines) + _collector_footer())

    # ── 모두 처리 완료(미확인이 있다가 0건이 된 순간에만 1회) ──
    #    계속 0건이면 조용. prev_unread 로 전환 시점만 잡는다.
    #    ※ 수집 실패로 0이 된 걸 '완료'로 오인하지 않도록 실패 없을 때만 보낸다.
    prev_unread = state.get("prev_unread", 0)
    if not fresh and prev_unread > 0 and total_unread == 0 and not failed:
        send_telegram("✅ <b>미확인 상담 모두 처리 완료</b>\n"
                      "대기 중인 상담이 없습니다." + _collector_footer())
    # 실패로 0이 된 경우엔 prev_unread 를 덮지 않는다(실패 해소 뒤 재판정 위해).
    if not failed:
        state["prev_unread"] = total_unread

    # ── 수집 실패(재알림 간격 적용) ──
    if not fresh:
        for ch_name, reason in failed:
            # 카카오 관리자 추가인증은 🔐 인증 카드가 따로 알린다 → 같은 일로 한 시간마다
            # '수집 실패'가 또 오지 않게 뺀다(복구 알림도 인증 카드가 맡는다).
            if "AdminAuthRequired" in reason:
                continue
            rec = _fail_rec(state["fail"].get(ch_name))
            if now - rec["last"] >= TELEGRAM_FAIL_RENOTIFY_MIN * 60:
                if send_telegram(f"⚠️ <b>{ch_name} 수집 실패</b>\n{_esc_html(reason)}"
                                 + _collector_footer()):
                    rec["last"] = now
                    rec["first"] = rec["first"] or now   # 첫 실패 시각은 유지
                    rec["reason"] = reason
                    state["fail"][ch_name] = rec

    # ── 실패가 해소된 채널 → 정상화 알림(1회) + 재알림 타이머 초기화 ──
    #    '실패 알림이 실제로 나갔던' 채널만 알린다. 알린 적 없는 일시 실패까지
    #    복구를 알리면 조용히 지나갔어야 할 건에 알림이 붙는다.
    #    브라우저가 끊기면 여러 채널이 한꺼번에 죽으므로 한 메시지로 묶는다.
    failed_names = {n for n, _ in failed}
    recovered = []
    for n in list(state["fail"]):
        if n in failed_names:
            continue
        rec = _fail_rec(state["fail"].pop(n))
        if rec["last"]:
            recovered.append((n, rec))

    if recovered and not fresh:
        if len(recovered) == 1:
            name, rec = recovered[0]
            body = (f"✅ <b>{name} 수집 정상화</b>\n"
                    f"{_fmt_dur(now - rec['first'])} 만에 복구됐습니다.")
            if rec["reason"]:
                body += f"\n<i>직전 오류: {_esc_html(rec['reason'][:120])}</i>"
        else:
            lines = [f"✅ <b>수집 정상화</b> · {len(recovered)}개 채널"]
            for name, rec in recovered:
                lines.append(f"• <b>{name}</b> · {_fmt_dur(now - rec['first'])} 만에 복구")
            body = "\n".join(lines)
        send_telegram(body + _collector_footer())

    _save_notify_state(state)


# ══════════════════════════════════════════════════════════════
# [개편 감지]  화면 구조가 바뀌면 '그 사이클에' 알린다
# ══════════════════════════════════════════════════════════════
# 왜 필요한가(실제 사고 두 건):
#   · 바비톡이 표에 '예약 관리' 열을 끼워 넣어 그 뒤 열이 한 칸씩 밀렸다.
#     코드는 예외 없이 잘 돌았고, 다만 CS메모 대신 '소진'(금액)을 읽어
#     금액은 늘 값이 있으니 모든 행을 '메모 있음'으로 걸러 신규가 0건이 됐다.
#   · 강남언니가 사이드바 '채팅상담' 메뉴에서 숫자 뱃지를 없앴다. 뱃지가 1 이상일
#     때만 채팅을 수집하도록 돼 있어서, 채팅 수집이 통째로 꺼진 채 방치됐다.
# 둘 다 '예외'가 아니라 조용한 오작동이라 기존 수집 실패 알림에 안 걸렸다.
# 사람이 우연히 눈치챌 때까지 갔다 → 그래서 아래 두 개의 그물을 둔다.
#
#   1) 구조 지문(check_page_changes)
#      채널이 매 수집마다 화면 뼈대를 self.signature 에 적어둔다.
#      지난번과 다르면 '무엇이 어떻게 달라졌는지'를 텔레그램으로 1회 알린다.
#      → 개편 당일에 알게 된다. 코드가 아직 안 깨졌어도 미리 본다.
#   2) 조용한 0건(check_silent_zero)
#      지문이 그대로여도 '판정 기준'만 바뀌는 개편이 있을 수 있다.
#      '화면엔 새 행이 들어왔는데 수집은 0건' 이 연속되면 알린다.
#      새 행이 실제로 들어온 사이클만 세므로, 한가해서 0건인 날엔 안 울린다.
SIGNATURE_PATH = BASE_DIR / "page_signature.json"
SILENT_ZERO_STRIKES = 5      # '새 행 있는데 0건' 이 몇 번 이어지면 알릴지
SILENT_ZERO_RENOTIFY_H = 24  # 같은 채널 재알림 최소 간격(시간)
SILENT_ZERO_KEEP = 2000      # 채널별로 기억할 행 지문 수(목록 전체보다 커야 함)


def _console_safe(text: str) -> str:
    """콘솔(cp949)에 찍어도 안전한 문자열로. 텔레그램용 원문은 건드리지 않는다.

    윈도우 기본 콘솔은 cp949 라 이모지·em dash 를 못 찍고 UnicodeEncodeError 를
    낸다. 알림을 찍다가 수집 사이클이 죽는 일이 없도록 여기서 한 번 거른다."""
    t = (text or "").replace("<b>", "").replace("</b>", "").replace("<i>", "")
    t = t.replace("</i>", "")
    try:
        enc = sys.stdout.encoding or "utf-8"
    except Exception:
        enc = "utf-8"
    return t.encode(enc, "replace").decode(enc, "replace")


def _load_drift_state() -> dict:
    """{'sig': {채널키: 지문}, 'zero': {채널키: {rows, strikes, notified}}}"""
    try:
        d = json.loads(SIGNATURE_PATH.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    d.setdefault("sig", {})
    d.setdefault("zero", {})
    return d


def _save_drift_state(d: dict) -> None:
    try:
        SIGNATURE_PATH.write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        print(f"[개편감지] 지문 저장 실패: {e}")


def _diff_item(label: str, old, new) -> List[str]:
    """지문 항목 하나의 '사람이 읽는' 변경 설명. 같으면 빈 목록."""
    if old == new:
        return []
    if isinstance(old, list) and isinstance(new, list):
        added = [x for x in new if x not in old]
        gone = [x for x in old if x not in new]
        body = []
        if added:
            body.append(f"  + 생김: {', '.join(map(str, added))}")
        if gone:
            body.append(f"  - 없어짐: {', '.join(map(str, gone))}")
        if not body:                       # 항목은 그대로인데 순서만 바뀐 경우
            body.append(f"  ~ 순서 바뀜: {' / '.join(map(str, new))}")
        return [f"<b>{_esc_html(label)}</b>"] + [_esc_html(b) for b in body]
    return [f"<b>{_esc_html(label)}</b>",
            _esc_html(f"  {old} -> {new}")]


def check_page_changes(results: list) -> None:
    """채널이 남긴 화면 지문을 지난번과 비교해, 달라진 것만 1회 알린다.

    · 처음 보는 채널/항목은 조용히 배우기만 한다(첫 실행 알림 폭탄 방지).
    · 알린 뒤 새 지문을 기준으로 저장한다 → 같은 변경으로 계속 울리지 않는다.
    · 수집이 실패한 채널은 화면을 제대로 못 봤을 수 있으니 건너뛴다.
    · 이번에 확인 못 한 항목(예: Q&A 를 건너뜀)은 '없어짐' 으로 보지 않는다."""
    state = _load_drift_state()
    sigs, msgs = state["sig"], []
    for ch, items in results:
        if isinstance(items, CollectError) or items is None:
            continue
        sig = getattr(ch, "signature", None) or {}
        if not sig:
            continue
        old = sigs.get(ch.key) or {}
        lines = []
        for k, v in sig.items():
            if k in old:                    # 처음 보는 항목은 배우기만 한다
                lines += _diff_item(k, old[k], v)
        merged = dict(old)
        merged.update(sig)                  # 이번에 못 본 항목은 이전 값을 유지
        sigs[ch.key] = merged
        if lines:
            msgs.append(f"🧬 <b>{_esc_html(ch.name)} 화면 구조 변경</b>\n"
                        + "\n".join(lines))
    _save_drift_state(state)
    for m in msgs:
        print(_console_safe(m))
        send_telegram(m + "\n\n<i>수집 건수가 갑자기 0건이 되거나 시트 칸이 "
                          "밀리지 않았는지 확인하세요.</i>" + _collector_footer())


def check_silent_zero(results: list) -> None:
    """'화면엔 새 행이 들어왔는데 수집은 0건' 이 이어지면 알린다.

    구조 지문이 못 잡는 개편 — 머리글은 그대로인데 '신규' 판정 기준(빈 메모칸의
    모양 등)만 바뀐 경우 — 를 결과 쪽에서 잡는 마지막 그물이다.
    새 행이 실제로 들어온 사이클만 세기 때문에, 상담이 없어서 0건인 날에는
    한 번도 세지 않는다(= 안 울린다)."""
    state = _load_drift_state()
    zero, now = state["zero"], time.time()
    for ch, items in results:
        if isinstance(items, CollectError) or items is None:
            continue
        keys = list(getattr(ch, "row_keys", None) or [])
        if not keys:                        # 행 지문을 안 남기는 채널은 감시 안 함
            continue
        rec = zero.get(ch.key) or {}
        prev = set(rec.get("rows") or [])
        fresh = [k for k in keys if k not in prev]
        # 지문은 '전부' 기억해야 한다. 예전엔 앞 60개만 저장해서, 목록이 60건을
        # 넘는 채널(네이버지도 = 90일치 예약 수백 건)은 61번째부터가 매번 '새 행'
        # 으로 보였다 → 상담이 없어도 사이클마다 strike 가 쌓여 하루 한 번 헛알림.
        rec["rows"] = keys[:SILENT_ZERO_KEEP]
        if items:                           # 한 건이라도 잡았으면 정상 — 초기화
            rec["strikes"] = 0
        elif prev and fresh:                # 새 행이 들어왔는데 0건
            rec["strikes"] = int(rec.get("strikes", 0)) + 1
        zero[ch.key] = rec
        if (rec.get("strikes", 0) >= SILENT_ZERO_STRIKES
                and now - float(rec.get("notified") or 0)
                >= SILENT_ZERO_RENOTIFY_H * 3600):
            msg = (f"🕳 <b>{_esc_html(ch.name)} 신규 0건이 계속됩니다</b>\n"
                   f"화면에는 새 상담이 {rec['strikes']}번 들어왔는데 수집은 "
                   f"계속 0건입니다.\n"
                   f"<i>사이트 개편으로 '신규' 판정 기준이 바뀌었을 수 있습니다 — "
                   f"화면과 시트를 맞춰 보세요.</i>")
            print(_console_safe(msg))
            if send_telegram(msg + _collector_footer()):
                rec["notified"] = now
                rec["strikes"] = 0
    _save_drift_state(state)


SCRAPE_BREAK_STRIKES = 3     # 로그인 뒤 목록에서 막힌 게 몇 사이클 이어지면 알릴지
SCRAPE_BREAK_RENOTIFY_H = 6  # 계속 막혀 있으면 몇 시간마다 다시 알릴지


def check_scrape_breaks(results: list) -> None:
    """'로그인은 됐는데 목록 화면에서 기다리던 요소를 못 찾는' 실패가 이어지면 알린다.

    사이트가 화면을 크게 바꾸면 표·버튼을 못 찾아 '시간 초과'로만 끝난다.
    한 번은 인터넷이 느린 탓일 수 있어 SCRAPE_BREAK_STRIKES 번 연속일 때 알리고,
    해결될 때까지 SCRAPE_BREAK_RENOTIFY_H 시간마다 다시 알린다.
    로그인 실패·브라우저 끊김은 여기 오지 않는다(일반 수집 실패 알림이 따로 나간다)."""
    state = _load_drift_state()
    brk, now = state.setdefault("brk", {}), time.time()
    for ch, items in results:
        rec = brk.get(ch.key) or {}
        # 관리자 추가인증에 막힌 건 화면 개편이 아니다(🔐 인증 카드가 따로 알린다)
        # → 예전엔 이것도 세어져 '화면 구조 변경 의심'이 잘못 울렸다.
        auth_block = isinstance(items, CollectError) and "AdminAuthRequired" in items.detail
        if auth_block:
            continue                            # 기록은 그대로 두고 세지도 알리지도 않는다
        if not (isinstance(items, CollectError) and getattr(ch, "scrape_broke", False)):
            if rec.get("notified"):             # 알렸던 채널이 풀렸으면 한 번 알림
                send_telegram(f"✅ <b>{_esc_html(ch.name)} 목록 화면 정상화</b>\n"
                              f"다시 정상적으로 읽고 있습니다." + _collector_footer())
            brk.pop(ch.key, None)
            continue
        rec["strikes"] = int(rec.get("strikes", 0)) + 1
        rec["reason"] = items.detail
        if (rec["strikes"] >= SCRAPE_BREAK_STRIKES
                and now - float(rec.get("notified") or 0) >= SCRAPE_BREAK_RENOTIFY_H * 3600):
            msg = (f"🧬 <b>{_esc_html(ch.name)} 화면 구조 변경 의심</b>\n"
                   f"로그인은 되는데 목록 화면을 {rec['strikes']}번 연속 읽지 못했습니다.\n"
                   f"<i>{_esc_html(items.detail[:200])}</i>\n\n"
                   f"사이트 화면이 바뀌었을 수 있습니다 — 직접 열어 확인해 주세요.")
            print(_console_safe(msg))
            if send_telegram(msg + _collector_footer()):
                rec["notified"] = now
        brk[ch.key] = rec
    _save_drift_state(state)


def write_dashboard(results: list) -> None:
    """
    results: [(channel, items|None)]  (None=이번 사이클 수집 실패)
    '대시보드' 탭에 요약(채널별 미확인수+잔액) + 상세(통합목록) + 업데이트 시각 기록.
    실패한 채널은 시트의 기존 값(미확인수/잔액)을 유지한다.
    """
    import gspread
    gc = gspread.service_account(filename=str(SERVICE_ACCOUNT_FILE))
    sh = gc.open_by_url(GSHEET_URL)
    ws = _dash_ws(sh)

    by_key = {ch.key: (ch, items) for ch, items in results}

    # 실패 채널의 기존 값 유지를 위해 현재 요약 읽기 {채널명: [미확인, 잔액, 비고]}
    prev = {}
    try:
        for row in ws.get("A4:D12"):
            if row and row[0]:
                prev[row[0]] = (row[1:] + ["", "", ""])[:3]
    except Exception:
        pass

    # 스크랩으로는 못 얻고 사람이 채널 탭에 적어두는 잔액(네이버지도 E1 등)을
    # 미리 읽어둔다. 수집 성공/실패와 무관한 값이라 두 경우 모두에 쓴다.
    # 못 읽으면 조용히 건너뛴다 → 아래에서 시트의 이전 값이 그대로 유지된다.
    sheet_bal = {}
    for _ch, _ in results:
        cell = getattr(_ch, "BALANCE_CELL", "")
        if not cell:
            continue
        try:
            _cws = _sheet_call(sh.worksheet, _ch.SHEET_TAB)
            v = (_sheet_call(_cws.acell, cell).value or "").strip()
            if v:
                sheet_bal[_ch.key] = v
        except Exception as e:
            print(f"[{_ch.name}] 잔액 셀({cell})을 읽지 못했습니다"
                  f"(이전 값 유지): {classify_error(e).detail}")

    summary = [["🔔 상담 통합 대시보드", "", "", _now_stamp()],
               [],
               ["채널", "미확인", "잔액", "비고"]]
    detail = [["채널", "이름", "내용", "시각", "연락처"]]
    failed = []                             # 텔레그램 실패 알림용 [(채널명, 사유)]
    total = 0

    for key in DASHBOARD_ORDER:
        pair = by_key.get(key)
        if not pair:
            continue
        ch, items = pair
        # 수집 실패 → 사유를 그대로 기록(잔액은 이전값 유지, 비고에 예외 원문)
        bal = sheet_bal.get(ch.key) or ch.header_cells.get("E1", "")
        if isinstance(items, CollectError):
            p = prev.get(ch.name, ["", "", ""])
            summary.append([ch.name, items.kind, bal or p[1], items.detail])
            failed.append((ch.name, f"{items.kind} · {items.detail}"))
            continue
        if items is None:                       # 사유 미상(구버전 호출 호환)
            p = prev.get(ch.name, ["", "", ""])
            summary.append([ch.name, "실패", bal or p[1], p[2]])
            continue
        cnt = len(items)
        total += cnt
        summary.append([ch.name, cnt, bal,
                        ch.header_cells.get("F1", "")])
        for r in ch.dashboard_rows(items):
            detail.append([ch.name] + list(r))

    # 인스타: 스크랩 없이 '인스타' 탭(IMPORTRANGE) 데이터만 읽어 합침
    #   B=이름 D=신청항목 E=연락처 F=연락여부 G=날짜, F가 FALSE(미연락)인 행만
    try:
        insta = read_instagram_rows(sh)
        summary.append([INSTA_NAME, len(insta), "", ""])
        total += len(insta)
        for r in insta:
            detail.append([INSTA_NAME] + list(r))
    except Exception as e:
        err = classify_error(e)
        print(f"[인스타] 시트 읽기 오류: {err.detail}")
        p = prev.get(INSTA_NAME, ["", "", ""])
        summary.append([INSTA_NAME, err.kind, p[1], err.detail])
        failed.append((INSTA_NAME, f"{err.kind} · {err.detail}"))

    summary.append(["합계", total, "", ""])

    # 텔레그램 알림(새 상담·수집 실패). 시트 기록과 무관하게 예외를 삼킨다.
    try:
        notify_new_and_failures(detail[1:], failed, total_unread=total)   # 헤더 제외
    except Exception as e:
        print(f"[텔레그램] 알림 처리 오류: {e}")

    # 사이트 개편 감지(화면 구조 변경 · 조용한 0건). 실패해도 시트 기록은 계속.
    for _fn in (check_page_changes, check_silent_zero, check_scrape_breaks):
        try:
            _fn(results)
        except Exception as e:
            print(f"[개편감지] {_fn.__name__} 오류: {e}")

    # 외부 writer 탐지: 지난번 내가 쓴 스탬프가 그대로 남아있어야 정상이다.
    # 다르면 이 잠금을 모르는 다른 프로그램(옛 빌드 등)이 덮어쓰고 있다는 뜻.
    global _LAST_WRITTEN_STAMP
    if _LAST_WRITTEN_STAMP:
        try:
            cur = (ws.acell("D1").value or "").strip()
            if cur and cur != _LAST_WRITTEN_STAMP:
                print(f"[경고] 외부 writer 감지 — 내가 쓴 값이 바뀌었습니다.\n"
                      f"       내가 쓴 값 : {_LAST_WRITTEN_STAMP}\n"
                      f"       현재 값    : {cur}\n"
                      f"       → 다른 PC/옛 빌드가 같은 시트를 쓰고 있습니다.")
        except Exception:
            pass

    _sheet_call(ws.batch_clear, ["A1:F1000"])
    _sheet_call(ws.update, values=summary, range_name="A1",
                value_input_option="USER_ENTERED")
    _LAST_WRITTEN_STAMP = summary[0][3]
    # 상세는 RAW로 기록: 카카오톡 '오전 11:10' 같은 상대시각이 시트에서
    # 시간값(1899-12-30 …)으로 자동변환되지 않고 문자 그대로 남게 한다.
    _sheet_call(ws.update, values=detail, range_name="A" + str(len(summary) + 2),
                value_input_option="RAW")


# ══════════════════════════════════════════════════════════════
# [연동 상태]  각 구글시트 탭의 최종 업데이트 시각 읽기(모니터링용)
# ══════════════════════════════════════════════════════════════
# (표시이름, 시트탭이름, 스탬프가 있는 셀)
#   채널 탭   → A1 에 '… 업데이트 완료' (write_channel_sheet)
#   대시보드 탭 → D1 에 요약 업데이트 시각 (write_dashboard)
SHEET_STATUS_TABS = [
    ("대시보드", DASHBOARD_TAB, "D1"),
    ("강남언니", "강남언니", "A1"),
    ("바비톡", "바비톡", "A1"),
    ("여신티켓", "여신티켓", "A1"),
    ("네이버지도", "네이버지도", "A1"),
    ("온라인상담", "온라인상담", "A1"),
    ("온라인예약", "온라인예약", "A1"),
    ("카카오톡", "카카오톡", "A1"),
    ("퍼플영", "퍼플영", "A1"),
]

# 마지막 업데이트가 이 시간(분)을 넘으면 '지연/중단'으로 간주
FRESH_MIN = 15          # 이내 → 🟢 정상
STALE_MIN = 60          # 이내 → 🟡 지연 / 넘으면 🔴 중단 의심


def _stamp_minutes_ago(stamp: str) -> Optional[int]:
    """'2026-07-10 (금) 14:30:05 …' → 지금으로부터 몇 분 전인지. 못 읽으면 None."""
    m = re.search(r"(\d{4})-(\d{2})-(\d{2}).*?(\d{1,2}):(\d{2})(?::(\d{2}))?",
                  stamp or "")
    if not m:
        return None
    try:
        dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                      int(m.group(4)), int(m.group(5)), int(m.group(6) or 0))
    except ValueError:
        return None
    return max(0, int((datetime.now() - dt).total_seconds() // 60))


def read_sheet_status() -> dict:
    """
    구글시트에 연결해 각 탭의 최종 업데이트 스탬프를 '한 번의 API 호출'로 읽는다.
    반환: {"ok": bool, "error": str, "rows": [(표시이름, 스탬프문자열|""), ...]}
    """
    try:
        import gspread
        gc = gspread.service_account(filename=str(SERVICE_ACCOUNT_FILE))
        sh = gc.open_by_url(GSHEET_URL)
        ranges = [f"'{tab}'!{cell}" for _, tab, cell in SHEET_STATUS_TABS]
        resp = sh.values_batch_get(ranges)
        vrs = resp.get("valueRanges", [])
        rows = []
        for (label, _, _), vr in zip(SHEET_STATUS_TABS, vrs):
            vals = vr.get("values", [])
            stamp = vals[0][0] if (vals and vals[0]) else ""
            rows.append((label, stamp))
        return {"ok": True, "error": "", "rows": rows}
    except Exception as e:
        return {"ok": False, "error": str(e), "rows": []}


def read_dashboard_data() -> dict:
    """
    '대시보드' 탭을 읽어 웹앱(getDashboard)과 동일한 형태로 반환.
      {"ok", "error", "updated",
       "channels": [{"name","count","balance","note"}],
       "items":    [[채널, 이름, 내용, 시각, 연락처], ...]}
    count 는 문자열('실패' 가능). 파싱은 화면단에서 처리.
    """
    try:
        import gspread
        gc = gspread.service_account(filename=str(SERVICE_ACCOUNT_FILE))
        sh = gc.open_by_url(GSHEET_URL)
        v = _dash_ws(sh).get_all_values()               # 1 API 호출
    except Exception as e:
        return {"ok": False, "error": str(e), "updated": "",
                "channels": [], "items": []}

    def cell(row, j):
        return row[j].strip() if len(row) > j else ""

    updated = cell(v[0], 3) if v else ""     # D1

    # 요약: '채널'+'미확인' 헤더 다음 ~ '합계'/빈 행 전까지
    channels, ss = [], -1
    for i, row in enumerate(v):
        if cell(row, 0) == "채널" and cell(row, 1) == "미확인":
            ss = i + 1
            break
    if ss >= 0:
        for row in v[ss:]:
            name = cell(row, 0)
            if not name or name == "합계":
                break
            channels.append({"name": name, "count": cell(row, 1),
                             "balance": cell(row, 2), "note": cell(row, 3)})

    # 상세: '채널'+'이름' 헤더 다음 ~ 빈 행 전까지
    items, ds = [], -1
    for i, row in enumerate(v):
        if cell(row, 0) == "채널" and cell(row, 1) == "이름":
            ds = i + 1
            break
    if ds >= 0:
        for row in v[ds:]:
            if not cell(row, 0):
                break
            items.append([cell(row, j) for j in range(5)])

    return {"ok": True, "error": "", "updated": updated,
            "channels": channels, "items": items}


# ══════════════════════════════════════════════════════════════
# [화면]  Tkinter GUI  (구글시트 '대시보드' 탭을 그대로 표시 = 웹과 동일)
# ══════════════════════════════════════════════════════════════
# 대시보드 상세 컬럼(구글시트 '대시보드' 탭 상세블록과 동일): 채널·이름·내용·시각·연락처
COLS = [
    ("channel", "채널", 100),
    ("name", "이름", 130),
    ("message", "내용", 320),
    ("time", "시각", 150),
    ("contact", "연락처", 130),
]

# 대시보드에 표시할 채널 순서 + 색(웹 Index.html 과 동일)
DASH_CHANNELS = [
    ("강남언니", "#EC4899"),
    ("바비톡", "#8B5CF6"),
    ("여신티켓", "#FF4757"),
    ("네이버지도", "#03C75A"),
    ("온라인상담", "#1E90FF"),
    ("온라인예약", "#FF9500"),
    ("카카오톡", "#E0AC00"),
    (INSTA_NAME, "#C13584"),
    ("퍼플영", "#7E22CE"),
]
DASH_COLOR = dict(DASH_CHANNELS)

# 연동상태 행과 카드 행의 세로줄을 맞추기 위한 공통 여백(둘 다 이 값을 쓴다)
GRID_PAD = 16          # 바깥 좌우 여백
CELL_PAD = 3           # 셀 사이 간격
# 스크랩 대상 채널(= 시트 탭 스탬프가 있는 것). '대시보드'는 채널이 아니라 제외.
STATUS_LABELS = {label for label, _tab, _cell in SHEET_STATUS_TABS} - {"대시보드"}


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("상담 통합 대시보드")
        self.geometry("1200x740")
        self.configure(bg="#F4F5F7")
        self.meta = channel_meta()
        # 화면 데이터 = 구글시트 '대시보드' 탭 (웹앱과 동일 소스)
        self.dash = {"updated": "", "channels": [], "items": []}
        self.card_widgets: Dict[str, Dict[str, tk.Widget]] = {}
        self._loading = False
        self._fail_detail: Dict[str, str] = {}   # 채널명 → 실패 예외 원문(비고 열)
        self.collector_proc = None         # runner.py 백그라운드 프로세스

        self.auto_var = tk.BooleanVar(value=True)   # 기본: 실행하면 바로 수집 시작(끄기 버튼으로 중지)
        self.channel_var = tk.StringVar(value="전체")
        self.search_var = tk.StringVar()

        self._sheet_status_job = None
        self._dash_job = None

        self._build_styles()
        self._build_header()
        self._build_sheet_status()         # 구글시트 연동 상태 패널
        self._build_cards()
        self._build_toolbar()
        self._build_table()
        self._build_statusbar()

        self.protocol("WM_DELETE_WINDOW", self._on_close)  # 종료 시 수집기도 정리
        self.after(300, self.refresh_dashboard)       # 대시보드 시트 읽어 화면 채움
        self.after(600, self.refresh_sheet_status)    # 연동상태(각 시트 시각) 조회
        self.after(1200, self._boot_collector)        # 자동수집이면 수집기 시작
        self.after(2500, self._poll_collector)        # 수집기 상태 표시 루프

    # ── 스타일 ───────────────────────────────────────────────
    def _build_styles(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", font=FONT, rowheight=28,
                        background="white", fieldbackground="white")
        style.configure("Treeview.Heading", font=FONT_BOLD)

    def _build_header(self):
        h = tk.Frame(self, bg="#F4F5F7")
        h.pack(fill="x", padx=16, pady=(14, 6))
        tk.Label(h, text="🏥 상담 통합 대시보드", font=FONT_TITLE,
                 bg="#F4F5F7", fg="#222").pack(side="left")
        tk.Label(h, text=f"v{app_version()}", font=("맑은 고딕", 9),
                 bg="#F4F5F7", fg="#868E96").pack(side="left", padx=(8, 0), pady=(8, 0))
        self.alert = tk.Label(h, text="", font=FONT_BOLD, bg="#F4F5F7", padx=12,
                              cursor="hand2")
        self.alert.pack(side="right")
        self.alert.bind("<Button-1>", lambda e: self._show_fail_detail())

    # ── 구글시트 연동 상태 패널 ──────────────────────────────
    def _build_sheet_status(self):
        panel = tk.Frame(self, bg="white",
                         highlightbackground="#E1E4E8", highlightthickness=1)
        panel.pack(fill="x", padx=GRID_PAD, pady=(4, 2))

        # 상단 줄: 제목 · 연결상태 · 대시보드 갱신시각 · 새로고침
        top = tk.Frame(panel, bg="white")
        top.pack(fill="x", padx=GRID_PAD - 4, pady=(8, 4))
        tk.Label(top, text="🔗 구글시트 연동 상태", font=FONT_BOLD,
                 bg="white", fg="#333").pack(side="left")
        self.conn_lbl = tk.Label(top, text="확인 중…", font=FONT,
                                 bg="white", fg="#868E96")
        self.conn_lbl.pack(side="left", padx=(10, 0))
        # '대시보드' 탭은 채널이 아니라 전체 하트비트 → 아래 격자 대신 여기 표기
        self.dash_stamp_lbl = tk.Label(top, text="", font=("맑은 고딕", 9),
                                       bg="white", fg="#868E96")
        self.dash_stamp_lbl.pack(side="left", padx=(12, 0))
        tk.Button(top, text="🔄 상태 새로고침", font=("맑은 고딕", 9), relief="flat",
                  bg="#E9ECEF", padx=8, pady=1,
                  command=self.refresh_sheet_status).pack(side="right")
        self.sheet_updated_lbl = tk.Label(top, text="", font=("맑은 고딕", 9),
                                          bg="white", fg="#868E96")
        self.sheet_updated_lbl.pack(side="right", padx=(0, 10))

        # 채널별 상태(이름 / 최종 업데이트 / 경과·상태).
        # 열 구성을 DASH_CHANNELS 로 맞춰 아래 카드 행과 세로줄이 정렬되게 한다.
        grid = tk.Frame(panel, bg="white")
        grid.pack(fill="x", padx=GRID_PAD - 4, pady=(0, 10))
        self.sheet_cells: Dict[str, Dict[str, tk.Widget]] = {}
        for i, (label, _color) in enumerate(DASH_CHANNELS):
            cell = tk.Frame(grid, bg="#F8F9FA",
                            highlightbackground="#E9ECEF", highlightthickness=1)
            cell.grid(row=0, column=i, sticky="nsew", padx=CELL_PAD, pady=2)
            grid.columnconfigure(i, weight=1, uniform="ch")
            tk.Label(cell, text=label, font=("맑은 고딕", 9, "bold"),
                     bg="#F8F9FA", fg="#495057").pack(anchor="w", padx=8, pady=(5, 0))
            time_lbl = tk.Label(cell, text="—", font=("맑은 고딕", 9),
                                bg="#F8F9FA", fg="#212529")
            time_lbl.pack(anchor="w", padx=8)
            state_lbl = tk.Label(cell, text="조회 전", font=("맑은 고딕", 9, "bold"),
                                 bg="#F8F9FA", fg="#868E96")
            state_lbl.pack(anchor="w", padx=8, pady=(0, 5))
            if label in STATUS_LABELS:
                self.sheet_cells[label] = {"time": time_lbl, "state": state_lbl}
            else:                       # 인스타: 스크랩 대상 아님(IMPORTRANGE 집계)
                time_lbl.config(text="—")
                state_lbl.config(text="시트 연동", fg="#868E96")

    def refresh_sheet_status(self):
        """백그라운드로 시트 상태를 읽어와 패널 갱신(네트워크 → 스레드)."""
        if self._sheet_status_job:
            self.after_cancel(self._sheet_status_job)
            self._sheet_status_job = None
        self.conn_lbl.config(text="확인 중…", fg="#868E96")
        threading.Thread(target=self._sheet_status_worker, daemon=True).start()

    def _sheet_status_worker(self):
        result = read_sheet_status()
        self.after(0, lambda: self._apply_sheet_status(result))

    def _apply_sheet_status(self, result: dict):
        if not result["ok"]:
            self.conn_lbl.config(text="✕ 연결 오류", fg="#E03131")
            self.sheet_updated_lbl.config(text=result["error"][:60])
            self.dash_stamp_lbl.config(text="", fg="#868E96")
            for w in self.sheet_cells.values():
                w["time"].config(text="—")
                w["state"].config(text="확인 불가", fg="#868E96")
        else:
            self.conn_lbl.config(text="● 연결됨", fg="#2F9E44")
            self.sheet_updated_lbl.config(
                text=f"조회 {datetime.now():%H:%M:%S}")
            stamps = dict(result["rows"])

            # 대시보드(전체 하트비트) — 격자 대신 제목 옆에 표기
            dmins = _stamp_minutes_ago(stamps.get("대시보드", ""))
            if dmins is None:
                self.dash_stamp_lbl.config(text="· 대시보드 기록 없음", fg="#868E96")
            elif dmins <= FRESH_MIN:
                self.dash_stamp_lbl.config(text=f"· 대시보드 🟢 {dmins}분 전", fg="#2F9E44")
            elif dmins <= STALE_MIN:
                self.dash_stamp_lbl.config(text=f"· 대시보드 🟡 {dmins}분 전", fg="#F08C00")
            else:
                dt = f"{dmins//60}시간 전" if dmins >= 120 else f"{dmins}분 전"
                self.dash_stamp_lbl.config(text=f"· 대시보드 🔴 {dt}", fg="#E03131")

            for label, w in self.sheet_cells.items():
                stamp = stamps.get(label, "")
                mins = _stamp_minutes_ago(stamp)
                # 시각 표시: 'MM-DD HH:MM' 로 축약
                mt = re.search(r"(\d{4})-(\d{2}-\d{2}).*?(\d{1,2}:\d{2})", stamp or "")
                w["time"].config(text=f"{mt.group(2)} {mt.group(3)}" if mt else "기록 없음")
                if mins is None:
                    w["state"].config(text="⚪ 미기록", fg="#868E96")
                elif mins <= FRESH_MIN:
                    w["state"].config(text=f"🟢 정상 · {mins}분 전", fg="#2F9E44")
                elif mins <= STALE_MIN:
                    w["state"].config(text=f"🟡 지연 · {mins}분 전", fg="#F08C00")
                else:
                    txt = f"{mins//60}시간 전" if mins >= 120 else f"{mins}분 전"
                    w["state"].config(text=f"🔴 중단? · {txt}", fg="#E03131")
        self._sheet_status_job = self.after(GUI_REFRESH_SEC * 1000, self.refresh_sheet_status)

    def _build_cards(self):
        wrap = tk.Frame(self, bg="#F4F5F7")
        wrap.pack(fill="x", padx=GRID_PAD, pady=4)
        # 위 연동상태 행과 동일한 열 구성·여백 → 세로줄이 정확히 맞음
        for i, (name, color) in enumerate(DASH_CHANNELS):
            card = tk.Frame(wrap, bg="white",
                            highlightbackground="#E1E4E8", highlightthickness=1)
            card.grid(row=0, column=i, sticky="nsew", padx=CELL_PAD, pady=2)
            wrap.columnconfigure(i, weight=1, uniform="ch")
            bar = tk.Frame(card, bg=color, width=6)
            bar.pack(side="left", fill="y")
            inner = tk.Frame(card, bg="white")
            inner.pack(side="left", fill="both", expand=True, padx=8, pady=6)
            tk.Label(inner, text=name, font=FONT_BOLD, bg="white",
                     fg="#333").pack(anchor="w")
            cnt = tk.Label(inner, text="–", font=("맑은 고딕", 18, "bold"),
                           bg="white", fg="#111")
            cnt.pack(anchor="w")
            badge = tk.Label(inner, text="", font=("맑은 고딕", 9, "bold"),
                             bg="white", fg="#E03131")
            badge.pack(anchor="w")
            self.card_widgets[name] = {"count": cnt, "badge": badge, "bar": bar}

    def _build_toolbar(self):
        bar = tk.Frame(self, bg="#F4F5F7")
        bar.pack(fill="x", padx=16, pady=(8, 4))
        tk.Button(bar, text="🔄 새로고침", font=FONT_BOLD, bg="#1E90FF", fg="white",
                  relief="flat", padx=12, pady=4,
                  command=self.refresh_dashboard).pack(side="left")
        tk.Button(bar, text="🔑 채널 로그인", font=FONT, bg="#E9ECEF", relief="flat",
                  padx=10, pady=4, command=self.open_login_dialog).pack(side="left", padx=(6, 0))
        self.collector_btn = tk.Button(bar, text="", font=FONT_BOLD, relief="flat",
                                       padx=12, pady=4, command=self._toggle_collector)
        self.collector_btn.pack(side="left", padx=(16, 0))
        self.collector_state = tk.Label(bar, text="", font=FONT, bg="#F4F5F7")
        self.collector_state.pack(side="left", padx=(6, 0))
        tk.Button(bar, text="📄 로그", font=FONT, bg="#E9ECEF", relief="flat",
                  padx=10, pady=4, command=self._open_log).pack(side="left", padx=(6, 0))
        tk.Button(bar, text="🌐 웹 대시보드", font=FONT, bg="#E7F5FF", fg="#1971C2",
                  relief="flat", padx=10, pady=4,
                  command=self._open_webapp).pack(side="left", padx=(6, 0))

        tk.Label(bar, text="채널", font=FONT, bg="#F4F5F7").pack(side="left", padx=(20, 2))
        ch_values = ["전체"] + [n for n, _ in DASH_CHANNELS]
        ttk.Combobox(bar, textvariable=self.channel_var, width=10, font=FONT,
                     state="readonly", values=ch_values).pack(side="left", padx=4)
        self.channel_var.trace_add("write", lambda *a: self._render())
        ent = tk.Entry(bar, textvariable=self.search_var, font=FONT, width=16)
        ent.pack(side="left", padx=4)
        ent.bind("<Return>", lambda e: self._render())

    def _build_table(self):
        frame = tk.Frame(self, bg="white")
        frame.pack(fill="both", expand=True, padx=16, pady=8)
        self.tree = ttk.Treeview(frame, columns=[c[0] for c in COLS],
                                 show="headings", selectmode="extended")
        for key, label, width in COLS:
            self.tree.heading(key, text=label)
            anchor = "w" if key in ("message", "treatment", "name") else "center"
            self.tree.column(key, width=width, anchor=anchor, stretch=(key == "message"))
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        for name, color in DASH_CHANNELS:
            self.tree.tag_configure(f"ch_{name}", foreground=color)
        self.tree.bind("<Double-1>", self.on_row_double)

    def _build_statusbar(self):
        self.status = tk.Label(self, text="", font=("맑은 고딕", 9),
                               bg="#F4F5F7", fg="#666", anchor="w")
        self.status.pack(fill="x", padx=16, pady=(0, 8))

    # ── 필터(로드된 대시보드 상세에 대해, 클라이언트단) ───────
    def _visible_items(self) -> List[list]:
        items = self.dash.get("items", [])
        cname = self.channel_var.get()
        if cname != "전체":
            items = [r for r in items if r[0] == cname]
        q = self.search_var.get().strip()
        if q:
            items = [r for r in items if any(q in (c or "") for c in r)]
        return items

    # ── 대시보드(구글시트) 읽기 → 화면 갱신 ───────────────────
    def refresh_dashboard(self):
        """'대시보드' 탭을 백그라운드로 읽어와 카드·목록을 채운다(네트워크→스레드)."""
        if self._dash_job:
            self.after_cancel(self._dash_job)
            self._dash_job = None
        if self._loading:
            return
        self._loading = True
        self.status.config(text="대시보드 불러오는 중…")
        threading.Thread(target=self._dashboard_worker, daemon=True).start()

    def _dashboard_worker(self):
        data = read_dashboard_data()
        self.after(0, lambda: self._apply_dashboard(data))

    def _apply_dashboard(self, data: dict):
        self._loading = False
        if data["ok"]:
            self.dash = data
        else:
            self.status.config(text=f"대시보드 읽기 오류: {data['error'][:60]}")
        self._render()
        self._dash_job = self.after(GUI_REFRESH_SEC * 1000, self.refresh_dashboard)

    def on_row_double(self, _event):
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0], "values")   # (채널,이름,내용,시각,연락처)
        if vals:
            self._show_detail(vals)

    def _show_detail(self, vals):
        channel, name, message, tm, contact = (list(vals) + [""] * 5)[:5]
        win = tk.Toplevel(self)
        win.title("상담 상세")
        win.geometry("440x320")
        win.configure(bg="white")
        tk.Label(win, text=channel, font=FONT_TITLE, bg="white",
                 fg=DASH_COLOR.get(channel, "#333")).pack(anchor="w", padx=16, pady=(14, 4))
        for k, v in [("이름", name), ("연락처", contact), ("시각", tm)]:
            line = tk.Frame(win, bg="white")
            line.pack(fill="x", padx=16, pady=2)
            tk.Label(line, text=k, width=8, anchor="w", font=FONT_BOLD,
                     bg="white", fg="#666").pack(side="left")
            tk.Label(line, text=v, anchor="w", font=FONT, bg="white").pack(side="left")
        tk.Label(win, text="내용", font=FONT_BOLD, bg="white",
                 fg="#666").pack(anchor="w", padx=16, pady=(10, 2))
        txt = tk.Text(win, height=5, font=FONT, wrap="word")
        txt.insert("1.0", message)
        txt.config(state="disabled")
        txt.pack(fill="both", expand=True, padx=16, pady=(0, 14))

    def open_login_dialog(self):
        win = tk.Toplevel(self)
        win.title("채널 로그인")
        win.geometry("340x300")
        win.configure(bg="white")
        tk.Label(win, text="채널별 1회 로그인", font=FONT_TITLE,
                 bg="white").pack(anchor="w", padx=16, pady=(14, 2))
        tk.Label(win, text="버튼을 누르면 브라우저가 열립니다.\n로그인 후 그 창을 닫으세요.",
                 font=FONT, bg="white", fg="#666", justify="left").pack(anchor="w", padx=16)
        for ch in build_enabled_channels():
            row = tk.Frame(win, bg="white")
            row.pack(fill="x", padx=16, pady=3)
            tk.Label(row, text=ch.name, width=12, anchor="w", font=FONT,
                     bg="white").pack(side="left")
            tk.Button(row, text="로그인", font=FONT, relief="flat", bg="#E9ECEF",
                      command=lambda c=ch: self._do_login(c)).pack(side="right")

    def _do_login(self, ch: BaseChannel):
        if DEMO_MODE:
            messagebox.showinfo("안내", "DEMO_MODE 입니다. 실제 로그인은 DEMO_MODE=False 에서.")
            return
        if not ch.LOGIN_URL:
            messagebox.showwarning("안내", f"{ch.name} 의 LOGIN_URL 이 비어있습니다(코드에 입력 필요).")
            return
        try:
            driver = make_driver(ch.key, headless=False)
            driver.get(ch.LOGIN_URL)
            messagebox.showinfo("로그인", f"{ch.name} 로그인 후 [확인]을 누르세요.")
            driver.quit()
        except Exception as e:
            messagebox.showerror("오류", f"{ch.name} 로그인 창 오류:\n{e}")

    # ── 화면 렌더(로드된 self.dash 로) ────────────────────────
    def _render(self):
        # 카드: 채널별 미확인 건수(+잔액 비고)
        counts = {c["name"]: c for c in self.dash.get("channels", [])}
        total = 0
        failed = []                               # 이번 사이클 수집 실패한 채널명
        for name, w in self.card_widgets.items():
            c = counts.get(name)
            raw = str((c or {}).get("count", "")).strip()
            # 숫자가 아니면 그 문자열이 곧 실패 사유('로그인 실패' 등)
            if raw and not raw.isdigit():
                w["count"].config(text="!", fg="#F08C00")
                w["badge"].config(text=f"⚠ {raw}", fg="#F08C00")
                failed.append(f"{name}({raw})")
                self._fail_detail[name] = (c or {}).get("note", "")
                continue
            self._fail_detail.pop(name, None)
            n = int(raw) if str(raw).isdigit() else 0
            total += n
            w["count"].config(text=str(n), fg="#111")
            w["badge"].config(text=f"🔴 미확인 {n}" if n else "", fg="#E03131")

        # 상단 미확인 합계 — 실패 채널은 0으로 묻히므로 반드시 함께 표기
        fail_txt = f"  ⚠ 수집실패 {len(failed)}건({', '.join(failed)})" if failed else ""
        if total:
            self.alert.config(text=f"🔴 미확인 상담 {total}건{fail_txt}", fg="#E03131")
        elif failed:
            self.alert.config(text=f"⚠ 미확인 0건 ·{fail_txt.strip()}", fg="#F08C00")
        else:
            self.alert.config(text="✅ 미확인 없음", fg="#2F9E44")

        # 상세 목록
        items = self._visible_items()
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(items):
            channel = r[0] if r else ""
            self.tree.insert("", "end", iid=str(i), tags=[f"ch_{channel}"],
                             values=(r[0], r[1], r[2], r[3], r[4]))

        updated = self.dash.get("updated", "")
        self.status.config(
            text=f"대시보드 {len(items)}건 · 시트 업데이트: {updated} · "
                 f"화면 새로고침 {datetime.now():%H:%M:%S}")

    # ── 수집기(runner.py) 백그라운드 실행 제어 ──────────
    def _collector_running(self) -> bool:
        p = self.collector_proc
        return bool(p and p.poll() is None)

    def _boot_collector(self):
        """시작 시 자동수집이 켜져 있으면 수집기 실행."""
        if self.auto_var.get():
            self._start_collector()
        else:
            self._update_collector_label()

    def _toggle_collector(self):
        if self._collector_running():
            self.auto_var.set(False)
            self._stop_collector()
        else:
            self.auto_var.set(True)
            self._start_collector()

    def _resolve_lock_holder(self) -> bool:
        """수집기 잠금(포트 9765)을 쥔 프로세스를 이름·PID 로 알려주고,
        사용자가 원하면 그 자리에서 종료한다.
        반환 True = 잠금이 풀렸으니 수집기를 시작해도 된다."""
        holder = collector_lock_holder()
        if holder is None:
            # 포트는 잡혔는데 주인을 못 찾음(netstat 실패·권한 등) → 안내만.
            # 소스 실행이면 app_exe_name()이 이미 python.exe 라 중복을 지운다.
            names = " · ".join(dict.fromkeys([app_exe_name(), "python.exe"]))
            messagebox.showwarning(
                "수집기 중복 실행",
                "이미 다른 수집기가 실행 중입니다.\n\n"
                "다른 대시보드 창이나 예전 버전 exe 가 떠 있는지 확인하세요.\n"
                f"(작업 관리자 › 세부 정보에서 {names} 확인)")
            return False

        pid, name = holder
        if not messagebox.askyesno(
                "수집기 중복 실행",
                "이미 다른 수집기가 실행 중입니다.\n\n"
                f"        {name}   (PID {pid})\n\n"
                "이 수집기를 종료하고 계속할까요?\n\n"
                "· 로그인된 상주 크롬은 종료되지 않습니다.\n"
                "· 저 수집기를 띄운 예전 대시보드 창이 남아 있다면\n"
                "  그 창은 따로 닫아 주세요.", icon="warning"):
            return False

        if not kill_pid(pid):
            messagebox.showerror(
                "종료 실패",
                f"{name} (PID {pid}) 를 종료하지 못했습니다.\n\n"
                "작업 관리자 › 세부 정보에서 직접 종료한 뒤 다시 시도하세요.")
            return False

        # 강제 종료된 수집기는 finally 를 못 돌아 시트 잠금이 남는다 → 대신 반납.
        # (안 하면 다른 PC 가 하트비트 만료까지 기다린다) 네트워크 호출이라 별도 스레드.
        threading.Thread(target=release_sheet_lock, daemon=True).start()
        self.status.config(text=f"이전 수집기 종료됨 · {name} (PID {pid})")
        return True

    def _start_collector(self):
        if self._collector_running():
            return
        # 이 GUI 가 띄운 게 아닌 수집기(옛 exe·다른 창)가 이미 돌고 있으면 막는다.
        # 두 수집기가 같은 브라우저/시트를 다투면 정상 결과가 '실패'로 덮어써진다.
        if collector_lock_held() and not self._resolve_lock_holder():
            self.auto_var.set(False)
            self._update_collector_label()
            return
        # 다른 PC가 잠금을 쥔 경우 — 수집기가 조용히 죽는 대신 여기서 이유를 알린다
        blocker = sheet_lock_blocker()
        if blocker:
            self.auto_var.set(False)
            self._update_collector_label()
            messagebox.showwarning(
                "다른 PC에서 실행 중",
                f"다른 PC의 수집기가 구글시트 잠금을 쥐고 있습니다.\n\n{blocker}\n\n"
                "그쪽을 종료하거나, 하트비트가 끊길 때까지"
                f" 최대 {SHEET_LOCK_STALE_SEC // 60}분 기다리세요.")
            return
        # 두 모드 모두 --collector 진입점으로 통일 → collector.log 에 기록됨
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--collector"]      # exe 자기 자신을 수집기로
        else:
            cmd = [sys.executable, str(BASE_DIR / "total.py"), "--collector"]
        try:
            # CREATE_NO_WINDOW(0x08000000): 별도 콘솔창 안 뜨게
            self.collector_proc = subprocess.Popen(
                cmd, cwd=str(BASE_DIR), creationflags=0x08000000)
            self.status.config(text=f"수집기 시작 · 2분마다 순회 · {datetime.now():%H:%M:%S}")
        except Exception as e:
            self.collector_proc = None
            self.auto_var.set(False)
            messagebox.showerror("수집기 오류", f"수집기 실행 실패:\n{e}")
        self._update_collector_label()

    def _stop_collector(self):
        p = self.collector_proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass
        self.collector_proc = None
        # terminate() 는 자식의 finally 를 건너뛰므로 GUI 가 대신 잠금을 반납한다
        # (안 하면 다른 PC 가 하트비트 만료까지 최대 7분을 기다린다)
        threading.Thread(target=release_sheet_lock, daemon=True).start()
        self._update_collector_label()

    def _show_fail_detail(self):
        """상단 경고 클릭 → 채널별 실패 사유 원문(시트 '비고' 열)을 보여준다."""
        if not self._fail_detail:
            messagebox.showinfo("수집 실패 없음", "현재 실패한 채널이 없습니다.")
            return
        body = "\n\n".join(f"● {name}\n{detail or '(원문 없음)'}"
                           for name, detail in self._fail_detail.items())
        messagebox.showwarning(
            "수집 실패 사유",
            f"{body}\n\n자세한 내용은 '📄 로그' 버튼의 collector.log 를 확인하세요.")

    def _open_log(self):
        """수집기 로그를 기본 텍스트 편집기로 연다(실패 원인 확인용)."""
        path = BASE_DIR / "collector.log"
        if not path.exists():
            messagebox.showinfo("로그 없음",
                                "아직 로그가 없습니다.\n수집기를 한 번 켜면 생성됩니다.\n\n"
                                f"경로: {path}")
            return
        try:
            os.startfile(str(path))
        except Exception as e:
            messagebox.showerror("로그 열기 실패", f"{path}\n\n{e}")

    def _open_webapp(self):
        """웹 대시보드(Apps Script 웹앱)를 기본 브라우저로 연다."""
        import webbrowser
        try:
            webbrowser.open(WEBAPP_URL)
        except Exception as e:
            messagebox.showerror("웹 대시보드 열기 실패", f"{WEBAPP_URL}\n\n{e}")

    def _poll_collector(self):
        """수집기 생존 여부를 3초마다 확인해 라벨/체크박스에 반영."""
        # 자동수집 켜짐인데 프로세스가 죽었으면(크래시) 체크 해제
        if self.auto_var.get() and not self._collector_running():
            self.auto_var.set(False)
            self.collector_proc = None
        self._update_collector_label()
        self.after(3000, self._poll_collector)

    def _update_collector_label(self):
        if self._collector_running():
            self.collector_btn.config(text="⏸ 수집기 끄기", bg="#FFE3E3", fg="#C92A2A")
            self.collector_state.config(text="● 실행 중 · 2분 순회", fg="#2F9E44")
        else:
            self.collector_btn.config(text="▶ 수집기 켜기", bg="#D3F9D8", fg="#2B8A3E")
            self.collector_state.config(text="■ 중지됨", fg="#868E96")

    def _on_close(self):
        self._stop_collector()
        self.destroy()


def _pid_alive(pid: int) -> bool:
    """윈도우에서 해당 PID 가 살아있는지."""
    import ctypes
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    k = ctypes.windll.kernel32
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        return bool(ok) and code.value == STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def _watch_parent(interval: float = 5.0) -> None:
    """부모(GUI)가 사라지면 수집기도 즉시 종료한다.
    GUI 를 작업관리자로 강제 종료해도 수집기가 고아로 남아 시트 잠금을 계속
    쥐고 있던 문제를 막는다(콘솔이 없어 눈에도 안 띈다)."""
    try:
        ppid = os.getppid()
    except Exception:
        return
    if not ppid or not _pid_alive(ppid):
        return                              # 단독 실행(부모 없음) → 감시 안 함

    def loop():
        while True:
            time.sleep(interval)
            if not _pid_alive(ppid):
                print(f"[종료] GUI(PID {ppid})가 종료되어 수집기도 함께 종료합니다.")
                sys.stdout.flush()
                release_sheet_lock()        # 다른 PC 가 7분 기다리지 않도록 반납
                os._exit(0)

    threading.Thread(target=loop, daemon=True).start()


def _run_collector() -> None:
    """수집기 루프. 콘솔이 없어도(--noconsole/CREATE_NO_WINDOW) 원인을 남기도록
    stdout/stderr 을 exe 옆 collector.log 로 돌린다."""
    # 파일명 주의 — 예전엔 run_dashboard.py 였다. 깃허브 raw 가 그 경로
    # (main/app/run_dashboard.py)에 HTTP 400 을 물고 놓아주지 않아 런처가
    # 업데이트를 통째로 취소했다(각 PC 가 v1.0.23 에 묶임). 경로를 새로
    # 만들어 캐시를 피하려고 runner.py 로 바꿨다. 되돌리지 말 것.
    import runner

    log_path = BASE_DIR / "collector.log"
    try:
        if log_path.exists() and log_path.stat().st_size > 5_000_000:   # 5MB 넘으면 1회 롤오버
            log_path.replace(log_path.with_suffix(".log.1"))
        f = open(log_path, "a", encoding="utf-8", buffering=1)
    except Exception:
        f = None

    if f is None:                       # 로그조차 못 열면 그냥 실행
        runner.main()
        return

    sys.stdout = sys.stderr = f
    print(f"\n===== 수집기 시작 {_now_stamp()} =====")
    _watch_parent()                 # GUI 가 죽으면 수집기도 함께 종료

    # 중복 실행 차단 — 두 수집기가 같은 브라우저/시트를 두고 다투면
    # 한쪽이 성공한 결과를 다른 쪽이 '실패'로 덮어쓴다.
    lock = acquire_collector_lock()
    if lock is None:
        holder = collector_lock_holder()
        who = f" — {holder[1]} (PID {holder[0]})" if holder else ""
        print(f"[중단] 이미 다른 수집기가 실행 중입니다"
              f"(포트 {COLLECTOR_LOCK_PORT} 점유){who}. 이 프로세스는 종료합니다.")
        f.flush()
        return

    try:
        runner.main()
    except BaseException:
        import traceback
        traceback.print_exc()           # 크래시 원인도 로그에 남김
        raise
    finally:
        print(f"===== 수집기 종료 {_now_stamp()} =====")
        f.flush()
        try:
            lock.close()        # 다음 실행이 바로 잠금을 잡을 수 있게
        except Exception:
            pass


if __name__ == "__main__":
    # exe 한 개가 두 역할: 인자 없으면 GUI, --collector 면 수집기 루프
    if "--collector" in sys.argv[1:]:
        _run_collector()
    else:
        App().mainloop()
