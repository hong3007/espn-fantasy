"""ESPN 접속 없이 가짜 데이터로 report.py 로직 검사: python check.py"""
import json, re, shutil, subprocess
from collections import Counter
from datetime import date, datetime
from types import SimpleNamespace as NS
import report


def P(name, est, elig, days, slot="BE", injury="ACTIVE", back=0, waiver=False):
    sd = .3 * est
    return NS(name=name, playerId=name, est=est, dur=1, eligibleSlots=elig, schedule={str(d): {} for d in days},
              injuryStatus=injury, lineupSlot=slot, position=elig[0], proTeam="BOS", back_sp=back, waiver=waiver,
              avg_points=est, gp=5, last_avg=est, last_gp=70, projected_avg_points=est,
              sd=sd, se=sd / (5 + report.K) ** .5)


# 내 팀 찾기 (SWID 대소문자·중괄호 무시)
me_t = NS(team_name="<b>내팀</b>", owners=[{"id": "{ABC-123}"}], wins=0, losses=0, ties=0, points_for=1.0, roster=[])
other = NS(team_name="친구팀", owners=[{"id": "{XYZ}"}], wins=0, losses=0, ties=0, points_for=1.0, roster=[])
assert report.find_my_team([other, me_t], "{abc-123}") is me_t

# 지난 시즌 기록 읽기 + 경기당 추정(올 시즌 0경기면 사전 추정, K경기면 반반)
raw = {"player": {"stats": [{"id": "002026", "appliedAverage": 40.04, "stats": {"42": 50.0}}]}}
assert report.last_season(raw, 2026) == (40.0, 50) and report.last_season({}, 2026) == (0.0, 0)
assert report.estimate(60, 0, 40, 50, 50) == 45
assert report.estimate(60, 4, 40, 50, 50) == (4 * 60 + report.K * 45) / (4 + report.K), "5경기 미만은 그대로 K 보정"
# 작년 34점 → 올해 10경기 18.8점(z≈4)은 역할 변화로 보고 작년을 거의 버린다. 차이가 작으면(z≈0.3) 평소 보정과 거의 같다
assert 20 < report.estimate(18.8, 10, 34, 82, 34.3) < 20.5
assert abs(report.estimate(33, 10, 34, 82, 34) - (330 + report.K * 34) / (10 + report.K)) < .1
assert report.estimate(60, 0, 40, 5, 0) == 60, "지난 시즌 10경기 미만·예상 없음이면 올 시즌 평균 그대로"
# 최근 15일 경기는 2배 가중: 시즌 10경기 평균 30, 최근 5경기 평균 42 → (300 + 210) / 15 = 34 → K 보정
assert report.estimate(30, 10, 0, 0, 0, (42, 5)) == 34
assert report.estimate(30, 10, 0, 0, 0, (42, 10)) == 36 and report.estimate(30, 10, 0, 0, 0, (0, 0)) == 30
assert report.estimate(30, 3, 0, 0, 0, (42, 5)) == 30, "최근 경기 수가 시즌 경기 수보다 많으면(자료 오류) 무시"

# prepare: 복귀일(지난 날짜면 내일), 출전율(ESPN 예상 없으면 지난 시즌), 빈 부상 값, 이미 시작한 경기 제외
T = date(2026, 10, 29)
R = lambda inj, ret, sched=None: NS(stats={}, avg_points=0, projected_avg_points=0, injuryStatus=inj,
                                    expected_return_date=ret, schedule=sched or {})
assert [report.prepare(R("OUT", r), {}, 2027, 10, T).back_sp for r in (date(2026, 11, 3), None, date(2026, 10, 1))] == [15, 17, 11]
# 로스터 선수는 복귀일이 선수 카드의 injuryDetails에만 있다(없으면 1주로 잘못 계산하던 버그)
assert report.prepare(R("OUT", None), {"player": {"injuryDetails": {"expectedReturnDate": [2026, 11, 29]}}}, 2027, 10, T).back_sp == 10 + (date(2026, 11, 29) - T).days
assert report.prepare(R("ACTIVE", None), raw, 2027, 10, T).dur == 1 - (32 / 82) / 2
assert report.prepare(R([], None), {}, 2027, 10, T).injuryStatus is None
sched = {"9": {"date": datetime(2000, 1, 1)}, "10": {"date": datetime(2999, 1, 1)}, "11": {}}
assert set(report.prepare(R("ACTIVE", None, sched), {}, 2027, 10, T).schedule) == {"10", "11"}
p15 = R("ACTIVE", None)
p15.avg_points, p15.stats = 30, {"2027_total": {"total": {"GP": 10}}, "2027_last_15": {"applied_avg": 42, "total": {"GP": 5}}}
p15 = report.prepare(p15, {}, 2027, 10, T)
assert p15.recent == (42, 5) and p15.est == (34 + 42) / 2, "최근 15일을 추정에 반영 + 최근 폼 반반"
p15.stats["2027_last_7"] = {"applied_avg": 50}
assert report.prepare(p15, {}, 2027, 10, T).est == (34 + 46) / 2, "최근 폼 = 15일·7일 평균"
p15.stats["2027_last_15"]["total"]["GP"] = 2
assert report.prepare(p15, {}, 2027, 10, T).est == report.estimate(30, 10, 0, 0, 0, (42, 2)), "최근 3경기 미만이면 반반 안 함"

