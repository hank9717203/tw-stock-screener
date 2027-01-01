"""題材雷達用：列出股票離 60 日低點漲幾 %、5 日漲跌、量。用法：python3 theme_check.py <repo> 代號或名稱 ..."""
import glob,sys,pandas as pd
repo,keys=sys.argv[1],sys.argv[2:]
fs=sorted(glob.glob(f'{repo}/data/daily/tw*_*.csv'))
dates=sorted({f.split('_')[-1][:8] for f in fs})[-60:]
rows=[]
for d in dates:
    for f in glob.glob(f'{repo}/data/daily/*_{d}.csv'):
        x=pd.read_csv(f,dtype={'code':str});x=x[x.code.isin(keys)|x.name.isin(keys)];x['date']=d;rows.append(x)
df=pd.concat(rows)
for c,g in df.groupby('code'):
    g=g.sort_values('date');last=g.iloc[-1];lo=g.low.min();hi=g.high.max()
    p=g.close.iloc[-6] if len(g)>5 else g.close.iloc[0]
    print(f"{c} {last['name']} 收{last.close} ({last.date}) 離60日低+{(last.close/lo-1)*100:.0f}% 離60日高{(last.close/hi-1)*100:.0f}% 5日{(last.close/p-1)*100:+.0f}% 量{last.volume/1000:.0f}張")
miss=[k for k in keys if k not in set(df.code)|set(df.name)]
if miss: print("找不到：",*miss)
