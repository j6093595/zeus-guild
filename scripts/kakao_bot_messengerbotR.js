/**
 * 제우스: 오만의 신 — 테온 길드 카카오톡 자동 알림 봇 (LDPlayer + 메신저봇R 전용)
 *
 * [동작 요약]
 * 1) 테온 공지방 : 오늘의 테온/공통 콘텐츠 시작 [1시간 전] + [10분 전] 자동 안내
 *    - GitHub의 공식 일정(schedule.json)을 30분마다 자동 동기화
 *    - 아카디아 제전 휴식 주 자동 제외 / 점령전·제전 2회·길드레이드·레이드 분배 순서 자동 반영
 * 2) 테온 소통방 : 필드 보스 출현 [3분 전] 자동 안내 ("{보스명} 3분전 입니다.")
 *    - Firestore 실시간 보스 시간표를 1분마다 자동 동기화 (동시 젠 1분 이내 묶음 전송)
 * 3) 명령어 (테온 소통방 전용) : !봇상태 / !일정 / !보스 / !일정갱신
 *
 * [중요 체크사항]
 * - 반드시 본계정이 아닌 [부계정]으로 LDPlayer + 카카오톡에 로그인해 사용하세요.
 * - 메신저봇R [알림 접근 권한] + [배터리 최적화 제외] + Wear OS 앱 설치를 권장합니다.
 * - LDPlayer/카톡 재시작 후에는 [테온 공지방] / [테온 소통방]에 메시지가 최소 1번 올라와야
 *   선톡(알림 답장 세션)이 잡힙니다. (!봇상태 로 세션 연결 여부를 바로 확인할 수 있습니다.)
 * - 메신저봇R(Rhino JS 엔진) 호환을 위해 순수 ES5 문법만 사용했습니다.
 */

var CONFIG = {
  // 카카오톡 방 이름 (정확히 일치해야 합니다)
  ROOM_NOTICE: '테온 공지방',
  ROOM_CHAT: '테온 소통방',

  // 데이터 원본 URL (공개 URL, API 키 불필요)
  SCHEDULE_URLS: [
    'https://raw.githubusercontent.com/j6093595/zeus-guild/main/schedule.json',
    'https://j6093595.github.io/zeus-guild/schedule.json'
  ],
  FIRESTORE_BOSS_URL:
    'https://firestore.googleapis.com/v1/projects/zeus-guild-cdd85/databases/(default)/documents/zeus_guild/community_state',
  DASHBOARD_URL: 'https://j6093595.github.io/zeus-guild/',

  // 알림 시점 (분)
  CONTENT_LEADS_MIN: [60, 10], // 공지방: 1시간 전, 10분 전
  BOSS_LEAD_MIN: 3,            // 소통방: 보스 3분 전

  // 주기 설정 (ms)
  TICK_INTERVAL_MS: 15 * 1000,         // 알림 시각 체크: 15초마다
  SCHEDULE_SYNC_MS: 30 * 60 * 1000,    // 공식 일정 재조회: 30분마다
  BOSS_SYNC_MS: 60 * 1000,             // 보스 시간표 재조회: 1분마다

  // 허용 오차 (에뮬레이터 일시 지연 대응)
  CONTENT_EARLY_SEC: 20,
  CONTENT_LATE_SEC: 180,
  BOSS_EARLY_SEC: 15,
  BOSS_MIN_REMAIN_SEC: 30,

  // 상태 저장 파일 (메신저봇R 내부 저장소)
  DB_SENT_KEY: 'zeus_kakao_sent_keys_v1.json',
  DB_SCHEDULE_KEY: 'zeus_kakao_schedule_cache_v1.json',

  // 테온 소통방 명령어 사용 여부
  ENABLE_COMMANDS: true,
  COMMAND_ROOMS: ['테온 소통방']
};