# 최적 선발: 욕심내서 G에 먼저 넣으면 틀리는 경우
assert report.best_lineup([(10, ["PG", "G"]), (8, ["G"])], ("PG", "G"))[0] == 18
assert report.best_lineup([(10, ["PG", "G"]), (9, ["PG", "G"]), (8, ["G"])], ("PG", "G"))[0] == 19
dtd = P("DTD", 10, ["PG"], range(1, 7), injury="DAY_TO_DAY")
assert [report.game_value(dtd, d, 1) for d in (1, 3, 4)] == [7.0, 7.0, 10], "출전 불투명은 오늘부터 사흘 70%"

# 시나리오: 선발 PG·C, 6일. 내 C는 1일만 경기 → C가 5일 빈다
slots, sps = ("PG", "C"), range(1, 7)
g1, c1, w = P("G1", 30, ["PG", "G"], sps), P("C1", 20, ["C"], [1]), P("W", 10, ["PG", "G"], sps)
roster = [g1, c1, w]
assert report.simulate(roster, sps, slots, 1).total == 30 * 6 + 20

c2 = P("C2", 25, ["C"], sps)
hurt = P("Hurt", 100, ["C"], sps, injury="OUT", back=6)  # 6일부터 복귀
bad = P("Bad", 5, ["PG", "G"], sps)
adds = report.rank_adds(roster, roster, [c2, hurt, bad], sps, slots, 1, {})
# C2↔W: 1일 C 20→25(+5), 2~6일 빈 C에 25씩(+125). Hurt는 6일에만 복귀(+100). Bad는 내 누구보다 약해 제외
assert [(a.name, d.name, round(g)) for a, d, g, _ in adds] == [("C2", "W", 130), ("Hurt", "W", 100)]
assert all(.5 < c <= 1 for *_, c in adds), "이득이 양수면 확실도는 50% 초과"

# 흔들림·확실도·승률 계산 부품
logs = {"player": {"stats": [{"statSourceId": 0, "statSplitTypeId": 5, "appliedTotal": x, "stats": {"40": 30}} for x in (10, 20, 30)]
                   + [{"statSourceId": 0, "statSplitTypeId": 5, "appliedTotal": 0, "stats": {}},       # 결장 경기
                      {"statSourceId": 1, "statSplitTypeId": 5, "appliedTotal": 99, "stats": {"40": 1}}]}}  # 예상치
assert report.game_cv(logs) == (0.5, 3) and report.game_cv({}) == (0.0, 0)
sp = [NS(cv=.5, cv_n=10, est=40, gp=0), NS(cv=.3, cv_n=10, est=40, gp=0), NS(cv=0.0, cv_n=0, est=50, gp=0)]
assert round(report.set_spread(sp), 2) == .4 and round(sp[0].sd, 6) == 18 and round(sp[2].sd, 6) == 20, "공통값 쪽으로 당김"
one = NS(playerId="X", sd=10, se=2)
assert report.spread(report.ZERO, NS(starts=Counter({"X": 2})), [one]) == 216 ** .5, "2경기 × 10² + (2×2)²"
assert report.prob_above(0, 5) == .5 and report.prob_above(3, 0) == 1.0 and report.prob_above(-1, 0) == 0.0
assert report.rank_adds(roster, roster, [c2], sps, slots, 1, {"C": 1})[0][1] is c1, "C 인원 제한이면 C를 내보내야 함"

# 재편안: 교체할 때마다 다시 계산. 2번째는 C2가 들어온 로스터 기준이라 C4↔C1(6일만 경기, C 25→100, +75)
# 결장 중인 Hurt는 계산상 이득이 있어도 영입 한도를 낭비하므로 추천에서 빠진다
c4 = P("C4", 100, ["C"], [6])
out = P("Out", 40, ["PG", "G"], sps, injury="OUT", back=99)
a = report.analyze(roster + [out], [], [c2, hurt, c4, bad], slots, {}, 1, 1, 3, 6)
assert [(f.name, d.name, round(g)) for f, d, g, _ in a.moves] == [("C2", "W", 130), ("C4", "C1", 75)]
assert round(a.new.total - a.base.total) == 205
assert all(t[0] is not hurt for t in a.adds), "결장 FA는 추천하지 않음"
# 포지션: PG는 W 방출로 3→2명, C는 C1 방출·C2·Hurt 영입으로 1→2명. 보강 효과는 그 포지션 최선 FA(C2 +130), PG는 없음
assert [(r.x, len(r.before), len(r.after), r.best and r.best[0].name) for r in a.pos] == [("PG", 3, 2, None), ("C", 1, 2, "C2")]
assert round(a.idle, 2) == round((2 * 6 - 7) / 6, 2), "선발 2자리×6일 중 7번만 채움(G1 6 + C1 1)"
assert [(p.name, act) for p, act, _ in a.ir] == [("Out", "IR에 넣기")], a.ir
# IR 관리: IR 칸 2개, OUT 4명(IR에 A·B, 벤치에 C·D). 복귀가 늦은 C(10일)가 IR로, 가장 빠른 B(3일)는 IR에서 빼기. 재편안 방출 대상 D는 방출
ir_a, ir_b = P("A", 40, ["PG"], [], slot="IR", injury="OUT", back=8), P("B", 30, ["PG"], [], slot="IR", injury="OUT", back=3)
ir_c, ir_d = P("C", 35, ["PG"], [], injury="OUT", back=10), P("D", 20, ["PG"], [], injury="OUT", back=5)
plan_ir = {p.name: act for p, act, _ in report.ir_plan([g1, ir_a, ir_b, ir_c, ir_d], 2, drops={"D"})}
assert plan_ir == {"A": "IR 유지", "B": "IR에서 빼기", "C": "IR에 넣기", "D": "방출"}, plan_ir
ir_d3 = P("D3", 20, ["PG"], [], injury="OUT", back=3)  # B와 같은 날 복귀
assert {p.name: act for p, act, _ in report.ir_plan([ir_a, ir_b, ir_d3], 2)} == {"A": "IR 유지", "B": "IR 유지", "D3": "벤치에서 기다리기"}, "복귀일이 같으면 지금 IR 그대로, 남은 OUT은 기다리기"
assert [act for p, act, _ in report.ir_plan([P("Back", 30, ["PG"], [], slot="IR")], 2)] == ["IR에서 빼기"], "복귀했는데 IR에 있으면 빼기"

