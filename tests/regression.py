"""NNH.html 회귀 검증 (159개 항목)
영역: PREVENT 계산 · 위험군 경계 · 필수 입력 · 지질 경계 · CAC · 특수군 · 역산출 · NNT · 입력 검증 · 연령 경계 · 복합 조건 · 출력 일관성(모순 문구 부정 검사) · 화면 모드 · 출력물 초기화·차단

준비 (Mac·Windows·Linux 공통, 1회):
    pip install playwright
    playwright install chromium
실행:
    python3 regression.py NNH.html preventr_coef.json preventr_ref.json
    (preventr_sysdata.rda 원본을 쓰려면 pip install pyreadr 후 두 번째 인자를 .rda로)
결과: 같은 폴더에 results.json 저장, 실패가 있으면 종료 코드 1 (GitHub Actions 등 자동 검증에 사용 가능)

기준 데이터: preventr 0.12.1 (MIT License, Copyright (c) 2024 preventr authors) — 2026-10-14 AHA HbA1c 정정 반영본
    preventr_coef.json   : PREVENT 계수표 (preventr R/sysdata.rda를 JSON으로 변환, pyreadr 불필요)
    preventr_sysdata.rda : 같은 계수표 원본
    preventr_ref.json    : preventr 공식 테스트값 (base·HbA1c·UACR × 남녀)
"""
import sys, json, math, random, re, os, shutil
from pathlib import Path
from playwright.sync_api import sync_playwright

HTML, RDA, REF = sys.argv[1], sys.argv[2], sys.argv[3]
class _DF(dict):                                   # pandas 없이 쓰는 최소 표 객체
    def __len__(self): return len(self['beta_coefficients'])
if RDA.endswith('.json'):                          # 권장: pyreadr 불필요
    COEF = {k: _DF(v) for k, v in json.load(open(RDA, encoding='utf-8')).items()}
else:                                              # .rda 원본 사용 시 pyreadr 필요
    import pyreadr
    COEF = pyreadr.read_r(RDA)
results = []  # (section, case, check, expected, actual, ok)

def rec(sec, case, check, exp, act, ok):
    results.append((sec, case, check, str(exp), str(act), bool(ok)))

# ───────── 독립 PREVENT 구현 (preventr 0.12.1 계수표 · 2026 정정 반영) ─────────
def feats(v, model, horizon):
    age = (v['age'] - 55) / 10
    nh = (v['tc'] - v['hdl']) * 0.02586 - 3.5
    hdl = (v['hdl'] * 0.02586 - 1.3) / 0.3
    s1 = (min(v['sbp'], 110) - 110) / 20; s2 = (max(v['sbp'], 110) - 130) / 20
    bmi = v['bmi'] if v['bmi'] is not None else 25   # BMI 계수는 HF에만 있음(호출부에서 HF 제외)
    b1 = (min(bmi, 30) - 25) / 5; b2 = (max(bmi, 30) - 30) / 5
    e1 = (min(v['egfr'], 60) - 60) / -15; e2 = (max(v['egfr'], 60) - 90) / -15
    dm, sm, bp, st = v['dm'], v['smoking'], v['bptx'], v['statin']
    x = [age] + ([age * age] if horizon == '30yr' else []) + [
        nh, hdl, s1, s2, dm, sm, b1, b2, e1, e2, bp, st, bp * s2, st * nh,
        age * nh, age * hdl, age * s2, age * dm, age * sm, age * b2, age * e1]
    if model == 'full':
        x += [0, 0, 1]                                    # SDI 미입력
    if model in ('full', 'uacr'):
        x += [math.log(v['uacr']), 0] if v['uacr'] else [0, 1]
    if model in ('full', 'hba1c'):
        h = (v['hba1c'] - 5.3) if v['hba1c'] else 0
        x += [h * (1 - dm), h * dm, 0] if v['hba1c'] else [0, 0, 1]
    return x + [1]

def prevent_ref(v):
    model = ('full' if v['hba1c'] and v['uacr'] else 'hba1c' if v['hba1c'] else 'uacr' if v['uacr'] else 'base')
    out = {}
    for hz in ('10yr', '30yr'):
        df = COEF[f'{model}_{hz}']
        x = feats(v, model, hz)
        assert len(x) == len(df), (model, hz, len(x), len(df))
        for o in ('total_cvd', 'ascvd', 'heart_failure'):
            if o == 'heart_failure' and v['bmi'] is None:
                out[f'{hz}_{o}'] = None; continue
            z = sum(a * b for a, b in zip(df[f"{v['sex']}_{o}"], x))
            out[f'{hz}_{o}'] = 1 / (1 + math.exp(-z))
    return model, out

JS_CALC = """(v)=>{const r=calcPREVENT_ALL(v.age,v.sex==='male'?'M':'F',v.tc-v.hdl,v.hdl,v.sbp,!!v.bptx,!!v.smoking,!!v.dm,v.egfr,v.uacr||0,v.hba1c||0,v.bmi||0,!!v.statin);
  return {model:r.model,'10yr_total_cvd':r.y10.total_cvd,'10yr_ascvd':r.y10.ascvd,'10yr_heart_failure':r.y10.heart_failure,
          '30yr_total_cvd':r.y30.total_cvd,'30yr_ascvd':r.y30.ascvd,'30yr_heart_failure':r.y30.heart_failure};}"""

# ───────── UI 조작 ─────────
JS_SET = """([vals, checks, cac])=>{
  document.querySelectorAll('input[type=number],input[type=text]').forEach(e=>{e.value=''});
  document.querySelectorAll('input[type=checkbox]').forEach(c=>{c.checked=false});
  document.querySelectorAll('select').forEach(s=>{s.value=''});
  document.querySelectorAll('input[name=sex]').forEach(r=>{r.checked=false});
  for(const [k,v] of Object.entries(vals)){
    if(k==='sex'){document.querySelector(`input[name=sex][value=${v}]`).checked=true; continue;}
    const e=document.getElementById(k); if(e) e.value=v;
  }
  for(const c of checks){const e=document.getElementById(c); if(e) e.checked=true;}
  if(cac){document.getElementById('cacMain').checked=true;
          ['cac0','cac1to99','cacCheck','cac300','cac1000','cacNgMild','cacNgMod'].forEach(id=>{const e=document.getElementById(id); if(e) e.checked=(id===cac);});}
  upd();
  const rows={}, all={};
  document.querySelectorAll('tr').forEach(r=>{const t=r.innerText.replace(/\\s+/g,' ').trim();
    const m=t.match(/^(LDL-C|Non-HDL-C|ApoB)[^/]*치료 전 \\/ 현재 \\/ 목표 (.+?) \\/ (.+?) \\/ (.+?)(?: eGFR.*)?$/);
    if(m && !window.__cur) window.__cur={};
    if(m && !all[m[1]]) all[m[1]]={pre:m[2].trim(),cur:m[3].trim()};
    if(m && !rows[m[1]]){ const t=m[4].trim(); const mm=t.match(/^(<\\d+ mg\\/dL|해당 없음[^)]*\\)|목표치 없음[^)]*\\)|미제시[^)]*\\))/); rows[m[1]]=mm?mm[1]:t; }});
  const emr=(document.getElementById('emrSummary')||{}).value||'';
  return {rec:((document.getElementById('accRecOut')||{}).innerText||'')+' || '+emr,
          ascvd:(document.getElementById('prevAscvdNum')||{}).innerText||'',
          hf:(document.getElementById('prevHfNum')||{}).innerText||'',
          tgt:rows, all:all, badge:(document.getElementById('riskBadge')||{}).innerText||'', body:document.body.innerText};
}"""