// 정기 주간 일정 (테온 + 공통만 수록 — 엘피스 전용 일정 제외)
// Python weekday 기준이 아닌 JS getUTCDay() 기준: 일=0, 월=1, 화=2, 수=3, 목=4, 금=5, 토=6
var REGULAR_THEON_BY_DOW = {
  1: [ // 월요일
    { guild: '공통', time: '21:00', title: '침공 보스' },
    { guild: '테온', time: '21:00', title: '성물 방어전 (침공 이후)' }
  ],
  3: [ // 수요일
    { guild: '테온', time: '21:00', title: '항아리 보스' }
  ],
  4: [ // 목요일
    { guild: '공통', time: '21:00', title: '침공 보스' }
  ],
  5: [ // 금요일
    { guild: '테온', time: '21:00', title: '항아리 보스' }
  ]
};

var WEEKDAY_KO = ['일', '월', '화', '수', '목', '금', '토'];

// 런타임 상태
var ROOM_REPLIERS = {};
var sentKeys = {};
var retryAfterMs = {};
var cachedSchedule = null;
var cachedBosses = [];
var lastScheduleSyncMs = 0;
var lastBossSyncMs = 0;
var lastScheduleError = '';
var lastBossError = '';
var isSyncingSchedule = false;
var isSyncingBosses = false;
var tickTimer = null;

// ---------------------------------------------------------------------------
// 1. 유틸 (순수 ES5 + KST UTC+9 고정 계산)
// ---------------------------------------------------------------------------
function pad2(n) {
  return n < 10 ? '0' + n : '' + n;
}

function getKstParts(tsMs) {
  var d = new Date(tsMs + 9 * 3600 * 1000);
  var y = d.getUTCFullYear();
  var m = d.getUTCMonth() + 1;
  var day = d.getUTCDate();
  var hh = d.getUTCHours();
  var mm = d.getUTCMinutes();
  var ss = d.getUTCSeconds();
  var dow = d.getUTCDay();
  return {
    y: y,
    m: m,
    day: day,
    hh: hh,
    mm: mm,
    ss: ss,
    dow: dow,
    isoDate: y + '-' + pad2(m) + '-' + pad2(day),
    hm: pad2(hh) + ':' + pad2(mm),
    shortDate: m + '/' + day + '(' + WEEKDAY_KO[dow] + ')'
  };
}

function kstDateTimeToMs(isoDate, hm) {
  var dp = String(isoDate || '').split('-');
  var tp = String(hm || '').split(':');
  if (dp.length !== 3 || tp.length !== 2) return 0;
  var y = parseInt(dp[0], 10);
  var m = parseInt(dp[1], 10);
  var d = parseInt(dp[2], 10);
  var hh = parseInt(tp[0], 10);
  var mm = parseInt(tp[1], 10);
  if (isNaN(y) || isNaN(m) || isNaN(d) || isNaN(hh) || isNaN(mm)) return 0;
  return Date.UTC(y, m - 1, d, hh - 9, mm, 0, 0);
}

function addDaysIso(isoDate, deltaDays) {
  var ms = kstDateTimeToMs(isoDate, '12:00');
  if (!ms) return isoDate;
  return getKstParts(ms + deltaDays * 86400000).isoDate;
}

function isInArray(arr, val) {
  for (var i = 0; i < arr.length; i++) {
    if (arr[i] === val) return true;
  }
  return false;
}

function logInfo(msg) {
  try {
    if (typeof Log !== 'undefined' && Log.i) Log.i('[ZeusBot] ' + msg);
  } catch (e) {}
}

function logErr(msg) {
  try {
    if (typeof Log !== 'undefined' && Log.e) Log.e('[ZeusBot] ' + msg);
  } catch (e) {}
}