# 이번 주 빈자리 채우기: C1은 1일만 경기라 C가 2~6일 빈다. 영입 1번이면 C1 자리에 C2를 1일에(1일 20→25, 2~6일 +25씩 = +130. W 자리면 +125)
s1 = report.stream_plan(roster, roster, [c2, bad], sps, slots, 1, {}, 1)
assert [(d, o.name, f.name, g) for d, o, f, g, _ in s1.moves] == [(1, "C1", "C2", 6)] and (s1.base, s1.total) == (200, 330), s1
# 하루만 뛰는 FA 둘(2일 X, 4일 Y)은 같은 자리를 돌려 쓴다: 2일 C1→X, 4일 X→Y(이득이 같으면 늦은 날). 웨이버 선수는 제외, 영입 0번이면 계획 없음
x, y = P("X", 40, ["C"], [2]), P("Y", 50, ["C"], [4])
s2 = report.stream_plan(roster, roster, [x, y, P("Zw", 99, ["C"], sps, waiver=True)], sps, slots, 1, {}, 6)
assert [(d, o.name, f.name, g) for d, o, f, g, _ in s2.moves] == [(2, "C1", "X", 1), (4, "X", "Y", 1)] and s2.total - s2.base == 90, s2
assert report.stream_plan(roster, roster, [c2], sps, slots, 1, {}, 0).moves == []
# 가장 약한 선수도 FA보다 좋으면 그 자리는 쓰지 않는다(좋은 선수 보호). force면 가장 약한 1명 자리만 써 본다
weak = P("Weak", 9, ["C"], sps)  # W(10)·C1(20)보다 가치가 낮은 FA뿐
assert report.stream_plan(roster, roster, [weak], sps, slots, 1, {}, 3).moves == []
assert [(o.name, f.name) for _, o, f, *_ in report.stream_plan(roster, roster, [weak], sps, slots, 1, {}, 3, force=True).moves] == [("W", "Weak")]
aweak = report.analyze(roster, [], [weak], slots, {}, 1, 1, 3, 6)
assert not aweak.stream.moves and aweak.stream.alt.moves
pweak = report.render("우리리그", [me_t, other], me_t, None, None, aweak)
assert "방출할 선수 없음 (가장 약한 W도" in pweak and "그 선수 잃음" in pweak
assert report.stream_plan(roster, roster, [c2], sps, slots, 1, {"C": 0}, 3).moves == [], "포지션 인원 제한을 넘는 영입은 하지 않는다"
assert report.stream_plan(roster, roster, [P("Small", 21, ["C"], [1])], sps, slots, 1, {}, 3).moves == [], "MIN_STREAM 이하(+1)는 영입하지 않는다"
assert sum(m[4] for m in s2.moves) == s2.total - s2.base, "줄마다 오른 점수의 합 = 전체 증가"
# 로스터 잠금: 오늘 첫 경기가 이미 시작했으면(locked) 영입은 내일부터 계산. 날짜 칸에 잠금 시각(한국 시간)
mk_lk = lambda locked: report.analyze(roster, [], [c2, bad], slots, {}, 1, 1, 6, 6, acq=NS(
    limit=6, used=0, next_start=date(2026, 11, 9), locked=locked, first={2: datetime(2026, 11, 4, 9, 30)}))
