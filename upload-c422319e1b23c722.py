#!/usr/bin/env python3
"""지구 클랜 게시판 갱신 스크립트 (파이썬 표준 라이브러리만 사용).

python3 build.py              clashflex에서 클랜전·클랜원 데이터를 받아 지난번과 비교.
                              바뀐 게 없으면 'unchanged' 한 줄만 찍고 끝(페이지 안 만듦).
                              바뀌었으면 페이지를 새로 만들고 'changed: ...' 를 찍음.
python3 build.py --force      비교 없이 새로 만듦 (manual.json을 고쳤을 때 등).
python3 build.py --commit     (Claude 아티팩트용) 게시가 끝난 뒤 실행. 이번 데이터를 '지난번'으로 확정.
python3 build.py --autocommit (GitHub용) 만든 뒤 바로 '지난번'으로 확정. 게시 단계가 git 커밋이라 따로 확정할 필요 없음.

환경변수 CLAN_OUT 으로 페이지 저장 위치를 바꿀 수 있음 (기본 out/index.html).
"""
import json, sys, os, hashlib, time, datetime, urllib.request, urllib.parse

BASE = os.path.dirname(os.path.abspath(__file__))
API = "https://clashflex.com/api"
STATE = os.path.join(BASE, "state", "last.json")
PENDING = os.path.join(BASE, "state", "pending.json")
OUT = os.path.join(BASE, os.environ.get("CLAN_OUT", os.path.join("out", "index.html")))
TEMPLATE = os.path.join(BASE, "template.html")
MANUAL = os.path.join(BASE, "manual.json")
PLAYER_TTL_H = 20  # 랭킹용 개인 데이터(최고 트로피 등)는 이 시간에 한 번만 새로 받음


def get(path, tries=3):
    url = API + path
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "clan-board/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"fetch failed {path}: {last}")


def enc(tag):
    return urllib.parse.quote(tag, safe="")


