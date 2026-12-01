"""영문판(en/index.html)과 한글판(index.html)의 계산·판정 일치 검증
언어와 무관한 출력만 비교: PREVENT 10년 ASCVD·HF 표시값, 목표치 숫자, NNT 배지, 결과 유효 여부,
EMR·인쇄 요약 생성 여부, EMR의 NNT·NNH·RRR 숫자, '치료 전 LDL-C 이미 목표 미만' 안내 표시 여부.
실행:  python3 parity_en.py ../index.html ../en/index.html
결과: 불일치가 있으면 목록을 출력하고 종료 코드 1
"""
import sys, re, shutil
from pathlib import Path
from playwright.sync_api import sync_playwright

KO, EN = sys.argv[1], sys.argv[2]

JS_SET = r"""([vals, checks, cac])=>{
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
  const T=id=>(document.getElementById(id)||{}).innerText||'';
  const emr=(document.getElementById('emrSummary')||{}).value||'';
  const tgt=[...document.querySelectorAll('tr')].map(r=>r.innerText.replace(/\s+/g,' ').trim())
     .filter(t=>/^(LDL-C|Non-HDL-C|ApoB)[^\n]*\/[^\n]*\/ /.test(t)).slice(0,2).join(' | ')
     .match(/<\d+ mg\/dL|~\d+|\b\d{2,4}\b/g)||[];
  return {ascvd:T('prevAscvdNum'), hf:T('prevHfNum').replace(/BMI 입력 필요|BMI required/,'BMIREQ'),
          nnt:T('nntBadge'), valid:!!window.__resultValid, emr:emr.length>0, psum:T('psum').trim().length>0,
          tgt:tgt.filter(x=>!/^(150|499)$/.test(x)).join(' '),
          emrNum:(emr.match(/NNT ≈ \d+|NNH ≈ \d+|RRR \d+%/g)||[]).join(','),
          lowLdl:/이미 목표|already below the/.test(T('accRecOut'))};
}"""

BASE = dict(age=55, sex='M', tc=200, hdl=50, ldl=125, tg=110, sbp=125, egfr=90, bmi=25)
HT = dict(BASE, age=60, sbp=145, tc=220, hdl=42, ldl=140)
CA = dict(BASE, age=60, sbp=140, tc=215, hdl=45, ldl=135, tg=130)
SEV = dict(age=45, sex='F', tc=270, hdl=55, ldl=200, tg=100, sbp=118, egfr=95, bmi=23)
SC = [('기본', BASE, [], None), ('eGFR 빈칸', {**BASE, 'egfr': ''}, [], None), ('eGFR 45', {**BASE, 'egfr': 45}, [], None),
      ('BMI 빈칸', {**BASE, 'bmi': ''}, [], None), ('SBP 빈칸', {**BASE, 'sbp': ''}, [], None), ('eGFR -5', {**BASE, 'egfr': -5}, [], None),
      ('LDL>non-HDL', {**BASE, 'ldl': 180}, [], None), ('25세', {**BASE, 'age': 25}, [], None), ('85세', {**BASE, 'age': 85}, [], None),
      ('LDL 189', {**BASE, 'ldl': 189, 'tc': 249}, [], None), ('LDL 190', {**BASE, 'ldl': 190, 'tc': 250}, [], None),
      ('non-HDL 220', {**BASE, 'ldl': 170, 'tc': 270}, [], None), ('apoB 140', {**BASE, 'ldl': 170, 'tc': 240, 'apob': 140}, [], None),
      ('HeFH', SEV, ['heFH'], None), ('LDL 200 흡연', SEV, ['smoker'], None),
      ('TG 650 지속', {**HT, 'tg': 650}, ['tgPersist'], None), ('ASCVD + TG 650', {**HT, 'tg': 650}, ['ascvdHx'], None),
      ('중간위험', HT, [], None), ('당뇨', HT, ['dm'], None), ('흡연', HT, ['smoker'], None), ('ASCVD', HT, ['ascvdHx'], None),
      ('투석', {**HT, 'egfr': 10}, ['dialysis'], None), ('G5 비투석', {**HT, 'egfr': 10}, [], None), ('CKD 45', {**HT, 'egfr': 45}, [], None),
      ('UACR 300', {**HT, 'uacr': 300}, [], None), ('HbA1c 7.5 당뇨', {**HT, 'hba1c': 7.5}, ['dm'], None),
      ('스타틴 복용 중', {**HT, 'ldl': 90, 'tc': 170}, ['statin'], None),
      ('치료 전 LDL 80 (목표 미만)', {**HT, 'age': 70, 'ldl': 80, 'tc': 160}, [], None),
      ('치료 전 LDL 85', {**HT, 'ldl': 85, 'tc': 165}, [], None), ('고위험 당뇨', {**HT, 'age': 70}, ['dm'], None),
      ('고위험', {**HT, 'age': 72, 'sbp': 170}, ['smoker'], None)]
SC += [(f'TG {t}', {**HT, 'tg': t}, [], None) for t in (149, 150, 499, 500, 1000)]
SC += [(c, CA, [], c) for c in ('cac0', 'cac1to99', 'cacCheck', 'cac300', 'cac1000')]

def run(pw, f):
    try: b = pw.chromium.launch(headless=True)
    except Exception:
        exe = shutil.which('google-chrome') or shutil.which('chromium') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
        b = pw.chromium.launch(headless=True, executable_path=exe, args=['--no-sandbox'])
    p = b.new_page(); errs = []
    p.on('pageerror', lambda e: errs.append(str(e)))
    p.goto(Path(f).resolve().as_uri()); p.wait_for_timeout(800)
    out = {n: p.evaluate(JS_SET, [v, c, cac]) for n, v, c, cac in SC}
    b.close(); return out, errs

with sync_playwright() as pw:
    K, ek = run(pw, KO); E, ee = run(pw, EN)
bad = 0
for n in K:
    d = {k: (K[n][k], E[n][k]) for k in K[n] if K[n][k] != E[n][k]}
    if d:
        bad += 1; print('불일치', n)
        for k, (a, b_) in d.items(): print(f'   {k}: 한글={a} | 영문={b_}')
for lab, e in (('한글', ek), ('영문', ee)):
    if e: bad += 1; print(lab, 'JS 오류', e)
print(f'사례 {len(SC)}개 · 불일치 {bad}개')
sys.exit(1 if bad else 0)