// ---------------------------------------------------------------------------
// 2. 로컬 저장소 (중복 방지 + schedule.json 캐시)
// ---------------------------------------------------------------------------
function loadPersistedState() {
  try {
    if (typeof DataBase !== 'undefined' && DataBase.getDataBase) {
      var rawSent = DataBase.getDataBase(CONFIG.DB_SENT_KEY);
      if (rawSent) {
        var parsedSent = JSON.parse(rawSent);
        if (parsedSent && typeof parsedSent === 'object') {
          sentKeys = parsedSent;
        }
      }
      var rawSched = DataBase.getDataBase(CONFIG.DB_SCHEDULE_KEY);
      if (rawSched) {
        var parsedSched = JSON.parse(rawSched);
        if (parsedSched && typeof parsedSched === 'object') {
          cachedSchedule = parsedSched;
        }
      }
    }
  } catch (e) {
    logErr('상태 로드 실패: ' + e);
  }
}

function saveSentKeys(nowMs) {
  var cutoff = nowMs - 48 * 3600 * 1000;
  var cleaned = {};
  for (var k in sentKeys) {
    if (sentKeys.hasOwnProperty(k) && sentKeys[k] > cutoff) {
      cleaned[k] = sentKeys[k];
    }
  }
  sentKeys = cleaned;
  try {
    if (typeof DataBase !== 'undefined' && DataBase.setDataBase) {
      DataBase.setDataBase(CONFIG.DB_SENT_KEY, JSON.stringify(sentKeys));
    }
  } catch (e) {
    logErr('sentKeys 저장 실패: ' + e);
  }
}

function saveScheduleCache(sched) {
  try {
    if (typeof DataBase !== 'undefined' && DataBase.setDataBase) {
      DataBase.setDataBase(CONFIG.DB_SCHEDULE_KEY, JSON.stringify(sched));
    }
  } catch (e) {}
}

// ---------------------------------------------------------------------------
// 3. HTTP 조회 (Android 표준 HttpURLConnection — 추가 라이브러리 불필요)
// ---------------------------------------------------------------------------
function httpGetText(url, timeoutMs) {
  var conn = null;
  var reader = null;
  try {
    var u = new java.net.URL(url);
    conn = u.openConnection();
    conn.setRequestMethod('GET');
    conn.setConnectTimeout(timeoutMs || 8000);
    conn.setReadTimeout(timeoutMs || 8000);
    conn.setRequestProperty('User-Agent', 'ZeusGuildKakaoBot/1.0');
    conn.setRequestProperty('Accept', 'application/json');
    conn.setUseCaches(false);

    var code = conn.getResponseCode();
    if (code < 200 || code >= 300) {
      throw new Error('HTTP ' + code);
    }
    var stream = conn.getInputStream();
    reader = new java.io.BufferedReader(new java.io.InputStreamReader(stream, 'UTF-8'));
    var sb = new java.lang.StringBuilder();
    var line;
    while ((line = reader.readLine()) !== null) {
      sb.append(line).append('\n');
    }
    return String(sb.toString());
  } finally {
    try { if (reader !== null) reader.close(); } catch (e1) {}
    try { if (conn !== null) conn.disconnect(); } catch (e2) {}
  }
}

function syncSchedule(force) {
  var nowMs = Date.now();
  if (isSyncingSchedule) return false;
  if (!force && cachedSchedule && nowMs - lastScheduleSyncMs < CONFIG.SCHEDULE_SYNC_MS) {
    return true;
  }
  isSyncingSchedule = true;
  var ok = false;
  var errList = [];
  for (var i = 0; i < CONFIG.SCHEDULE_URLS.length; i++) {
    var url = CONFIG.SCHEDULE_URLS[i] + '?t=' + Math.floor(nowMs / 60000);
    try {
      var body = httpGetText(url, 8000);
      var parsed = JSON.parse(body);
      if (parsed && typeof parsed === 'object') {
        cachedSchedule = parsed;
        lastScheduleSyncMs = nowMs;
        lastScheduleError = '';
        saveScheduleCache(parsed);
        ok = true;
        logInfo('schedule.json 동기화 완료 (' + (parsed.updatedAt || 'ok') + ')');
        break;
      }
    } catch (e) {
      errList.push(String(e));
    }
  }
  if (!ok) {
    lastScheduleError = errList.join(' | ');
    logErr('schedule.json 동기화 실패: ' + lastScheduleError);
  }
  isSyncingSchedule = false;
  return ok;
}

