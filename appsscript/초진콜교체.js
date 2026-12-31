/**
 * 매달 1일 오전 7시: TODAY 문서 '초진콜' 시트 A1 수식의 IMPORTRANGE 를 그 달 전화내역으로 바꾼다.
 *   드라이브: CALLSWAP_ROOT / '2027' 폴더 / 'CS 전화내역 - 27년 1월' 파일 / '1월 전화내역' 탭
 *   바꾸는 것은 문서 ID 와 탭 이름뿐이다. 범위(A2:S5000)와 QUERY 조건은 A1 에 적힌 그대로 둔다.
 * 파일·탭을 못 찾으면 수식을 건드리지 않고 텔레그램·메일로 알린다(notifyAll_ 은 Code.js).
 * TODAY_ID / TODAY_TZ 는 Code.js 에 있다.
 *
 * ★ 최초 1회: SETUP_초진콜교체 실행(트리거 설치 + 다음 달 파일 점검, 수식은 안 바꿈)
 *   수동으로 이번 달로 바꾸기: swapChojinCall 실행
 */
const CALLSWAP_ROOT = "YOUR_GOOGLE_ID";   // 연도 폴더들이 든 드라이브 폴더
const CALLSWAP_TAB  = "초진콜";
const CALLSWAP_CELL = "A1";
const CALLSWAP_HOUR = 7;
// IMPORTRANGE("문서ID 또는 주소","탭!범위") → 1: 앞부분, 2: 문서, 3: 사이, 4: 탭, 5: !범위
const CALLSWAP_RE = /(IMPORTRANGE\s*\(\s*")([^"]+)("\s*[,;]\s*")([^"!]+)(![^"]+")/i;

/** 트리거가 부르는 함수: 이번 달로 교체 */
function swapChojinCall() {
  const now = new Date();
  const y = +Utilities.formatDate(now, TODAY_TZ, "yyyy"), m = +Utilities.formatDate(now, TODAY_TZ, "M");
  const label = y + "년 " + m + "월";
  try {
    const src = callSwapRetry_(function () { return findCallSheet_(y, m); });
    const cell = callSwapCell_();
    const before = cell.getFormula();
    const after = callSwapFormula_(before, src.id, src.tab);
    if (after === before) { Logger.log("이미 " + label + " 수식입니다: " + src.name); }
    else {
      Logger.log("이전 수식: " + before);
      allowImport_(src.id);
      cell.setFormula(after);
      Logger.log("새 수식: " + after);
    }
    const bad = callSwapCheck_(cell);
    if (bad) {
      throw new Error("수식은 " + label + "로 바꿨지만 값이 안 나옵니다(" + bad + "). " +
                      "'초진콜' 시트 A1 을 눌러 '액세스 허용' 단추가 보이면 눌러 주세요.");
    }
    if (after !== before) notifyAll_("✅ [CS대시보드] 초진콜 시트 " + label + "로 교체", src.name + " / " + src.tab);
  } catch (e) {
    notifyAll_("🔴 [CS대시보드] 초진콜 시트 " + label + " 교체 확인 필요", String((e && e.message) || e));
    throw e;
  }
}

function callSwapCell_() {
  const sh = SpreadsheetApp.openById(TODAY_ID).getSheetByName(CALLSWAP_TAB);
  if (!sh) throw new Error("'" + CALLSWAP_TAB + "' 시트를 찾을 수 없습니다");
  return sh.getRange(CALLSWAP_CELL);
}

/** 수식에서 문서 ID 와 탭 이름만 바꾼다 */
function callSwapFormula_(formula, id, tab) {
  if (!CALLSWAP_RE.test(formula || "")) throw new Error("A1 에서 IMPORTRANGE 수식을 찾지 못해 그대로 두었습니다: " + formula);
  return formula.replace(CALLSWAP_RE, function (_, a, oldId, b, oldTab, range) {
    const q = /^'.*'$/.test(oldTab) ? "'" : "";
    return a + id + b + q + tab + q + range;
  });
}

/** 이름이 '2027'(또는 '2027년')인 연도 폴더. 없으면 null. 통계(초진분석.js)도 같이 쓴다 */
function findYearFolder_(y) {
  const re = new RegExp("^\\s*" + y + "\\s*년?\\s*$");
  const it = DriveApp.getFolderById(CALLSWAP_ROOT).getFolders();
  while (it.hasNext()) {
    const f = it.next();
    if (re.test(f.getName())) return f;
  }
  return null;
}

/** 그 달 파일과 탭 → { id, name, tab }. 하나로 정해지지 않으면 오류 */
function findCallSheet_(y, m) {
  const folder = findYearFolder_(y);
  if (!folder) throw new Error("드라이브에 '" + y + "' 폴더가 없습니다");

  const hits = [], it = folder.getFiles();
  while (it.hasNext()) {
    const f = it.next();
    if (f.getMimeType() === MimeType.GOOGLE_SHEETS && callSwapNameOk_(f.getName(), y, m)) hits.push(f);
  }
  if (!hits.length) throw new Error("'" + y + "' 폴더에 " + m + "월 전화내역 파일이 없습니다");
  if (hits.length > 1) {
    throw new Error("'" + y + "' 폴더에 " + m + "월 파일이 여러 개라 바꾸지 않았습니다: " +
                    hits.map(function (f) { return f.getName(); }).join(", "));
  }
  const tabRe = new RegExp("^\\s*" + m + "\\s*월\\s*전화\\s*내역\\s*$");
  const tabs = SpreadsheetApp.openById(hits[0].getId()).getSheets()
    .map(function (s) { return s.getName(); }).filter(function (n) { return tabRe.test(n); });
  if (tabs.length !== 1) throw new Error("'" + hits[0].getName() + "' 에 '" + m + "월 전화내역' 탭이 " + tabs.length + "개입니다");
  return { id: hits[0].getId(), name: hits[0].getName(), tab: tabs[0] };
}

/** 'CS 전화내역 - 27년 1월', 'CS 전화내역 -27년 2월', 'CS 전화내역 - 9월' 모두 허용. 연도가 적혀 있으면 맞아야 한다 */
function callSwapNameOk_(name, y, m) {
  if (!/전화\s*내역/.test(name)) return false;
  if (!new RegExp("(^|[^0-9])0?" + m + "\\s*월").test(name)) return false;
  const yy = name.match(/(\d{2,4})\s*년/);
  return !yy || +yy[1] % 100 === y % 100;
}

/**
 * 새 문서를 IMPORTRANGE 로 처음 부르면 '액세스 허용' 을 눌러야 한다 → 그 단추와 같은 요청을 미리 보낸다.
 * 구글이 공식 문서로 약속한 주소가 아니라 막힐 수 있다. 그때는 callSwapCheck_ 가 잡아 알린다.
 */
function allowImport_(donorId) {
  try {
    const res = UrlFetchApp.fetch("https://docs.google.com/spreadsheets/d/" + TODAY_ID +
      "/externaldata/addimportrangepermissions?donorDocId=" + donorId, {
        method: "post", muteHttpExceptions: true,
        headers: { Authorization: "Bearer " + ScriptApp.getOAuthToken() }
      });
    const code = res.getResponseCode();
    Logger.log("액세스 허용 요청: " + code);
    return code === 200;
  } catch (e) { Logger.log("액세스 허용 요청 실패: " + e); return false; }
}

/** A1 값이 나올 때까지 최대 1분 기다린다. 정상이면 "", 아니면 보이는 값 */
function callSwapCheck_(cell) {
  let v = "";
  for (let i = 0; i < 12; i++) {
    SpreadsheetApp.flush();
    v = String(cell.getDisplayValue()).trim();
    if (v && v.charAt(0) !== "#" && !/^loading|^로드 중/i.test(v)) return "";
    Utilities.sleep(5000);
  }
  return v || "빈 칸";
}

/** 구글 일시 오류 대비: 20초 간격으로 3번까지 */
function callSwapRetry_(fn) {
  for (let i = 1; ; i++) {
    try { return fn(); } catch (e) { if (i >= 3) throw e; Utilities.sleep(20000); }
  }
}

/** ★ 최초 1회 실행: 매달 1일 오전 7시 트리거 설치 + 다음 달 파일 점검(수식은 안 바꿈) */
function SETUP_초진콜교체() {
  STOP_초진콜교체();
  ScriptApp.newTrigger("swapChojinCall").timeBased()
    .onMonthDay(1).atHour(CALLSWAP_HOUR).nearMinute(0).inTimezone(TODAY_TZ).create();
  Logger.log("트리거 설치 완료(매달 1일 " + CALLSWAP_HOUR + "시).");
  const now = new Date();
  let y = +Utilities.formatDate(now, TODAY_TZ, "yyyy"), m = +Utilities.formatDate(now, TODAY_TZ, "M") + 1;
  if (m > 12) { m = 1; y++; }
  const src = findCallSheet_(y, m);
  Logger.log("다음 달 파일: " + src.name + " / " + src.tab);
  Logger.log("다음 달 수식(미리보기): " + callSwapFormula_(callSwapCell_().getFormula(), src.id, src.tab));
  Logger.log(allowImport_(src.id) ? "액세스 허용 요청 성공" : "⚠ 액세스 허용 요청 실패 — 1일에 A1 의 '액세스 허용' 을 직접 눌러야 할 수 있습니다");
}

/** 자동 교체 끄기 */
function STOP_초진콜교체() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === "swapChojinCall") ScriptApp.deleteTrigger(t);
  });
}

