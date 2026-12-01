# 회귀 검증 (tests)

프로그램을 고친 뒤, 계산과 판정이 그대로인지 자동으로 확인합니다.

| 파일 | 내용 |
|---|---|
| `regression.py` | 한글판(`index.html`) 회귀 검증 159개 항목 |
| `parity_en.py` | 영문판(`en/index.html`)이 한글판과 같은 계산·판정을 내는지 41개 사례로 비교 |
| `preventr_coef.json` | PREVENT 계수표 (preventr 0.12.1, 2026-10-14 AHA HbA1c 정정 반영) |
| `preventr_ref.json` | preventr 공식 테스트값 |

## 처음 한 번 준비

```
pip install playwright
playwright install chromium
```

## 실행 (저장소 최상위 폴더에서)

```
python3 tests/regression.py index.html tests/preventr_coef.json tests/preventr_ref.json
python3 tests/parity_en.py index.html en/index.html
```

- `regression.py`는 `PASS 159/159`가 나오면 정상입니다. 결과는 `tests/results.json`에 저장됩니다.
- `parity_en.py`는 `불일치 0개`가 나오면 정상입니다.
- 둘 다 실패가 있으면 종료 코드 1을 돌려줍니다.

## 자동 검증

`.github/workflows/regression.yml`을 함께 올리면, GitHub에 push할 때마다 두 검증이 자동으로 실행됩니다.
결과는 저장소의 **Actions** 탭에서 볼 수 있습니다.

## 출처

기준 데이터는 preventr 0.12.1 (MIT License, Copyright (c) 2024 preventr authors)에서 가져왔습니다.