function syncBossTimers(force) {
  var nowMs = Date.now();
  if (isSyncingBosses) return false;
  if (!force && lastBossSyncMs > 0 && nowMs - lastBossSyncMs < CONFIG.BOSS_SYNC_MS) {
    return true;
  }
  isSyncingBosses = true;
  var ok = false;
  try {
    var body = httpGetText(CONFIG.FIRESTORE_BOSS_URL, 8000);
    var data = JSON.parse(body);
    var payloadStr = '';
    if (data && data.fields && data.fields.payload && data.fields.payload.stringValue) {
      payloadStr = data.fields.payload.stringValue;
    }
    if (payloadStr) {
      var parsed = JSON.parse(payloadStr);
      if (parsed && parsed.bossTimers && parsed.bossTimers.length >= 0) {
        cachedBosses = parsed.bossTimers;
        lastBossSyncMs = nowMs;
        lastBossError = '';
        ok = true;
      }
    }
  } catch (e) {
    lastBossError = String(e);
    logErr('보스 타이머 동기화 실패: ' + lastBossError);
  }
  isSyncingBosses = false;
  return ok;
}

// ---------------------------------------------------------------------------
// 4. 테온 일일 콘텐츠 계산 (index.html / Discord 봇과 100% 동일 규칙)
// ---------------------------------------------------------------------------
function battleTitle(kind, entry) {
  var label = String(entry.label || '').trim();
  var title = label.indexOf(kind) === 0 ? label : (label ? kind + ' (' + label + ')' : kind);
  return entry.tentative ? title + ' (참가 미정)' : title;
}

function buildTheonItemsForDate(isoDate, sched) {
  var dow = getKstParts(kstDateTimeToMs(isoDate, '12:00')).dow;
  var items = [];
  var i;

  // 1) 정기 일정 (테온 + 공통)
  var reg = REGULAR_THEON_BY_DOW[dow];
  if (reg) {
    for (i = 0; i < reg.length; i++) {
      items.push({ guild: reg[i].guild, time: reg[i].time, title: reg[i].title });
    }
  }

  var conquestList = (sched && sched.conquest) ? sched.conquest : [];
  var arcadiaEvList = (sched && sched.arcadiaGuildEvents) ? sched.arcadiaGuildEvents : [];
  var siegeList = (sched && sched.siege) ? sched.siege : [];

  var conquestToday = [];
  for (i = 0; i < conquestList.length; i++) {
    if (conquestList[i] && conquestList[i].date === isoDate) {
      conquestToday.push(conquestList[i]);
    }
  }
  var theonArcadiaToday = [];
  for (i = 0; i < arcadiaEvList.length; i++) {
    if (arcadiaEvList[i] && arcadiaEvList[i].date === isoDate && arcadiaEvList[i].guild === '테온') {
      theonArcadiaToday.push(arcadiaEvList[i]);
    }
  }
  var siegeToday = [];
  for (i = 0; i < siegeList.length; i++) {
    var s = siegeList[i];
    if (s && s.date === isoDate && (!s.guild || s.guild === '테온' || s.guild === '공통')) {
      siegeToday.push(s);
    }
  }

  // 공성전·요새전: 점령전과 같은 콘텐츠로 보고, 일요일에는 아래 20시 순서에 넣음
  var battles = [];
  for (i = 0; i < conquestToday.length; i++) {
    battles.push({ time: conquestToday[i].time || '20:00', title: battleTitle('점령전', conquestToday[i]) });
  }
  for (i = 0; i < siegeToday.length; i++) {
    var sg = siegeToday[i].guild || '테온';
    var sb = { guild: sg, time: siegeToday[i].time || '20:00', title: battleTitle('공성전', siegeToday[i]) };
    if (dow === 0 && sg === '테온') {
      battles.push(sb);
    } else {
      items.push(sb);
    }
  }

  // 2) 일요일 테온 확정 순서
  //    - 점령전 O + 제전 O : 20:00 점령전 → 아카디아 제전 2회 → 길드레이드
  //    - 점령전 O + 제전 X : 20:00 점령전 → 길드레이드
  //    - 점령전 X + 제전 O : 21:00 아카디아 제전 2회 → 길드레이드 → 레이드 분배
  //    - 모두 없음         : 21:00 길드레이드 → 레이드 분배
  if (dow === 0) {
    if (battles.length > 0) {
      var ct = battles[0].title;
      for (i = 1; i < battles.length; i++) ct += ' → ' + battles[i].title;
      var cTime = battles[0].time;
      if (theonArcadiaToday.length > 0) {
        var al = String(theonArcadiaToday[0].label || '도전 기간').trim();
        items.push({ guild: '테온', time: cTime, title: ct + ' → 아카디아 제전 2회 (' + al + ') → 길드레이드' });
      } else {
        items.push({ guild: '테온', time: cTime, title: ct + ' → 길드레이드' });
      }
    } else if (theonArcadiaToday.length > 0) {
      var a = theonArcadiaToday[0];
      var aLabel = String(a.label || '도전 기간').trim();
      items.push({
        guild: '테온',
        time: a.time || '21:00',
        title: '아카디아 제전 2회 (' + aLabel + ') → 길드레이드 → 레이드 분배'
      });
    } else {
      items.push({ guild: '테온', time: '21:00', title: '길드레이드 → 레이드 분배' });
    }
  } else {
    for (i = 0; i < conquestToday.length; i++) {
      items.push({ guild: '테온', time: battles[i].time, title: battles[i].title });
    }
    for (i = 0; i < theonArcadiaToday.length; i++) {
      items.push({
        guild: '테온',
        time: theonArcadiaToday[i].time || '21:00',
        title: '아카디아 제전 (' + (theonArcadiaToday[i].label || '도전 기간') + ')'
      });
    }
  }

  return items;
}