alk, aun = mk_lk(True), mk_lk(False)
assert (alk.sps.start, aun.sps.start) == (2, 1) and alk.stream.base < aun.stream.base, "잠겼으면 재편안·빈자리 채우기 모두 내일(2일)부터"
alk.stream = NS(moves=[(2, w, c2, 5, 30.0)], base=0.0, total=30.0, now=0, spots=1)
# 지금 할 일: OUT인데 IR 자리가 없어 재편안이 방출하라는 선수는 체크리스트에 한 번만(IR '방출'과 재편안 교체는 같은 일)
olow = P("OutLow", 5, ["PG", "G"], sps, injury="OUT", back=99)
ptd = report.render("우리리그", [me_t, other], me_t, None, None, report.analyze(roster + [olow], [], [c2], slots, {}, 0, 1, 3, 6))
todo_part = ptd[ptd.index("<h2>지금 할 일</h2>"):ptd.index("</ol>", ptd.index("<h2>지금 할 일</h2>"))]
assert todo_part.count("OutLow") == 1 and "OutLow</b> 방출 → <b>C2</b> 영입" in todo_part, todo_part
plk = report.render("우리리그", [me_t, other], me_t, None, None, alk)
assert "<small>한국 11/4(수) 9:30까지 영입</small>" in plk and "W</b> 방출 → <b>C2</b> 영입 (이번 매치업 +30점) · 마감 한국 11/4(수) 9:30" in plk, "마감 시각: 표와 맨 위 할 일"
# 방출할 선수가 그 전에 경기가 남았으면 그 경기 뒤에 방출(미리 방출하면 그 경기를 잃음, 사용자 2026-12-03)
w.tips = {1: datetime(2026, 11, 3, 9, 0)}
assert "W</b> 방출 → <b>C2</b> 영입 (이번 매치업 +30점) · 한국 11/3(화) 12:00 이후(그 전 경기는 뛰게 둠)" in report.render(
    "우리리그", [me_t, other], me_t, None, None, alk)
del w.tips
# 주말까지 남는 FA는 처음 내보낸 선수 이상: Low(15)는 C1(20) 자리에 끝까지 남을 수 없고 W(10) 자리에만
low15 = P("Low", 15, ["C", "PG", "G"], [2, 3, 4, 5, 6])
s3 = report.stream_plan(roster, roster, [P("Strong", 30, ["C"], [1]), low15], sps, slots, 1, {}, 6)
assert any(m[2] is low15 for m in s3.moves) and not any(m[2] is low15 and m[1] is c1 for m in s3.moves), [(o.name, f.name) for _, o, f, *_ in s3.moves]
# 중간에 다시 바꿀 선수는 가치 무관: C1(20) 자리에 2일 Tmp(15)를 쓰고 4일 Fin(25)으로 바꾸면 주말엔 Fin이 남는다
tmp, fin = P("Tmp", 15, ["C"], [2]), P("Fin", 25, ["C"], [4])
s4 = report.stream_plan([g1, c1], [g1, c1], [tmp, fin], sps, slots, 1, {}, 6)
assert [(o.name, f.name) for _, o, f, *_ in s4.moves] == [("C1", "Tmp"), ("Tmp", "Fin")], [(o.name, f.name) for _, o, f, *_ in s4.moves]
assert [f.name for _, _, f, *_ in report.stream_plan([g1, c1], [g1, c1], [tmp], sps, slots, 1, {}, 6).moves] == [], "약한 FA만 있으면 끝까지 남게 되니 안 씀"
# 포지션 인원 제한은 그 선수가 내 팀에 있는 모든 날 기준(C 제한 1: 3일부터 Y(C)가 있으면 1일에 X(C)를 들여 6일까지 두면 안 됨)
lw = range(1, 7)
la, w1, w2 = P("A", 30, ["PG", "G"], lw), P("W1", 5, ["PG", "G"], []), P("W2", 6, ["PG", "G"], [])
lx, ly = P("X", 20, ["C", "UT"], lw), P("Y", 40, ["C", "UT"], [3, 4, 5, 6])
sl = report.stream_plan([la, w1, w2], [la, w1, w2], [lx, ly], lw, ("PG", "C", "UT"), 1, {"C": 1}, 6)
team_c = lambda t: sum(f.position == "C" and any(m[2] is f and m[0] <= t for m in sl.moves)
                       and not any(m[1] is f and m[0] <= t for m in sl.moves) for f in (lx, ly))
assert all(team_c(t) <= 1 for t in lw), [(d, o.name, f.name) for d, o, f, *_ in sl.moves]
# 재편안의 이번 주 교체와 빈자리 채우기가 같은 영입 횟수를 따로 쓰지 않는다: 남은 6번 중 재편안 이번 주 2번을 빼고 4번만, 재편안 영입 선수는 자리로 안 씀
ab = report.analyze(roster + [out], [], [c2, hurt, c4, bad], slots, {}, 1, 1, 3, 6, acq=NS(limit=6, used=0, next_start=date(2026, 11, 2)))
assert ab.stream.now == 2 and len(ab.stream.moves) <= 4 and all(m[1] not in (c2, c4) and m[2] not in (c2, c4) for m in ab.stream.moves)

