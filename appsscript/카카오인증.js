/**
 * 카카오 관리자 추가인증 — 휴대폰 알림 자동 전달(중계)
 *
 * 만든 사람 안드로이드 폰의 자동화 앱(매크로드로이드)이 카카오톡 인증번호 알림을
 * 받으면 이 웹앱 주소로 알림 글자를 보낸다:
 *     <웹앱주소>?relay=kakao&key=<KAKAO_RELAY_KEY>&text=<알림 글자>
 * 여기서 번호만 뽑아 시트 '카카오인증' 탭 A1(번호) B1(받은 시각, 유닉스 초) C1(원문)에
 * 적어두면, 수집기(total.py telegram/relay 대기)가 읽어 브라우저에 입력하고 A1 을 비운다.
 *
 * ※ 키는 아무나 가짜 번호를 넣지 못하게 하는 장치다. 바꾸면 폰 매크로 주소도 같이 바꾼다.
 *   (publish_appsscript.py 가 공개 저장소에 올릴 때 이 값은 가려진다)
 */
const KAKAO_RELAY_KEY = "YOUR_GOOGLE_ID";
const KAKAO_RELAY_TAB = "카카오인증";

function kakaoRelay_(p) {
  const out = function (s) { return ContentService.createTextOutput(s); };
  if (String(p.key || "") !== KAKAO_RELAY_KEY) return out("ERR key");
  const text = String(p.text || p.code || "");
  // '인증번호 [123456]' 처럼 '인증번호' 뒤에 오는 숫자를 우선, 없으면 4~8자리 숫자 하나
  const m = text.match(/인증\s*번호[^0-9]{0,20}(\d{4,8})(?!\d)/) ||
            text.match(/(?:^|\D)(\d{4,8})(?!\d)/);
  if (!m) return out("ERR no code");
  const ss = SpreadsheetApp.openByUrl(SHEET_URL);
  const sh = ss.getSheetByName(KAKAO_RELAY_TAB) || ss.insertSheet(KAKAO_RELAY_TAB);
  sh.getRange("A1").setNumberFormat("@");          // 0 으로 시작하는 번호 보존
  sh.getRange("A1:C1").setValues([[m[1], Math.floor(Date.now() / 1000), text.slice(0, 200)]]);
  return out("OK " + m[1]);
}

/** ★ 점검용 — 편집기에서 실행하면 시트 '카카오인증' 탭에 123456 이 적힌다. */
function TEST_카카오중계() {
  Logger.log(kakaoRelay_({ key: KAKAO_RELAY_KEY,
                           text: "[카카오비즈니스] 인증번호 [123456]를 입력해 주세요." })
             .getContent());
}