def load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def ptime(s):
    return datetime.datetime.strptime(s, "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=datetime.timezone.utc)


def iso(t):
    return t.strftime("%Y%m%dT%H%M%S.000Z")


def kst_label(s):
    t = ptime(s) + datetime.timedelta(hours=9)
    return f"{t.month}월 {t.day}일 클랜전"


def fingerprint(war, members, manual_raw):
    """비교용 지문. 공격이 하나라도 늘거나 바뀌면 달라짐. 트로피는 넣지 않음(트로피만 바뀌면 그대로)."""
    w = {"state": war.get("state"), "prep": war.get("preparationStartTime"), "start": war.get("startTime"),
         "end": war.get("endTime"), "opp": (war.get("opponent") or {}).get("tag")}
    for side in ("clan", "opponent"):
        c = war.get(side) or {}
        w[side] = sorted([[m["tag"], m.get("mapPosition"), m.get("townhallLevel"),
                           sorted([[a.get("order"), a.get("defenderTag"), a.get("stars"), a.get("destructionPercentage")]
                                   for a in (m.get("attacks") or [])])] for m in c.get("members", [])])
    mem = sorted([[m["tag"], m["name"], m.get("role"), m.get("townHallLevel")] for m in members.get("members", [])])
    blob = json.dumps([w, mem, members.get("description"), hashlib.sha256(manual_raw).hexdigest()],
                      ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def write_free_output(war, now):
    """GitHub용: 자유공격 시작(종료 8시간 전)이 46분 안에 오면 그 시각을 알려 줌.
    워크플로가 이 값을 보고 '자유공격 1분 전 확인' 작업을 따로 돌림."""
    gho = os.environ.get("GITHUB_OUTPUT")
    if not gho or war.get("state") != "inWar" or not war.get("endTime"):
        return
    free = ptime(war["endTime"]) - datetime.timedelta(hours=8)
    left = (free - now).total_seconds()
    if 0 < left <= 46 * 60:
        with open(gho, "a", encoding="utf-8") as f:
            f.write(f"free_at={int(free.timestamp())}\nwar_end={war['endTime']}\n")


def war_key(war):
    return f"{war.get('preparationStartTime')}|{(war.get('opponent') or {}).get('tag')}"


def r1(x):
    return round(x + 1e-9, 1)


def fmt(x):
    return (f"{x:.1f}").rstrip("0").rstrip(".")


def build(war, members, manual, state, now):
    subs = set(manual["subTags"])
    excluded = {e["tag"]: e for e in manual["excluded"]}
    manual_absent = {e["tag"]: e for e in manual.get("manualAbsent", [])}
    manual_viol = {e["tag"]: e for e in manual.get("manualViolations", [])}
    role_of = {m["tag"]: m.get("role") for m in members.get("members", [])}
    name_to_tag = {m["name"]: m["tag"] for m in members.get("members", [])}
    nowiso = iso(now)
    key = war_key(war)

    # 공격을 처음 본 시각. 갱신 간격(10분 안팎)만큼 늦게 잡히므로 '그 시각 전에 이미 공격함'은 확실.
    # 자유공격 시작(종료 8시간 전) 전에 처음 본 공격만 위반 판단에 씀. 그 뒤에 처음 본 공격은 위반으로 보지 않음.
    seen = state.get("seen", {}) if state.get("seenKey") == key else {}

    def annotate(w, seen_map, judge_time):
        c = w.get("clan") or {}
        o = w.get("opponent") or {}
        opos = {m["tag"]: m for m in o.get("members", [])}
        end = ptime(w["endTime"]) if w.get("endTime") else None
        free_t = end - datetime.timedelta(hours=8) if end else None
        allatk = sorted([(a.get("order", 0), m, a) for m in c.get("members", []) for a in (m.get("attacks") or [])],
                        key=lambda x: x[0])
        best, cnt, out = {}, {}, {}
        for order, m, a in allatk:
            sk = str(order)
            if judge_time and sk not in seen_map:
                seen_map[sk] = nowiso
            fs = ptime(seen_map[sk]) if sk in seen_map else None
            n = cnt.get(m["tag"], 0) + 1
            cnt[m["tag"]] = n
            dt = a.get("defenderTag")
            dpos = opos.get(dt, {}).get("mapPosition")
            before_free = fs is not None and free_t is not None and fs < free_t
            viol = None
            if before_free:  # 부캐도 위반은 똑같이 잡음 (불참 정산에서만 부캐 제외)
                if n == 1 and dpos != m.get("mapPosition"):
                    same = next((t for t, x in opos.items() if x.get("mapPosition") == m.get("mapPosition")), None)
                    if not (same and best.get(same, 0) >= 3 and best.get(dt, 0) < 3):
                        viol = f"1공 {dpos}번 공격 · 동번호({m.get('mapPosition')}번) 아님"
                elif n >= 2 and best.get(dt, 0) >= 3:
                    viol = f"{n}공 {dpos}번 공격 · 이미 완파된 번호"
            best[dt] = max(best.get(dt, 0), a.get("stars", 0))
            out.setdefault(m["tag"], []).append({"n": n, "order": order, "pos": dpos, "stars": a.get("stars", 0),
                                                 "pct": a.get("destructionPercentage", 0), "viol": viol})
        return out

    clan = war.get("clan") or {}
    opp = war.get("opponent") or {}
    our_pos = {m["tag"]: m for m in clan.get("members", [])}
    annotated = annotate(war, seen, True)

    roster = []
    for m in sorted(clan.get("members", []), key=lambda x: x.get("mapPosition", 99)):
        atks = annotated.get(m["tag"], [])
        v = [a["viol"] for a in atks if a["viol"]]
        if m["tag"] in manual_viol:
            v.append(manual_viol[m["tag"]].get("reason", "대표 표시"))
        pre = excluded.get(m["tag"]) or manual_absent.get(m["tag"])
        roster.append({"pos": m.get("mapPosition"), "name": m["name"], "th": m.get("townhallLevel"),
                       "role": role_of.get(m["tag"]), "sub": m["tag"] in subs, "pre": bool(pre),
                       "preReason": (pre or {}).get("reason"), "attacks": atks, "viol": v})

    ouratk = sorted([{"order": a["order"], "from": r["pos"], "fromName": r["name"], "pos": a["pos"], "stars": a["stars"],
                      "pct": a["pct"], "viol": a["viol"]} for r in roster for a in r["attacks"]], key=lambda x: x["order"])
    oppatk = []
    for m in opp.get("members", []):
        for a in m.get("attacks") or []:
            d = our_pos.get(a.get("defenderTag"), {})
            oppatk.append({"order": a.get("order", 0), "from": m.get("mapPosition"), "pos": d.get("mapPosition"),
                           "posName": d.get("name"), "stars": a.get("stars", 0), "pct": a.get("destructionPercentage", 0)})
    oppatk.sort(key=lambda x: x["order"])

    # --- 끝난 클랜전 기록 (미참여자 → 옐로카드, 2연속 → 레드카드)
    history = state.get("history")
    if history is None:
        history = [{"key": s["key"], "label": s["label"], "endTime": s["endTime"], "estimated": False,
                    "absent": [{"name": n, "tag": name_to_tag.get(n)} for n in s["absentNames"]]}
                   for s in manual.get("warHistorySeed", [])]

    def finalize(w, estimated, seen_map):
        k = war_key(w)
        if any(h["key"] == k for h in history):
            return
        c = w.get("clan") or {}
        ab = [{"name": m["name"], "tag": m["tag"]} for m in sorted(c.get("members", []), key=lambda x: x.get("mapPosition", 99))
              if m["tag"] not in subs and m["tag"] not in excluded and m["tag"] not in manual_absent and not (m.get("attacks") or [])]
        an = annotate(w, dict(seen_map), False)
        viol = [{"name": m["name"], "why": a["viol"]} for m in c.get("members", []) for a in an.get(m["tag"], []) if a["viol"]]
        history.append({"key": k, "label": kst_label(w["endTime"]), "endTime": w["endTime"], "estimated": estimated,
                        "absent": ab, "viol": viol,
                        "score": [c.get("stars", 0), (w.get("opponent") or {}).get("stars", 0)]})

    prev, prev_seen = state.get("lastWar"), state.get("lastWarSeen")
    if prev and war_key(prev) != key and prev.get("state") in ("inWar", "warEnded"):
        if prev.get("state") == "warEnded":
            finalize(prev, False, state.get("seen", {}))
        elif prev_seen and prev.get("endTime") and ptime(prev_seen) >= ptime(prev["endTime"]) - datetime.timedelta(hours=2):
            finalize(prev, True, state.get("seen", {}))
    if war.get("state") == "warEnded":
        finalize(war, False, seen)
    history.sort(key=lambda h: h["endTime"])
    history = history[-12:]
    red = []
    if len(history) >= 2:
        a = {x["name"] for x in history[-2]["absent"]}
        red = [x for x in history[-1]["absent"] if x["name"] in a]

    # --- 클랜원 랭킹
    mem = {m["tag"]: m for m in members.get("members", [])}
    cache = state.get("players", {})
    rows = []
    for p in manual["ranking"]:
        t = p["tag"]
        info = cache.get(t, {})
        stale = not info.get("at") or (now - ptime(info["at"])) > datetime.timedelta(hours=PLAYER_TTL_H)
        if stale:
            try:
                bl = get(f"/player/{enc(t)}/battlelog")
                info = {"th": bl.get("townHallLevel"), "tr": bl.get("trophies", 0), "best": bl.get("bestTrophies", 0),
                        "at": nowiso}
                cache[t] = info
                time.sleep(0.3)
            except Exception:
                pass
        m = mem.get(t, {})
        th = m.get("townHallLevel") or info.get("th") or 0
        tr = info.get("tr", m.get("trophies", 0)) or 0
        best = info.get("best")
        bt = p.get("bt")
        w = th / 19
        town = r1(w * 30)
        unit = r1(w * p["army"] / 100 * 30)
        comp = r1(min(tr, 6000) / 6000 * 6 + min(best or 0, 6000) / 6000 * 4)
        auto = r1(town + unit + comp)
        btw = r1((bt or 0) * w)
        rows.append({"name": m.get("name", p["name"]), "role": m.get("role"), "th": th, "army": p["army"],
                     "maxed": p["maxed"], "sub": p["sub"], "league": (m.get("league") or {}).get("name"),
                     "tr": tr, "best": best, "note": p.get("note"), "bt": bt, "btw": btw, "town": town, "unit": unit,
                     "comp": comp, "auto": auto, "total": r1(auto + btw), "inClan": t in mem,
                     "absent": t in excluded or t in manual_absent})
    by_th = {}
    for r in rows:
        by_th.setdefault(r["th"], []).append(r["army"])
    for r in rows:
        reasons = []
        if r["army"] < 65:
            reasons.append(f"Army {r['army']}% (65% 미만)")
        avg = round(sum(by_th[r["th"]]) / len(by_th[r["th"]]))
        if avg - r["army"] >= 10:
            reasons.append(f"같은 TH 평균 {avg}%보다 {avg - r['army']}%p 낮음")
        if r["bt"] is not None and r["bt"] < 15:
            reasons.append(f"방타 평가 {fmt(r['bt'])}점 (15점 미만)")
        r["over"] = reasons
    rows.sort(key=lambda r: -r["total"])
    k = 0
    for i, r in enumerate(rows):
        r["rank"] = i + 1
        r["top"] = bool(r["inClan"] and not r["absent"] and k < 15)
        k += r["top"]

    data = {
        "built": nowiso, "title": manual["title"], "clanTag": manual["clanTag"],
        "memberCount": members.get("memberCount"),
        "war": {"state": war.get("state"), "teamSize": war.get("teamSize"), "apm": war.get("attacksPerMember", 2),
                "start": war.get("startTime"), "end": war.get("endTime"),
                "us": {"name": clan.get("name"), "stars": clan.get("stars", 0), "pct": clan.get("destructionPercentage", 0),
                       "attacks": clan.get("totalAttacks", 0)},
                "them": {"name": opp.get("name"), "stars": opp.get("stars", 0), "pct": opp.get("destructionPercentage", 0),
                         "attacks": opp.get("totalAttacks", 0)},
                "roster": roster, "ourAttacks": ouratk, "oppAttacks": oppatk},
        "rules": manual["rules"], "excluded": manual["excluded"], "subsList": manual["subs"], "events": manual["events"],
        "history": [{"label": h["label"], "absent": [x["name"] for x in h["absent"]], "estimated": h.get("estimated")}
                    for h in history], "red": [x["name"] for x in red],
        "ranking": rows, "rankingAsOf": manual.get("rankingAsOf"),
    }
    new_state = {"fp": None, "seenKey": key, "seen": seen, "history": history, "lastWar": war,
                 "lastWarSeen": nowiso, "players": cache}
    return data, new_state


def render(data):
    with open(TEMPLATE, encoding="utf-8") as f:
        tpl = f.read()
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")
    html = tpl.replace("/*__DATA__*/null", blob)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)


def main():
    args = sys.argv[1:]
    if "--commit" in args:
        p = load(PENDING, None)
        if not p:
            print("nothing to commit")
            return
        save(STATE, p)
        os.remove(PENDING)
        print("committed")
        return
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    tag = enc("#2CGCP0L8V")
    war = get(f"/clan/{tag}/war")
    members = get(f"/clan/{tag}/members")
    write_free_output(war, now)
    with open(MANUAL, "rb") as f:
        manual_raw = f.read()
    manual = json.loads(manual_raw)
    state = load(STATE, {})
    with open(TEMPLATE, "rb") as f:
        tpl_raw = f.read()
    fp = fingerprint(war, members, manual_raw + tpl_raw)  # 템플릿을 고쳐도 다시 만듦
    if fp == state.get("fp") and "--force" not in args:
        print("unchanged")
        return
    data, new_state = build(war, members, manual, state, now)
    new_state["fp"] = fp
    render(data)
    save(STATE if "--autocommit" in args else PENDING, new_state)
    w = data["war"]
    print(f"changed: {w['state']} 우리 {w['us']['stars']}별 {w['us']['attacks']}공 · 상대 {w['them']['stars']}별 {w['them']['attacks']}공 -> {OUT}")


if __name__ == "__main__":
    main()