function collectTheonSlots(nowMs, sched) {
  var todayIso = getKstParts(nowMs).isoDate;
  var dates = [todayIso, addDaysIso(todayIso, 1)];
  var map = {};
  var slots = [];
  for (var di = 0; di < dates.length; di++) {
    var iso = dates[di];
    var items = buildTheonItemsForDate(iso, sched);
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var key = iso + '_' + it.time;
      if (!map[key]) {
        map[key] = {
          slotKey: key,
          date: iso,
          time: it.time,
          startMs: kstDateTimeToMs(iso, it.time),
          items: []
        };
        slots.push(map[key]);
      }
      map[key].items.push(it);
    }
  }
  slots.sort(function (a, b) { return a.startMs - b.startMs; });
  return slots;
}

function formatContentAlertMessage(slot, leadMin) {
  var head = leadMin >= 60 ? '⏰ [1시간 전 안내]' : '🔔 [10분 전 안내]';
  var lines = [];
  lines.push(head + ' ' + getKstParts(slot.startMs).shortDate + ' ' + slot.time);
  for (var i = 0; i < slot.items.length; i++) {
    var it = slot.items[i];
    lines.push('• [' + it.guild + '] ' + it.title);
  }
  if (leadMin <= 10) {
    lines.push('곧 시작합니다! 접속 및 집결 부탁드립니다.');
  } else {
    lines.push('시간 맞춰 준비 부탁드립니다.');
  }
  return lines.join('\n');
}

// ---------------------------------------------------------------------------
// 5. 보스 3분 전 계산 (index.html / boss_alert_discord.py 동일 롤오버 공식)
// ---------------------------------------------------------------------------
function getRolledNextSpawnMs(boss, nowMs) {
  var respawnMin = parseInt(boss.respawnMin, 10);
  if (isNaN(respawnMin) || respawnMin < 10) respawnMin = 480;
  var respawnMs = respawnMin * 60 * 1000;
  var lastCutAt = Number(boss.lastCutAt || 0);
  if (!lastCutAt || lastCutAt <= 0) return 0;
  var nextAt = lastCutAt + respawnMs;
  if (nextAt < nowMs - 30 * 60 * 1000) {
    var cycles = Math.floor((nowMs - nextAt) / respawnMs) + 1;
    nextAt += cycles * respawnMs;
  }
  return nextAt;
}