# 트레이드 제안: 상대 팀은 PG가 없고 C가 둘(C 자리 1개), 나는 C가 1일만 뛰고 PG가 둘(PG 자리 1개) → W(PG 10) ⇄ OC2(C 10)는 서로 이득
oc1, oc2 = P("OC1", 30, ["C"], sps), P("OC2", 10, ["C"], sps)
tr = report.trade_ideas(roster, roster, [("친구팀", [oc1, oc2])], sps, slots, 1, {})
# W ⇄ OC2(10 ⇄ 10): 나 +50(빈 C 자리 2~6일). G1 ⇄ OC1(30 ⇄ 30): 나 +40. 상대 팀 이득은 따지지 않는다(사용자 요청)
assert [(x.name, y.name, n, g) for g, x, y, n in tr] == [("W", "OC2", "친구팀", 50), ("G1", "OC1", "친구팀", 40)], tr
assert [(x.name, y.name) for _, x, y, _ in report.trade_ideas(roster, roster, [("친구팀", [P("OPG", 40, ["PG"], sps), oc2])], sps, slots, 1, {})] == [("W", "OC2")], "상대가 손해여도 가치가 비슷하면 냄"
assert report.trade_ideas(roster, roster, [("친구팀", [P("Star", 50, ["C"], sps), P("Star2", 50, ["C"], sps)])], sps, slots, 1, {}) == [], "가치 차이가 크면(내 선수 10~30 ⇄ 50) 안 냄"
assert all(y.name != "OCh" for _, x, y, _ in report.trade_ideas(roster, roster, [("친구팀", [oc1, P("OCh", 10, ["C"], sps, injury="OUT", back=99)])], sps, slots, 1, {})), "OUT 선수는 안 넣음"
assert report.trade_ideas(roster, roster, [("친구팀", [oc1, oc2])], sps, slots, 1, {}, keep={"W", "G1"}) == [], "재편안·빈자리 채우기에 쓰는 선수는 보내지 않음"
assert all(y.position != "C" or x.position == "C" for _, x, y, _ in report.trade_ideas(roster, roster, [("친구팀", [oc1, oc2])], sps, slots, 1, {"C": 1})), "C 제한 1이면 C를 하나 더 받지 않음"
at = report.analyze(roster, [], [], slots, {}, 1, 1, 3, 6, others=[("<b>친구</b>", [oc1, oc2])])
pt = report.render("우리리그", [me_t, other], me_t, None, None, at)
assert "<h2>IR 관리</h2>" not in pt and "<h2>트레이드 제안 (선택)</h2>" in pt and "&lt;b&gt;친구" in pt and "일 선발 점수</small>" in pt and pt.index("id=pills") < pt.index("<h2>트레이드 제안 (선택)</h2>")

# 상대가 있고 지는 중: 이번 매치업용 추천은 웨이버 제외, IR 복귀 안내
ir = P("IRback", 25, ["PG"], sps, slot="IR")
other.roster = [P("O1", 50, ["PG"], sps), P("O2", 50, ["C"], sps)]
c2w, c3 = P("C2", 25, ["C"], sps, waiver=True), P("C3", 22, ["C"], sps)
a2 = report.analyze(roster + [ir], other.roster, [c2w, c3], slots, {}, 1, 1, 3, 6, scores=(150, 0),
                    acq=NS(limit=1, used=0, next_start=date(2026, 11, 2)))
t2 = "\n".join(a2.acts)
assert (a2.me_w.total, a2.opp_w.total) == (110, 300)
# 예상 최종 260 대 300 → 40점 차라 승률 낮음. C3↔W(바로 영입)는 1~3일 +2+22+22=46점이라 승률이 크게 오름
assert .1 < a2.win < .3, a2.win
assert a2.moves[0][0] is c2w and re.search(r"승률 \d+% → \d+%: \w+ 방출 → C3 영입", t2) and ("IRback", "IR에서 빼기") in [(p.name, act) for p, act, _ in a2.ir], t2
# 웨이버 순위 6번째면 영입 확률 0.75^5 ≈ 24%. 실패해도 영입 횟수는 안 줄어 순위는 순증가 그대로, 대신 실패 시 대안을 붙인다
assert report.claim_p(c2w, 1) == 1 and report.claim_p(c3, 6) == 1 and round(report.claim_p(c2w, 6), 3) == .237 and report.claim_p(c2w, 0) == 1
# 웨이버 C9(+520)가 1순위 + 대안 C3(바로 영입). 웨이버를 따내면 순위가 맨 뒤로 가니 다음 웨이버 PGw(+180)는 재편안에 넣지 않는다
c9w, pgw = P("C9", 90, ["C"], sps, waiver=True), P("PGw", 60, ["PG", "G"], sps, waiver=True)
aw = report.analyze(roster, [], [c9w, pgw, c3], slots, {}, 1, 1, 3, 6, acq=NS(limit=6, used=0, wrank=6, next_start=date(2026, 11, 2)))
assert [f.name for f, *_ in aw.moves] == ["C9"] and aw.alts[0][0] is c3 and aw.wrank == 6, aw.moves
assert [f.name for f, *_ in aw.adds][:2] == ["C9", "PGw"], "영입 후보 순위는 순증가 그대로"
pw = report.render("우리리그", [me_t, other], me_t, None, None, aw)
assert "<span>웨이버 순위 6번째</span>" in pw, "맨 위에 내 웨이버 순위"
assert '"wr": 6' in pw and '"w": true' in pw and '["C3", "W"' in pw, "init에 대안 포함"
# 순증가가 커도(+18 > MIN_GAIN) 확실도가 MIN_CONF 미만이면 제외
r1, close = [g1, P("C1", 100, ["C"], sps), w], P("Close", 103, ["C"], sps)
assert report.simulate([g1, close, w], sps, slots, 1).total - report.simulate(r1, sps, slots, 1).total == 18 > report.MIN_GAIN
assert report.rank_adds(r1, r1, [close], sps, slots, 1, {}) == [], "확실도 MIN_CONF 미만은 순증가가 커도 제외"
ac = report.analyze(r1, [], [close], slots, {}, 1, 1, 3, 6)
# 근소한 교체는 추천하지 않는다: 순증가가 MIN_GAIN 이하이거나 확실도가 MIN_CONF 미만
tiny = P("Tiny", 21, ["C"], [1])  # C1(20) 대신 1일 +1점
assert report.rank_adds(roster, roster, [tiny], sps, slots, 1, {}) == []
shaky = P("Shaky", 26, ["PG", "G"], sps)  # W(10) 자리는 벤치라 선발 점수 변화 없음 → 순증가 0
assert report.rank_adds(roster, roster, [shaky], sps, slots, 1, {}) == []
assert all(c >= report.MIN_CONF and g > report.MIN_GAIN for *_, g, c in adds)
a3 = report.analyze(roster + [ir], other.roster, [c2w, c3], slots, {}, 1, 1, 3, 6, scores=(0, 0))
assert a3.win < .01 and not any("승률" in x for x in a3.acts), "190점 차는 46점으로 승률이 거의 안 오르니 1순위를 미루라고 하면 안 됨"
# 부상 복귀 직후 3경기는 0.8배: 팀 경기 3~5일 결장 뒤 6일에 복귀(1경기) → 남은 2경기(7·8일)만. 지금 OUT이면 복귀일(9일)부터 3경기. 결장 없으면 그대로
log = lambda *d: {"player": {"stats": [{"statSourceId": 0, "statSplitTypeId": 5, "seasonId": 2026, "scoringPeriodId": x,
                                         "stats": {"40": 30}, "appliedTotal": 30} for x in d]}}