/** 시험용: 교체 알림이 가는 텔레그램 방에 테스트 알림 1건을 보내고 방 이름을 실행 로그에 찍는다(메일은 안 보냄) */
function TEST_초진콜알림() {
  const p = PropertiesService.getScriptProperties();
  const token = (p.getProperty("TELEGRAM_TOKEN") || "").trim(), chat = (p.getProperty("TELEGRAM_CHAT_ID") || "").trim();
  if (!token || !chat) { Logger.log("스크립트 속성 TELEGRAM_TOKEN / TELEGRAM_CHAT_ID 가 없습니다"); return; }
  const call = function (method, payload) {
    const res = UrlFetchApp.fetch("https://api.telegram.org/bot" + token + "/" + method,
      { method: "post", muteHttpExceptions: true, payload: payload });
    return JSON.parse(res.getContentText());
  };
  const room = call("getChat", { chat_id: chat });
  Logger.log("채팅방: " + (room.ok ? room.result.title || room.result.first_name : room.description));
  const sent = call("sendMessage", { chat_id: chat,
    text: "🔔 [CS대시보드] 테스트 알림\n\n초진콜 시트 자동 교체 알림이 이 방으로 옵니다.\n매달 1일 오전 7시쯤 교체 결과를 알려 드립니다." });
  Logger.log(sent.ok ? "테스트 알림 전송 성공" : "전송 실패: " + sent.description);
}
