# 매크로 대시보드 — 달러 유동성 배관 (1층)

매일 아침 링크 하나로 "지금 미국 단기자금시장에 돈이 모자란가?"를 보는 화면이다.
공개된 매크로 데이터만 쓴다. 투자 권유가 아니며 사고파는 신호를 내지 않는다.

## 파일

| 파일 | 하는 일 |
|---|---|
| `config.toml` | 지표 목록과 경고 기준. 숫자를 고칠 곳은 여기 한 곳뿐이다 |
| `rmp.toml` | 뉴욕연은 RMP 일정. 매달 손으로 한 덩어리씩 추가한다 |
| `fetch.py` | FRED에서 값을 받아 `data/`에 쌓는다 (값은 원본 그대로) |
| `build.py` | `data/`를 읽어 `docs/index.html` 화면 한 장을 만든다 |
| `.github/workflows/daily.yml` | 매일 07:00 KST에 위 둘을 실행하고 결과를 저장한다 |

Python 3.11 이상이면 추가 설치 없이 돈다.

```
python fetch.py
python build.py
python build.py --backtest   # 경고 규칙이 과거 데이터에서 어떻게 움직였는지 출력
```

## 경고 기준 (전부 가정)

- 신호등은 SOFR−IORB 스프레드와 SRF 사용액 두 가지로만 정한다
- 경고: 월말 창 밖에서 스프레드가 0bp를 넘는 날이 3영업일 이어질 때
- 주의: 월말 창 밖에서 SRF 사용액이 기준 금액 이상일 때
- 월말 창: 그 달 마지막 영업일과 앞뒤 2영업일
- 역레포 잔액과 지급준비금 1.4조 달러 기준선은 카드에만 적고 신호등에는 넣지 않는다

값은 `config.toml`의 `[rules]`에 있다. 2027-01 첫 주에 연말 데이터로 점검한다.

## GitHub에 올리는 순서 (아직 하지 않음)

1. GitHub에서 공개 저장소를 만든다 (예: `macro-dashboard`)
2. 이 폴더를 구글 드라이브 밖으로 복사한 뒤 그 폴더에서 `git init` → 첫 push
   (드라이브 안에서 git을 쓰면 동기화와 충돌한다)
3. 저장소 Settings → Pages → Source를 "Deploy from a branch", `main` / `/docs`로 정한다
4. Actions 탭에서 `daily`를 "Run workflow"로 한 번 손으로 돌린다
5. 다음 날 07:00 KST 예약 실행이 돌았는지 확인한다

## 데이터 출처

- FRED (세인트루이스 연준): SOFR, IORB, RPONTTLD, WRESBAL, WTREGEN, RRPONTSYD, WALCL
- 뉴욕연은 국채 매입 일정표 (RMP) — `rmp.toml`의 `source`
- IRS Publication 509 (법인세 분납일 규칙)