function formatBossAlertMessage(group) {
  var names = [];
  var details = [];
  for (var i = 0; i < group.length; i++) {
    var b = group[i];
    names.push(b.name);
    var zone = b.zone ? ' · ' + b.zone : '';
    details.push('• ' + b.name + ' (' + b.spawnHm + zone + ')');
  }
  return '🔥 ' + names.join(', ') + ' ' + CONFIG.BOSS_LEAD_MIN + '분전 입니다.\n' + details.join('\n');
}

// ---------------------------------------------------------------------------
// 6. 카카오톡 전송 (Api.replyRoom 우선, 실패 시 저장된 replier 사용)
// ---------------------------------------------------------------------------
function sendToRoom(roomName, text) {
  try {
    if (typeof Api !== 'undefined' && Api.replyRoom) {
      var res = Api.replyRoom(roomName, text);
      if (res === true) return true;
    }
  } catch (e1) {
    logErr('Api.replyRoom 오류 (' + roomName + '): ' + e1);
  }
  try {
    if (ROOM_REPLIERS[roomName] && ROOM_REPLIERS[roomName].reply) {
      ROOM_REPLIERS[roomName].reply(text);
      return true;
    }
  } catch (e2) {
    logErr('replier.reply 오류 (' + roomName + '): ' + e2);
  }
  return false;
}

function canAttemptKey(key, nowMs) {
  if (sentKeys[key]) return false;
  if (retryAfterMs[key] && nowMs < retryAfterMs[key]) return false;
  return true;
}

