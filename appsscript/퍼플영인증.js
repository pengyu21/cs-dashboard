/**
 * 퍼플영 파트너 로그인 인증번호 — Gmail 에서 읽어 돌려주기
 *
 * 퍼플영 인증번호는 '카카오톡 수신 불가' 를 누르면 메일로 온다:
 *   보낸이: alert@example.com
 *   제목:   [퍼플영] 관리자 로그인을 위한 인증번호입니다.
 *   본문:   …인증번호 : 010239…
 *
 * 수집기가 인증번호 화면에서 몇 초마다 이 주소를 부른다:
 *     <웹앱주소>?relay=purplemail&key=<KAKAO_RELAY_KEY>&since=<유닉스초>
 * since 이후 받은 퍼플영 메일 중 가장 최근 것의 번호를 돌려준다.
 *   "OK 010239" / "WAIT"(아직 없음) / "ERR …"
 *
 * ※ 웹앱은 '나로 실행'(배포한 계정 alert@example.com) 이라 그 계정 메일함만 읽는다.
 *   퍼플영 메일은 alert@example.com(공유 메일)로 오고, byuls.com 계정에도 함께 들어온다.
 * ※ GmailApp 을 처음 쓰면 편집기에서 TEST_퍼플영메일() 을 한 번 실행해 권한을 승인해야 한다.
 */
// alert@example.com(공유 메일·구글 그룹)을 거쳐 오면 보낸사람 표시가 바뀔 수 있어
// 보낸사람 대신 제목으로 찾는다. 제목: '[퍼플영] 관리자 로그인을 위한 인증번호입니다.'
const PURPLE_MAIL_QUERY = 'subject:"관리자 로그인을 위한 인증번호" 퍼플영 newer_than:1d';

function purpleMailCode_(p) {
  const out = function (s) { return ContentService.createTextOutput(s); };
  if (String(p.key || "") !== KAKAO_RELAY_KEY) return out("ERR key");
  const since = Number(p.since || 0) * 1000;       // 유닉스 초 → ms
  let best = null;                                  // {t, code}
  GmailApp.search(PURPLE_MAIL_QUERY, 0, 5).forEach(function (th) {
    th.getMessages().forEach(function (m) {
      const t = m.getDate().getTime();
      if (t < since || (best && t <= best.t)) return;
      const mm = m.getPlainBody().match(/인증\s*번호\s*[:：]?\s*(\d{4,8})(?!\d)/);
      if (mm) best = { t: t, code: mm[1] };
    });
  });
  return out(best ? "OK " + best.code : "WAIT");
}

/** ★ 점검·권한승인용 — 편집기에서 실행. 최근 하루 안의 퍼플영 메일 번호가 로그에 찍힌다. */
function TEST_퍼플영메일() {
  Logger.log(purpleMailCode_({ key: KAKAO_RELAY_KEY, since: 0 }).getContent());
}