BASE = dict(age=55, sex='M', tc=200, hdl=50, ldl=125, tg=110, sbp=125, egfr=90, bmi=25)

def main():
    ref_cases = json.load(open(REF))
    with sync_playwright() as pw:
        try:
            b = pw.chromium.launch(headless=True)                      # playwright 내장 Chromium (Mac·Windows·Linux)
        except Exception:
            exe = shutil.which('google-chrome') or shutil.which('chromium') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
            b = pw.chromium.launch(headless=True, executable_path=exe, args=['--no-sandbox'])
        p = b.new_page(); errs = []
        p.on('pageerror', lambda e: errs.append(str(e)))
        p.goto(Path(HTML).resolve().as_uri()); p.wait_for_timeout(800)
        ui = lambda vals, checks=(), cac=None: p.evaluate(JS_SET, [vals, list(checks), cac])

        # ═══ A. PREVENT 계산 정확도 ═══
        S = 'A. PREVENT 계산'
        dflt = dict(age=50, sex='female', sbp=160, bptx=1, tc=200, hdl=45, statin=0, dm=1, smoking=0, egfr=90, bmi=35, hba1c=None, uacr=None)
        for rc in ref_cases:
            v = dict(dflt); a = rc['args']
            if 'sex' in a: v['sex'] = a['sex']
            if 'hba1c' in a: v['hba1c'] = float(a['hba1c'])
            if 'uacr' in a: v['uacr'] = float(a['uacr'])
            got = p.evaluate(JS_CALC, v)
            bad = [k for k, e in rc['exp'].items() if round(got[k], 3) != e]
            rec(S, f"preventr 공식 테스트값 {rc['name']} {rc['sex']}", '6개 위험도(10·30년 × CVD·ASCVD·HF) 소수 셋째 자리 일치',
                '일치', '일치' if not bad else f'불일치 {bad}', not bad)
        random.seed(20261201); maxdiff = 0; n = 0; models = {}
        for i in range(60):
            v = dict(age=random.randint(30, 79), sex=random.choice(['male', 'female']), sbp=random.randint(90, 200),
                     bptx=random.randint(0, 1), tc=random.randint(130, 320), hdl=random.randint(20, 100), statin=random.randint(0, 1),
                     dm=random.randint(0, 1), smoking=random.randint(0, 1), egfr=random.choice([15, 30, 45, 59, 60, 61, 75, 90, 120, 140]),
                     bmi=random.choice([18.5, 24.9, 29.9, 30, 30.1, 35, 45, None]),
                     hba1c=random.choice([None, None, 5.0, 5.7, 6.4, 7.5, 10.0]), uacr=random.choice([None, None, 5, 30, 300, 2000]))
            if v['hdl'] >= v['tc'] - 40: v['hdl'] = v['tc'] - 60
            model, exp = prevent_ref(v); got = p.evaluate(JS_CALC, v)
            models[model] = models.get(model, 0) + 1
            if got['model'] != {'uacr': 'acr'}.get(model, model): rec(S, f'무작위 #{i}', '모델 선택', model, got['model'], False)
            for k, e in exp.items():
                g_ = got[k]
                if e is None or g_ is None:
                    if (e is None) != (g_ is None): rec(S, f'무작위 #{i}', k, e, g_, False)
                    continue
                maxdiff = max(maxdiff, abs(g_ - e)); n += 1
        rec(S, f'무작위 60명 × 6개 위험도 (모델 분포 {models})', '독립 구현과 최대 차이 < 1e-9',
            '< 1e-9', f'{maxdiff:.1e} (n={n})', maxdiff < 1e-9)

        # ChatGPT 제안 표준 환자 10명 (나머지 변수 고정: TC 200, HDL 50, SBP 130, 흡연·혈압약·스타틴 없음, BMI 25)
        std = [('남',55,90,0,None,None,'정상'),('여',55,90,0,None,None,'정상'),('남',65,90,1,7.5,None,'당뇨'),('여',65,45,0,None,None,'CKD'),
               ('남',60,45,1,7.5,60,'당뇨+UACR'),('여',50,90,0,6.2,None,'HbA1c 상승'),('남',70,30,1,7.5,None,'CKD+당뇨'),
               ('여',75,90,0,None,None,'고령'),('남',45,90,0,None,None,'젊은 성인'),('여',60,90,0,6.0,40,'HbA1c+UACR')]
        worst = 0
        for sx, ag, eg, dmv, a1c, ua, lab in std:
            v = dict(age=ag, sex='male' if sx == '남' else 'female', sbp=130, bptx=0, tc=200, hdl=50, statin=0, dm=dmv, smoking=0, egfr=eg, bmi=25, hba1c=a1c, uacr=ua)
            model, exp = prevent_ref(v); got = p.evaluate(JS_CALC, v)
            d = max(abs(got[k] - e) for k, e in exp.items()); worst = max(worst, d)
            rec(S, f'표준 환자: {sx} {ag}세 eGFR {eg} {lab}', f'{model} 모델 6개 위험도 독립 구현과 일치 (10년 ASCVD {exp["10yr_ascvd"]*100:.1f}%)', '< 1e-9', f'{d:.1e}', d < 1e-9 and got['model'] == {'uacr': 'acr'}.get(model, model))

        # ═══ B. 위험군 경계 (반올림 전 실제값 판정) ═══
        S = 'B. 위험군 경계'
        exp_cat = [(2.96, '저위험', 'lo'), (2.999, '저위험', 'lo'), (3.0, '경계위험', 'no'), (4.96, '경계위험', 'no'),
                   (5.0, '중간위험', 'mo'), (9.96, '중간위험', 'mo'), (9.999, '중간위험', 'mo'), (10.0, '고위험', 'hi')]
        for risk, cat, c in exp_cat:
            got = p.evaluate("""(r)=>{const pc=preventClass(r,125,false,false,90,55,'M',125,false,false,50,0,110,false,5);
                const a=accRec(55,r,125,false,false,false,0,110,false,false,5,90); return [pc.cat, a.c, rf(r)];}""", risk)
            rec(S, f'PREVENT {risk}%', '위험군 / 권고 / 표시', f'{cat} / {c} / 경계 넘지 않는 표시',
                f'{got[0]} / {got[1]} / {got[2]}%', got[0] == cat and got[1] == c and not (risk < 10 and float(got[2]) >= {'lo': 3, 'no': 5, 'mo': 10}.get(c, 99)))

        # ═══ C. 필수 입력 ═══
        S = 'C. 필수 입력'
        r = ui({**BASE, 'egfr': ''}); rec(S, 'eGFR 미입력', '결과 미표시', '결과 없음', r['ascvd'] or '(빈칸)', '채우면' in r['rec'] and not re.search(r'\d', r['ascvd']))
        r = ui({**BASE, 'egfr': '45'}); rec(S, 'eGFR 45', '결과 표시', '수치', r['ascvd'], bool(re.search(r'\d', r['ascvd'])))
        r1 = ui({**BASE, 'bmi': ''}); r2 = ui(BASE)
        rec(S, 'BMI 미입력', 'HF = "BMI 입력 필요", ASCVD는 BMI 입력 시와 동일', f'BMI 입력 필요 / {r2["ascvd"]}', f'{r1["hf"]} / {r1["ascvd"]}',
            r1['hf'] == 'BMI 입력 필요' and r1['ascvd'] == r2['ascvd'])
        r = ui({**BASE, 'sbp': ''}); rec(S, 'SBP 미입력', '결과 미표시', '결과 없음', r['ascvd'] or '(빈칸)', not re.search(r'\d', r['ascvd']))

        # ═══ D. 지질 경계값 ═══
        S = 'D. 지질 경계'
        for ldl, sev in [(189, False), (190, True)]:
            r = ui({**BASE, 'ldl': ldl, 'tc': ldl + 60})
            rec(S, f'LDL-C {ldl}', '중증 고콜레스테롤혈증 경로', '해당' if sev else '비해당', '해당' if '중증 고콜레스테롤혈증' in r['rec'] else '비해당', ('중증 고콜레스테롤혈증' in r['rec']) == sev)
        for nh, sev in [(219, False), (220, True)]:
            r = ui({**BASE, 'ldl': 170, 'tc': 50 + nh})
            rec(S, f'non-HDL-C {nh}', '중증 고콜레스테롤혈증 경로', '해당' if sev else '비해당', '해당' if '중증 고콜레스테롤혈증' in r['rec'] else '비해당', ('중증 고콜레스테롤혈증' in r['rec']) == sev)
        for ab, sev in [(139, False), (140, True)]:
            r = ui({**BASE, 'ldl': 170, 'tc': 240, 'apob': ab})
            rec(S, f'apoB {ab}', '중증 고콜레스테롤혈증 경로', '해당' if sev else '비해당', '해당' if '중증 고콜레스테롤혈증' in r['rec'] else '비해당', ('중증 고콜레스테롤혈증' in r['rec']) == sev)
        # 기대값은 임상 조건으로 독립 지정 (프로그램 내부 함수 사용 안 함)
        for name, vals, chk, exp in [
            ('LDL-C 200, 45세 여, 추가 위험인자 없음', dict(age=45, sex='F', tc=270, hdl=55, ldl=200, tg=100, sbp=118, egfr=95, bmi=23), [], '<100'),
            ('LDL-C 200, 58세 남 (남 ≥55세 = 위험인자)', dict(age=58, sex='M', tc=270, hdl=50, ldl=200, tg=100, sbp=118, egfr=95, bmi=23), [], '<70'),
            ('LDL-C 200, 45세 여 + 흡연', dict(age=45, sex='F', tc=270, hdl=55, ldl=200, tg=100, sbp=118, egfr=95, bmi=23), ['smoker'], '<70'),
            ('LDL-C 200, 45세 여 + HeFH 확진', dict(age=45, sex='F', tc=270, hdl=55, ldl=200, tg=100, sbp=118, egfr=95, bmi=23), ['heFH'], '<70')]:
            r = ui(vals, chk); t = r['tgt'].get('LDL-C', '')
            rec(S, name, '중증 고콜레스테롤혈증 LDL-C 목표 (권고 3: <100 / 권고 4: <70)', exp, t, t.startswith(exp))
        HT = dict(BASE, age=60, sbp=145, tc=220, hdl=42, ldl=140)   # 중간위험 수준 1차 예방
        for tg, ab_ok in [(149, False), (150, True), (499, True), (500, False)]:
            r = ui({**HT, 'tg': tg}); t = r['tgt'].get('ApoB', '')
            rec(S, f'TG {tg} (1차 예방)', 'apoB 목표 표시 여부(TG 150–499만)', '표시' if ab_ok else '해당 없음', t, t.startswith('<') == ab_ok)
        for tg, g500, g1000 in [(499, False, False), (500, True, False), (999, True, False), (1000, True, True)]:
            r = ui({**HT, 'tg': tg})
            a500 = 'TG ≥500' in r['rec']; a1000 = 'TG ≥1000' in r['rec']
            rec(S, f'TG {tg}', 'TG ≥500 / ≥1000 경로', f'{g500} / {g1000}', f'{a500} / {a1000}', a500 == g500 and a1000 == g1000)
        r = ui({**HT, 'tg': 650}); np_ = '지속되면' in r['rec']
        r = ui({**HT, 'tg': 650}, ['tgPersist']); pp_ = '지속적 TG ≥500' in r['rec']
        rec(S, 'TG 650 (지속성 미확인 / 확인)', '약제 문구: 미확인이면 "지속되면 고려", 확인이면 바로 추가', 'True / True', f'{np_} / {pp_}', np_ and pp_)
        r = ui({**HT, 'tg': 650}, ['ascvdHx']); a_ = 'PREVENT 미적용' in r['rec'] and 'PREVENT-ASCVD 10년 위험 추정' not in r['rec']
        rec(S, 'ASCVD + TG 650', 'TG 경로에서 PREVENT 미적용 표시', 'PREVENT 미적용', 'OK' if a_ else 'PREVENT 표시됨', a_)
        r = ui({**HT, 'tg': 650, 'ldl': 170, 'tc': 240}, ['heFH']); h_ = 'HeFH 확진 — PREVENT 미적용' in r['rec']
        rec(S, 'HeFH + TG 650', 'TG 경로에서 PREVENT 미적용 표시', 'PREVENT 미적용', 'OK' if h_ else 'PREVENT 표시됨', h_)
        r = ui({**HT, 'tg': 300}, ['tgPersist']); g_ = 'PREVENT-ASCVD 10년 위험 추정' in r['rec']
        rec(S, '일반 1차 예방 + 지속 TG 300', 'TG 경로에서 PREVENT 표시 유지', 'PREVENT 표시', 'OK' if g_ else '누락', g_)
        r = ui({**HT, 'ldl': 220, 'tc': 300, 'tg': 650})
        s_ = '중증 고콜레스테롤혈증 — PREVENT 미적용' in r['rec']
        rec(S, 'LDL-C 220 + TG 650', 'TG 경로에서 PREVENT 미적용 표시', 'PREVENT 미적용', 'OK' if s_ else 'PREVENT 표시됨', s_)
        both = '중증 고콜레스테롤혈증' in r['rec'] and 'TG ≥500' in r['rec']
        rec(S, 'LDL-C 220 + TG 650', 'LDL 경로와 TG 경로 병렬 표시', '둘 다', '둘 다' if both else '한쪽만', both)

        # ═══ E. CAC ═══
        S = 'E. CAC'
        CA = dict(BASE, age=60, sbp=140, tc=215, hdl=45, ldl=135, tg=130)
        r0 = ui(CA); rec(S, '기준 환자', 'PREVENT 10년 ASCVD', '5–10% (중간위험)', r0['ascvd'], 5 <= float(r0['ascvd'].rstrip('%')) < 10)
        for cac, tgt in [('cac1to99', '<100'), ('cacCheck', '<70'), ('cac300', '<70'), ('cac1000', '<55')]:
            r = ui(CA, cac=cac); t = r['tgt'].get('LDL-C', '')
            rec(S, {'cac1to99': 'CAC 1–99', 'cacCheck': 'CAC 100–299', 'cac300': 'CAC 300–999', 'cac1000': 'CAC ≥1000'}[cac], 'LDL-C 목표', tgt, t, t.startswith(tgt))
        r = ui(CA, cac='cacCheck'); rec(S, 'CAC 100–299', 'apoB 목표 (Figure 1: CAC 100–999 → <70)', '<70', r['tgt'].get('ApoB'), str(r['tgt'].get('ApoB', '')).startswith('<70'))
        r = ui(CA, cac='cac1000'); rec(S, 'CAC ≥1000', 'apoB 목표', '<55', r['tgt'].get('ApoB'), str(r['tgt'].get('ApoB', '')).startswith('<55'))
        r = ui(CA, cac='cac0'); defer = bool(re.search(r'CAC\s*=?\s*0', r['rec'])) and bool(re.search(r'유예|재검|보류|연기', r['rec']))
        rec(S, 'CAC 0', '스타틴 유예·재검 안내', '안내 있음', '있음' if defer else r['rec'][:80], defer)

        # ═══ F. 특수군 ═══
        S = 'F. 특수군'
        def case(name, vals, checks, must, tgt=None, cac=None):
            r = ui(vals, checks, cac); ok = all(m in r['rec'] for m in must)
            t = r['tgt'].get('LDL-C', '')
            if tgt is not None: ok = ok and t.startswith(tgt)
            rec(S, name, f"권고에 {must}" + (f", LDL 목표 {tgt}" if tgt else ''), ' · '.join(must) + (f' / {tgt}' if tgt else ''),
                ('포함' if all(m in r['rec'] for m in must) else '누락') + (f' / {t}' if tgt else ''), ok)
            return r
        DML = dict(age=50, sex='F', tc=180, hdl=60, ldl=100, tg=100, sbp=118, egfr=95, bmi=23)
        r = case('당뇨 50세 여, 위험 낮음', DML, ['dm'], ['당뇨병 (40–75세)', '중등강도'], '<100')
        rec(S, '당뇨 50세 여, 위험 낮음', 'apoB 목표', '<90', r['tgt'].get('ApoB'), str(r['tgt'].get('ApoB', '')).startswith('<90'))
        r = case('당뇨 68세 남, PREVENT 높음', dict(age=68, sex='M', tc=230, hdl=38, ldl=150, tg=140, sbp=155, egfr=70, bmi=29), ['dm', 'bpTx', 'smoker'], ['고강도'], '<70')
        rec(S, '당뇨 68세 남, PREVENT 높음', 'apoB 목표', '<70', r['tgt'].get('ApoB'), str(r['tgt'].get('ApoB', '')).startswith('<70'))
        case('ASCVD 기왕력', BASE, ['ascvdHx'], ['2차 예방', '고강도'], '<70')
        case('ASCVD 초고위험', BASE, ['ascvdHx', 'veryHigh'], ['초고위험'], '<55')
        r = case('CKD eGFR 45, 50세 (PREVENT 경계위험)', {**BASE, 'age': 50, 'egfr': 45}, [], ['CKD', '중등강도'], '<100')
        rec(S, 'CKD eGFR 45, 50세 (PREVENT 경계위험)', '"공동 의사결정"으로 남지 않음', '위험도 무관 스타틴', 'OK' if '공동 의사결정' not in r['rec'].split(' || ')[0] else '공동 의사결정 표시', '공동 의사결정' not in r['rec'].split(' || ')[0])
        r = ui({**BASE, 'age': 35, 'egfr': 45}); abs_ckd = 'CKD (eGFR 15–59) + 나이' in r['rec']
        rec(S, 'CKD eGFR 45, 35세', '위험도 무관 CKD 적응증 미적용(40세 미만은 위험증강인자)', '미적용', '적용' if abs_ckd else '미적용', not abs_ckd)
        r = case('HIV 50세 (PREVENT 경계위험)', {**BASE, 'age': 50, 'sbp': 135}, ['enhHiv'], ['HIV', '중등강도'], '<100')
        r = case('eGFR 12, 비투석 (CKD G5)', {**BASE, 'egfr': 12}, [], ['CKD', 'G5 비투석', '스타틴'], '<100')
        rec(S, 'eGFR 12, 비투석 (CKD G5)', '투석 제한 미적용', '투석 경로 아님', '투석 경로' if '유지 투석' in r['rec'] else '비투석 CKD', '유지 투석 중' not in r['rec'])
        r = case('eGFR 12, 유지 투석', {**BASE, 'egfr': 12}, ['dialysis'], ['유지 투석'])
        rec(S, 'eGFR 12, 유지 투석', 'LDL 목표', '목표치 없음', r['tgt'].get('LDL-C'), '없음' in str(r['tgt'].get('LDL-C')))
        r = case('eGFR 12, 유지 투석 + 스타틴 복용 중', {**BASE, 'egfr': 12, 'postLdl': 80, 'postTc': 150, 'postHdl': 50, 'postTg': 100}, ['dialysis', 'onStatin'], ['유지 투석', '유지'])
        case('eGFR 12 + 당뇨, 유지 투석', {**BASE, 'egfr': 12}, ['dm', 'dialysis'], ['유지 투석'])
        case('eGFR 25 + 투석 미체크 (CKD G4)', {**BASE, 'egfr': 25}, [], ['CKD', '중등강도'], '<100')
        case('HeFH 확진, LDL 170', {**BASE, 'ldl': 170, 'tc': 240}, ['heFH'], ['HeFH', '고강도'], '<70')
        case('25세, LDL 165', {**BASE, 'age': 25, 'ldl': 165, 'tc': 235}, [], ['30세 미만', '중등강도'])
        case('당뇨 + CAC 300 (더 엄격한 쪽)', DML, ['dm'], [], '<70', cac='cac300')

        # 목표값과 정확히 같은 LDL-C → 미달성
        r = ui({**BASE, 'ldl': 100, 'tc': 175}, ['ascvdHx', 'onStatin'])
        p.evaluate("()=>{document.getElementById('postLdl').value=70; document.getElementById('postTc').value=125; document.getElementById('postHdl').value=50; document.getElementById('postTg').value=110; upd();}")
        t = p.evaluate("()=>document.getElementById('accRecOut').innerText")
        rec(S, 'ASCVD, 치료 중 LDL-C 70 (목표 <70)', '목표 달성으로 표시하지 않음', '미달', '달성 표시' if re.search(r'목표 <70 mg/dL 달성', t) else '미달 표시', not re.search(r'목표 <70 mg/dL 달성', t))
        r = ui({**DML, 'ldl': 99, 'tc': 179}, ['dm']); e99 = '범위 내' in r['rec']
        r = ui(DML, ['dm']); e100 = '범위 내' in r['rec']
        rec(S, '당뇨, LDL-C 99 vs 100 (목표 <100)', '99만 "목표 범위 내"', 'True / False', f'{e99} / {e100}', e99 and not e100)

        # ═══ G. 스타틴 역산출 ═══
        S = 'G. 역산출'
        ui({**BASE, 'ldl': '', 'tc': '', 'hdl': '', 'tg': ''}, ['onStatin'])
        got = p.evaluate("""()=>{const s=document.getElementById('backCalcIntensity'); s.value='high';
            const set=(i,v)=>{document.getElementById(i).value=v}; set('postLdl',70); set('postTc',150); set('postHdl',52.5); set('postTg',90);
            window.alert=()=>{}; runBackCalc();
            return ['ldl','tc','hdl','tg'].map(i=>document.getElementById(i).value);}""")
        rec(S, '고강도, 치료 후 LDL 70 · TC 150 · HDL 52.5 · TG 90', '치료 전 추정 LDL · TC · HDL · TG', '140 · 238 · 50 · 100', ' · '.join(got), got == ['140', '238', '50', '100'])
        got = p.evaluate("""()=>{const v=id=>parseFloat(document.getElementById(id).value);
            const b=calcPREVENT_ALL(55,'M',v('tc')-v('hdl'),v('hdl'),125,false,false,false,90,0,0,25,false);
            const t=calcPREVENT_ALL(55,'M',150-52.5,52.5,125,false,false,false,90,0,0,25,true);
            return [riskR(b.y10.ascvd*100), riskR(t.y10.ascvd*100), document.getElementById('prevAscvdNum').innerText];}""")
        rec(S, '역산출 후 위험군', '화면 PREVENT = 치료 전(역산출) 값·statin=0', f'{got[0]:.1f}%', got[2], got[2] == f'{got[0]:.1f}%')
        rec(S, '역산출 후 치료 중 위험도', '치료 중(statin=1) 위험도는 치료 전보다 낮음', '< 치료 전', f'{got[1]:.2f}% vs {got[0]:.2f}%', got[1] < got[0])

        # ═══ H. NNT ═══
        S = 'H. NNT'
        for risk in (2.0, 2.86, 5.0, 6.73, 12.0):
            got = p.evaluate("""(r)=>[Math.round(1/(r/100*0.35)), Math.round(1/(r/100*0.45))]""", risk)
            mo_ok = (100 / got[0] >= 1.1) == (risk >= 3.15)  # 순이득 판정 기준(ratio ≥1.1)
            rec(S, f'Figure 4 NNT @ {risk}%', '중등 1/(r×35%) · 고강도 1/(r×45%)', f'{round(100/(risk*0.35))} · {round(100/(risk*0.45))}', f'{got[0]} · {got[1]}',
                got == [round(100 / (risk * 0.35)), round(100 / (risk * 0.45))])
        r = ui(CA)
        fig = p.evaluate("""()=>[...document.querySelectorAll('#nntSummary table tr')].map(tr=>[...tr.cells].map(c=>c.innerText.trim()))""")
        risk_d = p.evaluate("()=>parseFloat(document.getElementById('prevAscvdNum').innerText)")
        rk = p.evaluate("()=>{const v=id=>parseFloat(document.getElementById(id).value); const r=calcPREVENT_ALL(v('age'),'M',v('tc')-v('hdl'),v('hdl'),v('sbp'),false,false,false,v('egfr'),0,0,v('bmi'),false); return r.y10.ascvd*100;}")
        for lab, rrr, nnd in [('중등강도', 35, 100), ('고강도', 45, 33)]:
            row = next((x for x in fig if x and x[0].startswith(lab)), None)
            en = round(100 / (rk * rrr / 100)); ratio = nnd / en
            ev = 'ASCVD 예방 수 > 신규 당뇨 수' if ratio >= 1.1 else '두 사건 수 비슷' if ratio >= 0.9 else '신규 당뇨 수 > ASCVD 예방 수'
            act = f'{row[1]} · {row[2]} · {row[4].split(" (")[0]}' if row else '표 없음'
            rec(S, f'화면 Figure 4 표 — {lab} (PREVENT {rk:.2f}%)', 'NNT · NND · 판정 (독립 계산)', f'{en} · {nnd} · {ev}', act, bool(row) and row[1] == str(en) and row[2] == str(nnd) and row[4].startswith(ev))
        body = r['body']
        rrr = p.evaluate("()=>statinRRR(135,false)")
        risk = float(r['ascvd'].rstrip('%'))
        p_nnt = p.evaluate("()=>{const t=document.getElementById('nntBadge').textContent; return t;}")
        exp_nnt = round(1 / (risk / 100 * round(rrr, 1) / 100))
        rec(S, f'개인 NNT (PREVENT {risk}%, LDL 135, 중등강도)', '1/(위험 × CTT RRR)', f'NNT {exp_nnt} (±1, 표시 반올림)', p_nnt, abs(int(re.sub(r'\D', '', p_nnt)) - exp_nnt) <= 1)
        cor_leak = bool(re.search(r'NNT[^\n]{0,60}Class I|Class IIa 범위', body))
        rec(S, 'NNT 해석 문구', 'NNT를 COR 등급과 연결하지 않음', '연결 없음', '연결 있음' if cor_leak else '연결 없음', not cor_leak)

        # ═══ I. 입력 검증 ═══
        S = 'I. 입력 검증'
        for name, vals, blocked in [('eGFR −5', {**BASE, 'egfr': -5}, True), ('HDL-C > TC (TC 200, HDL 210)', {**BASE, 'hdl': 210}, True),
                                    ('HDL-C 0', {**BASE, 'hdl': 0}, True), ('UACR −30', {**BASE, 'uacr': -30}, True), ('HbA1c −1', {**BASE, 'hba1c': -1}, True),
                                    ('치료 후 HDL > 치료 후 TC', {**BASE, 'postTc': 120, 'postHdl': 130, 'postLdl': 60}, True)]:
            chk = ['onStatin'] if 'post' in ''.join(vals) else []
            r = ui(vals, chk); blk = '입력값 오류' in r['rec'] and not re.search(r'\d', r['ascvd'])
            rec(S, name, '계산 차단', '차단', '차단' if blk else f'계산됨 ({r["ascvd"]})', blk == blocked)
        r = ui({**BASE, 'ldl': 180}); w = 'non-HDL-C' in r['rec'] and '입력값 확인' in r['rec'] and bool(re.search(r'\d', r['ascvd']))
        rec(S, 'LDL-C 180 > non-HDL-C 150', '계산은 하되 불일치 경고', '경고 + 계산', '경고 + 계산' if w else r['rec'][:60], w)
        r = ui({**BASE, 'tc': 340, 'ldl': 250}); w = 'PREVENT 개발 범위 밖' in r['rec']
        rec(S, 'TC 340 (PREVENT 개발 범위 130–320 밖)', '범위 밖 경고 (계산은 함)', '경고', '경고' if w else '없음', w)
        r = ui(BASE); w = '입력값 확인' not in r['rec'] and 'PREVENT 개발 범위 밖' not in r['rec']
        rec(S, '정상 기준 환자', '불필요한 경고 없음', '경고 없음', '경고 없음' if w else '경고 표시', w)

        # ═══ J. 연령 경계 ═══
        S = 'J. 연령 경계'
        for ag, s10, s30 in [(29, False, False), (30, True, True), (59, True, True), (60, True, False), (79, True, False), (80, False, False)]:
            r = ui({**BASE, 'age': ag})
            sub = p.evaluate("()=>(document.getElementById('prevAscvd30Sub')||{}).innerText||''")
            got10 = bool(re.search(r'\d', r['ascvd'])); got30 = bool(re.search(r'30년: [\d.]+%', sub))
            rec(S, f'{ag}세', '10년 PREVENT 표시 / 30년 PREVENT 표시', f'{s10} / {s30}', f'{got10} / {got30} ({sub})', got10 == s10 and got30 == s30)

        # ═══ K. 복합 조건 ═══
        S = 'K. 복합 조건'
        r = ui({**BASE, 'ldl': 220, 'tc': 300, 'tg': 200}, ['tgPersist']); k = '중증 고콜레스테롤혈증 — PREVENT 미적용' in r['rec']
        rec(S, 'LDL-C 220 + 지속 TG 200', 'TG 경로 PREVENT 미적용', '미적용', 'OK' if k else 'PREVENT 표시', k)
        r = ui({**BASE, 'ascvd': 1}, ['ascvdHx']); k = 'PREVENT 미적용' in r['badge']
        rec(S, 'ASCVD 환자 위험도 카드', 'PREVENT 수치를 참고값으로 표시', '참고값 표시', r['badge'][:40], k)
        r = ui({**BASE, 'ldl': 200, 'tc': 270}); k = 'PREVENT 미적용' in r['badge'] and '참고값' in r['rec']
        rec(S, 'LDL-C 200 위험도 카드·EMR', 'PREVENT 참고값 표시', '참고값 표시', r['badge'][:40], k)
        ap = dict(BASE, ldl=180, tc=255, apob=140, postLdl=65, postTc=135, postHdl=52, postTg=100)
        r = ui(ap, ['onStatin']); cur = r['all'].get('ApoB', {}).get('cur', '')
        rec(S, 'apoB 치료 전 140 측정 · 치료 후 미측정', '현재 apoB를 140(측정값)으로 표시하지 않음', '~추정값', cur, cur.startswith('~') and '140' not in cur)
        r = ui({**ap, 'postApob': 65}, ['onStatin']); cur = r['all'].get('ApoB', {}).get('cur', '')
        rec(S, 'apoB 치료 전 140 · 치료 후 65 측정', '현재 apoB = 65 측정값', '65 mg/dL', cur, cur.startswith('65'))
        dmi = dict(age=58, sex='M', tc=180, hdl=40, ldl=110, tg=220, sbp=135, egfr=85, bmi=27, postLdl=85, postTc=160, postHdl=42, postTg=200)
        r = ui(dmi, ['dm', 'bpTx', 'onStatin', 'tgPersist']); k1 = '최대내약 용량 여부 미확인' in r['rec'] and 'Icosapent ethyl 2 g bid 추가' not in r['rec']
        rec(S, '당뇨 + 지속 TG 200, 스타틴 복용(최대내약 미확인), LDL-C 85', '스타틴 최적화 우선', '최적화 우선', 'OK' if k1 else '바로 IPE', k1)
        r = ui(dmi, ['dm', 'bpTx', 'onStatin', 'tgPersist', 'maxTolStatin']); k2 = 'Icosapent ethyl 2 g bid 추가' in r['rec']
        rec(S, '같은 환자, 최대내약 용량 확인', 'IPE 추가 고려(COR 2b)', 'IPE', 'IPE' if k2 else '없음', k2)
        r = ui(dict(age=55, sex='F', tc=200, hdl=55, ldl=120, tg=110, sbp=125, egfr=90, bmi=25), ['dm'], cac='cac0')
        k = '당뇨병 (40–75세)' in r['rec'] and '스타틴 유예 합리적' not in r['rec']
        rec(S, 'CAC 0 + 당뇨병', 'CAC 0만으로 스타틴 유예하지 않음', '당뇨 경로 유지', 'OK' if k else '유예됨', k)
        r = ui({**BASE, 'ldl': 190, 'tc': 260}, cac='cac0'); k = '중증 고콜레스테롤혈증' in r['rec'] and '스타틴 유예 합리적' not in r['rec']
        rec(S, 'CAC 0 + LDL-C 190', '중증 고콜레스테롤혈증 경로 유지', '유지', 'OK' if k else '유예됨', k)

        # ═══ L. 복합 시나리오 · 출력 일관성 (모순 문구 부정 검사 포함) ═══
        S = 'L. 복합·일관성'
        emr_of = lambda r: (r['rec'].split(' || ') + [''])[1]
        rec_of = lambda r: r['rec'].split(' || ')[0]
        nntb = lambda: p.evaluate("()=>document.getElementById('nntBadge').textContent")
        nnts = lambda: p.evaluate("()=>(document.getElementById('nntSummary')||{}).innerText||''")
        def chk(name, what, ok, exp='OK', act=None): rec(S, name, what, exp, act if act is not None else ('OK' if ok else '불일치'), ok)

        r = ui({**BASE, 'egfr': 12}, ['ascvdHx', 'dialysis'])
        chk('ASCVD + 유지 투석', '2차 예방 목표 <70 + 투석 주의 안내', r['tgt'].get('LDL-C', '').startswith('<70') and 'ASCVD + 유지 투석' in rec_of(r))
        r = ui({**BASE, 'egfr': 12}, ['dm'])
        chk('당뇨 + CKD G5 비투석', '스타틴 적응증 유지, 투석 경로 아님', '유지 투석' not in r['rec'] and r['tgt'].get('LDL-C', '').startswith('<'))
        r = ui({**BASE, 'ldl': 200, 'tc': 270}, cac='cac0')
        chk('LDL-C 200 + CAC 0', '중증 고콜레스테롤혈증 경로 유지(유예 안 함)', '중증 고콜레스테롤혈증' in r['rec'] and '스타틴 유예 합리적' not in r['rec'])
        r = ui(BASE, ['ascvdHx'], cac='cac1to99')
        chk('ASCVD + CAC 1–99', 'LDL 목표가 <100으로 완화되지 않음', r['tgt'].get('LDL-C', '').startswith('<70'), '<70', r['tgt'].get('LDL-C'))
        r = ui(BASE, ['ascvdHx', 'statinIntol'])
        chk('ASCVD + 스타틴 불내성', '불내성 경로(비스타틴 대안) 표시', '불내성' in r['rec'])
        r = ui({**BASE, 'tg': 1000}, ['ascvdHx'])
        chk('ASCVD + TG 1000', '2차 예방과 TG ≥1000 췌장염 예방 병행', '2차 예방' in r['rec'] and 'TG ≥1000' in r['rec'])
        r = ui({**BASE, 'ldl': 170, 'tc': 240, 'tg': 300}, ['heFH', 'tgPersist']); e = emr_of(r)
        chk('HeFH + 지속 TG 300 — 권고', 'TG 경로 PREVENT 미적용', 'HeFH 확진 — PREVENT 미적용' in rec_of(r))
        chk('HeFH + 지속 TG 300 — EMR', 'EMR에 "PREVENT 기반" 문구 없음', 'PREVENT 기반' not in e, '없음', '없음' if 'PREVENT 기반' not in e else '있음')
        chk('HeFH + 지속 TG 300 — 위험도 카드', 'PREVENT 참고값 표시', 'PREVENT 미적용' in r['badge'])
        chk('HeFH + 지속 TG 300 — NNT', 'PREVENT 기반 개인 NNT 미산출', nntb() == 'NNT —', 'NNT —', nntb())
        r = ui({**BASE, 'age': 80})
        chk('80세 — NNT', '화면 NNT 미산출', nntb() == 'NNT —', 'NNT —', nntb())
        chk('80세 — EMR', 'EMR에 NNT 수치 없음', 'NNT ≈' not in emr_of(r) and '개인 NNT 미산출' in emr_of(r))
        r = ui({**BASE, 'age': 80}, ['ascvdHx'])
        chk('80세 + ASCVD', '2차 예방 유지 + RCT 기반 NNT 표시', r['tgt'].get('LDL-C', '').startswith('<70') and '2차 예방 NNT' in nnts())
        r = ui({**BASE, 'age': 25, 'ldl': 190, 'tc': 260})
        chk('25세 + LDL-C 190', 'PREVENT 없이 중증 고콜레스테롤혈증 치료, NNT 미산출', '중증 고콜레스테롤혈증' in r['rec'] and nntb() == 'NNT —')
        r = ui({**BASE, 'ldl': 180, 'tc': 255}, ['onStatin']); e = emr_of(r)
        cur = r['all'].get('LDL-C', {}).get('cur', '')
        chk('치료 전 LDL 180, 치료 후 미입력 — 표', '현재 LDL = 미측정', cur == '미측정', '미측정', cur)
        chk('치료 전 LDL 180, 치료 후 미입력 — EMR', '치료 전 값을 현재 값으로 쓰지 않음', '현재 LDL-C는 180' not in e and '미측정' in e)
        chk('치료 전 LDL 180, 치료 후 미입력 — 권고', '판정 보류 안내', '판정 보류' in rec_of(r))
        r = ui({**BASE, 'ldl': 180, 'tc': 255, 'apob': 140}, ['onStatin']); cur = r['all'].get('ApoB', {}).get('cur', '')
        chk('apoB 치료 전 140, 치료 후 LDL·apoB 미입력', '현재 apoB = 미측정', cur == '미측정', '미측정', cur)
        r = ui({**BASE, 'postLdl': 65}, ['onStatin'])
        cur = p.evaluate("()=>{const tr=[...document.querySelectorAll('#lipidTbl tr')].find(x=>x.innerText.trim().startsWith('Non-HDL')); return tr?tr.cells[2].innerText.trim():''}")
        chk('치료 후 LDL 65만 입력 (TC·HDL 없음)', '현재 non-HDL = 미측정 (치료 전 값 혼합 안 함)', cur == '미측정', '미측정', cur)
        for lab, vals, chks, t in [('VHR, 치료 후 LDL 55 (목표 <55)', {**BASE, 'postLdl': 55, 'postTc': 110, 'postHdl': 50, 'postTg': 100}, ['ascvdHx', 'veryHigh', 'onStatin'], 55),
                                   ('1차 예방, 치료 후 LDL 100 (목표 <100)', {**BASE, 'age': 62, 'sbp': 140, 'postLdl': 100, 'postTc': 160, 'postHdl': 50, 'postTg': 100}, ['onStatin'], 100)]:
            r = ui(vals, chks); st = p.evaluate("()=>{const tr=[...document.querySelectorAll('#lipidTbl tr')].find(x=>x.innerText.trim().startsWith('LDL-C')); return tr?tr.innerText.replace(/\\s+/g,' '):''}")
            chk(lab, f'목표 <{t} 미달성 판정', '달성 ✓' not in st and r['tgt'].get('LDL-C', '').startswith(f'<{t}'), '미달성', st[-30:])
        r = ui({**BASE, 'tg': 160}, ['tgNonfasting']); e175 = p.evaluate("()=>document.getElementById('enhTg175').checked")
        chk('비공복 TG 160', 'TG 위험증강인자 자동 체크 안 함(비공복 기준 175)', not e175, 'False', str(e175))
        r = ui(dict(age=55, sex='F', tc=200, hdl=55, ldl=120, tg=110, sbp=125, egfr=90, bmi=25), ['dm'])
        chk('기존 당뇨병 — Figure 4', '신규 당뇨 NND 비교 미적용', '해당하지 않음' in nnts() and 'NND/NNT' not in nnts())
        chk('기존 당뇨병 — EMR NNH', '신규 당뇨 제외 NNH', '신규 당뇨 제외' in emr_of(r))
        ui({**BASE, 'age': 70, 'sbp': 170}, ['smoker', 'dm'])
        p.evaluate("()=>{window.confirm=()=>true; clearAllInputs();}"); p.wait_for_timeout(200)
        left = p.evaluate("()=>[document.getElementById('prevAscvdNum').innerText, (document.getElementById('emrSummary')||{}).value||'', document.getElementById('accRecOut').innerText]")
        chk('고위험 입력 후 초기화', '위험도·권고·EMR 모두 삭제', not re.search(r'\d', left[0]) and '스타틴' not in left[2] and 'PREVENT 2023' not in left[1], '삭제', f'{left[0]} / EMR {len(left[1])}자')
        ui(BASE); r = ui({**BASE, 'egfr': -5})
        chk('정상 입력 후 eGFR −5로 수정', '이전 결과 즉시 삭제', not re.search(r'\d', r['ascvd']) and '입력값 오류' in r['rec'])

        # ═══ M. 화면 모드 일관성 ═══
        S = 'M. 화면 모드'
        res = {}
        for mode in ('detail', 'simple'):
            for comp in (True, False):
                p.evaluate(f"()=>{{setViewMode('{mode}'); toggleCompactMode({str(comp).lower()});}}")
                p.evaluate(JS_SET, [{**BASE, 'ldl': 170, 'tc': 240, 'tg': 300}, ['heFH', 'tgPersist', 'enhLpa', 'statinIntol'], None])
                res[(mode, comp)] = p.evaluate("()=>[document.getElementById('emrSummary').value, document.getElementById('prevAscvdNum').innerText, document.getElementById('nntBadge').textContent]")
        same = all(v == res[('detail', False)] for v in res.values())
        rec(S, '상세/간단 × 설명감추기 on/off (4조합)', '위험도·NNT·EMR 동일', '동일', '동일' if same else '다름', same)
        p.evaluate("()=>setViewMode('simple')"); p.evaluate(JS_SET, [BASE, ['heFH'], None])
        nt = p.evaluate("()=>{const b=document.getElementById('hiddenInputNotice'); return [b.style.display, b.innerText]}")
        rec(S, '간단 모드 + 숨겨진 HeFH 체크', '숨겨진 항목 적용 알림 표시', 'HeFH 포함 알림', nt[1][:40], nt[0] == 'block' and 'HeFH' in nt[1])
        p.evaluate(JS_SET, [BASE, [], None]); nt = p.evaluate("()=>document.getElementById('hiddenInputNotice').style.display")
        rec(S, '간단 모드 + 숨겨진 항목 없음', '알림 없음', 'none', nt, nt == 'none')
        p.evaluate("()=>setViewMode('detail')"); p.evaluate(JS_SET, [BASE, ['heFH'], None]); nt = p.evaluate("()=>document.getElementById('hiddenInputNotice').style.display")
        rec(S, '상세 모드 + HeFH 체크', '알림 없음 (항목이 보임)', 'none', nt, nt == 'none')

        # ═══ N. 출력물 초기화 · 투석 NNT · 치료 후 TG 미측정 ═══
        S = 'N. 출력·투석·TG'
        outs = lambda: p.evaluate("()=>[(document.getElementById('emrSummary')||{}).value||'', (document.getElementById('psum')||{}).innerHTML||'', !!window.__resultValid]")
        ui(BASE); o1 = outs()
        rec(S, '정상 환자', 'EMR·인쇄 요약 작성, 결과 유효', '작성됨', f'EMR {len(o1[0])}자 / 인쇄 {len(o1[1])}자 / {o1[2]}', len(o1[0]) > 0 and len(o1[1]) > 0 and o1[2])
        ui(BASE); ui({**BASE, 'egfr': -5}); o = outs()
        rec(S, '정상 → eGFR −5', '이전 EMR·인쇄 요약 완전 삭제', '0자 / 0자 / False', f'{len(o[0])}자 / {len(o[1])}자 / {o[2]}', o[0] == '' and o[1] == '' and not o[2])
        ui(BASE, ['ascvdHx']); ui({**BASE, 'sbp': ''}); o = outs()
        rec(S, 'ASCVD 환자 → SBP 삭제', '이전 EMR·인쇄 요약 완전 삭제', '0자 / 0자', f'{len(o[0])}자 / {len(o[1])}자', o[0] == '' and o[1] == '' and not o[2])
        ui(BASE); ui({**BASE, 'hdl': 210})
        p.evaluate("()=>{copyResultSummary();}"); st = p.evaluate("()=>(document.getElementById('copyStatusTop')||document.getElementById('copyStatus')||{}).textContent||''")
        rec(S, '입력 오류 상태에서 결과 복사', '복사 차단 안내', '유효한 결과 없음', st[:30], '유효한 결과가 없어' in st)
        ui(BASE); p.evaluate("()=>{window.__printed=false; window.print=()=>{window.__printed=true}; }"); ui({**BASE, 'egfr': -5}); p.evaluate("()=>printResults()")
        pr = p.evaluate("()=>window.__printed")
        rec(S, '입력 오류 상태에서 인쇄', '인쇄 차단', 'False', str(pr), pr is False)
        r = ui({**BASE, 'egfr': 8}, ['dialysis'])
        rec(S, '유지 투석(ASCVD 없음), eGFR 8', '개인 NNT 미산출(화면·EMR)', 'NNT — / EMR 미산출', f"{p.evaluate('()=>document.getElementById(\"nntBadge\").textContent')}", p.evaluate('()=>document.getElementById("nntBadge").textContent') == 'NNT —' and 'NNT ≈' not in r['rec'] and '유지 투석' in r['rec'])
        r = ui({**BASE, 'egfr': 8}, ['dialysis', 'ascvdHx'])
        rec(S, 'ASCVD + 유지 투석', '일반 2차 예방 RCT NNT 적용 안 함', 'NNT —', p.evaluate('()=>document.getElementById("nntBadge").textContent'), p.evaluate('()=>document.getElementById("nntBadge").textContent') == 'NNT —' and 'NNT ≈' not in r['rec'])
        tgv = {**BASE, 'tg': 650, 'postLdl': 80, 'postTc': 160, 'postHdl': 45}
        r = ui(tgv, ['onStatin', 'tgPersist']); rc, em = r['rec'].split(' || ')[0], (r['rec'].split(' || ') + [''])[1]
        ok = '치료 후 TG 미측정' in rc and '지속적 TG ≥500: ' not in rc and '재검' in em and '현재 조절 상태는 평가할 수 없음' in em
        rec(S, '치료 전 TG 650 + 스타틴 + 치료 후 TG 미입력', '현재 TG 미측정·약제 추가는 재검 후 판단(화면·EMR)', '보류', 'OK' if ok else rc[:60], ok)
        r = ui({**tgv, 'postTg': 620}, ['onStatin', 'tgPersist']); rc = r['rec'].split(' || ')[0]
        ok = 'TG 620' in rc and '지속적 TG ≥500: ' in rc and '치료 후 TG 미측정' not in rc
        rec(S, '치료 후 TG 620 입력', '입력한 치료 후 TG 기준으로 권고 갱신', 'TG 620 기준 약제 권고', 'OK' if ok else rc[:60], ok)

        rec('Z. 공통', '전체 실행', '페이지 JS 오류', '0건', f'{len(errs)}건 {errs[:2]}', not errs)
        b.close()

    out = Path(__file__).resolve().parent / 'results.json'
    with out.open('w', encoding='utf-8') as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    npass = sum(r[5] for r in results)
    print(f'PASS {npass}/{len(results)}')
    for r in results:
        if not r[5]: print('FAIL', r)
    sys.exit(0 if all(r[5] for r in results) else 1)

main()
