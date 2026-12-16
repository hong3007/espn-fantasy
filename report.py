"""ESPN 판타지 농구(포인트 리그) 로스터 재편 리포트 → report.html

목적: 영입↔방출로 내 선수 구성을 바꿔 선발 점수를 최대로 올린다.

선수 가치 = 경기당 추정 점수(올 시즌 + 지난 시즌 + ESPN 예상) × 출전율.
날짜마다 실제 NBA 일정으로 이 리그 선발 슬롯에 최적 배치해 '선발로 뛰어서 얻는 점수'로 비교한다.
재편안 = 매치업당 영입 한도에 맞춰, 앞으로 WINDOW일 선발 점수를 가장 많이 올리는 교체를 순서대로.
확실도·승률 = 선수별 경기 변동(경기 기록)과 실력 추정 오차로 정규분포 근사. LLM은 쓰지 않는다.
"""
import base64, html, json, os, struct, webbrowser, zlib
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from statistics import NormalDist, fmean, median, stdev
from types import SimpleNamespace as NS
from urllib.parse import quote

HERE = Path(__file__).parent
# 올 시즌 이 경기 수만큼 뛰면 올 시즌 평균과 사전 추정(지난 시즌·ESPN 예상)을 반반 믿는다.
# 이론값 K = (경기별 흔들림 ÷ 시즌 간 실력 변화)² ≈ (0.35 ÷ 0.16)² ≈ 5. 10이면 올 시즌 10경기를 뛴 뒤에도 작년을 절반이나 믿어
# 부진한 선수(M. Bridges 17점 → 26점 추정)를 과대평가했다(2026-11-11 사용자 지적으로 낮춤)
K = 5
WINDOW = 21  # 영입 효과를 보는 기간(일). 매치업당 영입 한도가 작아 한 번 데려오면 몇 주는 쓴다고 본다
MOVES = 3    # 재편안 교체 수(매치업당 1명이면 3주치)
MIN_GAIN = 15  # 이 점수(WINDOW일 선발 점수)보다 적게 오르는 교체는 영입 한도를 쓸 가치가 없어 추천하지 않는다
MIN_CONF = .7  # 확실도(순증가가 0보다 클 확률)가 이보다 낮은 근소한 교체도 추천하지 않는다(사용자 요청 2026-11-11)
WAIVER_Q = .25  # ponytail: 웨이버 순위가 나보다 앞선 팀마다 같은 선수를 신청할 확률(가정값). 실제 신청 기록으로 보정하려면 여기를 고칠 것
CV_M = 10    # 선수 개인의 경기 변동계수를 리그 공통값 쪽으로 당기는 강도(경기 수)
ACQ_LIMIT = 7  # 영입 한도 = 1회 × 매치업 중 NBA 경기 있는 날 수(리그 설정 matchupLimitPerScoringPeriod). 보통 7, 일정을 못 구할 때 기본값.
# 2026-12-09 확인: NBA컵으로 수·금 경기가 없는 매치업 8은 ESPN 화면 'Matchup Acquisition Limit 0 / 5'


def acq_limit(pro_schedule, sps):
    """매치업 날짜(sps) 중 어느 팀이든 경기가 있는 날 수 = 이번 매치업 영입 한도(하루 1회분씩)"""
    return sum(any(t.get(str(sp)) for t in pro_schedule.values()) for sp in sps)
STREAM_SPOTS = 2  # 이번 주 빈자리 채우기에 쓸 자리 수: 장기 가치가 가장 낮은 선수 2명의 자리만 돌려 쓴다
MIN_STREAM = 8    # 이번 주 선발 점수가 이보다 적게 오르는 영입은 하지 않는다(안 쓴 영입 횟수는 어차피 주말에 사라져 기준이 낮다)
TRADES = 3        # 트레이드 제안 수(영입 다음 순위의 참고 안)
TRADE_FAIR = .05  # 트레이드 상대가 받아들일 만한 가치 차이: 받는 선수 가치가 내주는 선수보다 5% 넘게 낮으면 안 낸다
# 부상 복귀 직후 RETURN_N경기는 RETURN_W배로 계산(사용자 2026-11-30). 이번 시즌 매치업 1~5 실제 기록: 팀 경기 3번 이상 연속 결장 뒤
# 1·2·3번째 경기가 평소의 90%·51%·66%(각 5~6건). ponytail: 표본이 작아 70% 대신 80%. 기록이 쌓이면 bt_return 식으로 다시 재기
RETURN_N, RETURN_W, RETURN_MISS = 3, .8, 3
STATUS = {"OUT": "OUT", "DAY_TO_DAY": "DTD", "SUSPENSION": "SUSP"}  # ESPN 판타지에서 쓰는 용어 그대로(사용자 요청)

ICON_SVG = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
            "<circle cx='32' cy='32' r='30' fill='#f07a1a'/>"
            "<path d='M2 32h60M32 2v60M12 10A34 34 0 0 1 12 54M52 10A34 34 0 0 0 52 54' "
            "fill='none' stroke='#2b1a0e' stroke-width='3'/></svg>")


def icon_png(size=192):
    """ICON_SVG와 같은 농구공 모양 PNG (모바일은 SVG 아이콘을 안 씀)"""
    raw = b""
    for py in range(size):
        raw += b"\0"
        for px in range(size):
            x, y = (px + .5) * 64 / size, (py + .5) * 64 / size
            if (x - 32) ** 2 + (y - 32) ** 2 > 900:
                raw += b"\0\0\0\0"
                continue
            seam = (abs(x - 32) < 1.5 or abs(y - 32) < 1.5
                    or abs(((x + 14) ** 2 + (y - 32) ** 2) ** .5 - 34) < 1.5
                    or abs(((x - 78) ** 2 + (y - 32) ** 2) ** .5 - 34) < 1.5)
            raw += b"\x2b\x1a\x0e\xff" if seam else b"\xf0\x7a\x1a\xff"
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


# 서비스워커: 항상 최신 리포트를 받고(네트워크 먼저), 인터넷이 없을 때만 마지막으로 받은 것을 보여 준다
SW_JS = """self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", e => {
  const { request: q } = e;  // check.py 보안 검사(Playwright 통신 엿보기 금지)에 걸리지 않게 꺼내 쓴다
  if (q.method !== "GET" || !q.url.startsWith(self.location.origin)) return;
  e.respondWith(fetch(q).then(r => {
    const c = r.clone();
    caches.open("report").then(x => x.put(q, c));
    return r;
  }).catch(() => caches.match(q, { ignoreSearch: true })));
});
"""