// ---------------------------------------------------------------------------
// 7. 주기 실행 루프
// ---------------------------------------------------------------------------
function checkAndDispatch() {
  var nowMs = Date.now();
  syncSchedule(false);
  syncBossTimers(false);

  var dirty = false;

  // (A) 테온 공지방: 콘텐츠 1시간 전 / 10분 전
  if (cachedSchedule) {
    var slots = collectTheonSlots(nowMs, cachedSchedule);
    for (var si = 0; si < slots.length; si++) {
      var slot = slots[si];
      for (var li = 0; li < CONFIG.CONTENT_LEADS_MIN.length; li++) {
        var leadMin = CONFIG.CONTENT_LEADS_MIN[li];
        var targetMs = slot.startMs - leadMin * 60 * 1000;
        var diffSec = (targetMs - nowMs) / 1000;
        if (diffSec < -CONFIG.CONTENT_LATE_SEC || diffSec > CONFIG.CONTENT_EARLY_SEC) {
          continue;
        }
        var cKey = 'content_' + slot.slotKey + '_lead' + leadMin;
        if (!canAttemptKey(cKey, nowMs)) continue;

        var cMsg = formatContentAlertMessage(slot, leadMin);
        if (sendToRoom(CONFIG.ROOM_NOTICE, cMsg)) {
          sentKeys[cKey] = nowMs;
          delete retryAfterMs[cKey];
          dirty = true;
          logInfo('공지방 전송 성공: ' + cKey);
        } else {
          retryAfterMs[cKey] = nowMs + 30 * 1000;
          logErr('공지방 전송 실패(세션 확인 필요): ' + CONFIG.ROOM_NOTICE);
        }
      }
    }
  }

  // (B) 테온 소통방: 보스 3분 전 (1분 이내 동시 젠 묶음)
  var upcomingBosses = [];
  for (var bi = 0; bi < cachedBosses.length; bi++) {
    var b = cachedBosses[bi];
    if (!b || !b.name) continue;
    var nextAt = getRolledNextSpawnMs(b, nowMs);
    if (!nextAt) continue;
    var remSec = (nextAt - nowMs) / 1000;
    if (remSec <= CONFIG.BOSS_MIN_REMAIN_SEC) continue;
    var bid = String(b.id || b.name);
    var bKey = 'boss_' + bid + '_' + nextAt;
    if (!canAttemptKey(bKey, nowMs)) continue;
    upcomingBosses.push({
      key: bKey,
      name: String(b.name),
      zone: String(b.zone || ''),
      nextAt: nextAt,
      remSec: remSec,
      spawnHm: getKstParts(nextAt).hm
    });
  }

  if (upcomingBosses.length > 0) {
    upcomingBosses.sort(function (a, b) { return a.nextAt - b.nextAt; });
    var groups = [[upcomingBosses[0]]];
    for (var gi = 1; gi < upcomingBosses.length; gi++) {
      var prev = groups[groups.length - 1][0];
      if (upcomingBosses[gi].nextAt - prev.nextAt <= 60 * 1000) {
        groups[groups.length - 1].push(upcomingBosses[gi]);
      } else {
        groups.push([upcomingBosses[gi]]);
      }
    }
    var bossTriggerSec = CONFIG.BOSS_LEAD_MIN * 60 + CONFIG.BOSS_EARLY_SEC;
    for (var gj = 0; gj < groups.length; gj++) {
      var grp = groups[gj];
      if (grp[0].remSec > bossTriggerSec) continue;
      var bMsg = formatBossAlertMessage(grp);
      if (sendToRoom(CONFIG.ROOM_CHAT, bMsg)) {
        for (var gk = 0; gk < grp.length; gk++) {
          sentKeys[grp[gk].key] = nowMs;
          delete retryAfterMs[grp[gk].key];
        }
        dirty = true;
        logInfo('소통방 보스 알림 성공 (' + grp.length + '마리)');
      } else {
        for (var gf = 0; gf < grp.length; gf++) {
          retryAfterMs[grp[gf].key] = nowMs + 30 * 1000;
        }
        logErr('소통방 전송 실패(세션 확인 필요): ' + CONFIG.ROOM_CHAT);
      }
    }
  }

  if (dirty) saveSentKeys(nowMs);
}

// ---------------------------------------------------------------------------
// 8. 명령어 응답 (!봇상태, !일정, !보스, !일정갱신)
// ---------------------------------------------------------------------------
function buildStatusText() {
  var nowMs = Date.now();
  var noticeOk = !!ROOM_REPLIERS[CONFIG.ROOM_NOTICE];
  var chatOk = !!ROOM_REPLIERS[CONFIG.ROOM_CHAT];
  var srcTitle = (cachedSchedule && cachedSchedule.source && cachedSchedule.source.title)
    ? cachedSchedule.source.title
    : '미로드';
  var lines = [
    '[제우스 봇 상태]',
    '• 공지방(' + CONFIG.ROOM_NOTICE + '): ' + (noticeOk ? '세션 연결됨 ✅' : '대기 중 ⚠️(방에 1회 채팅 필요)'),
    '• 소통방(' + CONFIG.ROOM_CHAT + '): ' + (chatOk ? '세션 연결됨 ✅' : '대기 중 ⚠️'),
    '• 일정 데이터: ' + srcTitle + (lastScheduleError ? ' (최근 오류 있음)' : ''),
    '• 보스 데이터: ' + cachedBosses.length + '종' + (lastBossError ? ' (최근 오류 있음)' : '')
  ];

  var slots = cachedSchedule ? collectTheonSlots(nowMs, cachedSchedule) : [];
  for (var i = 0; i < slots.length; i++) {
    if (slots[i].startMs > nowMs) {
      var s = slots[i];
      lines.push('• 다음 콘텐츠: ' + getKstParts(s.startMs).shortDate + ' ' + s.time + ' ' + s.items[0].title);
      break;
    }
  }
  return lines.join('\n');
}