rp = lambda inj="ACTIVE", back=0: NS(past=[1, 2, 3, 4, 5, 6], schedule={str(d): {} for d in (7, 8, 9, 10, 11)}, injuryStatus=inj, back_sp=back)
for raw, x, want in ((log(1, 2, 6), rp(), {7, 8}), (log(1, 2), rp("OUT", 9), {9, 10, 11}), (log(1, 2, 3, 4, 5, 6), rp(), set()), ({}, rp(), set())):
    report.set_return(x, raw, 2026, 7)
    assert x.ret_sps == want, (x.ret_sps, want)
rv = P("Ret", 30, ["PG"], sps); rv.ret_sps = {2}
assert (report.game_value(rv, 2, 1), report.game_value(rv, 3, 1)) == (24, 30)
# 영입·방출 계산(재편안·빈자리 채우기·승률 팁)은 다른 팀(트레이드 후보)과 무관해야 한다(사용자 2026-11-30: 트레이드는 선택일 뿐)
key = lambda x: ([(m[0].name, m[1].name, m[2]) for m in x.moves], [(f.name, d.name, g) for f, d, g, _ in x.adds],
                 [(m[1].name, m[2].name) for m in x.stream.moves], x.acts)
ax = report.analyze(roster + [out], [], [c2, hurt, c4, bad], slots, {}, 1, 1, 3, 6,
                    others=[("친구", [P("T1", 60, ["PG", "C"], sps), P("T2", 15, ["PG", "C"], sps)])])
assert key(ax) == key(report.analyze(roster + [out], [], [c2, hurt, c4, bad], slots, {}, 1, 1, 3, 6)), "트레이드 후보가 영입 계산에 섞임"
# 복귀했는데 IR에 있는 선수: 선발 2 + 벤치 1이 꽉 찼으면(G1·C1·W) 빠져도 점수가 가장 덜 주는 W를 방출하고 빼라고, 계산에도 넣는다
ab2 = report.analyze(roster + [ir], [], [], slots, {}, 1, 1, 3, 6, bench=1)
assert ab2.cut == {"IRback": w} and ir in ab2.active and w not in ab2.active, ab2.cut
assert ("IRback", "IR에서 빼기", "복귀함. 자리가 없어 W 방출하고 빼기") in [(p.name, act, why) for p, act, why in ab2.ir]
assert "<b>W</b> 방출 → <b>IRback</b> IR에서 빼기" in report.render("우리리그", [me_t, other], me_t, None, None, ab2)
assert report.analyze(roster + [ir], [], [], slots, {}, 1, 1, 3, 6, bench=2).cut == {}, "벤치 자리가 남으면 방출 없이 빼기"

