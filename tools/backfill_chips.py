import os, re, sys, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import screener as s
s.SLEEP = 2.0
dates = sorted({m.group(2) for f in os.listdir(s.DAILY_DIR) if (m := re.match(r"(twse|tpex)_(\d{8})\.csv$", f))})
for i, d in enumerate(dates):
    day = dt.datetime.strptime(d, "%Y%m%d").date()
    for mk in ("twse", "tpex"):
        if os.path.getsize(os.path.join(s.DAILY_DIR, f"{mk}_{d}.csv")) > 200:
            s.load_chips(mk, day)
    if i % 10 == 0:
        print(i, d, flush=True)
print("files", len(os.listdir(s.CHIPS_DIR)))