def write_site(html_text, d):
    """GitHub Pages에 올릴 폴더: 리포트(index.html) + 앱 설치(PWA)에 필요한 manifest·아이콘(192·512)·서비스워커"""
    d.mkdir(exist_ok=True)
    (d / "index.html").write_text(html_text, encoding="utf-8")
    for n in (192, 512):
        (d / f"icon-{n}.png").write_bytes(icon_png(n))
    (d / "manifest.webmanifest").write_text(json.dumps({
        "name": "ESPN 판타지 로스터 재편", "short_name": "로스터 재편", "start_url": "./", "scope": "./",
        "display": "standalone", "background_color": "#ffffff", "theme_color": "#f07a1a",
        "icons": [{"src": f"icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (192, 512)],
    }, ensure_ascii=False), encoding="utf-8")
    (d / "sw.js").write_text(SW_JS, encoding="utf-8")


def find_my_team(teams, swid):
    """SWID 쿠키 값 = ESPN 회원 ID. 그 회원이 주인인 팀이 내 팀"""
    key = swid.strip("{} ").upper()
    for t in teams:
        if any(o.get("id", "").strip("{}").upper() == key for o in t.owners):
            return t
    raise SystemExit("이 리그에서 내 팀을 못 찾았습니다. 다른 리그라면 .env에 LEAGUE_ID=리그번호 를 넣으세요.")


def last_season(raw, season):
    """원본 선수 데이터에서 지난 시즌 (경기당 판타지 점수, 출전 경기 수). 이 리그 점수 규칙으로 계산된 값"""
    pl = raw.get("playerPoolEntry", {}).get("player") or raw.get("player", {})
    for s in pl.get("stats", []):
        if s.get("id") == f"00{season}":
            return round(s.get("appliedAverage", 0), 1), int(s.get("stats", {}).get("42", 0))  # 42 = 출전 경기 수
    return 0.0, 0


def estimate(cur, gp, last_avg, last_gp, proj, recent=(0.0, 0)):
    """경기당 추정 점수: 시즌 초반 몇 경기로 튀는 올 시즌 평균을 지난 시즌 평균·ESPN 예상 쪽으로 당긴다.
    recent = 최근 15일 (평균, 경기 수). 그 경기들은 한 번 더 세어(가중치 2배) 주전 승격·출전 시간 변화 같은 역할 변화를 빨리 반영한다"""
    r_avg, r_n = recent
    if gp and 0 < r_n <= gp:
        cur = (gp * cur + r_n * r_avg) / (gp + r_n)
    prior = [v for v, ok in ((last_avg, last_gp >= 10), (proj, proj > 0)) if ok]
    prior = sum(prior) / len(prior) if prior else cur
    k = K
    if gp >= 5 and prior > 0:
        # 올 시즌이 사전 추정과 우연으로 보기 힘들 만큼 다르면(역할이 바뀐 것) 사전 추정을 덜 믿는다.
        # z = 차이 ÷ 평균의 표준오차(경기별 변동계수 0.35 가정). z=2면 K 절반, z=4면 1/5.
        # 예: M. Bridges 작년 34점 → 올해 10경기 19점은 z≈4라 작년 기록을 거의 버린다(사용자 지적 2026-11-11)
        # ponytail: 5경기 미만은 부상 교체 같은 한두 경기에 흔들려서 적용하지 않는다
        z = (cur - prior) / (.35 * prior / gp ** .5)
        k = K / (1 + (z / 2) ** 2)
    return (gp * cur + k * prior) / (gp + k)


def prepare(p, raw, year, today_sp, today):
    """선수에 분석값을 붙인다: est 경기당 추정, dur 출전 내구성(0.4~1), back_sp 부상 복귀 예상일(스코어링 기간 번호)"""
    total = p.stats.get(f"{year}_total", {}).get("total") or {}
    proj = p.stats.get(f"{year}_projected", {}).get("total") or {}
    p.gp = int(total.get("GP", 0))
    p.last_avg, p.last_gp = last_season(raw, year - 1)
    l15 = p.stats.get(f"{year}_last_15", {})  # 최근 15일(경기 수가 아니라 날짜 기준)
    p.recent = (l15.get("applied_avg") or 0.0, int((l15.get("total") or {}).get("GP") or 0))
    p.est = estimate(p.avg_points, p.gp, p.last_avg, p.last_gp, p.projected_avg_points, p.recent)
    # 최근 폼 반반(사용자 2026-12-16: 최근 잘하는 Castle·George를 더 믿음). 최근 15일 3경기 미만(복귀 직후 등)이면 그대로.
    # ponytail: 백테스트 안 한 가중치. 2026-11-18 백테스트상 추정 방식 차이는 경기별 흔들림에 묻혀 정확도 손해는 작다고 봄
    l7 = p.stats.get(f"{year}_last_7", {}).get("applied_avg") or 0
    rec = [x for x in (p.recent[0], l7) if x]
    if rec and p.recent[1] >= 3:
        p.est = (p.est + sum(rec) / len(rec)) / 2
    # ESPN 예상 출전 경기는 부상 이력을 이미 반영한다. 지난 시즌 출전만 쓰면 한 번 크게 다친 선수가 반값이 된다
    gp = proj.get("GP") or p.last_gp
    # ponytail: 시즌 전체 결장률의 절반만 반영. 시즌 예상 출전은 장기 부상 위험까지 담는데, 지금 뛰는 선수가 앞으로 3주 안에
    # 빠질 확률은 그보다 낮다(그대로 쓰면 K. George 0.80처럼 건강한 선수가 20% 깎였다). 자료 없는 신인은 90%로 가정
    p.dur = min(1, max(.7, 1 - (1 - gp / 82) / 2)) if gp else .9
    p.waiver = raw.get("status") == "WAIVERS"
    p.injuryStatus = p.injuryStatus or None
    p.past = sorted(int(k) for k in p.schedule if int(k) < today_sp)  # 팀의 지난 경기 날(복귀 판단용)
    now = datetime.now()  # 이미 시작한 경기는 현재 점수에 들어가 있으니 남은 일정에서 뺀다
    p.tips = {int(k): g["date"] for k, g in p.schedule.items() if g.get("date")}  # 날짜별 경기 시작 시각(로스터 잠금 계산용, 빼기 전)
    p.schedule = {k: g for k, g in p.schedule.items() if not g.get("date") or g["date"] > now}
    p.back_sp = 0
    # 로스터 자료에는 복귀 예정일이 없고 선수 카드(raw)의 injuryDetails에만 있다(2026-11-24 확인: 전원 1주로 계산되던 버그)
    ret = (raw.get("player") or {}).get("injuryDetails", {}).get("expectedReturnDate")
    back = p.expected_return_date or (date(*ret) if ret else None)
    if p.injuryStatus in ("OUT", "SUSPENSION"):  # 복귀일을 모르면 1주 결장으로 가정
        p.back_sp = today_sp + (max(1, (back - today).days) if back else 7)
    p.cv, p.cv_n = game_cv(raw)
    set_return(p, raw, year, today_sp)
    return p


def set_return(p, raw, year, today_sp):
    """p.ret_sps = 앞으로 RETURN_W배로 계산할 경기 날(부상 복귀 뒤 첫 RETURN_N경기).
    지금 OUT이면 복귀 뒤 RETURN_N경기 전부, 이미 복귀했으면(팀 경기 RETURN_MISS번 이상 연속 결장 뒤 뛰기 시작) 남은 만큼.
    경기 기록(선수 카드)이 없으면 깎지 않는다"""
    pl = raw.get("playerPoolEntry", {}).get("player") or raw.get("player", {})
    played = {s["scoringPeriodId"] for s in pl.get("stats", []) if s.get("statSourceId") == 0 and s.get("statSplitTypeId") == 5
              and s.get("seasonId") == year and s.get("stats", {}).get("40")}
    miss, k = 0, None  # k = 마지막 복귀 뒤 뛴 경기 수(복귀한 적 없으면 None)
    for sp in getattr(p, "past", ()):
        if sp in played:
            k, miss = 1 if miss >= RETURN_MISS else (k + 1 if k is not None else None), 0
        else:
            miss += 1
    if played and miss >= RETURN_MISS:
        k = 0  # 지금까지 결장 중(곧 복귀)
    left = RETURN_N if p.injuryStatus == "OUT" else max(0, RETURN_N - k) if k is not None else 0
    p.ret_sps = set(sorted(int(sp) for sp in p.schedule if int(sp) >= max(today_sp, p.back_sp))[:left])


def game_cv(raw):
    """경기별 기록(올 시즌·지난 시즌, 결장 경기 제외)의 변동계수(표준편차÷평균)와 경기 수. 선수 카드에만 있다"""
    pl = raw.get("playerPoolEntry", {}).get("player") or raw.get("player", {})
    g = [s["appliedTotal"] for s in pl.get("stats", [])
         if s.get("statSourceId") == 0 and s.get("statSplitTypeId") == 5 and s.get("stats", {}).get("40")]  # 40 = 출전 시간
    return (stdev(g) / fmean(g), len(g)) if len(g) >= 2 and fmean(g) > 5 else (0.0, 0)


def set_spread(players):
    """선수별 sd(한 경기 점수의 흔들림)와 se(경기당 추정의 오차)를 붙인다.
    개인 변동계수는 경기 수가 적으면 리그 공통값(중앙값) 쪽으로 당긴다. se는 K경기 보정과 같은 가정(사전 추정 오차 = sd/√K)."""
    known = [p.cv for p in players if p.cv_n]
    common = median(known) if known else .35  # 2026-10-29 실제 리그 40명 중앙값 0.35
    for p in players:
        cv = (p.cv_n * p.cv + CV_M * common) / (p.cv_n + CV_M)
        p.sd = cv * p.est
        p.se = p.sd / (p.gp + K) ** .5
    return common


def spread(before, after, players):
    """선발 횟수 변화(after - before)로 생기는 점수 차의 표준편차: 늘거나 준 경기의 흔들림 + 선수별 추정 오차"""
    var = 0.0
    for p in players:
        d = after.starts[p.playerId] - before.starts[p.playerId]
        var += abs(d) * p.sd ** 2 + (d * p.se) ** 2
    return var ** .5


def prob_above(mean, sd):
    """정규분포 근사로 '0보다 클' 확률"""
    return 1 - NormalDist(mean, sd).cdf(0) if sd > 0 else float(mean > 0)


ZERO = NS(starts=Counter())  # spread()의 '아무도 안 뛴' 기준
ros = lambda p: p.est * p.dur  # 장기 가치: 경기당 추정 × 출전율


def game_value(p, sp, today_sp):
    """sp날 이 선수의 예상 점수. 경기가 없거나 부상 결장이면 0"""
    if str(sp) not in p.schedule or sp < p.back_sp:
        return 0
    return (ros(p) * (.7 if p.injuryStatus == "DAY_TO_DAY" and sp < today_sp + 3 else 1)  # ponytail: 출전 불투명은 사흘간 30% 결장
            * (RETURN_W if sp in getattr(p, "ret_sps", ()) else 1))


def games(p, sps):
    return sum(str(sp) in p.schedule and sp >= p.back_sp for sp in sps)


def best_lineup(cands, slots):
    """그날 뛰는 선수들 [(점수, 가능한 슬롯)]을 선발 슬롯에 배치해 합계 최대. (합계, 슬롯마다 선수 번호 또는 None)"""
    @lru_cache(None)
    def f(i, used):
        if i == len(slots):
            return 0.0, ()
        s, rest = f(i + 1, used)
        best = (s, (None,) + rest)
        for j, (v, elig) in enumerate(cands):
            if not used >> j & 1 and slots[i] in elig:
                s, rest = f(i + 1, used | 1 << j)
                if s + v > best[0]:
                    best = (s + v, (j,) + rest)
        return best
    return f(0, 0)


def simulate(roster, sps, slots, today_sp):
    """날마다 최적 선발 → total 예상 점수 합, starts 선수별 선발 경기 수"""
    total, starts = 0.0, Counter()
    for sp in sps:
        playing = [(p, v) for p in roster if (v := game_value(p, sp, today_sp)) > 0]
        s, assign = best_lineup([(v, p.eligibleSlots) for p, v in playing], slots)
        total += s
        starts.update(playing[j][0].playerId for j in assign if j is not None)
    return NS(total=total, starts=starts)


BASE = ("PG", "SG", "SF", "PF", "C")  # 기본 포지션(구성판 칸)


def claim_p(fa, wrank):
    """웨이버 선수를 실제로 데려올 확률(내 웨이버 순위 wrank, 1이 가장 먼저). 웨이버가 아니면 1"""
    return (1 - WAIVER_Q) ** (max(1, wrank) - 1) if fa.waiver else 1.0


def rank_adds(active, roster, fas, sps, slots, today_sp, limits, min_gain=MIN_GAIN):
    """FA마다 내 선수 1명과 바꿨을 때 sps 기간 선발 점수 순증가가 가장 큰 교체 [(FA, 방출, 증가, 확실도)].
    근소한 교체(순증가 min_gain 이하·확실도 MIN_CONF 미만)는 뺀다. 웨이버 신청은 실패해도 영입 횟수가 줄지 않으니
    순위는 순증가 그대로 두고, 영입 확률은 안내와 대안(plan_moves)에만 쓴다.
    장기 가치가 FA보다 낮은 선수만 내보내서, 길게 봐도 손해 없는 교체만 남긴다. 확실도 = 증가가 0보다 클 확률."""
    base = simulate(active, sps, slots, today_sp)
    picks = []
    for fa in sorted(fas, key=ros, reverse=True)[:30]:  # ponytail: 장기 가치 상위 30명만 계산(속도). 숨은 선수를 놓치면 늘리기
        best = None
        for d in sorted((p for p in active if ros(p) < ros(fa)), key=ros)[:4]:
            if fa.position in limits and sum(p.position == fa.position for p in roster if p is not d) >= limits[fa.position]:
                continue  # 리그 포지션 인원 제한 초과
            sim = simulate([p for p in active if p is not d] + [fa], sps, slots, today_sp)
            if best is None or sim.total - base.total > best[2]:
                best = (fa, d, sim.total - base.total, sim)
        if best and best[2] > min_gain:
            conf = prob_above(best[2], spread(base, best[3], active + [fa]))
            if conf >= MIN_CONF:
                picks.append(best[:3] + (conf,))
    return sorted(picks, key=lambda x: x[2], reverse=True)


def plan_moves(active, roster, fas, sps, slots, today_sp, limits, adds, n=MOVES, wrank=1):
    """순서대로 할 교체 n개. 교체할 때마다 바뀐 로스터로 다시 계산한다. (재편 후 로스터, 웨이버 실패 시 대안도 반환)
    대안 = 그 교체가 웨이버라 못 데려올 수 있을 때, 바로 영입할 수 있는 FA 중 가장 좋은 교체(없으면 None).
    웨이버를 따내면 내 순위가 맨 뒤로 가므로 재편안에 웨이버는 한 명만 넣는다.
    브라우저용 PLAN_JS의 plan()과 같은 계산이다. 바꾸면 둘 다 바꿀 것."""
    moves, alts = [], []
    for i in range(n):
        if i:
            adds = rank_adds(active, roster, fas, sps, slots, today_sp, limits)
        if not adds:
            break
        fa, d = adds[0][:2]
        moves.append(adds[0])
        alts.append(next((t for t in adds if not t[0].waiver), None) if claim_p(fa, wrank) < 1 else None)
        active = [p for p in active if p is not d] + [fa]
        roster = [p for p in roster if p is not d] + [fa]
        fas = [p for p in fas if p is not fa and not (fa.waiver and p.waiver)]
    return moves, active, alts


def stream_plan(active, roster, fas, week, slots, today_sp, limits, n, force=False, keep=()):
    """이번 매치업 남은 날(week)에 영입 n번으로 빈 선발 자리를 채우는 계획.
    장기 가치가 가장 낮은 STREAM_SPOTS명의 자리만 쓴다(그 자리에 들어온 선수는 다시 내보낼 수 있다).
    단, 바로 영입할 수 있는 최고 FA보다 가치가 높은 선수의 자리는 쓰지 않는다(좋은 선수를 내보내지 않기, 사용자 요청).
    force=True면 그 보호를 풀고 가장 약한 1명의 자리만 써 본다(화면에 참고로만 보여 줌). keep = 자리로 쓰지 않을 선수 id(재편안으로 이번 주 데려오는 선수).
    날짜별 로스터를 들고, 이번 주 선발 점수를 가장 많이 올리는 (자리, 날, FA)를 하나씩 고른다.
    반환: NS(moves [(날, 방출, 영입, 그 선수가 내 팀에 있는 동안의 경기 수, 그 교체로 오른 점수)] 날짜순,
             base·total 이번 주 예상 점수 전·후, spots 쓴 자리 수)
    ponytail: 한 번에 하나씩 고르는 탐욕법이라 최적은 아니다. 웨이버 선수는 당일 영입이 안 돼 뺀다."""
    days = list(week)
    P = {p.playerId: p for p in active + fas}
    cache = {}

    def score(sp, ids):
        playing = tuple(sorted((i for i in ids if game_value(P[i], sp, today_sp) > 0), key=str))
        if (sp, playing) not in cache:
            cache[sp, playing] = best_lineup([(game_value(P[i], sp, today_sp), P[i].eligibleSlots) for i in playing], slots)[0]
        return cache[sp, playing]

    cands = [f for f in sorted(fas, key=ros, reverse=True) if not f.waiver][:40]
    top = max(map(ros, cands), default=0)
    low = sorted((p for p in active if p.playerId not in keep), key=ros)
    spot_ids = [p.playerId for p in (low[:1] if force else [p for p in low[:STREAM_SPOTS] if ros(p) < top])]
    fixed = frozenset(p.playerId for p in active) - set(spot_ids)
    spots = [{sp: i for sp in days} for i in spot_ids]  # 자리마다 날짜 → 그날 그 자리에 있는 선수
    held = [p for p in roster if p.playerId not in fixed and p.playerId not in spot_ids]  # IR 등(포지션 인원 제한 계산용)
    team = lambda sp: fixed | {s[sp] for s in spots}
    base = sum(score(sp, team(sp)) for sp in days)
    changes, used = [], set()  # (자리 번호, 날, FA)
    for _ in range(n):
        best = None
        for k, spot in enumerate(spots):
            for d in days:
                if any(c[0] == k and c[1] == d for c in changes):
                    continue  # 같은 자리를 같은 날 두 번 바꾸면 영입만 낭비
                end = min([c[1] for c in changes if c[0] == k and c[1] > d], default=days[-1] + 1)  # 그 자리의 다음 교체 전까지
                span = [t for t in days if d <= t < end]
                for fa in cands:
                    if fa.playerId in used or not any(game_value(fa, t, today_sp) > 0 for t in span):
                        continue
                    if not force and end == days[-1] + 1 and ros(fa) < ros(P[spot_ids[k]]):
                        continue  # 주말까지 남을 FA만 처음 내보낸 선수 이상(더 약한 선수가 남지 않게). 중간에 다시 바꿀 선수는 가치 무관(2026-12-02 회고: 빈 선발 칸 주 22개)
                    if fa.position in limits and any(
                            sum(P[i].position == fa.position for i in team(t) - {spot[t]})
                            + sum(p.position == fa.position for p in held) >= limits[fa.position] for t in span):
                        continue  # 리그 포지션 인원 제한 초과(그 선수가 내 팀에 있는 모든 날 기준)
                    g = sum(score(t, (team(t) - {spot[t]}) | {fa.playerId}) - score(t, team(t)) for t in span)
                    if g > MIN_STREAM and (best is None or g >= best[0]):  # 이득이 같으면 늦은 날(꼭 필요할 때 영입)
                        best = (g, k, d, fa, span)
        if not best:
            break
        g, k, d, fa, span = best
        for t in span:
            spots[k][t] = fa.playerId
        changes.append((k, d, fa, g))
        used.add(fa.playerId)
    moves = []
    for k, d, fa, g in sorted(changes, key=lambda c: (c[1], c[0])):
        prev = spot_ids[k] if d == days[0] else spots[k][days[days.index(d) - 1]]  # 전날 그 자리에 있던 선수
        stay = [t for t in days if t >= d and spots[k][t] == fa.playerId]
        moves.append((d, P[prev], fa, sum(game_value(fa, t, today_sp) > 0 for t in stay), g))
    return NS(moves=moves, base=base, total=sum(score(sp, team(sp)) for sp in days), spots=len(spot_ids))


def trade_ideas(mine, my_roster, others, sps, slots, today_sp, limits, n=TRADES, keep=()):
    """1:1 트레이드 제안 [(내 증가, 보낼 내 선수, 받을 상대 선수, 상대 팀 이름)] 내 증가 큰 순.
    mine·my_roster = 재편안(FA 영입)을 다 한 뒤의 내 선발 후보·로스터. others = [(팀 이름, 로스터)].
    친구가 받아 줄 만하게 두 선수의 장기 가치(ros) 차이가 TRADE_FAIR 이내인 것 중, 내 sps 기간 선발 점수가 가장 많이 오르는 순.
    상대 팀 이득은 따지지 않는다(사용자 2026-11-18: "비슷한 가치로 내가 최대 이득"). OUT·SUSP·IR 선수는 넣지 않는다.
    keep = 보내지 않을 내 선수 id(재편안으로 데려올 FA, 빈자리 채우기로 내보낼 선수 — 화면의 다른 계획과 겹치지 않게).
    ponytail: 1:1만, 다른 팀 사정(그 팀의 다른 거래)은 모른다."""
    ok = lambda p: p.injuryStatus not in ("OUT", "SUSPENSION") and p.lineupSlot != "IR"
    fits = lambda ros_, out, inn: inn.position not in limits or sum(
        p.position == inn.position for p in ros_ if p is not out) < limits[inn.position]
    base = simulate(mine, sps, slots, today_sp).total
    ideas = []
    for name, their_roster in others:
        theirs = [p for p in their_roster if p.lineupSlot != "IR"]
        for x in (p for p in mine if ok(p) and p.playerId not in keep):
            for y in filter(ok, theirs):
                if not (1 - TRADE_FAIR) * ros(y) <= ros(x) <= ros(y) / (1 - TRADE_FAIR):
                    continue  # 가치가 비슷한 선수끼리만(상대가 손해로 느끼지 않게, 나도 손해 보지 않게)
                if not (fits(my_roster, x, y) and fits(their_roster, y, x)):
                    continue  # 리그 포지션 인원 제한
                g = simulate([p for p in mine if p is not x] + [y], sps, slots, today_sp).total - base
                if g > MIN_GAIN:
                    ideas.append((g, x, y, name))
    ideas.sort(key=lambda t: t[0], reverse=True)
    out, used = [], set()
    for t in ideas:  # 같은 선수가 여러 안에 겹치지 않게
        if t[1].playerId not in used and t[2].playerId not in used:
            out.append(t)
            used |= {t[1].playerId, t[2].playerId}
    return out[:n]


IR_OK = ("OUT", "SUSPENSION")  # IR 칸에 둘 수 있는 상태(예전 안내와 같은 기준)


def ir_want(roster, ir_slots):
    """IR 칸에 둘 선수 id: 오래 빠질(복귀 늦은) OUT부터, 복귀일이 같으면 지금 IR에 있는 선수 그대로"""
    hurt = sorted((p for p in roster if p.injuryStatus in IR_OK), key=lambda p: (-p.back_sp, p.lineupSlot != "IR"))
    return {p.playerId for p in hurt[:ir_slots]}


def ir_plan(roster, ir_slots, drops=(), cut=None):
    """IR 칸 관리 [(선수, 할 일, 이유)], 할 일 있는 줄 먼저.
    IR에는 오래 빠질(복귀 늦은) OUT 선수부터 둔다(벤치 자리를 오래 차지하니까). 복귀일이 같으면 지금 IR에 있는 선수를 그대로(괜히 바꾸지 않게).
    IR 자리가 모자라 벤치에 남는 OUT 선수는 재편안이 방출하라고 했으면(drops) 방출, 아니면 기다리기.
    cut = {복귀한 IR 선수 id: 그 선수를 빼려면 방출할 선수}(로스터가 꽉 찼을 때, analyze가 고름)"""
    want, cut = ir_want(roster, ir_slots), cut or {}
    rows = []
    for p in roster:
        if p.lineupSlot == "IR" and p.injuryStatus not in IR_OK:
            rows.append((p, "IR에서 빼기", f"복귀함. 자리가 없어 {cut[p.playerId].name} 방출하고 빼기" if p.playerId in cut
                         else "복귀함 · 안 빼면 영입 불가"))
        elif p.lineupSlot == "IR" and p.playerId not in want:
            rows.append((p, "IR에서 빼기", "더 오래 빠질 선수에게 자리 양보"))
        elif p.lineupSlot == "IR":
            rows.append((p, "IR 유지", ""))
        elif p.playerId in want:
            rows.append((p, "IR에 넣기", "방출 없이 로스터 자리 1개 생김"))
        elif p.injuryStatus in IR_OK:
            rows.append((p, "방출", "IR 자리 없음 → 위 할 일대로 방출") if p.playerId in drops
                        else (p, "벤치에서 기다리기", "IR 자리 없음, 좋은 선수라 기다리기"))
    order = {"IR에서 빼기": 0, "IR에 넣기": 1, "방출": 2, "벤치에서 기다리기": 3, "IR 유지": 4}
    return sorted(rows, key=lambda r: order[r[1]])


def analyze(roster, opp_roster, fas, slots, limits, ir_slots, today_sp, week_end, final_sp, scores=(0, 0), acq=None, others=(), bench=None):
    """bench = 벤치 칸 수(None이면 로스터 자리 제한을 따지지 않음). scores = 이번 매치업 현재 점수 (나, 상대).
    acq = 영입 한도 NS(limit 매치업당 한도(-1이면 무제한), used 이번 매치업에 쓴 횟수, next_start 다음 매치업 시작 날짜)"""
    acq = acq or NS(limit=-1, used=0, next_start=None)
    left = max(0, acq.limit - acq.used) if acq.limit > 0 else None  # 이번 매치업에 남은 영입 횟수(None=무제한)
    # 이 리그는 로스터가 그날 첫 NBA 경기에 잠긴다(rosterLocktimeType FIRSTGAME_SCORINGPERIOD, 2026-11-18 확인).
    # 첫 경기가 이미 시작했으면 지금 영입해도 내일부터 뛰므로 영입 계산은 내일부터
    add_sp = today_sp + bool(getattr(acq, "locked", False))
    start = add_sp if add_sp <= final_sp else today_sp
    # 재편안은 이번 매치업 남은 영입 횟수만큼만(사용자 2026-11-24: 매주 확인하니 다음 주·그다음 주 추천은 필요 없음)
    week_of = [0] * (MOVES if left is None else min(MOVES, left))
    fas = [f for f in fas if f.injuryStatus not in ("OUT", "SUSPENSION")]  # 영입 한도가 귀해서 지금 못 뛰는 FA는 추천하지 않는다
    active = [p for p in roster if p.lineupSlot != "IR"]
    sps = range(start, min(start + WINDOW, final_sp + 1))
    week = range(today_sp, min(week_end, final_sp) + 1)
    # 복귀했는데 아직 IR에 있는 선수는 빼서 쓸 선수로 계산한다. IR 밖 자리(선발+벤치)가 모자라면
    # 이번 매치업 점수(빈자리 채우기 포함)가 가장 높게 남는 선수를 방출(사용자 2026-11-28: 복귀 선수 반영이 안 돼 누굴 내보낼지 모름).
    # 후보는 장기 가치 하위 4명, 같으면 가치 낮은 선수. 2026-12-03: 21일 일정 기준이었을 땐 NBA컵으로 일정이 빈 Reaves(37점)를 고르거나,
    # 단기 영입 자리(Washington)를 써 버려 이번 주 승률 53%. 이번 주 경기가 끝난 Naz Reid를 내보내면 85%
    back = [p for p in roster if p.lineupSlot == "IR" and p.injuryStatus not in IR_OK]
    active += back
    cut, want = {}, ir_want(roster, ir_slots)
    s_fas0 = [f for f in fas if not f.waiver]

    def week_pts(d):
        act = [p for p in active if p is not d]
        s = stream_plan(act, [p for p in roster if p is not d], s_fas0, range(add_sp, week.stop), slots, today_sp, limits,
                        ACQ_LIMIT if left is None else left)
        return round(simulate(act, week, slots, today_sp).total + s.total - s.base), -ros(d)
    for b in back[:max(0, len(roster) - len(want) - len(slots) - bench)] if bench is not None else ():
        d = max(sorted((p for p in active if p not in back and p.playerId not in want), key=ros)[:4], key=week_pts)
        cut[b.playerId] = d
        active.remove(d)
    roster = [p for p in roster if all(p is not d for d in cut.values())]
    base = simulate(active, sps, slots, today_sp)
    wrank = getattr(acq, "wrank", 1)  # 내 웨이버 순위(1이 가장 먼저)
    adds = rank_adds(active, roster, fas, sps, slots, today_sp, limits)
    moves, after, alts = plan_moves(active, roster, fas, sps, slots, today_sp, limits, adds, n=len(week_of), wrank=wrank)
    # 포지션: 재편안이 인원을 늘리면 부족, 줄이면 과다였던 것. 보강 효과 = 그 포지션 FA 최선 영입의 순증가
    pos = [NS(x=x, before=[p for p in active if x in p.eligibleSlots], after=[p for p in after if x in p.eligibleSlots],
              best=next((t for t in adds if x in t[0].eligibleSlots), None)) for x in BASE if x in slots]
    idle = (len(slots) * len(sps) - sum(base.starts.values())) / max(1, len(sps))
    opp_active = [p for p in opp_roster if p.lineupSlot != "IR"]
    me_w = simulate(active, week, slots, today_sp)
    # 이번 주 빈자리 채우기: 재편안 중 이번 주에 할 교체를 먼저 반영한 로스터로, 남는 영입 횟수만 쓴다
    # (같은 영입 횟수·같은 방출 선수를 두 계획이 따로 쓰지 않게. 무제한 리그는 한도 기본값만큼)
    now = [m for m, w in zip(moves, week_of) if w == 0]
    gone, came = {m[1].playerId for m in now}, [m[0] for m in now]
    s_active = [p for p in active if p.playerId not in gone] + came
    s_roster = [p for p in roster if p.playerId not in gone] + came
    s_fas = [f for f in fas if all(f is not c for c in came)]
    n_acq = max(0, (ACQ_LIMIT if left is None else left) - len(now))
    keep = {p.playerId for p in came}
    s_week = range(add_sp, week.stop)
    stream = stream_plan(s_active, s_roster, s_fas, s_week, slots, today_sp, limits, n_acq, keep=keep)
    stream.now = len(now)
    if not stream.moves and n_acq and not stream.spots:  # 내보낼 만한 선수가 없을 때: 가장 약한 1명의 자리를 쓰면 얼마나 오르는지 참고로만
        stream.alt = stream_plan(s_active, s_roster, s_fas, s_week, slots, today_sp, limits, n_acq, force=True, keep=keep)
    opp_w = simulate(opp_active, week, slots, today_sp) if opp_active else None
    win = diff = sd = None
    if opp_w:  # 승률: 현재 점수 + 남은 예상, 남은 선발 경기의 흔들림과 추정 오차로 정규분포 근사
        diff = scores[0] + me_w.total - scores[1] - opp_w.total
        sd = (spread(ZERO, me_w, active) ** 2 + spread(ZERO, opp_w, opp_active) ** 2) ** .5
        win = prob_above(diff, sd)

    acts = []  # 재편안 말고 함께 챙길 것(IR은 ir_plan이 따로)
    if win is not None and win < .5 and left != 0:  # 이번 매치업에 영입이 남아 있을 때만
        wk = rank_adds(active, roster, [f for f in fas if not f.waiver], week, slots, today_sp, limits, min_gain=0)[:1]
        if wk and (not moves or wk[0][0] is not moves[0][0]):
            new = prob_above(diff + wk[0][2], sd)
            if new - win >= .1:  # 승률이 10%p 이상 오를 때만 1순위를 미루라고 권한다
                acts.append(f"이번 매치업 승률 {win:.0%} → {new:.0%}: {wk[0][1].name} 방출 → {wk[0][0].name} 영입(+{wk[0][2]:.0f}점)"
                            + (" · 대신 길게 쓸 교체 1번 건너뛰기" if left is not None and left <= len(now) else ""))  # 영입 횟수가 모자랄 때만
    return NS(slots=slots, days=len(sps), sps=sps, base=base, new=simulate(after, sps, slots, today_sp),
              moves=moves, adds=adds, pos=pos, idle=idle, acts=acts, me_w=me_w, opp_w=opp_w,
              roster=roster, cands=sorted(fas, key=ros, reverse=True)[:40], today_sp=today_sp, limits=limits,
              win=win, me_sd=spread(ZERO, me_w, active), opp_sd=spread(ZERO, opp_w, opp_active) if opp_w else 0,
              active=active, acq=acq, left=left, week_of=week_of, alts=alts, wrank=wrank, stream=stream, week_end=week_end, week=week,
              # IR '방출'은 이번 주에 실제로 할 교체(재편안 이번 주·빈자리 채우기)의 방출 선수만(다음 주 교체를 지금 하라고 하지 않게)
              ir=ir_plan(roster, ir_slots, drops={m[1].playerId for m in now} | {m[1].playerId for m in stream.moves}, cut=cut),
              ir_slots=ir_slots, cut=cut, add_sp=add_sp,
              trades=trade_ideas(after, [p for p in roster if p.lineupSlot == "IR"] + after, others, sps, slots, today_sp, limits,
                                 keep={m[0].playerId for m in moves} | {m[1].playerId for m in stream.moves}))


def plan_data(a, info=lambda p: ""):
    """브라우저 재편안 계산(PLAN_JS)에 넘길 숫자. 이름·info는 HTML 이스케이프된 상태로 넣는다"""
    pack = lambda p: {"id": str(p.playerId), "n": html.escape(p.name), "pos": p.position, "info": info(p),
                      "elig": [s for s in dict.fromkeys(p.eligibleSlots) if s in a.slots], "ros": ros(p), "sd": p.sd, "se": p.se,
                      "p": claim_p(p, a.wrank), "w": bool(p.waiver),
                      "val": [game_value(p, sp, a.today_sp) for sp in a.sps]}
    return {"slots": list(a.slots), "days": len(a.sps), "n": len(a.week_of),"min": MIN_GAIN, "minc": MIN_CONF, "wr": a.wrank, "limits": a.limits, "my": [pack(p) for p in a.active],
            "ir": [{"id": str(p.playerId), "pos": p.position} for p in a.roster if p.lineupSlot == "IR" and p not in a.active],
            "fa": [pack(p) for p in a.cands]}


# rank_adds·plan_moves를 그대로 옮긴 것. 알약 ×로 뺀 FA를 제외하고 재편안을 다시 계산해 그린다(check.py가 파이썬과 결과 비교)
PLAN_JS = r"""
D.roster = D.my.concat(D.ir);
const cdf = z => { const t = 1 / (1 + .3275911 * Math.abs(z) / Math.SQRT2),
  y = 1 - ((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - .284496736) * t + .254829592) * t * Math.exp(-z * z / 2);
  return z >= 0 ? (1 + y) / 2 : (1 - y) / 2; };
const above = (m, s) => s > 0 ? cdf(m / s) : +(m > 0);
// 하루 뛰는 선수가 31명 미만이라는 가정(비트 연산). 실제로는 로스터 12~13명 + FA 1명
function lineup(c, S) {  // 점수와 배치(선발 횟수가 필요할 때만: 확실도 계산용)
  if (c.length > 30) throw new Error("하루에 뛰는 선수가 31명 이상");
  const m = S.length + 1, memo = new Map();
  const f = (i, u) => {
    if (i === S.length) return [0, []];
    const k = u * m + i;
    if (memo.has(k)) return memo.get(k);
    const [s, r] = f(i + 1, u); let b = [s, [-1, ...r]];
    c.forEach(([v, e], j) => { if (!(u >> j & 1) && e.includes(S[i])) { const [s2, r2] = f(i + 1, u | 1 << j); if (s2 + v > b[0]) b = [s2 + v, [j, ...r2]]; } });
    memo.set(k, b); return b;
  };
  return f(0, 0);
}
function score(c, S) {  // 점수만(배치 배열을 안 만들어 빠름). 값은 lineup()과 같은 순서로 더해 똑같다
  if (c.length > 30) throw new Error("하루에 뛰는 선수가 31명 이상");
  const m = S.length + 1, memo = new Map();
  const f = (i, u) => {
    if (i === S.length) return 0;
    const k = u * m + i;
    let b = memo.get(k);
    if (b !== undefined) return b;
    b = f(i + 1, u);
    for (let j = 0; j < c.length; j++)
      if (!(u >> j & 1) && c[j][1].includes(S[i])) { const s = f(i + 1, u | 1 << j) + c[j][0]; if (s > b) b = s; }
    memo.set(k, b); return b;
  };
  return f(0, 0);
}
const cache = new Map();  // 같은 날 같은 선수 조합의 점수는 한 번만 계산(폰에서 × 다시 계산을 빠르게)
function total(R) {
  let t = 0;
  for (let d = 0; d < D.days; d++) {
    const p = R.filter(x => x.val[d] > 0), k = d + "|" + p.map(x => x.id).sort().join();
    let s = cache.get(k);
    if (s === undefined) { s = score(p.map(x => [x.val[d], x.elig]), D.slots); cache.set(k, s); }
    t += s;
  }
  return t;
}
function sim(R) {
  let total = 0; const st = {};
  for (let d = 0; d < D.days; d++) {
    const p = R.filter(x => x.val[d] > 0), [s, a] = lineup(p.map(x => [x.val[d], x.elig]), D.slots);
    total += s; a.forEach(j => { if (j >= 0) st[p[j].id] = (st[p[j].id] || 0) + 1; });
  }
  return { total, st };
}
function spread(b, a, P) {
  let v = 0;
  for (const p of P) { const d = (a.st[p.id] || 0) - (b.st[p.id] || 0); v += Math.abs(d) * p.sd ** 2 + (d * p.se) ** 2; }
  return Math.sqrt(v);
}
function rank(A, R, F) {  // FA마다 가장 좋은 방출 상대와 순증가, 순증가 큰 순(확실도는 plan에서)
  const bt = total(A), out = [];
  for (const fa of F.slice(0, 30)) {
    let best = null;
    for (const d of A.filter(p => p.ros < fa.ros).sort((x, y) => x.ros - y.ros).slice(0, 4)) {
      const L = D.limits[fa.pos];
      if (L !== undefined && R.filter(p => p !== d && p.pos === fa.pos).length >= L) continue;
      const g = total(A.filter(p => p !== d).concat([fa])) - bt;
      if (!best || g > best.g) best = { fa, d, g };
    }
    if (best && best.g > D.min) out.push(best);
  }
  return out.sort((x, y) => y.g - x.g);
}
const byId = Object.fromEntries(D.my.concat(D.fa).map(p => [p.id, p]));
function plan(ex) {
  if (!ex.size && D.init)  // 처음 화면은 리포트를 만들 때(파이썬) 계산해 둔 재편안 → 폰에서 열자마자 보인다
    return { moves: D.init.moves.map(([f, d, g, c, alt]) => ({ fa: byId[f], d: byId[d], g, c,
      alt: alt && { fa: byId[alt[0]], d: byId[alt[1]], g: alt[2] } })), base: D.init.base, after: D.init.after };
  let A = D.my.slice(), R = D.roster.slice(), F = D.fa.filter(f => !ex.has(f.id));
  const moves = [];
  for (let i = 0; i < D.n; i++) {
    const sa = sim(A);
    let m = null;  // 확실도가 D.minc 이상인 첫 교체. 웨이버(못 데려올 수 있음)면 바로 영입 가능한 대안도 찾는다
    for (const x of rank(A, R, F)) {
      x.c = above(x.g, spread(sa, sim(A.filter(p => p !== x.d).concat([x.fa])), A.concat([x.fa])));  // 선발 횟수 변화로 확실도
      if (x.c < D.minc) continue;
      if (!m) { m = x; if (x.fa.p === 1) break; }
      else if (!x.fa.w) { m.alt = x; break; }
    }
    if (!m) break;
    const after = A.filter(p => p !== m.d).concat([m.fa]);
    moves.push(m);
    A = after; R = R.filter(p => p !== m.d).concat([m.fa]); F = F.filter(p => p !== m.fa && !(m.fa.w && p.w));  // 웨이버는 재편안에 한 명만
  }
  return { moves, base: total(D.my), after: total(A) };
}
if (typeof document !== "undefined") {
  const ex = new Set(), $ = s => document.querySelector(s);
  const card = (l, p, c) => `<div class=${c}><small>${l}</small><b>${p.n}</b><small>${p.info}</small></div>`;
  const wv = m => !m.fa.w ? "" : "<small class=wv>" + (m.fa.p < 1 ? `웨이버 ${D.wr}순위 → 영입 확률 약 ${Math.round(m.fa.p * 100)}%(가정). 실패하면 ` +
    (m.alt ? `${m.alt.d.n} 방출 → ${m.alt.fa.n} 영입(+${m.alt.g.toFixed(0)}점)` : "그대로 두기") : "웨이버 1순위 → 신청 시 영입") + "</small>";
  const draw = () => {
    const P = plan(ex), M = P.moves;
    $("#pills").innerHTML = M.map((m, i) => `<li class=pill><span>${i + 1}</span>${m.fa.n}` +
      `<button type=button data-id="${m.fa.id}" aria-label="${m.fa.n} 빼기">×</button></li>`).join("");
    $("#excluded").innerHTML = ex.size ? "뺀 선수: " + D.fa.filter(f => ex.has(f.id)).map(f => f.n).join(", ") : "";
    $("#plan").innerHTML = !M.length ? (!D.n ? "<p class=lead>이번 주 영입 소진</p>" : ex.size ?"<p class=lead>남은 후보 없음 (새로고침 시 원래대로)</p>" : "<p class=lead>바꿀 FA 없음 → 그대로 유지</p>") :
      `<p class=now>${D.now}: <b>${M[0].d.n}</b> 방출 → <b class=hl>${M[0].fa.n}</b> ${M[0].fa.w ? "웨이버 신청" : "영입"}${D.due || ""}</p>` +
      `<p class=lead>${D.days}일 선발 점수 <b>${P.base.toFixed(0)}</b> → <b>${P.after.toFixed(0)}</b>점${M.some(m => m.fa.w) ? "(웨이버 성공 시)" : ""}</p>` +
      "<ol class=moves>" + M.map((m, i) => `<li><span class=when>${D.when[i]}</span><div class=pair>${card("방출", m.d, "out")}` +
        `<span class=arrow>→</span>${card("영입", m.fa, "in")}</div><span class=gain>+${m.g.toFixed(0)}` +
        `<small>확실 ${Math.round(m.c * 100)}%</small></span>${wv(m)}</li>`).join("") + "</ol>";
  };
  let busy = false;
  $("#pills").addEventListener("click", e => {
    const b = e.target.closest("button");
    if (!b || busy) return;  // 계산 중 연속으로 누르면 무시(계산이 겹쳐 폰이 멈추지 않게)
    busy = true;
    ex.add(b.dataset.id); b.closest("li").remove();  // 누르자마자 반응을 보여 주고 계산은 그다음
    $("#plan").innerHTML = "<p class=lead>다시 계산 중…</p>";
    setTimeout(() => {
      try { draw(); $("#pills button")?.focus(); }
      catch (err) { $("#plan").innerHTML = "<p class=lead>계산 오류 → 새로고침</p>"; }
      busy = false;
    }, 30);
  });
  draw();
}
if (typeof module !== "undefined") module.exports = { plan };
"""


# 새 리포트 확인 버튼: 게시된 리포트가 이 화면보다 새것이면 다시 불러오고, 아니면 이유를 알려 준다(별도 <script>라 재편안 계산이 실패해도 동작)
UPD_JS = r"""
// '지금 새로 만들기': 저장소 주인이 이 제목으로 이슈를 열면 report.yml이 리포트를 새로 만든다(로그인은 GitHub가 확인, 페이지에 열쇠 없음)
const MAKE = "https://github.com/hong3007/espn-fantasy/issues/new?title=" + encodeURIComponent("새 리포트 만들기") +
  "&body=" + encodeURIComponent("아래 제출 버튼(Submit new issue)만 누르면 1~2분 뒤 리포트가 새로 올라와요. 이 이슈는 자동으로 닫혀요.");
function ago(ms) {  // 최근 업데이트가 얼마 전인지
  const m = Math.floor(ms / 6e4);
  return m < 1 ? "방금" : m < 60 ? m + "분 전" : m < 1440 ? Math.floor(m / 60) + "시간 " + (m % 60) + "분 전" : Math.floor(m / 1440) + "일 전";
}
if (typeof document !== "undefined") {
  const g = Date.parse(document.querySelector("meta[name=generated]").getAttribute("content"));
  document.querySelector("#ago").textContent = "(" + ago(Date.now() - g) + ")";
}
if (typeof document !== "undefined" && location.protocol.startsWith("http")) {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});  // 앱 설치(홈 화면) 조건
  const btn = document.querySelector("#upd"), msg = document.querySelector("#updmsg");
  const gen = Date.parse(document.querySelector("meta[name=generated]").getAttribute("content"));
  const mk = '<a class=mk href="' + MAKE + '" target=_blank rel=noopener>지금 새로 만들기</a>';
  const stale = () => (Date.now() - gen) / 36e5 > 4;
  const newer = async () => {  // 게시된 리포트가 이 화면보다 새것인가
    const t = await (await fetch(location.href.split("#")[0], { cache: "no-store" })).text();
    const m = t.match(/name=generated content="([^"]+)"/);
    return !!m && Date.parse(m[1]) > gen;
  };
  let polling = 0;
  const poll = async () => {  // '지금 새로 만들기'를 누른 뒤 15초마다 확인해 새 리포트가 올라오면 바로 바꾼다(최대 6분)
    if (polling) return;
    polling = Date.now();
    msg.textContent = "GitHub에서 제출 → 1~2분 뒤 새 리포트로 자동 전환…";
    while (Date.now() - polling < 6 * 60e3) {
      await new Promise(r => setTimeout(r, 15e3));
      try { if (await newer()) { location.reload(); return; } } catch (err) {}
    }
    polling = 0;
    msg.innerHTML = "새 리포트 아직 없음 · GitHub 제출 여부 확인 " + mk;
  };
  btn.hidden = false;
  if (stale()) msg.innerHTML = "4시간 넘게 새 리포트 없음 · GitHub 자동 실행(매시간) 지연·누락 추정 " + mk;
  msg.addEventListener("click", e => { if (e.target.closest("a.mk")) poll(); });
  document.addEventListener("visibilitychange", async () => {  // GitHub 탭에서 돌아오면 바로 한 번 확인
    if (polling && !document.hidden) try { if (await newer()) location.reload(); } catch (err) {}
  });
  btn.addEventListener("click", async () => {
    btn.disabled = true; msg.textContent = "확인하는 중…";
    try {
      if (await newer()) { location.reload(); return; }
      msg.innerHTML = (stale() ? "새 리포트 아직 없음 · 자동 실행 지연 가능 "
                               : "이미 최신 · 매시간 자동 갱신(GitHub 사정으로 지연 가능) · 바로 필요하면 ") + mk;
    } catch (err) { msg.textContent = "확인 실패 → 인터넷 연결 확인"; }
    btn.disabled = false;
  });
}
if (typeof module !== "undefined") module.exports = { ago };
"""


CSS = """
:root{color-scheme:light dark;--bg:#F1F3F6;--surface:#FFF;--ink:#17202B;--muted:#5A6575;--line:#DCE1E8;
--ball:#C2500E;--on-ball:#fff;--good:#14804D;--bad:#B4382F;--spare:#2B6797;--wood:#D6A262;--plank:#CB9654;--court:#FFF4E2;--on-wood:#2B1B0C;
--num:Bahnschrift,"DIN Alternate","Arial Narrow",system-ui,sans-serif;--text:"Malgun Gothic","Apple SD Gothic Neo",system-ui,sans-serif}
@media (prefers-color-scheme:dark){:root{--bg:#13171D;--surface:#1B212A;--ink:#E6EAF0;--muted:#9BA6B5;--line:#2D3541;
--good:#4CC48A;--bad:#E27D74;--spare:#86BAE6;--wood:#6B4A2A;--plank:#624325;--court:#E9D5B4;--on-wood:#F7E9D3;--ball:#F0853A;--on-ball:#13171D}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 var(--text);word-break:keep-all;overflow-wrap:anywhere}
main{max-width:980px;margin:0 auto;padding:20px 16px 56px}
p{margin:0}
.top{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.logo{width:44px;height:44px}
h1{font:700 1.6rem/1.15 var(--num);margin:0}
.meta{color:var(--muted);font-size:.9rem;display:flex;gap:12px;flex-wrap:wrap}
.date{margin-left:auto;color:var(--muted);font-size:.85rem}
.date b{color:var(--ink);font-weight:600}
#upd{margin-left:6px;min-height:44px;padding:0 14px;border:1px solid var(--line);border-radius:999px;background:var(--surface);color:var(--ink);font:inherit;font-size:.85rem;cursor:pointer}
#upd:focus-visible{outline:2px solid var(--ball);outline-offset:2px}
#upd:disabled{opacity:.6}
#updmsg:empty{display:none}
#updmsg{margin:6px 0 0}
#updmsg a{color:var(--ink)}
h2{font-size:1.1rem;margin:40px 0 10px}
.todo{margin:0;padding-left:22px}
.todo li{margin:8px 0}
summary{cursor:pointer;margin-top:28px}
summary h2{display:inline;margin:0}
details[open]>summary{margin-bottom:10px}
.lead{margin-bottom:12px}
.lead b{font:700 1.15em var(--num)}
.note{color:var(--muted);font-size:.82rem;margin-top:8px}
.moves{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.moves li{display:grid;grid-template-columns:70px 1fr 112px;gap:12px;align-items:center;background:var(--surface);
border:1px solid var(--line);border-left:4px solid var(--ball);border-radius:8px;padding:12px 16px}
.when{font:600 .9rem var(--num);color:var(--muted)}
.when small{display:block;font:400 .72rem var(--text)}
.now{font-size:1.15rem;font-weight:600;margin-bottom:6px}
.now .hl{color:var(--ball)}
.pair{display:grid;grid-template-columns:1fr auto 1fr;gap:12px;align-items:center;min-width:0}
.pair small{display:block;color:var(--muted);font-size:.75rem}
.pair b{display:block;font-size:1.02rem}
.out b{color:var(--muted)} .in b{color:var(--ball)}
.arrow{font:700 1.3rem var(--num);color:var(--muted)}
.gain{font:700 1.5rem var(--num);color:var(--good);text-align:right}
.moves .gain small{display:block;font:400 .72rem var(--text);color:var(--muted);text-align:right}
.wv{grid-column:1/-1;font-size:.8rem}
.quota{background:var(--surface);border:1px solid var(--line);border-left:5px solid var(--good);border-radius:8px;padding:10px 14px;margin:20px 0 12px}
.quota.zero{border-left-color:var(--bad)}
.q-main{margin:0;font-weight:600}
.q-main b{font:700 1.4rem var(--num);color:var(--good)}
.quota.zero .q-main b{color:var(--bad)}
.q-main span{font-weight:400;font-size:.88rem;color:var(--muted)}
.q-sub{margin:4px 0 0;font-size:.92rem}
.pills{list-style:none;padding:0;margin:0 0 6px;display:flex;flex-wrap:wrap;gap:8px}
.pill{display:flex;align-items:center;gap:6px;background:var(--surface);border:1px solid var(--line);border-radius:999px;
padding:4px 5px 4px 12px;font-weight:600}
.pill span{font:700 .85rem var(--num);color:var(--ball)}
.pill button{border:0;background:var(--line);color:var(--ink);width:44px;height:44px;border-radius:50%;cursor:pointer;font-size:1rem;line-height:1}
.pill button:focus-visible{outline:2px solid var(--ball);outline-offset:2px}
#excluded:empty{display:none}
.extra{margin:10px 0 0;padding-left:20px;font-size:.9rem}
.board{display:grid;grid-template-columns:repeat(5,1fr);border:3px solid var(--court);border-radius:12px;overflow:hidden;
background:repeating-linear-gradient(90deg,var(--wood) 0 46px,var(--plank) 46px 48px);color:var(--on-wood)}
.col{padding:14px 10px 16px;min-width:0}
.col+.col{border-left:2px solid var(--court)}
.pos{font:700 1.7rem/1 var(--num)}
.count{margin:6px 0}
.count b{font:700 1.3rem var(--num)}
.to{font-weight:700;color:var(--on-wood)}
.chips{list-style:none;padding:0;margin:10px 0 0;display:flex;flex-direction:column;gap:5px}
.chip{background:#FFFCF6;color:#1E1914;border-radius:999px;padding:3px 10px;font-size:.84rem;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis;box-shadow:0 1px 0 rgba(43,27,12,.35)}
.chip.main{font-weight:700}
.chip.in{background:var(--ball);color:var(--on-ball);font-weight:700}
.chip.out{text-decoration:line-through;opacity:.6}
.open{font-size:.8rem;margin-top:10px}
.tag{display:inline-block;font-size:.75rem;line-height:1.5;padding:0 8px;border-radius:999px;border:1px solid currentColor;color:var(--muted);white-space:nowrap}
.board .tag{color:var(--on-wood)}
.tag.short{background:var(--ball);border-color:var(--ball);color:var(--on-ball)}
.tag.spare{background:var(--spare);border-color:var(--spare);color:var(--bg)}
.tag.out{color:var(--bad)}
.sum{margin-top:20px}
.days{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:8px}
.day{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.day.today{border-left:4px solid var(--ball)}
.dh{font:700 .95rem var(--num);margin-bottom:6px}
.lu{list-style:none;margin:0;padding:0;font-size:.85rem}
.lu li{display:grid;grid-template-columns:34px 1fr;gap:6px;padding:2px 0}
.lu span{color:var(--muted);font:600 .8rem var(--num)}
.lu .be{border-top:1px solid var(--line);margin-top:4px;padding-top:4px;color:var(--muted)}
.sum .quota{margin:8px 0 0}
.score{display:grid;grid-template-columns:1fr auto 1fr;gap:12px;align-items:center;background:var(--surface);
border:1px solid var(--line);border-radius:8px;padding:18px 16px;text-align:center}
.team{font-weight:600}
.final{font:700 2.6rem/1.1 var(--num);margin:4px 0}
.win .final{color:var(--ball)}
.vs{color:var(--muted);font-size:.8rem}
.pct{font:700 1.4rem var(--num);color:var(--ink)}
.small{color:var(--muted);font-size:.8rem}
.rows{list-style:none;margin:0;padding:0;background:var(--surface);border:1px solid var(--line);border-radius:8px}
.row{display:grid;grid-template-columns:1fr 70px 84px 108px;gap:10px;align-items:center;padding:10px 14px;border-top:1px solid var(--line)}
.row:first-child{border-top:0}
.row.head{color:var(--muted);font-size:.75rem;padding:7px 14px}
.row.head span:not(:first-child){text-align:right}
.who{min-width:0}
.who small{display:block;color:var(--muted);font-size:.78rem}
.n{font:600 1.05rem var(--num);text-align:right}
.n small{display:block;font:400 .72rem var(--text);color:var(--muted)}
.n.gain{font-size:1.15rem}
.std .row{grid-template-columns:28px 1fr 72px 64px}
.std .row.me{border-left:4px solid var(--ball);font-weight:700}
.method{color:var(--muted);font-size:.85rem;padding-left:20px}
@media (max-width:640px){
h2{margin-top:28px}
.board{grid-template-columns:1fr;background:var(--wood)}
.col{display:grid;grid-template-columns:58px 1fr;column-gap:10px;align-items:start}
.col+.col{border-left:0;border-top:2px solid var(--court)}
.pos{grid-row:1/5}
.chips{flex-direction:row;flex-wrap:wrap;margin-top:6px}
.open{margin-top:6px}
.moves li{grid-template-columns:1fr 92px}
.pair{grid-template-columns:1fr;gap:4px}
.arrow{display:none}
.when{grid-column:1/-1}
.row{grid-template-columns:1fr 44px 48px 64px;gap:8px;padding:10px 12px}
.std .row{grid-template-columns:24px 1fr 60px 56px}
.final{font-size:2rem}}
"""


def render(league_name, standings, me, box, opp, a):
    e = lambda s: html.escape(str(s))
    poss = lambda p: " ".join(x for x in BASE if x in p.eligibleSlots)
    tag = lambda text, kind="": f'<span class="tag {kind}">{e(text)}</span>'
    season = lambda avg, gp: f"{avg:.1f}점({gp}경기)" if gp else "기록 없음"
    surname = lambda p: e(p.name.split(" ", 1)[-1])
    fold = lambda title, body: f"<details><summary><h2>{title}</h2></summary>{body}</details>\n"
    swap = {d.playerId: f for f, d, *_ in a.moves}  # 방출 선수 → 그 자리에 영입할 선수
    ins, outs = {f.playerId for f in swap.values()}, set(swap)

    def status(p):
        s = STATUS.get(p.injuryStatus, "" if p.injuryStatus in (None, "ACTIVE", "NORMAL") else p.injuryStatus)
        return "".join(tag(x, "out") for x in (s, "웨이버" if p.waiver else "") if x)

    def who(p, detail=True):
        info = (f"<small>올 시즌 {season(p.avg_points, p.gp)}, 작년 {season(p.last_avg, p.last_gp)}, "
                f"ESPN 예상 {p.projected_avg_points:.1f}점, 출전율 {p.dur:.0%}</small>") if detail else ""
        return f"<div class=who><b>{e(p.name)}</b><small>{poss(p)} {e(p.proTeam)}</small>{info}</div>"

    # 재편안: 브라우저에서 PLAN_JS가 그린다(알약 × → 그 선수를 빼고 다시 계산)
    data = plan_data(a, info=lambda p: f"{poss(p)} {e(p.proTeam)} {status(p)}")
    data["when"] = ["이번 주"] * len(a.week_of) if a.acq.limit > 0 else [f"{i}순위" for i in range(1, 11)]
    data["now"] = "이번 주" if a.acq.limit > 0 else "지금"
    n0 = a.acq.next_start
    t0 = getattr(a.acq, "first", {}).get(getattr(a, "add_sp", a.today_sp))
    data["due"] = f" · 마감 한국 {t0.month}/{t0.day} {t0.hour}:{t0.minute:02d}" if t0 else ""  # × 다시 계산 때도 같은 마감
    mv = lambda t: [str(t[0].playerId), str(t[1].playerId), t[2], t[3]]
    data["init"] = {"moves": [mv(m) + [alt and mv(alt)] for m, alt in zip(a.moves, a.alts)],  # 첫 화면은 계산 없이
                    "base": a.base.total, "after": a.new.total}
    script = "const D=" + json.dumps(data, ensure_ascii=False).replace("<", "\\u003c") + ";" + PLAN_JS  # <!--·</script 조합이 스크립트를 끊지 않게
    note = ""
    quota = ""  # 영입 한도 안내: 재편안 바로 위에 크게(남은 횟수가 0이면 빨간색)
    if a.acq.limit > 0:
        sub = "소진 · " if a.left == 0 else ""
        sub += (f"{n0.month}/{n0.day}(월) 오후(한국) 초기화" if n0 else "월요일 오후(한국)에 초기화")  # 다음 주 한도는 경기 있는 날 수라 다를 수 있음
        if a.acq.used > a.acq.limit:
            sub += " · ESPN 기록상 한도 초과 영입 → 실제 한도 확인 필요"
        quota = (f'<div class="quota{" zero" if a.left == 0 else ""}"><p class=q-main>영입 <b>{a.left}회 남음</b> '
                 f'<span>({a.acq.used}회 사용 / 한도 {a.acq.limit}회)</span></p><p class=q-sub>{e(sub)}</p></div>')
    note += "웨이버 결과 후 새로 만들면 더 정확"

    # 이번 매치업 빈자리 채우기: 선발 자리가 비는 날에 경기가 있는 FA를 그날 데려온다(날짜는 미국 기준)
    fmt = lambda t: f"한국 {t.month}/{t.day}({'월화수목금토일'[t.weekday()]}) {t.hour}:{t.minute:02d}" if t else ""

    def kst(sp):  # 그날 첫 NBA 경기 시작(한국 시간) = 로스터 잠금 = 영입 마감
        return fmt(getattr(a.acq, "first", {}).get(sp))

    def after(p, sp):  # 방출할 선수가 sp 전에 남은 경기를 다 뛴 뒤(마지막 경기 시작 + 3시간). 미리 방출하면 그 경기를 잃는다(사용자 2026-12-03)
        ts = [t for k, t in getattr(p, "tips", {}).items() if a.today_sp <= k < sp]
        return f"{fmt(max(ts) + timedelta(hours=3))} 이후" if ts else ""

    def dl(sp):  # 미국 경기일 글자
        d = n0 - timedelta(days=a.week_end + 1 - sp) if n0 else None
        return f"{d.month}/{d.day} {'월화수목금토일'[d.weekday()]}" if d else ("오늘" if sp == a.today_sp else f"{sp - a.today_sp}일 뒤")
    day = lambda sp: dl(sp) + (f"<small>{kst(sp)}까지 영입</small>" if kst(sp) else "")
    card = lambda l, p, c: f"<div class={c}><small>{l}</small><b>{e(p.name)}</b><small>{poss(p)} {e(p.proTeam)} {status(p)}</small></div>"
    st = a.stream
    if st.moves:
        first = f"길게 쓸 교체 {st.now}번 후 · " if st.now else ""
        stream = fold("이번 주 단기 영입", f"<p class=lead>{first}남는 영입 {len(st.moves)}번 사용: "
                  f"<b>{st.base:.0f}</b> → <b>{st.total:.0f}</b>점(+{st.total - st.base:.0f})</p>"
                  "<p class=note>날짜 = 미국 경기일 · 아래 = 한국 시간 영입 마감(그날 첫 경기에 잠김, 늦으면 다음 날부터 출전)</p><ol class=moves>"
                  + "".join(f"<li><span class=when>{day(sp)}{f'<small>{after(d, sp)}</small>' if after(d, sp) else ''}</span><div class=pair>{card('방출', d, 'out')}<span class=arrow aria-hidden=true>→</span>"
                            f"{card('영입', f, 'in')}</div><span class=gain>+{g:.0f}<small>{n}경기 뜀</small></span></li>" for sp, d, f, n, g in st.moves)
                  + "</ol><p class=note>며칠만 쓰고 다시 바꾸는 줄 있음 · 처음 방출한 선수는 안 돌아옴</p>")
    else:  # 할 일이 없으면 칸 자체를 숨긴다(맨 위 '지금 할 일'이 정리)
        alt = getattr(st, "alt", None)
        stream = ""
        if a.left != 0 and alt and alt.moves:
            stream = fold("이번 주 단기 영입", f"<p class=lead>방출할 선수 없음 (가장 약한 {e(alt.moves[0][1].name)}도 FA보다 나음)</p>"
                      f"<p class=note>참고: {e(alt.moves[0][1].name)} 자리 돌려 쓰기(영입 {len(alt.moves)}번) → +{alt.total - alt.base:.0f}점, "
                      "단 그 선수 잃음</p>")
    extra = f"<ul class=extra>{''.join(f'<li>{e(x)}</li>' for x in a.acts)}</ul>" if a.acts else ""
    # IR 관리: 부상 선수가 있을 때만
    ir = ""
    if a.ir:
        back = lambda p: (f"{d.month}/{d.day} 복귀 예정" if (d := getattr(p, "expected_return_date", None)) else "")
        unknown = any(p.injuryStatus in IR_OK and not getattr(p, "expected_return_date", None) for p, _, _ in a.ir)
        keep_ir = [p for p, act, _ in a.ir if act == "IR 유지"]
        ir = fold("IR 관리", f"<p class=note>IR 칸 {a.ir_slots}개 · 복귀가 늦은 OUT부터 IR에"
              + (" · 복귀일 미정은 1주로 계산" if unknown else "") + "</p><ul class=extra>"
              + "".join(f"<li><b>{act}</b> {e(p.name)} <small>{status(p)} {back(p)}</small>{' — ' + why if why else ''}</li>"
                        for p, act, why in a.ir if act != "IR 유지")
              + (f"<li><b>IR 유지</b> {', '.join(e(p.name) for p in keep_ir)}</li>" if keep_ir else "") + "</ul>")

    # 지금 할 일: 흩어진 할 일을 맨 위 한곳에(파이썬이 처음 계산한 안 기준). 같은 일은 한 번만
    irs = {p.playerId: act for p, act, _ in a.ir}
    todo = [(f"<b>{e(a.cut[p.playerId].name)}</b> 방출 → " if p.playerId in a.cut else "")
            + f"<b>{e(p.name)}</b> IR에서 빼기(먼저! 안 하면 영입 불가)" for p, act, _ in a.ir if act == "IR에서 빼기"]
    this_week = [(m, alt) for m, alt, w in zip(a.moves, a.alts, a.week_of) if w == 0]
    merged = {m[1].playerId for m, _ in this_week if irs.get(m[1].playerId) == "IR에 넣기"}  # 방출 대신 IR에 넣고 영입
    todo += [f"<b>{e(p.name)}</b> IR에 넣기" for p, act, _ in a.ir if act == "IR에 넣기" and p.playerId not in merged]
    due = kst(a.add_sp)
    for (f, d, g, c), alt in this_week:
        s = (f"<b>{e(d.name)}</b> IR에 넣고 → <b>{e(f.name)}</b> 영입" if d.playerId in merged
             else f"<b>{e(d.name)}</b> 방출 → <b>{e(f.name)}</b> {'웨이버 신청' if f.waiver else '영입'}")
        s += f" (+{g:.0f}점)"
        if f.waiver:
            s += f" · 실패하면 {e(alt[1].name)} 방출 → {e(alt[0].name)} 영입" if alt else " · 웨이버 결과 후 합류"
        elif due:
            s += f" · 마감 {due}"
        todo.append(s)
    sm = a.stream.moves
    if sm:
        todo += [f"<b>{e(d.name)}</b> 방출 → <b>{e(f.name)}</b> 영입 (이번 매치업 +{g:.0f}점)"
                 + (f" · {after(d, sp)}(그 전 경기는 뛰게 둠)" if after(d, sp) else "") + (f" · 마감 {kst(sp)}" if kst(sp) else "")
                 for sp, d, f, n, g in sm if sp == sm[0][0]]
        if any(m[0] != sm[0][0] for m in sm):
            todo.append("다음 날짜 교체 → 아래 '이번 주 단기 영입'")
    for p in a.active:  # 선발 자리의 DTD: 경기 전에 출전 확인
        if p.injuryStatus == "DAY_TO_DAY" and p.lineupSlot not in ("BE", "IR"):
            nxt = min(map(int, p.schedule), default=None)
            t = getattr(p, "tips", {}).get(nxt)
            todo.append(f"<b>{e(p.name)}</b> DTD: " + (f"한국 {t.month}/{t.day} {t.hour}:{t.minute:02d} " if t else "")
                        + "경기 전 출전 확인, 못 뛰면 벤치와 교체")
    if a.acts:
        todo.append("(선택) " + e(a.acts[0]))
    wait = [f"{e(p.name)}({'IR' if act == 'IR 유지' else 'OUT, 벤치'})" for p, act, _ in a.ir if act in ("IR 유지", "벤치에서 기다리기")]
    foot = ((f"<p class=note>그대로 두기: {', '.join(wait)}</p>" if wait else "")
            + (f"<p class=note>이번 매치업 승률 {a.win:.0%}</p>" if a.win is not None and a.win < .1 and not a.acts else ""))
    todo_html = (f"<h2>지금 할 일</h2><ol class=todo>{''.join(f'<li>{x}</li>' for x in todo) or '<li>할 일 없음 → 그대로 유지</li>'}</ol>"
                 + foot)

    # 트레이드 제안: 재편안(FA 영입)을 다 한 뒤 기준, 친구 팀과 1:1
    if a.trades:
        vs = opp.team_name if opp else None  # 이번 매치업 상대 팀이면 표시
        trade = (f"<p class=lead>길게 쓸 교체 다음 단계 · 가치 비슷한(차이 {TRADE_FAIR:.0%} 이내) 1:1 트레이드, 내 이득 큰 순</p><ol class=moves>"
                 + "".join(f"<li><span class=when>{e(name)}{'<small>이번 주 상대</small>' if name == vs else ''}</span>"
                           f"<div class=pair>{card('보내기', x, 'out')}<span class=arrow aria-hidden=true>⇄</span>"
                           f"{card('받기', y, 'in')}</div><span class=gain>+{g:.0f}<small>{a.days}일 선발 점수</small></span></li>"
                           for g, x, y, name in a.trades)
                 + "</ol><p class=note>가치: "
                 + ", ".join(f"{e(x.name)} {ros(x):.1f} / {e(y.name)} {ros(y):.1f}" for _, x, y, _ in a.trades)
                 + " · 공개 페이지(친구들도 열람 가능)</p>")
    else:
        trade = "<p class=lead>추천할 트레이드 없음</p>"

    # 포지션 구성판: 재편안이 인원을 늘리면 부족했던 것, 줄이면 과다였던 것
    gain = lambda b: b[2] if b else 0
    label = lambda r: (f"{tag('부족', 'short')} → {tag('적정', 'spare')}" if len(r.after) > len(r.before)
                       else f"{tag('과다')} → {tag('적정', 'spare')}" if len(r.after) < len(r.before) else tag("유지"))

    def chips(r):
        out = []
        for p in sorted({p.playerId: p for p in r.before + r.after}.values(), key=lambda p: p.est, reverse=True):
            kind = "in" if p.playerId in ins else "out" if p.playerId in outs else "main" if p.position == r.x else ""
            mark = {"in": "+", "out": "−"}.get(kind, "")
            out.append(f'<li class="chip {kind}">{mark}{e(p.name.split(" ", 1)[-1])}</li>')
        return "".join(out)

    board = "".join(
        f"<div class=col><p class=pos>{r.x}</p>"
        f"<p class=count><b>{len(r.before)}</b>명"
        + (f" <span class=to>→ {len(r.after)}명</span>" if len(r.after) != len(r.before) else "")
        + f"</p><p class=count>{label(r)}</p><ul class=chips>{chips(r)}</ul>"
        + (f"<p class=open>지금 보강 효과 +{gain(r.best):.0f}점 ({surname(r.best[0])})</p>" if r.best
           else "<p class=open>더 나은 FA 없음</p>") + "</div>"
        for r in a.pos)

    # 매치업 선발(퀵라인업): 지금 로스터(IR 칸 제외) 그대로, 남은 날마다 최적 배치. 영입·방출 반영 전
    cur = [p for p in me.roster if p.lineupSlot != "IR"]

    def quick(sp):
        today = sp == a.today_sp
        head = f"<div class=\"day{' today' if today else ''}\"><p class=dh>{dl(sp)}{' · 오늘' if today and n0 else ''}</p><ul class=lu>"
        playing = [(p, v) for p in cur if (v := game_value(p, sp, a.today_sp)) > 0]
        # 오늘 이미 시작한 경기는 일정에서 빠져 있다(prepare) → '쉼'이 아니라 '시작'(경기마다 잠겨 못 바꿈)
        ids = {p.playerId for p, _ in playing}
        go = [e(p.name) for p in cur if today and p.playerId not in ids and (t := p.tips.get(sp)) and t <= datetime.now()]
        go_row = f"<li class=be><span>시작</span>{', '.join(go)}</li>" if go else ""
        if not playing:
            return head + f"<li>경기 없음</li>{go_row}</ul></div>"
        _, assign = best_lineup([(v, p.eligibleSlots) for p, v in playing], a.slots)
        on = {playing[j][0].playerId for j in assign if j is not None}
        rows = "".join(f"<li><span>{sl}</span>{e(playing[j][0].name) if j is not None else '—'}</li>" for sl, j in zip(a.slots, assign))
        bench = [e(p.name) for p, _ in playing if p.playerId not in on]
        rest = [e(p.name) for p in cur if p.playerId not in ids and e(p.name) not in go]
        return (head + rows + (f"<li class=be><span>벤치</span>{', '.join(bench)}</li>" if bench else "") + go_row
                + f"<li class=be><span>쉼</span>{', '.join(rest) or '—'}</li></ul></div>")
    quick_html = "".join(quick(sp) for sp in a.week)
    if quick_html:
        quick_html = ("<h2>매치업 선발 (지금 로스터 그대로)</h2><div class=days>" + quick_html + "</div><p class=note>날짜 = 미국 경기일 · "
                      "벤치 = 경기 있지만 자리 없음 · 시작 = 이미 시작(못 바꿈) · 쉼 = 경기 없음·결장</p>")

    # 이번 주 매치업
    if box and opp and a.opp_w:
        home = box.home_team is me
        my_s, op_s = (box.home_score, box.away_score) if home else (box.away_score, box.home_score)
        mf, of = my_s + a.me_w.total, op_s + a.opp_w.total

        def side(t, s, w, f, win, sd):
            return (f"<div{' class=win' if win else ''}><p class=team>{e(t.team_name)}</p><p class=final>{f:.0f}</p>"
                    f"<p class=small>80% 범위 {f - 1.28 * sd:.0f}~{f + 1.28 * sd:.0f}<br>"
                    f"현재 {s:.0f} + 남은 예상 {w.total:.0f}<br>남은 선발 {sum(w.starts.values())}경기</p></div>")
        match = (f"<div class=score>{side(me, my_s, a.me_w, mf, mf >= of, a.me_sd)}"
                 f"<p class=vs>내 승률<br><b class=pct>{a.win:.0%}</b></p>"
                 f"{side(opp, op_s, a.opp_w, of, of > mf, a.opp_sd)}</div>"
                 "<p class=note>남은 예상 = 남은 경기를 매일 가장 좋은 선발로 뛸 때 점수</p>")
    else:
        match = "<p>이번 매치업 상대 없음(BYE)</p>"

    # 영입 후보
    fa_rows = "".join(
        f"<li class=row>{who(f)}<p class=n>{f.est:.1f}<small>±{f.se:.0f}</small></p><p class=n>{games(f, a.sps)}</p>"
        f"<p class='n gain'>+{g:.0f}<small>{surname(d)} 대신<br>확실 {c:.0%}</small></p></li>" for f, d, g, c in a.adds[:8])
    fa_head = f"<li class='row head'><span>선수</span><span>경기당 추정</span><span>{a.days}일 경기</span><span>순증가</span></li>"
    fas = f"<ul class=rows>{fa_head}{fa_rows}</ul>" if a.adds else "<p>바꿀 FA 없음</p>"

    std = "".join(
        f"<li class='row{' me' if t is me else ''}'><span>{i}</span><span>{e(t.team_name)}</span>"
        f"<span class=n>{t.wins}-{t.losses}{f'-{t.ties}' if t.ties else ''}</span><span class=n>{t.points_for:.0f}</span></li>"
        for i, t in enumerate(standings, 1))
    rank = next((i for i, t in enumerate(standings, 1) if t is me), "-")

    png = base64.b64encode(icon_png()).decode()
    svg = "data:image/svg+xml," + quote(ICON_SVG)
    now = datetime.now()
    gen = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"""<!doctype html><html lang=ko><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<meta name=generated content="{gen}">
<title>{e(me.team_name)} 로스터 재편</title>
<link rel=icon href="{svg}"><link rel=icon type=image/png href="data:image/png;base64,{png}">
<link rel=apple-touch-icon href="data:image/png;base64,{png}">
<link rel=manifest href="manifest.webmanifest"><meta name=theme-color content="#f07a1a">
<style>{CSS}</style></head><body><main>
<header class=top><img class=logo src="{svg}" alt="">
<div><h1>{e(me.team_name)}</h1><p class=meta><span>{e(league_name)}</span><span>{rank}위</span><span>{me.wins}승 {me.losses}패</span><span>웨이버 순위 {a.wrank}번째</span></p></div>
<p class=date>최근 업데이트 <b>{now.month}월 {now.day}일 {now.hour:02d}:{now.minute:02d}</b> <span id=ago></span> <button type=button id=upd hidden>새 리포트 확인</button></p></header>
<p id=updmsg class=note role=status></p>

<section class=sum aria-label="이번 매치업">{match}{quota}</section>
{todo_html}
{quick_html}
{stream}<details><summary><h2>길게 쓸 선수 교체 (3주 기준)</h2></summary><div id=plan aria-live=polite></div><ul id=pills class=pills></ul><p class=note>다른 팀이 데려간 선수 → × 누르면 재계산(위 '지금 할 일'엔 미반영, 새로고침 시 원래대로)</p><p id=excluded class=note></p><p class=note>{note}</p>{extra}</details>
{ir}{fold("트레이드 제안 (선택)", trade)}
<script>{script}</script>
<script>{UPD_JS}</script>

<details><summary><h2>포지션 구성</h2></summary><div class=board>{board}</div>
<p class=note>숫자 = 그 포지션을 뛸 수 있는 내 선수 수. 진한 이름 = 주 포지션, + 영입, − 방출. 부족/과다 → 적정 = 영입·방출로 맞춤. 보강 효과 = 그 포지션 최고 FA를 데려왔을 때 {a.days}일 선발 점수 증가.
선발 {len(a.slots)}자리 중 하루 평균 {a.idle:.1f}자리 빔</p></details>

<details><summary><h2>영입 후보</h2></summary>{fas}</details>

<details><summary><h2>리그 순위</h2></summary><ul class="rows std">{std}</ul></details>

<details><summary><h2>계산 방법</h2></summary><ul class=method>
<li>경기당 추정: 올 시즌 평균을 작년 평균·ESPN 예상 쪽으로 보정. 올 시즌 {K}경기면 반반 → 시즌 초 튀는 숫자 완화. 5경기 넘게 뛰고 작년과 차이가 우연 이상으로 크면(역할 변화) 작년 기록 거의 무시. 그다음 최근 15일·7일 평균과 반반(최근 폼 반영, 최근 3경기 미만이면 제외)</li>
<li>출전율: ESPN 예상 출전 경기 ÷ 82에서 빠지는 비율의 절반만 반영(예: 66경기 예상 → 90%). 이유: 앞으로 3주 결장 가능성은 시즌 전체보다 낮음. ESPN 예상 없으면 작년 출전 경기 사용</li>
<li>선발 점수: 날마다 실제 NBA 일정상 경기 있는 선수를 선발 {len(a.slots)}자리에 최고점으로 배치한 합. OUT 선수는 복귀 예정일까지 0점</li>
<li>순증가: 그 선수 영입 + 방출 대상 방출 시 {a.days}일 선발 점수 차이. 방출 대상 = 장기 가치(경기당 추정 × 출전율)가 더 낮은 선수만</li>
<li>확실도: 경기별 점수 흔들림(작년·올해 기록)과 경기당 추정 오차(±)로 계산한, 순증가가 0보다 클 확률. 순증가 {MIN_GAIN}점 이하 또는 확실도 {MIN_CONF:.0%} 미만 → 추천 제외(영입 한도만 소모)</li>
<li>웨이버 선수: 추천·영입 후보에서 뺌. 웨이버 순위가 뒤면 영입이 불확실해서(사용자 2026-12-16) 바로 영입되는 FA만 계산</li>
<li>길게 쓸 선수 교체: {a.days}일 선발 점수 기준. 한 주 경기 수에만 휘둘리지 않게 길게 보고 보유 선수 교체</li>
<li>이번 주 단기 영입: 길게 쓸 교체 중 이번 주 몫을 먼저 반영한 로스터에서, 가치 최하위 {STREAM_SPOTS}명 자리를 선발 빈 날 경기 있는 FA로 돌려 쓰기. 남는 영입 횟수만 사용. 하나씩 고르는 방식이라 완벽한 최적은 아님</li>
<li>매치업 선발: 지금 로스터(IR 칸 제외) 그대로, 날마다 선발 칸 최고점 배치. 영입·방출 반영 전 기준</li>
<li>트레이드 제안: 길게 쓸 교체를 다 한 로스터에서 친구 팀과 1:1. 두 선수 가치 차이 {TRADE_FAIR:.0%} 이내 + 내 선발 점수 {MIN_GAIN}점 넘게 증가하는 안만, 내 이득 큰 순. 친구 수락 여부는 모름</li>
<li>승률: 현재 점수 + 남은 예상, 남은 선발 경기 흔들림으로 계산. 80% 범위 = 예상 최종이 10번 중 8번 들어가는 구간</li>
</ul></details></main></body></html>"""


def login_cookies(league_id, force=False):
    """리포트 전용 크롬 프로필(browser-profile/)에서 ESPN 로그인 쿠키를 꺼낸다.
    로그인이 안 돼 있거나 만료됐으면(force) 창을 띄워 사용자가 직접 로그인하게 한다.
    보안: 쿠키 읽기 외에 페이지 내용·입력·통신을 보는 기능은 쓰지 않는다(check.py가 검사).
    Edge는 새 프로필에 Windows 계정 자동 로그인·기존 브라우저 데이터 가져오기를 해서 크롬을 쓴다.
    용량: 브라우저를 내려받지 않고 설치된 크롬을 쓴다. 없으면 설치 안내 후 종료."""
    from playwright.sync_api import Error, sync_playwright
    with sync_playwright() as p:
        def launch(headless):
            try:
                return p.chromium.launch_persistent_context(HERE / "browser-profile", channel="chrome", headless=headless)
            except Error as err:
                if "is not found" in str(err):
                    raise SystemExit("크롬이 설치되어 있지 않습니다. https://www.google.com/chrome/ 에서 설치한 뒤 다시 실행하세요.")
                raise
        grab = lambda ctx: {c["name"]: c["value"] for c in ctx.cookies("https://fantasy.espn.com")}
        if not force:
            ctx = launch(True)
            c = grab(ctx)
            ctx.close()
            if "espn_s2" in c and "SWID" in c:
                return c["espn_s2"], c["SWID"]
        ctx = launch(False)
        ctx.clear_cookies()
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(f"https://fantasy.espn.com/basketball/league?leagueId={league_id}")
        print("열린 크롬 창에서 ESPN에 로그인하세요. 로그인되면 창이 자동으로 닫힙니다.")
        try:
            while not {"espn_s2", "SWID"} <= grab(ctx).keys():
                page.wait_for_timeout(2000)
            page.wait_for_timeout(1000)  # SWID가 방문자 값에서 로그인한 회원 값으로 바뀔 시간
            c = grab(ctx)
        except Error:  # 창을 닫으면 TargetClosedError(Error의 하위)
            raise SystemExit("로그인 창이 닫혔습니다. 다시 실행하세요.")
        ctx.close()
        return c["espn_s2"], c["SWID"]


def free_agents_raw(league, size=150):
    """FA·웨이버 선수 원본(지난 시즌 기록 포함). espn-api의 free_agents()는 지난 시즌·일정을 버려서 직접 받는다"""
    filters = {"players": {"filterStatus": {"value": ["FREEAGENT"]}, "limit": size,
                           "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}}
    return league.espn_request.league_get(params={"view": "kona_player_info", "scoringPeriodId": league.current_week},
                                          headers={"x-fantasy-filter": json.dumps(filters)})["players"]


def et_now():
    return datetime.now(timezone.utc) - timedelta(hours=5)  # ponytail: 미국 동부 표준시 고정(서머타임엔 1시간 오차)


def connect(use_env=True):
    """ESPN 리그 접속 → (league, espn_s2, swid). 쿠키는 환경변수(.env·GitHub Secrets) → 크롬 프로필 순으로 쓰고,
    만료됐으면 로그인 창을 띄운다. GitHub Actions(CI)에는 창이 없어 안내 후 종료. sync_cookies.py도 이걸 쓴다."""
    from dotenv import load_dotenv
    from espn_api.basketball import League
    from espn_api.requests.espn_requests import ESPNAccessDenied
    load_dotenv(HERE / ".env")  # 없어도 됨. ESPN_S2/SWID를 넣으면 크롬 로그인 대신 그 값을 쓴다
    now = et_now()
    league_id = int(os.getenv("LEAGUE_ID", "1407913927"))  # Yushin 2026 League. 같은 리그 친구는 그대로 쓰면 자기 팀이 나온다
    year = int(os.getenv("YEAR", now.year + (now.month >= 9)))  # ESPN 시즌 연도 = 시즌이 끝나는 해
    expired = ("ESPN 쿠키가 없거나 만료됐습니다. PC에서 python sync_cookies.py 를 실행하세요"
               "(만료됐으면 크롬 로그인 창이 뜹니다). GitHub Secrets의 ESPN_S2·SWID가 자동으로 바뀝니다.")
    s2, swid = (os.getenv("ESPN_S2"), os.getenv("SWID")) if use_env else (None, None)
    if not (s2 and swid):
        if os.getenv("CI"):
            raise SystemExit(expired)
        s2, swid = login_cookies(league_id)
    try:
        return League(league_id=league_id, year=year, espn_s2=s2, swid=swid), s2, swid
    except ESPNAccessDenied:  # 로그인 만료 → 창을 띄워 다시 로그인
        if os.getenv("CI"):
            raise SystemExit(expired)
        s2, swid = login_cookies(league_id, force=True)
        return League(league_id=league_id, year=year, espn_s2=s2, swid=swid), s2, swid


def main():
    from espn_api.basketball import Player
    from espn_api.basketball.constant import POSITION_MAP
    now = et_now()
    league, s2, swid = connect()
    year = league.year
    if "POINTS" not in (league.settings.scoring_type or ""):
        raise SystemExit("포인트 방식 리그만 지원합니다(카테고리·로토 리그는 점수 계산 방식이 다름).")

    me = find_my_team(league.teams, swid)
    box = next((b for b in league.box_scores() if me in (b.home_team, b.away_team)), None)
    opp = box and (box.away_team if box.home_team is me else box.home_team)
    opp = opp if hasattr(opp, "roster") else None
    st_all = league.espn_request.league_get(params={"view": ["mSettings", "mTeam"]})
    st = st_all["settings"]
    counts = st["rosterSettings"]["lineupSlotCounts"]
    slots = tuple(POSITION_MAP[int(k)] for k, n in counts.items() if int(k) not in (12, 13) for _ in range(n))  # 12 벤치, 13 IR
    limits = {POSITION_MAP[int(k) - 1]: n for k, n in st["rosterSettings"].get("positionLimits", {}).items()
              if n > 0 and int(k) - 1 in POSITION_MAP}
    today_sp = league.scoringPeriodId
    # 오늘 날짜 = ESPN 경기일(today_sp)의 첫 경기 날짜(미국 동부). ESPN은 미국 자정이 지나도 몇 시간 어제 경기일을 유지해서,
    # 시계 날짜를 쓰면 그 사이(한국 오후)에 날짜가 하루 밀리고 매치업 마지막 날이 계산에서 빠졌다(2026-12-02 확인)
    ms = [g[0]["date"] for t in league.pro_schedule.values() if (g := t.get(str(today_sp)))]
    today = (datetime.fromtimestamp(min(ms) / 1000, timezone.utc) - timedelta(hours=5)).date() if ms else now.date()
    # 매치업 = 월~일 주 단위. 플레이오프·올스타처럼 여러 주짜리면 끝나는 주의 일요일까지
    weeks = len(st["scheduleSettings"]["matchupPeriods"].get(str(league.currentMatchupPeriod), [1]))
    start = min(map(int, league.matchup_ids.get(league.currentMatchupPeriod, [today_sp])))
    week_end = today_sp + 6 - today.weekday() + 7 * max(0, weeks - 1 - (today_sp - start) // 7)

    # 로스터가 잠긴 뒤(그날 첫 경기 후) 한 영입·방출은 다음 경기일 로스터에만 보인다 → 그 로스터로 계산
    # (2026-12-13: 이미 방출한 Ware를 또 방출하라고 하고 새로 온 선수를 일요일 선발에서 뺌)
    # ponytail: 오늘 아직 안 뛴 경기도 새 로스터로 셈(잠긴 날 늦은 경기만 약간 틀림)
    if today_sp < league.finalScoringPeriod:
        nxt = league.espn_request.league_get(params={"view": "mRoster", "scoringPeriodId": today_sp + 1, "forTeamId": me.team_id})
        ent = next(t for t in nxt["teams"] if t["id"] == me.team_id)["roster"]
        if {e["playerId"] for e in ent["entries"]} != {p.playerId for p in me.roster}:
            me._fetch_roster(ent, year, league.pro_schedule)
    rostered = [p for t in league.teams for p in t.roster]  # 트레이드 제안 때문에 모든 팀 선수를 준비한다
    cards = {}
    for i in range(0, len(rostered), 50):  # 한 번에 너무 많이 요청하지 않게
        ids = [p.playerId for p in rostered[i:i + 50]]
        cards.update({c["id"]: c for c in league.espn_request.get_player_card(ids, league.finalScoringPeriod, [f"00{year - 1}"])["players"]})
    for p in rostered:
        prepare(p, cards.get(p.playerId, {}), year, today_sp, today)
    fas = [prepare(Player(r, year, league.pro_schedule), r, year, today_sp, today) for r in free_agents_raw(league)]
    top_fa = sorted((f for f in fas if f.injuryStatus not in ("OUT", "SUSPENSION")), key=ros, reverse=True)[:30]  # rank_adds가 보는 FA만 경기 기록(선수 카드)을 추가로 받는다
    logs = league.espn_request.get_player_card([p.playerId for p in top_fa], league.finalScoringPeriod, [f"00{year - 1}"])
    logs = {c["id"]: c for c in logs["players"]}
    for p in top_fa:
        p.cv, p.cv_n = game_cv(logs.get(p.playerId, {}))
        set_return(p, logs.get(p.playerId, {}), year, today_sp)  # FA 목록 자료엔 경기 기록이 없어 카드로 다시
    set_spread(rostered + fas)

    scores = ((box.home_score, box.away_score) if box.home_team is me else (box.away_score, box.home_score)) if opp else (0, 0)
    mine = next(t for t in st_all["teams"] if t["id"] == me.team_id)
    used = mine.get("transactionCounter", {}).get("matchupAcquisitionTotals", {}).get(str(league.currentMatchupPeriod), 0)
    # 한도: 이번 매치업 경기 있는 날 수(못 구하면 ACQ_LIMIT). 환경변수 ACQ_LIMIT(.env·GitHub 저장소 변수)가 있으면 그 값
    limit = acq_limit(league.pro_schedule, range(week_end - 7 * weeks + 1, week_end + 1)) or ACQ_LIMIT
    first = {}  # 날짜별 그날 첫 NBA 경기 시작 시각(내 팀·상대·FA 일정으로 사실상 전 구단)
    for p in rostered + fas:
        for sp, t in p.tips.items():
            first[sp] = min(first.get(sp, t), t)
    acq = NS(limit=int(os.getenv("ACQ_LIMIT") or limit), used=int(used), wrank=int(mine.get("waiverRank") or 1),
             next_start=today + timedelta(days=week_end - today_sp + 1),
             first=first, locked=today_sp in first and first[today_sp] <= datetime.now())
    a = analyze(me.roster, opp.roster if opp else [], fas, slots, limits, counts.get("13", 0),
                today_sp, week_end, league.finalScoringPeriod, scores, acq,
                others=[(t.team_name, t.roster) for t in league.teams if t is not me], bench=counts.get("12", 0))
    out = HERE / "report.html"
    page = render(league.settings.name, league.standings(), me, box, opp, a)
    out.write_text(page, encoding="utf-8")
    print(f"저장: {out}")
    if os.getenv("CI"):
        write_site(page, HERE / "site")
    else:
        webbrowser.open(out.as_uri())


if __name__ == "__main__":
    main()