# 브라우저 재편안(PLAN_JS)이 파이썬 plan_moves와 같은 답인지 node로 비교. 알약 ×로 C2를 뺀 경우도 파이썬 재계산과 비교
node = shutil.which("node")
if node:
    js = ("const D=" + json.dumps(report.plan_data(a)) + ";" + report.PLAN_JS +
          "console.log(JSON.stringify([[], ['C2']].map(x => plan(new Set(x)).moves.map(m => [m.fa.n, m.d.n, m.g, m.c]))))")
    # 웨이버 대안도 JS와 파이썬이 같은지(× 재계산 경로: 없는 id를 빼서 init을 건너뜀)
    jw = ("const D=" + json.dumps(report.plan_data(aw)) + ";" + report.PLAN_JS +
          "console.log(JSON.stringify(plan(new Set(['none'])).moves.map(m => [m.fa.n, m.d.n, m.alt ? m.alt.fa.n : null, m.alt ? m.alt.g : null])))")
    gw = json.loads(subprocess.run([node, "-e", jw], capture_output=True, text=True, check=True).stdout)
    assert gw == [[f.name, d.name, alt and alt[0].name, alt and alt[2]] for (f, d, *_), alt in zip(aw.moves, aw.alts)], gw
    jc = "const D=" + json.dumps(report.plan_data(ac)) + ";" + report.PLAN_JS + "console.log(plan(new Set(['none'])).moves.length)"
    assert subprocess.run([node, "-e", jc], capture_output=True, text=True, check=True).stdout.strip() == "0", "JS도 확실도 미달은 제외"
    got = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout)
    b = report.analyze(roster + [out], [], [hurt, c4, bad], slots, {}, 1, 1, 3, 6)  # C2 없이 파이썬으로
    for js_moves, py_moves in zip(got, (a.moves, b.moves)):
        assert [m[:2] for m in js_moves] == [[f.name, d.name] for f, d, *_ in py_moves], (js_moves, py_moves)
        assert all(abs(m[2] - g) < 1e-9 and abs(m[3] - c) < 1e-6 for m, (_, _, g, c) in zip(js_moves, py_moves))
    # 실제 페이지처럼 처음 재편안(init)을 넣으면 계산 없이 그 값이 그대로 나와야 함(id → 선수 연결)
    d0 = report.plan_data(a)
    d0["init"] = {"moves": [[str(f.playerId), str(d.playerId), g, c] for f, d, g, c in a.moves], "base": 1.0, "after": 2.0}
    js = ("const D=" + json.dumps(d0) + ";" + report.PLAN_JS +
          "const P = plan(new Set()); console.log(JSON.stringify([P.moves.map(m => [m.fa.n, m.d.n]), P.base, P.after]))")
    names, base0, after0 = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout)
    assert names == [[f.name, d.name] for f, d, *_ in a.moves] and (base0, after0) == (1.0, 2.0), names
    # 첫 화면(미리 계산해 둔 값)과 × 후 다시 계산한 값이 같은 기준인지: JS 합계가 파이썬 합계와 같아야 함
    js = ("const D=" + json.dumps(report.plan_data(a)) + ";" + report.PLAN_JS +
          "const P = plan(new Set(['none'])); console.log(JSON.stringify([P.base, P.after]))")
    jb, ja = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout)
    assert abs(jb - a.base.total) < 1e-9 and abs(ja - a.new.total) < 1e-9, (jb, ja, a.base.total, a.new.total)
    # 하루 31명 이상이 뛰면 조용히 틀리지 말고 멈춘다
    js = ("const D={my:[],ir:[],fa:[]};" + report.PLAN_JS +
          "let ok = 0; for (const f of [score, lineup]) { try { f(Array(31).fill([1, ['PG']]), ['PG']) } catch (e) { ok++ } } console.log(ok)")
    assert subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout.strip() == "2"
else:
    print("node가 없어 브라우저 재편안 비교는 건너뜀")

# 화면: 현재+남은 예상, 팀 이름·부상 문구 이스케이프, 아이콘, BYE
me_t.roster = roster + [ir]
w.injuryStatus = "<img src=x>"
box = NS(home_team=other, away_team=me_t, home_score=111.0, away_score=99.0)
page = report.render("우리리그", [me_t, other], me_t, box, other, a2)
assert "<p class=final>209</p>" in page and "<p class=final>411</p>" in page, "현재 점수 + 남은 예상"
assert "<h2>매치업 선발" in page and page.count("class=dh>") == len(a2.week) and "<span>쉼</span>" in page, "매치업 날마다 선발 카드"
q = page[page.index("<div class=days>"):page.index("<p class=note>날짜 = 미국 경기일 · 벤치")]
assert "<li><span>C</span>C1</li>" in q and "<span>벤치</span>W" in q and "IRback" not in q, "칸 배치·벤치 구분·IR 제외·방출 예정 W도 표시"
assert page.index("<h2>지금 할 일</h2>") < page.index("<h2>매치업 선발") < page.index("id=plan")
assert "방출 → <b>C2</b>" in page and "id=pills" in page and "내 승률" in page and "80% 범위" in page
assert "<h2>지금 할 일</h2>" in page and page.index("class=score") < page.index("class=\"quota") < page.index("<h2>지금 할 일</h2>") < page.index("id=plan") < page.index("id=pills")
assert "<details><summary><h2>계산 방법</h2></summary>" in page and page.count("<details>") == page.count("</details>") == 7, "할 일 말고는 접기"
assert ("이번 주 단기 영입</h2>" in page) == bool(a.stream.moves or getattr(a.stream, "alt", None) and a.stream.alt.moves), "할 일 없으면 칸 숨김"
assert page.count("<script>") == page.count("</script>") == 2, "데이터 안의 </ 가 스크립트를 끊으면 안 됨"
assert re.search(r'name=generated content="\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"', page) and "id=upd" in page and "id=updmsg" in page, "새 리포트 확인 버튼"
bye = report.render("우리리그", [me_t, other], me_t, None, None, a)
assert '과다</span> → <span class="tag spare">적정' in bye and '부족</span> → <span class="tag spare">적정' in bye, "PG 3→2, C 1→2"
assert "&lt;b&gt;내팀" in page and "<b>내팀" not in page and "<img src=x>" not in page, "ESPN 문자열은 이스케이프"
assert "data:image/png;base64," in page and "apple-touch-icon" in page and "영입 <b>1회 남음</b>" in page and "(0회 사용 / 한도 1회)" in page
assert "BYE" in bye and "<p class=q-main>" not in bye, "한도 없는 리그는 영입 한도 안내 없음"