function buildTodayScheduleText() {
  if (!cachedSchedule) return '아직 일정 데이터를 불러오지 못했습니다. 잠시 후 다시 시도하거나 !일정갱신 을 입력해 주세요.';
  var todayIso = getKstParts(Date.now()).isoDate;
  var items = buildTheonItemsForDate(todayIso, cachedSchedule);
  var lines = ['📅 ' + getKstParts(Date.now()).shortDate + ' 테온 길드 일정'];
  if (items.length === 0) {
    lines.push('• 오늘은 정기 길드 콘텐츠가 없습니다.');
  } else {
    for (var i = 0; i < items.length; i++) {
      lines.push('• [' + items[i].guild + '] ' + items[i].time + ' — ' + items[i].title);
    }
  }
  lines.push('대시보드: ' + CONFIG.DASHBOARD_URL);
  return lines.join('\n');
}

function buildNextBossesText() {
  var nowMs = Date.now();
  var list = [];
  for (var i = 0; i < cachedBosses.length; i++) {
    var b = cachedBosses[i];
    if (!b || !b.name) continue;
    var nxt = getRolledNextSpawnMs(b, nowMs);
    if (nxt > nowMs) {
      list.push({ name: b.name, zone: b.zone || '', nextAt: nxt, remMin: Math.round((nxt - nowMs) / 60000) });
    }
  }
  if (list.length === 0) return '현재 등록된 다음 보스 일정이 없습니다.';
  list.sort(function (a, b) { return a.nextAt - b.nextAt; });
  var lines = ['🔥 다가오는 필드 보스 TOP 5'];
  var limit = Math.min(5, list.length);
  for (var j = 0; j < limit; j++) {
    var it = list[j];
    var z = it.zone ? ' · ' + it.zone : '';
    lines.push((j + 1) + '. ' + it.name + ' (' + getKstParts(it.nextAt).hm + ', 약 ' + it.remMin + '분 후' + z + ')');
  }
  return lines.join('\n');
}

function response(room, msg, sender, isGroupChat, replier, imageDB, packageName) {
  // 공지방/소통방 알림 세션 캐시 (선톡 발송용)
  if (room === CONFIG.ROOM_NOTICE || room === CONFIG.ROOM_CHAT) {
    ROOM_REPLIERS[room] = replier;
  }

  if (!CONFIG.ENABLE_COMMANDS) return;
  if (!isInArray(CONFIG.COMMAND_ROOMS, room)) return;

  var text = String(msg || '').trim();
  if (text === '!봇상태') {
    replier.reply(buildStatusText());
  } else if (text === '!일정') {
    syncSchedule(false);
    replier.reply(buildTodayScheduleText());
  } else if (text === '!보스') {
    syncBossTimers(false);
    replier.reply(buildNextBossesText());
  } else if (text === '!일정갱신') {
    var okS = syncSchedule(true);
    var okB = syncBossTimers(true);
    replier.reply('🔄 갱신 완료\n• 일정(schedule.json): ' + (okS ? '성공 ✅' : '실패 ⚠️') + '\n• 보스 시간표: ' + (okB ? '성공 ✅ (' + cachedBosses.length + '종)' : '실패 ⚠️'));
  }
}

// ---------------------------------------------------------------------------
// 9. 시작 / 재컴파일 정리
// ---------------------------------------------------------------------------
function startScheduler() {
  stopScheduler();
  loadPersistedState();
  // 초기 비동기처럼 동작시키기 위해 1회 즉시 체크는 짧은 지연 후 실행
  tickTimer = setInterval(function () {
    try {
      checkAndDispatch();
    } catch (e) {
      logErr('루프 예외: ' + e);
    }
  }, CONFIG.TICK_INTERVAL_MS);
  logInfo('스케줄러 시작됨 (tick=' + CONFIG.TICK_INTERVAL_MS + 'ms)');
}

function stopScheduler() {
  if (tickTimer !== null) {
    try { clearInterval(tickTimer); } catch (e) {}
    tickTimer = null;
  }
}

function onStartCompile() {
  stopScheduler();
}

startScheduler();