# 영입 한도: 재편안은 이번 매치업 남은 횟수만큼만(다음 주 추천 없음, 사용자 2026-11-24)
mk = lambda limit, used: report.analyze(roster + [out], [], [c2, c4, bad], slots, {}, 1, 1, 3, 6,
                                        acq=NS(limit=limit, used=used, next_start=date(2026, 11, 2)))
assert mk(1, 0).week_of == [0] and len(mk(1, 0).moves) <= 1 and mk(1, 0).sps.start == 1
x = mk(1, 1)
assert x.left == 0 and x.week_of == [] and x.moves == [] and x.sps.start == 1, (x.left, x.week_of, x.sps)
assert mk(2, 1).week_of == [0] and mk(-1, 0).week_of == [0, 0, 0]
assert mk(1, 7).left == 0, "한도보다 많이 썼어도 남은 횟수는 0"
px = report.render("우리리그", [me_t, other], me_t, None, None, x)
assert 'class="quota zero"' in px and "<b>0회 남음</b>" in px and "<p class=q-sub>소진 · " in px, "다 썼으면 안내"
assert px.index("class=\"quota zero\"") < px.index("id=pills"), "한도 안내는 재편안(알약) 위에"
assert "다음 주" not in px and "다음 매치업" not in px, "다음 주 추천 없음"
assert "한도 초과 영입" in report.render("우리리그", [me_t, other], me_t, None, None, mk(1, 7)), "설정과 기록이 어긋날 때 알림"
# 매치업당 7회: 4회 썼으면 '3회 남음'
p6 = report.render("우리리그", [me_t, other], me_t, None, None, mk(report.ACQ_LIMIT, 4))
assert "영입 <b>3회 남음</b>" in p6 and "(4회 사용 / 한도 7회)" in p6
# 영입 한도 = 경기 있는 날 수: 수·금 경기 없는 주(매치업 8, 2026-12-09 ESPN 0 / 5)
ps = {1: {"49": [{}], "50": [{}], "51": [], "52": [{}]}, 2: {"54": [{}], "55": [{}]}}
assert report.acq_limit(ps, range(49, 56)) == 5 and report.acq_limit({}, range(49, 56)) == 0
assert report.icon_png()[:8] == b"\x89PNG\r\n\x1a\n"

# 앱 설치(PWA): 페이지가 manifest를 가리키고, manifest의 아이콘(192·512)·서비스워커 파일이 함께 만들어지는지
import tempfile
from pathlib import Path
assert 'rel=manifest href="manifest.webmanifest"' in page and 'serviceWorker.register("sw.js")' in page
with tempfile.TemporaryDirectory() as td:
    report.write_site(page, Path(td) / "site")
    s = Path(td) / "site"
    man = json.loads((s / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert man["display"] == "standalone" and man["start_url"] == "./" and {i["sizes"] for i in man["icons"]} == {"192x192", "512x512"}
    for i in man["icons"]:
        b = (s / i["src"]).read_bytes()
        assert b[:8] == b"\x89PNG\r\n\x1a\n" and int.from_bytes(b[16:20], "big") == int(i["sizes"].split("x")[0]), i
    assert (s / "index.html").read_text(encoding="utf-8") == page and '"fetch"' in (s / "sw.js").read_text(encoding="utf-8")

# 최근 업데이트 '몇 분 전' 표시를 node로
if node:
    js = report.UPD_JS + "console.log(JSON.stringify([ago(30e3), ago(12 * 6e4), ago(125 * 6e4), ago(3 * 864e5)]))"
    got = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert got == ["방금", "12분 전", "2시간 5분 전", "3일 전"], got
# '지금 새로 만들기': 이슈 링크가 있고, workflow는 저장소 주인이 연 그 제목의 이슈에만 실행
wf = (report.HERE / ".github/workflows/report.yml").read_text(encoding="utf-8")
assert "issues/new?title=" in report.UPD_JS and 'encodeURIComponent("새 리포트 만들기")' in report.UPD_JS
assert "github.event.issue.user.login == github.repository_owner" in wf and "startsWith(github.event.issue.title, '새 리포트 만들기')" in wf
assert 'cron: "17 * * * *"' in wf and "매시간" in report.UPD_JS, "자동 실행은 매시간 시도(안내 문구와 같아야 함)"

# CI 설치 목록은 requirements.txt의 부분집합(버전이 서로 어긋나면 안 됨)
ci = set((report.HERE / "requirements-ci.txt").read_text(encoding="utf-8").split())
assert ci <= set((report.HERE / "requirements.txt").read_text(encoding="utf-8").split()), "requirements-ci.txt가 requirements.txt와 다름"

# 보안: 로그인 창에서 입력값·화면·통신을 엿볼 수 있는 Playwright 기능을 쓰면 실패
src = open(report.__file__, encoding="utf-8").read()
snoop = re.findall(r"\.on\(|\.route\(|evaluate|expose_|tracing|record_|screenshot|keyboard|input_value|inner_text|\.content\(|add_init_script|\.request\b", src)
assert not snoop, f"report.py에 엿보기 기능 사용: {snoop}"
used = set(re.findall(r"\b(?:ctx|page)\.(\w+)", src))  # 허용 목록: 쿠키 읽기와 창 열고 닫기만
assert used <= {"cookies", "close", "clear_cookies", "pages", "new_page", "goto", "wait_for_timeout"}, used
print("OK")
